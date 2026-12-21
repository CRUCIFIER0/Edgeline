"""Entry signals for research. Each generator yields candidate trades for one stock-session:
dict(j=entry bar, bull, entry, stop, market_entry, **features). Exits are chosen separately
(lib.simulate), so every entry can be tested with every exit rule.

All signals are causal: they use only bars up to the entry bar, the prior days' context, and
(for the market filter) the index bars up to the same time.
"""
from __future__ import annotations

from app.terminal.edge import ATR_LB, _rng, _tavg, find_blocks_causal

from .lib import bar_atr, minute, vwap_series


# ---------------------------------------------------------------- 1. the app's order-block retest
def ob_retest(bars, ctx=None, stop_atr=0.5):
    """First retest of each wick-zone block (the live setup): limit at the zone's near edge."""
    n, active, out = len(bars), [], []
    for blk in find_blocks_causal(bars):
        top, bot = blk["wickTop"], blk["wickBot"]
        if not top > bot:
            continue
        if any(a["bull"] == blk["bull"] and a["deadAt"] > blk["born"] and bot <= a["top"] and top >= a["bot"]
               and a["born"] <= blk["born"] for a in active):
            continue
        rec = {**blk, "top": top, "bot": bot, "deadAt": n}
        active.append(rec)
        touches, in_prev = 0, False
        for j in range(blk["born"] + 1, n):
            if touches >= 2:
                break
            c = bars[j]
            if not (c[3] <= top if blk["bull"] else c[2] >= bot):
                in_prev = False
                continue
            if in_prev:
                continue
            in_prev = True
            touches += 1
            if touches > 1:
                if (c[4] < bot) if blk["bull"] else (c[4] > top):
                    rec["deadAt"] = j
                    break
                continue
            atr = _tavg(bars, j, ATR_LB, _rng) or blk["atrAtBirth"]
            bull = blk["bull"]
            entry = min(top, c[1]) if bull else max(bot, c[1])
            stop = bot - stop_atr * atr if bull else top + stop_atr * atr
            vw = vwap_series(bars[:j])[-1] if j else None
            out.append({"j": j, "bull": bull, "entry": entry, "stop": stop, "market_entry": False,
                        "min": minute(c[0]), "withVwap": None if vw is None else
                        (bars[j - 1][4] > vw if bull else bars[j - 1][4] < vw)})
            if (c[4] < bot) if bull else (c[4] > top):
                rec["deadAt"] = j
                break
    return out


# ---------------------------------------------------------------- 2. opening-range breakout
def orb(bars, ctx, or_bars=2, stop_mode="range", stop_atr_frac=0.1, last_entry_min=11 * 60,
        direction="candle"):
    """Break of the first `or_bars` 3-minute bars' range (6 min by default).

    direction: "candle" = only the side the opening range closed toward (up candle -> long break),
               "both" = whichever side breaks first.
    stop: "range" = other side of the opening range; "atr" = stop_atr_frac x daily ATR from entry.
    Entry is a stop order at the range edge (market fill, slippage applies).
    """
    if not ctx or len(bars) <= or_bars:
        return []
    rh = max(x[2] for x in bars[:or_bars])
    rl = min(x[3] for x in bars[:or_bars])
    o, c = bars[0][1], bars[or_bars - 1][4]
    if direction == "candle":
        if c == o:
            return []
        sides = [c > o]
    else:
        sides = [True, False]
    for j in range(or_bars, len(bars)):
        if minute(bars[j][0]) > last_entry_min:
            return []
        x = bars[j]
        for bull in sides:
            lvl = rh if bull else rl
            if (x[2] >= lvl) if bull else (x[3] <= lvl):
                entry = max(lvl, x[1]) if bull else min(lvl, x[1])   # gap through the level fills at open
                if stop_mode == "range":
                    stop = rl if bull else rh
                else:
                    stop = entry - stop_atr_frac * ctx["atr"] if bull else entry + stop_atr_frac * ctx["atr"]
                return [{"j": j, "bull": bull, "entry": entry, "stop": stop, "market_entry": True,
                         "min": minute(x[0]), "rangePct": (rh - rl) / o * 100}]
    return []


