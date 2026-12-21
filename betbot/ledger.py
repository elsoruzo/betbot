"""Paper-trading ledger (SQLite) with honest model verification.

No real bookmaker integration, by design.  Every bet stores the model probability,
the market probability, the price taken and (when known) the closing price and the
final score.  ``auto_settle`` matches open bets against the historical ``results``
table so paper bets settle themselves once the match is played, and
``verification`` answers the only question that matters: was the model right, and
by how much — expected wins vs actual wins, Brier/log-loss against the market,
calibration (ECE), closing-line value and ROI with a bootstrap confidence interval.
"""
from __future__ import annotations

import datetime as dt
import math
import sqlite3
import threading
import time

from . import stats as st

RESULTS = ("win", "lose", "void")
OUTCOMES = ("home", "draw", "away")

# Columns added after the first release; ``_migrate`` adds any that are missing so an
# older ledger.db (restored from the cloud snapshot) keeps working unchanged.
_EXTRA_COLUMNS = (
    ("event_id", "TEXT"), ("league", "TEXT"), ("sport", "TEXT"),
    ("home", "TEXT"), ("away", "TEXT"), ("event_start", "TEXT"),
    ("market_p", "REAL"), ("model_p", "REAL"),
    ("odds_close", "REAL"), ("clv", "REAL"), ("score", "TEXT"),
    ("settle_source", "TEXT"), ("settled_ts", "REAL"), ("expected_pnl", "REAL"),
)


def _norm(name) -> str:
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


def _tokens(name) -> set:
    return {t for t in "".join(ch if ch.isalnum() else " " for ch in str(name or "").lower()).split() if t}


def _iso_date(value) -> str:
    return str(value or "")[:10]


def _days_apart(a: str, b: str) -> int | None:
    try:
        return abs((dt.date.fromisoformat(_iso_date(a)) - dt.date.fromisoformat(_iso_date(b))).days)
    except ValueError:
        return None


_CLUB_SUFFIX_TOKENS = {"fc", "afc", "cf", "sc", "cd", "ac", "fk", "sk", "club", "football",
                       "futbol", "calcio", "the"}


def _name_match(a: str, b: str) -> bool:
    """Conservative team-name comparison for matching a fixture to a stored result.

    Exact normalised names, then token similarity (Jaccard >= 0.5 with 3+ letter prefix
    matching, so "Man United" ~ "Manchester United").  A contained name only matches when
    the extra words are generic club suffixes ("Arsenal" ~ "Arsenal FC", but not
    "Arsenal" ~ "Arsenal de Sarandi").
    """
    na, nb = _norm(a), _norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    if min(len(na), len(nb)) >= 4 and (na in nb or nb in na):
        short_t, long_t = (ta, tb) if len(na) <= len(nb) else (tb, ta)
        if (long_t - short_t) <= _CLUB_SUFFIX_TOKENS:
            return True

    def tok_match(x: str, y: str) -> bool:
        return x == y or (min(len(x), len(y)) >= 3 and (x.startswith(y) or y.startswith(x)))

    common = sum(1 for x in ta if any(tok_match(x, y) for y in tb))
    union = len(ta) + len(tb) - common
    # Jaccard >= 0.5: "Man United" ~ "Manchester United" passes, while
    # "Manchester City" vs "Manchester United" does not (1 shared of 3).
    return union > 0 and common / union >= 0.5


def _r(x, nd: int = 6):
    if x is None:
        return None
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None
    return round(float(x), nd)


