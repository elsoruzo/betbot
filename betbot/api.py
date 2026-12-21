"""HTTP API shared by the Telegram Mini App, the bot and any other client."""
from __future__ import annotations

import dataclasses
import hashlib
import hmac
import json
import secrets
import threading
import time
from typing import Literal
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import Config
from .engine import (analysis_payload, analyze_event, event_payload, load_strengths,
                     predict_football, result_payload, scan)
from .feeds import build_feeds, refresh
from .ledger import Ledger
from .llm import LLM, LLMError, load_profiles, news, profile_meta, research, tilt_from_research
from .mathx import arbitrage, bootstrap_ci, expected_value, kelly_fraction, simulate
from .odds import Event
from .public_url import stable_webapp_url
from .store import Store
from . import analysis as deep
from . import datacollect
from . import hf_data
from . import leagues

ROUTER_TAG = "betbot"


# ---- request models -----------------------------------------------------

class OddsIn(BaseModel):
    book: str = Field(min_length=1, max_length=40)
    home: float | None = Field(default=None, gt=1)
    draw: float | None = Field(default=None, gt=1)
    away: float | None = Field(default=None, gt=1)


class EventIn(BaseModel):
    id: str | None = None
    sport: str = "football"
    league: str = ""
    home: str = Field(min_length=1, max_length=120)
    away: str = Field(min_length=1, max_length=120)
    start: str = ""
    country: str = ""
    odds: list[OddsIn] = []


class ScanIn(BaseModel):
    min_edge: float | None = Field(default=None, ge=0, le=1)
    max_odds: float | None = Field(default=None, gt=1)
    max_disagreement: float | None = Field(default=None, ge=0, le=1)
    kelly_mult: float | None = Field(default=None, ge=0, le=1)
    sim_n: int | None = Field(default=None, ge=1000, le=200000)
    scope: str = "normal"
    categories: list[str] | None = None
    sources: list[str] | None = None
    sports: list[str] | None = None


class ResearchIn(BaseModel):
    profile: str | None = None
    use_news: bool = True


class BetIn(BaseModel):
    event_id: str
    outcome: Literal["home", "draw", "away"]
    odds: float = Field(gt=1)
    stake: float = Field(gt=0)
    p: float | None = Field(default=None, gt=0, lt=1)
    market_p: float | None = Field(default=None, gt=0, lt=1)
    model_p: float | None = Field(default=None, gt=0, lt=1)
    book: str = "manual"


class SettleIn(BaseModel):
    result: Literal["win", "lose", "void"]
    score: str | None = Field(default=None, max_length=20)
    odds_close: float | None = Field(default=None, gt=1)


class BetUpdateIn(BaseModel):
    """Partial edit of a paper bet; only fields sent by the client are applied."""
    outcome: Literal["home", "draw", "away"] | None = None
    book: str | None = Field(default=None, max_length=40)
    odds: float | None = Field(default=None, gt=1)
    stake: float | None = Field(default=None, gt=0)
    p: float | None = Field(default=None, gt=0, lt=1)
    market_p: float | None = Field(default=None, gt=0, lt=1)
    model_p: float | None = Field(default=None, gt=0, lt=1)
    event_start: str | None = Field(default=None, max_length=40)
    result: Literal["win", "lose", "void"] | None = None
    score: str | None = Field(default=None, max_length=20)
    odds_close: float | None = Field(default=None, gt=1)


class ArbIn(BaseModel):
    odds: list[float] = Field(min_length=2)


class KellyIn(BaseModel):
    p: float = Field(gt=0, lt=1)
    odds: float = Field(gt=1)
    bankroll: float = Field(default=1000, gt=0)
    fraction: float = Field(default=0.25, gt=0, le=1)


class SimBet(BaseModel):
    p: float = Field(gt=0, lt=1)
    odds: float = Field(gt=1)
    stake: float = Field(gt=0)


