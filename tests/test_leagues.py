import sqlite3
import time

import pytest

from betbot import leagues
from betbot.odds import Event
from betbot.store import Store
from betbot.ws_winline import _build_1x2_events


@pytest.mark.parametrize("sport,league,country,kw,want", [
    # Elite football and international cups
    ("football", "АПЛ", "Англия", {}, "top"),
    ("football", "Премьер Лига", "Англия", {}, "top"),
    ("football", "Ла Лига", "Испания", {}, "top"),
    ("football", "Серия A", "Италия", {}, "top"),
    ("football", "Бундеслига", "Германия", {}, "top"),
    ("football", "Лига 1", "Франция", {}, "top"),
    ("football", "РПЛ", "Россия", {}, "top"),
    ("football", "Лига Чемпионов", "Международные (клубы)", {"sort_level": 6}, "top"),
    ("football", "Лига Европы", "Международные (клубы)", {}, "top"),
    ("football", "Лига Чемпионов КАФ", "", {}, "other"),
    # Second tiers and cups of strong countries
    ("football", "Чемпионшип", "Англия", {}, "pro"),
    ("football", "Кубок", "Англия", {}, "pro"),
    ("football", "Кубок Лиги", "Англия", {}, "pro"),
    ("football", "Лига 2", "Франция", {}, "pro"),
    ("football", "Сегунда", "Испания", {"sort_level": 3}, "pro"),
    ("football", "Серия B", "Италия", {"sort_level": 3}, "pro"),
    ("football", "2-я Бундеслига", "Германия", {"sort_level": 3}, "pro"),
    ("football", "1-я Лига", "Россия", {}, "pro"),
    ("football", "Премьер Лига", "Шотландия", {"sort_level": 1}, "pro"),
    ("football", "Чемпионшип", "Шотландия", {}, "pro"),
    ("football", "Премьер Лига", "Саудовская Аравия", {"sort_level": 999}, "pro"),
    ("football", "Лига 1", "Румыния", {"sort_level": 9999}, "pro"),
    ("football", "Высшая Лига", "Бельгия", {"sort_level": 3}, "pro"),
    ("football", "1-й Дивизион", "Нидерланды", {"sort_level": 2}, "pro"),
    ("football", "1-й Дивизион", "Кипр", {}, "pro"),
    ("football", "Примера А", "Колумбия", {}, "pro"),
    # Lower divisions, youth, women, friendlies, esports
    ("football", "Терсера", "Испания", {}, "lower"),
    ("football", "Серия C", "Италия", {}, "lower"),
    ("football", "3-я Бундеслига", "Германия", {"sort_level": 4}, "lower"),
    ("football", "2-я Лига", "Россия", {}, "lower"),
    ("football", "1-я Лига", "Шотландия", {"sort_level": 4}, "lower"),
    ("football", "2-й Дивизион", "Нидерланды", {}, "lower"),
    ("football", "Примавера 2 (до19)", "Италия", {}, "youth"),
    ("football", "А-Лига, Женщины", "Австралия", {}, "women"),
    ("football", "Товарищеские матчи", "", {}, "friendly"),
    ("esports", "Cyber FIFA", "", {}, "esports"),
    ("football", "Кибер Лига", "", {}, "esports"),
    # Ambiguous names without country metadata stay out of the default scope
    ("football", "Премьер Лига", "", {}, "other"),
    ("football", "Лига 1", "", {}, "other"),
    ("football", "Кубок", "", {}, "other"),
    ("football", "Премьер Лига", "Сингапур", {"sort_level": 5, "sort_new": 2}, "other"),
    # Other sports
    ("hockey", "КХЛ", "Россия", {}, "top"),
    ("hockey", "NHL", "США", {}, "top"),
    ("hockey", "Аллсвенскан", "Швеция", {}, "pro"),
    ("hockey", "Местис", "Финляндия", {}, "pro"),
    ("hockey", "Лига Эттан", "Швеция", {}, "lower"),
    ("hockey", "OHL", "Канада", {}, "youth"),
    ("hockey", "ЖХЛ", "Россия", {}, "women"),
    ("basketball", "NBA", "США", {}, "top"),
    ("basketball", "Лига WNBL", "Австралия", {}, "women"),
    ("tennis", "ATP", "", {}, "top"),
    ("tennis", "ATP Challenger", "", {}, "lower"),
    ("mma", "UFC", "", {}, "top"),
    ("mma", "PFL", "", {}, "pro"),
])
def test_classify(sport, league, country, kw, want):
    assert leagues.classify(sport, league, country, **kw) == want


