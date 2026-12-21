"""The terminal's analytics engine (adapted from MIT-licensed code; see THIRD_PARTY_NOTICES.md).

Parts, by the JavaScript module each was adapted from:
  flow.js               -> evaluate_confluence, score_and_rank_universe, trailing_range_pct
  orderblocks.js        -> detect_order_blocks, locate_actionable_ob, score_ob_quality
  orderblock-ranking.js -> build_order_block_real_data, directional_flow_metrics,
                           compute_setup_score, compare_candidates
  intraday-path.js      -> compact_intraday_path
  tape-flow.js          -> tape_flow_stats
  oi-buildup.js         -> daily_oi_series, stock_oi, buildup_of
  aggressor.js          -> AggressorTracker
  feed-health.js        -> trade_age_sec, QUIET_SEC
Candles are tuples [t_sec, o, h, l, c, v].
"""
from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from functools import cmp_to_key

IST = timezone(timedelta(hours=5, minutes=30))
QUIET_SEC = 120
OPEN_MIN = 9 * 60 + 15
CLOSE_MIN = 15 * 60 + 30


def is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def r2(x: float) -> float:
    return math.floor(float(x) * 100 + 0.5) / 100


def ist_day(sec: float) -> str:
    return datetime.fromtimestamp(sec, IST).strftime("%Y-%m-%d")


def ist_minute(sec: float) -> int:
    d = datetime.fromtimestamp(sec, IST)
    return d.hour * 60 + d.minute


# ---------------------------------------------------------------- flow.js
NEUTRAL_BANDS = {"pricePct": 0.03, "buyPct": 1, "imbPct": 2, "cvdVolFrac": 0.001}
SCALE_FLOORS = {"buyEdge": 5, "imbPct": 10, "vwapAtr": 0.5, "vwapPct": 0.25}


def rupee_flow_cr(s: dict) -> float:
    return ((s.get("cvd") or 0) * (s.get("ltp") or 0)) / 1e7


def depth_imbalance(s: dict):
    if s.get("imb") is not None:
        return float(s["imb"])
    d = s.get("depth") or {}
    tbq, tsq = d.get("tbq") or 0, d.get("tsq") or 0
    if tbq + tsq > 0:
        return (tbq - tsq) / (tbq + tsq) * 100
    return None


def classify_signed(value, band=0):
    if not is_num(value):
        return None
    if abs(value) <= band:
        return 0
    return 1 if value > 0 else -1


def normalize_imb_pct(imb):
    if not is_num(imb):
        return None
    return imb * 100 if abs(imb) <= 1 else imb


def _check(key, label, d):
    state = "BULL" if d > 0 else "BEAR" if d < 0 else "NEUTRAL"
    return {"key": key, "label": label, "state": state, "dir": d, "bull": d > 0, "bear": d < 0}


def evaluate_confluence(s: dict, bands=NEUTRAL_BANDS) -> dict:
    b = {**NEUTRAL_BANDS, **(bands or {})}
    checks = []
    ltp = s.get("ltp")

    def pct_from(level):
        if is_num(ltp) and ltp > 0 and is_num(level) and level > 0:
            return (ltp - level) / level * 100
        return None

    d = classify_signed(pct_from(s.get("vwap")), b["pricePct"])
    if d is not None:
        checks.append(_check("vwap", "LTP > VWAP", d))
    d = classify_signed(pct_from(s.get("poc")), b["pricePct"])
    if d is not None:
        checks.append(_check("poc", "LTP > POC", d))
    bp = s.get("buy_pct")
    d = classify_signed(bp - 50 if is_num(bp) else None, b["buyPct"])
    if d is not None:
        checks.append(_check("buy_pct", "Buy% > 50", d))
    vol = s.get("volume")
    cvd_band = vol * b["cvdVolFrac"] if is_num(vol) and vol > 0 else 0
    d = classify_signed(s.get("cvd"), cvd_band)
    if d is not None:
        checks.append(_check("cvd", "CVD > 0", d))
    imb = depth_imbalance(s)
    d = classify_signed(normalize_imb_pct(imb), b["imbPct"])
    if d is not None:
        checks.append(_check("imb", "Book Imb > 0", d))
    elif s.get("flowScore") is not None or s.get("chg_pct") is not None:
        net = s.get("flowScore") if s.get("flowScore") is not None else s.get("chg_pct")
        d = classify_signed(float(net), 0)
        if d is not None:
            checks.append(_check("flow", "Net Flow > 0", d))

    bull = sum(1 for c in checks if c["dir"] > 0)
    bear = sum(1 for c in checks if c["dir"] < 0)
    n = len(checks)
    score = bull - bear
    side = "BULL" if score > 0 else "BEAR" if score < 0 else "FLAT"
    agree = bull if side == "BULL" else bear if side == "BEAR" else max(bull, bear)
    return {"bull": bull, "bear": bear, "neutral": n - bull - bear, "n": n, "agree": agree,
            "score": score, "side": side, "imb": imb, "checks": checks,
            "rupeeFlowCr": rupee_flow_cr(s)}


def p90_abs(values, floor):
    a = sorted(abs(v) for v in values if is_num(v) and v != 0)
    if not a:
        return floor
    return max(floor, a[min(len(a) - 1, int(len(a) * 0.9))])


