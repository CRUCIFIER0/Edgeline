"""Round 2: published short-horizon ideas on 10+ years of daily candles (F&O stocks, NIFTY, BANKNIFTY).

    .venv/bin/python -m research.daily all        # or: overnight | reversal_on | momentum | strev | breakout | pullback
    .venv/bin/python -m research.daily all --test # also show the held-out years

Train: 2015-2022. Test: 2023 onwards (look once, finalists only).

Costs (per round trip, % of value):
  FUT  0.10  stock futures: STT 0.02% on the sell, exchange/stamp/GST, flat brokerage, 0.03% slippage a side
  IDX  0.04  NIFTY / BANKNIFTY futures (far more liquid)
  CASH 0.25  holding shares overnight (STT 0.1% each side + stamp + DP charge)
  MIS  0.09  intraday shares (same as round 1)
Futures and long-only results are shown as excess over an equal-weighted basket of the same stocks, so
the market's own drift and the futures carry cost don't count as edge.

Caveats: the stock list is today's F&O list (survivorship bias: stocks that dropped out since 2015 are
missing, which flatters anything that buys past winners). Upstox daily candles come split/bonus
adjusted (BAJFINANCE 2015 shows ~35, not ~3,500); load() still back-adjusts any overnight gap of -33%
or worse / +50% or more as a guard.
"""
from __future__ import annotations

import json
import math
import statistics as st
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "data" / "research"
D1 = ROOT / "1d"
SPLIT = "2023-01-01"
FUT, IDX, CASH, MIS = 0.10, 0.04, 0.25, 0.09
INDEXES = ("NIFTY", "BANKNIFTY", "INDIAVIX")


def day(t: int) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t + 19800))


# ---------------------------------------------------------------- data
def load() -> dict[str, list[tuple]]:
    """{sym: [(date, o, h, l, c, v), ...]} oldest first, split/bonus gaps back-adjusted."""
    out = {}
    for p in sorted(D1.glob("*.json")):
        rows = [(day(c[0]), *c[1:6]) for c in json.loads(p.read_text())["candles"] if c[4] > 0]
        rows = [r for r in rows if r[1] > 0 and r[2] > 0 and r[3] > 0]
        if p.stem not in INDEXES:
            rows = [r for r in rows if r[5] > 0]
        # back-adjust corporate actions: scale everything before the gap
        for i in range(len(rows) - 1, 0, -1):
            g = rows[i][1] / rows[i - 1][4]
            if g <= 0.67 or g >= 1.5:
                f = g
                rows[:i] = [(d, o * f, h * f, l * f, c * f, v / f) for d, o, h, l, c, v in rows[:i]]
        if len(rows) > 300:
            out[p.stem] = rows
    return out


def panel(data):
    """Aligned close / open lookups by date: {sym: {date: row}} and the trading calendar (NIFTY's)."""
    by = {s: {r[0]: r for r in rows} for s, rows in data.items()}
    cal = [r[0] for r in data["NIFTY"]]
    return by, cal


# ---------------------------------------------------------------- stats
def series_stats(rets: dict[str, float], per_year: int) -> str:
    """rets: {period end date: return in %}."""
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
    up = sum(1 for v in yrs.values() if v > 0)
    return (f"n={len(xs):5d} mean={m:+.3f}% t={m / (sd / math.sqrt(len(xs))):+5.2f} "
            f"ann={m * per_year:+6.1f}% sharpe={m / sd * math.sqrt(per_year):+.2f} maxDD={dd:5.1f}% "
            f"years+ {up}/{len(yrs)}")


def by_year(rets: dict[str, float]) -> str:
    yrs = defaultdict(float)
    for k, v in rets.items():
        yrs[k[:4]] += v
    return " ".join(f"{y}:{v:+.0f}" for y, v in sorted(yrs.items()))


