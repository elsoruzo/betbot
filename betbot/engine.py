from __future__ import annotations

import csv
import os

from . import models
from .mathx import (allocate, apply_tilt, arbitrage, devig_power, expected_value,
                    log_pool, simulate)
from .odds import load_events

ORDER = ("home", "draw", "away")


def load_strengths(cfg):
    if not os.path.exists(cfg.results_csv):
        return None
    with open(cfg.results_csv, newline="", encoding="utf-8") as fh:
        rows = [(r["home"], r["away"], int(r["hg"]), int(r["ag"])) for r in csv.DictReader(fh)]
    return models.fit_strengths(rows)


def _avg(dists):
    return [sum(d[i] for d in dists) / len(dists) for i in range(len(dists[0]))]


def analyze_event(event, cfg, strengths=None, tilt=None):
    keys = [k for k in ORDER if all(k in b for b in event.books.values())]
    if len(keys) < 2 or not event.books:
        return None
    books = event.books
    ref = [b for b in books if b not in cfg.target_books] or list(books)
    tgt = [b for b in books if b in cfg.target_books] or list(books)
    market = _avg([devig_power([books[b][k] for k in keys]) for b in ref])
    model = None
    if strengths and len(keys) == 3 and event.home in strengths["att"] and event.away in strengths["att"]:
        lh, la = models.expected_goals(strengths, event.home, event.away)
        mp = models.match_probs(lh, la)
        model = [mp[k] for k in keys]
    p = log_pool([market, model], [cfg.w_market, 1 - cfg.w_market]) if model else market
    if tilt:
        p = apply_tilt(p, [tilt.get(k, 0.0) for k in keys])
    rows = []
    for i, k in enumerate(keys):
        bb, bo = max(((b, books[b][k]) for b in tgt), key=lambda x: x[1])
        rows.append({"event": event, "outcome": k, "p": p[i], "market_p": market[i],
                     "model_p": model[i] if model else None, "book": bb, "odds": bo,
                     "ev": expected_value(p[i], bo)})
    best = [max(((b, books[b][k]) for b in books), key=lambda x: x[1]) for k in keys]
    arb = arbitrage([o for _, o in best])
    if arb:
        arb["legs"] = [(k, b, o, s) for k, (b, o), s in zip(keys, best, arb["stake_shares"])]
    return {"event": event, "rows": rows, "arb": arb, "ref_books": ref, "target_books": tgt}


def scan(cfg, events=None, tilts=None, sim_n=None):
    events = events if events is not None else load_events(cfg)
    strengths = load_strengths(cfg)
    analyses, bets = [], []
    for ev in events:
        a = analyze_event(ev, cfg, strengths, (tilts or {}).get(ev.id))
        if not a:
            continue
        analyses.append(a)
        for r in a["rows"]:
            if (r["ev"] >= cfg.min_edge and r["odds"] <= cfg.max_odds
                    and r["p"] - r["market_p"] <= cfg.max_disagreement):
                bets.append(r)
    bets.sort(key=lambda r: r["ev"], reverse=True)
    # at most one outcome per event (never back both sides of the same market)
    seen, uniq = set(), []
    for r in bets:
        if r["event"].id in seen:
            continue
        seen.add(r["event"].id)
        uniq.append(r)
    stakes = allocate(uniq, cfg.start_bankroll, cfg.kelly_mult, cfg.max_per_bet, cfg.max_total)
    for r, s in zip(uniq, stakes):
        r["stake"] = s
    sim = simulate([r for r in uniq if r["stake"] > 0], n=sim_n or cfg.sim_n) if uniq else None
    return {"analyses": analyses, "bets": uniq, "arbs": [a for a in analyses if a["arb"]], "sim": sim}


def predict_football(cfg, home: str, away: str, strengths=None) -> dict | None:
    """Dixon-Coles/Poisson probabilities from results.csv for one fixture."""
    strengths = strengths or load_strengths(cfg)
    if not strengths or home not in strengths["att"] or away not in strengths["att"]:
        return None
    lh, la = models.expected_goals(strengths, home, away)
    probs = models.match_probs(lh, la)
    return {"home": home, "away": away, "expected_goals": {"home": round(lh, 3), "away": round(la, 3)},
            "probabilities": {k: round(v, 5) for k, v in probs.items()},
            "fair_odds": {k: round(1 / v, 3) for k, v in probs.items() if v > 0}}


# ---- JSON serialisation -------------------------------------------------

def event_payload(ev, cfg=None) -> dict:
    from . import leagues
    tax = leagues.event_taxonomy(ev)
    return {"id": ev.id, "sport": ev.sport, "league": ev.league, "home": ev.home,
            "away": ev.away, "start": ev.start, "label": ev.label,
            "books": ev.books, "is_target": bool(cfg and any(b in cfg.target_books for b in ev.books)),
            "category": tax["category"], "category_name_en": tax["category_name_en"],
            "category_name_ru": tax["category_name_ru"], "category_name": tax["category_name"],
            "source": tax["source"], "source_name": tax["source_name"],
            "source_site": tax["source_site"], "country": tax["country"]}


def row_payload(r) -> dict:
    return {"event_id": r["event"].id, "event": r["event"].label, "outcome": r["outcome"],
            "start": r["event"].start, "league": r["event"].league,
            "p": round(r["p"], 5), "market_p": round(r["market_p"], 5),
            "model_p": round(r["model_p"], 5) if r["model_p"] is not None else None,
            "book": r["book"], "odds": r["odds"], "ev": round(r["ev"], 5),
            "stake": r.get("stake", 0.0)}


def analysis_payload(a, cfg=None) -> dict:
    arb = None
    if a["arb"]:
        arb = {"profit_pct": round(a["arb"]["profit_pct"], 3),
               "legs": [{"outcome": k, "book": b, "odds": o, "share": round(s, 5)}
                        for k, b, o, s in a["arb"]["legs"]]}
    return {"event": event_payload(a["event"], cfg),
            "rows": [row_payload(r) for r in a["rows"]],
            "arb": arb, "ref_books": a["ref_books"], "target_books": a["target_books"]}


def result_payload(res, cfg=None) -> dict:
    sim = None
    if res["sim"]:
        s = res["sim"]
        sim = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in s.items()}
    return {"analyses": [analysis_payload(a, cfg) for a in res["analyses"]],
            "bets": [row_payload(r) for r in res["bets"]],
            "arbs": [analysis_payload(a, cfg) for a in res["arbs"]],
            "sim": sim}