class SimIn(BaseModel):
    bets: list[SimBet] = Field(min_length=1, max_length=200)
    n: int = Field(default=20000, ge=1000, le=200000)


class PredictIn(BaseModel):
    home: str
    away: str


class CollectIn(BaseModel):
    source: str = "football-data"
    leagues: list[str] | None = None
    seasons: list[str] | None = None
    timeout: float = Field(default=30.0, ge=5, le=120)


class ImportIn(BaseModel):
    csv: str = Field(min_length=1)
    replace: bool = False


class BacktestIn(BaseModel):
    min_edge: float = Field(default=0.03, ge=0, le=0.5)
    max_odds: float = Field(default=8.0, gt=1, le=50)
    limit: int = Field(default=3000, ge=150, le=10000)


# ---- app state ----------------------------------------------------------

class AppState:
    def __init__(self, cfg: Config, store: Store, ledger: Ledger):
        self.cfg = cfg
        self.store = store
        self.ledger = ledger
        self.profiles = load_profiles(cfg.llm_profiles)
        self.llm_name = cfg.llm_default if cfg.llm_default in self.profiles else next(iter(self.profiles), "")
        self.last_scan_raw = None
        self.last_scan = None
        self.started = time.time()
        self._lock = threading.RLock()
        self._data_key = None
        self._prepared = None
        self._modelset = None
        self._bt = None

    def llm(self, name: str | None = None) -> LLM:
        profile = self.profiles.get(name or self.llm_name)
        if not profile:
            raise HTTPException(400, "No LLM profile configured. Copy profiles.example.json to "
                                     "profiles.json and add a model.")
        return LLM(profile)

    # ---- cached deep-analysis data ------------------------------------
    def invalidate(self) -> None:
        with self._lock:
            self._data_key = None
            self._prepared = None
            self._modelset = None
            self._bt = None

    def dataset(self) -> dict:
        rows = self.store.results()
        key = (len(rows), rows[0]["id"] if rows else 0, rows[-1]["id"] if rows else 0)
        with self._lock:
            if key != self._data_key or self._prepared is None:
                self._prepared = deep.prepare(rows)
                self._modelset = deep.fit_models(self._prepared["rows"])
                self._bt = None
                self._data_key = key
            return self._prepared

    def modelset(self) -> dict:
        self.dataset()
        return self._modelset

    def backtest(self) -> dict:
        self.dataset()
        with self._lock:
            if self._bt is None:
                self._bt = deep.backtest(self.store.results(),
                                         prepared_rows=self._prepared["rows"],
                                         w_market=self.cfg.w_market)
            return self._bt


# ---- auth ---------------------------------------------------------------

def _compact_backtest(bt: dict | None) -> dict:
    if not bt:
        return {"available": False, "reason": "no backtest"}
    out = {k: v for k, v in bt.items() if k not in ("curve", "bets_sample")}
    if bt.get("curve"):
        out["curve_tail"] = bt["curve"][-120:]
    return out


def telegram_user(init_data: str, bot_token: str) -> dict | None:
    """Validate Mini App initData per Telegram's HMAC scheme.

    Telegram sends initData URL-encoded (e.g. user=%7B%22id%22...).  The HMAC is
    computed over the *decoded* key=value pairs, so parse_qsl() is required here.
    """
    if not init_data or not bot_token:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True)
        data = dict(pairs)
        received = data.pop("hash", "")
        if not received:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received):
            return None
        auth_date = int(data.get("auth_date", 0) or 0)
        if auth_date <= 0 or auth_date > time.time() + 300 or time.time() - auth_date > 86400:
            return None
        return json.loads(data.get("user", "{}"))
    except Exception:  # noqa: BLE001
        return None


