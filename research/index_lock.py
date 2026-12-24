"""Round 3b: a profit lock on the NIFTY noise-area strategy, on 1-minute bars.

    .venv/bin/python -m research.index_lock --fetch     (once: ~60 requests, needs the Upstox token in .env)
    .venv/bin/python -m research.index_lock

Rule: the strategy's trailing stop (0.5 x average daily range), and from a net profit of FROM the stop also
keeps KEEP of the best net profit so far. It never loosens. Rupees are for a Rs 10 lakh position. Signals,
bands and ranges are the live ones (3-minute series); only the path between them is finer.
"harsh": a stop moved by a bar's own best price counts as hit if the bar touched it. "kind": only if the bar
closed beyond it. 0.01% extra slippage on a stop; no new trade in a stopped direction that day.
"""
from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from app.engine.strategies import FLAT, TRAIL
from app.terminal import engine as E

from .index_stops import COST, SPLIT, load, stats

FILE = Path(__file__).resolve().parent.parent / "data" / "research" / "1m" / "NIFTY.json"
SLIP, C2 = 0.01, 2 * COST
DAYS = None


def fetch():
    from dotenv import load_dotenv
    load_dotenv()
    from app.upstox import INDEX_KEYS, UpstoxFeed
    feed, out, a = UpstoxFeed(), {}, datetime(2022, 1, 1)
    end = datetime.now() - timedelta(days=1)
    while a <= end:
        b = min(a + timedelta(days=27), end)
        for c in feed._candles(INDEX_KEYS["NIFTY"], "minutes", 1, a, b):
            out[c["t"]] = [c["t"], c["o"], c["h"], c["l"], c["c"]]
        time.sleep(0.35)
        a = b + timedelta(days=1)
    FILE.parent.mkdir(parents=True, exist_ok=True)
    FILE.write_text(json.dumps([out[t] for t in sorted(out)]))
    print(len(out), "bars saved")


def init():
    global DAYS
    m: dict[str, list] = {}
    for t, o, h, l, c in json.loads(FILE.read_text()):
        m.setdefault(E.ist_day(t), []).append((E.ist_minute(t) + 1, o, h, l, c))
    DAYS = []
    for d, three, *rest in load():
        close = {x[0]: x[4] for x in three}
        if len(m.get(d, [])) >= 330:
            DAYS.append((d, [(e, o, h, l, close.get(e, c)) for e, o, h, l, c in m[d]], *rest))


def stop(side, entry, best, u, on, keep):
    s = best * (1 - side * TRAIL * u / 100)
    net = side * (best / entry - 1) * 100 - C2
    if keep is not None and net >= on:
        k = entry * (1 + side * (keep * net + C2) / 100)
        s = max(s, k) if side > 0 else min(s, k)
    return s


def day_pnl(day, on, keep, harsh):
    _, bars, sig, o, pc, u = day
    pos, entry, best, pnl, trades, barred = 0, None, None, 0.0, [], set()

    def close(px, stopped=False):
        nonlocal pos, pnl
        r = pos * (px / entry - 1) * 100 - C2 - (SLIP if stopped else 0)
        pnl += r
        trades.append(r)
        if stopped:
            barred.add(pos)
        pos = 0

    for end, bo, bh, bl, bc in bars:
        if pos:
            adverse = bl if pos > 0 else bh
            s = stop(pos, entry, best, u, on, keep)
            if (adverse - s) * pos <= 0:
                close(bo if (bo - s) * pos <= 0 else s, True)
            else:
                best = max(best, bh) if pos > 0 else min(best, bl)
                s = stop(pos, entry, best, u, on, keep)
                if ((adverse if harsh else bc) - s) * pos <= 0:
                    close(s, True)
        if end >= FLAT:
            if pos:
                close(bc)
            break
        if end in sig:
            want = 1 if bc > max(o, pc) * (1 + sig[end]) else -1 if bc < min(o, pc) * (1 - sig[end]) else 0
            if pos and want == -pos:
                close(bc)
            if not pos and want and want not in barred:
                pos, entry, best = want, bc, bc
    return pnl, trades


def run(job):
    on, keep = job
    out = []
    for harsh in (True, False):
        r = [(d[0], *day_pnl(d, on, keep, harsh)) for d in DAYS]
        T = [x for _, _, t in r for x in t]
        out.append((stats([p for _, p, _ in r]), [stats([p for d, p, _ in r if (d < SPLIT) == tr]) for tr in (True, False)], T))
    return job, out


def main():
    jobs = [(0, None)] + [(f / 1e4, k) for f in (1000, 2000, 3000, 4000, 6000) for k in (.5, .4, .3)]
    print(f"{'lock':24}{'Rs/yr harsh':>12}{'22-24':>8}{'25-26':>8}{'maxDD':>8}{'win%':>6} | {'Rs/yr kind':>10}{'maxDD':>8}")
    with ProcessPoolExecutor(6, initializer=init) as ex:
        for (on, keep), ((a, (tr, te), T), (b, _, _)) in ex.map(run, jobs):
            name = "none (trailing stop)" if keep is None else f"from {on * 1e4:.0f}, keep {keep:.0%}"
            print(f"{name:24}{a['ann'] * 1e4:12.0f}{tr['ann'] * 1e4:8.0f}{te['ann'] * 1e4:8.0f}{a['dd'] * 1e4:8.0f}"
                  f"{sum(x > 0 for x in T) / len(T) * 100:6.0f} | {b['ann'] * 1e4:10.0f}{b['dd'] * 1e4:8.0f}")


if __name__ == "__main__":
    fetch() if "--fetch" in sys.argv else main()
