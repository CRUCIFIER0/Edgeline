"""Trade journal: your own trades, each with a snapshot of the setup at the moment you logged it,
so the stats can say which setups actually work for you (flow agreement, block status and quality,
the backtested rules, time of day, side, sector).

Storage: data/journal.db (SQLite). Prices are what you enter; nothing is sent to a broker.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from pathlib import Path

from . import engine as E

DB = Path(__file__).resolve().parent.parent.parent / "data" / "journal.db"
COLS = ["id", "symbol", "side", "status", "qty", "entry_price", "stop_price", "target_price", "exit_price",
        "entry_at", "exit_at", "charges", "notes", "lessons", "tags", "rating", "setup", "updated_at"]


class Journal:
    def __init__(self) -> None:
        DB.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DB, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS trades (
          id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, side TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'OPEN', qty REAL NOT NULL, entry_price REAL NOT NULL,
          stop_price REAL, target_price REAL, exit_price REAL, entry_at INTEGER NOT NULL,
          exit_at INTEGER, charges REAL DEFAULT 0, notes TEXT, lessons TEXT, tags TEXT,
          rating INTEGER, setup TEXT, updated_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS trades_entry ON trades(entry_at DESC);
        """)

    # ---------------------------------------------------------------- setup snapshot
    @staticmethod
    def snapshot(svc, sym: str) -> dict | None:
        """The setup as the terminal sees it right now: flow, the actionable block, the rules."""
        with svc.lock:
            c = next((x for x in svc.all_ranked if x["symbol"] == sym), None)
        if not c:
            return None
        ob = c.get("primaryOB") or {}
        R = E.OB_RULES
        now = time.time()
        rules = {}
        if ob:
            za = ob.get("zoneAtr")
            vw, ltp = c.get("vwap"), c.get("ltp")
            rules = {
                "zoneIdeal": None if za is None else R["idealZoneAtr"][0] <= za < R["idealZoneAtr"][1],
                "fresh": ob.get("ageBars", 0) < R["staleBars"],
                "impulse": (ob.get("str") or 0) < R["strongImpulse"],
                "vwap": None if not (vw and ltp) else (ltp > vw if ob.get("bull") else ltp < vw),
                "early": E.ist_minute(now) < R["lateMinuteIST"],
            }
        side = c.get("side")
        return {
            "at": int(now * 1000), "ltp": c.get("ltp"), "chgPct": c.get("chgPct"), "sector": c.get("sector"),
            "flowSide": side, "agree": c.get("agree"), "of": c.get("totalChecks"),
            "strength": c.get("strengthScore"),
            "setupScore": E.compute_setup_score(c, side != "BEAR"),
            "buildup": c.get("buildup"), "oiChgPct": c.get("doi"), "vwap": c.get("vwap"),
            "ob": {k: ob.get(k) for k in ("bull", "bot", "top", "status", "distPct", "quality", "qualityNotes",
                                          "str", "zoneAtr", "ageBars", "timeIST")} if ob else None,
            "plan": c.get("referencePlan"), "rules": rules,
        }

    # ---------------------------------------------------------------- CRUD
    def add(self, t: dict, setup: dict | None) -> int:
        now = int(time.time() * 1000)
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO trades (symbol, side, status, qty, entry_price, stop_price, target_price, exit_price,"
                " entry_at, exit_at, charges, notes, lessons, tags, rating, setup, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (t["symbol"], t["side"], "CLOSED" if t.get("exit_price") else "OPEN", t["qty"], t["entry_price"],
                 t.get("stop_price"), t.get("target_price"), t.get("exit_price"), t.get("entry_at") or now,
                 t.get("exit_at") or (now if t.get("exit_price") else None), t.get("charges") or 0,
                 t.get("notes"), t.get("lessons"), t.get("tags"), t.get("rating"),
                 json.dumps(setup) if setup else None, now))
            self.db.commit()
            return cur.lastrowid

    def update(self, tid: int, fields: dict) -> bool:
        allowed = {"qty", "entry_price", "stop_price", "target_price", "exit_price", "exit_at", "charges",
                   "notes", "lessons", "tags", "rating", "side", "entry_at"}
        f = {k: v for k, v in fields.items() if k in allowed}
        if "exit_price" in f:
            f["status"] = "CLOSED" if f["exit_price"] else "OPEN"
            if f["exit_price"] and not f.get("exit_at"):
                f["exit_at"] = int(time.time() * 1000)
            if not f["exit_price"]:
                f["exit_at"] = None
        if not f:
            return False
        f["updated_at"] = int(time.time() * 1000)
        with self.lock:
            cur = self.db.execute(f"UPDATE trades SET {', '.join(k + '=?' for k in f)} WHERE id=?",
                                  [*f.values(), tid])
            self.db.commit()
            return cur.rowcount > 0

    def delete(self, tid: int) -> bool:
        with self.lock:
            cur = self.db.execute("DELETE FROM trades WHERE id=?", (tid,))
            self.db.commit()
            return cur.rowcount > 0

    def rows(self) -> list[dict]:
        with self.lock:
            out = [dict(r) for r in self.db.execute("SELECT * FROM trades ORDER BY entry_at DESC").fetchall()]
        for r in out:
            r["setup"] = json.loads(r["setup"]) if r["setup"] else None
        return out

    # ---------------------------------------------------------------- results
    @staticmethod
    def result(t: dict, price: float | None) -> dict:
        """P&L and R of a trade, at its exit (closed) or at `price` (open)."""
        px = t["exit_price"] if t["status"] == "CLOSED" else price
        if px is None:
            return {"pnl": None, "r": None, "pct": None}
        d = 1 if t["side"] == "LONG" else -1
        gross = (px - t["entry_price"]) * d * t["qty"]
        pnl = gross - (t.get("charges") or 0)
        risk = abs(t["entry_price"] - t["stop_price"]) * t["qty"] if t.get("stop_price") else None
        return {"pnl": round(pnl, 2), "r": round(pnl / risk, 2) if risk else None,
                "pct": round((px - t["entry_price"]) / t["entry_price"] * 100 * d, 2)}

    def report(self, svc, mode: str = "all") -> dict:
        trades = self.rows()
        is_paper = lambda t: "paper" in (t.get("tags") or "").lower().replace(",", " ").split()  # noqa: E731
        if mode == "paper":
            trades = [t for t in trades if is_paper(t)]
        elif mode == "real":
            trades = [t for t in trades if not is_paper(t)]
        quotes = dict(getattr(svc.provider, "quotes", {}) or {})
        for t in trades:
            live = (quotes.get(t["symbol"]) or {}).get("ltp")
            t["ltp"] = live
            t.update(self.result(t, live))
            if t["status"] == "OPEN" and live:
                d = 1 if t["side"] == "LONG" else -1
                t["stopHit"] = bool(t.get("stop_price")) and (live - t["stop_price"]) * d <= 0
                t["targetHit"] = bool(t.get("target_price")) and (live - t["target_price"]) * d >= 0
        closed = [t for t in trades if t["status"] == "CLOSED" and t["pnl"] is not None]
        return {"trades": trades, "stats": stats(closed), "groups": groups(closed),
                "equity": equity(closed), "open": sum(1 for t in trades if t["status"] == "OPEN")}


