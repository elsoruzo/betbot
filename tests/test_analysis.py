"""Deterministic checks for the regression/analysis layer on synthetic football data."""

import math
import random
import xml.etree.ElementTree as ET

import pytest

from betbot import analysis, charts, datacollect
from betbot.config import Config
from betbot.models import match_probs
from betbot.odds import Event
from betbot.store import Store


def _poisson(rng, lam):
    k, p, target = 0, 1.0, math.exp(-lam)
    while True:
        p *= rng.random()
        if p <= target:
            return k
        k += 1


def synthetic_rows(n_teams=10, seasons=(2023, 2024, 2025)):
    rng = random.Random(7)
    teams = [f"Team {i}" for i in range(n_teams)]
    attack = {t: rng.uniform(0.8, 1.25) for t in teams}
    defence = {t: rng.uniform(0.8, 1.25) for t in teams}
    rows, day = [], 0
    for year in seasons:
        fixtures = [(h, a) for h in teams for a in teams if h != a]
        rng.shuffle(fixtures)
        for h, a in fixtures:
            day += 1
            lh = 1.30 * attack[h] * defence[a]
            la = 1.10 * attack[a] * defence[h]
            hg, ag = _poisson(rng, lh), _poisson(rng, la)
            fair = match_probs(lh, la)
            prices = [1 / max(fair[k], 1e-6) * 1.05 for k in ("home", "draw", "away")]
            rows.append({
                "date": f"{year}-{1 + day // 120:02d}-{1 + day % 28:02d}",
                "league": "Synthetic", "home": h, "away": a,
                "hg": hg, "ag": ag,
                "oh": round(prices[0], 2), "od": round(prices[1], 2),
                "oa": round(prices[2], 2), "book": "synth",
            })
    return rows


@pytest.fixture(scope="module")
def synthetic():
    rows = synthetic_rows()
    prepared = analysis.prepare(rows)
    models = analysis.fit_models(prepared["rows"], "Synthetic")
    return rows, prepared, models


def test_prepare_and_fit(synthetic):
    rows, prepared, models = synthetic
    assert len(prepared["rows"]) == len(rows)
    assert prepared["elo"]
    assert models["available"]
    assert models["n"] > 200
    assert 0 <= models["poisson"]["pseudo_r2"] <= 1
    for name in ("home_win", "over25", "btts"):
        model = models[name]
        assert 0.5 <= model["auc"] <= 1.0
        assert len(model["beta"]) == len(model["names"]) == 5


def test_predict_probabilities_and_intervals(synthetic):
    _, prepared, models = synthetic
    h, a = "Team 0", "Team 1"
    hf = analysis._form_snapshot(prepared["hist"][h], "2026-01-01")
    af = analysis._form_snapshot(prepared["hist"][a], "2026-01-01")
    features = {
        "elo_diff": (prepared["elo"][h] + analysis.HOME_ADV - prepared["elo"][a]) / 400.0,
        "form_diff": (hf["ppg"] - af["ppg"]) / 3.0,
        "gd_diff": (hf["gd"] - af["gd"]) / 3.0,
        "rest_diff": 0.0,
    }
    pred = analysis.predict(models, features)
    home, draw, away = (pred["probs"][k] for k in ("home", "draw", "away"))
    assert abs(home + draw + away - 1) < 1e-6
    assert 0 < home < 1 and 0 < draw < 1 and 0 < away < 1
    assert pred["expected_goals"]["home"] > 0
    for k in ("home", "draw", "away"):
        lo, hi = pred["intervals"][k]
        assert 0 <= lo < pred["probs"][k] < hi <= 1
    assert set(pred["binary"]) == {"home_win", "over25", "btts"}


def test_backtest_is_walk_forward_and_bounded(synthetic):
    rows, prepared, _ = synthetic
    bt = analysis.backtest(rows, prepared_rows=prepared["rows"])
    assert bt["available"]
    assert bt["matches"] >= 150
    assert bt["bets"] > 0
    assert -1.0 <= bt["roi"] <= 10.0
    assert bt["roi_ci"][0] <= bt["roi"] <= bt["roi_ci"][1]
    assert 0 <= bt["brier"] <= 1
    assert 0 <= bt["market_brier"] <= 1
    assert bt["curve"][0] == 0.0
    assert len(bt["curve"]) == bt["bets"] + 1
    assert all(b["ev"] > 0 for b in bt["bets_sample"])


