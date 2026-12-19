"""Bookmaker feeds.

Russian bookmakers do not publish official odds APIs. Their web apps talk to private
endpoints behind geo-fencing and anti-bot layers, and the schema changes without notice.
So this module is deliberately layered:

  * FonbetFeed    - best-effort parser for Fonbet's known line endpoint. It will often
                    fail outside Russia/CIS; that is a network fact, not a bug.
  * OddsAPIFeed   - The Odds API (https://the-odds-api.com), the reliable sharp reference.
  * manual        - always works: POST /api/events, or /add in Telegram.

Everything degrades to manual entry with an explicit message, and nothing here ever
claims a feed succeeded unless it returned usable prices.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from .odds import Event, TheOddsAPI
from .unstable import is_unstable_error
from .feed_base import Feed, FeedError
from .feeds_ru import WinlineFeed, BetboomFeed, LigastavokFeed, OlimpFeed


from .feed_base import Feed, FeedError


class ManualFeed(Feed):
    def __init__(self, name: str):
        super().__init__(name, "manual",
                         "No public API. Add prices via POST /api/events or Telegram /add.", False)


class FonbetFeed(Feed):
    # Marks output books under the same family name so analysis down-weight works.
    BOOKS = ("fonbet",)
    HOSTS = ("https://line01w.bk6bba-resources.com",
             "http://line01w.bk6bba-resources.com")
    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

    def __init__(self):
        super().__init__("fonbet", "http", "Unofficial line endpoint; usually geo-blocked "
                                        "outside Russia/CIS. Falls back to manual entry.")

    def fetch(self, cfg) -> list:
        body = {"lang": "ru", "scopeMarket": "1600"}
        headers = {"User-Agent": self.UA, "Accept": "application/json",
                   "Content-Type": "application/json"}
        last = ""
        for host in self.HOSTS:
            try:
                r = httpx.post(f"{host}/events/list", json=body, headers=headers,
                               timeout=cfg.feed_timeout, follow_redirects=True)
                if r.status_code != 200:
                    last = f"HTTP {r.status_code}"
                    continue
                data = r.json()
                events = self._parse(data)
                if events:
                    return events
                last = "empty response"
            except Exception as ex:                     # noqa: BLE001 - network layer
                last = str(ex)
        raise FeedError(f"fonbet feed unreachable ({last}); add odds manually")

    @staticmethod
    def _parse(data: dict) -> list:
        sports = {s.get("id"): s.get("name", "") for s in data.get("sports", [])}
        rows = {e["id"]: e for e in data.get("events", []) if e.get("team1") and e.get("team2")}
        prices = {}
        for f in data.get("factors", []):
            ev_id, factor, val = f.get("e"), f.get("f"), f.get("v")
            if ev_id in rows and factor in (921, 922, 923) and isinstance(val, (int, float)):
                if val > 1.0:
                    key = {921: "home", 922: "draw", 923: "away"}[factor]
                    prices.setdefault(ev_id, {})[key] = float(val)
        out = []
        for ev_id, o in prices.items():
            if not o.get("home") or not o.get("away"):
                continue
            e = rows[ev_id]
            start = e.get("startTime")
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start)) if start else ""
            out.append(Event(str(ev_id), str(sports.get(e.get("sportId"), "football")),
                             str(sports.get(e.get("sportId"), "")), e["team1"], e["team2"], stamp,
                             {"fonbet": o}, source="fonbet"))
        return out


class OddsAPIFeed(Feed):
    def __init__(self, cfg):
        super().__init__("the-odds-api", "http",
                         "Sharp reference prices (https://the-odds-api.com).",
                         configured=bool(cfg.odds_api_key))

    def fetch(self, cfg) -> list:
        if not cfg.odds_api_key:
            raise FeedError("the-odds-api: ODDS_API_KEY is not set")
        api = TheOddsAPI(cfg.odds_api_key, cfg.odds_regions)
        out = []
        errors = []
        for key in cfg.sport_keys:
            try:
                out += api.fetch(key)
            except Exception as ex:                     # noqa: BLE001
                errors.append(f"{key}: {ex}")
        if not out and errors:
            raise FeedError("the-odds-api: " + "; ".join(errors))
        return out


def build_feeds(cfg) -> list:
    # FEEDS is optional; if empty we still want to try the automatic feeds
    # for the selected TARGET_BOOKS.
    names = [n.lower() for n in cfg.feeds] if getattr(cfg, "feeds", None) else []

    # Expand by target books: this is the "best-effort" mode.
    target = set([b.lower() for b in (getattr(cfg, "target_books", []) or [])])
    expanded = set(names)
    expanded |= target

    feeds = []
    for name in sorted(expanded):
        if name == "fonbet":
            feeds.append(FonbetFeed())
        elif name in ("the-odds-api", "oddsapi", "odds-api"):
            feeds.append(OddsAPIFeed(cfg))
        elif name == "winline":
            feeds.append(WinlineFeed())
        elif name == "betboom":
            feeds.append(BetboomFeed())
        elif name == "ligastavok":
            feeds.append(LigastavokFeed())
        elif name == "olimp":
            feeds.append(OlimpFeed())
        else:
            # If user included a custom book name, we can't auto-fetch it.
            feeds.append(ManualFeed(name))

    if cfg.odds_api_key and not any(f.name in ("the-odds-api", "oddsapi", "odds-api") for f in feeds):
        feeds.append(OddsAPIFeed(cfg))
    return feeds


def refresh(cfg, store) -> dict:
    """Best-effort pull of every feed.

    Additionally persists per-book stability:
    - if a feed fetch fails with unstable-like errors, marks its book family as unstable
    - if fetch succeeds, clears the unstable flag for returned books

    Analysis down-weight uses book_feed_status.unstable (weight=0.5).
    """
    report, total = [], 0

    for feed in build_feeds(cfg):
        if feed.kind == "manual":
            report.append({**feed.payload(), "ok": True, "events": 0, "unstable": False})
            continue

        feed_name = (feed.name or "").lower()
        try:
            events = feed.fetch(cfg)
            for ev in events:
                store.upsert(ev)

            # A feed may return usable events yet flag the result as partial
            # (e.g. Winline < 200 events): keep the events, mark unstable.
            partial_reason = getattr(feed, "last_unstable", "") or ""
            if partial_reason:
                books = set(getattr(feed, "BOOKS", ()) or ())
                if feed_name:
                    books.add(feed_name)
                for ev in events:
                    books.update(ev.books.keys())
                for book in books:
                    if book:
                        store._set_book_status(book, unstable=True, last_error=partial_reason)
                total += len(events)
                report.append({**feed.payload(), "ok": True, "events": len(events),
                               "unstable": True, "error": partial_reason})
                continue

            # feed succeeded => mark returned books (and the feed family) as stable
            for book in getattr(feed, "BOOKS", ()) or ():
                store._set_book_status(book, unstable=False, last_error="")
            if feed_name:
                store._set_book_status(feed_name, unstable=False, last_error="")
            for ev in events:
                for book in ev.books.keys():
                    store._set_book_status(book, unstable=False, last_error="")

            total += len(events)
            report.append({**feed.payload(), "ok": True, "events": len(events), "unstable": False})
        except Exception as ex:  # noqa: BLE001
            err = str(ex)
            unstable = is_unstable_error(err)

            # mark this feed's book family as unstable (kept in analysis at reduced weight)
            if unstable:
                for book in getattr(feed, "BOOKS", ()) or (feed_name,):
                    if book:
                        store._set_book_status(book, unstable=True, last_error=err)

            report.append({
                **feed.payload(),
                "ok": False,
                "events": 0,
                "error": err,
                "unstable": unstable,
            })

    return {"events": total, "feeds": report}
