"""The strategy engine: keeps every candidate's backtest fresh, paper-trades each one in its own book,
and follows the one with the strongest *proven* edge, or stays in cash when none has one.

Score ("cautious alpha"): each strategy's daily returns (after costs) over the evaluation window are
compared with its benchmark (an equal-weight basket of the F&O stocks for stock strategies, NIFTY for
index ones). alpha = return - beta x benchmark. The score is the yearly alpha we are `confidence`%
sure of (mean - z x standard error, x 250): it rises with a bigger edge, more data and steadier
results, and falls with luck-shaped ones. A strategy needs a score above zero and a year of data to
be picked; the engine switches only if the challenger beats the current pick by `switchMargin`%/yr.

Schedule: data is topped up after each close (15:35+); backtests re-run whenever the data changes;
an intraday exit missed because the server was off is settled from that day's candles (catch_up);
picks are reviewed after the last session of each month (and on first run or on request). The engine's
own account follows the picked strategy's live paper book from the day it was picked.
"""
from __future__ import annotations

import json
import logging
import math
import sqlite3
import statistics as st
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..terminal import engine as E
from ..upstox import INDEX_KEYS
from .book import DEFAULT_CAPITAL, SCHEMA, Book
from .data import DIR, MarketData, last_completed_session
from .strategies import ALL, REJECTED, daily_returns, stocks_of

log = logging.getLogger(__name__)
DB = Path(__file__).resolve().parent.parent.parent / "data" / "engine.db"
SCORES = DIR / "scores.json"
Z = {80: 0.8416, 90: 1.2816, 95: 1.6449}
DEFAULTS = {"enabled": True, "confidence": 90, "window": 5, "switchMargin": 2.0}
MIN_DAYS = 250

ENGINE_SCHEMA = """
CREATE TABLE IF NOT EXISTS engine (id INTEGER PRIMARY KEY CHECK (id = 1), settings TEXT NOT NULL,
  pick TEXT, picked_at TEXT, capital REAL NOT NULL, created_at INTEGER NOT NULL, eod_done TEXT,
  review_due INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS engine_equity (date TEXT PRIMARY KEY, equity REAL NOT NULL, pick TEXT, ret REAL);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, session TEXT,
  pick TEXT, prev TEXT, reason TEXT, scores TEXT);
"""


