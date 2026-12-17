"""Paper-trading ledger (SQLite). No real bookmaker integration, by design."""
from __future__ import annotations

import sqlite3
import threading
import time

RESULTS = ("win", "lose", "void")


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

    def place(self, event: str, outcome: str, book: str, odds: float, stake: float, p: float) -> int:
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO bets(ts,event,outcome,book,odds,stake,p) VALUES(?,?,?,?,?,?,?)",
                (time.time(), event, outcome, book, odds, stake, p))
        return cur.lastrowid

    def settle(self, bet_id: int, result: str):
        if result not in RESULTS:
            raise ValueError(f"result must be one of {RESULTS}")
        with self.lock, self.db:
            row = self.db.execute("SELECT odds,stake,status FROM bets WHERE id=?", (bet_id,)).fetchone()
            if not row or row["status"] != "open":
                return None
            odds, stake = row["odds"], row["stake"]
            pnl = {"win": stake * (odds - 1), "lose": -stake, "void": 0.0}[result]
            self.db.execute("UPDATE bets SET status=?, pnl=? WHERE id=?", (result, pnl, bet_id))
        return pnl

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
        with self.lock:
            rows = self.db.execute(
                "SELECT status,stake,pnl FROM bets WHERE status!='open' ORDER BY id").fetchall()
        settled = [r for r in rows if r["status"] != "void"]
        staked = sum(r["stake"] for r in settled)
        cum, peak, mdd = 0.0, 0.0, 0.0
        for r in rows:
            cum += r["pnl"]
            peak = max(peak, cum)
            mdd = max(mdd, peak - cum)
        wins = sum(1 for r in settled if r["status"] == "win")
        return {"settled": len(settled), "wins": wins,
                "win_rate": (wins / len(settled)) if settled else 0.0,
                "staked": round(staked, 2), "pnl": round(cum, 2),
                "roi": (cum / staked) if staked else 0.0,
                "max_drawdown": round(mdd, 2),
                "open": self.db.execute(
                    "SELECT COUNT(*) FROM bets WHERE status='open'").fetchone()[0],
                "bankroll": self.bankroll()}

    def pnls(self) -> list:
        """Settled per-bet PnL, for bootstrap confidence intervals on the edge."""
        with self.lock:
            rows = self.db.execute(
                "SELECT pnl FROM bets WHERE status!='open' ORDER BY id").fetchall()
        return [r["pnl"] for r in rows]

    def reset(self) -> None:
        with self.lock, self.db:
            self.db.execute("DELETE FROM bets")