def show(name, rets, per_year, test):
    tr = {k: v for k, v in rets.items() if k < SPLIT}
    te = {k: v for k, v in rets.items() if k >= SPLIT}
    print(f"  {name:44s} TRAIN {series_stats(tr, per_year)}")
    if test:
        print(f"  {'':44s} TEST  {series_stats(te, per_year)}")
        print(f"  {'':44s} by year {by_year(rets)}")


def trade_stats(trades, key="xs"):
    xs = [t[key] for t in trades]
    if len(xs) < 3:
        return "n<3"
    m, sd = st.mean(xs), st.stdev(xs)
    win = sum(1 for x in xs if x > 0) / len(xs) * 100
    yrs = defaultdict(float)
    for t in trades:
        yrs[t["d"][:4]] += t[key]
    up = sum(1 for v in yrs.values() if v > 0)
    return (f"n={len(xs):5d} avg={m:+.3f}% t={m / (sd / math.sqrt(len(xs))):+5.2f} win={win:4.1f}% "
            f"hold={st.mean(t['bars'] for t in trades):4.1f}d years+ {up}/{len(yrs)}")


def show_trades(name, trades, test):
    """Per-trade results: net % and excess % over the equal-weight basket for the same days."""
    def xs(ts):
        v = [t["xs"] for t in ts]
        if len(v) < 3:
            return "-"
        m, sd = st.mean(v), st.stdev(v)
        return f"{m:+.3f}% t={m / (sd / math.sqrt(len(v))):+5.2f}"
    parts = [("TRAIN", [t for t in trades if t["d"] < SPLIT])]
    if test:
        parts.append(("TEST", [t for t in trades if t["d"] >= SPLIT]))
    for i, (label, ts) in enumerate(parts):
        print(f"  {name if i == 0 else '':44s} {label} net {trade_stats(ts, 'net')} | excess {xs(ts)}")


# ---------------------------------------------------------------- helpers
def ew_basket(by, cal, stocks):
    """Equal-weight close-to-close daily return of all stocks trading both days: {date: %}."""
    out = {}
    for a, b in zip(cal, cal[1:]):
        rs = [by[s][b][4] / by[s][a][4] - 1 for s in stocks if a in by[s] and b in by[s]]
        if rs:
            out[b] = st.mean(rs) * 100
    return out


def window_ret(basket, cal_idx, cal, i0, i1):
    """Compounded basket return (%) from close of cal[i0] to close of cal[i1]."""
    g = 1.0
    for i in range(i0 + 1, i1 + 1):
        g *= 1 + basket.get(cal[i], 0.0) / 100
    return (g - 1) * 100


# ---------------------------------------------------------------- 1. index overnight drift
def overnight(data, test):
    print("\n=== Index overnight drift (buy the close, sell the next open) vs intraday (open -> close) ===")
    for idx in ("NIFTY", "BANKNIFTY"):
        rows = data[idx]
        on = {b[0]: (b[1] / a[4] - 1) * 100 - IDX for a, b in zip(rows, rows[1:])}
        intra = {b[0]: (b[4] / b[1] - 1) * 100 - IDX for b in rows}
        gross_on = {b[0]: (b[1] / a[4] - 1) * 100 for a, b in zip(rows, rows[1:])}
        show(f"{idx} overnight, gross", gross_on, 250, test)
        show(f"{idx} overnight, net of {IDX}% futures cost", on, 250, test)
        show(f"{idx} intraday, net", intra, 250, test)


