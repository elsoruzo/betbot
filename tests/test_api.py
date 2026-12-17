import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient

from betbot.api import AppState, make_router, telegram_user
from betbot.config import Config
from betbot.ledger import Ledger
from betbot.odds import load_csv
from betbot.store import Store


def build_full(tmp_path, password="", tg_token=""):
    cfg = Config()
    cfg.store_path = str(tmp_path / "events.db")
    cfg.db_path = str(tmp_path / "ledger.db")
    cfg.results_csv = str(tmp_path / "missing.csv")
    cfg.llm_profiles = str(tmp_path / "missing.json")
    cfg.app_password = password
    cfg.api_token = ""
    cfg.tg_token = tg_token
    cfg.tg_allowed = []
    cfg.target_books = ["fonbet", "winline"]
    store = Store(cfg.store_path)
    for ev in load_csv("sample_odds.csv"):
        store.upsert(ev)
    ledger = Ledger(cfg.db_path, 1000)
    state = AppState(cfg, store, ledger)
    app = FastAPI()
    app.include_router(make_router(state))
    return TestClient(app), store, ledger, cfg


def build(tmp_path, password=""):
    client, store, ledger, _cfg = build_full(tmp_path, password)
    return client, store, ledger


def make_init_data(token, user, auth_date=None):
    pairs = {
        "auth_date": str(int(auth_date if auth_date is not None else time.time())),
        "query_id": "AAE-test",
        "user": json.dumps(user, separators=(",", ":")),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def test_scan_finds_the_sample_arb(tmp_path):
    client, _, _ = build(tmp_path)
    with client:
        assert client.get("/api/scan/last").json() is None
        r = client.post("/api/scan", json={})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["arbs"], data
        assert data["arbs"][0]["arb"]["profit_pct"] > 1.9
        assert data["analyses"]


def test_add_event_requires_two_outcomes(tmp_path):
    client, store, _ = build(tmp_path)
    with client:
        bad = client.post("/api/events", json={
            "home": "A", "away": "B", "odds": [{"book": "x", "home": 2.0}]})
        assert bad.status_code == 400
        good = client.post("/api/events", json={
            "home": "A", "away": "B", "odds": [{"book": "x", "home": 2.0, "away": 2.0}]})
        assert good.status_code == 200 and store.get("a-b")


def test_paper_bet_and_settle(tmp_path):
    client, _, _ = build(tmp_path)
    with client:
        scan = client.post("/api/scan", json={}).json()
        bet = scan["bets"][0]
        placed = client.post("/api/bets", json={
            "event_id": bet["event_id"], "outcome": bet["outcome"],
            "odds": bet["odds"], "stake": 10, "book": bet["book"]})
        assert placed.status_code == 200, placed.text
        bet_id = placed.json()["id"]
        settled = client.post(f"/api/bets/{bet_id}/settle", json={"result": "win"})
        assert settled.status_code == 200
        assert settled.json()["pnl"] > 0
        stats = client.get("/api/stats").json()
        assert stats["settled"] == 1 and stats["wins"] == 1


def test_auth(tmp_path):
    client, _, _ = build(tmp_path, password="s3cret")
    with client:
        assert client.get("/api/events").status_code == 401
        ok = client.get("/api/events", headers={"X-App-Password": "s3cret"})
        assert ok.status_code == 200
        assert client.get("/api/health").status_code == 200


def test_telegram_init_data_auth(tmp_path):
    token = "123456:TESTTOKEN"
    client, _, _, _cfg = build_full(tmp_path, password="s3cret", tg_token=token)
    user = {"id": 42, "first_name": "Ivan", "language_code": "ru"}
    init = make_init_data(token, user)
    assert telegram_user(init, token)["id"] == 42
    assert telegram_user(init, "wrong-token") is None
    assert telegram_user(make_init_data(token, user, auth_date=time.time() - 90000), token) is None
    with client:
        assert client.get("/api/events", headers={"X-Telegram-Init-Data": init}).status_code == 200
        bad = client.get("/api/events", headers={"X-Telegram-Init-Data": init.replace("42", "43")})
        assert bad.status_code == 401
        # raw (not URL-decoded) initData must not authenticate
        assert client.get("/api/events", headers={"X-Telegram-Init-Data": "auth_date=1&user=%7B%7D&hash=deadbeef"}).status_code == 401


def test_analysis_endpoints(tmp_path):
    client, store, _ = build(tmp_path)
    with client:
        data = client.get("/api/data").json()
        assert data["results"] == 0 and data["sources"]
        assert client.get("/api/top").status_code == 200
        bt = client.get("/api/backtest").json()
        assert bt["available"] is False
        event = next(e for e in store.events()
                     if {"home", "draw", "away"} <= set(next(iter(e.books.values()))))
        report = client.get(f"/api/analysis/{event.id}")
        assert report.status_code == 200, report.text
        assert report.json()["outcomes"]
        assert report.json()["backtest"]["available"] is False
        svg = client.get(f"/api/charts/{event.id}.svg")
        assert svg.status_code == 200
        assert svg.headers["content-type"].startswith("image/svg+xml")
        assert svg.text.startswith("<svg")
        assert client.get("/api/analysis/nope").status_code == 404


def test_import_and_clear_results(tmp_path):
    client, store, _ = build(tmp_path)
    with client:
        csv = ("date,league,home,away,hg,ag,oh,od,oa\n"
               "2025-01-01,Test,A,B,1,0,1.90,3.40,4.20\n")
        imported = client.post("/api/data/import", json={"csv": csv})
        assert imported.status_code == 200, imported.text
        assert imported.json()["imported"] == 1
        assert client.get("/api/data").json()["results"] == 1
        assert client.delete("/api/data/results").status_code == 200
        assert store.result_count() == 0