def trailing_range_pct(candles, lookback=14):
    if not candles:
        return None
    vals = [(c[2] - c[3]) / c[4] * 100 for c in candles[-lookback:] if c[4] > 0]
    vals = [v for v in vals if v >= 0]
    if not vals:
        return None
    avg = sum(vals) / len(vals)
    return avg if avg > 0 else None


def score_and_rank_universe(stocks: list[dict], options: dict | None = None) -> dict:
    options = options or {}
    if not stocks:
        return {"bySymbol": {}, "rankedStocks": [], "topBull": [], "topBear": [], "sectors": []}
    top_n = options.get("topN", 5)
    min_price = options.get("minPrice", 0) or 0
    sector_filter = {x.lower() for x in options.get("sectors") or []} or None
    watch = {x.upper() for x in options.get("watchlist") or []} or None
    ignore = {x.upper() for x in options.get("ignoreSymbols") or []} or None
    vol_pct = options.get("volPctBySymbol") or {}

    conf = {s["symbol"]: evaluate_confluence(s) for s in stocks}
    p90_flow = p90_abs([rupee_flow_cr(s) for s in stocks], 1e-9)
    p90_buy = p90_abs([s["buy_pct"] - 50 if is_num(s.get("buy_pct")) else None for s in stocks],
                      SCALE_FLOORS["buyEdge"])
    p90_imb = p90_abs([normalize_imb_pct(c["imb"]) for c in conf.values()], SCALE_FLOORS["imbPct"])

    def vwap_dist(s):
        v, l = s.get("vwap"), s.get("ltp")
        return (l - v) / v * 100 if is_num(v) and v > 0 and is_num(l) else None

    def vwap_atr(s):
        d = vwap_dist(s)
        vp = vol_pct.get(s["symbol"])
        return d / vp if d is not None and vp and vp > 0 else None

    p90_vatr = p90_abs([vwap_atr(s) for s in stocks], SCALE_FLOORS["vwapAtr"])
    p90_vpct = p90_abs([vwap_dist(s) for s in stocks if vwap_atr(s) is None], SCALE_FLOORS["vwapPct"])
    clamp01 = lambda v: max(0.0, min(1.0, v))  # noqa: E731

    chg_sorted = [s["symbol"] for s in sorted(stocks, key=lambda s: -(s.get("chg_pct") or 0))]
    chg_rank = {sym: i + 1 for i, sym in enumerate(chg_sorted)}

    items = []
    for s in stocks:
        c = conf[s["symbol"]]
        d = 1 if c["side"] == "BULL" else -1 if c["side"] == "BEAR" else 0
        conf_pts = c["agree"] / c["n"] * 40 if c["n"] > 0 else 0
        bpv = s.get("buy_pct") if is_num(s.get("buy_pct")) else 50
        buy_pts = clamp01((bpv - 50) * d / p90_buy) * 20
        cvd_pts = clamp01(c["rupeeFlowCr"] * d / p90_flow) * 15
        ni = normalize_imb_pct(c["imb"])
        depth_pts = (clamp01(ni * d / p90_imb) if ni is not None else 0.5) * 10
        au = vwap_atr(s)
        vr = clamp01(au * d / p90_vatr) if au is not None else clamp01((vwap_dist(s) or 0) * d / p90_vpct)
        vwap_pts = vr * 15
        strength = (round(conf_pts) if d == 0 else
                    round((conf_pts + buy_pts + cvd_pts + depth_pts + vwap_pts) * 10) / 10)
        items.append({"stock": s, **c, "strengthScore": strength, "chgRank": chg_rank[s["symbol"]]})

    by = {}
    for side in ("BULL", "BEAR"):
        lst = [it for it in items if it["side"] == side]
        lst.sort(key=lambda it: (-abs(it["score"]), -it["strengthScore"], -abs(it["stock"].get("chg_pct") or 0)))
        for i, it in enumerate(lst):
            by[it["stock"]["symbol"]] = _flow_rec(it, side, it["score"], i + 1,
                                                  f"{'BULLISH' if side == 'BULL' else 'BEARISH'} #{i + 1}")
    for it in items:
        if it["stock"]["symbol"] not in by:
            by[it["stock"]["symbol"]] = _flow_rec(it, "FLAT", 0, None, "MIXED FLOW")

    def eligible(s):
        if min_price > 0 and (s.get("ltp") or 0) < min_price:
            return False
        if ignore and s["symbol"].upper() in ignore:
            return False
        if watch and s["symbol"].upper() not in watch:
            return False
        if sector_filter and (s.get("sector") or "Other").lower() not in sector_filter:
            return False
        return True

    el = [s for s in stocks if eligible(s)]
    top_bull = sorted([s for s in el if by[s["symbol"]]["side"] == "BULL"],
                      key=lambda s: (-by[s["symbol"]]["agree"], -by[s["symbol"]]["strengthScore"],
                                     -(s.get("chg_pct") or 0)))[:top_n]
    top_bear = sorted([s for s in el if by[s["symbol"]]["side"] == "BEAR"],
                      key=lambda s: (-by[s["symbol"]]["agree"], -by[s["symbol"]]["strengthScore"],
                                     (s.get("chg_pct") or 0)))[:top_n]

    secs: dict[str, dict] = {}
    for s in stocks:
        sec = s.get("sector") or "Other"
        cur = secs.setdefault(sec, {"sector": sec, "flowCr": 0, "tv": 0, "pw": 0, "count": 0,
                                    "bullCount": 0, "bearCount": 0})
        f = by[s["symbol"]]
        cur["flowCr"] += rupee_flow_cr(s)
        cur["tv"] += s.get("tv") or 0
        cur["pw"] += (s.get("chg_pct") or 0) * (s.get("tv") or 1)
        cur["count"] += 1
        cur["bullCount"] += f["side"] == "BULL"
        cur["bearCount"] += f["side"] == "BEAR"
    sectors = sorted(({"sector": v["sector"], "flowCr": round(v["flowCr"], 2),
                       "avgChgPct": round(v["pw"] / v["tv"], 2) if v["tv"] else 0,
                       "count": v["count"], "bullCount": v["bullCount"], "bearCount": v["bearCount"]}
                      for v in secs.values()), key=lambda x: -x["flowCr"])
    ranked = sorted(({"stock": s, "flow": by[s["symbol"]]} for s in stocks),
                    key=lambda x: (-x["flow"]["score"], -x["flow"]["strengthScore"],
                                   -(x["stock"].get("chg_pct") or 0)))
    return {"bySymbol": by, "rankedStocks": ranked,
            "topBull": [{"stock": s, "flow": by[s["symbol"]]} for s in top_bull],
            "topBear": [{"stock": s, "flow": by[s["symbol"]]} for s in top_bear],
            "sectors": sectors}