# ---------------------------------------------------------------- 2. attention + overnight-gap reversal
def reversal_on(data, test, k=10, att_frac=0.3):
    """Berkman et al. (2012) / Lou-Polk-Skouras: attention-grabbing stocks gap up at the open on
    retail buying and give it back during the day. Each day: among the most 'attended' stocks
    (largest |yesterday's return| or volume surge), short the k biggest gaps up and buy the k biggest
    gaps down at the open, flat at the close. Shares intraday (MIS) cost on each leg."""
    by, cal = panel(data)
    stocks = [s for s in data if s not in INDEXES]
    print(f"\n=== Attention + overnight-gap reversal, open -> close, k={k} a side, MIS cost {MIS}% ===")
    for att in ("absret", "volume", "all"):
        ls, lo, sh, gross = {}, {}, {}, {}
        for i in range(21, len(cal)):
            d, p = cal[i], cal[i - 1]
            rows = []
            for s in stocks:
                b = by[s]
                if d not in b or p not in b or cal[i - 2] not in b:
                    continue
                prev, today, pp = b[p], b[d], b[cal[i - 2]]
                vols = [b[cal[j]][5] for j in range(i - 21, i - 1) if cal[j] in b]
                if len(vols) < 15:
                    continue
                rows.append({"gap": today[1] / prev[4] - 1, "oc": today[4] / today[1] - 1,
                             "abs": abs(prev[4] / pp[4] - 1), "vs": prev[5] / (st.mean(vols) or 1)})
            if len(rows) < 50:
                continue
            if att == "absret":
                rows = sorted(rows, key=lambda r: -r["abs"])[:int(len(rows) * att_frac)]
            elif att == "volume":
                rows = sorted(rows, key=lambda r: -r["vs"])[:int(len(rows) * att_frac)]
            rows.sort(key=lambda r: r["gap"])
            longs, shorts = rows[:k], rows[-k:]
            l = st.mean(r["oc"] for r in longs) * 100
            s_ = -st.mean(r["oc"] for r in shorts) * 100
            gross[d] = (l + s_) / 2
            lo[d], sh[d] = l - MIS, s_ - MIS
            ls[d] = (l + s_) / 2 - MIS
        show(f"{att}: long+short, gross", gross, 250, test)
        show(f"{att}: long+short, net", ls, 250, test)
        show(f"{att}: long gaps-down only, net", lo, 250, test)
        show(f"{att}: short gaps-up only, net", sh, 250, test)


# ---------------------------------------------------------------- 3. cross-sectional momentum (monthly)
def momentum(data, test, top=20):
    """NSE Momentum-30 style: 0.5 x z(6m return / vol) + 0.5 x z(12m return / vol), monthly rebalance.
    Also the classic 12-1 (skip the latest month). Shown as excess over the equal-weighted universe."""
    by, cal = panel(data)
    stocks = [s for s in data if s not in INDEXES]
    ends = [cal[i] for i in range(len(cal) - 1) if cal[i][:7] != cal[i + 1][:7]]
    idx = {d: i for i, d in enumerate(cal)}
    print(f"\n=== Cross-sectional momentum, top/bottom {top}, monthly, excess over equal-weight universe ===")
    variants = {"NSE-style 6m+12m vol-adj": "nse", "classic 12-1": "121", "6-1": "61", "1-month reversal": "r1"}
    for name, v in variants.items():
        long_x, ls, long_net_cash, long_net_fut = {}, {}, {}, {}
        prev_long = set()
        for a, b in zip(ends, ends[1:]):
            i, j = idx[a], idx[b]
            if i < 260:
                continue
            sc = {}
            for s in stocks:
                bs = by[s]
                if a not in bs or b not in bs or cal[i - 252] not in bs or cal[i - 126] not in bs:
                    continue
                c = bs[a][4]
                rets = [math.log(bs[cal[k]][4] / bs[cal[k - 1]][4]) for k in range(i - 251, i + 1)
                        if cal[k] in bs and cal[k - 1] in bs]
                if len(rets) < 200:
                    continue
                vol = st.pstdev(rets) * math.sqrt(252) or 1e-9
                r12, r6 = c / bs[cal[i - 252]][4] - 1, c / bs[cal[i - 126]][4] - 1
                r1 = c / bs[cal[i - 21]][4] - 1 if cal[i - 21] in bs else 0
                if v == "nse":
                    sc[s] = (r6 / vol, r12 / vol)
                elif v == "121":
                    sc[s] = (1 + r12) / (1 + r1) - 1
                elif v == "61":
                    sc[s] = (1 + r6) / (1 + r1) - 1
                else:
                    sc[s] = -r1
            if len(sc) < 60:
                continue
            if v == "nse":
                z6 = [x[0] for x in sc.values()]
                z12 = [x[1] for x in sc.values()]
                m6, s6, m12, s12 = st.mean(z6), st.pstdev(z6), st.mean(z12), st.pstdev(z12)
                sc = {s: 0.5 * (x[0] - m6) / s6 + 0.5 * (x[1] - m12) / s12 for s, x in sc.items()}
            ranked = sorted(sc, key=lambda s: -sc[s])
            win, lose = ranked[:top], ranked[-top:]
            fwd = {s: (by[s][b][4] / by[s][a][4] - 1) * 100 for s in sc}
            uni = st.mean(fwd.values())
            lr = st.mean(fwd[s] for s in win)
            sr = st.mean(fwd[s] for s in lose)
            turn = len(set(win) - prev_long) / top
            prev_long = set(win)
            long_x[b] = lr - uni
            long_net_fut[b] = lr - uni - turn * FUT
            long_net_cash[b] = lr - uni - turn * CASH
            ls[b] = (lr - sr) / 2 - FUT          # futures both sides, full turnover assumed
        show(f"{name}: long top, excess, gross", long_x, 12, test)
        show(f"{name}: long top, excess, net (shares)", long_net_cash, 12, test)
        show(f"{name}: long top - bottom, net (futures)", ls, 12, test)


