import math

from betbot import mathx, models
from betbot.config import Config
from betbot.engine import analyze_event, predict_football
from betbot.odds import Event, load_csv


def test_devig_sums_to_one():
    for f in (mathx.devig_proportional, mathx.devig_power, mathx.devig_shin):
        p = f([2.0, 3.4, 3.8])
        assert abs(sum(p) - 1) < 1e-9 and all(0 < x < 1 for x in p)


def test_power_less_longshot_than_proportional():
    odds = [1.5, 4.0, 8.0]
    assert mathx.devig_power(odds)[2] < mathx.devig_proportional(odds)[2]


def test_arbitrage_locks_profit():
    arb = mathx.arbitrage([2.4, 3.6, 3.5])
    assert arb and arb["profit_pct"] > 1.9
    payouts = [s * o for s, o in zip(arb["stake_shares"], [2.4, 3.6, 3.5])]
    assert max(payouts) - min(payouts) < 1e-9 and payouts[0] > 1
    assert mathx.arbitrage([2.0, 3.0, 3.0]) is None


def test_kelly_and_ev():
    assert mathx.kelly_fraction(0.5, 2.0) == 0
    assert abs(mathx.kelly_fraction(0.55, 2.0) - 0.10) < 1e-9
    assert abs(mathx.expected_value(0.55, 2.0) - 0.10) < 1e-9


def test_allocation_caps():
    bets = [{"p": 0.7, "odds": 2.5}] * 10
    st = mathx.allocate(bets, 1000)
    assert sum(st) <= 150.01 and all(s <= 30.01 for s in st)


def test_no_edge_loses_in_simulation():
    bets = [{"p": 0.45, "odds": 2.0, "stake": 10}] * 20     # EV -10% per bet
    assert mathx.simulate(bets)["mean_pnl"] < 0


def test_bootstrap_interval_straddles_zero_for_noise():
    ci = mathx.bootstrap_ci([1, -1] * 50)
    assert ci["n"] == 100 and ci["lo"] < 0 < ci["hi"]


def test_poisson_probs_sum():
    p = models.match_probs(1.5, 1.1)
    assert abs(p["home"] + p["draw"] + p["away"] - 1) < 1e-9 and p["home"] > p["away"]


def test_elo_moves_toward_winner():
    r = models.fit_elo([("a", "b", 1)] * 5)
    assert r["a"] > 1500 > r["b"]


def test_engine_on_sample():
    cfg = Config()
    cfg.target_books = ["fonbet", "winline"]
    evs = load_csv("sample_odds.csv")
    a = analyze_event(evs[0], cfg)
    assert a["arb"] and a["arb"]["profit_pct"] > 1.9
    assert abs(sum(r["p"] for r in a["rows"]) - 1) < 1e-9


def test_predict_football(tmp_path):
    results = tmp_path / "results.csv"
    results.write_text(
        "home,away,hg,ag\n"
        + "\n".join(["Zenit,Spartak,2,0"] * 8 + ["Spartak,Zenit,1,1"] * 8), encoding="utf-8")
    cfg = Config()
    cfg.results_csv = str(results)
    p = predict_football(cfg, "Zenit", "Spartak")
    assert p["probabilities"]["home"] > p["probabilities"]["away"]
    assert abs(sum(p["probabilities"][k] for k in ("home", "draw", "away")) - 1) < 1e-9
