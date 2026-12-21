"""Predictive models: Poisson/Dixon-Coles for football, Elo for 2-way sports."""
from __future__ import annotations
import datetime as dt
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


# ------------------------------------------------------------ Dixon-Coles ---

def _norm(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def _iso_days(later: str, earlier: str) -> float:
    try:
        return max(0.0, (dt.date.fromisoformat(str(later)[:10])
                         - dt.date.fromisoformat(str(earlier)[:10])).days)
    except ValueError:
        return 0.0


DC_RHO_GRID = (-0.15, -0.10, -0.05, 0.0, 0.05)


def fit_dixon_coles(matches, xi: float = 0.0025, reg: float = 8.0,
                    rho_grid=DC_RHO_GRID, max_iter: int = 40) -> dict | None:
    """Time-weighted Dixon-Coles model (the standard football strength model).

    Each match contributes weight exp(-xi * age_days), so recent form matters more than
    matches from a year ago. Team attack/defence parameters are shrunk toward the league
    average with an L2 penalty ``reg`` (pseudo-count of average matches). The home edge is
    a single log multiplier, and ``rho`` is chosen by weighted likelihood on the four low
    scorelines (0-0, 1-0, 0-1, 1-1) where the Dixon-Coles correction lives.

    ``matches``: chronological iterable of dicts with date, home, away, hg, ag.
    Returns None when there is not enough data (fewer than 30 matches). Pure Python and
    O(n_teams * n_matches * iters); a 500-match league fits in a few dozen milliseconds.
    """
    ms = sorted((m for m in matches if m.get("home") and m.get("away")),
                key=lambda m: (str(m.get("date") or "")[:10], m.get("id") or 0))
    if len(ms) < 30:
        return None
    teams = sorted({m["home"] for m in ms} | {m["away"] for m in ms})
    if len(teams) < 2:
        return None
    idx = {t: i for i, t in enumerate(teams)}
    n = len(teams)
    ref = str(ms[-1].get("date") or "")[:10]
    ws = [math.exp(-max(xi, 0.0) * min(_iso_days(ref, str(m.get("date") or ref)), 3650.0))
          for m in ms]
    K = len(ms)
    hi = [idx[m["home"]] for m in ms]
    ai = [idx[m["away"]] for m in ms]
    H = [float(m["hg"]) for m in ms]
    A = [float(m["ag"]) for m in ms]
    W = sum(ws) or 1.0
    ch = math.log(max(sum(w * H[k] for k, w in enumerate(ws)) / W, 0.15))
    ca = math.log(max(sum(w * A[k] for k, w in enumerate(ws)) / W, 0.15))
    att = [0.0] * n
    dfn = [0.0] * n
    step = 0.8
    for _ in range(max_iter):
        g = [0.0] * n
        h = [reg] * n
        for k in range(K):
            w = ws[k]
            i, j = hi[k], ai[k]
            mh = math.exp(max(-5.0, min(4.0, ch + att[i] + dfn[j])))
            ma = math.exp(max(-5.0, min(4.0, ca + att[j] + dfn[i])))
            g[i] += w * (H[k] - mh)
            h[i] += w * mh
            g[j] += w * (A[k] - ma)
            h[j] += w * ma
        for i in range(n):
            att[i] += step * (g[i] - reg * att[i]) / h[i]
        g = [0.0] * n
        h = [reg] * n
        for k in range(K):
            w = ws[k]
            i, j = hi[k], ai[k]
            mh = math.exp(max(-5.0, min(4.0, ch + att[i] + dfn[j])))
            ma = math.exp(max(-5.0, min(4.0, ca + att[j] + dfn[i])))
            g[j] += w * (H[k] - mh)
            h[j] += w * mh
            g[i] += w * (A[k] - ma)
            h[i] += w * ma
        for i in range(n):
            dfn[i] += step * (g[i] - reg * dfn[i]) / h[i]
        # Intercepts (home/away baseline scoring) by Newton steps.
        gh = sum(ws[k] * (H[k] - math.exp(max(-5.0, min(4.0, ch + att[hi[k]] + dfn[ai[k]]))))
                 for k in range(K))
        hh = sum(ws[k] * math.exp(max(-5.0, min(4.0, ch + att[hi[k]] + dfn[ai[k]])))
                 for k in range(K)) + 1e-9
        ga = sum(ws[k] * (A[k] - math.exp(max(-5.0, min(4.0, ca + att[ai[k]] + dfn[hi[k]]))))
                 for k in range(K))
        ha = sum(ws[k] * math.exp(max(-5.0, min(4.0, ca + att[ai[k]] + dfn[hi[k]])))
                 for k in range(K)) + 1e-9
        ch += step * gh / hh
        ca += step * ga / ha
        m_att, m_dfn = sum(att) / n, sum(dfn) / n
        att = [x - m_att for x in att]
        dfn = [x - m_dfn for x in dfn]
    # Low-score correlation by weighted profile likelihood on the four DC cells.
    best_rho, best_ll = -0.05, -1e18
    low = [k for k in range(K) if H[k] <= 1 and A[k] <= 1]
    if low:
        for rho in rho_grid:
            ll, ok = 0.0, True
            for k in low:
                lh = math.exp(max(-5.0, min(4.0, ch + att[hi[k]] + dfn[ai[k]])))
                la = math.exp(max(-5.0, min(4.0, ca + att[ai[k]] + dfn[hi[k]])))
                yh, ya = int(H[k]), int(A[k])
                if (yh, ya) == (0, 0):
                    tau = 1 - lh * la * rho
                elif (yh, ya) == (0, 1):
                    tau = 1 + lh * rho
                elif (yh, ya) == (1, 0):
                    tau = 1 + la * rho
                else:
                    tau = 1 - rho
                if tau <= 1e-6:
                    ok = False
                    break
                ll += ws[k] * math.log(tau)
            if ok and ll > best_ll:
                best_ll, best_rho = ll, rho
    return {"teams": idx, "norm": {_norm(t): i for i, t in enumerate(teams)},
            "att": att, "dfn": dfn, "ch": ch, "ca": ca,
            "home_adv": ch - ca, "rho": best_rho, "n": K,
            "xi": xi, "reg": reg, "from": str(ms[0].get("date") or "")[:10],
            "to": ref, "first_id": ms[0].get("id"), "last_id": ms[-1].get("id")}


def dixon_coles_probs(model: dict | None, home: str, away: str, max_goals: int = 8) -> dict | None:
    """Scoreline/outcome probabilities for a fixture from a fitted Dixon-Coles model.

    Teams not present in the fit use league-average strength (0, 0); callers should check
    ``known`` before trusting the result. Returns None when the model is missing.
    """
    if not model:
        return None

    def find(name, table):
        i = table.get(name)
        if i is None:
            i = model.get("norm", {}).get(_norm(name))
        return i

    i = find(home, model["teams"])
    j = find(away, model["teams"])
    ai = model["att"][i] if i is not None else 0.0
    di = model["dfn"][i] if i is not None else 0.0
    aj = model["att"][j] if j is not None else 0.0
    dj = model["dfn"][j] if j is not None else 0.0
    lh = math.exp(max(-3.0, min(3.0, model["ch"] + ai + dj)))
    la = math.exp(max(-3.0, min(3.0, model["ca"] + aj + di)))
    m = score_matrix(lh, la, rho=model.get("rho", -0.05), max_goals=max_goals)
    sz = len(m)
    probs = {"home": sum(m[a][b] for a in range(sz) for b in range(sz) if a > b),
             "draw": sum(m[a][a] for a in range(sz)),
             "away": sum(m[a][b] for a in range(sz) for b in range(sz) if a < b),
             "over2.5": sum(m[a][b] for a in range(sz) for b in range(sz) if a + b > 2),
             "btts": sum(m[a][b] for a in range(1, sz) for b in range(1, sz))}
    return {"probs": probs, "expected_goals": {"home": lh, "away": la},
            "rho": model.get("rho", -0.05), "known": {"home": i is not None, "away": j is not None},
            "att": {"home": ai, "away": aj}, "def": {"home": di, "away": dj},
            "n": model.get("n"), "from": model.get("from"), "to": model.get("to"),
            "xi": model.get("xi"), "reg": model.get("reg"), "home_adv": model.get("home_adv")}