def _flow_rec(it, side, score, rank, tag):
    return {"symbol": it["stock"]["symbol"], "side": side, "bull": it["bull"], "bear": it["bear"],
            "n": it["n"], "neutral": it["neutral"], "agree": it["agree"], "score": score,
            "strengthScore": it["strengthScore"], "rupeeFlowCr": it["rupeeFlowCr"], "imb": it["imb"],
            "checks": it["checks"], "rank": rank, "chgRank": it["chgRank"], "tag": tag}


# ---------------------------------------------------------------- orderblocks.js
OB_RULES = {"maxDistPct": 1.5, "maxZoneAtr": 2.5, "idealZoneAtr": (0.5, 1.5), "staleBars": 60,
            "agingBars": 30, "strongImpulse": 5, "extremeImpulse": 8, "stopAtr": 0.5,
            "lateMinuteIST": 14 * 60 + 30, "atrLookback": 14}


def detect_order_blocks(candles: list, max_blocks=4, atr_lookback=14) -> list[dict]:
    c = [x for x in candles if x and is_num(x[2]) and is_num(x[3])]
    if len(c) < 8:
        return []
    prefix = [0.0]
    for x in c:
        prefix.append(prefix[-1] + max(0, x[2] - x[3]))

    def avg_range(l):
        start = max(0, l - atr_lookback)
        cnt = l - start
        a = (prefix[l] - prefix[start]) / cnt if cnt > 0 else 0
        return a if a > 0 else max(1e-6, abs(c[l][4]) * 0.0005)

    cands = []
    for l in range(3, len(c) - 1):
        r = c[l]
        ar = avg_range(l)
        prev = c[max(0, l - 6):l + 1]
        nxt = c[l + 1:l + 4]
        for bull in (True, False):
            if (r[4] >= r[1]) if bull else (r[4] <= r[1]):
                continue
            ext = max(x[4] for x in nxt) if bull else min(x[4] for x in nxt)
            broke = ext > max(x[2] for x in prev) if bull else ext < min(x[3] for x in prev)
            move = ext - r[3] if bull else r[2] - ext
            if not broke or move < 1.8 * ar:
                continue
            bi = l + 1 + next(i for i, x in enumerate(nxt) if x[4] == ext)
            top, bot = r[2], r[3]
            post = c[bi + 1:]
            mit = any((x[3] <= top) if bull else (x[2] >= bot) for x in post)
            inv = any((x[4] < bot) if bull else (x[4] > top) for x in post)
            vol = r[5] + sum(x[5] for x in nxt[:bi - l])
            cands.append({"bull": bull, "side": "BULL" if bull else "BEAR",
                          "action": "BUY" if bull else "SELL", "i": l, "t": r[0],
                          "timeIST": datetime.fromtimestamp(r[0], IST).strftime("%H:%M"),
                          "top": round(top, 2), "bot": round(bot, 2), "mid": round((top + bot) / 2, 2),
                          "vol": vol, "str": round(move / ar, 2), "mit": mit, "invalidated": inv,
                          "breakIdx": bi})
    cands.sort(key=lambda o: (int(o["mit"]), -o["str"]))
    sel = []
    for ob in cands:
        if not any(e["bull"] == ob["bull"] and ob["bot"] <= e["top"] and ob["top"] >= e["bot"] for e in sel) \
                and len(sel) < max_blocks:
            sel.append(ob)
    return sel


