"""Predictive models: Poisson/Dixon-Coles for football, Elo for 2-way sports."""
from __future__ import annotations
import math


def _pmf(k, lam):
    return math.exp(-lam) * lam ** k / math.factorial(k)


def score_matrix(lh, la, rho=-0.05, max_goals=10):
    m = [[_pmf(i, lh) * _pmf(j, la) for j in range(max_goals + 1)] for i in range(max_goals + 1)]
    tau = {(0, 0): 1 - lh * la * rho, (0, 1): 1 + lh * rho, (1, 0): 1 + la * rho, (1, 1): 1 - rho}
    for (i, j), t in tau.items():
        m[i][j] *= max(t, 0.0)
    s = sum(map(sum, m))
    return [[x / s for x in r] for r in m]


def match_probs(lh, la, rho=-0.05):
    m = score_matrix(lh, la, rho)
    n = len(m)
    home = sum(m[i][j] for i in range(n) for j in range(n) if i > j)
    draw = sum(m[i][i] for i in range(n))
    away = sum(m[i][j] for i in range(n) for j in range(n) if i < j)
    over25 = sum(m[i][j] for i in range(n) for j in range(n) if i + j > 2)
    btts = sum(m[i][j] for i in range(1, n) for j in range(1, n))
    return {"home": home, "draw": draw, "away": away, "over2.5": over25, "btts": btts}


def fit_strengths(results, shrink=5.0):
    """results: iterable of (home, away, home_goals, away_goals). Simple multiplicative
    attack/defence model with shrinkage toward league average. A baseline, not magic."""
    results = list(results)
    if not results:
        return None
    avg_h = sum(r[2] for r in results) / len(results)
    avg_a = sum(r[3] for r in results) / len(results)
    avg_team = (avg_h + avg_a) / 2
    gf, ga, n = {}, {}, {}
    for h, a, hg, ag in results:
        for t, f, c in ((h, hg, ag), (a, ag, hg)):
            gf[t] = gf.get(t, 0) + f; ga[t] = ga.get(t, 0) + c; n[t] = n.get(t, 0) + 1
    att = {t: (gf[t] + shrink * avg_team) / (n[t] + shrink) / avg_team for t in n}
    dfn = {t: (ga[t] + shrink * avg_team) / (n[t] + shrink) / avg_team for t in n}
    return {"att": att, "def": dfn, "avg_h": avg_h, "avg_a": avg_a}


def expected_goals(s, home, away):
    return (s["avg_h"] * s["att"][home] * s["def"][away],
            s["avg_a"] * s["att"][away] * s["def"][home])


def elo_prob(ra, rb, home_adv=0.0):
    return 1.0 / (1.0 + 10 ** ((rb - (ra + home_adv)) / 400.0))


def fit_elo(results, k=20.0, init=1500.0):
    """results: iterable of (a, b, score_a) with score_a in {1, 0.5, 0}, in chronological order."""
    r = {}
    for a, b, sa in results:
        ra, rb = r.get(a, init), r.get(b, init)
        e = elo_prob(ra, rb)
        r[a] = ra + k * (sa - e)
        r[b] = rb + k * ((1 - sa) - (1 - e))
    return r
