import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from betbot.api import AppState, make_router, telegram_user
from betbot.config import Config
from betbot.ledger import Ledger
from betbot.odds import Event, load_csv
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


def test_paper_bet_auto_settles_from_imported_results(tmp_path):
    client, _, _ = build(tmp_path)
    with client:
        added = client.post("/api/events", json={
            "id": "ars-che", "sport": "football", "league": "E0",
            "home": "Arsenal", "away": "Chelsea", "start": "2026-12-20T15:00:00+00:00",
            "odds": [{"book": "winline", "home": 2.1, "draw": 3.4, "away": 3.6},
                     {"book": "pinnacle", "home": 2.0, "draw": 3.5, "away": 3.8}]})
        assert added.status_code == 200, added.text
        placed = client.post("/api/bets", json={
            "event_id": "ars-che", "outcome": "home", "odds": 2.1, "stake": 10,
            "book": "winline"})
        assert placed.status_code == 200, placed.text
        bet = placed.json()["bet"]
        assert bet["event_id"] == "ars-che" and bet["home"] == "Arsenal"
        assert bet["p"] is not None and bet["market_p"] is not None
        assert bet["expected_pnl"] is not None
        csv = ("date,league,home,away,hg,ag,oh,od,oa,book\n"
               "2026-12-20,E0,Arsenal,Chelsea,2,1,1.90,3.60,4.20,bet365\n")
        imported = client.post("/api/data/import", json={"csv": csv})
        assert imported.status_code == 200, imported.text
        settled = imported.json()["auto_settled"]
        assert len(settled) == 1 and settled[0]["result"] == "win"
        assert settled[0]["clv"] == pytest.approx(2.1 / 1.90 - 1, abs=1e-4)
        stats = client.get("/api/stats").json()
        assert stats["settled"] == 1 and stats["wins"] == 1
        v = stats["verification"]
        assert v["n"] == 1 and v["clv"]["n"] == 1
        assert v["brier"] is not None and v["ece"] is not None
        assert client.post("/api/bets/auto-settle").json()["settled"] == 0


def test_patch_and_delete_paper_bet(tmp_path):
    client, _, _ = build(tmp_path, password="s3cret")
    h = {"X-App-Password": "s3cret"}
    with client:
        scan = client.post("/api/scan", json={}, headers=h).json()
        bet = scan["bets"][0]
        assert "start" in bet and "league" in bet
        placed = client.post("/api/bets", json={
            "event_id": bet["event_id"], "outcome": bet["outcome"],
            "odds": bet["odds"], "stake": 10, "book": bet["book"]}, headers=h)
        assert placed.status_code == 200, placed.text
        bet_id = placed.json()["id"]
        # Auth guard covers the new mutation routes too.
        assert client.patch(f"/api/bets/{bet_id}", json={"stake": 5}).status_code == 401
        assert client.delete(f"/api/bets/{bet_id}").status_code == 401
        edited = client.patch(f"/api/bets/{bet_id}", json={
            "stake": 25, "odds": 2.4, "outcome": "away", "book": "fonbet"}, headers=h)
        assert edited.status_code == 200, edited.text
        row = edited.json()["bet"]
        assert row["stake"] == pytest.approx(25) and row["odds"] == pytest.approx(2.4)
        assert row["outcome"] == "away" and row["book"] == "fonbet"
        assert row["expected_pnl"] == pytest.approx(25 * (row["p"] * 2.4 - 1))
        assert row["status"] == "open" and row["pnl"] == pytest.approx(0.0)
        # Settle through the edit endpoint and verify stats follow.
        settled = client.patch(f"/api/bets/{bet_id}", json={
            "result": "win", "score": "1:0", "odds_close": 2.0}, headers=h)
        assert settled.status_code == 200, settled.text
        row = settled.json()["bet"]
        assert row["status"] == "win" and row["pnl"] == pytest.approx(25 * 1.4)
        assert row["clv"] == pytest.approx(2.4 / 2.0 - 1)
        stats = client.get("/api/stats", headers=h).json()
        assert stats["settled"] == 1 and stats["wins"] == 1
        assert stats["pnl"] == pytest.approx(35.0)
        # Bad payloads are rejected without changing the bet.
        assert client.patch(f"/api/bets/{bet_id}", json={"odds": 0.5}, headers=h).status_code == 422
        assert client.patch(f"/api/bets/{bet_id}", json={"book": "   "}, headers=h).status_code == 400
        assert client.patch(f"/api/bets/{bet_id}", json={}, headers=h).status_code == 400
        assert client.patch("/api/bets/99999", json={"stake": 5}, headers=h).status_code == 404
        assert client.get(f"/api/ledger?status=win", headers=h).json()["bets"][0]["stake"] == pytest.approx(25)
        # Delete removes the bet and updates the ledger/bankroll.
        gone = client.delete(f"/api/bets/{bet_id}", headers=h)
        assert gone.status_code == 200 and gone.json()["ok"] is True
        assert gone.json()["bankroll"]["balance"] == pytest.approx(1000.0)
        assert client.delete(f"/api/bets/{bet_id}", headers=h).status_code == 404
        assert client.get("/api/ledger", headers=h).json()["bets"] == []
        assert client.get("/api/stats", headers=h).json()["settled"] == 0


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


