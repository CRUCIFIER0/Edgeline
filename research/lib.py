"""Strategy research harness: 3-minute session candles, a conservative trade simulator, and stats.

Conventions
  * Bars are [t, o, h, l, c, v] with t in epoch seconds; a session is 09:15-15:27 (125 bars).
  * Fills are conservative. In the entry bar only the stop can be hit (we don't know whether the
    high came before or after the fill). If the stop and the target are both inside one bar, the
    stop wins. A bar that opens past the stop fills at the open (gap slippage). Trailing stops move
    on bar closes and only apply from the next bar.
  * Positions are squared off at the close of the 15:18 bar (the app squares off at 15:20).
  * Costs: COST_PCT of the entry price per round trip (brokerage, STT, exchange, GST, stamp for a
    typical intraday trade) plus SLIP_PCT for every market-type fill (stop entry, stop exit,
    square-off). Limit entries and targets get no slippage.
"""
from __future__ import annotations

import json
import math
import pickle
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [ROOT / "data" / "research" / "3m", ROOT / "data" / "backtest-cache-3m"]
DAYS_PKL = ROOT / "data" / "research" / "days.pkl"
IST = 19800
OPEN, LAST_BAR, SQUARE_OFF = 555, 927, 918
COST_PCT = 0.05
SLIP_PCT = 0.02
INDEXES = ("NIFTY", "BANKNIFTY")


def minute(t: int) -> int:
    return ((t + IST) % 86400) // 60


def day_of(t: int) -> str:
    import time
    return time.strftime("%Y-%m-%d", time.gmtime(t + IST))


# ---------------------------------------------------------------- data
def load_all(refresh: bool = False) -> dict[str, dict[str, list]]:
    """{symbol: {date: bars}} for full sessions only, merged from every source (cached as a pickle)."""
    if DAYS_PKL.exists() and not refresh:
        return pickle.loads(DAYS_PKL.read_bytes())
    syms = sorted({p.stem for src in SOURCES if src.exists() for p in src.glob("*.json")})
    out = {}
    for s in syms:
        merged = {}
        for src in SOURCES:
            p = src / f"{s}.json"
            if p.exists():
                for c in json.loads(p.read_text())["candles"]:
                    merged[c[0]] = c
        days = defaultdict(list)
        for t in sorted(merged):
            m = minute(t)
            if OPEN <= m <= LAST_BAR:
                days[day_of(t)].append(merged[t])
        full = {d: b for d, b in days.items() if len(b) >= 120 and minute(b[0][0]) == OPEN}
        if full:
            out[s] = full
    DAYS_PKL.parent.mkdir(parents=True, exist_ok=True)
    DAYS_PKL.write_bytes(pickle.dumps(out))
    return out


def daily_context(days: dict[str, list], open_bars: int = 2, lookback: int = 14) -> dict[str, dict]:
    """Per date: prior close/high/low, 14-day ATR (from session bars), average opening-window volume."""
    ctx, hist = {}, []
    for d in sorted(days):
        b = days[d]
        o, h, l, c = b[0][1], max(x[2] for x in b), min(x[3] for x in b), b[-1][4]
        ov = sum(x[5] for x in b[:open_bars])
        vol = sum(x[5] for x in b)
        if len(hist) >= lookback:
            prev = hist[-1]
            trs = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"]))
                   for p, x in zip(hist[-lookback - 1:-1], hist[-lookback:])]
            ctx[d] = {"pc": prev["c"], "ph": prev["h"], "pl": prev["l"], "atr": sum(trs) / len(trs),
                      "ovAvg": sum(x["ov"] for x in hist[-lookback:]) / lookback,
                      "volAvg": sum(x["vol"] for x in hist[-lookback:]) / lookback}
        hist.append({"o": o, "h": h, "l": l, "c": c, "ov": ov, "vol": vol})
    return ctx


def bar_atr(bars: list, j: int, n: int = 14) -> float:
    a = max(0, j - n)
    if j <= a:
        return max(1e-9, bars[j][2] - bars[j][3])
    return sum(bars[i][2] - bars[i][3] for i in range(a, j)) / (j - a)


def vwap_series(bars: list) -> list[float]:
    out, pv, v = [], 0.0, 0.0
    for x in bars:
        pv += (x[2] + x[3] + x[4]) / 3 * x[5]
        v += x[5]
        out.append(pv / v if v > 0 else x[4])
    return out


