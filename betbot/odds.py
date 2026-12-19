"""Odds sources. Russian bookmakers have no public APIs, so the reliable routes are
(1) CSV/Telegram /add entry for the bookmaker you will actually bet at, and
(2) an aggregator API (The Odds API) for sharp reference prices."""
from __future__ import annotations
import csv, os
from dataclasses import dataclass, field
import httpx


@dataclass
class Event:
    id: str
    sport: str
    league: str
    home: str
    away: str
    start: str = ""
    books: dict = field(default_factory=dict)  # book -> {"home": o, "draw": o, "away": o}
    category: str = ""
    source: str = ""
    country: str = ""

    def __post_init__(self):
        from . import leagues
        self.source = leagues.canonical_source(self.source or "manual")
        self.country = self.country or ""
        if not self.category:
            self.category = leagues.classify(
                self.sport, self.league, self.country, self.source)

    @property
    def label(self):
        return f"{self.home} - {self.away}"


def _f(x):
    x = (x or "").strip().replace(",", ".")
    return float(x) if x else None


def load_csv(path):
    """Columns: event_id,sport,league,home,away,start,bookmaker,o_home,o_draw,o_away"""
    events = {}
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            ev = events.setdefault(row["event_id"], Event(
                row["event_id"], row["sport"], row["league"],
                row["home"], row["away"], row.get("start", ""),
                country=(row.get("country") or "").strip(), source="csv"))
            o = {k: _f(row.get("o_" + k)) for k in ("home", "draw", "away")}
            o = {k: v for k, v in o.items() if v and v > 1.0}
            if len(o) >= 2:
                ev.books[row["bookmaker"].strip().lower()] = o
    return list(events.values())


def append_csv(path, row):
    new = not os.path.exists(path)
    cols = ["event_id", "sport", "league", "home", "away", "start", "bookmaker", "o_home", "o_draw", "o_away", "country"]
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        if new: w.writeheader()
        w.writerow({c: row.get(c, "") for c in cols})


class TheOddsAPI:
    BASE = "https://api.the-odds-api.com/v4"

    def __init__(self, key, regions="eu,uk"):
        self.key, self.regions = key, regions

    def fetch(self, sport_key):
        r = httpx.get(f"{self.BASE}/sports/{sport_key}/odds", timeout=30, params={
            "apiKey": self.key, "regions": self.regions, "markets": "h2h", "oddsFormat": "decimal"})
        r.raise_for_status()
        out = []
        for e in r.json():
            ev = Event(e["id"], sport_key, e.get("sport_title", sport_key), e["home_team"], e["away_team"],
                       e.get("commence_time", ""), source="the-odds-api")
            for b in e.get("bookmakers", []):
                mk = next((m for m in b["markets"] if m["key"] == "h2h"), None)
                if not mk: continue
                o = {}
                for oc in mk["outcomes"]:
                    k = "home" if oc["name"] == e["home_team"] else "away" if oc["name"] == e["away_team"] else "draw"
                    o[k] = oc["price"]
                ev.books[b["key"]] = o
            out.append(ev)
        return out


def load_events(cfg):
    events = load_csv(cfg.odds_csv)
    if cfg.odds_api_key:
        api = TheOddsAPI(cfg.odds_api_key, cfg.odds_regions)
        for sk in cfg.sport_keys:
            try:
                events += api.fetch(sk)
            except Exception as ex:
                print(f"[odds] {sk}: {ex}")
    return events