def ob_distance(ltp, ob):
    if not ltp or not ob:
        return None
    if ob["bot"] <= ltp <= ob["top"]:
        return 0
    if ltp > ob["top"]:
        return round((ltp - ob["top"]) / ltp * 100, 3)
    return round((ob["bot"] - ltp) / ltp * 100, 3)


def score_ob_quality(ob, atr, age, ltp, vwap, now_sec):
    q, notes = 100, []
    za = (ob["top"] - ob["bot"]) / atr if atr > 0 else None
    if za is not None:
        if za < OB_RULES["idealZoneAtr"][0]:
            q -= 10; notes.append("thin zone")
        elif za >= OB_RULES["idealZoneAtr"][1]:
            q -= 10; notes.append("wide zone")
    if age >= OB_RULES["staleBars"]:
        q -= 25; notes.append("stale")
    elif age >= OB_RULES["agingBars"]:
        q -= 10; notes.append("aging")
    if ob["str"] >= OB_RULES["extremeImpulse"]:
        q -= 35; notes.append("extreme impulse")
    elif ob["str"] >= OB_RULES["strongImpulse"]:
        q -= 20; notes.append("strong impulse")
    if vwap and vwap > 0 and ltp and ltp > 0:
        if not (ltp > vwap if ob["bull"] else ltp < vwap):
            q -= 15; notes.append("against VWAP")
    if now_sec and ist_minute(now_sec) >= OB_RULES["lateMinuteIST"]:
        q -= 15; notes.append("after 14:30")
    return max(0, q), notes, (round(za, 2) if za is not None else None)


def closed_candles(candles, candle_min, now_sec):
    if not candles or not now_sec:
        return list(candles or [])
    closes = candles[-1][0] + (candle_min or 3) * 60
    return candles[:-1] if closes > now_sec else list(candles)


def locate_actionable_ob(stock: dict, candles: list, candle_min: int, flow: dict | None,
                         now_sec: float | None = None) -> dict:
    ltp = stock.get("ltp") or 0
    now_sec = now_sec or time.time()
    cs = closed_candles(candles, candle_min, now_sec)
    all_obs = detect_order_blocks(cs, max_blocks=6)
    vwap = stock.get("vwap") or 0
    tail = cs[-OB_RULES["atrLookback"]:]
    atr = sum(max(0, x[2] - x[3]) for x in tail) / len(tail) if tail else 0
    enriched = []
    for ob in all_obs:
        dist = ob_distance(ltp, ob)
        in_zone = ob["bot"] <= ltp <= ob["top"]
        valid_side = ltp >= ob["bot"] if ob["bull"] else ltp <= ob["top"]
        if in_zone and not ob["invalidated"]:
            st = "IN_ZONE"
        elif not ob["mit"]:
            st = "UNTESTED"
        elif not ob["invalidated"] and valid_side:
            st = "RETESTED_HELD"
        else:
            st = "MITIGATED"
        age = len(cs) - 1 - ob["breakIdx"]
        q, notes, za = score_ob_quality(ob, atr, age, ltp, vwap, now_sec)
        enriched.append({**ob, "distPct": dist, "inZone": in_zone, "onValidSide": valid_side,
                         "status": st, "ageBars": age, "zoneAtr": za, "quality": q, "qualityNotes": notes})

    def best(bull_side):
        v = [o for o in enriched if o["bull"] == bull_side and o["onValidSide"] and not o["invalidated"]
             and o["status"] != "MITIGATED"
             and (o["distPct"] is None or o["distPct"] <= OB_RULES["maxDistPct"])
             and (o["zoneAtr"] is None or o["zoneAtr"] < OB_RULES["maxZoneAtr"])]
        rs = {"IN_ZONE": 0, "UNTESTED": 1}
        v.sort(key=lambda o: (rs.get(o["status"], 2), -o["quality"],
                              o["distPct"] if o["distPct"] is not None else 999))
        return v[0] if v else None

    bb, br = best(True), best(False)
    side = (flow or {}).get("side")
    primary = bb if side == "BULL" else br if side == "BEAR" else (enriched[0] if enriched else None)
    key_levels = {"s1": None, "s2": None, "r1": None, "r2": None, "vah": stock.get("vah"),
                  "val": stock.get("val"), "vwap": stock.get("vwap"), "poc": stock.get("poc")}
    plan = None
    if primary and ltp:
        buy = primary["bull"]
        zw = max(primary["top"] - primary["bot"], ltp * 0.0015)
        pad = atr * OB_RULES["stopAtr"] if atr > 0 else zw * 0.25
        inv = round(primary["bot"] - pad, 2) if buy else round(primary["top"] + pad, 2)
        t1 = (stock.get("vah") or round(primary["top"] + zw * 2, 2)) if buy else \
             (stock.get("val") or round(primary["bot"] - zw * 2, 2))
        t2 = round(primary["top"] + zw * 3.5, 2) if buy else round(primary["bot"] - zw * 3.5, 2)
        fm = lambda x: f"{x:,.2f}"  # noqa: E731
        plan = {"action": "BUY ZONE (Bullish OB)" if buy else "SELL ZONE (Bearish OB)",
                "shortAction": "BUY OB" if buy else "SELL OB",
                "zoneText": f"₹{fm(primary['bot'])}–₹{fm(primary['top'])}",
                "bot": primary["bot"], "top": primary["top"], "mid": primary["mid"],
                "invalidation": inv, "target1": round(t1, 2) if t1 else None,
                "target2": round(t2, 2) if t2 else None, "vwap": key_levels["vwap"], "poc": key_levels["poc"]}
    return {"allOBs": enriched[:4], "primaryOB": primary, "bestBullOB": bb, "bestBearOB": br,
            "keyLevels": key_levels, "referencePlan": plan}