# ---------------------------------------------------------------- 3. VWAP trend pullback
def vwap_pullback(bars, ctx, start_min=10 * 60 + 15, last_entry_min=14 * 60, min_move_atr=0.5,
                  stop_atr=1.0, hold_bars=10):
    """A stock trending all morning (held above VWAP for `hold_bars` bars, up >= min_move_atr x daily
    ATR from the prior close) that pulls back to VWAP: buy the first touch (limit at VWAP).
    Mirror for shorts. Stop `stop_atr` 3-minute ATRs beyond VWAP."""
    if not ctx:
        return []
    vw = vwap_series(bars)
    out = []
    for bull in (True, False):
        d = 1 if bull else -1
        for j in range(hold_bars + 1, len(bars)):
            m = minute(bars[j][0])
            if m < start_min:
                continue
            if m > last_entry_min:
                break
            prev = range(j - hold_bars, j)
            if not all((bars[i][3] - vw[i]) * d > 0 if bull else (vw[i] - bars[i][2]) > 0 for i in prev):
                continue
            move = (bars[j - 1][4] - ctx["pc"]) * d
            if move < min_move_atr * ctx["atr"]:
                continue
            x, level = bars[j], vw[j - 1]
            touched = x[3] <= level if bull else x[2] >= level
            if not touched:
                continue
            entry = min(level, x[1]) if bull else max(level, x[1])
            a = bar_atr(bars, j)
            out.append({"j": j, "bull": bull, "entry": entry, "stop": entry - d * stop_atr * a,
                        "market_entry": False, "min": m, "moveAtr": move / ctx["atr"]})
            break   # first pullback per side per day
    return out


# ---------------------------------------------------------------- 4. gap plays
def gap(bars, ctx, min_gap_pct=1.0, mode="go", or_bars=5, last_entry_min=11 * 60):
    """Open gapped >= min_gap_pct vs prior close.
    go:   trade the gap's direction on a break of the first `or_bars` bars' range (15 min).
    fade: trade back toward the prior close on a break of that range against the gap.
    Stop: the other side of the range."""
    if not ctx or len(bars) <= or_bars:
        return []
    g = (bars[0][1] - ctx["pc"]) / ctx["pc"] * 100
    if abs(g) < min_gap_pct:
        return []
    up = g > 0
    bull = up if mode == "go" else not up
    rh = max(x[2] for x in bars[:or_bars])
    rl = min(x[3] for x in bars[:or_bars])
    for j in range(or_bars, len(bars)):
        x = bars[j]
        if minute(x[0]) > last_entry_min:
            return []
        lvl = rh if bull else rl
        if (x[2] >= lvl) if bull else (x[3] <= lvl):
            entry = max(lvl, x[1]) if bull else min(lvl, x[1])
            return [{"j": j, "bull": bull, "entry": entry, "stop": rl if bull else rh, "market_entry": True,
                     "min": minute(x[0]), "gapPct": g}]
    return []


# ---------------------------------------------------------------- 5. prior-day high / low break
def pdhl_break(bars, ctx, start_min=9 * 60 + 30, last_entry_min=13 * 60, stop_atr_frac=0.15):
    """First break of the prior day's high (long) or low (short) after start_min, opening inside
    the prior range. Stop stop_atr_frac x daily ATR from entry."""
    if not ctx:
        return []
    if not (ctx["pl"] < bars[0][1] < ctx["ph"]):
        return []
    for j in range(1, len(bars)):
        x = bars[j]
        m = minute(x[0])
        if m > last_entry_min:
            return []
        for bull, lvl in ((True, ctx["ph"]), (False, ctx["pl"])):
            if (x[2] >= lvl) if bull else (x[3] <= lvl):
                if m < start_min:
                    return []      # broke too early: skip the day
                entry = max(lvl, x[1]) if bull else min(lvl, x[1])
                a = stop_atr_frac * ctx["atr"]
                return [{"j": j, "bull": bull, "entry": entry, "stop": entry - a if bull else entry + a,
                         "market_entry": True, "min": m}]
    return []


