"""Auto paper trader: takes every suggested trade (alert) in its own paper account.

A suggestion is an IN_ZONE or APPROACHING_OB alert, the same plan the chart page shows:
  * a LIMIT at the order block's near edge (top of a bullish block, bottom of a bearish one),
  * the stop at the plan's invalidation, the target at `targetR` times the risk (1.5R by default),
  * quantity = risk per trade / risk per share, cut down to fit the free margin.
Orders run in a separate PaperBroker (data/auto-paper.db), so they never mix with manual paper
trades; finished trades go to the journal tagged "paper auto". Every decision (placed or skipped,
and why) is logged so the page can show what the robot did.

Mode "engine" (follow the strategy engine): order-block alerts are ignored. Every 5 s while NSE is
open, the account's engine positions are made to match the strategy the engine has picked: its
paper book's positions, scaled to this account's equity, opened and closed at live prices (held
overnight when the strategy holds overnight). Pick changes or "cash" close what no longer belongs.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from pathlib import Path

from ..engine.strategies import CAUGHT_UP
from . import engine as E
from .paper import DB as PAPER_DB, LEVERAGE, PaperBroker

log = logging.getLogger(__name__)
DB = PAPER_DB.parent / "auto-paper.db"

MODES = ("orderblocks", "engine")
DEFAULTS = {
    "enabled": True,
    "mode": "orderblocks",     # "orderblocks": trade the alerts; "engine": follow the strategy engine's pick
    "alsoCopy": [],            # engine mode: other engine books copied as well as the pick (ids, e.g. "movers")
    "types": ["IN_ZONE", "APPROACHING_OB"],
    "riskRs": 1000.0,          # ₹ lost if the stop is hit (before charges)
    "targetR": 1.5,            # target = entry ± targetR × risk
    "maxOpen": 5,              # open + pending positions at once
    "maxPerDay": 10,           # orders placed per session
    "dailyLossRs": 5000.0,     # stop taking new trades once today's P&L is below −this (0 = off)
    "skipCaution": True,       # skip setups flagged "after 14:30" / "against VWAP"
    "minQuality": 0,           # minimum order-block quality score (0–100)
    "noNewAfter": "14:30",     # no new orders after this IST time
    "pendingTimeoutMin": 30,   # cancel an unfilled limit after this many minutes (0 = keep till 15:20)
    "cancelOnFlip": True,      # cancel a pending order when that stock's flow flips
    "beAtR": 0.0,              # move the stop to entry once the trade is up this many R (0 = off)
    "trailAfterR": 0.0,        # start trailing once up this many R (0 = off) ...
    "trailR": 1.0,             # ... keeping the stop this many R behind the best price
}


class AutoTrader:
    def __init__(self, feed, svc, journal) -> None:
        self.broker = PaperBroker(feed, svc, journal, db_path=DB, tags="paper auto", label="Auto paper trade")
        self.engine = None                 # set by main once the strategy engine exists
        self.lock = threading.RLock()
        self.db = self.broker.db
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS decisions (
          id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, session TEXT NOT NULL, symbol TEXT NOT NULL,
          kind TEXT, side TEXT, action TEXT NOT NULL, reason TEXT, order_id INTEGER, alert_id INTEGER, detail TEXT);
        CREATE INDEX IF NOT EXISTS decisions_at ON decisions(at DESC);
        """)
        self.db.commit()

    # ---------------------------------------------------------------- settings
    def settings(self) -> dict:
        r = self.db.execute("SELECT json FROM settings WHERE id=1").fetchone()
        cur = json.loads(r[0]) if r else {}
        return {**DEFAULTS, **{k: v for k, v in cur.items() if k in DEFAULTS}}

    def update_settings(self, body: dict) -> dict:
        s = self.settings()
        for k, v in body.items():
            if k not in DEFAULTS:
                continue
            d = DEFAULTS[k]
            if k == "mode":
                if v not in MODES:
                    raise ValueError("mode must be orderblocks or engine")
                s[k] = v
            elif k == "alsoCopy":
                ok = set(self.engine.books) if self.engine is not None else None
                ids = []
                for x in (v or []):
                    if ok is not None and x not in ok:
                        raise ValueError(f"unknown engine strategy: {x}")
                    if isinstance(x, str) and x not in ids:
                        ids.append(x)
                s[k] = ids
            elif isinstance(d, bool):
                s[k] = bool(v)
            elif isinstance(d, list):
                vals = [t for t in (v or []) if t in ("IN_ZONE", "APPROACHING_OB")]
                s[k] = vals
            elif isinstance(d, str):
                v = str(v).strip()
                try:
                    hh, mm = (int(x) for x in v.split(":"))
                    assert 9 <= hh <= 15 and 0 <= mm < 60
                except Exception:
                    raise ValueError("time must look like 14:30 (IST, market hours)")
                s[k] = f"{hh:02d}:{mm:02d}"
            else:
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    raise ValueError(f"{k} must be a number")
                if v < 0 or not math.isfinite(v):
                    raise ValueError(f"{k} can't be negative")
                if k == "targetR" and not 0.5 <= v <= 10:
                    raise ValueError("target must be between 0.5R and 10R")
                if k == "riskRs" and v < 1:
                    raise ValueError("risk per trade must be at least ₹1")
                if k in ("beAtR", "trailAfterR") and v > 10:
                    raise ValueError("breakeven / trailing start must be 10R or less (0 = off)")
                if k == "trailR" and not 0.1 <= v <= 10:
                    raise ValueError("trail distance must be between 0.1R and 10R")
                s[k] = int(v) if isinstance(d, int) else v
        with self.lock:
            self.db.execute("INSERT INTO settings (id, json) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET json=excluded.json",
                            (json.dumps(s),))
            self.db.commit()
        return s

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        self.broker.start()
        threading.Thread(target=self._loop, daemon=True, name="auto-trader").start()

    def _loop(self) -> None:
        while True:
            try:
                self.housekeep()
            except Exception:
                log.exception("auto trader housekeeping failed")
            time.sleep(5)

    def housekeep(self, now: float | None = None) -> None:
        """Follow the engine (in engine mode) and cancel limits that waited longer than the timeout."""
        now = now or time.time()
        try:
            self.catch_up(now)
        except Exception:
            log.exception("auto trader: catching up with the engine failed")
        try:
            self.follow(now)
        except Exception:
            log.exception("auto trader: following the engine failed")
        mins = float(self.settings()["pendingTimeoutMin"] or 0)
        if mins <= 0:
            return
        cutoff = int((now - mins * 60) * 1000)
        rows = self.db.execute("SELECT id, symbol, side FROM orders WHERE status='PENDING' AND created_at < ? "
                               "AND session = ?", (cutoff, E.ist_day(now))).fetchall()
        for r in rows:
            if self.broker.cancel(r["id"], f"not filled in {mins:g} min"):
                self._log(r["symbol"], None, r["side"], "CANCELLED", f"limit not filled in {mins:g} min", r["id"], None, now)

    # ---------------------------------------------------------------- follow the engine
    def engine_sources(self) -> tuple[str, list[str]]:
        """(pick, [engine book ids this account copies]): the pick (unless cash) plus "alsoCopy"."""
        eng = self.engine
        s = self.settings()
        if not eng or s["mode"] != "engine":
            return "", []
        pick = eng.row()["pick"] or "cash"
        src = [pick] if pick in eng.books else []
        src += [x for x in s["alsoCopy"] if x in eng.books and x not in src]
        return pick, src

    def engine_targets(self) -> tuple[str, dict]:
        """(pick, {(symbol, book id): (side, qty, product)}) the account should hold to mirror the
        books it copies, each scaled to this account's equity (so each is copied at full size)."""
        eng = self.engine
        pick, src = self.engine_sources()
        if not src:
            return pick, {}
        aeq = self.broker.account()["equity"]
        out = {}
        for sid in src:
            book = eng.books[sid]
            beq = book.equity(eng.price)
            scale = aeq / beq if beq > 0 else 0.0
            for sym, p in book.positions().items():
                q = math.floor(abs(p["qty"]) * scale)
                if q >= 1:
                    out[(sym, sid)] = ("LONG" if p["qty"] > 0 else "SHORT", q, book.product)
        return pick, out

    def catch_up(self, now: float | None = None) -> int:
        """Close copies of trades the engine settled after the fact (its exit was missed because the server
        was off), at the engine's price and time. Works with the market closed too."""
        eng, s = self.engine, self.settings()
        if eng is None or s["mode"] != "engine" or not s["enabled"]:
            return 0
        by_note = {f"engine · {st.name}": sid for sid, st in eng.strats.items() if sid in eng.books}
        n = 0
        with self.broker.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM orders WHERE product IS NOT NULL AND status='OPEN'")]
            for o in rows:
                sid = by_note.get(o.get("note") or "")
                if not sid:
                    continue
                book = eng.books[sid]
                t = book.last_trade(o["symbol"], CAUGHT_UP + "%", o["session"], o["filled_at"] or 0)
                if not t or o["symbol"] in book.positions() or t["side"] != ("SELL" if o["side"] == "LONG" else "BUY"):
                    continue
                self.broker._exit(o, t["price"], self._how(t["reason"]), t["ts"] / 1000)
                self._log(o["symbol"], "ENGINE", o["side"], "CLOSED",
                          f"{eng.strats[sid].name}: {t['reason'][len(CAUGHT_UP):]}; closed at ₹{t['price']:,.2f}",
                          o["id"], None, now)
                n += 1
        return n

    def follow(self, now: float | None = None, force_open: bool = False) -> int:
        """Make the engine-mode positions match the books this account copies (the pick plus "alsoCopy").
        Orders are matched to their book by their note. Returns the number of orders sent."""
        now = now or time.time()
        if not (force_open or E.market_open(now)):
            return 0
        eng = self.engine
        if eng is not None and not force_open and not eng.quotes_ready():
            return 0
        s = self.settings()
        with self.lock:
            mine = [dict(r) for r in self.db.execute(
                "SELECT * FROM orders WHERE product IS NOT NULL AND status IN ('PENDING','OPEN')")]
        if not mine and s["mode"] != "engine":
            return 0
        if s["mode"] == "engine" and not s["enabled"]:
            return 0
        pick, target = self.engine_targets()
        names = {sid: st.name for sid, st in getattr(eng, "strats", {}).items()} if eng else {}
        by_note = {f"engine · {n}": sid for sid, n in names.items()}
        pick_name = names.get(pick, "cash")
        _, sources = self.engine_sources()
        sent = 0
        held = set()
        for o in mine:
            src = by_note.get(o.get("note") or "")
            key = (o["symbol"], src)
            t = target.get(key)
            if t and t[0] == o["side"] and key not in held:
                held.add(key)
                continue
            oname = names.get(src, (o.get("note") or "engine").replace("engine · ", ""))
            why = ("auto trading switched back to order blocks" if s["mode"] != "engine" else
                   (f"stopped copying {oname}: " + ("engine is in cash" if pick == "cash" else
                                                    f"engine's pick is {pick_name}")) if src not in sources else
                   f"{oname} exited {o['symbol']}{self._exit_note(src, o['symbol'])}" if not t else f"{oname} turned {t[0].lower()}")
            try:
                if o["status"] == "OPEN":
                    if self.broker.close(o["id"], self._how(why)):
                        self._log(o["symbol"], "ENGINE", o["side"], "CLOSED", why, o["id"], None, now)
                        sent += 1
                elif self.broker.cancel(o["id"], why):
                    self._log(o["symbol"], "ENGINE", o["side"], "CANCELLED", why, o["id"], None, now)
            except ValueError:
                pass                                   # no live price yet: try again in 5 s
        for (sym, sid), (side, qty, product) in target.items():
            if (sym, sid) in held:
                continue
            name = names.get(sid, sid)
            try:
                res = self.broker.place({"symbol": sym, "side": side, "type": "MARKET", "qty": qty,
                                         "product": product, "note": f"engine · {name}"})
            except ValueError as e:
                self._log(sym, "ENGINE", side, "SKIPPED", f"couldn't copy {name}: {e}", None, None, now)
                continue
            px = self.broker.price(sym)
            self._log(sym, "ENGINE", side, "PLACED",
                      f"copying {name}: {'buy' if side == 'LONG' else 'sell'} {qty}"
                      + (f" @ ~₹{px:,.2f}" if px else "") + f" ({product}, held until the strategy exits)",
                      res["id"], None, now, {"pick": pick, "book": sid, "qty": qty, "product": product})
            sent += 1
        return sent

    @staticmethod
    def _how(why: str) -> str:
        """The exit label of an engine copy, from the engine's reason."""
        return "PROFIT LOCK" if "profit lock" in why else "TRAIL" if "trailing stop" in why else "ENGINE"

    def _exit_note(self, sid: str, sym: str) -> str:
        """Why the engine's book got out, for the activity log: ' (trailing stop 25,373 hit ...)'."""
        t = self.engine.books[sid].last_trade(sym) if self.engine and sid in self.engine.books else None
        why = ((t or {}).get("reason") or "").split(": ", 1)[-1]
        return f" ({why})" if why else ""

    def _log(self, sym, kind, side, action, reason, oid, aid, now=None, detail=None) -> None:
        now = now or time.time()
        with self.lock:
            self.db.execute("INSERT INTO decisions (at, session, symbol, kind, side, action, reason, order_id, alert_id, detail)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (int(now * 1000), E.ist_day(now), sym, kind, side, action, reason, oid, aid,
                             json.dumps(detail) if detail else None))
            self.db.commit()

    # ---------------------------------------------------------------- alerts
    def on_alert(self, a: dict, now: float | None = None) -> dict:
        """Called by EdgeService for every new alert. Returns the decision (for tests)."""
        now = now or time.time()
        s = self.settings()
        sym, kind = a.get("symbol"), a.get("type")
        side = "LONG" if a.get("side") == "BULL" else "SHORT" if a.get("side") == "BEAR" else None
        aid = a.get("id")

        if kind == "FLOW_FLIP":
            if s["cancelOnFlip"]:
                for r in self.db.execute("SELECT id, side FROM orders WHERE symbol=? AND status='PENDING'", (sym,)).fetchall():
                    if self.broker.cancel(r["id"], "flow flipped"):
                        self._log(sym, kind, r["side"], "CANCELLED", "flow flipped against the setup", r["id"], aid, now)
            return {"action": "FLIP"}
        if kind not in ("IN_ZONE", "APPROACHING_OB"):
            return {"action": "IGNORED"}
        if s["mode"] == "engine":
            return {"action": "IGNORED", "reason": "following the strategy engine"}

        def skip(why):
            self._log(sym, kind, side, "SKIPPED", why, None, aid, now)
            return {"action": "SKIPPED", "reason": why}

        if not s["enabled"]:
            return skip("auto trading is off")
        if kind not in s["types"]:
            return skip(f"{'in-zone' if kind == 'IN_ZONE' else 'approaching'} alerts are switched off")
        if not side:
            return skip("no direction")
        hh, mm = (int(x) for x in s["noNewAfter"].split(":"))
        if E.ist_minute(now) >= hh * 60 + mm:
            return skip(f"after {s['noNewAfter']}, no new trades")
        notes = [n for n in (a.get("obNotes") or []) if n in ("after 14:30", "against VWAP")]
        if s["skipCaution"] and notes:
            return skip("caution: " + ", ".join(notes))
        q = a.get("obQuality")
        if s["minQuality"] and (q is None or q < s["minQuality"]):
            return skip(f"block quality {q if q is not None else '?'} < {s['minQuality']:g}")

        bull = side == "LONG"
        entry = a.get("obTop") if bull else a.get("obBot")
        stop = a.get("invalidation")
        if not (E.is_num(entry) and E.is_num(stop)) or (entry - stop) * (1 if bull else -1) <= 0:
            return skip("no usable entry / stop in the plan")
        entry, stop = round(entry, 2), round(stop, 2)
        risk = abs(entry - stop)
        target = round(entry + s["targetR"] * risk * (1 if bull else -1), 2)

        today = E.ist_day(now)
        with self.lock:
            live = self.db.execute("SELECT symbol FROM orders WHERE status IN ('PENDING','OPEN')").fetchall()
            n_today = self.db.execute("SELECT COUNT(*) FROM orders WHERE session=?", (today,)).fetchone()[0]
        if any(r["symbol"] == sym for r in live):
            return skip("already has an open or pending trade")
        if len(live) >= s["maxOpen"]:
            return skip(f"{len(live)} trades already open (max {s['maxOpen']})")
        if n_today >= s["maxPerDay"]:
            return skip(f"{n_today} trades today (max {s['maxPerDay']})")
        acct = self.broker.account()
        if s["dailyLossRs"] and acct["today"] <= -s["dailyLossRs"]:
            return skip(f"daily loss limit hit (₹{acct['today']:,.0f})")

        qty = math.floor(s["riskRs"] / risk)
        fit = math.floor(max(0.0, acct["free"]) * LEVERAGE / entry)
        if qty > fit:
            qty = fit
        if qty < 1:
            return skip("risk per trade too small for 1 share" if fit >= 1 else "not enough free margin")
        detail = {"entry": entry, "stop": stop, "target": target, "qty": qty, "riskPerShare": round(risk, 2),
                  "quality": q, "agree": a.get("agree"), "strength": a.get("strengthScore"), "ltp": a.get("ltp")}
        try:
            res = self.broker.place({"symbol": sym, "side": side, "type": "LIMIT", "qty": qty, "limit_price": entry,
                                     "stop_price": stop, "target_price": target,
                                     "be_r": s["beAtR"] or None, "trail_after_r": s["trailAfterR"] or None,
                                     "trail_r": s["trailR"] if s["trailAfterR"] else None,
                                     "note": f"auto · {kind} alert #{aid}" if aid else f"auto · {kind}"})
        except ValueError as e:
            return skip(str(e))
        self._log(sym, kind, side, "PLACED",
                  f"{'buy' if bull else 'sell'} {qty} @ ₹{entry:,.2f} · stop ₹{stop:,.2f} · target ₹{target:,.2f} ({s['targetR']:g}R)",
                  res["id"], aid, now, detail)
        return {"action": "PLACED", "id": res["id"], **detail}

    # ---------------------------------------------------------------- views
    def decisions(self, limit: int = 200) -> list[dict]:
        rows = [dict(r) for r in self.db.execute("SELECT * FROM decisions ORDER BY at DESC, id DESC LIMIT ?", (limit,))]
        for r in rows:
            r["detail"] = json.loads(r["detail"]) if r["detail"] else None
        return rows

    def state(self) -> dict:
        orders = self.broker.orders()
        kinds = {r["order_id"]: r["kind"] for r in self.db.execute(
            "SELECT order_id, kind FROM decisions WHERE action='PLACED' AND order_id IS NOT NULL")}
        stops = {}                              # engine copies: the book's live trailing stop
        if self.engine is not None:
            for sid, b in self.engine.books.items():
                for sym, p in b.positions().items():
                    if (p["meta"] or {}).get("stop"):
                        stops[(f"engine · {self.engine.strats[sid].name}", sym)] = p["meta"]["stop"]
        for o in orders:
            o["kind"] = kinds.get(o["id"])
            if o["status"] == "OPEN" and o.get("product"):
                o["engineStop"] = stops.get((o.get("note"), o["symbol"]))
        eng = None
        if self.engine is not None:
            pick = self.engine.row()["pick"] or "cash"
            st = self.engine.strats.get(pick)
            sc = getattr(self.engine, "scores", {}) or {}
            eng = {"pick": pick, "name": st.name if st else "Cash", "kind": st.kind if st else None,
                   "summary": st.summary if st else "No strategy has a proven edge right now: nothing is held.",
                   "choices": [{"id": sid, "name": self.engine.strats[sid].name, "kind": self.engine.strats[sid].kind,
                                "score": (sc.get(sid) or {}).get("score")} for sid in self.engine.books]}
        return {"settings": self.settings(), "account": self.broker.account(), "orders": orders,
                "decisions": self.decisions(), "marketOpen": E.market_open(), "engine": eng}

    def reset(self, capital: float) -> None:
        self.broker.reset(capital)
        with self.lock:
            self.db.execute("DELETE FROM decisions")
            self.db.commit()
