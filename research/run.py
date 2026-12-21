"""Run entry signals x exit rules over every F&O stock-session and print train / test stats.

    .venv/bin/python -m research.run ob            # order-block retest (the app's current setup)
    .venv/bin/python -m research.run orb --test    # also show the held-out test period

Discipline: choose on TRAIN only; look at TEST once for the finalists (--test).
"""
from __future__ import annotations

import argparse
import bisect
from collections import defaultdict

from . import lib, strategies as S

CUT = "2026-09-01"   # train: before this date; test: from it

EXITS = {
    "T1.5": dict(target_r=1.5),
    "T3": dict(target_r=3),
    "BE1+T1.5": dict(target_r=1.5, be_r=1),
    "BE1+T3": dict(target_r=3, be_r=1),
    "EOD": dict(),
    "BE1+EOD": dict(be_r=1),
    "trail1R@1R": dict(trail_after_r=1, trail_r=1),
    "trail1R@1R+T3": dict(trail_after_r=1, trail_r=1, target_r=3),
    "trail0.5R@1R": dict(trail_after_r=1, trail_r=0.5),
    "trailATR2@1R": dict(trail_after_r=1, trail_atr=2),
    "trail3bars@1R": dict(trail_after_r=1, trail_bars=3),
    "BE0.5+trail1R@1.5R": dict(be_r=0.5, trail_after_r=1.5, trail_r=1),
}


class Index:
    """NIFTY bars by timestamp, for a causal market-direction feature."""

    def __init__(self, data):
        self.by_day = data.get("NIFTY", {})

    def move(self, date, t):
        """NIFTY % move from its open to the last bar that closed before t."""
        b = self.by_day.get(date)
        if not b:
            return None
        ts = [x[0] for x in b]
        i = bisect.bisect_left(ts, t) - 1
        if i < 0:
            return 0.0
        return (b[i][4] - b[0][1]) / b[0][1] * 100


def candidates(data, gen, **kw):
    idx = Index(data)
    out = []
    for sym, days in data.items():
        if sym in lib.INDEXES:
            continue
        ctx = lib.daily_context(days)
        for date, bars in days.items():
            c = ctx.get(date)
            for e in gen(bars, c, **kw) if gen is not S.ob_retest else gen(bars, c):
                e.update(sym=sym, date=date, bars=bars, ctx=c)
                e["rv"] = (sum(x[5] for x in bars[:2]) / c["ovAvg"]) if c and c["ovAvg"] else None
                e["mkt"] = idx.move(date, bars[e["j"]][0])
                out.append(e)
    return out


def simulate_all(cands, exit_kw):
    out = []
    for e in cands:
        r = lib.simulate(e["bars"], e["j"], e["bull"], e["entry"], e["stop"], market_entry=e["market_entry"],
                         **exit_kw)
        if r:
            r.update(date=e["date"], sym=e["sym"], bull=e["bull"], min=e["min"])
            out.append(r)
    return out


def table(cands, title, show_test=False, exits=EXITS):
    print(f"\n=== {title}: {len(cands)} entries ===")
    for name, kw in exits.items():
        tr, te = lib.split(simulate_all(cands, kw), CUT)
        print(f"  {name:20s} TRAIN {lib.fmt(lib.stats(tr))}{extra(tr)}")
        if show_test:
            print(f"  {'':20s} TEST  {lib.fmt(lib.stats(te))}{extra(te)}")


def extra(trades):
    """Gross R (before costs) and median stop distance, to see how much costs are doing."""
    if not trades:
        return ""
    g = lib.stats(trades, "r")["avg"]
    rp = sorted(t["riskPct"] for t in trades)[len(trades) // 2]
    return f" gross={g:+.3f}R stop~{rp:.2f}%"


def top_k_per_day(cands, k, key="rv", min_val=None):
    by = defaultdict(list)
    for e in cands:
        if e.get(key) is not None and (min_val is None or e[key] >= min_val):
            by[e["date"]].append(e)
    out = []
    for v in by.values():
        out += sorted(v, key=lambda e: -e[key])[:k]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("what")
    ap.add_argument("--test", action="store_true")
    a = ap.parse_args()
    data = lib.load_all()
    dates = sorted({d for s in data.values() for d in s})
    print(f"{len(data)} symbols, {len(dates)} sessions {dates[0]} → {dates[-1]}, cut {CUT}")
    t = a.test
    if a.what == "ob":
        c = candidates(data, S.ob_retest)
        table(c, "OB retest, all", t)
        table([e for e in c if e["withVwap"] and e["min"] < 14 * 60 + 30], "OB retest, with VWAP, before 14:30", t)
    elif a.what == "orb":
        for ob in (2, 5, 10):                       # 6, 15, 30-minute opening range
            for sm in ("range", "atr"):
                c = candidates(data, S.orb, or_bars=ob, stop_mode=sm)
                table(c, f"ORB {ob * 3}min stop={sm}, all stocks", t)
                table(top_k_per_day(c, 20, min_val=1.0), f"ORB {ob * 3}min stop={sm}, top-20 relative volume", t)
    elif a.what == "orb_mkt":
        for ob in (2, 5, 10):
            c = candidates(data, S.orb, or_bars=ob, stop_mode="atr")
            sel = [e for e in c if e["mkt"] is not None and (e["mkt"] > 0) == e["bull"]]
            table(sel, f"ORB {ob * 3}min atr-stop, with NIFTY direction", t)
            table(top_k_per_day(sel, 20, min_val=1.0), f"ORB {ob * 3}min atr-stop, with NIFTY, top-20 RV", t)
    elif a.what == "vwap":
        for mm in (0.5, 1.0):
            c = candidates(data, S.vwap_pullback, min_move_atr=mm)
            table(c, f"VWAP pullback, trend >= {mm} ATR", t)
            sel = [e for e in c if e["mkt"] is not None and (e["mkt"] > 0) == e["bull"]]
            table(sel, f"VWAP pullback, trend >= {mm} ATR, with NIFTY", t)
    elif a.what == "gap":
        for mode in ("go", "fade"):
            for g in (1.0, 2.0):
                table(candidates(data, S.gap, mode=mode, min_gap_pct=g), f"gap {mode} >= {g}%", t)
    elif a.what == "pdhl":
        c = candidates(data, S.pdhl_break)
        table(c, "prior-day high/low break", t)
        sel = [e for e in c if e["mkt"] is not None and (e["mkt"] > 0) == e["bull"]]
        table(sel, "prior-day high/low break, with NIFTY", t)


if __name__ == "__main__":
    main()


def breakdown(trades, key="net"):
    """Robustness views of one trade list: by month, by side, by entry hour, by stop width."""
    def line(label, ts):
        s = lib.stats(ts, key)
        return f"    {label:12s} n={s['n']:5d} avg={s.get('avg', 0):+.3f}R total={s.get('total', 0):+7.1f}R" if s["n"] else f"    {label:12s} n=0"
    groups = [
        ("month", lambda t: t["date"][:7]),
        ("side", lambda t: "long" if t["bull"] else "short"),
        ("hour", lambda t: f"{t['min'] // 60:02d}h"),
        ("stop %", lambda t: next(f"<{b}%" for b in (0.3, 0.5, 0.75, 1.0, 1.5, 99) if t["riskPct"] < b)),
        ("exit", lambda t: t["reason"]),
    ]
    for name, f in groups:
        print(f"  by {name}:")
        by = defaultdict(list)
        for t in trades:
            by[f(t)].append(t)
        for k in sorted(by):
            print(line(k, by[k]))