# ---------------------------------------------------------------- 6. cross-sectional momentum (relative strength)
def rs_momentum(bars, ctx, at_min=10 * 60 + 15, stop_atr_frac=0.25):
    """At `at_min`, a long and a short candidate for every stock, entered at that bar's close
    (market fill). Ranking is done across stocks afterwards (top_k_per_day on "score"):
    score = move since prior close in daily ATRs, signed for the side, so the strongest stocks
    are the long picks and the weakest the short picks. Stop stop_atr_frac x daily ATR."""
    if not ctx or not ctx["atr"]:
        return []
    for j in range(len(bars)):
        if minute(bars[j][0]) >= at_min:
            break
    else:
        return []
    px = bars[j][4]
    move = (px - ctx["pc"]) / ctx["atr"]
    vw = vwap_series(bars[:j + 1])[-1]
    a = stop_atr_frac * ctx["atr"]
    out = []
    for bull in (True, False):
        d = 1 if bull else -1
        # enter at the next bar's open (we only know the signal once bar j has closed)
        if j + 1 >= len(bars):
            return []
        e = bars[j + 1][1]
        out.append({"j": j + 1, "bull": bull, "entry": e, "stop": e - d * a, "market_entry": True,
                    "min": minute(bars[j + 1][0]), "score": move * d,
                    "aboveVwap": (px - vw) * d > 0, "fromOpen": (px - bars[0][1]) / ctx["atr"] * d})
    return out


# ---------------------------------------------------------------- close-confirmed breakouts (no intrabar guesswork)
def _confirmed(bars, j, bull, lvl):
    """A 3-minute bar j closed beyond lvl: enter at bar j+1's open. Returns (entry bar, entry price)."""
    if j + 1 >= len(bars):
        return None
    return j + 1, bars[j + 1][1]


def orb_close(bars, ctx, or_bars=2, stop_mode="range", stop_atr_frac=0.25, last_entry_min=11 * 60):
    """Opening-range breakout, both sides, confirmed by a 3-minute close beyond the range.
    stop: "range" = other side of the range, "atr" = stop_atr_frac x daily ATR from the fill."""
    if not ctx or len(bars) <= or_bars + 1:
        return []
    rh = max(x[2] for x in bars[:or_bars])
    rl = min(x[3] for x in bars[:or_bars])
    for j in range(or_bars, len(bars) - 1):
        x = bars[j]
        if minute(x[0]) >= last_entry_min:
            return []
        for bull, lvl in ((True, rh), (False, rl)):
            if (x[4] > lvl) if bull else (x[4] < lvl):
                k, e = _confirmed(bars, j, bull, lvl)
                d = 1 if bull else -1
                stop = (rl if bull else rh) if stop_mode == "range" else e - d * stop_atr_frac * ctx["atr"]
                if (e - stop) * d <= 0:
                    return []
                return [{"j": k, "bull": bull, "entry": e, "stop": stop, "market_entry": True,
                         "min": minute(bars[k][0]), "rangeAtr": (rh - rl) / ctx["atr"],
                         "orUp": bars[or_bars - 1][4] > bars[0][1]}]
    return []


def pdhl_close(bars, ctx, start_min=9 * 60 + 30, last_entry_min=13 * 60, stop_atr_frac=0.25, mode="go"):
    """Prior-day high/low, confirmed by a 3-minute close beyond it (opening inside yesterday's range).
    go: trade the break. fade: trade back into the range when a bar closes back inside after a break."""
    if not ctx or not (ctx["pl"] < bars[0][1] < ctx["ph"]):
        return []
    broke = None
    for j in range(1, len(bars) - 1):
        x = bars[j]
        m = minute(x[0])
        if m >= last_entry_min:
            return []
        if broke is None:
            for bull, lvl in ((True, ctx["ph"]), (False, ctx["pl"])):
                if (x[4] > lvl) if bull else (x[4] < lvl):
                    if m < start_min:
                        return []
                    broke = bull
                    if mode == "go":
                        k, e = _confirmed(bars, j, bull, lvl)
                        a = stop_atr_frac * ctx["atr"]
                        return [{"j": k, "bull": bull, "entry": e, "stop": e - a if bull else e + a,
                                 "market_entry": True, "min": minute(bars[k][0])}]
                    break
        elif mode == "fade":
            lvl = ctx["ph"] if broke else ctx["pl"]
            if (x[4] < lvl) if broke else (x[4] > lvl):       # closed back inside
                bull = not broke
                k, e = _confirmed(bars, j, bull, lvl)
                ext = max(b[2] for b in bars[:j + 1]) if broke else min(b[3] for b in bars[:j + 1])
                stop = ext + (0.05 * ctx["atr"]) * (1 if broke else -1)   # beyond the day's extreme
                d = 1 if bull else -1
                if (e - stop) * d <= 0:
                    return []
                return [{"j": k, "bull": bull, "entry": e, "stop": stop, "market_entry": True,
                         "min": minute(bars[k][0])}]
    return []
