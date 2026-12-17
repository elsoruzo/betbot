"""Resolve the current public HTTPS URL of the Mini App.

The free tunnels used for local development (tunnelmole, cloudflared quick
tunnels, serveo) get a new hostname whenever they are restarted.  A watchdog
writes the live URL to ``data/public_url.txt``; with ``BETBOT_DYNAMIC_URL=1``
the bot and the API read that file on every use, so a tunnel renewal does not
require restarting the server.  On a real host (VM with a stable domain) the
file is ignored and ``WEBAPP_URL`` from the environment wins.
"""
from __future__ import annotations

import os
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
URL_FILE = BASE / "data" / "public_url.txt"
_TRUE = ("1", "true", "yes", "on")


def dynamic_enabled() -> bool:
    return os.getenv("BETBOT_DYNAMIC_URL", "").strip().lower() in _TRUE


def _from_env() -> str:
    for name in ("WEBAPP_URL", "PUBLIC_URL", "RENDER_EXTERNAL_URL"):
        value = (os.getenv(name) or "").strip()
        if value.startswith("https://"):
            return value.rstrip("/")
    for name in ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL"):
        value = (os.getenv(name) or "").strip().rstrip("/")
        if value and not value.startswith(("http://", "https://")):
            value = f"https://{value}"
        if value.startswith("https://"):
            return value
    return ""


def _from_file() -> str:
    try:
        value = URL_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return value.rstrip("/") if value.startswith("https://") else ""


def read_public_url(default: str = "") -> str:
    """Return the freshest https URL.

    Dynamic mode (local free tunnel): the watchdog file wins, then env.
    Static mode (VM with a stable domain): env wins and the file is ignored,
    so a leftover tunnel URL can never override WEBAPP_URL.
    """
    fallback = (default or "").strip().rstrip("/")
    if dynamic_enabled():
        return _from_file() or _from_env() or fallback
    return _from_env() or fallback


def stable_webapp_url(default: str = "") -> str:
    """Stable Mini App entry URL for Telegram (menu button, /app, keyboards).

    STABLE_WEBAPP_URL (e.g. a GitHub Pages front-end that talks to the current
    tunnel API) wins; otherwise fall back to the live tunnel URL.
    """
    value = (os.getenv("STABLE_WEBAPP_URL") or "").strip()
    if value.startswith("https://"):
        return value.rstrip("/")
    return read_public_url(default)


def write_public_url(url: str) -> None:
    """Atomically persist the live URL for read_public_url()."""
    url = (url or "").strip().rstrip("/")
    URL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = URL_FILE.with_suffix(".tmp")
    tmp.write_text(url + "\n", encoding="utf-8")
    os.replace(tmp, URL_FILE)