def test_taxonomy_filters_events_and_data(tmp_path):
    client, store, _ = build(tmp_path)
    with client:
        config = client.get("/api/config").json()
        assert config["default_scope"] == "normal"
        assert config["default_categories"] == ["top", "pro", "manual"]
        assert [c["id"] for c in config["categories"]][:3] == ["top", "pro", "manual"]
        srcs = {s["id"]: s for s in config["sources"]}
        assert {"winline", "fonbet", "the-odds-api", "csv", "manual"} <= set(srcs)
        assert srcs["winline"]["site"] == "https://winline.ru"

        # sample CSV events: top leagues, csv source
        listed = client.get("/api/events").json()
        assert listed["count"] == listed["total"] == 3
        assert all(e["category"] == "top" and e["source"] == "csv"
                   for e in listed["events"])

        # feed event outside the normal scope, hockey top event, and manual entry
        store.upsert(Event("w1", "football", "Терсера", "A", "B", "2026-12-18T12:00:00Z",
                           {"winline": {"home": 2.0, "draw": 3.2, "away": 3.6}},
                           source="winline", country="Испания"))
        store.upsert(Event("w2", "hockey", "КХЛ", "SKA", "CSKA", "2026-12-17T17:00:00Z",
                           {"winline": {"home": 2.1, "draw": 4.0, "away": 3.0}},
                           source="winline", country="Россия"))
        added = client.post("/api/events", json={
            "home": "Zenit", "away": "Spartak", "league": "Custom", "sport": "football",
            "start": "2026-12-21T18:00:00Z",
            "odds": [{"book": "fonbet", "home": 2.4, "draw": 3.3, "away": 3.1}]})
        assert added.status_code == 200, added.text
        ev = added.json()["event"]
        assert (ev["category"], ev["source"], ev["source_site"]) == ("manual", "manual", "")
        assert ev["source_name"] == "Manual entry"

        normal = client.get("/api/events", params={"scope": "normal"}).json()
        assert normal["total"] == 6 and normal["count"] == 5
        assert "w1" not in {e["id"] for e in normal["events"]}
        assert normal["filters"]["sort"] == "start"
        cats = {c["id"]: c["count"] for c in normal["summary"]["categories"]}
        assert cats["top"] == 4 and cats["manual"] == 1
        assert cats["lower"] == 0

        lower = client.get("/api/events", params={"scope": "lower"}).json()
        assert [e["id"] for e in lower["events"]] == ["w1"]
        assert lower["events"][0]["category_name"] == "Lower divisions"
        assert lower["events"][0]["source_site"] == "https://winline.ru"
        assert client.get("/api/events", params={"scope": "all"}).json()["count"] == 6
        assert client.get("/api/events", params={"category": "lower"}).json()["count"] == 1
        src = client.get("/api/events", params={"sources": "winline"}).json()
        assert {e["id"] for e in src["events"]} == {"w1", "w2"}
        assert client.get("/api/events", params={"source": "csv", "scope": "all"}).json()["count"] == 3
        sport = client.get("/api/events", params={"scope": "all", "sport": "hockey"}).json()
        assert [e["id"] for e in sport["events"]] == ["w2"]
        country = client.get("/api/events", params={"scope": "all", "country": "Испания"}).json()
        assert [e["id"] for e in country["events"]] == ["w1"]
        searched = client.get("/api/events", params={"scope": "all", "q": "терсера"}).json()
        assert [e["id"] for e in searched["events"]] == ["w1"]

        data = client.get("/api/data").json()
        assert len(data["categories"]) == 9 and data["event_sources"]


def test_scan_and_top_filter_by_scope(tmp_path):
    client, store, _ = build(tmp_path)
    with client:
        store.upsert(Event("w1", "football", "Терсера", "A", "B", "2026-12-18T12:00:00Z",
                           {"winline": {"home": 2.0, "draw": 3.2, "away": 3.6}},
                           source="winline", country="Испания"))
        default = client.post("/api/scan", json={})
        assert default.status_code == 200, default.text
        d = default.json()
        assert d["scope"] == "normal"
        assert d["categories"] == ["manual", "pro", "top"]
        assert d["events_total"] == 4 and d["events_analysed"] == 3 and d["events_filtered"] == 1
        assert d["arbs"], "sample arb should survive the default normal scope"

        every = client.post("/api/scan", json={"scope": "all"}).json()
        assert every["events_analysed"] == 4 and every["events_filtered"] == 0
        assert client.get("/api/scan/last").json()["scope"] == "all"

        lower = client.post("/api/scan", json={"scope": "lower"}).json()
        assert lower["events_analysed"] == 1 and lower["categories"] == ["lower"]
        assert not lower["arbs"] and [a["event"]["id"] for a in lower["analyses"]] == ["w1"]

        by_source = client.post("/api/scan", json={"scope": "all", "sources": ["winline"]}).json()
        assert by_source["events_analysed"] == 1 and by_source["sources"] == ["winline"]
        by_sport = client.post("/api/scan", json={"scope": "all", "sports": ["tennis"]}).json()
        assert by_sport["events_analysed"] == 1

        top_default = client.get("/api/top").json()
        assert top_default["scope"] == "normal"
        assert top_default["events_total"] == 4 and top_default["events_analysed"] == 3
        top_all = client.get("/api/top", params={"scope": "all"}).json()
        assert top_all["events_analysed"] == 4
        top_lower = client.get("/api/top", params={"scope": "lower"}).json()
        assert top_lower["events_analysed"] == 1 and top_lower["categories"] == ["lower"]
