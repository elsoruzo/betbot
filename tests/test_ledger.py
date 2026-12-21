import sqlite3

import pytest

from betbot import ledger as ledger_mod
from betbot.ledger import Ledger
from betbot.store import Store


def test_legacy_schema_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE bets(id INTEGER PRIMARY KEY, ts REAL, event TEXT, outcome TEXT,
        book TEXT, odds REAL, stake REAL, p REAL, status TEXT DEFAULT 'open', pnl REAL DEFAULT 0)""")
    con.execute("INSERT INTO bets(ts,event,outcome,book,odds,stake,p,status,pnl) "
                "VALUES(1,'A - B','home','x',2.0,10,0.5,'win',10)")
    con.commit()
    con.close()
    lg = Ledger(str(path), 1000)
    row = lg.get(1)
    assert row["event_id"] is None
    assert row["expected_pnl"] == pytest.approx(0.0)
    assert lg.stats()["settled"] == 1
    # Old positional place() signature keeps working.
    bid = lg.place("C - D", "away", "x", 3.0, 5, 0.4)
    assert lg.get(bid)["expected_pnl"] == pytest.approx(5 * (0.4 * 3.0 - 1))
    assert lg.get(bid)["status"] == "open"


def test_auto_settle_matches_results_and_computes_clv(tmp_path):
    store = Store(str(tmp_path / "store.db"))
    store.import_results([{
        "date": "2026-12-20", "league": "E0", "home": "Arsenal", "away": "Chelsea",
        "hg": 2, "ag": 1, "oh": 1.80, "od": 3.60, "oa": 4.20, "book": "bet365"}])
    lg = Ledger(str(tmp_path / "ledger.db"), 1000)
    bid = lg.place("Arsenal - Chelsea", "home", "winline", 1.95, 10, 0.58,
                   event_id="e1", league="E0", sport="football", home="Arsenal",
                   away="Chelsea", event_start="2026-12-20T15:00:00+00:00",
                   market_p=0.54, model_p=0.60)
    # A second bet on the same result, but far away in time: must not be settled.
    other = lg.place("Arsenal - Chelsea", "home", "winline", 1.95, 10, 0.58,
                     event_id="e2", home="Arsenal", away="Chelsea",
                     event_start="2026-10-01T15:00:00+00:00")
    # A bet for a different fixture stays open.
    far = lg.place("Leeds - Everton", "home", "winline", 2.1, 10, 0.5,
                   event_id="e3", home="Leeds", away="Everton",
                   event_start="2026-12-20T15:00:00+00:00")
    settled = lg.auto_settle(store)
    assert [s["id"] for s in settled] == [bid]
    s = settled[0]
    assert s["result"] == "win" and s["score"] == "2:1"
    assert s["odds_close"] == 1.80
    assert s["clv"] == pytest.approx(1.95 / 1.80 - 1, abs=1e-4)
    row = lg.get(bid)
    assert row["status"] == "win" and row["pnl"] == pytest.approx(9.5)
    assert row["settle_source"] == "auto:results" and row["settled_ts"]
    assert lg.get(other)["status"] == "open" and lg.get(far)["status"] == "open"
    assert lg.auto_settle(store) == []


def test_update_and_delete_paper_bet(tmp_path):
    lg = Ledger(str(tmp_path / "ledger.db"), 1000)
    bid = lg.place("Arsenal - Chelsea", "home", "winline", 2.0, 10, 0.5,
                   event_start="2026-12-20T15:00:00Z", market_p=0.48, model_p=0.55)
    # Edit an open bet: derived expected_pnl follows odds/stake/p; PnL stays 0.
    row = lg.update(bid, {"odds": 2.5, "stake": 20, "p": 0.6, "outcome": "away",
                          "book": "fonbet", "market_p": 0.5, "model_p": 0.62,
                          "event_start": "2026-12-21T18:00:00Z"})
    assert row["outcome"] == "away" and row["book"] == "fonbet"
    assert row["odds"] == pytest.approx(2.5) and row["stake"] == pytest.approx(20)
    assert row["p"] == pytest.approx(0.6) and row["model_p"] == pytest.approx(0.62)
    assert row["expected_pnl"] == pytest.approx(20 * (0.6 * 2.5 - 1))
    assert row["status"] == "open" and row["pnl"] == pytest.approx(0.0)
    assert row["event_start"] == "2026-12-21T18:00:00Z" and row["clv"] is None
    # Settle it, then fix the result and closing odds through the same edit path.
    lg.settle(bid, "lose", score="0:1", odds_close=2.2)
    assert lg.get(bid)["pnl"] == pytest.approx(-20.0)
    fixed = lg.update(bid, {"result": "win", "score": "3:1", "odds_close": 2.0})
    assert fixed["status"] == "win" and fixed["score"] == "3:1"
    assert fixed["pnl"] == pytest.approx(20 * (2.5 - 1))
    assert fixed["clv"] == pytest.approx(2.5 / 2.0 - 1)
    assert fixed["settle_source"] == "manual:edit"
    # Changing the price of a settled bet recalculates PnL and CLV.
    repriced = lg.update(bid, {"odds": 3.0})
    assert repriced["pnl"] == pytest.approx(40.0)
    assert repriced["clv"] == pytest.approx(3.0 / 2.0 - 1)
    assert repriced["expected_pnl"] == pytest.approx(20 * (0.6 * 3.0 - 1))
    # Clearing a probability or closing odds resets derived fields.
    cleared = lg.update(bid, {"market_p": None, "odds_close": None})
    assert cleared["market_p"] is None and cleared["clv"] is None
    # Validation leaves the stored row untouched.
    for bad in ({"odds": 0.5}, {"stake": -1}, {"outcome": "over"}, {"p": 1.2},
                {"result": "push"}, {"book": "  "}, {"nope": 1}):
        with pytest.raises(ValueError):
            lg.update(bid, bad)
    assert lg.get(bid)["odds"] == pytest.approx(3.0)
    assert lg.update(99999, {"odds": 2.0}) is None
    # Delete removes the row; a second delete reports nothing removed.
    assert lg.delete(bid) is True
    assert lg.get(bid) is None
    assert lg.delete(bid) is False
    assert lg.stats()["settled"] == 0


def test_fuzzy_team_names_are_conservative():
    assert ledger_mod._name_match("Man United", "Manchester United")
    assert ledger_mod._name_match("Arsenal", "Arsenal FC")
    assert not ledger_mod._name_match("Arsenal", "Arsenal de Sarandi")
    assert not ledger_mod._name_match("Manchester City", "Manchester United")
    assert not ledger_mod._name_match("Manchester United", "Newcastle United")


def test_verification_metrics(tmp_path):
    lg = Ledger(str(tmp_path / "ledger.db"), 1000)
    # 4 resolved bets: p=0.5, odds 2.0 -> expected PnL 0; two wins, two losses.
    b1 = lg.place("A - B", "home", "x", 2.0, 10, 0.5, market_p=0.52, model_p=0.55)
    b2 = lg.place("C - D", "home", "x", 2.0, 10, 0.5, market_p=0.52, model_p=0.55)
    b3 = lg.place("E - F", "home", "x", 2.0, 10, 0.5, market_p=0.52, model_p=0.55)
    b4 = lg.place("G - H", "home", "x", 2.0, 10, 0.5, market_p=0.52, model_p=0.55)
    lg.settle(b1, "win", score="1:0", odds_close=1.9)
    lg.settle(b2, "win", score="2:0", odds_close=2.1)
    lg.settle(b3, "lose", score="0:1", odds_close=2.2)
    lg.settle(b4, "lose", score="0:2")
    v = lg.verification()
    assert v["n"] == 4 and v["wins"] == 2 and v["hit_rate"] == 0.5
    assert v["mean_p"] == pytest.approx(0.5)
    assert v["expected_wins"] == pytest.approx(2.0)
    assert v["calibration_gap"] == pytest.approx(0.0)
    assert v["pnl"] == pytest.approx(0.0) and v["roi"] == pytest.approx(0.0)
    assert v["expected_pnl"] == pytest.approx(0.0)
    assert v["brier"] == pytest.approx(0.25)
    assert v["logloss"] == pytest.approx(0.693147, abs=1e-5)
    assert v["ece"] == pytest.approx(0.0)
    assert v["clv"]["n"] == 3
    assert v["clv"]["beat_close_rate"] == pytest.approx(1 / 3, abs=1e-6)
    assert v["by_outcome"]["home"]["n"] == 4
    assert v["assessment"]["level"] == "insufficient"
    assert v["market"]["n"] == 4 and v["model"]["n"] == 4
    st = lg.stats()
    assert st["settled"] == 4 and st["wins"] == 2
    assert st["verification"]["n"] == 4
    # Calibration gap is detected on a larger biased sample.
    lg2 = Ledger(str(tmp_path / "ledger2.db"), 1000)
    for i in range(40):
        bid = lg2.place(f"T{i} - U{i}", "home", "x", 2.0, 10, 0.7)
        lg2.settle(bid, "win" if i < 16 else "lose")
    v2 = lg2.verification()
    assert v2["assessment"]["calibration"] == "overconfident"
    assert v2["n"] == 40 and v2["hit_rate"] == pytest.approx(0.4)
