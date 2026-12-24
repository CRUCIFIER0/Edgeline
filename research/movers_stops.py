"""Round 3: the trailing stop on the top/bottom-10 movers strategy (stock futures, 3-minute bars, 2026).

    .venv/bin/python -m research.movers_stops

Same entries as the live strategy (movers_decide). Between the half-hourly checks each position's trailing
stop is checked on every 3-minute bar, with 0.02% slippage on a stop. "harsh": a stop moved by a bar's own
best price counts as hit if the bar touched it; "kind": only if the bar closed beyond it. Distance: x times the stock's average daily range over the last 14 sessions. After a
stop, no new trade in that stock and direction until the next day.
"""
from __future__ import annotations

import json
import math
import statistics as st
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from app.engine.strategies import (CHECKS, FLAT, MAX_GAP, MOVERS_LB, MOVERS_N, MOVERS_SLOTS, movers_sigma)
from app.terminal import engine as E

ROOT = Path(__file__).resolve().parent.parent / "data"
COST, SLIP = 0.05, 0.02            # % a side; % extra on a stop


def panel():
    """{day: {sym: (open, prev close, sigma per check, compact row, avg range %)}}"""
    s3 = json.loads((ROOT / "engine" / "stocks3m.json").read_text())
    days: dict[str, dict] = {}
    for s, rows in s3.items():
        p = ROOT / "engine" / "daily" / f"{s}.json"
        if not p.exists():
            continue
        dly = json.loads(p.read_text())
        at = {r[0]: i for i, r in enumerate(dly)}
        for i in range(MOVERS_LB, len(rows)):
            r, pc = rows[i], rows[i - 1][-1]
            j = at.get(r[0])
            if not r[1] or not pc or abs(r[1] / pc - 1) > MAX_GAP or j is None or j < 14:
                continue
            u = st.mean((x[2] - x[3]) / x[1] * 100 for x in dly[j - 14:j] if x[1])
            days.setdefault(r[0], {})[s] = (r[1], pc, movers_sigma(rows[i - MOVERS_LB:i]), r, u)
    return days


def want(x, k):
    o, pc, sg, r, _ = x
    p = r[2 + k]
    if not p or sg[k] is None:
        return 0
    return 1 if p > max(o, pc) * (1 + sg[k]) else -1 if p < min(o, pc) * (1 - sg[k]) else 0


def paths(job):
    """The 3-minute bars of one stock on the days it could be traded."""
    s, need = job
    out = {}
    for src in ("research/3m", "backtest-cache-3m"):
        p = ROOT / src / f"{s}.json"
        if p.exists():
            for c in json.loads(p.read_text())["candles"]:
                d = E.ist_day(c[0])
                if d in need:
                    out.setdefault(d, {})[E.ist_minute(c[0]) + 3] = (c[1], c[2], c[3], c[4])
    return s, out


def simulate(days, bars, x, refill=True, harsh=True):
    """Daily P&L (%) and trades [(pnl %, why)] with a trailing stop of x ranges (None = no stop).
    refill=False: a stopped position keeps its slot for the day, so no other stock replaces it."""
    out, T = {}, []
    w = 1 / MOVERS_SLOTS
    for d in sorted(days):
        P, held, barred, pnl = days[d], {}, set(), 0.0

        def close(s, px, why, extra=0.0):
            nonlocal pnl
            side, e, _ = held.pop(s)
            r = (side * (px / e - 1)) * 100 - 2 * COST - extra
            pnl += w * r
            T.append((r, why))

        times = sorted({t for s in P for t in bars.get(s, {}).get(d, {}) if t <= FLAT})
        for t in times:
            if x:
                for s in list(held):
                    b = bars[s][d].get(t)
                    if not b:
                        continue
                    side, e, best = held[s]
                    adverse, dist = (b[2] if side > 0 else b[1]), 1 - side * x * P[s][4] / 100
                    lv = best * dist
                    if (adverse - lv) * side <= 0:
                        px = b[0] if (b[0] - lv) * side <= 0 else lv
                    else:
                        best = max(best, b[1]) if side > 0 else min(best, b[2])
                        held[s] = (side, e, best)
                        lv = best * dist
                        px = lv if ((adverse if harsh else b[3]) - lv) * side <= 0 else None
                    if px is not None:
                        barred.add((s, side))
                        close(s, px, "stop", SLIP)
            if t in CHECKS:
                k = CHECKS.index(t)
                live = sorted((y[3][2 + k] / y[1] - 1, s) for s, y in P.items() if y[3][2 + k] and y[2][k] is not None)
                if len(live) < 100:
                    continue
                for s in [s for s, v in held.items() if want(P[s], k) == -v[0]]:
                    close(s, P[s][3][2 + k], "flip")
                c = ([(m, s, 1) for m, s in live[-MOVERS_N:] if want(P[s], k) == 1]
                     + [(-m, s, -1) for m, s in live[:MOVERS_N] if want(P[s], k) == -1])
                for _, s, side in sorted(c, reverse=True):
                    if len(held) + (0 if refill else len(barred)) >= MOVERS_SLOTS:
                        break
                    if s not in held and (s, side) not in barred:
                        held[s] = (side, P[s][3][2 + k], P[s][3][2 + k])
        for s in list(held):
            r = P[s][3]
            close(s, r[13] or next(v for v in reversed(r[2:13]) if v), "flat")
        out[d] = pnl
    return out, T


def main():
    days = panel()
    need: dict[str, set] = {}
    for d, P in days.items():
        for k in range(len(CHECKS)):
            live = sorted((y[3][2 + k] / y[1] - 1, s) for s, y in P.items() if y[3][2 + k] and y[2][k] is not None)
            for _, s in live[-MOVERS_N:] + live[:MOVERS_N]:
                if want(P[s], k):
                    need.setdefault(s, set()).add(d)
    with ProcessPoolExecutor(6) as ex:
        bars = dict(ex.map(paths, need.items(), chunksize=6))
    have = {d for b in bars.values() for d in b}
    days = {d: P for d, P in days.items() if d in have}
    ds = sorted(days)
    mid = ds[len(ds) // 2]
    print(f"{len(ds)} days {ds[0]} -> {ds[-1]}")
    print(f"{'trail (x range)':22}{'%/day':>9}{'t':>7}{'1st half':>10}{'2nd half':>10}{'maxDD':>7}{'worst':>7}{'%/trade':>9}{'win':>5}{'stops':>7}{'trades':>8}")
    for x, refill, harsh in [(None, True, True)] + [(x, f, h) for h in (True, False) for f in (True, False)
                                                    for x in (.25, .5, .75, 1.0, 1.5, 2.0)]:
        r, T = simulate(days, bars, x, refill, harsh)
        xs = [r[d] for d in ds]
        m, sd = st.mean(xs), st.stdev(xs)
        eq = pk = dd = 0.0
        for v in xs:
            eq += v
            pk = max(pk, eq)
            dd = max(dd, pk - eq)
        print(f"{'none' if x is None else f'{x}' + ('' if refill else ' no refill') + ('' if harsh else ' kind'):22}{m:+9.4f}{m / sd * math.sqrt(len(xs)):+7.2f}"
              f"{st.mean(r[d] for d in ds if d < mid):+10.4f}{st.mean(r[d] for d in ds if d >= mid):+10.4f}{dd:7.1f}{min(xs):+7.2f}"
              f"{st.mean(p for p, _ in T):+9.3f}{sum(p > 0 for p, _ in T) / len(T) * 100:5.0f}{sum(y == 'stop' for _, y in T) / len(T) * 100:6.0f}%{len(T):8d}")


if __name__ == "__main__":
    main()