# ---------------------------------------------------------------- orderblock-ranking.js
def build_order_block_real_data(raw: list, is_bull: bool, ltp: float, prev_close: float,
                                quote_date: str = "") -> dict | None:
    """raw: tuples [t, o, h, l, c, v] (5-minute)."""
    if not raw or len(raw) < 2:
        return None
    if quote_date and ist_day(raw[-1][0]) < quote_date:
        return None
    bars = [{"o": float(b[1]), "h": float(b[2]), "l": float(b[3]), "c": float(b[4]), "v": float(b[5] or 0)}
            for b in raw[-75:]]
    n = len(bars)
    last_close = bars[-1]["c"]
    live = float(ltp or last_close)
    prev = float(prev_close or 0)
    if prev > 0 and n >= 60 and abs(last_close - prev) <= max(0.05, prev * 0.0025) and \
            abs(live - last_close) > max(0.5, last_close * 0.008):
        return None
    bars[-1]["c"] = live
    bars[-1]["h"] = max(bars[-1]["h"], live)
    bars[-1]["l"] = min(bars[-1]["l"], live)
    o, h, l, c, v, w, trs = [], [], [], [], [], [], []
    day_h, day_l, cpv, cv = -math.inf, math.inf, 0.0, 0.0
    for i, b in enumerate(bars):
        o.append(r2(b["o"])); h.append(r2(b["h"])); l.append(r2(b["l"])); c.append(r2(b["c"]))
        v.append(round(b["v"]))
        day_h, day_l = max(day_h, b["h"]), min(day_l, b["l"])
        vol = b["v"] if b["v"] > 0 else 1
        cpv += (b["h"] + b["l"] + b["c"]) / 3 * vol
        cv += vol
        w.append(r2(cpv / cv))
        trs.append(b["h"] - b["l"] if i == 0 else max(b["h"] - b["l"], abs(b["h"] - bars[i - 1]["c"]),
                                                       abs(b["l"] - bars[i - 1]["c"])))
    sl = trs[-14:]
    raw_atr = sum(sl) / max(1, len(sl))
    atr = max(0.05, r2(raw_atr if raw_atr > 0 else max((day_h - day_l) / 10, live * 0.003)))

    best, kB = -math.inf, max(0, min(n - 3, int(n * 0.55)))
    for i in range(1, max(1, n - 2) + 1):
        disp = bars[i]["c"] - bars[i]["o"] if is_bull else bars[i]["o"] - bars[i]["c"]
        nd = (bars[i + 1]["c"] - bars[i + 1]["o"] if is_bull else bars[i + 1]["o"] - bars[i + 1]["c"]) \
            if i + 1 < n else 0
        base = bars[i - 1]
        opp = atr * 0.35 if (base["c"] <= base["o"] if is_bull else base["c"] >= base["o"]) else 0
        sc = disp + max(0, nd) * 0.5 + opp + (i / n) * atr * 0.25
        if sc > best:
            best, kB = sc, i - 1
    kB = max(0, min(n - 2, kB))
    ob_lo, ob_hi = bars[kB]["l"], bars[kB]["h"]
    if ob_hi - ob_lo < atr * 0.15:
        mid = (ob_lo + ob_hi) / 2
        ob_lo, ob_hi = mid - atr * 0.15, mid + atr * 0.15

    kub = kO = -1
    early_end = min(kB - 2, int(n * 0.45))
    if early_end >= 2:
        eb = 0
        for i in range(1, early_end + 1):
            d = bars[i]["c"] - bars[i]["o"] if is_bull else bars[i]["o"] - bars[i]["c"]
            if d > eb:
                eb, kub = d, i
        if kub >= 1:
            for j in range(kub - 1, max(0, kub - 6) - 1, -1):
                if (bars[j]["c"] < bars[j]["o"]) if is_bull else (bars[j]["c"] > bars[j]["o"]):
                    kO = j
                    break
    kd, nearest = n - 1, math.inf
    for i in range(kB + 2, n):
        dist = abs(bars[i]["l"] - ob_hi) if is_bull else abs(bars[i]["h"] - ob_lo)
        if dist <= nearest:
            nearest, kd = dist, i
    f = [0, 0, -1, kd]
    if kB + 2 < n:
        if is_bull and bars[kB + 2]["l"] > bars[kB]["h"]:
            f = [r2(bars[kB]["h"]), r2(bars[kB + 2]["l"]), kB + 1, kd]
        elif not is_bull and bars[kB + 2]["h"] < bars[kB]["l"]:
            f = [r2(bars[kB + 2]["h"]), r2(bars[kB]["l"]), kB + 1, kd]
    vwap_end = w[-1] or r2(live)
    zw = ob_hi - ob_lo
    e_lo, e_hi, E = r2(ob_lo), r2(ob_hi), r2((ob_lo + ob_hi) / 2)
    span = max(atr * 3.2, (day_h - day_l) * 0.55, zw * 2.5)
    if is_bull:
        SL = r2(ob_lo - max(atr * 0.4, zw * 0.22))
        R = max(E - SL, atr * 0.5)
        T1 = r2(min(max(live + atr * 0.35, E + R * 1.45), day_h + span * 0.55))
        T2 = r2(min(max(max(day_h + atr * 0.35, E + R * 2.35), T1 + atr * 0.3), max(day_h, live) + span * 0.8))
        op = [r2(T2 - atr * 0.35), r2(T2 + atr * 0.25)]
    else:
        SL = r2(ob_hi + max(atr * 0.4, zw * 0.22))
        R = max(SL - E, atr * 0.5)
        T1 = r2(max(min(live - atr * 0.35, E - R * 1.45), day_l - span * 0.55))
        T2 = r2(max(min(min(day_l - atr * 0.35, E - R * 2.35), T1 - atr * 0.3), min(day_l, live) - span * 0.8))
        op = [r2(T2 - atr * 0.25), r2(T2 + atr * 0.35)]
    pc = prev_close or None
    return {"z": [e_lo, e_hi], "e": [e_lo, e_hi, E], "sl": SL, "t": [T1, T2], "op": op, "a": atr,
            "hl": [r2(max(day_h, pc or day_h)), r2(min(day_l, pc or day_l))], "vw": vwap_end,
            "k": {"iv": 5, "o": o, "h": h, "l": l, "c": c, "v": v, "w": w, "b": kB, "g": kO, "u": kub, "f": f}}


