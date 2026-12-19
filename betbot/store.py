"""SQLite store for events and odds, shared by the API, the bot and the feed refresher.

The original app appended to a CSV. That works for one process typing commands, but the
Mini App and the Telegram bot can write at the same time, so odds live in SQLite here.
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time

from .odds import Event, load_csv


def _num(x):
    """Coerce an optional decimal odd; anything unusable becomes NULL."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 1.0 else None

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
    id       TEXT PRIMARY KEY,
    sport    TEXT NOT NULL DEFAULT 'football',
    league   TEXT NOT NULL DEFAULT '',
    home     TEXT NOT NULL,
    away     TEXT NOT NULL,
    start    TEXT NOT NULL DEFAULT '',
    updated  REAL NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT '',
    source   TEXT NOT NULL DEFAULT '',
    country  TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS odds(
    event_id TEXT NOT NULL,
    book     TEXT NOT NULL,
    home     REAL,
    draw     REAL,
    away     REAL,
    updated  REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(event_id, book),
    FOREIGN KEY(event_id) REFERENCES events(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS odds_event ON odds(event_id);

CREATE TABLE IF NOT EXISTS results(
    id     INTEGER PRIMARY KEY,
    date   TEXT NOT NULL DEFAULT '',
    league TEXT NOT NULL DEFAULT '',
    home   TEXT NOT NULL,
    away   TEXT NOT NULL,
    hg     INTEGER NOT NULL,
    ag     INTEGER NOT NULL,
    oh     REAL,
    od     REAL,
    oa     REAL,
    book   TEXT NOT NULL DEFAULT '',
    UNIQUE(date, home, away)
);
CREATE INDEX IF NOT EXISTS results_league ON results(league);
CREATE INDEX IF NOT EXISTS results_date ON results(date);

CREATE TABLE IF NOT EXISTS odds_history(
    id       INTEGER PRIMARY KEY,
    ts       REAL NOT NULL,
    event_id TEXT NOT NULL,
    book     TEXT NOT NULL,
    home     REAL,
    draw     REAL,
    away     REAL
);
CREATE INDEX IF NOT EXISTS odds_history_event ON odds_history(event_id, ts);

CREATE TABLE IF NOT EXISTS book_feed_status(
    book TEXT PRIMARY KEY,
    unstable INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    updated REAL NOT NULL DEFAULT 0
);
"""


class Store:
    def _set_book_status(self, book: str, unstable: bool, last_error: str = "") -> None:
        now = time.time()
        b = (book or "").lower()
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO book_feed_status(book, unstable, last_error, updated) VALUES(?,?,?,?) "
                "ON CONFLICT(book) DO UPDATE SET unstable=excluded.unstable, last_error=excluded.last_error, updated=excluded.updated",
                (b, 1 if unstable else 0, last_error[:2000], now),
            )

    def is_book_unstable(self, book: str) -> bool:
        b = (book or "").lower()
        with self.lock:
            row = self.db.execute("SELECT unstable FROM book_feed_status WHERE book=?", (b,)).fetchone()
        return bool(row and row["unstable"])

    def __init__(self, path: str):
        folder = os.path.dirname(os.path.abspath(path))
        if folder:
            os.makedirs(folder, exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Add columns introduced after the first release without losing the database."""
        from . import leagues
        with self.lock, self.db:
            cols = {r["name"] for r in self.db.execute("PRAGMA table_info(results)")}
            for name, ddl in (("oh", "REAL"), ("od", "REAL"), ("oa", "REAL"),
                              ("book", "TEXT NOT NULL DEFAULT ''")):
                if name not in cols:
                    self.db.execute(f"ALTER TABLE results ADD COLUMN {name} {ddl}")
            ev_cols = {r["name"] for r in self.db.execute("PRAGMA table_info(events)")}
            for name, ddl in (("category", "TEXT NOT NULL DEFAULT ''"),
                              ("source", "TEXT NOT NULL DEFAULT ''"),
                              ("country", "TEXT NOT NULL DEFAULT ''")):
                if name not in ev_cols:
                    self.db.execute(f"ALTER TABLE events ADD COLUMN {name} {ddl}")
            # Backfill taxonomy for events created by older releases.
            rows = self.db.execute(
                "SELECT id,sport,league,country,source,category FROM events "
                "WHERE source='' OR category=''").fetchall()
            known_books = ("winline", "fonbet", "betboom", "ligastavok", "olimp")
            for r in rows:
                source = (r["source"] or "").strip().lower()
                if not source:
                    books = {((b["book"] or "").strip().lower()) for b in self.db.execute(
                        "SELECT book FROM odds WHERE event_id=?", (r["id"],))}
                    books.discard("")
                    if str(r["id"]).isdigit():
                        # Feed events use the numeric Winline id; the odds row names the book.
                        book = next(iter(books)) if len(books) == 1 else "winline"
                        source = book if book in known_books else "winline"
                    elif len(books) >= 2:
                        # Old CSV/sample imports group several bookmaker rows under one event id.
                        source = "csv"
                    else:
                        source = "manual"
                category = (r["category"] or "").strip().lower()
                if category not in leagues.CATEGORY_BY_ID:
                    category = leagues.classify(r["sport"], r["league"], r["country"] or "",
                                                source=source)
                self.db.execute("UPDATE events SET source=?, category=? WHERE id=?",
                                (leagues.canonical_source(source), category, r["id"]))

    # ---- writes --------------------------------------------------------
    def upsert(self, ev: Event, replace_books: bool = False) -> None:
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO events(id,sport,league,home,away,start,updated,category,source,country) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET sport=excluded.sport, league=excluded.league, "
                "home=excluded.home, away=excluded.away, start=excluded.start, "
                "updated=excluded.updated, category=excluded.category, "
                "source=excluded.source, country=excluded.country",
                (ev.id, ev.sport or "football", ev.league or "", ev.home, ev.away, ev.start or "", now,
                 getattr(ev, "category", "") or "", getattr(ev, "source", "") or "",
                 getattr(ev, "country", "") or ""))
            if replace_books:
                self.db.execute("DELETE FROM odds WHERE event_id=?", (ev.id,))
            for book, o in ev.books.items():
                self.db.execute(
                    "INSERT INTO odds(event_id,book,home,draw,away,updated) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(event_id,book) DO UPDATE SET home=excluded.home, draw=excluded.draw, "
                    "away=excluded.away, updated=excluded.updated",
                    (ev.id, book.lower(), o.get("home"), o.get("draw"), o.get("away"), now))
                self._snapshot(ev.id, book.lower(), o, now)

    def _snapshot(self, event_id: str, book: str, o: dict, now: float | None = None) -> None:
        """Append to the odds time series, but only when a price actually changed."""
        values = (o.get("home"), o.get("draw"), o.get("away"))
        last = self.db.execute(
            "SELECT home,draw,away FROM odds_history WHERE event_id=? AND book=? "
            "ORDER BY id DESC LIMIT 1", (event_id, book)).fetchone()
        if last and all((a or 0) == (b or 0) for a, b in zip(last, values)):
            return
        self.db.execute(
            "INSERT INTO odds_history(ts,event_id,book,home,draw,away) VALUES(?,?,?,?,?,?)",
            (now or time.time(), event_id, book, *values))

    def set_odds(self, event_id: str, book: str, outcomes: dict) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO odds(event_id,book,home,draw,away,updated) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(event_id,book) DO UPDATE SET home=excluded.home, draw=excluded.draw, "
                "away=excluded.away, updated=excluded.updated",
                (event_id, book.lower(), outcomes.get("home"), outcomes.get("draw"),
                 outcomes.get("away"), time.time()))
            self._snapshot(event_id, book.lower(), outcomes)

    def delete(self, event_id: str) -> bool:
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM events WHERE id=?", (event_id,))
            return cur.rowcount > 0

    def clear(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM odds")
            self.db.execute("DELETE FROM events")

    # ---- reads ---------------------------------------------------------
    def events(self) -> list:
        with self.lock:
            rows = self.db.execute(
                "SELECT id,sport,league,home,away,start,category,source,country FROM events "
                "ORDER BY start, id").fetchall()
            books = self.db.execute(
                "SELECT event_id,book,home,draw,away FROM odds").fetchall()
        by_event = {}
        for b in books:
            o = {k: b[k] for k in ("home", "draw", "away") if b[k] and b[k] > 1.0}
            if o:
                by_event.setdefault(b["event_id"], {})[b["book"]] = o
        return [Event(r["id"], r["sport"], r["league"], r["home"], r["away"], r["start"],
                      by_event.get(r["id"], {}), category=r["category"], source=r["source"],
                      country=r["country"]) for r in rows]

    def get(self, event_id: str):
        return next((e for e in self.events() if e.id == event_id), None)

    def count(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM events").fetchone()[0]

    # ---- import --------------------------------------------------------
    def import_csv(self, path: str, only_if_empty: bool = False) -> int:
        if not os.path.exists(path):
            return 0
        if only_if_empty and self.count():
            return 0
        events = load_csv(path)
        for ev in events:
            self.upsert(ev)
        return len(events)

    # ---- results (historical data) -------------------------------------
    def add_result(self, date: str, league: str, home: str, away: str, hg: int, ag: int,
                   oh: float | None = None, od: float | None = None, oa: float | None = None,
                   book: str = "") -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO results(date,league,home,away,hg,ag,oh,od,oa,book) "
                "VALUES(?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(date,home,away) DO UPDATE SET league=excluded.league, "
                "hg=excluded.hg, ag=excluded.ag, oh=excluded.oh, od=excluded.od, "
                "oa=excluded.oa, book=excluded.book",
                (date or "", league or "", home, away, int(hg), int(ag),
                 _num(oh), _num(od), _num(oa), book or ""))

    def import_results(self, rows) -> int:
        n = 0
        for r in rows:
            try:
                self.add_result(
                    str(r.get("date", "")), str(r.get("league", "")),
                    str(r["home"]).strip(), str(r["away"]).strip(),
                    int(r["hg"]), int(r["ag"]),
                    _num(r.get("oh", r.get("odds_home"))),
                    _num(r.get("od", r.get("odds_draw"))),
                    _num(r.get("oa", r.get("odds_away"))),
                    str(r.get("book", "")))
                n += 1
            except (KeyError, TypeError, ValueError):
                continue
        return n

    def results(self) -> list:
        with self.lock:
            rows = self.db.execute(
                "SELECT id,date,league,home,away,hg,ag,oh,od,oa,book FROM results "
                "ORDER BY date, id").fetchall()
        return [dict(r) for r in rows]

    def result_count(self) -> int:
        with self.lock:
            return self.db.execute("SELECT COUNT(*) FROM results").fetchone()[0]

    def clear_results(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM results")

    # ---- odds time series ----------------------------------------------
    def odds_history(self, event_id: str | None = None, limit: int = 5000) -> list:
        with self.lock:
            if event_id:
                rows = self.db.execute(
                    "SELECT ts,event_id,book,home,draw,away FROM odds_history "
                    "WHERE event_id=? ORDER BY ts, id LIMIT ?", (event_id, limit)).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT ts,event_id,book,home,draw,away FROM odds_history "
                    "ORDER BY ts, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def close(self) -> None:
        with self.lock:
            self.db.close()