def make_router(state: AppState) -> APIRouter:
    cfg = state.cfg
    router = APIRouter(prefix="/api", tags=[ROUTER_TAG])

    async def auth(request: Request) -> None:
        if not cfg.auth_required:
            return
        header = request.headers.get("x-app-password", "")
        bearer = request.headers.get("authorization", "")
        token = bearer[7:] if bearer.lower().startswith("bearer ") else ""
        for candidate in (header, token):
            if cfg.app_password and candidate and secrets.compare_digest(
                    candidate.encode(), cfg.app_password.encode()):
                return
            if cfg.api_token and candidate and secrets.compare_digest(
                    candidate.encode(), cfg.api_token.encode()):
                return
        user = telegram_user(request.headers.get("x-telegram-init-data", ""), cfg.tg_token)
        if user and (not cfg.tg_allowed or user.get("id") in cfg.tg_allowed):
            return
        raise HTTPException(401, "password required", headers={"WWW-Authenticate": "Bearer"})

    guard = [Depends(auth)]

    # ---- meta -----------------------------------------------------------
    @router.get("/health")
    async def health():
        return {"ok": True, "uptime_s": int(time.time() - state.started),
                "events": state.store.count(), "auth_required": cfg.auth_required}

    @router.get("/config", dependencies=guard)
    async def config():
        return {
            "auth_required": cfg.auth_required,
            "telegram": bool(cfg.tg_token),
            "webapp_url": stable_webapp_url(cfg.webapp_url or cfg.public_url),
            "target_books": cfg.book_names(),
            "bankroll": cfg.start_bankroll,
            "limits": {"min_edge": cfg.min_edge, "max_odds": cfg.max_odds,
                       "max_disagreement": cfg.max_disagreement, "kelly_mult": cfg.kelly_mult,
                       "max_per_bet": cfg.max_per_bet, "max_total": cfg.max_total},
            "llm": {"active": state.llm_name,
                    "profiles": [profile_meta(n, p) for n, p in state.profiles.items()]},
            "feeds": [f.payload() for f in build_feeds(cfg)],
            "categories": leagues.categories_payload(),
            "sources": leagues.sources_payload(),
            "default_scope": leagues.DEFAULT_SCOPE,
            "default_categories": list(leagues.DEFAULT_CATEGORIES),
            "book_feed_status": [{"book": r["book"], "unstable": bool(r["unstable"]), "updated": r["updated"], "last_error": r["last_error"]} for r in (state.store.db.execute("SELECT book,unstable,updated,last_error FROM book_feed_status").fetchall())],
        }

    # ---- events and odds ------------------------------------------------
    @router.get("/events", dependencies=guard)
    async def list_events(scope: str = "all", category: str | None = None,
                          categories: str | None = None, source: str | None = None,
                          sources: str | None = None, sport: str | None = None,
                          sports: str | None = None, country: str | None = None,
                          league: str | None = None, q: str | None = None,
                          sort: str = "start", reverse: bool = False):
        all_events = state.store.events()
        events = leagues.filter_events(
            all_events, scope=scope, categories=categories or category,
            sources=sources or source, sports=sports or sport, countries=country,
            league=league or "", q=q or "", sort=sort, reverse=reverse)
        return {"count": len(events), "total": len(all_events), "scope": scope,
                "events": [event_payload(e, cfg) for e in events],
                "summary": leagues.summarize(events),
                "filters": {"category": categories or category, "source": sources or source,
                            "sport": sports or sport, "country": country,
                            "league": league, "q": q, "sort": sort, "reverse": reverse}}

    @router.post("/events", dependencies=guard)
    async def add_event(body: EventIn):
        if not body.odds:
            raise HTTPException(400, "provide at least one bookmaker price")
        ev_id = body.id or f"{body.home}-{body.away}".lower().replace(" ", "_")
        books = {}
        for q in body.odds:
            o = {k: v for k, v in (("home", q.home), ("draw", q.draw), ("away", q.away)) if v}
            if len(o) < 2:
                raise HTTPException(400, f"{q.book}: need at least two outcomes")
            books[q.book.lower()] = o
        ev = Event(ev_id, body.sport, body.league, body.home, body.away, body.start, books,
                   source="manual", country=body.country)
        state.store.upsert(ev)
        hf_data.request_backup()
        return {"ok": True, "event": event_payload(ev, cfg)}

    @router.delete("/events/{event_id}", dependencies=guard)
    async def delete_event(event_id: str):
        if not state.store.delete(event_id):
            raise HTTPException(404, "event not found")
        hf_data.request_backup()
        return {"ok": True}

    @router.get("/feeds", dependencies=guard)
    async def feeds():
        return {"feeds": [f.payload() for f in build_feeds(cfg)]}

    @router.post("/feeds/refresh", dependencies=guard)
    async def feeds_refresh():
        res = await run_in_threadpool(refresh, cfg, state.store)
        hf_data.request_backup()
        return res

    # ---- historical data ------------------------------------------------
    @router.get("/data", dependencies=guard)
    async def data_overview():
        rows = state.store.results()
        league_counts = {}
        for r in rows:
            league_counts[r.get("league") or "unknown"] = league_counts.get(r.get("league") or "unknown", 0) + 1
        with_odds = sum(1 for r in rows if r.get("oh") and r.get("od") and r.get("oa"))
        return {"results": len(rows), "with_closing_odds": with_odds,
                "leagues": [{"league": k, "matches": v} for k, v in
                            sorted(league_counts.items(), key=lambda x: -x[1])],
                "range": {"from": rows[0]["date"] if rows else None,
                          "to": rows[-1]["date"] if rows else None},
                "recent": rows[-8:], "sources": datacollect.sources(),
                "categories": leagues.categories_payload(),
                "event_sources": leagues.sources_payload()}

    @router.post("/data/collect", dependencies=guard)
    async def data_collect(body: CollectIn | None = None):
        b = body or CollectIn()
        try:
            res = await run_in_threadpool(datacollect.collect, state.store, b.source,
                                          b.leagues, b.seasons, b.timeout)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        state.invalidate()
        settled = state.ledger.auto_settle(state.store)
        hf_data.request_backup()
        res = dict(res, auto_settled=settled)
        return res

    @router.post("/data/import", dependencies=guard)
    async def data_import(body: ImportIn):
        rows = datacollect.parse_generic_csv(body.csv)
        if not rows:
            raise HTTPException(400, "no valid rows found: need home,away,hg,ag columns")
        if body.replace:
            state.store.clear_results()
        added = state.store.import_results(rows)
        state.invalidate()
        settled = state.ledger.auto_settle(state.store)
        hf_data.request_backup()
        return {"parsed": len(rows), "imported": added,
                "stored_total": state.store.result_count(),
                "auto_settled": settled}

    @router.delete("/data/results", dependencies=guard)
    async def data_clear():
        state.store.clear_results()
        state.invalidate()
        hf_data.request_backup()
        return {"ok": True, "results": 0}

    # ---- deep analysis --------------------------------------------------
    @router.get("/top", dependencies=guard)
    async def top_bets(limit: int = Query(default=8, ge=1, le=30),
                       scope: str = "normal", categories: str | None = None,
                       category: str | None = None, sources: str | None = None,
                       source: str | None = None, sports: str | None = None,
                       sport: str | None = None):
        prepared = state.dataset()
        bt = state.backtest() if len(prepared["rows"]) >= 150 else {"available": False}
        return await run_in_threadpool(
            deep.rank_events, state.store, cfg, prepared, limit, bt, scope=scope,
            categories=categories or category, sources=sources or source,
            sports=sports or sport)

    @router.get("/backtest", dependencies=guard)
    async def run_backtest():
        bt = state.backtest()
        return _compact_backtest(bt)

    @router.get("/charts/ledger.svg", dependencies=guard)
    async def chart_ledger():
        svg = deep.ledger_chart(state.ledger, cfg.start_bankroll)
        return Response(svg, media_type="image/svg+xml",
                        headers={"Cache-Control": "no-store"})

    @router.get("/charts/backtest.svg", dependencies=guard)
    async def chart_backtest():
        bt = state.backtest()
        from . import charts
        panels = []
        if bt.get("available"):
            if bt.get("curve"):
                panels.append(charts.line_chart(
                    [{"name": "cumulative PnL", "values": bt["curve"], "color": charts.GREEN}],
                    title="Walk-forward backtest (1-unit flat stakes)", zero_line=True,
                    y_label="units", width=720, height=260))
            if bt.get("calibration"):
                panels.append(charts.scatter(
                    [(c["predicted"], c["observed"], c["n"]) for c in bt["calibration"]],
                    title="Calibration: home win", x_label="model probability",
                    y_label="observed", width=520, height=360))
        svg = charts.dashboard(panels) if panels else charts.empty_chart(bt.get("reason") or "No backtest data")
        return Response(svg, media_type="image/svg+xml",
                        headers={"Cache-Control": "no-store"})

    @router.get("/analysis/{event_id}", dependencies=guard)
    async def analyse(event_id: str):
        ev = state.store.get(event_id)
        if not ev:
            raise HTTPException(404, "event not found")
        prepared = state.dataset()
        bt = state.backtest() if len(prepared["rows"]) >= 150 else {"available": False}
        report = await run_in_threadpool(deep.analyse_event, state.store, cfg, ev,
                                         prepared, state.modelset(), bt)
        out = dict(report)
        out["backtest"] = _compact_backtest(bt)
        out["charts"] = {"dashboard": f"/api/charts/{ev.id}.svg",
                         "ledger": "/api/charts/ledger.svg",
                         "backtest": "/api/charts/backtest.svg"}
        return out

    @router.get("/charts/{event_id}.svg", dependencies=guard)
    async def chart_event(event_id: str):
        ev = state.store.get(event_id)
        if not ev:
            raise HTTPException(404, "event not found")
        prepared = state.dataset()
        bt = state.backtest() if len(prepared["rows"]) >= 150 else {"available": False}
        report = await run_in_threadpool(deep.analyse_event, state.store, cfg, ev,
                                         prepared, state.modelset(), bt)
        svg = await run_in_threadpool(deep.render_charts, report, bt)
        return Response(svg, media_type="image/svg+xml",
                        headers={"Cache-Control": "no-store"})

    # ---- analysis -------------------------------------------------------
    @router.post("/scan", dependencies=guard)
    async def run_scan(body: ScanIn | None = None):
        all_events = state.store.events()
        if not all_events:
            raise HTTPException(409, "no events stored; add odds first")
        b = body or ScanIn()
        scan_fields = {"min_edge", "max_odds", "max_disagreement", "kelly_mult", "sim_n"}
        overrides = {k: v for k, v in b.model_dump().items()
                     if k in scan_fields and v is not None}
        events = leagues.filter_events(all_events, scope=b.scope, categories=b.categories,
                                       sources=b.sources, sports=b.sports)
        runs = dataclasses.replace(cfg, **overrides)
        res = await run_in_threadpool(scan, runs, events)
        state.last_scan_raw = res
        out = dict(result_payload(res, cfg))
        out.update({
            "scope": b.scope or "normal",
            "categories": sorted(leagues.resolve_categories(b.scope, b.categories)),
            "sources": sorted(leagues.resolve_sources(b.sources)),
            "sports": b.sports or [],
            "events_total": len(all_events),
            "events_analysed": len(events),
            "events_filtered": len(all_events) - len(events),
        })
        state.last_scan = out
        return state.last_scan

    @router.get("/scan/last", dependencies=guard)
    async def last_scan():
        return state.last_scan

    @router.post("/events/{event_id}/research", dependencies=guard)
    async def research_event(event_id: str, body: ResearchIn | None = None):
        b = body or ResearchIn()
        ev = state.store.get(event_id)
        if not ev:
            raise HTTPException(404, "event not found")
        analysis = analyze_event(ev, cfg, load_strengths(cfg))
        if not analysis:
            raise HTTPException(409, "event needs at least two outcomes across its books")
        market = {r["outcome"]: r["market_p"] for r in analysis["rows"]}
        ctx = ""
        if b.use_news and cfg.news_enabled:
            ctx = await run_in_threadpool(news, f"{ev.home} {ev.away}", 8, cfg.news_locale)
        llm = state.llm(b.profile)

        def work():
            res = research(llm, ev, ctx, market)
            repriced = analyze_event(ev, cfg, load_strengths(cfg), tilt_from_research(res))
            return res, repriced

        try:
            res, repriced = await run_in_threadpool(work)
        except LLMError as ex:
            raise HTTPException(502, f"LLM error: {ex}") from ex
        return {"event": event_payload(ev, cfg), "profile": b.profile or state.llm_name,
                "confidence": res["confidence"], "notes": res["notes"],
                "context": ctx, "market": market,
                "before": analysis_payload(analysis, cfg),
                "after": analysis_payload(repriced, cfg) if repriced else None}

    # ---- calculators ----------------------------------------------------
    @router.post("/arbitrage", dependencies=guard)
    async def calc_arbitrage(body: ArbIn):
        arb = arbitrage(body.odds)
        if not arb:
            overround = sum(1 / o for o in body.odds) - 1
            return {"arb": None, "overround": round(overround, 4),
                    "message": "no sure bet: implied probabilities sum to >= 100%"}
        return {"arb": {"profit_pct": round(arb["profit_pct"], 3),
                        "stake_shares": [round(s, 5) for s in arb["stake_shares"]]}}

    @router.post("/kelly", dependencies=guard)
    async def calc_kelly(body: KellyIn):
        full = kelly_fraction(body.p, body.odds)
        stake = min(full * body.fraction, 0.1) * body.bankroll
        return {"full_kelly": round(full, 5), "fraction": body.fraction,
                "ev": round(expected_value(body.p, body.odds), 5),
                "stake": round(stake, 2),
                "note": "fractional Kelly; capped at 10% of bankroll"}

    @router.post("/simulate", dependencies=guard)
    async def run_simulation(body: SimIn):
        res = await run_in_threadpool(
            simulate, [b.model_dump() for b in body.bets], body.n)
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in res.items()}

    @router.post("/predict", dependencies=guard)
    async def predict(body: PredictIn):
        res = await run_in_threadpool(predict_football, cfg, body.home, body.away)
        if not res:
            raise HTTPException(409, "no results.csv, or one of the teams is not in it")
        return res

    # ---- LLM ------------------------------------------------------------
    @router.get("/llm", dependencies=guard)
    async def llm_profiles():
        return {"active": state.llm_name,
                "profiles": [profile_meta(n, p) for n, p in state.profiles.items()]}

    @router.post("/llm/select", dependencies=guard)
    async def llm_select(name: str = Query(...)):
        if name not in state.profiles:
            raise HTTPException(404, "unknown profile")
        state.llm_name = name
        return {"active": state.llm_name}

    @router.post("/llm/{name}/test", dependencies=guard)
    async def llm_test(name: str):
        llm = state.llm(name)
        try:
            return await run_in_threadpool(llm.ping)
        except LLMError as ex:
            raise HTTPException(502, str(ex)) from ex

    # ---- paper ledger ---------------------------------------------------
    @router.get("/ledger", dependencies=guard)
    async def ledger(status: str | None = None, limit: int = Query(default=50, ge=1, le=500)):
        return {"bets": state.ledger.list(limit, status), "bankroll": state.ledger.bankroll()}

    @router.post("/bets", dependencies=guard)
    async def place_bet(body: BetIn):
        ev = state.store.get(body.event_id)
        if not ev:
            raise HTTPException(404, "event not found")
        p, market_p, model_p = body.p, body.market_p, body.model_p
        legacy_row = None
        if p is None or market_p is None or model_p is None:
            analysis = analyze_event(ev, cfg, load_strengths(cfg))
            legacy_row = next((r for r in (analysis or {}).get("rows", [])
                               if r["outcome"] == body.outcome), None)
            if p is None:
                if not legacy_row:
                    raise HTTPException(409, "could not price that outcome")
                p = legacy_row["p"]
        if market_p is None or model_p is None:
            # Prefer the deep-analysis ensemble (Dixon-Coles + Poisson GLM, devigged market);
            # fall back to the legacy scan row when there is not enough history yet.
            deep_row = None
            try:
                prepared = await run_in_threadpool(state.dataset)
                modelset = await run_in_threadpool(state.modelset)
                report = await run_in_threadpool(
                    deep.analyse_event, state.store, cfg, ev, prepared, modelset, None)
                deep_row = next((r for r in report.get("outcomes", [])
                                 if r["outcome"] == body.outcome), None)
            except Exception:  # noqa: BLE001
                deep_row = None
            src = deep_row or legacy_row or {}
            if market_p is None:
                market_p = src.get("market_p")
            if model_p is None:
                model_p = src.get("model_p")
        bet_id = state.ledger.place(
            ev.label, body.outcome, body.book, body.odds, body.stake, p,
            event_id=ev.id, league=ev.league, sport=ev.sport, home=ev.home, away=ev.away,
            event_start=ev.start, market_p=market_p, model_p=model_p)
        hf_data.request_backup()
        return {"id": bet_id, "bet": state.ledger.get(bet_id)}

    @router.post("/bets/auto-settle", dependencies=guard)
    async def auto_settle_bets():
        settled = await run_in_threadpool(state.ledger.auto_settle, state.store)
        if settled:
            hf_data.request_backup()
        return {"settled": len(settled), "bets": settled, "verification": state.ledger.verification()}

    @router.patch("/bets/{bet_id}", dependencies=guard)
    async def update_bet(bet_id: int, body: BetUpdateIn):
        changes = body.model_dump(exclude_unset=True)
        if not changes:
            raise HTTPException(400, "no fields to update")
        try:
            bet = state.ledger.update(bet_id, changes)
        except ValueError as ex:
            raise HTTPException(400, str(ex)) from ex
        if bet is None:
            raise HTTPException(404, "bet not found")
        hf_data.request_backup()
        return {"id": bet_id, "bet": bet, "bankroll": state.ledger.bankroll()}

    @router.delete("/bets/{bet_id}", dependencies=guard)
    async def delete_bet(bet_id: int):
        if not state.ledger.delete(bet_id):
            raise HTTPException(404, "bet not found")
        hf_data.request_backup()
        return {"ok": True, "id": bet_id, "bankroll": state.ledger.bankroll()}

    @router.post("/bets/{bet_id}/settle", dependencies=guard)
    async def settle_bet(bet_id: int, body: SettleIn):
        pnl = state.ledger.settle(bet_id, body.result, score=body.score,
                                  odds_close=body.odds_close, source="manual")
        if pnl is None:
            raise HTTPException(404, "unknown or already settled bet")
        hf_data.request_backup()
        return {"id": bet_id, "pnl": round(pnl, 2), "bankroll": state.ledger.bankroll(),
                "bet": state.ledger.get(bet_id)}

    @router.get("/stats", dependencies=guard)
    async def stats():
        s = state.ledger.stats()
        ci = bootstrap_ci(state.ledger.pnls())
        s["pnl_95ci"] = {"lo": round(ci["lo"], 2), "hi": round(ci["hi"], 2),
                         "mean": round(ci["mean"], 2), "n": ci["n"]}
        return s

    @router.post("/reset", dependencies=guard)
    async def reset():
        state.ledger.reset()
        hf_data.request_backup()
        return {"ok": True}

    return router