def stats(ts: list[dict]) -> dict:
    n = len(ts)
    if not n:
        return {"n": 0}
    wins = [t for t in ts if t["pnl"] > 0]
    losses = [t for t in ts if t["pnl"] < 0]
    rs = [t["r"] for t in ts if t["r"] is not None]
    gw, gl = sum(t["pnl"] for t in wins), -sum(t["pnl"] for t in losses)
    holds = [(t["exit_at"] - t["entry_at"]) / 60000 for t in ts if t.get("exit_at") and t.get("entry_at")]
    return {
        "n": n, "wins": len(wins), "losses": len(losses),
        "winPct": round(100 * len(wins) / n, 1),
        "pnl": round(sum(t["pnl"] for t in ts), 2),
        "avgWin": round(gw / len(wins), 2) if wins else None,
        "avgLoss": round(-gl / len(losses), 2) if losses else None,
        "pf": round(gw / gl, 2) if gl else None,
        "avgR": round(sum(rs) / len(rs), 2) if rs else None, "nR": len(rs),
        "best": max(t["pnl"] for t in ts), "worst": min(t["pnl"] for t in ts),
        "avgHoldMin": round(sum(holds) / len(holds)) if holds else None,
    }


def _bucket_time(ms):
    m = E.ist_minute(ms / 1000)
    return ("1 · 09:15–10:00" if m < 600 else "2 · 10:00–11:30" if m < 690 else
            "3 · 11:30–13:30" if m < 810 else "4 · 13:30–15:30")