def test_sample_and_manual_sources():
    assert leagues.classify("soccer", "RPL (FAKE SAMPLE)", source="csv") == "top"
    assert leagues.classify("tennis", "ATP (FAKE SAMPLE)", source="csv") == "top"
    assert leagues.classify("football", "Премьер Лига", source="manual") == "manual"
    ev = Event("m-1", "football", "Custom", "A", "B", source="manual")
    assert ev.category == "manual" and ev.source == "manual"


def test_catalog_payloads():
    cats = leagues.categories_payload()
    ids = [c["id"] for c in cats]
    assert ids[:3] == ["top", "pro", "manual"]
    assert set(ids) == set(leagues.CATEGORY_BY_ID)
    for cat in cats:
        assert cat["name_en"] and cat["name_ru"]
    assert set(leagues.DEFAULT_CATEGORIES) == {"top", "pro", "manual"}

    srcs = {s["id"]: s for s in leagues.sources_payload()}
    assert {"winline", "fonbet", "the-odds-api", "csv", "manual"} <= set(srcs)
    assert srcs["winline"]["site"].startswith("https://")
    assert srcs["winline"]["name"] == "Winline"
    assert leagues.source_meta("Winline")["id"] == "winline"
    assert leagues.canonical_source("oddsapi") == "the-odds-api"


def test_filters_sort_and_summary():
    events = [
        Event("1", "football", "АПЛ", "Arsenal", "Chelsea", "2026-12-20T15:00:00Z",
              {"winline": {"home": 1.8, "draw": 3.5, "away": 4.5}},
              source="winline", country="Англия"),
        Event("2", "hockey", "КХЛ", "SKA", "CSKA", "2026-12-19T17:00:00Z",
              {"winline": {"home": 2.1, "draw": 4.0, "away": 3.0}},
              source="winline", country="Россия"),
        Event("3", "football", "Терсера", "A", "B", "2026-12-18T12:00:00Z",
              {"winline": {"home": 2.0, "draw": 3.2, "away": 3.6}},
              source="winline", country="Испания"),
        Event("4", "football", "Custom", "Zenit", "Spartak", "2026-12-21T18:00:00Z",
              {"fonbet": {"home": 2.4, "draw": 3.3, "away": 3.1}},
              source="manual"),
    ]
    norm = leagues.filter_events(events)
    assert [e.id for e in norm] == ["2", "1", "4"]
    assert [e.id for e in leagues.filter_events(events, scope="all", sort="start")] == ["3", "2", "1", "4"]
    assert [e.id for e in leagues.filter_events(events, scope="all", sort="-start")] == ["4", "1", "2", "3"]
    assert [e.id for e in leagues.filter_events(events, scope="lower")] == ["3"]
    assert [e.id for e in leagues.filter_events(events, scope="normal", categories=["top", "manual"])] == ["2", "1", "4"]
    assert [e.id for e in leagues.filter_events(events, sources="manual")] == ["4"]
    assert [e.id for e in leagues.filter_events(events, sources="winline", scope="all")] == ["3", "2", "1"]
    assert [e.id for e in leagues.filter_events(events, scope="all", sports="football")] == ["3", "1", "4"]
    assert [e.id for e in leagues.filter_events(events, scope="all", countries="Россия")] == ["2"]
    assert [e.id for e in leagues.filter_events(events, scope="all", q="ska")] == ["2"]
    assert [e.id for e in leagues.filter_events(events, scope="all", league="премьер")] == []
    assert [e.id for e in leagues.filter_events(events, scope="all", sort="category")] == ["2", "1", "4", "3"]
    summary = leagues.summarize(events)
    assert summary["total"] == 4
    cats = {c["id"]: c["count"] for c in summary["categories"]}
    assert cats["top"] == 2 and cats["manual"] == 1 and cats["lower"] == 1


