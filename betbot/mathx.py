"""Core probability maths: devigging, EV, Kelly, arbitrage, pooling, Monte Carlo."""
from __future__ import annotations
import math, random


def implied(odds):
    return [1.0 / o for o in odds]


def overround(odds):
    return sum(implied(odds)) - 1.0


def devig_proportional(odds):
    q = implied(odds); s = sum(q)
    return [x / s for x in q]


def devig_power(odds):
    """Find k with sum(q_i^k)=1. Handles favourite/longshot bias better than proportional."""
    q = implied(odds)
    if sum(q) <= 1:
        return devig_proportional(odds)
    lo, hi = 1.0, 100.0
    for _ in range(100):
        k = (lo + hi) / 2
        if sum(x ** k for x in q) > 1: lo = k
        else: hi = k
    p = [x ** ((lo + hi) / 2) for x in q]
    t = sum(p)
    return [x / t for x in p]


def devig_shin(odds):
    """Shin's method (models insider trading share z)."""
    q = implied(odds); s = sum(q)
    if s <= 1:
        return devig_proportional(odds)
    f = lambda z, x: (math.sqrt(z * z + 4 * (1 - z) * x * x / s) - z) / (2 * (1 - z))
    lo, hi = 0.0, 0.999
    for _ in range(100):
        z = (lo + hi) / 2
        if sum(f(z, x) for x in q) > 1: lo = z
        else: hi = z
    z = (lo + hi) / 2
    p = [f(z, x) for x in q]
    t = sum(p)
    return [x / t for x in p]


def expected_value(p, odds):
    """EV per 1 unit staked."""
    return p * odds - 1.0


def kelly_fraction(p, odds):
    b = odds - 1.0
    return max(0.0, (b * p - (1 - p)) / b) if b > 0 else 0.0


def allocate(bets, bankroll, kelly_mult=0.25, max_per_bet=0.03, max_total=0.15):
    """Fractional Kelly per bet, capped per bet, scaled down if total exposure too high."""
    fr = [min(kelly_fraction(b["p"], b["odds"]) * kelly_mult, max_per_bet) for b in bets]
    tot = sum(fr)
    if tot > max_total:
        fr = [f * max_total / tot for f in fr]
    return [round(f * bankroll, 2) for f in fr]


def arbitrage(best_odds):
    """best_odds: best price for each outcome of ONE market. Returns None if no sure bet."""
    inv = sum(1.0 / o for o in best_odds)
    if inv >= 1.0:
        return None
    return {"profit_pct": (1.0 / inv - 1.0) * 100, "stake_shares": [(1.0 / o) / inv for o in best_odds]}


def log_pool(dists, weights):
    """Logarithmic opinion pool of probability vectors."""
    w = [x / sum(weights) for x in weights]
    n = len(dists[0])
    raw = [math.prod(d[i] ** wi for d, wi in zip(dists, w)) for i in range(n)]
    t = sum(raw)
    return [x / t for x in raw]


def apply_tilt(p, tilt):
    """Multiply each probability by exp(tilt_i) and renormalise (tilt is in log-odds units)."""
    raw = [pi * math.exp(t) for pi, t in zip(p, tilt)]
    s = sum(raw)
    return [x / s for x in raw]


def bootstrap_ci(values, n=5000, alpha=0.05, seed=1):
    """Percentile bootstrap of the mean. Use it on per-bet PnL to see whether an edge
    is distinguishable from noise: if the interval straddles zero, you have not proven one."""
    values = list(values)
    if not values:
        return {"mean": 0.0, "lo": 0.0, "hi": 0.0, "n": 0}
    rng = random.Random(seed)
    k = len(values)
    means = sorted(sum(values[rng.randrange(k)] for _ in range(k)) / k for _ in range(n))
    return {"mean": sum(values) / k,
            "lo": means[int((alpha / 2) * n)],
            "hi": means[int((1 - alpha / 2) * n) - 1],
            "n": k}


def simulate(bets, n=20000, seed=1):
    """Monte Carlo of a bundle. bets: dicts with p, odds, stake. Assumes independent events
    and that your probabilities are correct, which is the big 'if'."""
    rng = random.Random(seed)
    total_stake = sum(b["stake"] for b in bets) or 1.0
    res = []
    for _ in range(n):
        pnl = 0.0
        for b in bets:
            pnl += b["stake"] * (b["odds"] - 1) if rng.random() < b["p"] else -b["stake"]
        res.append(pnl)
    res.sort()
    return {
        "mean_pnl": sum(res) / n,
        "p_profit": sum(1 for r in res if r > 0) / n,
        "p5": res[int(0.05 * n)], "p95": res[int(0.95 * n)], "worst": res[0],
        "total_stake": total_stake,
    }
