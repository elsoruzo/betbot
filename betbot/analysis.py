"""The analysis engine: data -> regression -> probabilities -> evidence -> ranked conclusions.

Sections produced for an event:
  market     devigged prices, overround, best price per outcome
  regression Poisson GLM for goals + logistic models for home/over/BTTS, with coefficients
  model      score matrix, 1X2/over/BTTS probabilities and simulation intervals
  historical league base rates, team form, head-to-head, rest days
  technical  odds movement: drift, volatility, EMA crossover, RSI, steam
  patterns   streaks and conditional rates tested against the league baseline
  backtest   walk-forward test of the same model against closing odds
  verdict    ranked outcomes with EV, uncertainty, confidence and a written conclusion

The LLM is not involved here. These numbers are deterministic and reproducible.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict

from . import leagues, models, stats, teamnames
from .mathx import devig_power, kelly_fraction, log_pool
from .unstable import weight_for_book
from .odds import Event

ORDER = ("home", "draw", "away")
HOME_ADV = 60.0
MIN_TRAIN = 80
W_DC = 0.65  # weight of Dixon-Coles inside the pure model; the rest is the Elo/form Poisson GLM


# ------------------------------------------------------------- ensembles ---

def _dc_for(prepared: dict, league: str | None):
    """Cached Dixon-Coles fit for a league (falls back to all stored matches)."""
    rows = prepared.get("rows") or []
    cache = prepared.setdefault("_dc_cache", {})
    key = (league or "", len(rows), rows[-1].get("id") if rows else 0)
    if key in cache:
        return cache[key]
    subset = [r for r in rows if league and r.get("league") == league]
    if len(subset) < 100:
        subset = rows
    try:
        model = models.fit_dixon_coles(subset)
    except (ValueError, OverflowError):
        model = None
    cache[key] = model
    return model


def _ensemble3(dc3, glm3, w_dc: float = W_DC):
    """Log-pool the Dixon-Coles and Elo/form GLM 1X2 probabilities.

    Log-pooling (weighted geometric mean of odds) is the standard way to combine
    probability forecasts without letting either model dominate the tails.
    """
    if dc3 and glm3:
        out = [_blend(dc3[j], glm3[j], w_dc) for j in range(3)]
        total = sum(out) or 1.0
        return [x / total for x in out]
    if dc3:
        return list(dc3)
    if glm3:
        return list(glm3)
    return None


# ------------------------------------------------------------------ helpers ---

def _norm(name: str) -> str:
    return "".join(ch for ch in (name or "").lower() if ch.isalnum())


def _date_key(value: str) -> str:
    return (value or "")[:10]


def _days_between(a: str, b: str) -> float:
    import datetime as dt
    try:
        da = dt.date.fromisoformat(_date_key(a))
        db = dt.date.fromisoformat(_date_key(b))
        return stats.clamp((da - db).days, 0.0, 30.0)
    except ValueError:
        return 7.0


def _outcome(row: dict, side: str) -> str:
    hg, ag = row["hg"], row["ag"]
    if side == "home":
        return "W" if hg > ag else "D" if hg == ag else "L"
    return "W" if ag > hg else "D" if hg == ag else "L"


def _points(result: str) -> int:
    return {"W": 3, "D": 1, "L": 0}[result]


def _result_row(r: dict, side: str) -> dict:
    gf, ga = (r["hg"], r["ag"]) if side == "home" else (r["ag"], r["hg"])
    return {"date": r["date"], "opponent": r["away"] if side == "home" else r["home"],
            "venue": side, "gf": gf, "ga": ga, "result": _outcome(r, side),
            "points": _points(_outcome(r, side)), "total": gf + ga, "btts": gf > 0 and ga > 0}


# --------------------------------------------------------------- preparation ---

def prepare(rows) -> dict:
    """Chronological pass: pre-match Elo/form for every row, plus final team histories.

    Nothing in `pre_h`/`pre_a`/`f` sees the match it describes, which is what makes the
    walk-forward backtest honest.
    """
    elo, hist = {}, defaultdict(list)
    league_counts = defaultdict(lambda: defaultdict(int))
    out = []
    for r in sorted(rows, key=lambda x: (_date_key(x.get("date")), x.get("id", 0))):
        home, away = r["home"], r["away"]
        if r.get("league"):
            league_counts[home][r["league"]] += 1
            league_counts[away][r["league"]] += 1
        eh, ea = elo.get(home, 1500.0), elo.get(away, 1500.0)
        hf = _form_snapshot(hist[home], r["date"])
        af = _form_snapshot(hist[away], r["date"])
        f = {"elo_diff": (eh + HOME_ADV - ea) / 400.0,
             "form_diff": (hf["ppg"] - af["ppg"]) / 3.0,
             "gd_diff": (hf["gd"] - af["gd"]) / 3.0,
             "rest_diff": stats.clamp((hf["rest"] - af["rest"]) / 7.0, -2.0, 2.0)}
        market = None
        oh, od, oa = r.get("oh"), r.get("od"), r.get("oa")
        if oh and od and oa:
            try:
                market = devig_power([float(oh), float(od), float(oa)])
            except (ValueError, ZeroDivisionError):
                market = None
        out.append(dict(r, f=f, elo_h=eh, elo_a=ea, market_p=market,
                        pre_h=hf, pre_a=af))
        # Elo update with a margin-of-victory multiplier
        exp_h = 1.0 / (1.0 + 10 ** ((ea - (eh + HOME_ADV)) / 400.0))
        score = 1.0 if r["hg"] > r["ag"] else 0.5 if r["hg"] == r["ag"] else 0.0
        margin = abs(r["hg"] - r["ag"])
        mult = 1.0 if margin <= 1 else 1.5 if margin == 2 else (11.0 + margin) / 8.0
        delta = 20.0 * mult * (score - exp_h)
        elo[home], elo[away] = eh + delta, ea - delta
        hist[home].append(_result_row(r, "home"))
        hist[away].append(_result_row(r, "away"))
    team_league = {team: max(counts.items(), key=lambda kv: kv[1])[0]
                   for team, counts in league_counts.items() if counts}
    return {"rows": out, "elo": elo, "hist": hist, "team_league": team_league}


def _form_snapshot(entries, before_date: str, n: int = 5) -> dict:
    past = [e for e in entries if _date_key(e["date"]) < _date_key(before_date)] or entries
    last = past[-n:]
    if not last:
        return {"n": 0, "ppg": 1.35, "gd": 0.0, "rest": 7.0, "gf": 0.0, "ga": 0.0}
    return {"n": len(last), "ppg": stats.mean(e["points"] for e in last),
            "gd": stats.mean(e["gf"] - e["ga"] for e in last),
            "rest": _days_between(before_date, last[-1]["date"]) if last[-1]["date"] else 7.0,
            "gf": stats.mean(e["gf"] for e in last), "ga": stats.mean(e["ga"] for e in last)}


# --------------------------------------------------------------- regression ---

def _pfeatures(f, is_home: bool):
    sign = 1.0 if is_home else -1.0
    return [sign * f["elo_diff"], sign * f["form_diff"], sign * f["gd_diff"],
            sign * f["rest_diff"], 1.0 if is_home else 0.0]


PNAMES = ["elo_diff", "form_diff", "gd_diff", "rest_diff", "is_home"]
LNAMES = ["elo_diff", "form_diff", "gd_diff", "rest_diff"]


def _poisson_xy(rows):
    x, y = [], []
    for r in rows:
        x.append(_pfeatures(r["f"], True))
        y.append(r["hg"])
        x.append(_pfeatures(r["f"], False))
        y.append(r["ag"])
    return x, y


def fit_models(rows, league: str | None = None, limit: int = 4000) -> dict:
    data = list(rows)
    if league:
        same = [r for r in data if r.get("league") == league]
        if len(same) >= 120:
            data = same
    data = data[-limit:]
    if len(data) < MIN_TRAIN:
        return {"available": False, "n": len(data),
                "reason": f"need at least {MIN_TRAIN} matches, have {len(data)}"}
    x, y = _poisson_xy(data)
    try:
        pois = stats.poisson(x, y, names=PNAMES)
    except ValueError as ex:
        return {"available": False, "n": len(data), "reason": f"Poisson fit failed: {ex}"}
    lx = [[r["f"]["elo_diff"], r["f"]["form_diff"], r["f"]["gd_diff"], r["f"]["rest_diff"]]
          for r in data]
    out = {"available": True, "n": len(data),
           "train_from": data[0].get("date", ""), "train_to": data[-1].get("date", ""),
           "poisson": pois}
    for name, target in (("home_win", lambda r: 1.0 if r["hg"] > r["ag"] else 0.0),
                         ("over25", lambda r: 1.0 if r["hg"] + r["ag"] > 2.5 else 0.0),
                         ("btts", lambda r: 1.0 if r["hg"] > 0 and r["ag"] > 0 else 0.0)):
        yy = [target(r) for r in data]
        if 0 < sum(yy) < len(yy):
            try:
                out[name] = stats.logistic(lx, yy, names=LNAMES)
            except ValueError:
                out[name] = None
        else:
            out[name] = None
    try:
        out["total_goals"] = stats.ols(lx, [r["hg"] + r["ag"] for r in data], names=LNAMES)
    except ValueError:
        out["total_goals"] = None
    return out


def _poisson_eta(beta, f, is_home):
    return stats.dot(beta, [1.0] + _pfeatures(f, is_home))


def _poisson_probs(beta, f, max_goals: int = 8):
    lh = math.exp(stats.clamp(_poisson_eta(beta, f, True), -3, 3))
    la = math.exp(stats.clamp(_poisson_eta(beta, f, False), -3, 3))
    m = models.score_matrix(lh, la, max_goals=max_goals)
    n = len(m)
    probs = {"home": sum(m[i][j] for i in range(n) for j in range(n) if i > j),
             "draw": sum(m[i][i] for i in range(n)),
             "away": sum(m[i][j] for i in range(n) for j in range(n) if i < j),
             "over2.5": sum(m[i][j] for i in range(n) for j in range(n) if i + j > 2),
             "btts": sum(m[i][j] for i in range(1, n) for j in range(1, n))}
    return lh, la, m, probs


def _sigmoid(z: float) -> float:
    return 1.0 / (1.0 + math.exp(-stats.clamp(z, -30, 30)))


def predict(modelset, f, samples: int = 300) -> dict:
    beta = modelset["poisson"]["beta"]
    lh, la, matrix, probs = _poisson_probs(beta, f)
    intervals = {}
    draws = defaultdict(list)
    try:
        cov = modelset["poisson"]["cov"]
        for b in stats.mvnormal_samples(beta, cov, samples):
            _, _, _, p = _poisson_probs(b, f, max_goals=7)
            for k, v in p.items():
                draws[k].append(v)
        for k, vals in draws.items():
            intervals[k] = [stats.quantile(vals, 0.05), stats.quantile(vals, 0.95)]
    except (ValueError, OverflowError):
        intervals = {}
    binary = {}
    for name in ("home_win", "over25", "btts"):
        m = modelset.get(name)
        if not m:
            continue
        x = [1.0] + [f["elo_diff"], f["form_diff"], f["gd_diff"], f["rest_diff"]]
        p = _sigmoid(stats.dot(m["beta"], x))
        lo, hi = p, p
        try:
            betas = stats.mvnormal_samples(m["beta"], m["cov"], 200, seed=11)
            vals = [_sigmoid(stats.dot(b, x)) for b in betas]
            lo, hi = stats.quantile(vals, 0.05), stats.quantile(vals, 0.95)
        except (ValueError, OverflowError):
            pass
        binary[name] = {"p": p, "lo": lo, "hi": hi, "n": m["n"],
                        "pseudo_r2": m["pseudo_r2"], "auc": m["auc"]}
    return {"expected_goals": {"home": lh, "away": la},
            "probs": probs, "intervals": intervals, "matrix": matrix,
            "binary": binary,
            "total_goals": (modelset.get("total_goals") or {}).get("beta", [0, 0])[0] if modelset.get("total_goals") else None}


# -------------------------------------------------------------- league/form ---

def league_stats(rows) -> dict:
    rows = list(rows)
    n = len(rows)
    if not n:
        return {"n": 0}
    hw = sum(1 for r in rows if r["hg"] > r["ag"])
    dr = sum(1 for r in rows if r["hg"] == r["ag"])
    over = sum(1 for r in rows if r["hg"] + r["ag"] > 2.5)
    btts = sum(1 for r in rows if r["hg"] > 0 and r["ag"] > 0)
    goals = [r["hg"] + r["ag"] for r in rows]
    return {"n": n,
            "home_win": stats.beta_posterior(hw, n),
            "draw": stats.beta_posterior(dr, n),
            "away_win": stats.beta_posterior(n - hw - dr, n),
            "over25": stats.beta_posterior(over, n),
            "btts": stats.beta_posterior(btts, n),
            "avg_goals": stats.mean(goals),
            "goals_sd": stats.stdev(goals),
            "home_goals": stats.mean(r["hg"] for r in rows),
            "away_goals": stats.mean(r["ag"] for r in rows),
            "over25_rate": over / n, "btts_rate": btts / n,
            "home_rate": hw / n, "draw_rate": dr / n}


def team_summary(entries, n: int = 10) -> dict:
    entries = list(entries)
    last = entries[-n:]
    if not last:
        return {"n": 0}
    pts = sum(e["points"] for e in last)
    gf = sum(e["gf"] for e in last)
    ga = sum(e["ga"] for e in last)
    over = sum(1 for e in last if e["total"] > 2.5)
    btts = sum(1 for e in last if e["btts"])
    # current streaks, most recent first
    streak = 1
    for e in reversed(last[:-1]):
        if e["result"] == last[-1]["result"]:
            streak += 1
        else:
            break
    scored = 0
    for e in reversed(last):
        if e["gf"] > 0:
            scored += 1
        else:
            break
    return {"n": len(last), "points": pts, "ppg": pts / len(last), "gf": gf, "ga": ga,
            "gd": gf - ga, "over25": over / len(last), "btts": btts / len(last),
            "wins": sum(1 for e in last if e["result"] == "W"),
            "draws": sum(1 for e in last if e["result"] == "D"),
            "losses": sum(1 for e in last if e["result"] == "L"),
            "streak": {"result": last[-1]["result"], "length": streak},
            "scored_streak": scored,
            "form": [e["result"] for e in last],
            "results": [{"date": e["date"], "opponent": e["opponent"], "venue": e["venue"],
                         "score": f"{e['gf']}-{e['ga']}", "gf": e["gf"], "ga": e["ga"],
                         "result": e["result"]}
                        for e in last]}


def head_to_head(rows, home: str, away: str, n: int = 8) -> dict:
    key_h, key_a = _norm(home), _norm(away)
    h2h = [r for r in rows if {_norm(r["home"]), _norm(r["away"])} == {key_h, key_a}]
    last = h2h[-n:]
    if not last:
        return {"n": 0}
    home_w = sum(1 for r in last if (r["home"] == home and r["hg"] > r["ag"])
                 or (r["away"] == home and r["ag"] > r["hg"]))
    draws = sum(1 for r in last if r["hg"] == r["ag"])
    return {"n": len(last),
            "home_wins": home_w, "draws": draws, "away_wins": len(last) - home_w - draws,
            "avg_goals": stats.mean(r["hg"] + r["ag"] for r in last),
            "over25": sum(1 for r in last if r["hg"] + r["ag"] > 2.5) / len(last),
            "btts": sum(1 for r in last if r["hg"] > 0 and r["ag"] > 0) / len(last),
            "matches": [{"date": r["date"], "home": r["home"], "away": r["away"],
                         "score": f"{r['hg']}-{r['ag']}"} for r in last]}


# ----------------------------------------------------------------- patterns ---

def _pattern(name, side, hits, n, baseline) -> dict:
    if n <= 0:
        return None
    rate = hits / n
    se = math.sqrt(max(baseline * (1 - baseline), 1e-9) / n)
    z = (rate - baseline) / se if se else 0.0
    p = 2 * (1 - stats.norm_cdf(abs(z)))
    post = stats.beta_posterior(hits, n, max(baseline * 6, 1), max((1 - baseline) * 6, 1))
    verdict = "signal" if abs(z) >= 2.0 and n >= 8 else "lean" if abs(z) >= 1.3 and n >= 8 else "noise"
    return {"name": name, "side": side, "hits": hits, "n": n, "rate": rate,
            "baseline": baseline, "lift": rate - baseline, "z": z, "p": p,
            "shrunk": post["mean"], "lo": post["lo"], "hi": post["hi"], "verdict": verdict}


def find_patterns(prepared, home: str, away: str, before: str, league: dict) -> list:
    hist = prepared["hist"]
    rows = [r for r in prepared["rows"] if _date_key(r["date"]) < _date_key(before)]
    out = []
    for side, team, key in (("home", home, _norm(home)), ("away", away, _norm(away))):
        entries = [e for e in hist.get(team, []) if _date_key(e["date"]) < _date_key(before)][-10:]
        if not entries:
            # fall back to a case-insensitive match (imports often differ in case only)
            for name, items in hist.items():
                if _norm(name) == key:
                    entries = [e for e in items if _date_key(e["date"]) < _date_key(before)][-10:]
                    break
        if not entries:
            continue
        n = len(entries)
        for label, hits, baseline in (
                ("over 2.5 in last 10", sum(1 for e in entries if e["total"] > 2.5),
                 league.get("over25_rate", 0.5)),
                ("BTTS in last 10", sum(1 for e in entries if e["btts"]),
                 league.get("btts_rate", 0.5)),
                ("wins in last 10", sum(1 for e in entries if e["result"] == "W"),
                 league.get("home_rate", 0.45) if side == "home" else 1 - league.get("home_rate", 0.45) - league.get("draw_rate", 0.25)),
                ("clean sheets in last 10", sum(1 for e in entries if e["ga"] == 0), 0.27),
                ("failed to score in last 10", sum(1 for e in entries if e["gf"] == 0), 0.20)):
            item = _pattern(label, side, hits, n, stats.clamp(baseline, 0.05, 0.95))
            if item:
                item["team"] = team
                out.append(item)
    # head-to-head over rate
    key_h, key_a = _norm(home), _norm(away)
    h2h = [r for r in rows if {_norm(r["home"]), _norm(r["away"])} == {key_h, key_a}][-10:]
    if len(h2h) >= 4:
        item = _pattern("H2H over 2.5", "h2h", sum(1 for r in h2h if r["hg"] + r["ag"] > 2.5),
                        len(h2h), league.get("over25_rate", 0.5))
        if item:
            item["team"] = f"{home} v {away}"
            out.append(item)
    out.sort(key=lambda x: abs(x["z"]), reverse=True)
    # Multiple-testing control: with ~11 tests per fixture, the largest |z| is often luck.
    # Benjamini-Hochberg q-values keep the false discovery rate bounded.
    for item, q in zip(out, stats.bh_adjust([p["p"] for p in out])):
        item["q"] = q
        item["verdict"] = ("signal" if q <= 0.10 and item["n"] >= 8 else
                           "lean" if q <= 0.25 and item["n"] >= 8 else "noise")
    return out


# ---------------------------------------------------------------- technical ---

def technical(store, event: Event) -> dict:
    rows = store.odds_history(event.id, limit=4000)
    if len(rows) < 2:
        return {"available": False,
                "reason": "only one price snapshot; refresh the odds later to build a series"}
    by_book = defaultdict(lambda: defaultdict(list))
    for r in rows:
        for k in ORDER:
            if r.get(k):
                by_book[r["book"]][k].append((r["ts"], r[k]))
    primary = max(by_book, key=lambda b: sum(len(v) for v in by_book[b].values()))
    outcomes = {}
    for k in ORDER:
        series = by_book[primary].get(k) or []
        if len(series) < 2:
            # fall back to the longest series for this outcome
            series = max((by_book[b].get(k) or [] for b in by_book),
                         key=len, default=[])
        if len(series) < 2:
            continue
        prices = [v for _, v in series]
        first, last = prices[0], prices[-1]
        e5, e20 = stats.ema(prices, 5), stats.ema(prices, 20)
        drift = (last / first - 1) * 100 if first else 0.0
        rsi = stats.rsi(prices[-30:])
        trend = ("shortening" if e5[-1] < e20[-1] * 0.998 else
                 "drifting" if e5[-1] > e20[-1] * 1.002 else "flat")
        # Composite "money flow" in [-1, 1] by analogy with trading indicators: price
        # momentum (drift), RSI mean-reversion and EMA crossover, each bounded so one
        # outlier snapshot cannot dominate. Positive = money arriving on this outcome.
        flow = stats.clamp(0.5 * (-drift / 5.0) + 0.3 * ((50.0 - rsi) / 50.0) +
                           0.2 * (1.0 if trend == "shortening" else -1.0 if trend == "drifting" else 0.0),
                           -1.0, 1.0)
        signal = ("steam" if flow >= 0.5 and drift <= -2.0 else
                  "inflow" if flow >= 0.2 else "outflow" if flow <= -0.2 else "neutral")
        outcomes[k] = {
            "open": first, "current": last, "min": min(prices), "max": max(prices),
            "drift_pct": drift,
            "volatility": stats.stdev_returns(prices) * 100,
            "rsi": rsi,
            "ema5": e5[-1], "ema20": e20[-1],
            "trend": trend,
            "flow": round(flow, 3), "signal": signal,
            "trend_stats": stats.series_trend(prices),
            "points": [round(p, 3) for p in prices[-60:]],
            "n": len(prices),
        }
    dispersion = {}
    latest = {}
    for book, series in by_book.items():
        for k, vals in series.items():
            latest.setdefault(k, {})[book] = vals[-1][1]
    for k, books in latest.items():
        if len(books) >= 2:
            hi, lo = max(books.values()), min(books.values())
            dispersion[k] = {"best_book": max(books, key=books.get), "best": hi,
                             "worst": lo, "spread_pct": (hi / lo - 1) * 100}
    if not outcomes:
        return {"available": False,
                "reason": "one snapshot per book; refresh or import the odds again later to "
                          "build a time series",
                "dispersion": dispersion, "snapshots": len(rows)}
    return {"available": True, "outcomes": outcomes, "dispersion": dispersion,
            "snapshots": len(rows), "books": sorted(by_book), "primary_book": primary}


# ----------------------------------------------------------------- backtest ---

def _market3(r):
    return r.get("market_p")


STRATEGIES = (
    {"min_edge": 0.03, "max_odds": 8.0, "skip_draw": False},
    {"min_edge": 0.05, "max_odds": 8.0, "skip_draw": False},
    {"min_edge": 0.08, "max_odds": 8.0, "skip_draw": False},
    {"min_edge": 0.03, "max_odds": 5.0, "skip_draw": False},
    {"min_edge": 0.03, "max_odds": 3.0, "skip_draw": False},
    {"min_edge": 0.05, "max_odds": 5.0, "skip_draw": False},
    {"min_edge": 0.03, "max_odds": 8.0, "skip_draw": True},
)


def _strategy_eval(scored, min_edge: float, max_odds: float, skip_draw: bool = False) -> dict:
    """Flat-stake result of a filter rule on walk-forward predictions (bet at closing odds)."""
    pnls, edges, wins = [], [], 0
    for s in scored:
        for j, k in enumerate(ORDER):
            if skip_draw and k == "draw":
                continue
            o = s["odds"][j]
            if not o or o > max_odds:
                continue
            ev = s["blend"][j] * o - 1
            if ev < min_edge:
                continue
            won = s["actual"] == j
            pnls.append((o - 1.0) if won else -1.0)
            edges.append(ev)
            wins += 1 if won else 0
    if not pnls:
        return {"bets": 0, "pnl": 0.0, "roi": 0.0, "roi_ci": [0.0, 0.0],
                "hit_rate": 0.0, "avg_edge": 0.0}
    ci = stats.bootstrap_mean(pnls)
    return {"bets": len(pnls), "pnl": round(sum(pnls), 2),
            "roi": sum(pnls) / len(pnls), "roi_ci": [ci["lo"], ci["hi"]],
            "hit_rate": wins / len(pnls), "avg_edge": stats.mean(edges)}


def backtest(rows, min_edge: float = 0.03, max_odds: float = 8.0,
             refit_every: int = 200, window: int = 2500, start: int = 120,
             prepared_rows=None, w_market: float = 0.7) -> dict:
    """Walk-forward test: only past matches fit the models; closing odds price the bet.

    Two pure models run in parallel on past data only:
      * time-weighted Dixon-Coles attack/defence per league (refit every 30 matches),
      * the Elo/form Poisson GLM (refit every 200 matches, 2500-match window).
    Their 1X2 probabilities are log-pooled (W_DC vs 1-W_DC), then log-pooled with the
    devigged closing market with weight w_market - exactly the blend the app uses.
    Closing odds are the hardest honest benchmark: if the blend cannot beat them, it cannot
    be expected to beat them in live betting either. Pure-model skill is reported separately.
    """
    prepared = prepared_rows if prepared_rows is not None else prepare(rows)["rows"]
    usable = [r for r in prepared if r.get("market_p")]
    if len(usable) < 150:
        return {"available": False, "n": len(usable),
                "reason": "need 150+ matches with closing odds (collect football-data first)"}
    glm, train = None, []
    dc_hist, dc_models = defaultdict(list), {}
    dc_warm, dc_refit, dc_window = 100, 30, 1500
    bets, scored, curve = [], [], [0.0]
    skipped = 0
    for r in prepared:
        mp = r.get("market_p")
        lg = r.get("league") or ""
        if mp:
            glm3 = None
            if glm is not None:
                g = _poisson_probs(glm["beta"], r["f"], max_goals=8)[3]
                glm3 = [g["home"], g["draw"], g["away"]]
            dc3 = None
            if lg in dc_models:
                dcp = models.dixon_coles_probs(dc_models[lg], r["home"], r["away"])
                if dcp and dcp["known"]["home"] and dcp["known"]["away"]:
                    dc3 = [dcp["probs"][k] for k in ORDER]
            model3 = _ensemble3(dc3, glm3)
            if model3 is None:
                skipped += 1
            else:
                actual = 0 if r["hg"] > r["ag"] else 1 if r["hg"] == r["ag"] else 2
                blend3 = [_blend(mp[j], model3[j], w_market) for j in range(3)]
                hit = [1.0 if j == actual else 0.0 for j in range(3)]
                odds3 = [r.get("oh"), r.get("od"), r.get("oa")]
                scored.append({
                    "blend": blend3, "market": mp, "model": model3, "actual": actual,
                    "odds": odds3,
                    "brier": sum((blend3[j] - hit[j]) ** 2 for j in range(3)),
                    "brier_model": sum((model3[j] - hit[j]) ** 2 for j in range(3)),
                    "market_brier": sum((mp[j] - hit[j]) ** 2 for j in range(3)),
                    "ll": -math.log(max(blend3[actual], 1e-9)),
                    "ll_model": -math.log(max(model3[actual], 1e-9)),
                    "market_ll": -math.log(max(mp[actual], 1e-9)),
                    "p_home": blend3[0], "model_p_home": model3[0],
                    "home_win": 1 if actual == 0 else 0})
                for j, k in enumerate(ORDER):
                    o = odds3[j]
                    if not o or o > max_odds:
                        continue
                    ev = blend3[j] * o - 1
                    if ev < min_edge:
                        continue
                    won = actual == j
                    pnl = (o - 1) if won else -1.0
                    bets.append({"date": r["date"], "event": f"{r['home']} - {r['away']}",
                                 "outcome": k, "odds": o, "p": blend3[j], "model_p": model3[j],
                                 "market_p": mp[j], "ev": ev, "won": won, "pnl": pnl})
                    curve.append(curve[-1] + pnl)
        elif r.get("market_p"):
            skipped += 1
        # advance the training state strictly after prediction
        hist = dc_hist[lg]
        hist.append(r)
        if len(hist) >= dc_warm and (len(hist) - dc_warm) % dc_refit == 0:
            fitted = models.fit_dixon_coles(hist[-dc_window:])
            if fitted:
                dc_models[lg] = fitted
        train.append(r)
        if len(train) >= start and (glm is None or len(train) % refit_every == 0):
            try:
                x, y = _poisson_xy(train[-window:])
                glm = stats.poisson(x, y, names=PNAMES)
            except ValueError:
                glm = None
    if not scored:
        return {"available": False, "n": 0, "reason": "not enough data to fit the walk-forward model"}
    pnls = [b["pnl"] for b in bets]
    ci = stats.bootstrap_mean(pnls) if pnls else {"mean": 0, "lo": 0, "hi": 0, "n": 0}
    brier = stats.mean(s["brier"] for s in scored)
    brier_model = stats.mean(s["brier_model"] for s in scored)
    market_brier = stats.mean(s["market_brier"] for s in scored)
    by_outcome = {}
    for k in ORDER:
        sub = [b for b in bets if b["outcome"] == k]
        if sub:
            by_outcome[k] = {"n": len(sub), "pnl": sum(b["pnl"] for b in sub),
                             "roi": sum(b["pnl"] for b in sub) / len(sub),
                             "hit": sum(1 for b in sub if b["won"]) / len(sub)}
    ps_blend = [p for s in scored for p in s["blend"]]
    ps_model = [p for s in scored for p in s["model"]]
    ps_market = [p for s in scored for p in s["market"]]
    ys_all = [1.0 if s["actual"] == j else 0.0 for s in scored for j in range(3)]
    strategies = []
    for spec in STRATEGIES:
        item = dict(spec, **_strategy_eval(scored, spec["min_edge"], spec["max_odds"],
                                           spec["skip_draw"]))
        item["label"] = (f"edge>={spec['min_edge']:.0%} · odds<={spec['max_odds']:g}" +
                         (" · no draws" if spec["skip_draw"] else ""))
        item["default"] = (abs(spec["min_edge"] - min_edge) < 1e-9
                           and abs(spec["max_odds"] - max_odds) < 1e-9 and not spec["skip_draw"])
        strategies.append(item)
    return {"available": True, "matches": len(scored), "skipped": skipped,
            "bets": len(bets), "staked": float(len(bets)), "pnl": sum(pnls),
            "roi": sum(pnls) / len(pnls) if pnls else 0.0,
            "roi_ci": [ci["lo"], ci["hi"]],
            "hit_rate": sum(1 for b in bets if b["won"]) / len(bets) if bets else 0.0,
            "avg_edge": stats.mean(b["ev"] for b in bets) if bets else 0.0,
            "brier": brier, "brier_model": brier_model, "market_brier": market_brier,
            "logloss": stats.mean(s["ll"] for s in scored),
            "logloss_model": stats.mean(s["ll_model"] for s in scored),
            "market_logloss": stats.mean(s["market_ll"] for s in scored),
            "skill_brier": 1 - brier / market_brier if market_brier else 0.0,
            "skill_model": 1 - brier_model / market_brier if market_brier else 0.0,
            "skill_logloss": 1 - stats.mean(s["ll"] for s in scored) /
                            max(stats.mean(s["market_ll"] for s in scored), 1e-9),
            "ece": stats.ece(ps_blend, ys_all, bins=10),
            "ece_model": stats.ece(ps_model, ys_all, bins=10),
            "ece_market": stats.ece(ps_market, ys_all, bins=10),
            "calibration": stats.calibration([s["p_home"] for s in scored],
                                             [s["home_win"] for s in scored], bins=8),
            "calibration_model": stats.calibration([s["model_p_home"] for s in scored],
                                                   [s["home_win"] for s in scored], bins=8),
            "by_outcome": by_outcome,
            "strategies": strategies,
            "model_components": {"dixon_coles": W_DC, "poisson_glm": round(1 - W_DC, 2),
                                 "dc_leagues": sorted(dc_models)},
            "curve": [round(v, 2) for v in curve],
            "bets_sample": bets[-12:],
            "note": ("Flat 1-unit stakes at closing odds; both models are refit only on "
                     "earlier matches. Pure model = log-pool of time-weighted Dixon-Coles "
                     f"({W_DC:.0%}) and Elo/form Poisson GLM ({1 - W_DC:.0%}), then log-pooled "
                     f"with the devigged closing market (W_MARKET={w_market:.2f}). "
                     "Positive ROI here is evidence, not proof; the confidence interval and "
                     "calibration matter more than the point estimate.")}


# ------------------------------------------------------------ event analysis ---

def _market_block(event: Event, cfg=None) -> dict:
    book_status = getattr(cfg, "_book_status", None) if cfg is not None else None

    keys = [k for k in ORDER if all(k in o for o in event.books.values())]
    if len(keys) < 3:
        return {"keys": keys, "probs": None, "overround": None, "best": {}, "books": []}
    targets = set(cfg.target_books) if cfg else set()
    ref_books = [b for b in event.books if b not in targets] or list(event.books)
    price_books = [b for b in event.books if b in targets] or list(event.books)
    dists, books = [], []
    for book in ref_books:
        o = event.books[book]
        try:
            dists.append(devig_power([o[k] for k in keys]))
            books.append(book)
        except (ValueError, ZeroDivisionError, KeyError):
            continue
    if not dists:
        return {"keys": keys, "probs": None, "overround": None, "best": {}, "books": []}
    # Stable books weigh 1.0; unstable feeds are down-weighted to 0.5 (see unstable.weight_for_book).
    weights = []
    try:
        from .unstable import is_unstable_error as _  # noqa: F401
    except Exception:  # pragma: no cover
        pass

    # book_status is resolved lazily by analyse_event and passed via cfg._book_status if available.
    book_status = getattr(cfg, "_book_status", None) if cfg is not None else None
    weights = [weight_for_book(book_status, b) for b in books]
    tw = float(sum(weights) or 1.0)
    probs = [sum(w * d[i] for w, d in zip(weights, dists)) / tw for i in range(3)]
    best = {k: max((event.books[b][k], b) for b in price_books if event.books[b].get(k))
            for k in keys}
    # fair probability for a price at book B should not include B's own margin, otherwise a
    # generous book drags the consensus toward its own price and manufactures an edge.
    by_book = dict(zip(books, dists))
    probs_ex = {k: {} for k in keys}
    for k in keys:
        idx = keys.index(k)
        for b in price_books:
            others = [x for x in ref_books if x != b and x in by_book]
            if b in by_book and others:
                ws = [weight_for_book(getattr(cfg, "_book_status", None) if cfg is not None else None, x)
                      for x in others]
                probs_ex[k][b] = (sum(w * by_book[x][idx] for w, x in zip(ws, others)) /
                                   float(sum(ws) or 1.0))
            else:
                probs_ex[k][b] = probs[idx]
    return {"keys": keys, "probs": probs,
            "probs_ex": probs_ex, "overround": stats.mean(sum(1 / event.books[b][k] for k in keys) - 1
                                    for b in ref_books if all(k in event.books[b] for k in keys)),
            "best": best, "books": books, "ref_books": books, "price_books": price_books}


def _match_rows(prepared, home, away):
    key_h, key_a = _norm(home), _norm(away)
    found = [r for r in prepared["rows"]
             if {_norm(r["home"]), _norm(r["away"])} == {key_h, key_a}]
    return found


def _team_history(prepared, team):
    for name, items in prepared["hist"].items():
        if _norm(name) == _norm(team):
            return items, name
    return [], team


def _blend(market: float, model: float, w_market: float) -> float:
    """Logarithmic opinion pool of two probabilities."""
    eps = 1e-9
    a = math.log(max(market, eps) / max(1 - market, eps))
    b = math.log(max(model, eps) / max(1 - model, eps))
    z = w_market * a + (1 - w_market) * b
    return 1.0 / (1.0 + math.exp(-z))


def _confidence(data_n: int, ci_width: float, disagreement: float, skill: float,
                technical_side: str) -> tuple:
    data_score = min(1.0, data_n / 30.0)
    certainty = max(0.0, 1.0 - ci_width / 0.20)
    agreement = max(0.0, 1.0 - disagreement / 0.15)
    skill_score = stats.clamp(skill, -1.0, 1.0) * 0.5 + 0.5
    tech = 0.5 if technical_side == "flat" else 0.65 if technical_side == "shortening" else 0.35
    score = 0.30 * data_score + 0.25 * certainty + 0.20 * agreement + 0.15 * skill_score + 0.10 * tech
    # "high" is reserved for a model that has at least matched the closing line out of sample.
    # Without that, the interval may be narrow but the probability is still unproven.
    if skill < 0.01:
        score = min(score, 0.69)
    return score, "high" if score >= 0.7 else "medium" if score >= 0.5 else "low"


def analyse_event(store, cfg, event: Event, prepared=None, modelset=None,
                  backtest_result=None) -> dict:
    prepared = prepared or prepare(store.results())
    rows_all = prepared["rows"]
    # Winline publishes Cyrillic names while football-data history is English.
    # Resolve both teams to the history spelling (conservative: an unknown name
    # stays as-is, which means no model estimate rather than a wrong one).
    known_teams = prepared["hist"].keys()
    home_res = teamnames.resolve_team(event.home, known_teams)
    away_res = teamnames.resolve_team(event.away, known_teams)
    hist_h, name_h = _team_history(prepared, home_res)
    hist_a, name_a = _team_history(prepared, away_res)
    # Bookmaker league labels are ambiguous: "Лига 1" is used for France,
    # England League One, Indonesia, Thailand... Resolve a league only when both
    # clubs are known in history, and let the stored history identify the league.
    team_league = prepared.get("team_league") or {}
    lg_h = team_league.get(name_h) if hist_h else None
    lg_a = team_league.get(name_a) if hist_a else None
    # The goal models (Dixon-Coles, Elo/form GLM) are calibrated within a single
    # league; their ratings are not comparable across leagues, so a cross-league
    # tie (e.g. Champions League) stays market-only rather than inventing a number.
    same_league = bool(lg_h and lg_a and lg_h == lg_a)
    league_res = lg_h if same_league else ""
    league_rows = [r for r in rows_all if r.get("league") == league_res] if league_res else []
    if len(league_rows) < 60:
        league_rows = rows_all
    league = league_stats(league_rows)
    market = _market_block(event, cfg)
    modelset = modelset or fit_models(rows_all)
    team_h = team_summary(hist_h, 10)
    team_a = team_summary(hist_a, 10)
    h2h = head_to_head(rows_all, name_h, name_a)
    found = _match_rows(prepared, name_h, name_a)
    before = found[-1]["date"] if found else ""
    patterns = find_patterns(prepared, name_h, name_a, before or "9999-12-31", league)
    tech = technical(store, event)
    skill = (backtest_result or {}).get("skill_brier", 0.0) if (backtest_result or {}).get("available") else 0.0

    model_block = None
    if modelset.get("available") and hist_h and hist_a and same_league:
        # features as of now: final Elo and the most recent form snapshots
        eh = prepared["elo"].get(name_h, 1500.0)
        ea = prepared["elo"].get(name_a, 1500.0)
        ref_date = event.start or time.strftime("%Y-%m-%d")
        hf = _form_snapshot(hist_h, ref_date)
        af = _form_snapshot(hist_a, ref_date)
        f = {"elo_diff": (eh + HOME_ADV - ea) / 400.0,
             "form_diff": (hf["ppg"] - af["ppg"]) / 3.0,
             "gd_diff": (hf["gd"] - af["gd"]) / 3.0,
             "rest_diff": stats.clamp((hf["rest"] - af["rest"]) / 7.0, -2, 2)}
        pred = predict(modelset, f)
        glm_probs = dict(pred["probs"])
        glm_eg = dict(pred["expected_goals"])
        dc_model = _dc_for(prepared, league_res)
        dc_pred = models.dixon_coles_probs(dc_model, name_h or event.home, name_a or event.away)
        if dc_pred and not (dc_pred["known"]["home"] and dc_pred["known"]["away"]):
            dc_pred = None
        dc3 = [dc_pred["probs"][k] for k in ORDER] if dc_pred else None
        ens3 = _ensemble3(dc3, [glm_probs[k] for k in ORDER])
        probs_ens = dict(glm_probs)
        for j, k in enumerate(ORDER):
            probs_ens[k] = ens3[j]
        if dc_pred:
            for key in ("over2.5", "btts"):
                probs_ens[key] = _blend(dc_pred["probs"][key], glm_probs[key], W_DC)
            eg = {"home": W_DC * dc_pred["expected_goals"]["home"] + (1 - W_DC) * glm_eg["home"],
                  "away": W_DC * dc_pred["expected_goals"]["away"] + (1 - W_DC) * glm_eg["away"]}
        else:
            eg = glm_eg
        pred = dict(pred, probs=probs_ens, expected_goals=eg)
        dc_block = None
        if dc_pred:
            dc_block = {
                "probs": {k: round(v, 5) for k, v in dc_pred["probs"].items()},
                "expected_goals": {k: round(v, 3) for k, v in dc_pred["expected_goals"].items()},
                "att": {k: round(v, 4) for k, v in dc_pred["att"].items()},
                "def": {k: round(v, 4) for k, v in dc_pred["def"].items()},
                "rho": dc_pred["rho"], "n": dc_pred["n"], "from": dc_pred["from"],
                "to": dc_pred["to"], "xi": dc_pred["xi"], "reg": dc_pred["reg"],
                "home_adv": round(dc_pred["home_adv"] or 0.0, 4),
                "known": dc_pred["known"]}
        model_block = dict(pred, features=f, elo={"home": eh, "away": ea},
                           team_sample={"home": len(hist_h), "away": len(hist_a)},
                           league_sample=league.get("n", 0),
                           train=modelset["n"], train_from=modelset.get("train_from"),
                           train_to=modelset.get("train_to"),
                           glm_probs=glm_probs, glm_expected_goals=glm_eg,
                           dc=dc_block,
                           ensemble={"method": "log-pool",
                                     "w_dc": W_DC if dc_pred else 0.0,
                                     "components": (["dixon-coles", "poisson-glm"] if dc_pred
                                                    else ["poisson-glm"])})
        pf = modelset["poisson"]
        model_block["regression"] = {
            "poisson": {"names": pf["names"], "beta": pf["beta"], "se": pf["se"],
                        "z": pf["z"], "p": pf["p"], "n": pf["n"],
                        "pseudo_r2": pf["pseudo_r2"], "aic": pf["aic"]},
            "logistic": {k: {"names": v["names"], "beta": v["beta"], "se": v["se"],
                             "z": v["z"], "p": v["p"], "n": v["n"],
                             "pseudo_r2": v["pseudo_r2"], "auc": v["auc"]}
                         for k, v in modelset.items()
                         if k in ("home_win", "over25", "btts") and v},
            "total_goals": ({"names": modelset["total_goals"]["names"],
                             "beta": modelset["total_goals"]["beta"],
                             "se": modelset["total_goals"]["se"],
                             "t": modelset["total_goals"]["t"],
                             "p": modelset["total_goals"]["p"],
                             "r2": modelset["total_goals"]["r2"]}
                            if modelset.get("total_goals") else None),
        }

    outcomes = []
    if market["probs"]:
        for i, k in enumerate(ORDER):
            best_odd, best_book = market["best"][k]
            mp = market.get("probs_ex", {}).get(k, {}).get(best_book, market["probs"][i])
            model_p = model_block["probs"][k] if model_block else None
            blended = mp if model_p is None else _blend(mp, model_p, cfg.w_market)
            ci = (model_block or {}).get("intervals", {}).get(k)
            ci_width = (ci[1] - ci[0]) if ci else 0.12
            tech_side = ((tech.get("outcomes") or {}).get(k) or {}).get("trend", "flat")
            disagreement = abs(blended - mp)
            data_n = min((model_block or {}).get("team_sample", {}).get("home", 0),
                         (model_block or {}).get("team_sample", {}).get("away", 0))
            conf, label = _confidence(data_n, ci_width, disagreement, skill, tech_side)
            ev = blended * best_odd - 1
            kelly = kelly_fraction(blended, best_odd)
            stake = min(kelly * cfg.kelly_mult, cfg.max_per_bet) * cfg.start_bankroll
            outcomes.append({
                "outcome": k, "market_p": round(mp, 5),
                "model_p": round(model_p, 5) if model_p is not None else None,
                "p": round(blended, 5), "ci": [round(ci[0], 5), round(ci[1], 5)] if ci else None,
                "best_odds": best_odd, "book": best_book, "fair_odds": round(1 / blended, 3),
                "edge": round(blended - mp, 5), "ev": round(ev, 5),
                "kelly": round(kelly, 5), "stake": round(stake, 2),
                "confidence": round(conf, 3), "confidence_label": label,
                "technical": tech_side,
                "score": round(ev * (0.5 + conf), 5),
            })
    priced = [o for o in outcomes if o["ev"] > 0]
    priced.sort(key=lambda x: x["score"], reverse=True)
    best = priced[0] if priced else (max(outcomes, key=lambda x: x["p"]) if outcomes else None)

    conclusions = []
    if outcomes:
        top_prob = max(outcomes, key=lambda x: x["p"])
        conclusions.append(
            f"Most probable result: {top_prob['outcome']} at {top_prob['p']:.1%} "
            f"(market {top_prob['market_p']:.1%}). Probability is not profit: at "
            f"{top_prob['best_odds']:.2f} the EV is {top_prob['ev']:+.1%}.")
        if priced:
            b = priced[0]
            conclusions.append(
                f"Best value: {b['outcome']} at {b['best_odds']:.2f} ({b['book']}), model "
                f"{b['p']:.1%} vs market {b['market_p']:.1%}, EV {b['ev']:+.1%}, "
                f"fractional-Kelly stake {b['stake']:.2f}, confidence {b['confidence_label']}.")
        else:
            conclusions.append("No outcome clears the edge threshold at the current prices. "
                               "The mathematically correct action is to pass, not to force a bet.")
    else:
        conclusions.append("This event does not have a complete 1X2 market across at least two "
                           "books, so it cannot be devigged or priced.")
    if model_block:
        ens = model_block.get("ensemble") or {}
        dc = model_block.get("dc")
        if dc:
            conclusions.append(
                f"Time-weighted Dixon-Coles (n={dc['n']}, decay xi={dc['xi']}, rho={dc['rho']:+.2f}) "
                f"expects {dc['expected_goals']['home']:.2f}-{dc['expected_goals']['away']:.2f} "
                f"goals; it is log-pooled at {ens.get('w_dc', 0):.0%} with the Elo/form Poisson GLM.")
        conclusions.append(
            f"Regression ensemble estimate {model_block['expected_goals']['home']:.2f}-"
            f"{model_block['expected_goals']['away']:.2f} goals, fitted on "
            f"{model_block['train']} matches. Its 1X2 Brier/log-loss skill against the market is "
            "reported in Backtest; the market is a strong opponent.")
    else:
        if hist_h and hist_a and not same_league:
            conclusions.append(
                f"Cross-league match: {name_h} ({lg_h or 'unknown league'}) vs "
                f"{name_a} ({lg_a or 'unknown league'}). The goal models are calibrated "
                "within one league, so no cross-league model probability is issued; the "
                "market price is used.")
        else:
            missing = []
            if not hist_h:
                missing.append(event.home)
            if not hist_a:
                missing.append(event.away)
            conclusions.append(
                ("No historical results for " + ", ".join(missing) + ". " if missing else "")
                + "Market-only analysis: collect a league with /collect or import a CSV that "
                  "contains these teams to enable the regression.")
    sig = [p for p in patterns if p["verdict"] == "signal"][:2]
    if sig:
        conclusions.append("Patterns that survive a significance test: " +
                           "; ".join(f"{p['team']} {p['name']} {p['hits']}/{p['n']} "
                                     f"(z={p['z']:.1f})" for p in sig) + ".")
    if tech.get("available"):
        moves = [f"{k} {v['drift_pct']:+.1f}%" for k, v in tech["outcomes"].items()]
        conclusions.append("Odds movement since first snapshot: " + ", ".join(moves) +
                           ". Falling odds mean money is arriving on that side.")
        steam = [k for k, v in tech["outcomes"].items() if v.get("signal") == "steam"]
        if steam:
            conclusions.append("Steam move (shortening price confirmed by EMA/RSI money-flow "
                               "score): " + ", ".join(steam) + ". Technical signals are "
                               "descriptive, not causal; verify with closing line value.")
    conclusions.append("Paper trading only. No model here can make a bet certain; the "
                       "confidence interval and the realized ROI are the honest measures.")

    return {
        "event": {**{"id": event.id, "label": event.label, "league": event.league,
                     "home": event.home, "away": event.away, "start": event.start},
                  **leagues.event_taxonomy(event)},
        "generated": int(time.time()),
        "resolved": {"home": name_h, "away": name_a,
                     "league": league_res or event.league,
                     "leagues": {"home": lg_h, "away": lg_a}, "same_league": same_league},
        "market": {"keys": market["keys"],
                   "probs": {k: round(v, 5) for k, v in zip(ORDER, market["probs"])}
                   if market["probs"] else None,
                   "overround": round(market["overround"], 4) if market["overround"] is not None else None,
                   "best": {k: {"odds": v[0], "book": v[1]} for k, v in market["best"].items()},
                   "books": market["books"], "ref_books": market.get("ref_books", []),
                   "price_books": market.get("price_books", [])},
        "outcomes": outcomes,
        "best": best,
        "model": model_block,
        "league": league,
        "team": {"home": team_h, "away": team_a},
        "h2h": h2h,
        "patterns": patterns,
        "technical": tech,
        "conclusions": conclusions,
        "chart_data": {
            "probs": [{"outcome": o["outcome"], "market": o["market_p"],
                       "model": o["model_p"], "blend": o["p"]} for o in outcomes],
            "matrix": ([[round(v, 5) for v in row[:7]] for row in model_block["matrix"][:7]]
                       if model_block else None),
            "form_home": [{"date": r["date"], "result": r["result"], "gd": r["gf"] - r["ga"]}
                          for r in team_h.get("results", [])],
            "form_away": [{"date": r["date"], "result": r["result"], "gd": r["gf"] - r["ga"]}
                          for r in team_a.get("results", [])],
            "odds": {k: v.get("points", []) for k, v in (tech.get("outcomes") or {}).items()},
            "patterns": [{"name": f"{p['team']} {p['name']}", "z": p["z"], "n": p["n"]}
                         for p in patterns[:8]],
        },
    }


# -------------------------------------------------------------------- ranking ---

def rank_events(store, cfg, prepared=None, limit: int = 8,
                backtest_result=None, scope: str = "normal", categories=None,
                sources=None, sports=None) -> dict:
    from . import leagues
    # Load book stability status for down-weighting.
    try:
        cfg._book_status = {r["book"]: {"unstable": bool(r["unstable"])}
                            for r in store.db.execute("SELECT book,unstable FROM book_feed_status").fetchall()}
    except Exception:
        cfg._book_status = {}
    prepared = prepared or prepare(store.results())
    modelset = fit_models(prepared["rows"])
    if backtest_result is None:
        backtest_result = backtest(store.results(), prepared_rows=prepared["rows"],
                                   w_market=cfg.w_market)
    all_events = store.events()
    events = leagues.filter_events(all_events, scope=scope, categories=categories,
                                   sources=sources, sports=sports)
    picks, skipped = [], []
    for ev in events:
        try:
            report = analyse_event(store, cfg, ev, prepared, modelset=modelset,
                                   backtest_result=backtest_result)
        except Exception as ex:  # noqa: BLE001
            skipped.append({"event": ev.label, "reason": f"{type(ex).__name__}: {ex}"})
            continue
        if not report["outcomes"]:
            skipped.append({"event": ev.label, "reason": "incomplete market"})
            continue
        for o in report["outcomes"]:
            if o["ev"] <= 0:
                continue
            picks.append({"event": report["event"], "outcome": o["outcome"],
                          "odds": o["best_odds"], "book": o["book"], "p": o["p"],
                          "market_p": o["market_p"], "model_p": o["model_p"], "ev": o["ev"], "edge": o["edge"],
                          "stake": o["stake"], "confidence": o["confidence"],
                          "confidence_label": o["confidence_label"], "score": o["score"],
                          "ci": o["ci"], "technical": o["technical"],
                          "reason": _reason(o, report)})
    picks.sort(key=lambda x: x["score"], reverse=True)
    seen, top = set(), []
    for p in picks:
        if p["event"]["id"] in seen:
            continue
        seen.add(p["event"]["id"])
        top.append(p)
        if len(top) >= limit:
            break
    return {"generated": int(time.time()), "events_analysed": len(events),
            "events_total": len(all_events), "scope": scope,
            "categories": sorted(leagues.resolve_categories(scope, categories)),
            "matches_in_history": len(prepared["rows"]),
            "picks": top, "skipped": skipped,
            "conclusions": _ranking_text(top, prepared)}


def _reason(o, report) -> str:
    bits = []
    if o["model_p"] is not None:
        bits.append(f"model {o['model_p']:.1%} vs market {o['market_p']:.1%}")
    if o["ci"]:
        bits.append(f"90% interval {o['ci'][0]:.1%}-{o['ci'][1]:.1%}")
    if o["technical"] == "shortening":
        bits.append("price shortening (money arriving)")
    elif o["technical"] == "drifting":
        bits.append("price drifting (negative signal)")
    sig = [p for p in report["patterns"] if p["verdict"] == "signal"
           and (p["side"] == "h2h" or p["side"] == ("home" if o["outcome"] == "home" else "away"))]
    if sig:
        bits.append(f"{sig[0]['name']} {sig[0]['hits']}/{sig[0]['n']} (z={sig[0]['z']:.1f})")
    bits.append(f"confidence {o['confidence_label']}")
    return "; ".join(bits)


def _ranking_text(picks, prepared) -> list:
    if not picks:
        return ["No event currently has a positive-EV outcome with complete prices. "
                "Passing is a position."]
    top = picks[0]
    out = [f"Top pick: {top['event']['home']} - {top['event']['away']} "
           f"{top['outcome']} @ {top['odds']:.2f} ({top['book']}), "
           f"p={top['p']:.1%}, EV={top['ev']:+.1%}, {top['confidence_label']} confidence.",
           f"{len(picks)} ranked pick(s). Ranking is EV x confidence, not win probability; "
           "a 30% shot at 4.00 can be a better bet than a 70% shot at 1.25."]
    for i, p in enumerate(picks, 1):
        out.append(f"{i}. {p['event']['home']} - {p['event']['away']}: {p['outcome']} @ "
                   f"{p['odds']:.2f} ({p['book']}), p={p['p']:.1%}, EV={p['ev']:+.1%}, "
                   f"stake={p['stake']:.2f}, {p['confidence_label']} confidence.")
    out.append("These are estimates from stored history and current prices. Stale odds or a "
               "small sample invalidate them; check the timestamp before betting.")
    return out


# ------------------------------------------------------------------- charts ---

def render_charts(report: dict, backtest_result: dict | None = None) -> str:
    from . import charts
    cd = report.get("chart_data") or {}
    market = report.get("market") or {}
    probs = cd.get("probs") or []
    outcomes = [p["outcome"].capitalize() for p in probs]
    panels = []
    if probs:
        panels.append(charts.bar_chart(
            outcomes,
            [{"name": "market", "values": [p["market"] * 100 for p in probs], "color": charts.MUTED},
             {"name": "model", "values": [(p["model"] or 0) * 100 for p in probs], "color": charts.ACCENT},
             {"name": "blended", "values": [p["blend"] * 100 for p in probs], "color": charts.GREEN}],
            title="Probability: market vs model", max_value=100, suffix="%", digits=1))
    matrix = cd.get("matrix")
    if matrix:
        panels.append(charts.heatmap(matrix, [str(i) for i in range(len(matrix))],
                                     [str(j) for j in range(len(matrix[0]))],
                                     title="Scoreline probability (%)"))
    if cd.get("odds"):
        series = [{"name": k, "values": v, "color": c}
                  for (k, v), c in zip(cd["odds"].items(), charts.PALETTE)]
        panels.append(charts.line_chart(series, title="Odds movement (primary book)",
                                        y_label="decimal odds", width=720, height=260))
    form_h = cd.get("form_home") or []
    form_a = cd.get("form_away") or []
    if form_h or form_a:
        maxlen = max(len(form_h), len(form_a))
        pts = {"W": 3, "D": 1, "L": 0}
        panels.append(charts.bar_chart(
            [f"M{i + 1}" for i in range(maxlen)],
            [{"name": report["event"]["home"],
              "values": [pts.get(r["result"], 0) for r in form_h] + [0] * (maxlen - len(form_h)),
              "color": charts.ACCENT},
             {"name": report["event"]["away"],
              "values": [pts.get(r["result"], 0) for r in form_a] + [0] * (maxlen - len(form_a)),
              "color": charts.AMBER}],
            title="Points in recent matches (oldest to newest, 3/1/0)", digits=0))
    if backtest_result and backtest_result.get("available") and backtest_result.get("calibration"):
        pts = [(c["predicted"], c["observed"], c["n"]) for c in backtest_result["calibration"]]
        panels.append(charts.scatter(pts, title="Calibration: home win (walk-forward)",
                                     x_label="model probability", y_label="observed"))
    if backtest_result and backtest_result.get("available") and backtest_result.get("curve"):
        panels.append(charts.line_chart([{"name": "cumulative PnL", "values": backtest_result["curve"],
                                          "color": charts.GREEN}],
                                        title="Backtest equity (1-unit flat stakes)",
                                        zero_line=True, y_label="units"))
    if not panels:
        return charts.empty_chart("Not enough data for charts yet")
    return charts.dashboard(panels, columns=2)


def ledger_chart(ledger, bankroll: float) -> str:
    from . import charts
    bets = ledger.list(500, None)
    curve, balance = [], bankroll
    for b in reversed(bets):
        if b.get("status") in ("win", "lose"):
            balance += b.get("pnl") or 0
            curve.append(balance)
    if not curve:
        return charts.empty_chart("Place and settle paper bets to draw the equity curve")
    return charts.line_chart([{"name": "paper bankroll", "values": curve, "color": charts.GREEN}],
                             title="Paper bankroll", zero_line=False, y_label="balance")