def groups(ts: list[dict]) -> dict:
    def by(fn):
        g: dict[str, list] = {}
        for t in ts:
            g.setdefault(str(fn(t)), []).append(t)
        return sorted(({"key": k, **stats(v)} for k, v in g.items()), key=lambda x: x["key"])

    def s(t):
        return t.get("setup") or {}

    def rule(name):
        def f(t):
            v = (s(t).get("rules") or {}).get(name)
            return "n/a" if v is None else "met" if v else "broken"
        return f

    def quality(t):
        q = (s(t).get("ob") or {}).get("quality")
        return "n/a" if q is None else "1 · <50" if q < 50 else "2 · 50–74" if q < 75 else "3 · 75+"

    def with_flow(t):
        side = s(t).get("flowSide")
        if not side or side == "FLAT":
            return "mixed flow"
        return "with flow" if (side == "BULL") == (t["side"] == "LONG") else "against flow"

    return {
        "side": by(lambda t: t["side"]),
        "flow": by(with_flow),
        "agree": by(lambda t: f"{s(t).get('agree')}/{s(t).get('of')}" if s(t).get("agree") is not None else "n/a"),
        "obStatus": by(lambda t: (s(t).get("ob") or {}).get("status") or "no block"),
        "quality": by(quality),
        "time": by(lambda t: _bucket_time(t["entry_at"])),
        "sector": by(lambda t: s(t).get("sector") or "n/a"),
        "rules": [{"rule": name, "label": label, "rows": by(rule(name))} for name, label in (
            ("zoneIdeal", "Zone 0.5–1.5× ATR"), ("fresh", "Within 60 bars"), ("impulse", "Impulse under 5×"),
            ("vwap", "With VWAP"), ("early", "Before 14:30"))],
    }


def equity(ts: list[dict]) -> list:
    run, out = 0.0, []
    for t in sorted(ts, key=lambda x: x.get("exit_at") or x["entry_at"]):
        run += t["pnl"]
        out.append([t.get("exit_at") or t["entry_at"], round(run, 2), t["symbol"]])
    return out


def clean_trade(body: dict) -> dict:
    """Validate a trade from the form. Raises ValueError with a message for the page."""
    def num(k, required=False, positive=True):
        v = body.get(k)
        if v in (None, ""):
            if required:
                raise ValueError(f"{k.replace('_', ' ')} is required")
            return None
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k.replace('_', ' ')} must be a number")
        if not math.isfinite(v) or (positive and v <= 0):
            raise ValueError(f"{k.replace('_', ' ')} must be above 0")
        return v
    sym = str(body.get("symbol") or "").strip().upper()
    if not sym:
        raise ValueError("symbol is required")
    side = str(body.get("side") or "").upper()
    if side not in ("LONG", "SHORT"):
        raise ValueError("side must be LONG or SHORT")
    t = {"symbol": sym, "side": side, "qty": num("qty", True), "entry_price": num("entry_price", True),
         "stop_price": num("stop_price"), "target_price": num("target_price"), "exit_price": num("exit_price"),
         "charges": num("charges", positive=False) or 0}
    for k in ("notes", "lessons", "tags"):
        t[k] = (str(body.get(k)).strip()[:2000] or None) if body.get(k) else None
    if body.get("rating") not in (None, ""):
        t["rating"] = max(1, min(5, int(body["rating"])))
    for k in ("entry_at", "exit_at"):
        if body.get(k):
            t[k] = int(body[k])
    return t
