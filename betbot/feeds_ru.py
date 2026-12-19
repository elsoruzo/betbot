from __future__ import annotations

from typing import List

from . import leagues
from .feed_base import Feed, FeedError
from .odds import Event
from .ws_winline import fetch_winline_prematch_sync

# Target volume per refresh: 200-300 events. Fewer than MIN_EVENTS => unstable
# (events are still returned and stored, just down-weighted in consensus).
MIN_EVENTS = 200
MAX_EVENTS = 300


class WinlineFeed(Feed):
    """Winline adapter.

    Connects to the Winline data_ng WebSocket, sends the init commands and
    parses the binary GET_MENU (step 16) + GET_PREMATCH (step 3) frames to
    extract full-time 1X2 prematch odds.
    """

    BOOKS = ("winline",)

    def __init__(self):
        super().__init__("winline", "ws", "Prematch 1X2 via Winline data_ng WebSocket")
        # Set by fetch() when the result is partial; read by feeds.refresh()
        # to persist the unstable flag while still storing the events.
        self.last_unstable: str = ""

    def fetch(self, cfg=None) -> List[Event]:
        self.last_unstable = ""
        timeout_s = float(getattr(cfg, "feed_timeout", 12.0) or 12.0)
        timeout_s = max(timeout_s, 8.0)

        try:
            raw_events = fetch_winline_prematch_sync(timeout_s=timeout_s, max_events=MAX_EVENTS)
        except Exception as ex:  # noqa: BLE001 - network/protocol layer
            self.last_unstable = f"winline ws failed: {ex}"
            # Message contains 'timeout'/'parse'/'ws' so is_unstable_error() is True.
            raise FeedError(f"winline ws timeout/parse error: {ex}") from ex

        if not raw_events:
            self.last_unstable = "winline empty response: no prematch 1X2 parsed"
            raise FeedError("winline: empty response (no prematch 1X2 parsed); feed unstable")

        events: List[Event] = []
        for raw in raw_events:
            home = raw.get("home")
            away = raw.get("away")
            h, d, a = raw.get("home_coef"), raw.get("draw_coef"), raw.get("away_coef")
            if not home or not away or not h or not d or not a:
                continue
            if min(float(h), float(d), float(a)) < 1.0:
                continue
            sport = str(raw.get("sport") or "football")
            league = str(raw.get("league") or "")
            country = str(raw.get("country") or "")
            category = leagues.classify(
                sport, league, country, source="winline",
                sport_id=raw.get("sport_id"), level=raw.get("level"),
                sort_level=raw.get("sort_level"), sort_new=raw.get("sort_new"))
            events.append(Event(
                id=str(raw["id"]),
                sport=sport,
                league=league,
                home=str(home),
                away=str(away),
                start=str(raw.get("start") or ""),
                books={
                    "winline": {
                        "home": float(h),
                        "draw": float(d),
                        "away": float(a),
                    }
                },
                category=category,
                source="winline",
                country=country,
            ))

        if not events:
            self.last_unstable = "winline empty response: events filtered out"
            raise FeedError("winline: empty response (no usable 1X2 events); feed unstable")

        if len(events) < MIN_EVENTS:
            self.last_unstable = f"winline partial: {len(events)} events (<{MIN_EVENTS})"

        return events


class BetboomFeed(Feed):
    BOOKS = ("betboom",)

    def __init__(self):
        super().__init__("betboom", "http", "TODO: exact Betboom adapter")

    def fetch(self, cfg) -> list:
        raise FeedError("betboom: not implemented")


class LigastavokFeed(Feed):
    BOOKS = ("ligastavok",)

    def __init__(self):
        super().__init__("ligastavok", "http", "TODO: exact Ligastavok adapter")

    def fetch(self, cfg) -> list:
        raise FeedError("ligastavok: not implemented")


class OlimpFeed(Feed):
    BOOKS = ("olimp",)

    def __init__(self):
        super().__init__("olimp", "http", "TODO: exact Olimp adapter")

    def fetch(self, cfg) -> list:
        raise FeedError("olimp: not implemented")
