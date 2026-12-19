"""Historical data collection.

Two free, keyless sources are supported:

* football-data.co.uk  — results plus closing odds for the big European leagues. The odds
  make an honest walk-forward backtest possible.
* OpenLigaDB           — German leagues, results only, very reliable JSON.

Both are best-effort: the app keeps working when the network is down and manual CSV import
always works. Nothing here is scraped from a bookmaker behind a login.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import ssl

import httpx

from .store import Store

UA = {"User-Agent": "betbot/2.0 (probability research; paper trading)"}

FOOTBALL_DATA_LEAGUES = {
    "E0": "England Premier League", "E1": "England Championship",
    "E2": "England League One", "E3": "England League Two",
    "D1": "Germany Bundesliga", "D2": "Germany 2. Bundesliga",
    "SP1": "Spain La Liga", "SP2": "Spain Segunda",
    "I1": "Italy Serie A", "I2": "Italy Serie B",
    "F1": "France Ligue 1", "F2": "France Ligue 2",
    "N1": "Netherlands Eredivisie", "B1": "Belgium Pro League",
    "P1": "Portugal Primeira Liga", "T1": "Turkey Super Lig",
    "SC0": "Scotland Premiership", "G1": "Greece Super League",
}

OPENLIGADB_LEAGUES = {
    "bl1": "Germany Bundesliga", "bl2": "Germany 2. Bundesliga",
    "bl3": "Germany 3. Liga",
}


def _client(timeout: float) -> httpx.Client:
    verify = True
    try:  # Windows machines with TLS inspection (Kaspersky, corporate proxies) fail certifi
        import truststore
        verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001
        pass
    return httpx.Client(timeout=timeout, follow_redirects=True, headers=UA, verify=verify)


def _get(url: str, timeout: float = 30.0) -> bytes:
    with _client(timeout) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.content


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _iso_date(value: str) -> str:
    value = (value or "").strip()
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d.%m.%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(value[:19] if "T" in value else value, fmt).date().isoformat()
        except ValueError:
            continue
    return value


def _float(row: dict, *names, lo: float = 1.01, hi: float = 100.0):
    for name in names:
        try:
            v = float(str(row.get(name, "")).replace(",", "."))
        except (TypeError, ValueError):
            continue
        if lo < v < hi:
            return v
    return None


def _first(row: dict, *names):
    for name in names:
        v = (row.get(name) or "").strip()
        if v:
            return v
    return ""


# ------------------------------------------------------- football-data.co.uk ---

def parse_football_data(text: str, league_code: str = "") -> list:
    """Parse the football-data.co.uk CSV format. Closing odds preferred when available."""
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    league = FOOTBALL_DATA_LEAGUES.get(league_code, league_code or "football-data")
    for r in reader:
        home, away = _first(r, "HomeTeam", "Home"), _first(r, "AwayTeam", "Away")
        if not home or not away:
            continue
        try:
            hg, ag = int(float(r.get("FTHG", ""))), int(float(r.get("FTAG", "")))
        except (TypeError, ValueError):
            continue
        oh = _float(r, "PSCH", "B365CH", "AvgCH", "MaxCH", "PSH", "B365H", "AvgH")
        od = _float(r, "PSCD", "B365CD", "AvgCD", "MaxCD", "PSD", "B365D", "AvgD")
        oa = _float(r, "PSCA", "B365CA", "AvgCA", "MaxCA", "PSA", "B365A", "AvgA")
        book = ""
        if oh:
            for prefix, name in (("PSC", "pinnacle"), ("B365C", "bet365"), ("AvgC", "market-avg")):
                if _float(r, prefix + "H", lo=0):
                    book = name
                    break
            if not book:
                book = "pinnacle" if _float(r, "PSH") else "bet365" if _float(r, "B365H") else "market-avg"
        rows.append({"date": _iso_date(_first(r, "Date")), "league": league, "home": home,
                     "away": away, "hg": hg, "ag": ag, "oh": oh, "od": od, "oa": oa,
                     "book": book})
    return rows


def fetch_football_data(league: str, season: str, timeout: float = 30.0) -> list:
    """season is the two-season code, e.g. '2425' for 2024/25."""
    url = f"https://www.football-data.co.uk/mmz4281/{season}/{league}.csv"
    return parse_football_data(_decode(_get(url, timeout)), league)


# --------------------------------------------------------------- openligadb ---

def parse_openligadb(payload, league_code: str = "") -> list:
    league = OPENLIGADB_LEAGUES.get(league_code, league_code or "openligadb")
    rows = []
    for m in payload or []:
        if not m.get("matchIsFinished"):
            continue
        score = next((x for x in (m.get("matchResults") or [])
                      if x.get("resultTypeID") == 2), None)
        if not score:
            continue
        home = ((m.get("team1") or {}).get("teamName") or "").strip()
        away = ((m.get("team2") or {}).get("teamName") or "").strip()
        if not home or not away:
            continue
        rows.append({"date": _iso_date(m.get("matchDateTimeUTC") or m.get("matchDateTime") or ""),
                     "league": league, "home": home, "away": away,
                     "hg": int(score.get("pointsTeam1", 0)), "ag": int(score.get("pointsTeam2", 0)),
                     "oh": None, "od": None, "oa": None, "book": ""})
    return rows


def fetch_openligadb(league: str, year: int, timeout: float = 30.0) -> list:
    import json
    raw = _get(f"https://api.openligadb.de/getmatchdata/{league}/{int(year)}", timeout)
    return parse_openligadb(json.loads(_decode(raw)), league)


# ------------------------------------------------------------------ import ---

def parse_generic_csv(text: str) -> list:
    """Accept our own CSV (date,league,home,away,hg,ag[,oh,od,oa,book]) or football-data."""
    text = text.lstrip("\ufeff")
    head = text.splitlines()[0] if text.splitlines() else ""
    if "HomeTeam" in head or "FTHG" in head:
        return parse_football_data(text)
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        home = _first(r, "home", "Home", "HomeTeam")
        away = _first(r, "away", "Away", "AwayTeam")
        if not home or not away:
            continue
        try:
            hg, ag = int(float(_first(r, "hg", "HG", "FTHG"))), int(float(_first(r, "ag", "AG", "FTAG")))
        except (TypeError, ValueError):
            continue
        rows.append({"date": _iso_date(_first(r, "date", "Date")),
                     "league": _first(r, "league", "League", "Div"),
                     "home": home, "away": away, "hg": hg, "ag": ag,
                     "oh": _float(r, "oh", "odds_home", "PSCH", "B365CH", "PSH", "B365H"),
                     "od": _float(r, "od", "odds_draw", "PSCD", "B365CD", "PSD", "B365D"),
                     "oa": _float(r, "oa", "odds_away", "PSCA", "B365CA", "PSA", "B365A"),
                     "book": _first(r, "book", "Book")})
    return rows


def collect(store: Store, source: str = "football-data", leagues=None, seasons=None,
            timeout: float = 30.0) -> dict:
    """Fetch and store results. Returns counts per source plus non-fatal errors."""
    source = (source or "football-data").lower()
    before = store.result_count()
    errors, fetched = [], 0
    if source in ("football-data", "football_data", "fd"):
        leagues = leagues or ["E0", "D1", "SP1", "I1", "F1"]
        seasons = seasons or ["2627", "2526", "2425"]
        for league in leagues:
            for season in seasons:
                try:
                    rows = fetch_football_data(league, str(season), timeout)
                    fetched += len(rows)
                    store.import_results(rows)
                except Exception as ex:  # noqa: BLE001
                    errors.append(f"{league} {season}: {type(ex).__name__}: {ex}")
    elif source in ("openligadb", "openliga", "olb"):
        leagues = leagues or ["bl1"]
        seasons = seasons or [2024, 2025]
        for league in leagues:
            for season in seasons:
                try:
                    rows = fetch_openligadb(league, int(season), timeout)
                    fetched += len(rows)
                    store.import_results(rows)
                except Exception as ex:  # noqa: BLE001
                    errors.append(f"{league} {season}: {type(ex).__name__}: {ex}")
    else:
        raise ValueError(f"unknown source: {source}")
    return {"source": source, "fetched": fetched, "stored_total": store.result_count(),
            "added": store.result_count() - before, "errors": errors}


def sources() -> list:
    return [
        {"id": "football-data", "name": "football-data.co.uk",
         "site": "https://www.football-data.co.uk", "kind": "history",
         "description": "Results + closing odds, top European leagues, no key",
         "description_ru": "Результаты и закрывающие коэффициенты топ-лиг Европы, без ключа",
         "leagues": FOOTBALL_DATA_LEAGUES, "seasons": ["2627", "2526", "2425", "2324"]},
        {"id": "openligadb", "name": "OpenLigaDB",
         "site": "https://www.openligadb.de", "kind": "history",
         "description": "German leagues, results only, no key",
         "description_ru": "Немецкие лиги, только результаты, без ключа",
         "leagues": OPENLIGADB_LEAGUES, "seasons": [2026, 2025, 2024, 2023]},
    ]
