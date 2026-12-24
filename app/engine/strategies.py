"""Candidate strategies for the engine. Each has a backtest (daily % returns of its book, after the
same costs the live book pays) and live rules that trade its paper book. Both use the same helpers
(Roll, momentum_rank, noise bands), so what is tested is what is traded.

Swing / position (daily candles, F&O stocks):
  momentum   12-1 momentum, top 20 of the 150 most-traded stocks, rebalanced each month (shares)
  pullback   RSI(2) < 10 in stocks above their 200-day average, out on a close above the 5-day
             average or after 10 days (stock futures)
  breakout   close above the 55-day high, 3 x ATR(20) trailing stop, max 60 days (stock futures)
Intraday (3-minute bars):
  noise      noise-area momentum on NIFTY futures (Zarattini, Aziz & Barbon 2024), trailing
             stop, flat by 15:18
  movers     the same band rule on the day's 10 strongest / 10 weakest F&O stocks (stock futures),
             ranked live at each check, flat by 15:18
"""
from __future__ import annotations

import logging
import math
from collections import deque
from datetime import datetime, timedelta

from ..terminal import engine as E
from .book import COST, SimBook
from .data import S3_TIMES

log = logging.getLogger(__name__)
LIVE_FROM = 9 * 60 + 16            # first live action of a session
PRECLOSE = 15 * 60 + 20            # end-of-day decisions (market-on-close style)
INDEXES = ("NIFTY", "BANKNIFTY")


# ---------------------------------------------------------------- shared helpers
class Roll:
    """Rolling indicators for one stock, fed one daily bar at a time."""

    def __init__(self) -> None:
        self.prev = None
        self.up = self.dn = 0.0
        self.rsi = 50.0
        self.c200, self.s200 = deque(), 0.0
        self.c5, self.s5 = deque(), 0.0
        self.trs, self.str = deque(), 0.0
        self.hi = deque()                  # (bar number, high), decreasing: max of the last 55 highs
        self.n = 0

    def hh55(self):
        """Highest high of the 55 bars before the next one (None until there are 55)."""
        return self.hi[0][1] if self.n >= 55 and self.hi else None

    def push(self, h: float, l: float, c: float) -> None:
        if self.prev is not None:
            ch = c - self.prev
            self.up = 0.5 * self.up + 0.5 * max(ch, 0.0)
            self.dn = 0.5 * self.dn + 0.5 * max(-ch, 0.0)
            self.rsi = 100.0 if self.dn == 0 else 100 - 100 / (1 + self.up / self.dn)
            tr = max(h, self.prev) - min(l, self.prev)
        else:
            tr = h - l
        for dq, n, attr in ((self.c200, 200, "s200"), (self.c5, 5, "s5"), (self.trs, 20, "str")):
            v = tr if attr == "str" else c
            dq.append(v)
            setattr(self, attr, getattr(self, attr) + v)
            if len(dq) > n:
                setattr(self, attr, getattr(self, attr) - dq.popleft())
        while self.hi and self.hi[-1][1] <= h:
            self.hi.pop()
        self.hi.append((self.n, h))
        while self.hi[0][0] <= self.n - 55:
            self.hi.popleft()
        self.prev = c
        self.n += 1

    @property
    def sma200(self):
        return self.s200 / 200 if len(self.c200) == 200 else None

    @property
    def sma5(self):
        return self.s5 / 5 if len(self.c5) == 5 else None

    @property
    def atr20(self):
        return self.str / 20 if len(self.trs) == 20 else None


def stocks_of(by) -> list[str]:
    return sorted(s for s in by if s not in INDEXES)