def test_leave_one_out_fair_price(synthetic):
    """A book's own generous price must not move the fair probability used to judge it."""
    cfg = Config()
    cfg.target_books = ["fonbet"]
    fair = {"home": 0.50, "draw": 0.30, "away": 0.20}
    books = {
        "pinnacle": {k: round(1 / p * 1.04, 3) for k, p in fair.items()},
        "fonbet": {"home": 2.15, "draw": 1 / 0.30 * 0.96, "away": 1 / 0.20 * 0.96},
    }
    event = Event("x-y", "football", "Synthetic", "X", "Y", "2026-01-01", books)
    market = analysis._market_block(event, cfg)
    assert market["probs"]
    assert market["probs_ex"]["home"]["fonbet"] == pytest.approx(fair["home"], abs=0.01)
    assert market["probs_ex"]["draw"]["fonbet"] == pytest.approx(fair["draw"], abs=0.01)


def test_high_confidence_requires_positive_skill():
    _, label = analysis._confidence(200, 0.02, 0.0, -0.01, "flat")
    assert label != "high"
    _, good = analysis._confidence(200, 0.02, 0.0, 0.05, "flat")
    assert good == "high"


def test_technical_needs_two_snapshots(tmp_path):
    store = Store(str(tmp_path / "events.db"))
    cfg = Config()
    event = Event("a-b", "football", "Synthetic", "A", "B", "2026-01-01",
                  {"pinnacle": {"home": 2.0, "draw": 3.4, "away": 4.0}})
    store.upsert(event)
    first = analysis.technical(store, event)
    assert not first["available"]
    moved = Event("a-b", "football", "Synthetic", "A", "B", "2026-01-01",
                  {"pinnacle": {"home": 1.9, "draw": 3.5, "away": 4.2}})
    store.upsert(moved)
    second = analysis.technical(store, moved)
    assert second["available"]
    assert second["outcomes"]["home"]["drift_pct"] == pytest.approx(-5.0, abs=0.01)
    assert second["outcomes"]["home"]["trend"] in ("shortening", "drifting", "flat")
    store.close()


def test_ranking_and_charts(synthetic, tmp_path):
    rows, prepared, models = synthetic
    store = Store(str(tmp_path / "events.db"))
    store.import_results(rows)
    fair = match_probs(1.6, 0.9)
    books = {
        "pinnacle": {"home": round(1 / fair["home"] * 1.03, 2),
                     "draw": round(1 / fair["draw"] * 1.03, 2),
                     "away": round(1 / fair["away"] * 1.03, 2)},
        "bet365": {"home": round(1 / fair["home"] * 1.12, 2),
                   "draw": round(1 / fair["draw"] * 1.04, 2),
                   "away": round(1 / fair["away"] * 1.04, 2)},
    }
    event = Event("team-0-team-1", "football", "Synthetic", "Team 0", "Team 1",
                  "2026-06-01", books)
    store.upsert(event)
    cfg = Config()
    report = analysis.analyse_event(store, cfg, event, prepared, models, None)
    assert report["model"]
    assert report["conclusions"]
    assert len(report["outcomes"]) == 3
    svg = analysis.render_charts(report, None)
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")

    ranked = analysis.rank_events(store, cfg, prepared, limit=3,
                                  backtest_result={"available": False})
    assert ranked["picks"], ranked
    pick = ranked["picks"][0]
    assert pick["event"]["home"] == "Team 0"
    assert pick["ev"] > 0
    assert pick["reason"]
    assert pick["confidence_label"] in ("low", "medium", "high")

    svg = charts.bar_chart(["a", "b"], [{"name": "p", "values": [20, 80], "color": charts.ACCENT}],
                           title="t", max_value=100, suffix="%")
    ET.fromstring(svg)
    store.close()