# ---------------------------------------------------------------- 4. short-term (weekly) reversal
def strev(data, test, k=20, hold=5):
    """Buy the k worst 5-day performers, hold 5 days (Jegadeesh 1990 / Lehmann 1990); variants that
    only buy losers still above their 200-day average. Excess over the equal-weighted universe."""
    by, cal = panel(data)
    stocks = [s for s in data if s not in INDEXES]
    print(f"\n=== Short-term reversal: k={k} worst 5-day losers, hold {hold} days, futures cost {FUT}% ===")
    for filt in ("none", "uptrend"):
        x, net, ls = {}, {}, {}
        for i in range(210, len(cal) - hold, hold):
            a, e = cal[i], cal[i + hold]
            sc = {}
            for s in stocks:
                b = by[s]
                if a not in b or e not in b or cal[i - 5] not in b:
                    continue
                if filt == "uptrend":
                    cs = [b[cal[j]][4] for j in range(i - 199, i + 1) if cal[j] in b]
                    if len(cs) < 180 or b[a][4] < st.mean(cs):
                        continue
                sc[s] = b[a][4] / b[cal[i - 5]][4] - 1
            if len(sc) < 40:
                continue
            fwd = {s: (by[s][e][4] / by[s][a][4] - 1) * 100 for s in sc}
            uni = st.mean(fwd.values())
            r = sorted(sc, key=lambda s: sc[s])
            lr = st.mean(fwd[s] for s in r[:k])
            wr = st.mean(fwd[s] for s in r[-k:])
            x[e] = lr - uni
            net[e] = lr - uni - FUT
            ls[e] = (lr - wr) / 2 - FUT
        show(f"{filt}: losers, excess gross", x, 250 / hold, test)
        show(f"{filt}: losers, excess net", net, 250 / hold, test)
        show(f"{filt}: losers - winners, net", ls, 250 / hold, test)


