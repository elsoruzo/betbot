"""One app: REST API + Telegram Mini App + Telegram bot.

    uvicorn app:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import logging
import os
import traceback
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from betbot.api import AppState, make_router
from betbot.bot import Bot
from betbot.config import Config
from betbot.feeds import build_feeds
from betbot.ledger import Ledger
from betbot.store import Store
from betbot import hf_data

BASE = Path(__file__).resolve().parent
WEBAPP = BASE / "webapp"

def _silence_http_logs() -> None:
    """Never let HTTP client logs print request URLs (Telegram URLs carry the bot token).

    huggingface_hub >= 2.x uses the ``httpx2``/``httpcore2`` packages, so both
    generations of loggers are covered.
    """
    for name in ("httpx", "httpcore", "httpx2", "httpcore2"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING)
        logger.propagate = False
        logger.disabled = True


_silence_http_logs()

cfg = Config()
# Cloud instances have an ephemeral disk: restore the latest snapshot from the
# private dataset before opening SQLite (no-op when not configured).
restore_result = hf_data.restore_if_configured(cfg.store_path, cfg.db_path)
store = Store(cfg.store_path)
ledger = Ledger(cfg.db_path, cfg.start_bankroll)
state = AppState(cfg, store, ledger)
bot: Bot | None = None


def _telegram(method: str, **payload) -> dict:
    if not cfg.tg_token:
        return {}
    try:
        r = httpx.post(f"https://api.telegram.org/bot{cfg.tg_token}/{method}",
                       json=payload, timeout=20)
        return r.json()
    except Exception as ex:  # noqa: BLE001
        print(f"[telegram] {method}: {type(ex).__name__}", flush=True)
        return {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global bot
    _silence_http_logs()
    backup_worker = None
    if restore_result.get("error"):
        # Never upload freshly-created empty databases over a remote snapshot
        # when the startup restore failed (network/auth hiccup).
        print("[hf_data] backup worker NOT started: restore failed", flush=True)
    else:
        restored = restore_result.get("restored") or {}
        seed = restore_result.get("manifest")
        if "kept-local" in restored.values():
            seed = None
        backup_worker = hf_data.start_backup_thread(cfg.store_path, cfg.db_path, seed)
    if cfg.seed_sample:
        n = store.import_csv(cfg.odds_csv, only_if_empty=True)
        if n:
            print(f"[app] seeded {n} events from {cfg.odds_csv}")
    if cfg.tg_token and cfg.bot_mode == "polling":
        _telegram("deleteWebhook", drop_pending_updates=False)
        bot = Bot(cfg, store, ledger)
        import threading
        threading.Thread(target=bot.run, name="telegram-bot", daemon=True).start()
        print("[app] telegram bot polling")
    elif cfg.tg_token and cfg.bot_mode == "webhook" and (cfg.webapp_url or cfg.public_url).startswith("https://"):
        bot = Bot(cfg, store, ledger)
        if cfg.tg_setup_on_start:
            # On serverless hosts each cold instance would otherwise hammer
            # Telegram with setWebhook/setChatMenuButton; disable via env there.
            bot.configure()
            payload = {"url": f"{(cfg.webapp_url or cfg.public_url).rstrip('/')}/telegram/webhook",
                       "allowed_updates": ["message"]}
            if cfg.webhook_secret:
                payload["secret_token"] = cfg.webhook_secret
            print("[app] setWebhook:", _telegram("setWebhook", **payload))
    yield
    if bot:
        bot.stop()
    if backup_worker:
        backup_worker.stop()


app = FastAPI(title="BetBot", version="2.0.0", lifespan=lifespan)


def _sync_before_request() -> None:
    """Pick up paper bets and events written by other serverless instances."""
    try:
        result = hf_data.sync_if_configured(store, ledger)
        applied = result.get("applied") or {}
        if applied.get(hf_data.STORE_ARC) not in (None, "unchanged"):
            state.invalidate()
    except Exception as ex:  # noqa: BLE001 - a sync hiccup must not break the API
        print(f"[hf_data] request sync failed: {hf_data._safe_error(ex)[:200]}", flush=True)


@app.middleware("http")
async def quiet_http_logs_middleware(request: Request, call_next):
    # Re-apply per request: some serverless runtimes reconfigure logging after
    # the application module is imported.
    _silence_http_logs()
    path = request.url.path
    if (path.startswith("/api/") and path != "/api/health") or path == "/telegram/webhook":
        await run_in_threadpool(_sync_before_request)
    return await call_next(request)


if cfg.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=cfg.cors_origins,
                       allow_methods=["*"], allow_headers=["*"])

app.include_router(make_router(state))
if os.getenv("BETBOT_INTERNAL_DEBUG", "").strip().lower() in ("1", "true", "yes", "on"):
    from betbot.api_internal_debug import router as internal_debug_router
    app.include_router(internal_debug_router)


@app.get("/health")
async def health():
    return {"ok": True, "events": store.count(), "feeds": [f.name for f in build_feeds(cfg)],
            "telegram": bool(cfg.tg_token), "bot_mode": cfg.bot_mode}


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request,
                           x_telegram_bot_api_secret_token: str = Header(default="")):
    if cfg.bot_mode != "webhook":
        raise HTTPException(404, "webhook mode is not enabled")
    if cfg.webhook_secret and x_telegram_bot_api_secret_token != cfg.webhook_secret:
        raise HTTPException(403, "bad secret")
    if not bot:
        raise HTTPException(503, "bot not running")
    try:
        update = await request.json()
        await run_in_threadpool(bot.handle, update)
        # Bot commands (/add, /collect, /paper, /settle) mutate SQLite directly;
        # back up the result (synchronous on serverless hosts).
        await run_in_threadpool(hf_data.request_backup)
    except Exception:
        tb = traceback.format_exc()
        if cfg.tg_token:
            tb = tb.replace(cfg.tg_token, "<redacted>")
        print("[telegram] webhook error:\n" + tb, flush=True)
        raise
    return {"ok": True}


@app.get("/", include_in_schema=False)
async def index():
    page = WEBAPP / "index.html"
    if not page.exists():
        return {"app": "BetBot", "docs": "/docs", "health": "/health"}
    return FileResponse(page, media_type="text/html", headers={
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
    })


@app.get("/config.js", include_in_schema=False)
async def config_js():
    """Same-origin front-end config (the GitHub Pages copy uses a static file)."""
    return Response('window.BETBOT_API_BASE = "";\n', media_type="application/javascript",
                    headers={"Cache-Control": "no-store"})


if WEBAPP.exists():
    app.mount("/static", StaticFiles(directory=WEBAPP), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host=cfg.host, port=cfg.port, reload=False)