def directional_flow_metrics(c: dict, is_bull: bool) -> dict:
    want = "BULL" if is_bull else "BEAR"
    aligned = not c.get("side") or c.get("side") == want
    checks = c.get("checks") or []
    total = len(checks) or c.get("totalChecks") or 5
    if checks:
        agree = sum(1 for ch in checks if (ch.get("state") == want if ch.get("state")
                                          else (ch.get("bull") if is_bull else not ch.get("bull"))))
    elif c.get("side") == want:
        agree = c.get("agree") or 0
    elif c.get("side") and c.get("side") != "FLAT":
        agree = max(0, total - (c.get("agree") or 0))
    else:
        agree = min(total, c.get("agree") or 0)
    strength = max(0, min(100, c.get("strengthScore") or 0)) if aligned else 0
    return {"aligned": aligned, "agreeInDir": agree, "strengthInDir": strength, "total": total}


def compute_setup_score(c: dict, is_bull: bool) -> float:
    m = directional_flow_metrics(c, is_bull)
    flow_pts = m["strengthInDir"] * 0.6
    mom = min(1, abs(c.get("chgPct") or 0) / 5) * 20
    p = c.get("primaryOB") or {}
    ob = (c.get("bestBullOB") or (p if p.get("bull") else None)) if is_bull else \
        (c.get("bestBearOB") or (p if p and not p.get("bull") else None))
    pts = 0.0
    if ob and not ob.get("invalidated") and ob.get("status") != "MITIGATED":
        d = ob.get("distPct")
        if ob.get("status") == "IN_ZONE" or d == 0:
            pts = 20
        elif ob.get("status") == "RETESTED_HELD":
            pts = 17 if d is not None and d <= 0.5 else 9 if d is not None and d <= 1.5 else 4
        elif d is not None and d <= 0.5:
            pts = 15
        elif d is not None and d <= 1.5:
            pts = 10
        else:
            pts = 5
        if is_num(ob.get("quality")):
            pts *= ob["quality"] / 100
    return round((flow_pts + mom + pts) * 10) / 10


def compare_candidates(a, b, is_bull, sort="MAX_GAINS"):
    d = 1 if is_bull else -1
    ca, cb = abs(a.get("chgPct") or 0), abs(b.get("chgPct") or 0)
    fa, fb = (a.get("rupeeFlowCr") or 0) * d, (b.get("rupeeFlowCr") or 0) * d
    ma, mb = directional_flow_metrics(a, is_bull), directional_flow_metrics(b, is_bull)
    if sort == "SETUP_SCORE":
        keys = [int(mb["aligned"]) - int(ma["aligned"]),
                compute_setup_score(b, is_bull) - compute_setup_score(a, is_bull),
                mb["agreeInDir"] - ma["agreeInDir"], mb["strengthInDir"] - ma["strengthInDir"],
                fb - fa, cb - ca]
    elif sort == "FLOW_SCORE":
        keys = [int(mb["aligned"]) - int(ma["aligned"]), mb["agreeInDir"] - ma["agreeInDir"],
                mb["strengthInDir"] - ma["strengthInDir"], fb - fa, cb - ca]
    else:
        keys = [cb - ca, int(mb["aligned"]) - int(ma["aligned"]),
                mb["strengthInDir"] - ma["strengthInDir"], fb - fa]
    for k in keys:
        if k:
            return -1 if k < 0 else 1
    return 0


def sort_candidates(lst, is_bull, sort):
    return sorted(lst, key=cmp_to_key(lambda a, b: compare_candidates(a, b, is_bull, sort)))


