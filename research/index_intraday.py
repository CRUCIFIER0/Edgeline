"""Round 2, index intraday: two published intraday-momentum effects on NIFTY / BANKNIFTY 3-minute bars
(Jan 2022 onwards), traded as index futures.

    .venv/bin/python -m research.index_intraday [--test]

1. Noise-area momentum - Zarattini, Aziz & Barbon (2024), "Beat the Market: An Effective Intraday
   Momentum Strategy for S&P500 ETF (SPY)". Each minute-of-day gets a band around the open:
   sigma = average |price / open - 1| at that time over the last 14 sessions; upper = max(open,
   prior close) x (1 + sigma), lower = min(open, prior close) x (1 - sigma). Every 30 minutes: go long
   above the upper band, short below the lower one, get out when price is back inside; flat at the close.
   No volume on index bars, so the paper's VWAP stop is left out (the band is the stop).
2. Intraday time-series momentum - Gao, Han, Li & Zhou (2018, JFE): the return from the prior close to
   the first half-hour predicts the last half-hour. Hold the last 30 minutes in that direction.

Train: 2022-2024. Test: 2025 onwards. Cost: 0.04% of value per round trip (index futures: STT on the
sell side, exchange, stamp, GST, a tick of slippage each way).
"""
from __future__ import annotations

import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

from .lib import day_of, minute

ROOT = Path(__file__).resolve().parent.parent / "data" / "research" / "3m"
SPLIT = "2025-01-01"
COST = 0.04


def sessions(sym):
    cs = json.loads((ROOT / f"{sym}.json").read_text())["candles"]
    days = defaultdict(list)
    for c in cs:
        if 555 <= minute(c[0]) <= 927:
            days[day_of(c[0])].append(c)
    return {d: b for d, b in sorted(days.items()) if len(b) >= 120 and minute(b[0][0]) == 555}


def stats(rets: dict) -> str:
    xs = [rets[k] for k in sorted(rets)]
    if len(xs) < 3:
        return "n<3"
    m, sd = st.mean(xs), st.stdev(xs)
    eq = peak = dd = 0.0
    for x in xs:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    yrs = defaultdict(float)
    for k, v in rets.items():
        yrs[k[:4]] += v
    active = sum(1 for x in xs if x != 0)
    return (f"days={len(xs):4d} active={active:4d} mean={m:+.4f}%/day t={m / (sd / math.sqrt(len(xs))):+5.2f} "
            f"ann={m * 250:+6.1f}% sharpe={m / sd * math.sqrt(250) if sd else 0:+.2f} maxDD={dd:5.1f}% "
            f"by year " + " ".join(f"{y}:{v:+.1f}" for y, v in sorted(yrs.items())))


def show(name, rets, test):
    tr = {k: v for k, v in rets.items() if k < SPLIT}
    te = {k: v for k, v in rets.items() if k >= SPLIT}
    print(f"  {name:46s} TRAIN {stats(tr)}")
    if test:
        print(f"  {'':46s} TEST  {stats(te)}")


def noise_area(days, lookback=14, every=30, mult=1.0, cost=COST, mode="band", trades=None):
    """Daily P&L (%) of the noise-area strategy, 1x notional.
    mode "band": exit when price is back inside the band (re-entries allowed);
         "hold": the first signal of the day is held to the close (one trade a day);
         "flip": hold until the opposite band is crossed (then reverse) or the close."""
    ds = sorted(days)
    out = {}
    for n in range(lookback + 1, len(ds)):
        d, bars = ds[n], days[ds[n]]
        pc = days[ds[n - 1]][-1][4]
        o = bars[0][1]
        prior = [days[ds[q]] for q in range(n - lookback, n)]
        mv = defaultdict(list)                # minute -> |close/open - 1| on prior days
        for pb in prior:
            po = pb[0][1]
            for x in pb:
                mv[minute(x[0])].append(abs(x[4] / po - 1))
        up_ref, dn_ref = max(o, pc), min(o, pc)
        pos, pnl, entry, done_today = 0, 0.0, None, False
        for x in bars:
            m_end = minute(x[0]) + 3          # the bar's close time
            p = x[4]
            last = x is bars[-1]
            if pos and entry is not None:
                pass
            if (m_end - 555) % every == 0 and m_end >= 555 + every and not last:
                sig = mv.get(minute(x[0]))
                if not sig or len(sig) < lookback // 2:
                    continue
                s = mult * sum(sig) / len(sig)
                ub, lb = up_ref * (1 + s), dn_ref * (1 - s)
                want = 1 if p > ub else -1 if p < lb else 0
                if mode == "hold" and done_today:
                    continue
                if mode == "flip" and pos and want != -pos:
                    continue
                if pos and want != pos and mode != "hold":
                    pnl += pos * (p / entry - 1) * 100 - cost
                    pos, entry = 0, None
                    if trades is not None:
                        trades.append(d)
                if not pos and want:
                    pos, entry = want, p
                    done_today = True
            if last and pos:
                pnl += pos * (p / entry - 1) * 100 - cost
                pos = 0
                if trades is not None:
                    trades.append(d)
        out[d] = pnl
    return out


def itsm(days, cost=COST, min_abs=0.0):
    """Gao et al.: sign of (prior close -> 09:45) decides the 15:00 -> 15:30 position."""
    ds = sorted(days)
    out = {}
    for a, d in zip(ds, ds[1:]):
        b = {minute(x[0]): x for x in days[d]}
        pc = days[a][-1][4]
        if 627 not in b or 897 not in b:      # 10:27 bar? use the bar ending 09:45 (starts 09:42 = 582)
            pass
        first = b.get(582)                     # bar 09:42-09:45
        start = b.get(897)                     # bar 14:57-15:00 -> its close is the 15:00 price
        end = days[d][-1]                      # last bar, closes 15:30
        if not first or not start:
            continue
        r1 = first[4] / pc - 1
        if abs(r1) * 100 < min_abs:
            out[d] = 0.0
            continue
        r_last = end[4] / start[4] - 1
        out[d] = (1 if r1 > 0 else -1) * r_last * 100 - cost
    return out


def main():
    test = "--test" in sys.argv
    for sym in ("NIFTY", "BANKNIFTY"):
        days = sessions(sym)
        ds = sorted(days)
        print(f"\n=== {sym}: {len(ds)} sessions {ds[0]} -> {ds[-1]} ===")
        for mode in ("band", "hold", "flip"):
            tl = []
            g = noise_area(days, cost=0, mode=mode, trades=tl)
            tr_days = len([d for d in g if d < SPLIT])
            n_tr = len([d for d in tl if d < SPLIT])
            print(f"  -- exit mode '{mode}': {n_tr / tr_days:.2f} round trips a day in train")
            show(f"noise area {mode}, gross", g, test)
            show(f"noise area {mode}, net 0.03% (NIFTY fut actual)", noise_area(days, cost=0.03, mode=mode), test)
            show(f"noise area {mode}, net 0.04% (conservative)", noise_area(days, cost=0.04, mode=mode), test)
        show("first half-hour -> last half-hour", itsm(days), test)
        show("first half-hour -> last half-hour, gross", itsm(days, cost=0), test)
        show("same, only when |first move| >= 0.5%", itsm(days, min_abs=0.5), test)


if __name__ == "__main__":
    main()