class Ledger:
    def __init__(self, path: str, start_bankroll: float):
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.start = start_bankroll
        self.lock = threading.RLock()
        with self.lock, self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS bets(
                id INTEGER PRIMARY KEY, ts REAL, event TEXT, outcome TEXT, book TEXT,
                odds REAL, stake REAL, p REAL, status TEXT DEFAULT 'open', pnl REAL DEFAULT 0)""")
            self._migrate()

    def _migrate(self) -> None:
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(bets)")}
        for name, ddl in _EXTRA_COLUMNS:
            if name not in cols:
                self.db.execute(f"ALTER TABLE bets ADD COLUMN {name} {ddl}")
        # Backfill the expected PnL of legacy rows so verification includes them.
        self.db.execute(
            "UPDATE bets SET expected_pnl = stake * (p * odds - 1) "
            "WHERE expected_pnl IS NULL AND p IS NOT NULL")

    # ---- mutations -------------------------------------------------------
    def place(self, event: str, outcome: str, book: str, odds: float, stake: float, p: float,
              *, event_id: str | None = None, league: str = "", sport: str = "",
              home: str | None = None, away: str | None = None, event_start: str = "",
              market_p: float | None = None, model_p: float | None = None) -> int:
        expected = stake * (p * odds - 1.0) if p is not None else None
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO bets(ts,event,outcome,book,odds,stake,p,event_id,league,sport,"
                "home,away,event_start,market_p,model_p,expected_pnl) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), event, outcome, book, odds, stake, p, event_id, league or "",
                 sport or "", home, away, event_start or "", market_p, model_p, expected))
        return cur.lastrowid

    def settle(self, bet_id: int, result: str, score: str | None = None,
               odds_close: float | None = None, source: str = "manual"):
        if result not in RESULTS:
            raise ValueError(f"result must be one of {RESULTS}")
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT odds,stake,status,score,odds_close,clv FROM bets WHERE id=?",
                (bet_id,)).fetchone()
            if not row or row["status"] != "open":
                return None
            odds, stake = row["odds"], row["stake"]
            pnl = {"win": stake * (odds - 1), "lose": -stake, "void": 0.0}[result]
            close = odds_close if (odds_close is not None and odds_close > 1) else row["odds_close"]
            clv = (odds / close - 1.0) if (close and close > 1 and odds) else row["clv"]
            self.db.execute(
                "UPDATE bets SET status=?, pnl=?, score=COALESCE(?, score), odds_close=?, clv=?, "
                "settle_source=?, settled_ts=? WHERE id=?",
                (result, pnl, score if score not in (None, "") else None, close, clv,
                 source, time.time(), bet_id))
        return pnl

    def update(self, bet_id: int, changes: dict) -> dict | None:
        """Edit a paper bet (open or settled) and recompute derived numbers.

        ``changes`` may contain outcome, book, odds, stake, p, market_p, model_p,
        event_start, result, score and odds_close.  ``result`` changes the settlement
        status; PnL, expected PnL and CLV are recalculated from the merged row so an
        edited bet never keeps stale derived values.
        """
        allowed = {"outcome", "book", "odds", "stake", "p", "market_p", "model_p",
                   "event_start", "result", "score", "odds_close"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"cannot edit: {sorted(unknown)}")
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM bets WHERE id=?", (bet_id,)).fetchone()
            if not row:
                return None
            cur = dict(row)
            upd: dict = {}

            def prob(name):
                v = changes[name]
                if v is None:
                    return None
                v = float(v)
                if not (0 < v < 1 and math.isfinite(v)):
                    raise ValueError(f"{name} must be between 0 and 1")
                return v

            if "outcome" in changes:
                if changes["outcome"] not in OUTCOMES:
                    raise ValueError(f"outcome must be one of {OUTCOMES}")
                upd["outcome"] = changes["outcome"]
            if "book" in changes:
                book = str(changes["book"] if changes["book"] is not None else "").strip()
                if not book:
                    raise ValueError("book cannot be empty")
                upd["book"] = book[:40]
            if "odds" in changes:
                if changes["odds"] is None:
                    raise ValueError("odds cannot be empty")
                odds = float(changes["odds"])
                if not (odds > 1 and math.isfinite(odds)):
                    raise ValueError("odds must be greater than 1")
                upd["odds"] = odds
            if "stake" in changes:
                if changes["stake"] is None:
                    raise ValueError("stake cannot be empty")
                stake = float(changes["stake"])
                if not (stake > 0 and math.isfinite(stake)):
                    raise ValueError("stake must be greater than 0")
                upd["stake"] = stake
            for name in ("p", "market_p", "model_p"):
                if name in changes:
                    upd[name] = prob(name)
            if "event_start" in changes:
                upd["event_start"] = str(changes["event_start"] or "")[:40]
            if "result" in changes:
                if changes["result"] not in RESULTS:
                    raise ValueError(f"result must be one of {RESULTS}")
                upd["status"] = changes["result"]
                upd["settle_source"] = "manual:edit"
                upd["settled_ts"] = time.time()
            if "score" in changes:
                score = changes["score"]
                upd["score"] = str(score).strip()[:20] if score not in (None, "") else None
            if "odds_close" in changes:
                close = changes["odds_close"]
                if close in (None, ""):
                    upd["odds_close"] = None
                else:
                    close = float(close)
                    if not (close > 1 and math.isfinite(close)):
                        raise ValueError("closing odds must be greater than 1")
                    upd["odds_close"] = close

            merged = dict(cur, **upd)
            odds, stake = float(merged["odds"]), float(merged["stake"])
            p = merged.get("p")
            upd["expected_pnl"] = (stake * (float(p) * odds - 1.0)) if p is not None else None
            status = merged.get("status") or "open"
            if status in RESULTS:
                upd["pnl"] = {"win": stake * (odds - 1.0), "lose": -stake, "void": 0.0}[status]
            else:
                upd["pnl"] = 0.0
            close = merged.get("odds_close")
            if close is not None and float(close) > 1 and odds:
                upd["clv"] = odds / float(close) - 1.0
            else:
                upd["clv"] = None
            cols = ", ".join(f"{k}=?" for k in upd)
            self.db.execute(f"UPDATE bets SET {cols} WHERE id=?", (*upd.values(), bet_id))
            out = self.db.execute("SELECT * FROM bets WHERE id=?", (bet_id,)).fetchone()
            return dict(out) if out else None

    def delete(self, bet_id: int) -> bool:
        with self.lock, self.db:
            cur = self.db.execute("DELETE FROM bets WHERE id=?", (bet_id,))
            return cur.rowcount > 0

    def auto_settle(self, store) -> list[dict]:
        """Settle open 1X2 paper bets whose match now appears in ``store.results()``.

        Matching is deliberately conservative: both team names must agree (exact normalised
        form, containment, or majority token overlap) and, when the event start time is
        known, the result date must be within two days.  The closing 1X2 prices stored with
        the result give the closing line for CLV; bets without a closing price still settle.
        """
        with self.lock:
            open_bets = [dict(r) for r in self.db.execute(
                "SELECT * FROM bets WHERE status='open' ORDER BY id").fetchall()]
        if not open_bets:
            return []
        results = store.results()
        by_pair: dict[tuple, list] = {}
        for r in results:
            by_pair.setdefault((_norm(r.get("home")), _norm(r.get("away"))), []).append(r)
        # Candidate shortlist for fuzzy matches: any result sharing a token with either side.
        token_index: dict[str, set] = {}
        for i, r in enumerate(results):
            for tok in _tokens(r.get("home")) | _tokens(r.get("away")):
                token_index.setdefault(tok, set()).add(i)

        settled_ids: set[int] = set()
        out: list[dict] = []
        for bet in open_bets:
            if bet.get("outcome") not in OUTCOMES:
                continue
            home, away = bet.get("home"), bet.get("away")
            if (not home or not away) and bet.get("event"):
                parts = str(bet["event"]).split(" - ")
                if len(parts) == 2:
                    home, away = parts[0].strip(), parts[1].strip()
            if not home or not away:
                continue
            exact = by_pair.get((_norm(home), _norm(away)), [])
            candidates = list(exact)
            if not candidates:
                idxs: set[int] = set()
                for tok in _tokens(home) | _tokens(away):
                    idxs |= token_index.get(tok, set())
                candidates = [results[i] for i in sorted(idxs)
                              if _name_match(home, results[i].get("home"))
                              and _name_match(away, results[i].get("away"))]
            if not candidates:
                continue
            start = bet.get("event_start") or ""
            if start:
                dated = [r for r in candidates
                         if (_days_apart(r.get("date"), start) is not None
                             and _days_apart(r.get("date"), start) <= 2)]
                candidates = dated or []
            if not candidates:
                continue
            # Nearest to the event start (or the latest result if no date was stored).
            if start:
                best = min(candidates, key=lambda r: (_days_apart(r.get("date"), start),
                                                      -int(r.get("id") or 0)))
            else:
                best = max(candidates, key=lambda r: (_iso_date(r.get("date")), int(r.get("id") or 0)))
            hg, ag = best.get("hg"), best.get("ag")
            if hg is None or ag is None:
                continue
            actual = "home" if hg > ag else "draw" if hg == ag else "away"
            result = "win" if bet["outcome"] == actual else "lose"
            close = {"home": best.get("oh"), "draw": best.get("od"), "away": best.get("oa")}.get(bet["outcome"])
            odds_close = float(close) if close and float(close) > 1 else None
            score = f"{hg}:{ag}"
            pnl = self.settle(bet["id"], result, score=score, odds_close=odds_close,
                              source="auto:results")
            if pnl is None:
                continue
            settled_ids.add(bet["id"])
            clv = (bet["odds"] / odds_close - 1.0) if odds_close else None
            out.append({"id": bet["id"], "event": bet.get("event"), "outcome": bet["outcome"],
                        "result": result, "pnl": round(pnl, 2), "score": score,
                        "odds_taken": bet["odds"], "odds_close": odds_close,
                        "clv": _r(clv, 4)})
        return out

    # ---- reads -----------------------------------------------------------
    def list(self, limit: int = 50, status: str | None = None) -> list:
        with self.lock:
            if status:
                rows = self.db.execute(
                    "SELECT * FROM bets WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit)).fetchall()
            else:
                rows = self.db.execute("SELECT * FROM bets ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get(self, bet_id: int):
        row = self.db.execute("SELECT * FROM bets WHERE id=?", (bet_id,)).fetchone()
        return dict(row) if row else None

    def bankroll(self) -> dict:
        with self.lock:
            pnl = self.db.execute(
                "SELECT COALESCE(SUM(pnl),0) FROM bets WHERE status!='open'").fetchone()[0]
            open_ = self.db.execute(
                "SELECT COALESCE(SUM(stake),0) FROM bets WHERE status='open'").fetchone()[0]
        return {"start": self.start, "balance": round(self.start + pnl, 2),
                "in_play": round(open_, 2), "free": round(self.start + pnl - open_, 2)}

    def stats(self) -> dict:
        v = self.verification()
        with self.lock:
            open_ = self.db.execute("SELECT COUNT(*) FROM bets WHERE status='open'").fetchone()[0]
        out = {"settled": v["n"], "wins": v["wins"], "win_rate": v["hit_rate"],
               "staked": v["staked"], "pnl": v["pnl"], "roi": v["roi"],
               "max_drawdown": v["max_drawdown"], "open": open_,
               "bankroll": self.bankroll(), "voids": v["voids"],
               "expected_pnl": v["expected_pnl"], "expected_roi": v["expected_roi"],
               "mean_model_p": v["mean_p"], "verification": v}
        return out

    def pnls(self) -> list:
        """Settled per-bet PnL, for bootstrap confidence intervals on the edge."""
        with self.lock:
            rows = self.db.execute(
                "SELECT pnl FROM bets WHERE status!='open' ORDER BY id").fetchall()
        return [r["pnl"] for r in rows]

    # ---- verification ----------------------------------------------------
    def verification(self) -> dict:
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM bets WHERE status!='open' ORDER BY settled_ts, id").fetchall()]
        voids = [r for r in rows if r["status"] == "void"]
        res = [r for r in rows if r["status"] in ("win", "lose")]
        n = len(res)
        wins = sum(1 for r in res if r["status"] == "win")
        staked = sum(float(r["stake"] or 0.0) for r in res)
        pnl = sum(float(r["pnl"] or 0.0) for r in res)
        ys = [1.0 if r["status"] == "win" else 0.0 for r in res]
        p_pairs = [(float(r["p"]), y) for r, y in zip(res, ys)
                   if r.get("p") is not None and 0 < float(r["p"]) < 1]
        m_pairs = [(float(r["market_p"]), y) for r, y in zip(res, ys)
                   if r.get("market_p") is not None and 0 < float(r["market_p"]) < 1]
        mod_pairs = [(float(r["model_p"]), y) for r, y in zip(res, ys)
                     if r.get("model_p") is not None and 0 < float(r["model_p"]) < 1]

        def scores(pairs):
            if not pairs:
                return {}
            ps, yy = zip(*pairs)
            k = sum(yy)
            base = k / len(yy)
            brier = st.mean((p - y) ** 2 for p, y in pairs)
            eps = 1e-9
            ll = -st.mean(y * math.log(max(p, eps)) + (1 - y) * math.log(max(1 - p, eps))
                          for p, y in pairs)
            base_brier = st.mean((base - y) ** 2 for y in yy)
            base_ll = (-(base * math.log(max(base, eps)) + (1 - base) * math.log(max(1 - base, eps)))
                       if 0 < base < 1 else None)
            return {"n": len(pairs), "mean": st.mean(ps), "observed": base,
                    "brier": brier, "brier_base": base_brier,
                    "brier_skill": (1 - brier / base_brier) if base_brier > 0 else 0.0,
                    "logloss": ll, "logloss_base": base_ll,
                    "logloss_skill": (1 - ll / base_ll) if base_ll else 0.0,
                    "ece": st.ece(ps, yy, bins=5),
                    "calibration": st.calibration(ps, yy, bins=5)}

        sv = scores(p_pairs)
        mv = scores(m_pairs)
        modv = scores(mod_pairs)

        hit_rate = (wins / n) if n else 0.0
        mean_p = sv.get("mean")
        exp_wins = (mean_p * n) if mean_p is not None else None
        expected_pnl = sum(float(r["expected_pnl"]) for r in res if r.get("expected_pnl") is not None)
        has_expected = any(r.get("expected_pnl") is not None for r in res)
        if not has_expected and mean_p is not None:
            expected_pnl = sum(float(r["stake"]) * (float(r["p"]) * float(r["odds"]) - 1)
                               for r in res if r.get("p") is not None)
        roi = (pnl / staked) if staked else 0.0

        pnls = [float(r["pnl"] or 0.0) for r in res]
        if pnls:
            ci = st.bootstrap_mean(pnls)
            ratios = [(float(r["pnl"] or 0.0), float(r["stake"] or 0.0)) for r in res]
            rci = st.bootstrap_stat(
                lambda pairs: (sum(p for p, s in pairs) / sum(s for _, s in pairs))
                if sum(s for _, s in pairs) else 0.0, ratios)
            roi_ci = [rci["lo"], rci["hi"]]
            pnl_ci = [ci["lo"], ci["hi"]]
        else:
            roi_ci, pnl_ci = [0.0, 0.0], [0.0, 0.0]

        # Max drawdown in ledger order (all settled rows, void contributes 0).
        cum, peak, mdd = 0.0, 0.0, 0.0
        for r in rows:
            cum += float(r["pnl"] or 0.0)
            peak = max(peak, cum)
            mdd = max(mdd, peak - cum)

        gross_win = sum(float(r["pnl"]) for r in res if float(r["pnl"] or 0) > 0)
        gross_loss = -sum(float(r["pnl"]) for r in res if float(r["pnl"] or 0) < 0)
        profit_factor = (gross_win / gross_loss) if gross_loss > 0 else None

        clv_rows = [r for r in res if r.get("clv") is not None]
        clvs = [float(r["clv"]) for r in clv_rows]

        def group(key_fn, keys=None):
            out = {}
            names = list(keys) if keys else sorted({key_fn(r) for r in res if key_fn(r)})
            for k in names:
                sub = [r for r in res if key_fn(r) == k]
                if not sub:
                    continue
                sub_p = [float(r["p"]) for r in sub if r.get("p") is not None]
                sub_pnl = sum(float(r["pnl"] or 0) for r in sub)
                sub_staked = sum(float(r["stake"] or 0) for r in sub)
                sub_clv = [float(r["clv"]) for r in sub if r.get("clv") is not None]
                item = {"n": len(sub),
                        "wins": sum(1 for r in sub if r["status"] == "win"),
                        "hit_rate": sum(1 for r in sub if r["status"] == "win") / len(sub),
                        "pnl": round(sub_pnl, 2),
                        "roi": (sub_pnl / sub_staked) if sub_staked else 0.0}
                if sub_p:
                    item["mean_p"] = st.mean(sub_p)
                if sub_clv:
                    item["avg_clv"] = st.mean(sub_clv)
                    item["n_clv"] = len(sub_clv)
                out[k] = item
            return out

        by_outcome = group(lambda r: r.get("outcome"), OUTCOMES)
        by_book = group(lambda r: r.get("book"))

        assessment = self._assess(n, hit_rate, mean_p, roi, roi_ci,
                                  sv.get("ece"), clvs)
        return {
            "n": n, "resolved": n, "voids": len(voids), "wins": wins, "losses": n - wins,
            "hit_rate": hit_rate, "mean_p": mean_p,
            "expected_wins": exp_wins, "expected_win_rate": mean_p,
            "calibration_gap": (hit_rate - mean_p) if mean_p is not None else None,
            "staked": round(staked, 2), "pnl": round(pnl, 2), "roi": roi,
            "roi_ci": [round(roi_ci[0], 6), round(roi_ci[1], 6)],
            "pnl_ci": [round(pnl_ci[0], 2), round(pnl_ci[1], 2)],
            "expected_pnl": round(expected_pnl, 2) if has_expected or res else None,
            "expected_roi": (expected_pnl / staked) if (staked and (has_expected or res)) else None,
            "profit_factor": profit_factor, "max_drawdown": round(mdd, 2),
            "brier": sv.get("brier"), "brier_base": sv.get("brier_base"),
            "brier_skill": sv.get("brier_skill"),
            "logloss": sv.get("logloss"), "logloss_base": sv.get("logloss_base"),
            "logloss_skill": sv.get("logloss_skill"),
            "ece": sv.get("ece"), "calibration": sv.get("calibration", []),
            "market": ({"n": mv["n"], "brier": mv["brier"], "logloss": mv["logloss"],
                        "ece": mv["ece"]} if mv else None),
            "model": ({"n": modv["n"], "brier": modv["brier"], "logloss": modv["logloss"],
                       "ece": modv["ece"]} if modv else None),
            "clv": ({"n": len(clvs), "mean_clv": st.mean(clvs),
                     "median_clv": st.quantile(clvs, 0.5),
                     "beat_close_rate": sum(1 for c in clvs if c > 0) / len(clvs),
                     "avg_odds": st.mean(float(r["odds"]) for r in clv_rows),
                     "avg_odds_close": st.mean(float(r["odds_close"]) for r in clv_rows)}
                    if clvs else None),
            "by_outcome": by_outcome, "by_book": by_book,
            "assessment": assessment,
        }

    @staticmethod
    def _assess(n: int, hit_rate: float, mean_p, roi: float, roi_ci, ece, clvs) -> dict:
        notes: list[str] = []
        if n == 0:
            return {"level": "none", "calibration": "unknown", "roi": "unknown",
                    "notes": ["No settled paper bets yet. Place paper bets and settle them "
                              "(or import results and auto-settle) to measure the model."]}
        cal = "unknown"
        if mean_p is not None and n > 0:
            se = math.sqrt(max(mean_p * (1 - mean_p) / n, 1e-12))
            gap = hit_rate - mean_p
            if abs(gap) <= 1.96 * se:
                cal = "calibrated"
            elif gap < 0:
                cal = "overconfident"
            else:
                cal = "underconfident"
        if roi_ci[0] > 0:
            roi_v = "positive"
        elif roi_ci[1] < 0:
            roi_v = "negative"
        else:
            roi_v = "unproven"
        if n < 30:
            level = "insufficient"
            notes.append(f"Only {n} resolved bet(s): every estimate is noisy. "
                         "A 30+ sample is the minimum before reading the calibration.")
        elif cal == "calibrated" and roi_v == "positive":
            level = "good"
            notes.append("Hit rate matches the predicted probabilities and the ROI interval "
                         "is above zero.")
        else:
            level = "mixed" if cal == "calibrated" else "weak"
        if mean_p is not None and n:
            notes.append(f"Predicted win rate {mean_p:.1%} vs actual {hit_rate:.1%} "
                         f"({hit_rate - mean_p:+.1%}).")
        notes.append(f"ROI {roi:+.1%} (95% CI {roi_ci[0]:+.1%}..{roi_ci[1]:+.1%}); "
                     + ("the interval spans zero, so the edge is not statistically proven."
                        if roi_ci[0] <= 0 <= roi_ci[1] else
                        "the interval excludes zero."))
        if ece is not None and n:
            notes.append(f"ECE {ece:.3f} (0 = perfectly calibrated; below ~0.02 is good).")
        if clvs:
            notes.append(f"CLV over {len(clvs)} bets: {st.mean(clvs):+.2%} average, "
                         f"beat the closing line in {sum(1 for c in clvs if c > 0) / len(clvs):.0%}.")
        return {"level": level, "calibration": cal, "roi": roi_v, "notes": notes}

    def reset(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM bets")
