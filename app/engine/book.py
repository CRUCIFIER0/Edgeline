"""Paper books for the strategy engine: one per strategy, cash + positions in SQLite.

Costs are a percentage of traded value per side, by product, and the same numbers are used by the
backtests (sim.SimBook), so live and backtest results are charged alike:
  CNC     0.125% a side: holding shares (STT 0.1%, stamp, exchange, DP charge, a little slippage)
  FUT     0.05% a side, plus a roll (0.10%) on positions held into a new month: stock futures
  IDXFUT  0.0175% a side: NIFTY futures (STT 0.02% on the sell, exchange, stamp, a tick of slippage)
Positions are in shares / index units; a short is a negative quantity (index futures only).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

COST = {"CNC": 0.00125, "FUT": 0.0005, "IDXFUT": 0.000175}
ROLL = {"FUT": 0.001}
DEFAULT_CAPITAL = 1_000_000.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (id TEXT PRIMARY KEY, product TEXT NOT NULL, capital REAL NOT NULL,
  cash REAL NOT NULL, created_at INTEGER NOT NULL, state TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS positions (book TEXT NOT NULL, sym TEXT NOT NULL, qty REAL NOT NULL,
  avg REAL NOT NULL, since TEXT NOT NULL, meta TEXT NOT NULL DEFAULT '{}', PRIMARY KEY (book, sym));
CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY AUTOINCREMENT, book TEXT NOT NULL, ts INTEGER NOT NULL,
  session TEXT NOT NULL, sym TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL, price REAL NOT NULL,
  cost REAL NOT NULL, pnl REAL, reason TEXT);
CREATE INDEX IF NOT EXISTS trades_book ON trades(book, id);
CREATE TABLE IF NOT EXISTS equity (book TEXT NOT NULL, date TEXT NOT NULL, equity REAL NOT NULL,
  PRIMARY KEY (book, date));
"""