# ---------------------------------------------------------------- intraday-path.js
def compact_intraday_path(candles, prev_close, interval_min=3, day=None):
    if not candles or not prev_close or prev_close <= 0:
        return None
    t = sorted((c for c in candles if is_num(c[0]) and is_num(c[1]) and is_num(c[4]) and c[4] > 0),
               key=lambda c: c[0])
    if not t:
        return None
    session = day or ist_day(t[-1][0])
    today = [c for c in t if ist_day(c[0]) == session and OPEN_MIN <= ist_minute(c[0]) < CLOSE_MIN]
    if not today:
        return None
    bp = lambda p: round((p / prev_close - 1) * 10000)  # noqa: E731
    return {"iv": interval_min, "t0": ist_minute(today[0][0]), "o": bp(today[0][1]),
            "c": [bp(c[4]) for c in today]}


def aggregate(candles_1m, minutes):
    """1-minute tuples -> N-minute tuples aligned to 09:15."""
    out = []
    for c in candles_1m:
        m = ist_minute(c[0]) - OPEN_MIN
        start = c[0] - (m % minutes) * 60
        if out and out[-1][0] == start:
            b = out[-1]
            b[2], b[3], b[4], b[5] = max(b[2], c[2]), min(b[3], c[3]), c[4], b[5] + c[5]
        else:
            out.append([start, c[1], c[2], c[3], c[4], c[5]])
    return out


# ---------------------------------------------------------------- tape-flow.js
def tape_flow_stats(candles, bins=60, min_bars=5):
    bars = [c for c in candles if is_num(c[2]) and is_num(c[3]) and is_num(c[4]) and c[5] > 0]
    if len(bars) < min_bars:
        return None
    lo, hi, volume, pv, up, down, cvd, pc = math.inf, -math.inf, 0, 0.0, 0, 0, 0, None
    for c in bars:
        lo, hi = min(lo, c[3]), max(hi, c[2])
        volume += c[5]
        pv += (c[2] + c[3] + c[4]) / 3 * c[5]
        d = 1 if c[4] > c[1] else -1 if c[4] < c[1] else (0 if pc is None else 1 if c[4] > pc else -1 if c[4] < pc else 0)
        if d > 0:
            up += c[5]
        elif d < 0:
            down += c[5]
        cvd += d * c[5]
        pc = c[4]
    span = hi - lo
    if not span > 0:
        poc = lo
    else:
        vap = [0.0] * bins
        step = span / bins
        for c in bars:
            a, b = (c[3] - lo) / step, (c[2] - lo) / step
            if b - a < 1e-9:
                vap[min(bins - 1, int(a))] += c[5]
                continue
            for k in range(max(0, int(a)), min(bins - 1, int(b)) + 1):
                ov = min(b, k + 1) - max(a, k)
                if ov > 0:
                    vap[k] += c[5] * ov / (b - a)
        best = 0
        for k in range(1, bins):
            if vap[k] > vap[best]:
                best = k
        poc = lo + (best + 0.5) * step
    return {"poc": round(poc, 2), "vwap": round(pv / volume, 2) if volume > 0 else None,
            "cvd": round(cvd), "buyPct": round(up / (up + down) * 100, 2) if up + down > 0 else None,
            "volume": round(volume), "bars": len(bars)}


# ---------------------------------------------------------------- oi-buildup.js
def daily_oi_series(candles):
    return [{"d": ist_day(k["t"]), "oi": float(k["oi"]), "c": k.get("c")} for k in candles
            if k.get("oi") and float(k["oi"]) > 0]


def buildup_of(price_chg, oi_chg):
    if not is_num(price_chg) or not is_num(oi_chg):
        return None
    up = price_chg >= 0
    if oi_chg >= 0:
        return "LONG BUILD-UP" if up else "SHORT BUILD-UP"
    return "SHORT COVERING" if up else "LONG UNWINDING"


def stock_oi(contracts, series_by_key, live_oi, day, price_chg):
    if not contracts:
        return None
    prev = 0.0
    for k in contracts:
        s = series_by_key.get(k)
        if s is None:
            return None
        before = [r["oi"] for r in s if r["d"] < day]
        prev += before[-1] if before else 0
    if not prev > 0:
        return None
    oi = 0.0
    for k in contracts:
        on = next((r["oi"] for r in series_by_key[k] if r["d"] == day), None)
        if on is None:
            oi = None
            break
        oi += on
    src = "CLOSE"
    if oi is None:
        if not (live_oi and live_oi > 0):
            return None
        oi, src = live_oi, "LIVE"
    chg = round((oi - prev) / prev * 100, 2)
    return {"oi": oi, "prevOi": prev, "oiChgPct": chg, "buildup": buildup_of(price_chg, chg), "src": src}