def momentum_rank(by, cal, stocks, i, top=20, liq=150):
    """12-1 momentum ranking with data up to the close of cal[i]: among the `liq` most-traded stocks
    (median daily traded value over the past 6 months), the `top` best by return from 12 months
    ago to 1 month ago. Returns [(sym, score%)]."""
    if i < 273:
        return []
    d, d1, d12 = cal[i], cal[i - 21], cal[i - 252]
    elig = []
    for s in stocks:
        b = by[s]
        if d not in b or d1 not in b or d12 not in b:
            continue
        tv = sorted(b[cal[q]][4] * b[cal[q]][5] for q in range(i - 125, i + 1) if cal[q] in b)
        if len(tv) < 100:
            continue
        elig.append((tv[len(tv) // 2], s))
    elig = [s for _, s in sorted(elig, reverse=True)[:liq]]
    sc = [(s, (by[s][d1][4] / by[s][d12][4] - 1) * 100) for s in elig]
    return sorted(sc, key=lambda x: -x[1])[:top]


def daily_returns(eqs: list[tuple[str, float]]) -> dict[str, float]:
    return {d: (e / p - 1) * 100 for (_, p), (d, e) in zip(eqs, eqs[1:]) if p > 0}


class Strategy:
    id = name = kind = product = source = summary = benchmark = ""
    rules: list[str] = []
    tradable = True

    def backtest(self, by, cal, n3) -> dict[str, float]:
        raise NotImplementedError

    def live(self, eng, book, now: float) -> None:
        pass

    def eod(self, eng, book, session: str) -> None:
        pass

    def info(self) -> dict:
        return {"id": self.id, "name": self.name, "kind": self.kind, "product": self.product,
                "source": self.source, "summary": self.summary, "rules": self.rules,
                "benchmark": self.benchmark, "tradable": self.tradable}


# ---------------------------------------------------------------- 1. momentum (position, monthly)
class Momentum(Strategy):
    id, name, kind, product, benchmark = "momentum", "12-1 momentum", "swing", "CNC", "basket"
    source = "Jegadeesh & Titman (1993); NSE's Momentum 30 index uses a cousin of it"
    summary = "Each month, hold the 20 strongest stocks of the last year (skipping the latest month)."
    rules = ["On the first session of each month: rank the 150 most-traded F&O stocks by their return "
             "from 12 months ago to 1 month ago.",
             "Hold the top 20 in equal amounts (shares, delivery). Sell what dropped out, buy what came in, "
             "at the opening prices.",
             "Nothing else happens during the month."]
    TOP, LIQ = 20, 150

    def backtest(self, by, cal, n3):
        stocks = stocks_of(by)
        sb, last, out = SimBook(self.product), {}, {}
        prev_eq = None
        for i in range(274, len(cal)):
            d = cal[i]
            for s in sb.pos:
                if d in by[s]:
                    last.setdefault(s, by[s][d][1])
            if d[:7] != cal[i - 1][:7] or prev_eq is None:
                top = [s for s, _ in momentum_rank(by, cal, stocks, i - 1, self.TOP, self.LIQ)]
                if top:
                    opx = lambda s: by[s][d][1] if d in by[s] else last.get(s)  # noqa: E731
                    for s in list(sb.pos):
                        if s not in top and opx(s):
                            sb.trade_to(s, 0, opx(s), i)
                    new = [s for s in top if s not in sb.pos and d in by[s]]
                    if new:
                        alloc = sb.cash / len(new) / (1 + COST[self.product])
                        for s in new:
                            sb.trade_to(s, alloc / opx(s), opx(s), i)
            for s in sb.pos:
                if d in by[s]:
                    last[s] = by[s][d][4]
            eq = sb.equity(lambda s: last.get(s, 0))
            if prev_eq is not None:
                out[d] = (eq / prev_eq - 1) * 100
            prev_eq = eq
        return out

    def live(self, eng, book, now):
        if E.ist_minute(now) < LIVE_FROM:
            return
        today = E.ist_day(now)
        st = book.state()
        if st.get("month") == today[:7]:
            return
        by, cal = eng.view()
        i = len(cal) - 1
        while i >= 0 and cal[i] >= today:
            i -= 1
        ranked = momentum_rank(by, cal, stocks_of(by), i, self.TOP, self.LIQ)
        if not ranked:
            return
        top = [s for s, _ in ranked]
        held = book.positions()
        need = set(top) | set(held)
        px = {s: eng.price(s) for s in need}
        missing = [s for s in need if not px[s]]
        if missing and (E.ist_minute(now) < 9 * 60 + 45 or len(missing) > len(need) // 4):
            return                    # wait for quotes; after 09:45 only a few stragglers are skipped
        for s in held:
            if s not in top and px.get(s):
                book.trade_to(today, s, 0, px[s], "momentum: dropped out of the top 20")
        new = [s for s in top if s not in held and px.get(s)]
        if new:
            alloc = book.cash / len(new) / (1 + COST[self.product])
            for s in new:
                q = math.floor(alloc / px[s])
                if q >= 1:
                    book.trade_to(today, s, q, px[s], f"momentum: entered the top 20 (12-1 return "
                                  f"{dict(ranked)[s]:+.0f}%)", meta={"score": round(dict(ranked)[s], 1)})
        book.set_state(month=today[:7], ranked=ranked, rebalanced_at=int(now * 1000),
                       skipped=[s for s in missing if s in top])     # no quote by 09:45: sits out the month


# ---------------------------------------------------------------- 2. RSI(2) pullback (swing, days)
class Pullback(Strategy):
    id, name, kind, product, benchmark = "pullback", "RSI-2 pullback", "swing", "FUT", "basket"
    source = "Connors & Alvarez, Short Term Trading Strategies That Work (2008)"
    summary = "Buy sharp 2-day dips in stocks that are above their 200-day average; out on the bounce."
    rules = ["At 15:20: a stock above its 200-day average with RSI(2) under 10 is bought (10% of the book, "
             "up to 10 at a time, most oversold first).",
             "At 15:20: sell when the close is back above the 5-day average, or after 10 sessions.",
             "Traded as stock futures (cheaper than shares, rolled monthly)."]
    MAXPOS, SLOT, RSI, HOLD = 10, 0.10, 10, 10

    def backtest(self, by, cal, n3):
        stocks = stocks_of(by)
        roll = {s: Roll() for s in stocks}
        sb, last, out = SimBook(self.product), {}, {}
        prev_eq = None
        for i, d in enumerate(cal):
            if i and d[:7] != cal[i - 1][:7]:
                sb.roll(lambda s: last.get(s, 0))
            today = {}
            for s in stocks:
                r = by[s].get(d)
                if r:
                    roll[s].push(r[2], r[3], r[4])
                    last[s] = r[4]
                    today[s] = r[4]
            for s in list(sb.pos):
                if s in today:
                    rs = roll[s]
                    if (rs.sma5 and today[s] > rs.sma5) or i - sb.pos[s][1] >= self.HOLD:
                        sb.trade_to(s, 0, today[s], i)
            free = self.MAXPOS - len(sb.pos)
            if free > 0:
                cands = sorted((roll[s].rsi, s) for s in today if s not in sb.pos and roll[s].sma200
                               and today[s] > roll[s].sma200 and roll[s].rsi < self.RSI)
                eq = sb.equity(lambda s: last.get(s, 0))
                for _, s in cands[:free]:
                    v = self.SLOT * eq
                    if sb.cash < v * (1 + COST[self.product]):
                        break
                    sb.trade_to(s, v / today[s], today[s], i)
            eq = sb.equity(lambda s: last.get(s, 0))
            if prev_eq is not None and i > 200:
                out[d] = (eq / prev_eq - 1) * 100
            prev_eq = eq
        return out

    def live(self, eng, book, now):
        m, today = E.ist_minute(now), E.ist_day(now)
        if m < PRECLOSE or book.state().get("done") == today:
            return
        by, cal = eng.view()
        held = book.positions()
        sessions = [d for d in cal if d < today] + [today]
        idx = {d: k for k, d in enumerate(sessions)}
        quotes, rolls = {}, {}
        for s in stocks_of(by):
            ltp = eng.price(s)
            if not ltp:
                continue
            rs = Roll()
            for d in cal[-400:]:
                if d < today and d in by[s]:
                    r = by[s][d]
                    rs.push(r[2], r[3], r[4])
            rs.push(ltp, ltp, ltp)              # today's close ~ the 15:20 price
            quotes[s], rolls[s] = ltp, rs
        for s, p in held.items():
            if s not in quotes:
                continue
            rs, age = rolls[s], idx[today] - idx.get(p["since"], idx[today])
            if rs.sma5 and quotes[s] > rs.sma5:
                book.trade_to(today, s, 0, quotes[s], "pullback: closed back above the 5-day average")
            elif age >= self.HOLD:
                book.trade_to(today, s, 0, quotes[s], f"pullback: {self.HOLD} sessions without a bounce")
        held = book.positions()
        free = self.MAXPOS - len(held)
        if free > 0:
            cands = sorted((rolls[s].rsi, s) for s in quotes if s not in held and rolls[s].sma200
                           and quotes[s] > rolls[s].sma200 and rolls[s].rsi < self.RSI)
            eq = book.equity(eng.price)
            for rsi, s in cands[:free]:
                v = self.SLOT * eq
                if book.cash < v * (1 + COST[self.product]):
                    break
                q = math.floor(v / quotes[s])
                if q >= 1:
                    book.trade_to(today, s, q, quotes[s], f"pullback: RSI(2) {rsi:.0f}, above the 200-day average")
        book.set_state(done=today)


# ---------------------------------------------------------------- 3. 55-day breakout (swing, weeks)
class Breakout(Strategy):
    id, name, kind, product, benchmark = "breakout", "55-day breakout", "swing", "FUT", "basket"
    source = "Donchian channel / Turtle trading rules (Faith, Way of the Turtle, 2007)"
    summary = "Buy a close above the 55-day high; ride it with a 3 x ATR trailing stop."
    rules = ["After the close: a stock that closed above its highest high of the previous 55 sessions is "
             "queued; it is bought at the next open (10% of the book, up to 10 at a time).",
             "At 15:20: sell if the price is more than 3 x ATR(20) below its best close since entry, "
             "or after 60 sessions.",
             "Traded as stock futures (rolled monthly)."]
    MAXPOS, SLOT, HOLD, K = 10, 0.10, 60, 3.0

    def backtest(self, by, cal, n3):
        stocks = stocks_of(by)
        roll = {s: Roll() for s in stocks}
        sb, last, out, pending = SimBook(self.product), {}, {}, []
        prev_eq = None
        for i, d in enumerate(cal):
            if i and d[:7] != cal[i - 1][:7]:
                sb.roll(lambda s: last.get(s, 0))
            # open: buy what yesterday's close queued
            free = self.MAXPOS - len(sb.pos)
            eq = sb.equity(lambda s: last.get(s, 0))
            for s, atr in pending[:max(free, 0)]:
                if d in by[s] and s not in sb.pos:
                    o = by[s][d][1]
                    v = self.SLOT * eq
                    if sb.cash >= v * (1 + COST[self.product]):
                        sb.trade_to(s, v / o, o, i, {"peak": o, "atr": atr})
            pending = []
            # close: trail / exit, then queue new breakouts
            for s in stocks:
                r = by[s].get(d)
                if not r:
                    continue
                c = r[4]
                last[s] = c
                if s in sb.pos:
                    meta = sb.pos[s][2]
                    meta["peak"] = max(meta["peak"], c)
                    if c < meta["peak"] - self.K * meta["atr"] or i - sb.pos[s][1] >= self.HOLD:
                        sb.trade_to(s, 0, c, i)
                else:
                    hh = roll[s].hh55()
                    if hh and c > hh:
                        roll[s].push(r[2], r[3], c)
                        if roll[s].atr20:
                            pending.append((c / hh - 1, s, roll[s].atr20))
                        continue
                roll[s].push(r[2], r[3], c)
            pending = [(s, a) for _, s, a in sorted(pending, reverse=True)]
            eq = sb.equity(lambda s: last.get(s, 0))
            if prev_eq is not None and i > 60:
                out[d] = (eq / prev_eq - 1) * 100
            prev_eq = eq
        return out

    def eod(self, eng, book, session):
        by, cal = eng.view()
        held = book.positions()
        q = []
        for s in stocks_of(by):
            if s in held or session not in by[s]:
                continue
            rs = Roll()
            for d in cal[-200:]:
                if d < session and d in by[s]:
                    r = by[s][d]
                    rs.push(r[2], r[3], r[4])
            hh = rs.hh55()
            r = by[s][session]
            if hh and r[4] > hh:
                rs.push(r[2], r[3], r[4])
                if rs.atr20:
                    q.append((r[4] / hh - 1, s, rs.atr20))
        book.set_state(pending=[[s, a] for _, s, a in sorted(q, reverse=True)], queued_on=session)

    def live(self, eng, book, now):
        m, today = E.ist_minute(now), E.ist_day(now)
        st = book.state()
        if m >= LIVE_FROM and st.get("bought") != today and st.get("pending"):
            held = book.positions()
            free = self.MAXPOS - len(held)
            eq = book.equity(eng.price)
            left = []
            for s, atr in st["pending"]:
                px = eng.price(s)
                if not px:
                    left.append([s, atr])
                    continue
                if free <= 0 or s in held:
                    continue
                v = self.SLOT * eq
                q = math.floor(v / px)
                if q >= 1 and book.cash >= v * (1 + COST[self.product]):
                    book.trade_to(today, s, q, px, "breakout: closed above its 55-day high",
                                  meta={"peak": px, "atr": atr})
                    free -= 1
            if left and (m < 9 * 60 + 45 or len(left) > len(st["pending"]) // 2):
                book.set_state(pending=left)      # wait for quotes; after 09:45 drop only stragglers
                return
            book.set_state(pending=[], bought=today)
        if m >= PRECLOSE and st.get("trailed") != today:
            by, cal = eng.view()
            sessions = [d for d in cal if d < today] + [today]
            idx = {d: k for k, d in enumerate(sessions)}
            for s, p in book.positions().items():
                px = eng.price(s)
                if not px:
                    continue
                meta = p["meta"] or {}
                peak = max(meta.get("peak", p["avg"]), px)
                age = idx[today] - idx.get(p["since"], idx[today])
                if px < peak - self.K * meta.get("atr", 0) and meta.get("atr"):
                    book.trade_to(today, s, 0, px, f"breakout: trailing stop ({self.K:g} x ATR below the best close)")
                elif age >= self.HOLD:
                    book.trade_to(today, s, 0, px, f"breakout: {self.HOLD}-session limit")
                else:
                    book.set_meta(s, {**meta, "peak": peak})
            book.set_state(trailed=today)


# ---------------------------------------------------------------- 4. noise-area momentum (intraday, NIFTY)
CHECKS = list(range(9 * 60 + 45, 14 * 60 + 46, 30))    # 09:45, 10:15, ... 14:45
FLAT = 15 * 60 + 18
TRAIL = 0.5             # trailing stop: this many average daily ranges behind the best price since entry
LOCK_FROM = 0.002       # profit lock (index trades): starts at this net profit, as a share of the position
                        # (Rs 2,000 on Rs 10 lakh) ...
LOCK_KEEP = 0.4         # ... and the stop then keeps at least this share of the best net profit so far
STOP_SLIP = 0.0001      # backtest: extra slippage when a stop is hit
CAUGHT_UP = "caught up: "    # reason prefix of an exit recorded after the fact (Auto Paper looks for it)


def ist_ms(day: str, minute: int) -> int:
    """Epoch milliseconds of an IST minute-of-day."""
    return int((datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=E.IST) + timedelta(minutes=minute)).timestamp() * 1000)


def avg_range(sessions: list[list], lookback: int = 14) -> float:
    """Average daily range, (high - low) / open, over the last sessions of 3-minute bars."""
    v = [(max(x[2] for x in b) - min(x[3] for x in b)) / b[0][1] for b in sessions[-lookback:]]
    return sum(v) / len(v)


def trail_stop(side: int, best: float, rng: float) -> float:
    return best * (1 - side * TRAIL * rng)


def index_stop(side: int, entry: float, best: float, rng: float) -> tuple[float, str]:
    """(stop price, which rule set it) for an index-futures position: the tighter of the trailing stop and
    the profit lock. Both depend only on the best price since entry, so the stop never loosens."""
    s, cost = trail_stop(side, best, rng), 2 * COST["IDXFUT"]
    net = side * (best / entry - 1) - cost
    if net >= LOCK_FROM:
        lock = entry * (1 + side * (LOCK_KEEP * net + cost))
        if (lock - s) * side > 0:
            return lock, "profit lock"
    return s, "trailing stop"


def stop_in_bar(side: int, entry: float, best: float, rng: float, bar) -> tuple[float | None, float, str]:
    """(exit price or None, best price after the bar, rule) for one candle [t, o, h, l, c]. The stop from
    before the bar is checked first: a bar opening beyond it fills at the open, otherwise at the stop. A
    stop moved by this bar's own best price counts as hit if the bar closes beyond it, and fills at that
    stop (checked against 1-minute candles: assuming the bar always turned back later is far too harsh)."""
    o, hi, lo, c = bar[1], bar[2], bar[3], bar[4]
    s, why = index_stop(side, entry, best, rng)
    if (o - s) * side <= 0:
        return o, best, why
    if ((lo if side > 0 else hi) - s) * side <= 0:
        return s, best, why
    best = max(best, hi) if side > 0 else min(best, lo)
    s, why = index_stop(side, entry, best, rng)
    return (s if (c - s) * side <= 0 else None), best, why


def noise_sigma(sessions: list[list], lookback: int = 14) -> dict[int, float]:
    """Per check time: average |price / open - 1| at that time over the given past sessions."""
    acc: dict[int, list] = {}
    for bars in sessions[-lookback:]:
        o = bars[0][1]
        for x in bars:
            end = E.ist_minute(x[0]) + 3
            if end in CHECKS:
                acc.setdefault(end, []).append(abs(x[4] / o - 1))
    return {m: sum(v) / len(v) for m, v in acc.items() if len(v) >= lookback // 2}


class NoiseArea(Strategy):
    id, name, kind, product, benchmark = "noise", "NIFTY noise-area momentum", "intraday", "IDXFUT", "nifty"
    source = "Zarattini, Aziz & Barbon, Beat the Market (2024)"
    summary = ("Go with NIFTY when it breaks out of its normal range for that time of day; out on a trailing "
               "stop or profit lock, or by 15:18.")
    rules = ["Band for each half-hour: today's open (or yesterday's close, whichever is further) +/- the "
             "average move from the open at that time over the last 14 sessions.",
             "Every 30 minutes from 09:45: above the band -> long NIFTY futures, below -> short. "
             "Reverse if the opposite band is crossed.",
             "Trailing stop, checked every few seconds: half of NIFTY's average daily range (last 14 sessions) "
             "behind the best price since entry. It starts as the stop-loss and only ever tightens.",
             "Profit lock: once the trade is Rs 2,000 up after costs (per Rs 10 lakh), the stop keeps at least 40% "
             "of the best profit so far, and rises with it. After any stop, no new trade in that direction until "
             "the next day.",
             "Flat at 15:18. Size: 1x the book (no leverage)."]

    def backtest(self, by, cal, n3):
        days = sorted(n3)
        out = {}
        c = COST[self.product]
        for n in range(15, len(days)):
            d, bars = days[n], n3[days[n]]
            past = [n3[x] for x in days[n - 14:n]]
            sig, rng = noise_sigma(past), avg_range(past)
            o, pc = bars[0][1], n3[days[n - 1]][-1][4]
            pos, entry, best, pnl, barred = 0, None, None, 0.0, set()
            for x in bars:
                end = E.ist_minute(x[0]) + 3
                p = x[4]
                if pos:
                    fill, best, _ = stop_in_bar(pos, entry, best, rng, x)
                    if fill is not None:
                        pnl += pos * (fill / entry - 1) * 100 - (c + STOP_SLIP) * 100
                        barred.add(pos)
                        pos = 0
                if end >= FLAT:
                    if pos:
                        pnl += pos * (p / entry - 1) * 100 - c * 100
                    break
                if end in sig:
                    ub, lb = max(o, pc) * (1 + sig[end]), min(o, pc) * (1 - sig[end])
                    want = 1 if p > ub else -1 if p < lb else 0
                    if pos and want == -pos:
                        pnl += pos * (p / entry - 1) * 100 - c * 100
                        pos = 0
                    if not pos and want and want not in barred:
                        pos, entry, best = want, p, p
                        pnl -= c * 100
            out[d] = pnl
        return out

    def live(self, eng, book, now):
        m, today = E.ist_minute(now), E.ist_day(now)
        st = book.state()
        if st.get("day") != today or "range" not in st:
            n3 = eng.md.n3_sessions()
            past = [n3[d] for d in sorted(n3) if d < today]
            if len(past) < 14:
                return
            o = eng.nifty_open(today)
            if not o:
                return
            st = {"day": today, "open": o, "pc": past[-1][-1][4], "sigma": noise_sigma(past),
                  "range": avg_range(past), "checks": [], "barred": [], "flat": False}
            book.set_state(**st)
        p = eng.price("NIFTY")
        if not p:
            return
        pos = book.positions().get("NIFTY")
        cur = (1 if pos["qty"] > 0 else -1) if pos else 0
        if m >= FLAT:
            if cur:
                book.trade_to(today, "NIFTY", 0, p, "noise: flat before the close")
            if not st.get("flat"):
                book.set_state(flat=True)
            return
        if cur:
            meta = pos["meta"] or {}
            best = max(meta.get("best", pos["avg"]), p) if cur > 0 else min(meta.get("best", pos["avg"]), p)
            stop, rule = index_stop(cur, pos["avg"], best, st["range"])
            if (p - stop) * cur <= 0:
                book.trade_to(today, "NIFTY", 0, p, f"noise: {rule} {stop:,.0f} hit, best {best:,.0f}")
                st["barred"] = st["barred"] + [cur]
                book.set_state(barred=st["barred"])
                cur = 0
            elif best != meta.get("best") or now - meta.get("seen", 0) >= 60:
                book.set_meta("NIFTY", {**meta, "best": best, "stop": round(stop, 2), "seen": int(now)})
        due = [x for x in CHECKS if x <= m < x + 10 and x not in st["checks"]]
        if not due:
            return
        x = due[-1]
        s = st["sigma"].get(str(x), st["sigma"].get(x))
        book.set_state(checks=st["checks"] + [x])
        if s is None:
            return
        o, pc = st["open"], st["pc"]
        ub, lb = max(o, pc) * (1 + s), min(o, pc) * (1 - s)
        want = 1 if p > ub else -1 if p < lb else 0
        if want and want != cur and want not in st["barred"]:
            q = want * book.equity(eng.price) / p
            book.trade_to(today, "NIFTY", q, p,
                          f"noise: NIFTY {p:,.0f} {'above' if want > 0 else 'below'} the band "
                          f"({lb:,.0f} - {ub:,.0f}) at {x // 60:02d}:{x % 60:02d}",
                          meta={"best": p, "stop": round(index_stop(want, p, p, st["range"])[0], 2), "seen": int(now)})
        elif want and want == -cur:                 # that side was stopped out today: just get out
            book.trade_to(today, "NIFTY", 0, p, "noise: opposite band crossed")

    def settle(self, eng, book, day):
        """Close a position whose exit was missed, from that day's candles: its stop if the price hit it
        while nobody was watching, else the 15:18 price."""
        pos, bars = book.positions().get("NIFTY"), eng.md.n3_sessions().get(day)
        if not pos or not bars:
            return False
        side, st, meta = 1 if pos["qty"] > 0 else -1, book.state(), pos["meta"] or {}
        best, rng = meta.get("best"), st.get("range") if st.get("day") == day else None
        for x in bars:
            end = E.ist_minute(x[0]) + 3
            if best and rng and end <= FLAT and x[0] >= meta.get("seen", 0):
                fill, best, rule = stop_in_bar(side, pos["avg"], best, rng, x)
                if fill is not None:
                    book.trade_to(day, "NIFTY", 0, fill, f"{CAUGHT_UP}{rule} hit while the server was off",
                                  ts=ist_ms(day, end))
                    return True
            if end >= FLAT:
                book.trade_to(day, "NIFTY", 0, x[4], f"{CAUGHT_UP}15:18 close missed, the server was off",
                              ts=ist_ms(day, end))
                return True
        return False


# ---------------------------------------------------------------- 5. noise-area on the day's movers (intraday, stocks)
MOVERS_N = 10           # top / bottom N by the move from yesterday's close, ranked at each check
MOVERS_SLOTS = 20       # positions of 1/20 of the book each: 1x at most
MOVERS_LB = 14
MAX_GAP = 0.20          # |open / previous close - 1| above this: a split or bad data, skip the stock
assert S3_TIMES[:-1] == CHECKS


def movers_sigma(rows: list[list], lookback: int = MOVERS_LB) -> list:
    """Per check: average |close at that time / open - 1| over the given compact rows (None if thin)."""
    out = []
    for k in range(len(CHECKS)):
        v = [abs(r[2 + k] / r[1] - 1) for r in rows[-lookback:] if r[2 + k] and r[1]]
        out.append(sum(v) / len(v) if len(v) >= lookback // 2 else None)
    return out


def movers_decide(rows: dict, held: dict, n: int = MOVERS_N, slots: int = MOVERS_SLOTS):
    """One check. rows: {sym: (price, prev_close, open, sigma)}; held: {sym: +1 / -1}.
    Returns (exits, entries): held names that crossed their opposite band, and new (sym, side) in
    order of the size of the move (strongest first) while slots are free. Shared by backtest and live."""
    live = sorted((p / pc - 1, s) for s, (p, pc, o, sg) in rows.items())
    if len(live) < 100:
        return [], []

    def want(s):
        p, pc, o, sg = rows[s]
        return 1 if p > max(o, pc) * (1 + sg) else -1 if p < min(o, pc) * (1 - sg) else 0

    exits = [s for s, side in held.items() if s in rows and want(s) == -side]
    kept = {s for s in held if s not in exits}
    free = slots - len(kept)
    cands = ([(mv, s, 1) for mv, s in live[-n:] if want(s) == 1]
             + [(-mv, s, -1) for mv, s in live[:n] if want(s) == -1])
    entries = []
    for _, s, side in sorted(cands, reverse=True):
        if free <= 0:
            break
        if s not in kept:
            entries.append((s, side))
            free -= 1
    return exits, entries


class Movers(Strategy):
    id, name, kind, product, benchmark = "movers", "Top/bottom-10 movers (noise-area)", "intraday", "FUT", "nifty"
    source = "The noise-area rule (Zarattini, Aziz & Barbon 2024) on single stocks: the app's own variant"
    summary = ("Every half-hour, long the day's 10 strongest stocks above their band and short the 10 "
               "weakest below theirs; flat by 15:18.")
    rules = ["At each check (09:45, 10:15 ... 14:45) rank the F&O stocks by their move from yesterday's close.",
             "Each stock's band: today's open (or yesterday's close, whichever is further) +/- its average "
             "move from the open at that time over its last 14 sessions.",
             "Top 10 above their band -> long stock futures; bottom 10 below theirs -> short, biggest movers "
             "first. Hold until the opposite band is crossed (then reverse).",
             "Up to 20 positions of 5% of the book each (1x at most). Flat at 15:18.",
             "No stop: none of the trailing stops tested on 2026 made it profitable, and most lost more.",
             "Research, 2026: about -0.07% a trade after costs. Kept to compare its live record."]
    md = None                                       # MarketData, set by the engine

    def backtest(self, by, cal, n3):
        s3 = self.md.s3_rows() if self.md else {}
        c, w, K = COST[self.product], 1.0 / MOVERS_SLOTS, len(CHECKS)
        days: dict[str, dict] = {}
        for s, rows in s3.items():
            for i in range(MOVERS_LB, len(rows)):
                r = rows[i]
                o, pc = r[1], rows[i - 1][-1]
                if not o or not pc or abs(o / pc - 1) > MAX_GAP:
                    continue
                days.setdefault(r[0], {})[s] = (o, pc, movers_sigma(rows[i - MOVERS_LB:i]), r)
        out = {}
        for d in sorted(days):
            P, held, pnl = days[d], {}, 0.0
            for k in range(K):
                rows_k = {s: (x[3][2 + k], x[1], x[0], x[2][k]) for s, x in P.items()
                          if x[3][2 + k] and x[2][k] is not None}
                exits, entries = movers_decide(rows_k, {s: v[0] for s, v in held.items()})
                for s in exits:
                    side, e = held.pop(s)
                    pnl += w * (side * (rows_k[s][0] / e - 1) - 2 * c) * 100
                for s, side in entries:
                    held[s] = (side, rows_k[s][0])
            for s, (side, e) in held.items():
                r = P[s][3]
                p = r[2 + K] or next((v for v in reversed(r[2:2 + K]) if v), e)
                pnl += w * (side * (p / e - 1) - 2 * c) * 100
            out[d] = pnl
        return out

    def _context(self, eng, today: str):
        """{sym: (open, sigma per check)} for today; built once a day (opens: one quote request)."""
        if getattr(self, "_ctx", (None,))[0] == today:
            return self._ctx[1]
        opens = eng.stock_opens(today)
        if not opens:
            return None
        s3 = eng.md.s3_rows()
        ctx = {}
        for s, o in opens.items():
            past = [r for r in s3.get(s, []) if r[0] < today]
            if len(past) >= MOVERS_LB:
                ctx[s] = (o, movers_sigma(past))
        self._ctx = (today, ctx)
        return ctx

    def live(self, eng, book, now):
        m, today = E.ist_minute(now), E.ist_day(now)
        st = book.state()
        if st.get("day") != today:
            st = {"day": today, "checks": [], "flat": False}
            book.set_state(**st)
        held = book.positions()
        if m >= FLAT:
            for s in held:
                px = eng.price(s)
                if px:
                    book.trade_to(today, s, 0, px, "movers: flat before the close")
            if not st.get("flat"):
                book.set_state(flat=True)
            return
        due = [x for x in CHECKS if x <= m < x + 10 and x not in st["checks"]]
        if not due:
            return
        ctx = self._context(eng, today)
        if ctx is None:
            return                                  # opens not in yet: try again on the next step
        x = due[-1]
        k = CHECKS.index(x)
        book.set_state(checks=st["checks"] + [x])
        quotes = getattr(eng.feed, "quotes", {}) or {}
        rows = {}
        for s, (o, sig) in ctx.items():
            q = quotes.get(s) or {}
            p, pc = q.get("ltp"), q.get("prev")
            if p and pc and sig[k] is not None and abs(o / pc - 1) <= MAX_GAP:
                rows[s] = (p, pc, o, sig[k])
        sides = {s: 1 if v["qty"] > 0 else -1 for s, v in held.items()}
        exits, entries = movers_decide(rows, sides)
        t = f"{x // 60:02d}:{x % 60:02d}"
        for s in exits:
            book.trade_to(today, s, 0, rows[s][0], f"movers: {s} crossed its opposite band at {t}")
        if entries:
            slot = book.equity(eng.price) / MOVERS_SLOTS
            for s, side in entries:
                p, pc = rows[s][0], rows[s][1]
                book.trade_to(today, s, side * slot / p, p,
                              f"movers: {s} {(p / pc - 1) * 100:+.1f}% on the day, "
                              f"{'above' if side > 0 else 'below'} its band at {t} "
                              f"({'top' if side > 0 else 'bottom'} {MOVERS_N})")

    def settle(self, eng, book, day):
        """Close positions whose 15:18 exit was missed, from that day's stored prices: at a check that was
        missed if the opposite band was crossed there, else at 15:18."""
        s3, st, n = eng.md.s3_rows(), book.state(), 0
        seen = st.get("checks", []) if st.get("day") == day else []
        for s, v in book.positions().items():
            rows = s3.get(s) or []
            i = next((i for i in range(len(rows) - 1, -1, -1) if rows[i][0] == day), -1)
            if v["since"] != day or i < 1:
                continue
            r, side, sig = rows[i], 1 if v["qty"] > 0 else -1, movers_sigma(rows[:i])
            o, pc = r[1], rows[i - 1][-1]
            px, at, why = r[-2] or r[-1], FLAT, "15:18 close missed"
            for k, x in enumerate(CHECKS):
                p, sg = r[2 + k], sig[k]
                if x > max(seen, default=0) and p and sg is not None and (
                        p < min(o, pc) * (1 - sg) if side > 0 else p > max(o, pc) * (1 + sg)):
                    px, at, why = p, x, f"opposite band crossed at {x // 60:02d}:{x % 60:02d}"
                    break
            book.trade_to(day, s, 0, px, f"{CAUGHT_UP}{why}, the server was off", ts=ist_ms(day, at))
            n += 1
        return n > 0


# ---------------------------------------------------------------- 6. order blocks (evidence from Auto Paper)
class OrderBlocks(Strategy):
    id, name, kind, product, benchmark = "orderblock", "Order-block retest (Auto Paper)", "intraday", "MIS", "nifty"
    source = "The app's own setup (ICT / smart-money concepts)"
    summary = "Auto Paper's live account: limit at the block's edge, stop at invalidation, 1.5R target."
    rules = ["Traded by Auto Paper, not by the engine: its daily results are the evidence here.",
             "Research (1 year of 3-minute data): -0.23R a trade after costs, every month negative."]
    tradable = False

    def backtest(self, by, cal, n3):
        return {}


ALL = [Momentum(), Pullback(), Breakout(), NoiseArea(), Movers(), OrderBlocks()]
REJECTED = [
    ("Opening-range breakout (6/15/30 min, stocks in play)", "≈ 0 before costs; negative after (research round 1)"),
    ("VWAP pullbacks, gap-and-go / gap fade, prior-day high/low breaks", "negative after costs (round 1)"),
    ("First half-hour predicts the last half-hour (Gao et al. 2018)", "absent in India, 2022–26"),
    ("NIFTY overnight drift", "not capturable with futures (the premium shrinks overnight)"),
    ("Overnight-gap reversal (Berkman et al.)", "needs fills at the exact auction price; faded to zero in 2026"),
    ("1-week / 1-month reversal", "nothing left after costs"),
]
