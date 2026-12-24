"""Round 3: stop-loss, trailing and target exits for the NIFTY noise-area strategy (3-minute bars).

    .venv/bin/python -m research.index_stops

The entry rule is the live engine's (checks every 30 minutes from 09:45 to 14:45, reverse on the opposite
band, flat at 15:18, 0.0175% a side). Every exit is tested with the price inside each 3-minute bar:
  * the stop from before the bar is checked first; a bar that opens beyond it fills at its open, otherwise
    at the stop ("late"). "early" also counts a stop moved by the bar's own best price as hit if the bar
    touched it at all, filled at that stop: the pessimistic order. For tight stops the two are far apart
    and 1-minute bars are needed (see index_lock).
  * distances are in units of the average daily range (high - low, % of open) of the last 14 sessions, so a
    quiet and a wild month are treated alike.
After a stop: "wait" = no new trade in that direction until the next day (the other side is still allowed);
"again" = the next half-hourly check may re-enter.
Train: 2022-2024. Test: 2025 onwards.
"""
from __future__ import annotations

import json
import math
import statistics as st
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from app.engine.strategies import CHECKS, FLAT, noise_sigma
from app.terminal import engine as E

COST = 0.0175                      # % a side
SPLIT = "2025-01-01"
FILE = Path(__file__).resolve().parent.parent / "data" / "engine" / "nifty3m.json"


def load():
    ses: dict[str, list] = {}
    for c in json.loads(FILE.read_text()):
        ses.setdefault(E.ist_day(c[0]), []).append(c)
    days = [d for d in sorted(ses) if len(ses[d]) >= 100]
    out = []
    for n in range(15, len(days)):
        past = [ses[d] for d in days[n - 14:n]]
        bars = ses[days[n]]
        rng = st.mean((max(b[2] for b in p) - min(b[3] for b in p)) / p[0][1] * 100 for p in past)
        out.append((days[n], [(E.ist_minute(b[0]) + 3, b[1], b[2], b[3], b[4]) for b in bars],
                    noise_sigma(past), bars[0][1], past[-1][-1][4], rng))
    return out


def level(rule, side, entry, best, u):
    """The stop price in force: rule = {"sl": x, "tr": x, "after": x, "keep": f} in units of u (% of entry)."""
    lv = []
    if rule.get("sl"):
        lv.append(entry * (1 - side * rule["sl"] * u / 100))
    gain = side * (best / entry - 1) * 100
    if gain >= rule.get("after", 0) * u:
        if rule.get("tr"):
            lv.append(best * (1 - side * rule["tr"] * u / 100))
        if rule.get("keep") is not None and rule.get("after"):
            lv.append(entry * (1 + side * rule["keep"] * gain / 100))
    if not lv:
        return None
    return max(lv) if side > 0 else min(lv)


def day_pnl(day, rule, again=False, early=False, cost=COST):
    d, bars, sig, o, pc, u = day
    pos, entry, best, pnl, trades, barred = 0, None, None, 0.0, [], set()

    def close(px, why):
        nonlocal pos, pnl
        r = pos * (px / entry - 1) * 100 - 2 * cost
        pnl += r
        trades.append((r, why))
        pos = 0

    for end, bo, bh, bl, bc in bars:
        if pos:
            s = level(rule, pos, entry, best, u)
            if early and (s is None or (bl > s if pos > 0 else bh < s)):
                nb = max(best, bh) if pos > 0 else min(best, bl)
                s2 = level(rule, pos, entry, nb, u)
                if s2 is not None and (bl <= s2 if pos > 0 else bh >= s2):
                    best, s, bo = nb, s2, s2                # moved and hit inside this bar: fills at the new stop
            tp = entry * (1 + pos * rule["tp"] * u / 100) if rule.get("tp") else None
            if s is not None and (bl <= s if pos > 0 else bh >= s):
                if not again:
                    barred.add(pos)
                close(min(s, bo) if pos > 0 else max(s, bo), "stop")
            elif tp is not None and (bh >= tp if pos > 0 else bl <= tp):
                if not again:
                    barred.add(pos)
                close(tp, "target")
            else:
                best = max(best, bh) if pos > 0 else min(best, bl)
        if end >= FLAT:
            if pos:
                close(bc, "flat")
            break
        if end in sig:
            ub, lb = max(o, pc) * (1 + sig[end]), min(o, pc) * (1 - sig[end])
            want = 1 if bc > ub else -1 if bc < lb else 0
            if pos and want == -pos:
                close(bc, "flip")
            if not pos and want and want not in barred:
                pos, entry, best = want, bc, bc
    return pnl, trades


DAYS = None


def init():
    global DAYS
    DAYS = load()


def stats(xs):
    m, sd = st.mean(xs), st.stdev(xs)
    eq = pk = dd = 0.0
    for x in xs:
        eq += x
        pk = max(pk, eq)
        dd = max(dd, pk - eq)
    return {"mean": m, "t": m / (sd / math.sqrt(len(xs))), "ann": m * 250, "sd": sd, "dd": dd, "worst": min(xs)}


def run(job):
    name, rule, again, early = job
    tr, te, T = [], [], []
    for day in DAYS:
        p, t = day_pnl(day, rule, again, early)
        (tr if day[0] < SPLIT else te).append(p)
        T += t
    return name, stats(tr), stats(te), stats(tr + te), len(T), sum(1 for r, _ in T if r > 0) / len(T), \
        sum(1 for _, w in T if w == "stop") / len(T)


def jobs():
    J = [("no stop (live until 22 Dec)", {}, False, False)]
    for again in (False, True):
        a = " again" if again else " wait"
        J += [(f"stop {x}{a}", {"sl": x}, again, False) for x in (.25, .4, .5, .6, .75, 1.0)]
        J += [(f"trail {x}{a}", {"tr": x}, again, False) for x in (.25, .4, .5, .6, .75, 1.0)]
        J += [(f"trail {b} after +{y}{a}", {"tr": b, "after": y}, again, False)
              for y in (.4, .6, .8) for b in (.25, .4, .5, .6)]
        J += [(f"keep {int(k * 100)}% after +{y}{a}", {"keep": k, "after": y}, again, False)
              for y in (.4, .6, .8) for k in (0, .33, .5, .67)]
        J += [(f"target {x}{a}", {"tp": x}, again, False) for x in (.5, .75, 1.0, 1.5)]
    return J


def show(rs):
    print(f"{'exit':34}{'TRAIN %/day':>12}{'t':>6}{'DD':>6} |{'TEST %/day':>11}{'t':>6}{'DD':>6} |{'ALL ann%':>9}{'DD':>6}{'worst':>7}{'win':>5}{'stops':>6}")
    for n, a, b, c, k, w, s in rs:
        print(f"{n:34}{a['mean']:+12.4f}{a['t']:+6.2f}{a['dd']:6.1f} |{b['mean']:+11.4f}{b['t']:+6.2f}{b['dd']:6.1f} |{c['ann']:+9.2f}{c['dd']:6.1f}{c['worst']:+7.2f}{w * 100:5.0f}{s * 100:6.0f}")


if __name__ == "__main__":
    early = "--early" in sys.argv
    js = [(n, r, a, early) for n, r, a, _ in jobs()]
    with ProcessPoolExecutor(6, initializer=init) as ex:
        rs = list(ex.map(run, js, chunksize=4))
    show(rs[:1] + sorted(rs[1:], key=lambda r: -r[1]["mean"]))
