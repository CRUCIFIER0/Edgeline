"""Paper trading: simulated intraday orders filled against live Upstox prices.

Orders are brackets: an entry (MARKET, or LIMIT at a price) with an optional stop and target.
  * MARKET entries fill at the next live price; LIMIT entries fill when price trades at or
    through the limit (buy: price <= limit, at the lower of limit and price).
  * Once filled, the stop is a stop-market (exits at the price that crossed it, so slippage
    shows) and the target a limit (exits at the target). If one check sees both, the stop wins.
  * Like an intraday (MIS) order: anything still pending at 15:20 IST is cancelled and open
    positions are squared off at the live price.
  * Charges are estimated for an Indian discount broker's intraday equity trade.
  * Margin: positions may use up to LEVERAGE x the account's free cash.
Prices are checked every second while NSE is open, from the feed's latest quotes (WebSocket ticks,
or 5-second REST quotes when the socket is down). Finished trades go to the journal, tagged "paper".
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import engine as E

log = logging.getLogger(__name__)
DB = Path(__file__).resolve().parent.parent.parent / "data" / "paper.db"
LEVERAGE = 5
SQUARE_OFF_MIN = 15 * 60 + 20
DEFAULT_CAPITAL = 1_000_000.0


CARRY = {"CNC", "FUT", "IDXFUT"}    # products that can be held overnight (no 15:20 square-off)
INDEX_SYMBOLS = ("NIFTY", "BANKNIFTY")


def charges(entry: float, exit_: float, qty: float, side: str, product: str | None = None) -> float:
    """Estimated charges for a round trip. Intraday equity (MIS, the default): a discount broker's
    charges. Carry products use the strategy engine's per-side cost (same as its backtests)."""
    if product in CARRY:
        from ..engine.book import COST
        return round((entry + exit_) * qty * COST[product], 2)
    buy_v, sell_v = (entry * qty, exit_ * qty) if side == "LONG" else (exit_ * qty, entry * qty)
    turnover = buy_v + sell_v
    brokerage = min(20.0, 0.0003 * buy_v) + min(20.0, 0.0003 * sell_v)
    stt = 0.00025 * sell_v
    exch = 0.0000297 * turnover
    sebi = 0.000001 * turnover
    stamp = 0.00003 * buy_v
    gst = 0.18 * (brokerage + exch + sebi)
    return round(brokerage + stt + exch + sebi + stamp + gst, 2)


def order_session(now: float) -> str:
    """The session an order placed now belongs to: today until 15:20, else the next trading day."""
    day = E.ist_day(now)
    if E.is_trading_date(day) and E.ist_minute(now) < SQUARE_OFF_MIN:
        return day
    d = datetime.strptime(day, "%Y-%m-%d")
    for _ in range(15):
        d += timedelta(days=1)
        s = d.strftime("%Y-%m-%d")
        if E.is_trading_date(s):
            return s
    return day