# ---------------------------------------------------------------- per-stock trade simulator
def run_trades(by, cal, basket, s, i, bull, exit_fn, max_hold, cost, basket_oc=None):
    """Enter at cal[i+1]'s open; exit_fn(k) -> True to exit at cal[k]'s close. Returns trade dict."""
    b = by[s]
    basket_oc = basket_oc or {}
    if i + 1 >= len(cal) or cal[i + 1] not in b:
        return None
    e = b[cal[i + 1]][1]
    k = i + 1
    while k < min(len(cal) - 1, i + max_hold):
        if cal[k] in b and exit_fn(k):
            break
        k += 1
    if cal[k] not in b:
        return None
    x = b[cal[k]][4]
    r = (x / e - 1) * 100 if bull else (1 - x / e) * 100
    # basket over the same window: entry day open -> close, then close -> close
    g = 1 + basket_oc.get(cal[i + 1], 0.0) / 100
    for q in range(i + 2, k + 1):
        g *= 1 + basket.get(cal[q], 0.0) / 100
    u = (g - 1) * 100
    cost = cost * (1 + (k - i) // 21)          # futures roll: one more round trip per ~month held
    return {"d": cal[i + 1], "net": r - cost, "xs": r - (u if bull else -u) - cost, "bars": k - i}


def rolling(rows, n, col, fn):
    """fn (max/min) of rows[t-n:t][col] for every t (the n bars before t), via a monotonic deque."""
    from collections import deque
    out, dq = [None] * len(rows), deque()
    better = (lambda a, b: a >= b) if fn is max else (lambda a, b: a <= b)
    for t in range(len(rows)):
        while dq and dq[0] < t - n:
            dq.popleft()
        out[t] = rows[dq[0]][col] if dq else None
        while dq and better(rows[t][col], rows[dq[-1]][col]):
            dq.pop()
        dq.append(t)
    return out


# ---------------------------------------------------------------- 5. breakouts (time-series momentum)
def breakout(data, test):
    """Close above the N-day high -> buy next open. Exit on a close below the 10-day low (turtle-style)
    or a 3 x ATR(20) trailing stop from the highest close, max 60 days. Shorts mirror it."""
    by, cal = panel(data)
    stocks = [s for s in data if s not in INDEXES]
    basket = ew_basket(by, cal, stocks)
    basket_oc = {d: st.mean([(by[x][d][4] / by[x][d][1] - 1) * 100 for x in stocks if d in by[x]]) for d in cal}
    nifty = by["NIFTY"]
    pos = {d: i for i, d in enumerate(cal)}
    print(f"\n=== Breakouts, futures cost {FUT}%, net and excess over the equal-weight basket ===")
    for n in (20, 55, 252):
        for bull in (True, False):
            for exit_kind in ("low10", "atr3"):
                trades = []
                for s in stocks:
                    b = by[s]
                    dates = [d for d in cal if d in b]
                    rows = [b[d] for d in dates]
                    hh, ll = rolling(rows, n, 2, max), rolling(rows, n, 3, min)
                    hold_until = -1
                    for t in range(n + 20, len(rows) - 1):
                        i = pos[dates[t]]
                        if i <= hold_until:
                            continue
                        c = rows[t][4]
                        if not ((c > hh[t]) if bull else (c < ll[t])):
                            continue
                        atr = st.mean(max(rows[q][2], rows[q - 1][4]) - min(rows[q][3], rows[q - 1][4])
                                      for q in range(t - 19, t + 1))
                        state = {"best": c}

                        def ex(k, s=s, bull=bull, state=state, atr=atr):
                            bs = by[s]
                            cc = bs[cal[k]][4]
                            state["best"] = max(state["best"], cc) if bull else min(state["best"], cc)
                            if exit_kind == "atr3":
                                return (cc < state["best"] - 3 * atr) if bull else (cc > state["best"] + 3 * atr)
                            lows = [bs[cal[q]][3] if bull else bs[cal[q]][2] for q in range(k - 10, k) if cal[q] in bs]
                            return (cc < min(lows)) if bull else (cc > max(lows))
                        tr = run_trades(by, cal, basket, s, i, bull, ex, 60, FUT, basket_oc)
                        if tr:
                            nd = cal[i]
                            ncs = [nifty[cal[q]][4] for q in range(max(0, i - 199), i + 1) if cal[q] in nifty]
                            tr["mkt_up"] = nifty[nd][4] > st.mean(ncs) if nd in nifty else None
                            trades.append(tr)
                            hold_until = i + tr["bars"]
                side = "long" if bull else "short"
                show_trades(f"{n}-day {side}, exit {exit_kind}", trades, test)
                flt = [t for t in trades if t["mkt_up"] == bull]
                show_trades(f"{n}-day {side}, exit {exit_kind}, with NIFTY trend", flt, test)


# ---------------------------------------------------------------- 6. pullbacks in an uptrend (Connors RSI-2)
def rsi2(closes):
    up = dn = 0.0
    out = [50.0] * len(closes)
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        a = 1 / 2
        up = (1 - a) * up + a * max(ch, 0)
        dn = (1 - a) * dn + a * max(-ch, 0)
        out[i] = 100 if dn == 0 else 100 - 100 / (1 + up / dn)
    return out


def pullback(data, test):
    """Close above the 200-day average and RSI(2) below a threshold -> buy at the close; sell at the
    first close above the 5-day average, max 10 days. Mirror for shorts below the 200-day average."""
    by, cal = panel(data)
    stocks = [s for s in data if s not in INDEXES]
    basket = ew_basket(by, cal, stocks)
    pos = {d: i for i, d in enumerate(cal)}
    print(f"\n=== Pullbacks (RSI-2), futures cost {FUT}%, net and excess over the equal-weight basket ===")
    for thr in (5, 10):
        for bull in (True, False):
            trades = []
            for s in stocks:
                b = by[s]
                dates = [d for d in cal if d in b]
                cl = [b[d][4] for d in dates]
                r2 = rsi2(cl)
                t = 200
                while t < len(dates) - 1:
                    sma200 = sum(cl[t - 199:t + 1]) / 200
                    trig = (cl[t] > sma200 and r2[t] < thr) if bull else (cl[t] < sma200 and r2[t] > 100 - thr)
                    if not trig:
                        t += 1
                        continue
                    e = cl[t]                                  # market-on-close entry
                    k = t + 1
                    while k < min(len(dates) - 1, t + 10):
                        sma5 = sum(cl[k - 4:k + 1]) / 5
                        if (cl[k] > sma5) if bull else (cl[k] < sma5):
                            break
                        k += 1
                    r = (cl[k] / e - 1) * 100 if bull else (1 - cl[k] / e) * 100
                    u = window_ret(basket, None, cal, pos[dates[t]], pos[dates[k]])
                    c = FUT * (1 + (k - t) // 21)
                    trades.append({"d": dates[t], "net": r - c, "xs": r - (u if bull else -u) - c, "bars": k - t})
                    t = k + 1
            show_trades(f"RSI2<{thr} {'long above' if bull else 'short below'} 200-day", trades, test)


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else "all"
    test = "--test" in sys.argv
    data = load()
    cal = [r[0] for r in data["NIFTY"]]
    print(f"{len(data)} symbols, {len(cal)} sessions {cal[0]} -> {cal[-1]}; train < {SPLIT} <= test")
    fns = {"overnight": overnight, "reversal_on": reversal_on, "momentum": momentum, "strev": strev,
           "breakout": breakout, "pullback": pullback, "momentum_robust": momentum_robust}
    for name, fn in fns.items():
        if what == name or (what == "all" and name != "momentum_robust"):
            fn(data, test)
            sys.stdout.flush()



# ---------------------------------------------------------------- 7. momentum robustness (finalist)
def momentum_robust(data, test):
    """Classic 12-1 and NSE-style momentum with a point-in-time universe: each month only the `liq`
    most-traded stocks by median daily traded value over the past 6 months (a stand-in for 'was in
    the F&O list then', since stocks join it after growing). Also top-N neighbours and absolute
    returns next to NIFTY."""
    by, cal = panel(data)
    stocks = [s for s in data if s not in INDEXES]
    ends = [cal[i] for i in range(len(cal) - 1) if cal[i][:7] != cal[i + 1][:7]]
    idx = {d: i for i, d in enumerate(cal)}
    nifty = by["NIFTY"]
    print("\n=== Momentum robustness: point-in-time liquid universe, top-N, absolute vs NIFTY ===")
    for kind in ("121", "nse"):
        for liq in (None, 150, 100):
            for top in (10, 20, 30):
                xs, absr, nf = {}, {}, {}
                prev = set()
                for a, b in zip(ends, ends[1:]):
                    i = idx[a]
                    if i < 260:
                        continue
                    elig = []
                    for s in stocks:
                        bs = by[s]
                        if a not in bs or b not in bs or cal[i - 252] not in bs or cal[i - 126] not in bs or cal[i - 21] not in bs:
                            continue
                        elig.append(s)
                    if liq:
                        tv = {}
                        for s in elig:
                            vals = sorted(by[s][cal[q]][4] * by[s][cal[q]][5] for q in range(i - 125, i + 1) if cal[q] in by[s])
                            tv[s] = vals[len(vals) // 2] if vals else 0
                        elig = sorted(elig, key=lambda s: -tv[s])[:liq]
                    sc = {}
                    for s in elig:
                        bs = by[s]
                        c = bs[a][4]
                        r12, r6, r1 = c / bs[cal[i - 252]][4] - 1, c / bs[cal[i - 126]][4] - 1, c / bs[cal[i - 21]][4] - 1
                        if kind == "121":
                            sc[s] = (1 + r12) / (1 + r1) - 1
                        else:
                            rets = [math.log(bs[cal[k]][4] / bs[cal[k - 1]][4]) for k in range(i - 251, i + 1)
                                    if cal[k] in bs and cal[k - 1] in bs]
                            vol = st.pstdev(rets) * math.sqrt(252) or 1e-9
                            sc[s] = (r6 / vol, r12 / vol)
                    if len(sc) < 50:
                        continue
                    if kind == "nse":
                        z6 = [x[0] for x in sc.values()]
                        z12 = [x[1] for x in sc.values()]
                        m6, s6, m12, s12 = st.mean(z6), st.pstdev(z6), st.mean(z12), st.pstdev(z12)
                        sc = {s: 0.5 * (x[0] - m6) / s6 + 0.5 * (x[1] - m12) / s12 for s, x in sc.items()}
                    win = sorted(sc, key=lambda s: -sc[s])[:top]
                    fwd = {s: (by[s][b][4] / by[s][a][4] - 1) * 100 for s in sc}
                    turn = len(set(win) - prev) / top
                    prev = set(win)
                    lr = st.mean(fwd[s] for s in win) - turn * CASH
                    xs[b] = lr - st.mean(fwd.values())
                    absr[b] = lr
                    if a in nifty and b in nifty:
                        nf[b] = (nifty[b][4] / nifty[a][4] - 1) * 100
                tag = f"{'12-1' if kind == '121' else 'NSE'} top{top} univ={'all' if not liq else f'liq{liq}'}"
                show(tag + " excess, net", xs, 12, test)
                if top == 20:
                    for lbl, lo, hi in (("train", "", SPLIT), ("test", SPLIT, "9999")):
                        if lbl == "test" and not test:
                            continue
                        ks = [k for k in absr if lo <= k < hi and k in nf]
                        ga = math.prod(1 + absr[k] / 100 for k in ks) ** (12 / len(ks)) - 1
                        gn = math.prod(1 + nf[k] / 100 for k in ks) ** (12 / len(ks)) - 1
                        print(f"  {'':44s} {lbl:5s} absolute CAGR {ga * 100:+.1f}% vs NIFTY {gn * 100:+.1f}% "
                              f"(price only, after delivery costs)")


if __name__ == "__main__":
    main()