# ---------------------------------------------------------------- scoring
def score(series: dict, bench: dict, since: str, z: float) -> dict:
    ks = sorted(k for k in series if k >= since and k in bench)
    n = len(ks)
    out = {"n": n, "from": ks[0] if ks else None, "to": ks[-1] if ks else None}
    if n < 30:
        return out
    r = [series[k] for k in ks]
    b = [bench[k] for k in ks]
    mr, mb = st.mean(r), st.mean(b)
    vb = sum((y - mb) ** 2 for y in b) / (n - 1)
    beta = sum((x - mr) * (y - mb) for x, y in zip(r, b)) / (n - 1) / vb if vb else 0.0
    a = [x - beta * y for x, y in zip(r, b)]
    ma, sa = st.mean(a), st.stdev(a)
    se = sa / math.sqrt(n)
    sd = st.stdev(r)
    eq = peak = 1.0
    dd = 0.0
    curve = []
    step = max(1, n // 90)
    for k, x in enumerate(r):
        eq *= 1 + x / 100
        peak = max(peak, eq)
        dd = max(dd, 1 - eq / peak)
        if k % step == 0 or k == n - 1:
            curve.append(round(eq, 4))
    last = r[-250:]
    la = a[-250:]
    g = 1.0
    for x in last:
        g *= 1 + x / 100
    out.update({
        "cagr": round((eq ** (250 / n) - 1) * 100, 2), "vol": round(sd * math.sqrt(250), 2),
        "sharpe": round(mr / sd * math.sqrt(250), 2) if sd else 0.0, "maxDD": round(dd * 100, 1),
        "beta": round(beta, 2), "alpha": round(ma * 250, 2), "t": round(ma / se, 2) if se else 0.0,
        "score": round((ma - z * se) * 250, 2), "last12": round((g - 1) * 100, 1),
        "alpha12": round(st.mean(la) * 250, 1) if la else None, "curve": curve,
    })
    out["eligible"] = n >= MIN_DAYS and out["score"] > 0
    return out


class StrategyEngine:
    def __init__(self, feed, auto=None, db_path: Path = DB) -> None:
        self.feed, self.auto = feed, auto
        self.md = MarketData(feed)
        db_path.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.executescript(SCHEMA + ENGINE_SCHEMA)
        if not self.db.execute("SELECT 1 FROM engine").fetchone():
            self.db.execute("INSERT INTO engine (id, settings, capital, created_at) VALUES (1, ?, ?, ?)",
                            (json.dumps(DEFAULTS), DEFAULT_CAPITAL, int(time.time() * 1000)))
        self.db.commit()
        self.strats = {s.id: s for s in ALL}
        for s in ALL:
            s.md = self.md                           # strategies that need more than the daily panel
        self.books = {s.id: Book(self.db, self.lock, s.id, s.product) for s in ALL if s.tradable}
        self.series: dict[str, dict] = {}            # backtest daily returns per strategy
        self.bench: dict[str, dict] = {}
        self.scores: dict[str, dict] = {}
        self.scored_version = -1
        self.scored_at = None
        self.busy = {"update": False, "backtest": False}
        self.loaded = False
        self.last_error: dict[str, str] = {}
        self._view = (-1, {}, [])
        self._open: dict[str, float] = {}
        self._update_try = 0.0
        self._open_try = 0.0
        self._opens: tuple = (None, {})              # (day, {stock: today's open})
        self._opens_try = 0.0
        self._settle_try: dict[str, int] = {}        # book -> data version its missed exits were tried with

    # ---------------------------------------------------------------- settings / row
    def row(self) -> dict:
        with self.lock:
            r = dict(self.db.execute("SELECT * FROM engine WHERE id=1").fetchone())
        r["settings"] = {**DEFAULTS, **json.loads(r["settings"])}
        return r

    def _set(self, **f) -> None:
        with self.lock:
            self.db.execute(f"UPDATE engine SET {', '.join(k + '=?' for k in f)} WHERE id=1", list(f.values()))
            self.db.commit()

    def update_settings(self, body: dict) -> dict:
        s = self.row()["settings"]
        for k, v in body.items():
            if k not in DEFAULTS:
                continue
            if k == "enabled":
                s[k] = bool(v)
            elif k == "confidence":
                if int(v) not in Z:
                    raise ValueError("confidence must be 80, 90 or 95")
                s[k] = int(v)
            elif k == "window":
                if int(v) not in (3, 5, 10):
                    raise ValueError("window must be 3, 5 or 10 years")
                s[k] = int(v)
            elif k == "switchMargin":
                v = float(v)
                if not 0 <= v <= 20:
                    raise ValueError("switch margin must be 0-20%/yr")
                s[k] = v
        self._set(settings=json.dumps(s))
        if {"confidence", "window"} & set(body):
            self._rescore()
        return s

    # ---------------------------------------------------------------- prices
    def view(self):
        v = self.md.version
        if self._view[0] != v:
            by, cal = self.md.panel()
            self._view = (v, by, cal)
        return self._view[1], self._view[2]

    def price(self, sym: str):
        if sym in INDEX_KEYS:
            q = (getattr(self.feed, "idx_quotes", {}) or {}).get(sym) or {}
        else:
            q = (getattr(self.feed, "quotes", {}) or {}).get(sym) or {}
        return q.get("ltp") or None

    def quotes_ready(self) -> bool:
        """Live quotes are flowing (the feed has filled most of the F&O list): only then do books act,
        so a fresh start doesn't read every price as missing."""
        q = getattr(self.feed, "quotes", {}) or {}
        n = sum(1 for v in q.values() if v.get("ltp"))
        return n >= max(20, int(0.8 * len(getattr(self.feed, "eq_key", {}) or {})))

    def nifty_open(self, day: str):
        """Today's NIFTY opening price (one request a day: the first 1-minute candle)."""
        if day in self._open:
            return self._open[day]
        if time.time() - self._open_try < 30:          # at most one request every 30 s until it works
            return None
        self._open_try = time.time()
        try:
            bars = self.feed._intraday(INDEX_KEYS["NIFTY"], 1)
            bars = [b for b in bars if E.ist_day(b["t"]) == day]
            if bars:
                self._open = {day: bars[0]["o"]}
                return bars[0]["o"]
        except Exception as e:
            log.warning("engine: NIFTY open unavailable: %s", e)
        return None

    def stock_opens(self, day: str):
        """Today's opening price of every F&O stock (one quote request per 500 stocks, once a day)."""
        if self._opens[0] == day:
            return self._opens[1]
        if time.time() - self._opens_try < 30:
            return None
        self._opens_try = time.time()
        try:
            keys = list((getattr(self.feed, "eq_key", {}) or {}).items())
            out = {}
            for i in range(0, len(keys), 500):
                part = keys[i:i + 500]
                data = self.feed._get("/v2/market-quote/quotes",
                                      {"instrument_key": ",".join(k for _, k in part)})["data"]
                got = {q.get("instrument_token"): q for q in data.values()}
                for sym, k in part:
                    o = ((got.get(k) or {}).get("ohlc") or {}).get("open")
                    if o:
                        out[sym] = float(o)
            if keys and len(out) >= 0.8 * len(keys):
                self._opens = (day, out)
                return out
            log.warning("engine: only %d of %d stock opens available", len(out), len(keys))
        except Exception as e:
            log.warning("engine: stock opens unavailable: %s", e)
        return None

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="strategy-engine").start()

    def _loop(self) -> None:
        while True:
            try:
                self.step()
            except Exception:
                log.exception("engine step failed")
            time.sleep(5)

    def step(self, now: float | None = None) -> None:
        now = now or time.time()
        if not self.loaded:
            self.md.load()
            self._load_scores()
            self.loaded = True
        if (self.md.needs_update(now) and not self.busy["update"] and self.feed.token
                and now - self._update_try > 1800):
            self._update_try = now
            self._bg("update", self.md.update)
        if self.scored_version != self.md.version and not self.busy["backtest"] and self.md.daily:
            self._bg("backtest", self.run_backtests)
        settings = self.row()["settings"]
        if settings["enabled"]:
            self.catch_up(now)
        if settings["enabled"] and E.market_open(now) and self.quotes_ready():
            self._roll_futures(now)
            for sid, book in self.books.items():
                try:
                    if self._leftovers(sid, book, now):
                        continue
                    self.strats[sid].live(self, book, now)
                    self.last_error.pop(sid, None)
                except Exception as e:
                    log.exception("engine: %s live step failed", sid)
                    self.last_error[sid] = str(e)
        sess = last_completed_session(now)
        row = self.row()
        if (row["eod_done"] or "") < sess and not self.busy["update"]:
            if (self.md.status["daily_last"] or "") >= sess or (E.ist_day(now) == sess and E.ist_minute(now) >= 16 * 60):
                self.eod(sess)

    def catch_up(self, now: float) -> None:
        """Settle intraday positions whose exit was missed (the server was off at 15:18), once that
        session's candles are in. Each book is tried once per data version."""
        done = last_completed_session(now)
        for sid, book in self.books.items():
            if self.strats[sid].kind != "intraday" or self._settle_try.get(sid) == self.md.version:
                continue
            days = sorted({p["since"] for p in book.positions().values() if p["since"] <= done})
            self._settle_try[sid] = self.md.version
            for d in days:
                try:
                    if self.strats[sid].settle(self, book, d):
                        log.info("engine: %s: missed exits of %s settled", sid, d)
                        self._resnap(sid, book, d)
                except Exception:
                    log.exception("engine: %s couldn't settle %s", sid, d)

    def _resnap(self, sid: str, book: Book, day: str) -> None:
        """The day's equity was already recorded with the positions still open: record it again."""
        s = book.equity_series()
        if not s or s[-1][0] != day:
            return
        book.snapshot(day, book.equity(self.price))
        s = book.equity_series()
        with self.lock:
            rows = self.db.execute("SELECT date, equity, pick, ret FROM engine_equity ORDER BY date DESC LIMIT 2").fetchall()
            if rows and rows[0]["date"] == day and rows[0]["pick"] == sid and rows[0]["ret"] and len(s) >= 2:
                eq0 = rows[1]["equity"] if len(rows) > 1 else self.row()["capital"]
                ret = s[-1][1] / s[-2][1] - 1
                self.db.execute("UPDATE engine_equity SET equity=?, ret=? WHERE date=?", (eq0 * (1 + ret), ret * 100, day))
                self.db.commit()

    def _leftovers(self, sid: str, book: Book, now: float) -> bool:
        """Intraday positions from an earlier day that catch_up couldn't settle: wait for the data update,
        and if it's not coming, close them at the live price. True: don't run the strategy yet."""
        if self.strats[sid].kind != "intraday":
            return False
        today = E.ist_day(now)
        old = {s: p for s, p in book.positions().items() if p["since"] < today}
        if not old:
            return False
        if self.busy["update"] or E.ist_minute(now) < 9 * 60 + 35:
            return True
        for s, p in old.items():
            if self.price(s):
                book.trade_to(today, s, 0, self.price(s), f"{sid}: left over from {p['since']}, closed at the live price")
        return False

    def _bg(self, name, fn) -> None:
        def run():
            try:
                fn()
            except Exception:
                log.exception("engine: %s failed", name)
            finally:
                self.busy[name] = False
        self.busy[name] = True
        threading.Thread(target=run, daemon=True, name=f"engine-{name}").start()

    def _roll_futures(self, now) -> None:
        today = E.ist_day(now)
        for book in self.books.values():
            if book.product != "FUT" or E.ist_minute(now) < 9 * 60 + 16:
                continue
            st_ = book.state()
            if st_.get("roll_month") == today[:7]:
                continue
            if any(p["since"] < today[:7] + "-01" for p in book.positions().values()):
                book.charge_roll(today, self.price)
            book.set_state(roll_month=today[:7])

    # ---------------------------------------------------------------- end of day
    def eod(self, session: str) -> None:
        by, cal = self.view()
        for sid, book in self.books.items():
            try:
                self.strats[sid].eod(self, book, session)
            except Exception:
                log.exception("engine: %s end-of-day failed", sid)

            def close_px(s, session=session):
                r = by.get(s, {}).get(session)
                return r[4] if r else self.price(s)
            book.snapshot(session, book.equity(close_px))
        row = self.row()
        pick = row["pick"] or "cash"
        with self.lock:
            last = self.db.execute("SELECT equity FROM engine_equity ORDER BY date DESC LIMIT 1").fetchone()
        eq0 = last["equity"] if last else row["capital"]
        ret = 0.0
        if pick in self.books:
            s = self.books[pick].equity_series()
            if len(s) >= 2 and s[-1][0] == session and (row["picked_at"] or "") < session:
                ret = s[-1][1] / s[-2][1] - 1
        with self.lock:
            self.db.execute("INSERT INTO engine_equity (date, equity, pick, ret) VALUES (?,?,?,?) "
                            "ON CONFLICT(date) DO UPDATE SET equity=excluded.equity, pick=excluded.pick, ret=excluded.ret",
                            (session, eq0 * (1 + ret), pick, ret * 100))
            self.db.commit()
        nxt = datetime.strptime(session, "%Y-%m-%d")
        for _ in range(10):
            nxt += timedelta(days=1)
            if E.is_trading_date(nxt.strftime("%Y-%m-%d")):
                break
        month_end = nxt.strftime("%Y-%m") != session[:7]
        self._set(eod_done=session, review_due=1 if (month_end or not row["pick"]) else row["review_due"])
        if month_end or not row["pick"]:
            if self.scored_version == self.md.version:
                self.review("end of month" if month_end else "first pick")
        log.info("engine: end of day %s done (pick %s)", session, pick)

    # ---------------------------------------------------------------- backtests and scores
    def run_backtests(self) -> None:
        v = self.md.version
        by, cal = self.view()
        n3 = self.md.n3_sessions()
        t0 = time.time()
        series = {}
        for sid, s in self.strats.items():
            try:
                series[sid] = s.backtest(by, cal, n3)
            except Exception:
                log.exception("engine: %s backtest failed", sid)
                series[sid] = {}
        stocks = stocks_of(by)
        basket = {}
        for a, b in zip(cal, cal[1:]):
            rs = [by[s][b][4] / by[s][a][4] - 1 for s in stocks if a in by[s] and b in by[s]]
            if rs:
                basket[b] = st.mean(rs) * 100
        nifty = daily_returns([(r[0], r[4]) for r in self.md.daily.get("NIFTY", [])])
        self.series, self.bench = series, {"basket": basket, "nifty": nifty}
        self.scored_version = v
        self.scored_at = int(time.time() * 1000)
        log.info("engine: backtests done in %.1fs", time.time() - t0)
        self._rescore()
        if self.row()["review_due"] or not self.row()["pick"]:
            self.review("end of month" if self.row()["pick"] else "first pick")

    def _auto_series(self) -> dict:
        """Order blocks: Auto Paper's realized P&L per session, as % of its capital."""
        if not self.auto:
            return {}
        try:
            cap = self.auto.broker.account()["capital"]
            out = {}
            for o in self.auto.broker.orders(limit=100000):
                if o["status"] == "CLOSED" and o.get("pnl") is not None and not o.get("product"):   # order blocks only
                    out[o["session"]] = out.get(o["session"], 0.0) + o["pnl"] / cap * 100
            return out
        except Exception:
            log.exception("engine: auto paper evidence unavailable")
            return {}

    def _rescore(self) -> None:
        s = self.row()["settings"]
        z = Z[s["confidence"]]
        last = max((max(v) for v in self.series.values() if v), default=None)
        if not last:
            return
        since = f"{int(last[:4]) - s['window']}{last[4:]}"
        scores = {}
        for sid, strat in self.strats.items():
            ser = self.series.get(sid) or {}
            if sid == "orderblock":
                ser = self._auto_series()
                nb = {d: 0.0 for d in ser}            # intraday, flat overnight: judged on its own P&L
                scores[sid] = {**score(ser, nb, "", z), "evidence": "Auto Paper live account"}
                continue
            scores[sid] = {**score(ser, self.bench.get(strat.benchmark, {}), since, z), "evidence": "backtest"}
        self.scores = scores
        SCORES.parent.mkdir(parents=True, exist_ok=True)
        SCORES.write_text(json.dumps({"version": self.scored_version, "at": self.scored_at, "scores": scores}))

    def _load_scores(self) -> None:
        if SCORES.exists():
            try:
                self.scores = json.loads(SCORES.read_text())["scores"]
            except Exception:
                pass

    # ---------------------------------------------------------------- selection
    def review(self, reason: str = "manual") -> dict:
        row = self.row()
        s = row["settings"]
        cur = row["pick"]
        sc = self.scores
        elig = {k: v for k, v in sc.items() if v.get("eligible") and self.strats[k].tradable}
        best = max(elig, key=lambda k: elig[k]["score"]) if elig else "cash"
        why = ""
        if cur in elig and best != cur and elig[best]["score"] < elig[cur]["score"] + s["switchMargin"]:
            why = (f" {self.strats[best].name} scores higher ({elig[best]['score']:+.1f}%/yr) but not by the "
                   f"{s['switchMargin']:g}%/yr switch margin, so the pick stays.")
            best = cur
        if best == "cash":
            text = ("No strategy has a cautious alpha above zero with a year of data, so the engine stays in cash."
                    if sc else "No backtest results yet.")
        else:
            m = elig[best]
            text = (f"{self.strats[best].name}: edge over its benchmark of {m['alpha']:+.1f}%/yr; at "
                    f"{s['confidence']}% confidence at least {m['score']:+.1f}%/yr (t {m['t']:.1f}, "
                    f"{m['n']} days). {len(elig)} of {len(sc)} strategies qualify." + why)
        session = E.session_day()
        changed = best != (cur or "")
        table = {k: {f: v.get(f) for f in ("score", "alpha", "t", "n", "eligible")} for k, v in sc.items()}
        with self.lock:
            self.db.execute("INSERT INTO decisions (ts, session, pick, prev, reason, scores) VALUES (?,?,?,?,?,?)",
                            (int(time.time() * 1000), session, best, cur, f"{reason}: {text}", json.dumps(table)))
            self.db.commit()
        self._set(pick=best, review_due=0, **({"picked_at": session} if changed else {}))
        return {"pick": best, "changed": changed, "reason": text}

    # ---------------------------------------------------------------- reset / state
    def reset(self, capital: float) -> None:
        if not capital or capital < 10000:
            raise ValueError("starting capital must be at least ₹10,000")
        for b in self.books.values():
            b.reset(capital)
        with self.lock:
            self.db.execute("DELETE FROM engine_equity")
            self.db.commit()
        self._set(capital=capital, created_at=int(time.time() * 1000), eod_done=None, picked_at=E.session_day())

    def state(self) -> dict:
        row = self.row()
        pick = row["pick"]
        with self.lock:
            eqs = [dict(r) for r in self.db.execute("SELECT * FROM engine_equity ORDER BY date")]
            decs = [dict(r) for r in self.db.execute("SELECT * FROM decisions ORDER BY id DESC LIMIT 40")]
        for d in decs:
            d["scores"] = json.loads(d["scores"] or "{}")
        eq_last = eqs[-1]["equity"] if eqs else row["capital"]
        live_eq = eq_last
        if pick in self.books:
            b = self.books[pick]
            s = b.equity_series()
            if s and (row["picked_at"] or "") <= s[-1][0] and E.market_open():
                live_eq = eq_last * b.equity(self.price) / s[-1][1]
        nifty = self.md.daily.get("NIFTY") or []
        start = datetime.fromtimestamp(row["created_at"] / 1000, E.IST).strftime("%Y-%m-%d")
        n0 = next((r[4] for r in reversed(nifty) if r[0] < start), None) or (nifty[0][4] if nifty else None)
        n_now = self.price("NIFTY") or (nifty[-1][4] if nifty else None)
        strategies = []
        for sid, strat in self.strats.items():
            d = {**strat.info(), "score": self.scores.get(sid, {}), "error": self.last_error.get(sid)}
            if sid in self.books:
                b = self.books[sid]
                pos = b.positions()
                eq = b.equity(self.price)
                d["book"] = {
                    "equity": round(eq, 2), "capital": b.capital, "cash": round(b.cash, 2),
                    "positions": [{"sym": s, **p, "ltp": self.price(s),
                                   "pnl": round((self.price(s) - p["avg"]) * p["qty"], 2) if self.price(s) else None}
                                  for s, p in sorted(pos.items())],
                    "trades": b.trades(60), "state": {k: v for k, v in b.state().items() if k != "sigma"},
                }
            strategies.append(d)
        return {
            "settings": row["settings"], "pick": pick, "pickedAt": row["picked_at"], "capital": row["capital"],
            "createdAt": row["created_at"], "equity": round(live_eq, 2), "equitySeries": eqs,
            "nifty": {"start": n0, "now": n_now}, "decisions": decs, "strategies": strategies,
            "rejected": [{"name": a, "why": b} for a, b in REJECTED],
            "data": {**self.md.status, "symbols": len(self.md.daily), "scoredAt": self.scored_at,
                     "busy": dict(self.busy)},
            "marketOpen": E.market_open(), "session": E.session_day(), "eodDone": row["eod_done"],
            "minDays": MIN_DAYS,
        }