# ---------------------------------------------------------------- aggressor.js
class AggressorTracker:
    def __init__(self, min_samples=20):
        self.min_samples = min_samples
        self.by: dict[str, dict] = {}

    @staticmethod
    def _fresh(day, vtt):
        return {"day": day, "lastVtt": vtt, "lastLtp": None, "lastBid": None, "lastAsk": None, "lastDir": 0,
                "buyVol": 0.0, "sellVol": 0.0, "unVol": 0.0, "samples": 0, "levels": {}, "firstTs": None}

    def update(self, sym, ltp, vtt, bid=None, ask=None, ts_ms=None):
        if not sym or not ltp or ltp <= 0 or vtt is None:
            return
        day = ist_day((ts_ms or time.time() * 1000) / 1000)
        st = self.by.get(sym)
        if not st or st["day"] != day or vtt < st["lastVtt"]:
            st = self._fresh(day, vtt)
            st["lastLtp"], st["lastBid"], st["lastAsk"] = ltp, bid, ask
            self.by[sym] = st
            return
        dv = vtt - st["lastVtt"]
        if dv > 0:
            d = 0
            b, a = st["lastBid"], st["lastAsk"]
            if a and a > 0 and ltp >= a:
                d = 1
            elif b and b > 0 and ltp <= b:
                d = -1
            elif b and a and b > 0 and a > b:
                mid = (b + a) / 2
                d = 1 if ltp > mid else -1 if ltp < mid else 0
            if d == 0 and st["lastLtp"]:
                d = 1 if ltp > st["lastLtp"] else -1 if ltp < st["lastLtp"] else st["lastDir"]
            if d > 0:
                st["buyVol"] += dv
            elif d < 0:
                st["sellVol"] += dv
            else:
                st["unVol"] += dv
            if d:
                st["lastDir"] = d
            st["samples"] += 1
            key = round(ltp * 100)
            cell = st["levels"].setdefault(key, [0.0, 0.0, 0.0])
            cell[0 if d > 0 else 1 if d < 0 else 2] += dv
            if st["firstTs"] is None:
                st["firstTs"] = ts_ms or int(time.time() * 1000)
        st["lastVtt"], st["lastLtp"] = vtt, ltp
        if bid and bid > 0:
            st["lastBid"] = bid
        if ask and ask > 0:
            st["lastAsk"] = ask

    def get(self, sym):
        st = self.by.get(sym)
        if not st:
            return None
        cl = st["buyVol"] + st["sellVol"]
        bp = round(st["buyVol"] / cl * 100, 2) if cl > 0 else None
        return {"buyVol": st["buyVol"], "sellVol": st["sellVol"], "buyPct": bp, "samples": st["samples"],
                "coveragePct": round(cl / st["lastVtt"] * 100, 1) if st["lastVtt"] > 0 else 0,
                "reliable": bp is not None and st["samples"] >= self.min_samples, "day": st["day"]}

    def profile(self, sym, bins=48, now_sec=None):
        st = self.by.get(sym)
        if not st or not st["levels"]:
            return None
        if st["day"] != ist_day(now_sec or time.time()):
            return None
        lo, hi = min(st["levels"]), max(st["levels"])
        n = max(1, int(bins)) if hi > lo else 1
        step = (hi - lo) / n if hi > lo else 0
        b, s, u = [0.0] * n, [0.0] * n, [0.0] * n
        for key, cell in st["levels"].items():
            i = min(n - 1, int((key - lo) / step)) if step > 0 else 0
            b[i] += cell[0]; s[i] += cell[1]; u[i] += cell[2]
        cl = st["buyVol"] + st["sellVol"]
        return {"lo": lo / 100, "hi": hi / 100, "b": b, "s": s, "u": u, "since": st["firstTs"],
                "coveragePct": round(cl / st["lastVtt"] * 100, 1) if st["lastVtt"] > 0 else 0}


# ---------------------------------------------------------------- feed-health.js
def trade_age_sec(last_trade_ms, now_ms, market_open):
    if not market_open or not last_trade_ms or not now_ms:
        return None
    d = datetime.fromtimestamp(now_ms / 1000, IST)
    open_ms = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp() * 1000
    return max(0, round((now_ms - max(last_trade_ms, open_ms)) / 1000))


# ---------------------------------------------------------------- market/hours.js + live-path.js
NSE_HOLIDAYS = {"2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14",
                "2026-05-01", "2026-05-27", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
                "2026-11-10", "2026-11-24", "2026-12-25"}


def is_trading_date(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d")
    return d.weekday() < 5 and day not in NSE_HOLIDAYS


def session_day(sec: float | None = None) -> str:
    """Today once 09:15 has passed on a trading day, else the last trading day before it."""
    sec = sec or time.time()
    day = ist_day(sec)
    if is_trading_date(day) and ist_minute(sec) >= OPEN_MIN:
        return day
    d = datetime.strptime(day, "%Y-%m-%d")
    for _ in range(15):
        d -= timedelta(days=1)
        s = d.strftime("%Y-%m-%d")
        if is_trading_date(s):
            return s
    return d.strftime("%Y-%m-%d")


def session_live(sec: float | None = None) -> bool:
    sec = sec or time.time()
    m = ist_minute(sec)
    return session_day(sec) == ist_day(sec) and OPEN_MIN <= m < CLOSE_MIN


def market_open(sec: float | None = None) -> bool:
    sec = sec or time.time()
    m = ist_minute(sec)
    return is_trading_date(ist_day(sec)) and OPEN_MIN <= m < CLOSE_MIN
