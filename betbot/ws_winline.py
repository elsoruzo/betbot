"""Winline data_ng WebSocket client (binary protocol, reverse-engineered from winline_main.js).

Wire format (verified against live captures):

  * WS URL:     wss://wss.winline.ru/data_ng?client=newsite&nb=true
  * Init:       plain text commands sent on connect, in order:
                    "lang", "AA==" (LOCALES.RU), "data", "WINLINE", "getdate"
  * Frame:      gzip-compressed (starts with 1f 8b; raw deflate after 10-byte
                gzip header). Uncompressed payload:
                    2 bytes LE uint16  = step id
                    rest               = payload
  * STEP_PACK (20000): at payload offset 2, repeated blocks:
                    uint32 LE length + nested frame bytes (same format: step + payload)
  * Step 16 (GET_MENU): parser Pi -> sports list, tipLines market table,
        TVs, variables.
        tipLine: id(int) sports(str) favorite(int) countV(int) idTipEventSrc(int)
                 freeTextR(str) + 30 strings (R)
  * Step 3 (GET_PREMATCH): parser qe. Header starts at payload[16:], then a loop
        of 1-byte sub-steps (PREMATCH_STEPS):
            1 GET_COUNTRY           int int str int byte short short byte
            2 GET_CHAMPIONSHIP      id int, idSport int, idCountry int, name str,
                                    idSort sint, code int, countSpecial int,
                                    levelOnSite byte, idSortLevel int,
                                    idSortNewLevel int
            3 GET_EVENT             readEvent, sets currentEvent
            4 GET_LINE              getLine (uses currentEvent)
            31 UPDATE_EVENT_TIME    int int
            32 DELETE_EVENT         int
            33 UPDATE_EVENT_ADD     int byte byte
            34 UPDATE_EVENT         readEvent({update:true}) with idChampionship field
            42 DELETE_LINE          int
            43 UPDATE_LINE          getUpdateLine (explicit idEvent)
        readEvent: id(int) idRadar(int) idNative(int) provider(byte) category(byte)
                   idLive(byte) linesAvailability(byte) 2 discard bytes
                   Re() TLV block (u16 len + blocks)
                   idChampionship(int, only for update) date(int seconds)
                   count_add_line(byte) isOD(byte) member1(utf) member2(utf)
        getLine:   id(uint32) idTipMarket(uint16) margin(2 shorts via Je)
                   market-specific favourite/koef fields based on idTipEventSrc
                   (3/6: byte+short, 4/7: short, 51/151: none, 61: byte+short, 71: short)
                   then V = [short/100, short/100] (+ third for src 2/5/51,
                   + two more for src 9). 1X2 = three outcomes (src 2, 5 or 51).

All integers are LITTLE-ENDIAN. Odds are stored as uint16 hundredths (/100).
Strings: uint16 LE length + bytes (truncated at byte 27 / 0x1b if present).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import zlib
from typing import Any, Dict, List, Optional, Tuple

try:
    import websockets  # noqa: F401
    try:
        from websockets.asyncio.client import connect as ws_connect
    except Exception:  # websockets < 13
        from websockets.client import connect as ws_connect
    from websockets.exceptions import ConnectionClosed
except Exception:  # pragma: no cover - websockets optional
    ws_connect = None

    class ConnectionClosed(Exception):  # type: ignore[no-redef]
        pass

from . import leagues
from .feed_base import FeedError

WS_URL = "wss://wss.winline.ru/data_ng?client=newsite&nb=true"
INIT_COMMANDS = ["lang", "AA==", "data", "WINLINE", "getdate"]

STEP_PACK = 20000
STEP_GET_MENU = 16
STEP_GET_PREMATCH = 3

PREMATCH_GET_COUNTRY = 1
PREMATCH_GET_CHAMPIONSHIP = 2
PREMATCH_GET_EVENT = 3
PREMATCH_GET_LINE = 4
PREMATCH_UPDATE_EVENT_TIME = 31
PREMATCH_DELETE_EVENT = 32
PREMATCH_UPDATE_EVENT_ADD = 33
PREMATCH_UPDATE_EVENT = 34
PREMATCH_DELETE_LINE = 42
PREMATCH_UPDATE_LINE = 43

# Winline sends event times as Moscow wall-clock seconds (TZ_OFFSET_MS = 108e5 in JS).
MSK_OFFSET_S = 3 * 3600

# Debug summary (single JSON object per fetch; never printed to stdout).
DEBUG_PATH = os.getenv(
    "WINLINE_WS_DEBUG",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "winline_ws_debug.jsonl"),
)


class WinlineParseError(ValueError):
    """Raised when a Winline binary frame cannot be parsed safely."""


# --------------------------------------------------------------------------
# Binary reader (little-endian, mirrors the JS DataView helpers)
# --------------------------------------------------------------------------

class _Reader:
    __slots__ = ("buf", "seek")

    def __init__(self, buf: bytes, seek: int = 0):
        self.buf = buf
        self.seek = seek

    def remaining(self) -> int:
        return len(self.buf) - self.seek

    def byte(self) -> int:
        if self.seek + 1 > len(self.buf):
            raise WinlineParseError(f"EOF reading byte at {self.seek}/{len(self.buf)}")
        v = self.buf[self.seek]
        self.seek += 1
        return v

    def short(self) -> int:
        if self.seek + 2 > len(self.buf):
            raise WinlineParseError(f"EOF reading short at {self.seek}/{len(self.buf)}")
        v = self.buf[self.seek] | (self.buf[self.seek + 1] << 8)
        self.seek += 2
        return v

    def int(self) -> int:
        if self.seek + 4 > len(self.buf):
            raise WinlineParseError(f"EOF reading int at {self.seek}/{len(self.buf)}")
        b = self.buf
        v = b[self.seek] | (b[self.seek + 1] << 8) | (b[self.seek + 2] << 16) | (b[self.seek + 3] << 24)
        self.seek += 4
        return v

    def sint(self) -> int:
        v = self.int()
        if v > 2147483648:
            v -= 4294967296
        return v

    def utf(self) -> str:
        n = self.short()
        if self.seek + n > len(self.buf):
            raise WinlineParseError(f"EOF reading utf({n}) at {self.seek}/{len(self.buf)}")
        raw = self.buf[self.seek:self.seek + n]
        self.seek += n
        end = raw.find(b"\x1b")
        if end >= 0:
            raw = raw[:end]
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp1251", errors="replace")

    def skip(self, n: int) -> None:
        self.seek += max(0, n)


# --------------------------------------------------------------------------
# Menu (step 16): sports + tipLines market table
# --------------------------------------------------------------------------

def _parse_menu(payload: bytes) -> Dict[str, Any]:
    """Parse GET_MENU payload.

    Returns {"sports": {id: name}, "tips": {id: tip}, "tvs": {id: name},
             "variables": {int: int}}.
    """
    r = _Reader(payload, 0)
    sports: Dict[int, str] = {}
    n_sports = r.int()
    for _ in range(n_sports):
        sid = r.int()
        r.int()                       # sort
        name = r.utf()
        for _ in range(9):            # NP RT FT HT P OT PEN Z W
            r.utf()
        if sid != 98:
            sports[sid] = name

    tips: Dict[int, dict] = {}
    n_tips = r.int()
    for _ in range(n_tips):
        tid = r.int()
        sports_str = r.utf()
        favorite = r.int()
        count_v = r.int()
        src = r.int()
        free_text = r.utf()
        for _ in range(30):
            r.utf()
        tips[tid] = {
            "id": tid,
            "sports": sports_str,
            "favorite": favorite,
            "countV": count_v,
            "idTipEventSrc": src,
            "idTipEvent": {51: 5, 61: 6, 71: 7}.get(src, src),
            "freeTextR": free_text,
        }

    tvs: Dict[int, str] = {}
    n_tv = r.int()
    for _ in range(n_tv):
        tvid = r.int()
        tvs[tvid] = r.utf()

    variables: Dict[int, int] = {}
    n_vars = r.int()
    for _ in range(n_vars):
        key = r.byte()
        variables[key] = r.int()

    return {"sports": sports, "tips": tips, "tvs": tvs, "variables": variables}


# --------------------------------------------------------------------------
# Prematch (step 3): events + lines
# --------------------------------------------------------------------------

def _read_widgets(r: _Reader) -> None:
    """Re(reader, event): TLV block inside readEvent."""
    length = r.short()
    end = r.seek + length
    while r.seek < end:
        kind = r.byte()
        size = r.byte()
        if kind == 1:
            stop = r.seek + size
            while r.seek < stop:
                r.short()
        elif kind == 2:
            r.byte()
            r.byte()
        elif kind == 3:
            r.byte()
        elif kind == 4:
            stop = r.seek + size
            while r.seek < stop:
                r.byte()
                r.byte()
        else:
            r.skip(size)


def _read_event(r: _Reader, default_championship: int, update: bool = False) -> dict:
    ev_id = r.int()
    r.int()          # idRadar
    r.int()          # idNative
    r.byte()         # provider
    r.byte()         # category
    r.byte()         # idLive
    r.byte()         # linesAvailability
    r.byte()         # discard
    r.byte()         # discard
    _read_widgets(r)
    championship = r.int() if update else default_championship
    date_raw = r.int()
    r.byte()         # count_add_line
    r.byte()         # isOD
    home = r.utf()
    away = r.utf()
    return {
        "id": ev_id,
        "championship": championship,
        "date": date_raw,
        "home": home,
        "away": away,
    }


def _read_line(r: _Reader, current_event: int, tips: Dict[int, dict],
               explicit_event: bool = False) -> Optional[dict]:
    line_id = r.int()
    event_id = r.int() if explicit_event else current_event
    id_tip_market = r.short()
    r.short()        # margin 1 (Je.read)
    r.short()        # margin 2 (Je.read)
    tip = tips.get(id_tip_market)
    if tip is None:
        # JS returns early without consuming V -> stream would desync.
        raise WinlineParseError(f"unknown tip market {id_tip_market} at {r.seek}/{len(r.buf)}")
    src = int(tip.get("idTipEventSrc") or 0)

    if src in (3, 6):
        r.byte()     # favorite
        r.short()    # koef
    elif src in (4, 7):
        r.short()    # koef
    elif src in (51, 151):
        pass
    elif src == 61:
        r.byte()     # favorite
        r.short()    # koef
    elif src == 71:
        r.short()    # koef

    v = [r.short() / 100.0, r.short() / 100.0]
    if src in (2, 5, 51):
        v.append(r.short() / 100.0)
    elif src == 9:
        v.append(r.short() / 100.0)
        v.append(r.short() / 100.0)

    return {
        "id": line_id,
        "idEvent": event_id,
        "idTipMarket": id_tip_market,
        "src": src,
        "V": v,
    }


def _parse_prematch(payload: bytes, tips: Dict[int, dict]) -> Dict[str, Any]:
    """Parse GET_PREMATCH payload.

    Returns {"events": [...], "lines": [...], "championships": {id: {...}},
             "sports": {id: {}}}.
    """
    if len(payload) < 17:
        raise WinlineParseError(f"prematch payload too short ({len(payload)})")

    events: List[dict] = []
    lines: List[dict] = []
    championships: Dict[int, dict] = {}
    countries: Dict[int, str] = {}

    r = _Reader(payload, 16)   # JS: seek = stream.length-1, readByte, seek = 16
    championship = -1
    current_event = -1

    while r.remaining() > 0:
        sub = r.byte()
        if sub == PREMATCH_GET_COUNTRY:
            cid = r.int()
            r.int()              # id
            name = r.utf()
            r.int(); r.byte(); r.short(); r.short(); r.byte()
            countries[cid] = name
        elif sub == PREMATCH_GET_CHAMPIONSHIP:
            cid = r.int()
            id_sport = r.int()
            id_country = r.int()
            name = r.utf()
            id_sort = r.sint()   # idSort
            code = r.int()
            count_special = r.int()
            level = r.byte()     # levelOnSite
            sort_level = r.int() # idSortLevel
            sort_new = r.int()   # idSortNewLevel
            championships[cid] = {
                "id": cid, "idSport": id_sport, "idCountry": id_country, "name": name,
                "idSort": id_sort, "code": code, "countSpecial": count_special,
                "levelOnSite": level, "idSortLevel": sort_level, "idSortNewLevel": sort_new,
            }
            championship = cid
        elif sub == PREMATCH_GET_EVENT:
            ev = _read_event(r, championship, update=False)
            events.append(ev)
            current_event = ev["id"]
        elif sub == PREMATCH_GET_LINE:
            ln = _read_line(r, current_event, tips, explicit_event=False)
            if ln is not None:
                lines.append(ln)
        elif sub == PREMATCH_UPDATE_EVENT:
            ev = _read_event(r, championship, update=True)
            events.append(ev)
            current_event = ev["id"]
        elif sub == PREMATCH_UPDATE_EVENT_TIME:
            r.int(); r.int()
        elif sub == PREMATCH_DELETE_EVENT:
            r.int()
        elif sub == PREMATCH_DELETE_LINE:
            r.int()
        elif sub == PREMATCH_UPDATE_EVENT_ADD:
            r.int(); r.byte(); r.byte()
        elif sub == PREMATCH_UPDATE_LINE:
            ln = _read_line(r, current_event, tips, explicit_event=True)
            if ln is not None:
                lines.append(ln)
        else:
            raise WinlineParseError(f"unknown prematch sub-step {sub} at seek {r.seek - 1}/{len(payload)}")

    return {"events": events, "lines": lines, "championships": championships,
            "countries": countries}


# --------------------------------------------------------------------------
# Frame decoding (gzip + LE step + STEP_PACK)
# --------------------------------------------------------------------------

def _inflate(raw: bytes) -> bytes:
    if len(raw) >= 2 and raw[0] == 0x1F and raw[1] == 0x8B:
        try:
            return zlib.decompress(raw, 16 + 15)
        except zlib.error:
            # JS skips the 10-byte gzip header and inflates raw deflate.
            return zlib.decompress(raw[10:], -15)
    return raw


def _decode_frame(raw: bytes) -> List[Tuple[int, bytes]]:
    """Decode one raw WS message into [(step, payload_bytes), ...]."""
    try:
        buf = _inflate(raw)
    except Exception:
        return []
    out: List[Tuple[int, bytes]] = []
    if len(buf) < 2:
        return out
    step = buf[0] | (buf[1] << 8)
    if step == STEP_PACK:
        i = 2
        n = len(buf)
        while i + 4 <= n:
            size = int.from_bytes(buf[i:i + 4], "little")
            i += 4
            sub = buf[i:i + size]
            i += size
            if len(sub) >= 2:
                out.append((sub[0] | (sub[1] << 8), sub[2:]))
    else:
        out.append((step, buf[2:]))
    return out


# --------------------------------------------------------------------------
# Odds extraction
# --------------------------------------------------------------------------

def _is_fulltime_1x2_tip(tip: dict) -> bool:
    """True for main full-time 1X2 markets (regular + esports variant)."""
    src = int(tip.get("idTipEventSrc") or 0)
    text = str(tip.get("freeTextR") or "")
    if src == 2 and "1X2" in text and "HT" not in text and "OT" not in text and "PEN" not in text:
        return True
    if src == 51 and "1X2" in text:
        return True
    return False


def _build_1x2_events(
    events: List[dict],
    lines: List[dict],
    tips: Dict[int, dict],
    championships: Dict[int, dict],
    sports: Dict[int, str],
    max_events: int,
    countries: Optional[Dict[int, str]] = None,
) -> List[dict]:
    ev_by_id = {e["id"]: e for e in events}
    primary_tip_ids = {tid for tid, t in tips.items() if _is_fulltime_1x2_tip(t) and int(t.get("idTipEventSrc") or 0) == 2}
    fallback_tip_ids = {tid for tid, t in tips.items() if _is_fulltime_1x2_tip(t) and int(t.get("idTipEventSrc") or 0) == 51}

    primary: Dict[int, dict] = {}
    fallback: Dict[int, dict] = {}
    for ln in lines:
        if len(ln.get("V") or []) < 3:
            continue
        mid = ln.get("idTipMarket")
        if mid in primary_tip_ids:
            primary.setdefault(ln["idEvent"], ln)
        elif mid in fallback_tip_ids:
            fallback.setdefault(ln["idEvent"], ln)

    out: List[dict] = []
    for ev_id, ev in ev_by_id.items():
        ln = primary.get(ev_id) or fallback.get(ev_id)
        if not ln:
            continue
        home = (ev.get("home") or "").strip()
        away = (ev.get("away") or "").strip()
        if not home or not away:
            continue
        v = ln["V"]
        h, d, a = float(v[0]), float(v[1]), float(v[2])
        if min(h, d, a) < 1.0:
            continue
        champ = championships.get(ev.get("championship")) or {}
        sport_id = champ.get("idSport")
        sport = "football" if sport_id == 1 else (sports.get(sport_id) or "football")
        country = (countries or {}).get(champ.get("idCountry"), "") or ""
        raw_date = int(ev.get("date") or 0)
        start = ""
        if raw_date > 0:
            start = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(raw_date - MSK_OFFSET_S))
        out.append({
            "id": str(ev_id),
            "event_id": ev_id,
            "home": home,
            "away": away,
            "home_coef": h,
            "draw_coef": d,
            "away_coef": a,
            "vlen": 3,
            "date": raw_date,
            "start": start,
            "league": champ.get("name") or "",
            "sport": sport or "football",
            "sport_id": sport_id,
            "country": country,
            "level": champ.get("levelOnSite"),
            "sort_level": champ.get("idSortLevel"),
            "sort_new": champ.get("idSortNewLevel"),
            "market_id": int(ln.get("idTipMarket") or 0),
            "line_id": int(ln.get("id") or 0),
        })

    return _select_1x2_events(out, max_events)


def _select_1x2_events(out: List[dict], max_events: int) -> List[dict]:
    """Pick at most max_events with a healthy mix of sports and normal leagues.

    A plain "soonest first" or "football first" cut either floods the store with
    esports/lower divisions or drops hockey (KHL/NHL) and basketball (NBA) entirely.
    Quotas (of max_events): football 57% normal + 7% other categories, hockey 15%,
    basketball 10%, remaining sports up to 5% each. Unused quota is backfilled from
    the rest, normal categories and higher-tier leagues first, then soonest.
    """
    total = max(1, int(max_events))
    if not out:
        return []
    meta = {}
    for e in out:
        cat = leagues.classify(
            e.get("sport", ""), e.get("league", ""), e.get("country", ""), source="winline",
            sport_id=e.get("sport_id"), level=e.get("level"),
            sort_level=e.get("sort_level"), sort_new=e.get("sort_new"))
        meta[e["id"]] = (leagues.canonical_sport(e.get("sport", ""), e.get("sport_id")),
                         cat in leagues.DEFAULT_CATEGORIES, leagues.category_priority(cat))
    normal_key = lambda e: (0 if meta[e["id"]][1] else 1, meta[e["id"]][2],
                            e["date"] or 0, e["id"])
    date_key = lambda e: (e["date"] or 0, e["id"])
    sport = lambda e: meta[e["id"]][0]

    n_fb = int(round(total * 0.57))
    n_fb_other = int(round(total * 0.07))
    n_hk = int(round(total * 0.15))
    n_bk = int(round(total * 0.10))
    other_total = max(0, total - n_fb - n_fb_other - n_hk - n_bk)
    per_cap = max(1, int(round(total * 0.05)))

    picked: List[dict] = []
    used = set()

    def take(rows: List[dict], quota: int, key=normal_key) -> None:
        if quota <= 0:
            return
        got = [e for e in sorted(rows, key=key) if e["id"] not in used][:quota]
        for e in got:
            picked.append(e)
            used.add(e["id"])

    take([e for e in out if sport(e) == "football"], n_fb)
    take([e for e in out if sport(e) == "football" and not meta[e["id"]][1]],
         n_fb_other, key=date_key)
    take([e for e in out if sport(e) == "hockey"], n_hk)
    take([e for e in out if sport(e) == "basketball"], n_bk)

    per: Dict[str, int] = {}
    n_other = 0
    for e in sorted([e for e in out if sport(e) not in ("football", "hockey", "basketball")],
                    key=normal_key):
        if n_other >= other_total:
            break
        sp = sport(e)
        if per.get(sp, 0) >= per_cap:
            continue
        picked.append(e)
        used.add(e["id"])
        per[sp] = per.get(sp, 0) + 1
        n_other += 1

    if len(picked) < total:
        for e in sorted([e for e in out if e["id"] not in used], key=normal_key):
            if len(picked) >= total:
                break
            picked.append(e)
            used.add(e["id"])
    return picked[:total]


def _write_debug(summary: dict) -> None:
    if not DEBUG_PATH:
        return
    try:
        os.makedirs(os.path.dirname(DEBUG_PATH), exist_ok=True)
        with open(DEBUG_PATH, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(summary, ensure_ascii=False) + "\n")
    except Exception:
        pass


# --------------------------------------------------------------------------
# Main WS fetch
# --------------------------------------------------------------------------

async def _fetch_winline_lines(
    ws_url: str = WS_URL,
    timeout_s: float = 12.0,
    max_events: int = 300,
) -> List[dict]:
    """Connect, init, read menu + prematch, return full-time 1X2 events."""
    if ws_connect is None:
        raise FeedError("winline: websockets library is not installed (parse/import error)")

    t_start = time.monotonic()
    deadline = t_start + max(1.0, float(timeout_s))
    summary: Dict[str, Any] = {
        "ts": time.time(),
        "ok": False,
        "steps": [],
        "menu_tips": 0,
        "events_total": 0,
        "lines_total": 0,
        "out": 0,
        "error": "",
    }

    menu: Optional[Dict[str, Any]] = None
    pending_prematch: Optional[bytes] = None
    prematch: Optional[Dict[str, Any]] = None
    last_err = ""

    try:
        async with ws_connect(
            ws_url,
            open_timeout=timeout_s,
            close_timeout=3,
            max_size=64 * 1024 * 1024,
            ping_interval=None,
        ) as ws:
            for cmd in INIT_COMMANDS:
                await ws.send(cmd)
                await asyncio.sleep(0.02)

            while time.monotonic() < deadline:
                if menu is not None and prematch is not None:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    msg = await asyncio.wait_for(ws.recv(), timeout=min(remaining, 1.5))
                except asyncio.TimeoutError:
                    if prematch is None and time.monotonic() >= deadline:
                        last_err = "timeout waiting for Winline prematch frame"
                        break
                    continue
                except ConnectionClosed as ex:
                    last_err = f"connection closed: {ex}"
                    break

                raw = msg if isinstance(msg, bytes) else msg.encode("utf-8")
                for step, payload in _decode_frame(raw):
                    if len(summary["steps"]) < 30:
                        summary["steps"].append([step, len(payload)])
                    try:
                        if step == STEP_GET_MENU:
                            menu = _parse_menu(payload)
                            summary["menu_tips"] = len(menu["tips"])
                        elif step == STEP_GET_PREMATCH:
                            if menu is None:
                                pending_prematch = payload
                            else:
                                prematch = _parse_prematch(payload, menu["tips"])
                    except WinlineParseError as ex:
                        last_err = f"parse error: {ex}"
                        summary["error"] = last_err
                        # keep waiting: a later frame may still be parseable
                        continue

                if menu is not None and pending_prematch is not None and prematch is None:
                    try:
                        prematch = _parse_prematch(pending_prematch, menu["tips"])
                    except WinlineParseError as ex:
                        last_err = f"parse error: {ex}"
                        summary["error"] = last_err
                    pending_prematch = None

    except asyncio.TimeoutError:
        last_err = "winline ws timeout (connect/handshake)"
    except OSError as ex:
        last_err = f"winline ws connection error: {ex}"
    except Exception as ex:  # noqa: BLE001 - network layer
        last_err = f"winline ws failed: {ex}"

    summary["elapsed_s"] = round(time.monotonic() - t_start, 3)
    summary["error"] = summary["error"] or last_err

    if menu is None or prematch is None:
        if not summary["error"]:
            summary["error"] = "timeout waiting for Winline menu/prematch frames"
        _write_debug(summary)
        return []

    events = prematch["events"]
    lines = prematch["lines"]
    summary["events_total"] = len(events)
    summary["lines_total"] = len(lines)

    out = _build_1x2_events(
        events, lines, menu["tips"], prematch["championships"], menu["sports"], max_events,
        countries=prematch.get("countries"),
    )
    summary["out"] = len(out)
    summary["ok"] = bool(out)
    if not out:
        summary["error"] = "empty response: no full-time 1X2 odds parsed"
    _write_debug(summary)
    return out


async def fetch_winline_prematch_1x2(
    ws_url: str = WS_URL,
    timeout_s: float = 12.0,
    max_events: int = 300,
) -> List[dict]:
    return await _fetch_winline_lines(ws_url, timeout_s=timeout_s, max_events=max_events)


def fetch_winline_prematch_sync(
    ws_url: str = WS_URL,
    timeout_s: float = 12.0,
    max_events: int = 300,
) -> List[dict]:
    """Synchronous wrapper (works with or without a running event loop)."""
    coro = _fetch_winline_lines(ws_url, timeout_s=timeout_s, max_events=max_events)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Called from inside a running loop: run in an isolated thread/loop.
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()