# ---------------------------------------------------------------- simulator
def simulate(bars, j, bull, entry, stop, *, target_r=None, be_r=None, trail_after_r=None, trail_r=None,
             trail_atr=None, trail_bars=None, market_entry=False, exit_min=SQUARE_OFF):
    """One trade entered inside bar j. Returns gross/net R, exit reason, MFE and holding bars."""
    d = 1 if bull else -1
    risk = abs(entry - stop)
    if risk <= 0 or (entry - stop) * d <= 0:
        return None
    cur = stop
    tgt = entry + d * target_r * risk if target_r else None
    best = entry
    exit_px, reason, slip = None, None, SLIP_PCT if market_entry else 0.0
    atr = bar_atr(bars, j)
    b = j
    for b in range(j, len(bars)):
        t, o, h, l, c, v = bars[b]
        adverse = l if bull else h
        if (adverse - cur) * d <= 0:                            # stop
            exit_px = cur if b == j or (o - cur) * d > 0 else o
            reason = "STOP" if cur == stop else ("BE" if abs(cur - entry) < 1e-9 else "TRAIL")
            slip += SLIP_PCT
            break
        if b > j and tgt is not None:
            fav = h if bull else l
            if (fav - tgt) * d >= 0:
                exit_px, reason = (o if (o - tgt) * d > 0 else tgt), "TARGET"
                break
        if minute(t) >= exit_min:
            exit_px, reason = c, "EOD"
            slip += SLIP_PCT
            break
        # trail on what this bar showed (applies from the next bar)
        best = (max(best, h) if bull else min(best, l)) if b > j else (max(best, c) if bull else min(best, c))
        gain = (best - entry) * d / risk
        new = cur
        if be_r is not None and gain >= be_r:
            new = max(new, entry) if bull else min(new, entry)
        if trail_after_r is not None and gain >= trail_after_r:
            if trail_r is not None:
                lvl = best - d * trail_r * risk
                new = max(new, lvl) if bull else min(new, lvl)
            if trail_atr is not None:
                lvl = best - d * trail_atr * atr
                new = max(new, lvl) if bull else min(new, lvl)
            if trail_bars:
                seg = bars[max(j, b - trail_bars + 1):b + 1]
                lvl = min(x[3] for x in seg) if bull else max(x[2] for x in seg)
                new = max(new, lvl) if bull else min(new, lvl)
        cur = new
    if exit_px is None:
        exit_px, reason = bars[-1][4], "EOD"
        slip += SLIP_PCT
    risk_pct = risk / entry * 100
    gross = (exit_px - entry) * d / risk
    return {"r": gross, "net": gross - (COST_PCT + slip) / risk_pct, "reason": reason, "riskPct": risk_pct,
            "mfe": (best - entry) * d / risk, "bars": b - j}


# ---------------------------------------------------------------- stats
def stats(trades: list[dict], key: str = "net") -> dict:
    n = len(trades)
    if n == 0:
        return {"n": 0}
    rs = [t[key] for t in trades]
    mean = sum(rs) / n
    sd = math.sqrt(sum((x - mean) ** 2 for x in rs) / (n - 1)) if n > 1 else 0.0
    wins = [x for x in rs if x > 0]
    losses = [-x for x in rs if x <= 0]
    by_day = defaultdict(float)
    by_month = defaultdict(float)
    for t in trades:
        by_day[t["date"]] += t[key]
        by_month[t["date"][:7]] += t[key]
    eq = peak = dd = 0.0
    for dte in sorted(by_day):
        eq += by_day[dte]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    days = list(by_day.values())
    dm = sum(days) / len(days)
    dsd = math.sqrt(sum((x - dm) ** 2 for x in days) / (len(days) - 1)) if len(days) > 1 else 0.0
    return {"n": n, "days": len(by_day), "perDay": n / max(1, len(by_day)), "win": 100 * len(wins) / n,
            "avg": mean, "se": sd / math.sqrt(n), "t": mean / (sd / math.sqrt(n)) if sd > 0 else 0.0,
            "pf": sum(wins) / sum(losses) if losses and sum(losses) > 0 else float("inf"), "total": sum(rs),
            "maxDD": dd, "sharpe": (dm / dsd * math.sqrt(250)) if dsd > 0 else 0.0,
            "monthsUp": sum(1 for v in by_month.values() if v > 0), "months": len(by_month)}


def fmt(s: dict) -> str:
    if not s.get("n"):
        return "n=0"
    return (f"n={s['n']:6d} ({s['perDay']:5.1f}/day) win={s['win']:4.1f}% avg={s['avg']:+.3f}R "
            f"±{1.96 * s['se']:.3f} t={s['t']:+5.2f} PF={s['pf']:.2f} total={s['total']:+8.1f}R "
            f"DD={s['maxDD']:6.1f}R sharpe={s['sharpe']:+.2f} months+ {s['monthsUp']}/{s['months']}")


def split(trades: list[dict], cut: str):
    return [t for t in trades if t["date"] < cut], [t for t in trades if t["date"] >= cut]