def _make_old_db(path):
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE events(
            id TEXT PRIMARY KEY, sport TEXT NOT NULL DEFAULT 'football',
            league TEXT NOT NULL DEFAULT '', home TEXT NOT NULL, away TEXT NOT NULL,
            start TEXT NOT NULL DEFAULT '', updated REAL NOT NULL DEFAULT 0);
        CREATE TABLE odds(
            event_id TEXT NOT NULL, book TEXT NOT NULL, home REAL, draw REAL, away REAL,
            updated REAL NOT NULL DEFAULT 0, PRIMARY KEY(event_id, book));
    """)
    now = time.time()
    con.executemany(
        "INSERT INTO events(id,sport,league,home,away,start,updated) VALUES(?,?,?,?,?,?,?)",
        [("17375273", "football", "АПЛ", "Arsenal", "Chelsea", "2026-12-20T15:00:00Z", now),
         ("17375274", "football", "Лига Чемпионов КАФ", "A", "B", "2026-12-20T15:00:00Z", now),
         ("m1", "football", "Custom", "C", "D", "", now),
         ("e1", "soccer", "RPL (FAKE SAMPLE)", "Zenit", "Spartak", "2026-12-20", now)])
    con.executemany(
        "INSERT INTO odds(event_id,book,home,draw,away,updated) VALUES(?,?,?,?,?,?)",
        [("17375273", "winline", 1.8, 3.5, 4.5, now),
         ("17375274", "winline", 2.0, 3.2, 3.6, now),
         ("m1", "custombook", 2.1, 3.3, 3.4, now),
         ("e1", "fonbet", 2.4, 3.3, 3.1, now),
         ("e1", "winline", 2.2, 3.6, 3.4, now),
         ("e1", "pinnacle", 2.15, 3.45, 3.5, now)])
    con.commit()
    con.close()


def test_store_migrates_old_database_and_roundtrips_taxonomy(tmp_path):
    path = str(tmp_path / "old.db")
    _make_old_db(path)
    store = Store(path)
    by_id = {e.id: e for e in store.events()}
    assert by_id["17375273"].source == "winline"
    assert by_id["17375273"].category == "top"
    assert by_id["17375273"].country == ""
    assert by_id["17375274"].category == "other"
    assert by_id["m1"].source == "manual" and by_id["m1"].category == "manual"
    assert by_id["e1"].source == "csv" and by_id["e1"].category == "top"
    # backfilled rows are persisted, so a second open does not reclassify them
    con = sqlite3.connect(path)
    rows = dict(con.execute("SELECT id, category FROM events").fetchall())
    con.close()
    assert rows == {"17375273": "top", "17375274": "other", "m1": "manual", "e1": "top"}

    ev = Event("17375999", "football", "Премьер Лига", "Liverpool", "Everton",
               "2026-12-21T20:00:00Z",
               {"winline": {"home": 1.6, "draw": 4.0, "away": 5.5}},
               source="winline", country="Англия")
    assert ev.category == "top"
    store.upsert(ev)
    got = store.get("17375999")
    assert (got.source, got.category, got.country) == ("winline", "top", "Англия")
    tax = leagues.event_taxonomy(got)
    assert tax["category_name_en"] == "Top leagues"
    assert tax["category_name_ru"] == "Топ-лиги"
    assert tax["source_site"] == "https://winline.ru"


def test_winline_selection_keeps_sports_mix_and_normal_leagues():
    from betbot.ws_winline import _select_1x2_events
    events = []
    def add(prefix, n, sport, league, country, sport_id, base):
        for i in range(n):
            events.append({"id": f"{prefix}{i}", "sport": sport, "league": league,
                           "country": country, "sport_id": sport_id, "level": 2,
                           "sort_level": 1, "sort_new": 9999, "date": base + i})
    add("e", 30, "Кибер FIFA", "Кибер FIFA", "", 178, 1)        # esports, earliest
    add("l", 100, "Футбол", "Терсера", "Испания", 1, 100)        # lower football
    add("t", 100, "Футбол", "АПЛ", "Англия", 1, 1000)            # top football
    add("k", 50, "Хоккей", "КХЛ", "Россия", 4, 2000)             # top hockey
    add("b", 20, "Баскетбол", "NBA", "США", 2, 3000)             # top basketball
    picked = _select_1x2_events(events, 100)
    ids = [e["id"] for e in picked]
    assert len(ids) == 100 and len(set(ids)) == 100
    hockey = [e for e in picked if e["league"] == "КХЛ"]
    assert len(hockey) == 15
    nba = [e for e in picked if e["league"] == "NBA"]
    assert len(nba) == 10
    top_fb = [e for e in picked if e["league"] == "АПЛ"]
    low_fb = [e for e in picked if e["league"] == "Терсера"]
    assert len(top_fb) >= 57 and len(low_fb) == 7
    esports = [e for e in picked if e["sport"] == "Кибер FIFA"]
    assert len(esports) == 5
    assert len(_select_1x2_events(events, 10000)) == len(events)


def test_winline_builder_carries_country_and_hints():
    championships = {
        7: {"id": 7, "idSport": 1, "idCountry": 3, "name": "Премьер Лига",
            "levelOnSite": 2, "idSortLevel": 1, "idSortNewLevel": 9999},
        8: {"id": 8, "idSport": 4, "idCountry": 4, "name": "КХЛ",
            "levelOnSite": 2, "idSortLevel": 1, "idSortNewLevel": 9999},
    }
    countries = {3: "Англия", 4: "Россия"}
    events = [
        {"id": 11, "championship": 7, "home": "Arsenal", "away": "Chelsea", "date": 1797000000},
        {"id": 12, "championship": 8, "home": "SKA", "away": "CSKA", "date": 1797000000},
    ]
    lines = [
        {"idEvent": 11, "idTipMarket": 100, "V": [1.8, 3.5, 4.5], "id": 1},
        {"idEvent": 12, "idTipMarket": 100, "V": [2.1, 4.0, 3.0], "id": 2},
    ]
    tips = {100: {"idTipEventSrc": 2, "freeTextR": "1X2"}}
    sports = {1: "Футбол", 4: "Хоккей"}
    out = _build_1x2_events(events, lines, tips, championships, sports, 10, countries=countries)
    by_id = {r["id"]: r for r in out}
    assert by_id["11"]["country"] == "Англия"
    assert by_id["11"]["sort_level"] == 1 and by_id["11"]["level"] == 2
    assert by_id["12"]["country"] == "Россия"
    assert by_id["12"]["sport_id"] == 4
    assert leagues.classify(by_id["11"]["sport"], by_id["11"]["league"], by_id["11"]["country"],
                            source="winline", sport_id=by_id["11"]["sport_id"],
                            level=by_id["11"]["level"], sort_level=by_id["11"]["sort_level"],
                            sort_new=by_id["11"]["sort_new"]) == "top"
    assert leagues.classify(by_id["12"]["sport"], by_id["12"]["league"], by_id["12"]["country"],
                            source="winline", sport_id=by_id["12"]["sport_id"],
                            level=by_id["12"]["level"], sort_level=by_id["12"]["sort_level"],
                            sort_new=by_id["12"]["sort_new"]) == "top"