class Book:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock, bid: str, product: str,
                 capital: float = DEFAULT_CAPITAL) -> None:
        self.db, self.lock, self.id, self.product = db, lock, bid, product
        with self.lock:
            if not self.db.execute("SELECT 1 FROM books WHERE id=?", (bid,)).fetchone():
                self.db.execute("INSERT INTO books (id, product, capital, cash, created_at) VALUES (?,?,?,?,?)",
                                (bid, product, capital, capital, int(time.time() * 1000)))
                self.db.commit()

    # ---------------------------------------------------------------- reads
    def row(self) -> dict:
        with self.lock:
            return dict(self.db.execute("SELECT * FROM books WHERE id=?", (self.id,)).fetchone())

    @property
    def cash(self) -> float:
        return self.row()["cash"]

    @property
    def capital(self) -> float:
        return self.row()["capital"]

    def state(self) -> dict:
        return json.loads(self.row()["state"] or "{}")

    def set_state(self, **kv) -> None:
        with self.lock:
            st = self.state()
            st.update(kv)
            self.db.execute("UPDATE books SET state=? WHERE id=?", (json.dumps(st), self.id))
            self.db.commit()

    def positions(self) -> dict[str, dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM positions WHERE book=?", (self.id,)).fetchall()
        return {r["sym"]: {"qty": r["qty"], "avg": r["avg"], "since": r["since"], "meta": json.loads(r["meta"])}
                for r in rows}

    def equity(self, price) -> float:
        """Cash + positions marked with price(sym) (falls back to the average cost)."""
        eq = self.cash
        for s, p in self.positions().items():
            eq += p["qty"] * (price(s) or p["avg"])
        return eq

    def trades(self, limit: int = 100) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM trades WHERE book=? ORDER BY id DESC LIMIT ?", (self.id, limit))]

    def last_trade(self, sym: str, like: str = "%", session: str | None = None, since: int = 0) -> dict | None:
        """The latest trade in sym whose reason matches `like` (optionally of one session, from `since` ms)."""
        with self.lock:
            r = self.db.execute("SELECT * FROM trades WHERE book=? AND sym=? AND reason LIKE ? AND ts>=? "
                                "AND (? IS NULL OR session=?) ORDER BY id DESC LIMIT 1",
                                (self.id, sym, like, since, session, session)).fetchone()
        return dict(r) if r else None

    def equity_series(self) -> list[tuple[str, float]]:
        with self.lock:
            return [(r["date"], r["equity"]) for r in self.db.execute(
                "SELECT date, equity FROM equity WHERE book=? ORDER BY date", (self.id,))]

    # ---------------------------------------------------------------- writes
    def _trade(self, session: str, sym: str, side: str, qty: float, px: float, cost: float, pnl, reason: str,
               ts: int | None = None):
        self.db.execute("INSERT INTO trades (book, ts, session, sym, side, qty, price, cost, pnl, reason) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (self.id, ts or int(time.time() * 1000), session, sym, side, qty, round(px, 4),
                         round(cost, 2), None if pnl is None else round(pnl, 2), reason))

    def trade_to(self, session: str, sym: str, target_qty: float, px: float, reason: str, meta: dict | None = None,
                 ts: int | None = None):
        """Move the position in sym to target_qty at px (buys, sells, covers or flips). `ts` (ms): when the
        trade happened, for one recorded after the fact."""
        if px is None or px <= 0:
            raise ValueError(f"no price for {sym}")
        with self.lock:
            pos = self.positions().get(sym)
            cur = pos["qty"] if pos else 0.0
            delta = target_qty - cur
            if abs(delta) < 1e-9:
                return
            c = abs(delta) * px * COST[self.product]
            cash = self.cash - delta * px - c
            pnl = None
            if pos and (target_qty == 0 or (cur > 0) != (target_qty > 0) or abs(target_qty) < abs(cur)):
                closed = min(abs(delta), abs(cur))
                pnl = closed * (px - pos["avg"]) * (1 if cur > 0 else -1) - c
            side = "BUY" if delta > 0 else "SELL"
            self._trade(session, sym, side, abs(delta), px, c, pnl, reason, ts)
            if abs(target_qty) < 1e-9:
                self.db.execute("DELETE FROM positions WHERE book=? AND sym=?", (self.id, sym))
            else:
                if pos and (cur > 0) == (target_qty > 0) and abs(target_qty) > abs(cur):
                    avg = (pos["avg"] * abs(cur) + px * abs(delta)) / abs(target_qty)       # adding
                elif pos and (cur > 0) == (target_qty > 0):
                    avg = pos["avg"]                                                        # trimming
                else:
                    avg = px                                                                # new / flipped
                since = pos["since"] if pos and (cur > 0) == (target_qty > 0) else session
                m = json.dumps(meta if meta is not None else (pos["meta"] if pos else {}))
                self.db.execute("INSERT INTO positions (book, sym, qty, avg, since, meta) VALUES (?,?,?,?,?,?) "
                                "ON CONFLICT(book, sym) DO UPDATE SET qty=excluded.qty, avg=excluded.avg, "
                                "since=excluded.since, meta=excluded.meta",
                                (self.id, sym, target_qty, avg, since, m))
            self.db.execute("UPDATE books SET cash=? WHERE id=?", (cash, self.id))
            self.db.commit()

    def set_meta(self, sym: str, meta: dict) -> None:
        with self.lock:
            self.db.execute("UPDATE positions SET meta=? WHERE book=? AND sym=?", (json.dumps(meta), self.id, sym))
            self.db.commit()

    def charge_roll(self, session: str, price) -> None:
        """Futures held into a new month pay one more round trip (the roll)."""
        r = ROLL.get(self.product)
        if not r:
            return
        with self.lock:
            total = 0.0
            for s, p in self.positions().items():
                c = abs(p["qty"]) * (price(s) or p["avg"]) * r
                total += c
                self._trade(session, s, "ROLL", abs(p["qty"]), price(s) or p["avg"], c, -c, "monthly futures roll")
            if total:
                self.db.execute("UPDATE books SET cash=cash-? WHERE id=?", (total, self.id))
                self.db.commit()

    def snapshot(self, date: str, equity: float) -> None:
        with self.lock:
            self.db.execute("INSERT INTO equity (book, date, equity) VALUES (?,?,?) "
                            "ON CONFLICT(book, date) DO UPDATE SET equity=excluded.equity", (self.id, date, equity))
            self.db.commit()

    def reset(self, capital: float) -> None:
        with self.lock:
            for t in ("positions", "trades", "equity"):
                self.db.execute(f"DELETE FROM {t} WHERE book=?", (self.id,))
            self.db.execute("UPDATE books SET capital=?, cash=?, state='{}', created_at=? WHERE id=?",
                            (capital, capital, int(time.time() * 1000), self.id))
            self.db.commit()


class SimBook:
    """The backtest twin of Book: same costs, values instead of SQLite rows."""

    def __init__(self, product: str, capital: float = 100.0) -> None:
        self.product, self.cash, self.pos = product, capital, {}      # sym -> [qty, since_idx, meta]

    def equity(self, px) -> float:
        return self.cash + sum(q[0] * px(s) for s, q in self.pos.items())

    def trade_to(self, sym: str, target_qty: float, px: float, idx: int, meta=None) -> None:
        cur = self.pos.get(sym, [0.0, idx, {}])
        delta = target_qty - cur[0]
        if abs(delta) < 1e-12:
            return
        self.cash -= delta * px + abs(delta) * px * COST[self.product]
        if abs(target_qty) < 1e-12:
            self.pos.pop(sym, None)
        else:
            same = cur[0] != 0 and (cur[0] > 0) == (target_qty > 0)
            self.pos[sym] = [target_qty, cur[1] if same else idx, meta if meta is not None else cur[2]]

    def roll(self, px) -> None:
        r = ROLL.get(self.product)
        if r:
            self.cash -= sum(abs(q[0]) * px(s) * r for s, q in self.pos.items())