def test_team_name_resolution_enables_model(tmp_path):
    """Winline Cyrillic names must resolve to the English history spelling."""
    names = {"Team 0": "Arsenal", "Team 1": "Chelsea", "Team 2": "Liverpool",
             "Team 3": "Tottenham", "Team 4": "Everton", "Team 5": "Fulham",
             "Team 6": "Brentford", "Team 7": "Newcastle", "Team 8": "Aston Villa",
             "Team 9": "Brighton"}
    rows = []
    for r in synthetic_rows():
        item = dict(r, league="England Premier League", home=names[r["home"]],
                    away=names[r["away"]])
        rows.append(item)
    store = Store(str(tmp_path / "events.db"))
    store.import_results(rows)
    cfg = Config()
    event = Event("ars-che", "football", "АПЛ", "Арсенал", "Челси", "2026-06-01",
                  {"winline": {"home": 2.10, "draw": 3.40, "away": 3.50}})
    store.upsert(event)
    prepared = analysis.prepare(store.results())
    assert prepared["team_league"]["Arsenal"] == "England Premier League"
    report = analysis.analyse_event(store, cfg, event, prepared)
    assert report["resolved"]["home"] == "Arsenal"
    assert report["resolved"]["away"] == "Chelsea"
    assert report["resolved"]["league"] == "England Premier League"
    assert report["model"] and report["model"]["dc"]
    assert all(o["model_p"] is not None for o in report["outcomes"])
    assert report["team"]["home"]["n"] > 0

    # An ambiguous league label with unknown clubs must not borrow another league.
    unknown = Event("bar-bla", "football", "Лига 1", "Барнсли", "Блэкпул", "2026-06-01",
                    {"winline": {"home": 2.40, "draw": 3.30, "away": 3.00}})
    report2 = analysis.analyse_event(store, cfg, unknown, prepared)
    assert report2["model"] is None
    assert report2["resolved"]["league"] == "Лига 1"
    assert all(o["model_p"] is None for o in report2["outcomes"])

    # Two known clubs from different leagues: the within-league models must not be
    # extrapolated across leagues, so a Champions League tie stays market-only.
    it_names = {"Team 0": "Inter", "Team 1": "Milan", "Team 2": "Juventus",
                "Team 3": "Napoli", "Team 4": "Roma", "Team 5": "Lazio",
                "Team 6": "Atalanta", "Team 7": "Fiorentina", "Team 8": "Bologna",
                "Team 9": "Torino"}
    store.import_results([dict(r, league="Italy Serie A", home=it_names[r["home"]],
                               away=it_names[r["away"]]) for r in synthetic_rows()])
    prepared2 = analysis.prepare(store.results())
    cross = Event("ars-mil", "football", "Лига Чемпионов", "Арсенал", "Милан", "2026-06-01",
                  {"winline": {"home": 2.20, "draw": 3.30, "away": 3.10}})
    report3 = analysis.analyse_event(store, cfg, cross, prepared2)
    assert report3["model"] is None
    assert report3["resolved"]["same_league"] is False
    assert report3["resolved"]["leagues"] == {"home": "England Premier League",
                                               "away": "Italy Serie A"}
    assert any("Cross-league" in c for c in report3["conclusions"])
    assert all(o["model_p"] is None for o in report3["outcomes"])
    store.close()


def test_teamnames_module():
    from betbot import teamnames
    known_teams = {"Arsenal", "Chelsea", "Man United", "Paris SG", "Inter"}
    known_leagues = {"England Premier League", "France Ligue 1", "Italy Serie A"}
    assert teamnames.resolve_team("Арсенал", known_teams) == "Arsenal"
    assert teamnames.resolve_team("Манчестер Юнайтед", known_teams) == "Man United"
    assert teamnames.resolve_team("ПСЖ", known_teams) == "Paris SG"
    assert teamnames.resolve_team("Интер М", known_teams) == "Inter"
    assert teamnames.resolve_team("Барнсли", known_teams) == "Барнсли"
    assert teamnames.resolve_league("АПЛ", known_leagues) == "England Premier League"
    assert teamnames.resolve_league("Серия A", known_leagues) == "Italy Serie A"
    assert teamnames.resolve_league("Лига 1", known_leagues) == "France Ligue 1"
    assert teamnames.resolve_league("Лига 2", known_leagues) == "Лига 2"


def test_csv_parser_and_result_import(tmp_path):
    csv_text = (
        "Date,Home,Away,HG,AG,League,PSCH,PSCD,PSCA\n"
        "2025-01-01,Alpha,Beta,2,1,Test,1.90,3.50,4.20\n"
        "broken line\n"
        "2025-01-02,Gamma,Delta,0,0,Test,2.40,3.10,3.30\n"
    )
    parsed = datacollect.parse_generic_csv(csv_text)
    assert len(parsed) == 2
    assert parsed[0]["home"] == "Alpha" and parsed[0]["hg"] == 2
    assert parsed[0]["oh"] == pytest.approx(1.90)
    store = Store(str(tmp_path / "events.db"))
    assert store.import_results(parsed) == 2
    assert store.result_count() == 2
    assert store.import_results(parsed) == 2  # upsert, not duplicates
    assert store.result_count() == 2
    store.close()