class PaperBroker:
    def __init__(self, feed, svc=None, journal=None, db_path: Path = DB, tags: str = "paper",
                 label: str = "Paper trade") -> None:
        self.feed, self.svc, self.journal = feed, svc, journal
        self.tags, self.label = tags, label
        db_path.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY CHECK (id = 1), capital REAL NOT NULL,
          created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS orders (
          id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL,
          type TEXT NOT NULL, limit_price REAL, stop_price REAL, target_price REAL,
          status TEXT NOT NULL, session TEXT NOT NULL, created_at INTEGER NOT NULL,
          fill_price REAL, filled_at INTEGER, exit_price REAL, exit_at INTEGER, exit_reason TEXT,
          charges REAL, note TEXT, setup TEXT, journal_id INTEGER, updated_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS orders_status ON orders(status);
        """)
        # trailing stops (added later: migrate older databases in place)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(orders)")}
        for col in ("init_stop", "best_price", "be_r", "trail_after_r", "trail_r"):
            if col not in cols:
                self.db.execute(f"ALTER TABLE orders ADD COLUMN {col} REAL")
        if "product" not in cols:
            self.db.execute("ALTER TABLE orders ADD COLUMN product TEXT")
        self.db.commit()
        if not self.db.execute("SELECT 1 FROM account").fetchone():
            self.db.execute("INSERT INTO account (id, capital, created_at) VALUES (1, ?, ?)",
                            (DEFAULT_CAPITAL, int(time.time() * 1000)))
            self.db.commit()

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name=f"paper-{self.tags}").start()

    def _loop(self) -> None:
        while True:
            try:
                self.step()
            except Exception:
                log.exception("paper broker step failed")
            time.sleep(1)

    def price(self, sym: str):
        src = "idx_quotes" if sym in INDEX_SYMBOLS else "quotes"
        q = (getattr(self.feed, src, {}) or {}).get(sym) or {}
        return q.get("ltp") or None

    def step(self, now: float | None = None, prices: dict | None = None, force_open: bool = False) -> int:
        """One check of every live order. `prices` / `force_open` are for tests."""
        now = now or time.time()
        day, minute = E.ist_day(now), E.ist_minute(now)
        trading = force_open or E.market_open(now)
        changed = 0
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM orders WHERE status IN ('PENDING','OPEN')").fetchall()]
            for o in rows:
                px = (prices or {}).get(o["symbol"]) if prices is not None else self.price(o["symbol"])
                past_session = o["session"] < day
                eod = (o["session"] == day and minute >= SQUARE_OFF_MIN) or past_session
                if o.get("product") in CARRY:          # held overnight; closed by whoever opened it
                    eod = False if o["status"] == "OPEN" else (past_session or minute >= E.CLOSE_MIN)
                if o["status"] == "PENDING":
                    if eod and not force_open:
                        self._set(o["id"], status="EXPIRED", exit_reason="not filled by 15:20")
                        changed += 1
                        continue
                    if not trading or o["session"] != day or not px:
                        continue
                    lim = o["limit_price"]
                    fill = None
                    if o["type"] == "MARKET":
                        fill = px
                    elif o["side"] == "LONG" and px <= lim:
                        fill = min(lim, px)
                    elif o["side"] == "SHORT" and px >= lim:
                        fill = max(lim, px)
                    if fill is not None:
                        self._set(o["id"], status="OPEN", fill_price=round(fill, 2), filled_at=int(now * 1000),
                                  best_price=round(fill, 2))
                        changed += 1
                elif o["status"] == "OPEN":
                    if eod and not force_open:
                        self._exit(o, px or o["fill_price"], "SQUARE-OFF 15:20", now)
                        changed += 1
                        continue
                    if not trading or not px:
                        continue
                    d = 1 if o["side"] == "LONG" else -1
                    if o["stop_price"] and (px - o["stop_price"]) * d <= 0:
                        moved = o["init_stop"] is not None and abs(o["stop_price"] - o["init_stop"]) > 1e-9
                        why = "STOP" if not moved else \
                            ("BREAKEVEN" if abs(o["stop_price"] - o["fill_price"]) < 1e-9 else "TRAIL")
                        self._exit(o, px, why, now)             # stop-market: fills where price is
                        changed += 1
                    elif o["target_price"] and (px - o["target_price"]) * d >= 0:
                        self._exit(o, o["target_price"], "TARGET", now)
                        changed += 1
                    else:
                        changed += self._trail(o, px, d)
        return changed

    @staticmethod
    def trail_stop(o: dict, best: float) -> float | None:
        """The stop a trailing rule asks for, given the best price since the fill (None: no change).
        Risk (1R) is fill to the initial stop. Breakeven at be_r x R; once trail_after_r x R is
        reached the stop follows trail_r x R behind the best price. Stops only ever tighten."""
        init, fill, cur = o.get("init_stop"), o.get("fill_price"), o.get("stop_price")
        if not (init and fill and cur):
            return None
        d = 1 if o["side"] == "LONG" else -1
        risk = abs(fill - init)
        if risk <= 0:
            return None
        gain = (best - fill) * d / risk
        new = cur
        if o.get("be_r") and gain >= o["be_r"]:
            new = max(new, fill) if d > 0 else min(new, fill)
        if o.get("trail_after_r") and o.get("trail_r") and gain >= o["trail_after_r"]:
            lvl = best - d * o["trail_r"] * risk
            new = max(new, lvl) if d > 0 else min(new, lvl)
        new = round(new, 2)
        return new if (new - cur) * d > 1e-9 else None

    def _trail(self, o: dict, px: float, d: int) -> int:
        if not (o.get("be_r") or o.get("trail_after_r")):
            return 0
        best = o.get("best_price") or o["fill_price"]
        f = {}
        if (px - best) * d > 0:
            best = px
            f["best_price"] = px
        new = self.trail_stop({**o, "best_price": best}, best)
        if new is not None:
            f["stop_price"] = new
        if f:
            self._set(o["id"], **f)
        return 1 if "stop_price" in f else 0

    def _set(self, oid: int, **f) -> None:
        f["updated_at"] = int(time.time() * 1000)
        self.db.execute(f"UPDATE orders SET {', '.join(k + '=?' for k in f)} WHERE id=?", [*f.values(), oid])
        self.db.commit()

    def _exit(self, o: dict, px: float, reason: str, now: float) -> None:
        px = round(px, 2)
        ch = charges(o["fill_price"], px, o["qty"], o["side"], o.get("product"))
        self._set(o["id"], status="CLOSED", exit_price=px, exit_at=int(now * 1000), exit_reason=reason, charges=ch)
        if self.journal:
            try:
                setup = json.loads(o["setup"]) if o["setup"] else None
                jid = self.journal.add({
                    "symbol": o["symbol"], "side": o["side"], "qty": o["qty"], "entry_price": o["fill_price"],
                    "stop_price": o["stop_price"], "target_price": o["target_price"], "exit_price": px,
                    "entry_at": o["filled_at"], "exit_at": int(now * 1000), "charges": ch,
                    "tags": self.tags, "notes": f"{self.label} · exit: {reason.lower()}" + (f" · {o['note']}" if o["note"] else ""),
                }, setup)
                self._set(o["id"], journal_id=jid)
            except Exception:
                log.exception("paper: journal entry failed")

    # ---------------------------------------------------------------- actions
    def place(self, body: dict) -> dict:
        sym = str(body.get("symbol") or "").strip().upper()
        side = str(body.get("side") or "").upper()
        typ = str(body.get("type") or "LIMIT").upper()
        if not sym:
            raise ValueError("symbol is required")
        if side not in ("LONG", "SHORT"):
            raise ValueError("side must be LONG or SHORT")
        if typ not in ("MARKET", "LIMIT"):
            raise ValueError("type must be MARKET or LIMIT")
        product = body.get("product") or None
        if product is not None and product not in CARRY:
            raise ValueError("product must be CNC, FUT or IDXFUT (or empty for intraday)")

        def num(k, required=False):
            v = body.get(k)
            if v in (None, ""):
                if required:
                    raise ValueError(f"{k.replace('_', ' ')} is required")
                return None
            try:
                v = float(v)
            except (TypeError, ValueError):
                raise ValueError(f"{k.replace('_', ' ')} must be a number")
            if v <= 0:
                raise ValueError(f"{k.replace('_', ' ')} must be above 0")
            return v
        qty = num("qty", True)
        if qty != int(qty):
            raise ValueError("quantity must be a whole number of shares")
        lim = num("limit_price", typ == "LIMIT")
        stop, tgt = num("stop_price"), num("target_price")
        be_r, trail_after, trail_r = num("be_r"), num("trail_after_r"), num("trail_r")
        if (be_r or trail_after) and not stop:
            raise ValueError("a trailing stop needs a stop price (it defines 1R)")
        if trail_after and not trail_r:
            raise ValueError("trail distance (R) is required with trail-after")
        ltp = self.price(sym)
        if ltp is None and sym not in (getattr(self.feed, "eq_key", {}) or {}):
            raise ValueError(f"{sym} is not in the F&O list")
        ref = lim if typ == "LIMIT" else ltp
        if ref:
            d = 1 if side == "LONG" else -1
            if stop and (ref - stop) * d <= 0:
                raise ValueError(f"stop must be {'below' if side == 'LONG' else 'above'} the entry")
            if tgt and (tgt - ref) * d <= 0:
                raise ValueError(f"target must be {'above' if side == 'LONG' else 'below'} the entry")
            need = ref * qty / LEVERAGE
            if need > self.account()["free"]:
                raise ValueError(f"not enough paper margin: needs ₹{need:,.0f} ({LEVERAGE}× intraday), "
                                 f"₹{self.account()['free']:,.0f} free")
        setup = None
        if self.svc is not None and self.journal is not None:
            setup = self.journal.snapshot(self.svc, sym)
        now = time.time()
        session = E.ist_day(now) if product in CARRY and E.market_open(now) else order_session(now)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO orders (symbol, side, qty, type, limit_price, stop_price, target_price, status, session,"
                " created_at, note, setup, updated_at, init_stop, be_r, trail_after_r, trail_r, product)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (sym, side, int(qty), typ, lim, stop, tgt, "PENDING", session, int(now * 1000),
                 (str(body.get("note") or "").strip()[:500] or None), json.dumps(setup) if setup else None,
                 int(now * 1000), stop, be_r, trail_after, trail_r, product))
            self.db.commit()
            oid = cur.lastrowid
        if typ == "MARKET" and E.market_open(now):
            self.step()
        return {"id": oid, "session": session}

    def cancel(self, oid: int, reason: str | None = None) -> bool:
        with self.lock:
            cur = self.db.execute("UPDATE orders SET status='CANCELLED', exit_reason=?, updated_at=? "
                                  "WHERE id=? AND status='PENDING'", (reason, int(time.time() * 1000), oid))
            self.db.commit()
            return cur.rowcount > 0

    def close(self, oid: int, reason: str = "MANUAL") -> bool:
        """Exit an open position at the live price."""
        with self.lock:
            r = self.db.execute("SELECT * FROM orders WHERE id=? AND status='OPEN'", (oid,)).fetchone()
            if not r:
                return False
            o = dict(r)
            px = self.price(o["symbol"])
            if not px:
                raise ValueError("no live price for this stock right now")
            self._exit(o, px, reason, time.time())
            return True

    def modify(self, oid: int, body: dict) -> bool:
        f = {}
        for k in ("stop_price", "target_price", "limit_price"):
            if k in body:
                v = body[k]
                f[k] = None if v in (None, "") else float(v)
        if not f:
            return False
        with self.lock:
            r = self.db.execute("SELECT * FROM orders WHERE id=? AND status IN ('PENDING','OPEN')", (oid,)).fetchone()
            if not r:
                return False
            o = dict(r)
            if "limit_price" in f and o["status"] != "PENDING":
                del f["limit_price"]
            ref = o["fill_price"] or f.get("limit_price") or o["limit_price"] or self.price(o["symbol"])
            d = 1 if o["side"] == "LONG" else -1
            if f.get("stop_price") and ref and (ref - f["stop_price"]) * d <= 0 and o["status"] == "PENDING":
                raise ValueError("stop must be on the losing side of the entry")
            self._set(oid, **f)
            return True

    def reset(self, capital: float) -> None:
        if not capital or capital <= 0:
            raise ValueError("capital must be above 0")
        with self.lock:
            self.db.execute("DELETE FROM orders")
            self.db.execute("UPDATE account SET capital=?, created_at=? WHERE id=1", (capital, int(time.time() * 1000)))
            self.db.commit()

    # ---------------------------------------------------------------- views
    def orders(self, symbol: str | None = None, limit: int = 300) -> list[dict]:
        with self.lock:
            q = "SELECT * FROM orders" + (" WHERE symbol=?" if symbol else "") + " ORDER BY created_at DESC LIMIT ?"
            rows = [dict(r) for r in self.db.execute(q, ((symbol, limit) if symbol else (limit,))).fetchall()]
        for o in rows:
            o["setup"] = json.loads(o["setup"]) if o["setup"] else None
            o["ltp"] = self.price(o["symbol"])
            d = 1 if o["side"] == "LONG" else -1
            px = o["exit_price"] if o["status"] == "CLOSED" else o["ltp"]
            if o["fill_price"] and px:
                gross = (px - o["fill_price"]) * d * o["qty"]
                ch = o["charges"] if o["status"] == "CLOSED" else charges(o["fill_price"], px, o["qty"], o["side"], o.get("product"))
                o["pnl"] = round(gross - ch, 2)
                o["estCharges"] = ch
                first = o.get("init_stop") or o["stop_price"]
                risk = abs(o["fill_price"] - first) * o["qty"] if first else None
                o["r"] = round(o["pnl"] / risk, 2) if risk else None
            else:
                o["pnl"] = o["r"] = None
        return rows

    def account(self) -> dict:
        with self.lock:
            cap = self.db.execute("SELECT capital, created_at FROM account WHERE id=1").fetchone()
            realized = self.db.execute("SELECT COALESCE(SUM((exit_price - fill_price) * qty * "
                                       "CASE side WHEN 'LONG' THEN 1 ELSE -1 END - COALESCE(charges, 0)), 0) "
                                       "FROM orders WHERE status='CLOSED'").fetchone()[0]
            live = [dict(r) for r in self.db.execute("SELECT * FROM orders WHERE status IN ('OPEN','PENDING')").fetchall()]
            today = E.session_day()
            day_real = self.db.execute("SELECT COALESCE(SUM((exit_price - fill_price) * qty * "
                                       "CASE side WHEN 'LONG' THEN 1 ELSE -1 END - COALESCE(charges, 0)), 0) "
                                       "FROM orders WHERE status='CLOSED' AND session=?", (today,)).fetchone()[0]
        unreal, used = 0.0, 0.0
        for o in live:
            px = self.price(o["symbol"])
            ref = o["fill_price"] or o["limit_price"] or px or 0
            used += ref * o["qty"] / LEVERAGE
            if o["status"] == "OPEN" and px:
                unreal += (px - o["fill_price"]) * (1 if o["side"] == "LONG" else -1) * o["qty"]
        equity = cap["capital"] + realized + unreal
        return {"capital": cap["capital"], "since": cap["created_at"], "realized": round(realized, 2),
                "unrealized": round(unreal, 2), "equity": round(equity, 2), "today": round(day_real + unreal, 2),
                "usedMargin": round(used, 2), "free": round(cap["capital"] + realized - used, 2),
                "leverage": LEVERAGE, "marketOpen": E.market_open(), "session": order_session(time.time())}
