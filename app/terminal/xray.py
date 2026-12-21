"""Morning Market X-Ray: the state of the F&O market on one screen.

Built from what the terminal already holds (every stock's quote, flow, order blocks, OI and
session 1-minute candles, plus Nifty / Bank Nifty), so it costs no extra Upstox calls. Meant for
~09:30, but works at any time: everything is "as of" the last poll.
"""
from __future__ import annotations

import time
from statistics import median

from . import engine as E

OR_MIN = 15  # opening range: the first 15 minutes


def _open_range(bars):
    first = [b for b in bars if E.ist_minute(b[0]) < E.OPEN_MIN + OR_MIN]
    if not first:
        return None, None
    return max(b[2] for b in first), min(b[3] for b in first)


def _index(name, label, q, bars):
    if not q:
        return {"name": name, "label": label}
    out = {"name": name, "label": label, "ltp": q.get("ltp"), "prev": q.get("prev"), "chgPct": q.get("chg_pct")}
    if bars:
        op, hi, lo = bars[0][1], max(b[2] for b in bars), min(b[3] for b in bars)
        orh, orl = _open_range(bars)
        prev = q.get("prev") or 0
        out.update(open=op, high=hi, low=lo, orh=orh, orl=orl,
                   gapPct=round((op - prev) / prev * 100, 2) if prev else None,
                   fromOpenPct=round((q["ltp"] - op) / op * 100, 2) if op else None,
                   path=[[b[0], round(b[4], 2)] for b in E.aggregate(bars, 5)])
        ltp = q["ltp"]
        out["orState"] = ("forming" if time.time() < bars[0][0] + OR_MIN * 60 else
                          "above range" if orh and ltp > orh else "below range" if orl and ltp < orl else "inside range")
    return out


def build(svc) -> dict:
    p = svc.provider
    with svc.lock:
        rows = list(svc.all_ranked)
        sectors_raw = list(svc.sectors)
    with p.lock:
        min1 = {s: [b for b in bars if E.OPEN_MIN <= E.ist_minute(b[0]) < E.CLOSE_MIN]
                for s, bars in p.min1.items()}
        idx = dict(getattr(p, "idx_quotes", {}) or {})
    now = time.time()
    n = len(rows)
    if not n:
        return {"ready": False}

    chg = [r.get("chgPct") or 0 for r in rows]
    adv = sum(1 for c in chg if c > 0)
    dec = sum(1 for c in chg if c < 0)
    above_vwap = sum(1 for r in rows if r.get("vwap") and r.get("ltp") and r["ltp"] > r["vwap"])
    sides = {s: sum(1 for r in rows if r.get("side") == s) for s in ("BULL", "BEAR", "FLAT")}

    indices = [_index("NIFTY", "Nifty 50", idx.get("NIFTY"), min1.get("NIFTY")),
               _index("BANKNIFTY", "Bank Nifty", idx.get("BANKNIFTY"), min1.get("BANKNIFTY"))]

    # breadth through the day: share of stocks above their previous close, every 5 minutes
    prev = {r["symbol"]: r.get("prev") for r in rows}
    slots: dict[int, list[int]] = {}
    for r in rows:
        pc = prev.get(r["symbol"])
        if not pc:
            continue
        for b in E.aggregate(min1.get(r["symbol"]) or [], 5):
            up_dn = slots.setdefault(b[0], [0, 0])
            if b[4] > pc:
                up_dn[0] += 1
            elif b[4] < pc:
                up_dn[1] += 1
    breadth_path = [[t, a, d] for t, (a, d) in sorted(slots.items()) if a + d >= n * 0.5]

    # market tone, in words
    ad = (adv - dec) / n
    nifty = indices[0].get("chgPct") or 0
    if ad > 0.4:
        tone, tcls = "Strong buying", "up"
    elif ad > 0.15:
        tone, tcls = "Broad buying", "up"
    elif ad < -0.4:
        tone, tcls = "Strong selling", "dn"
    elif ad < -0.15:
        tone, tcls = "Broad selling", "dn"
    else:
        tone, tcls = "Mixed / range-bound", "flat"
    vw_share = round(100 * above_vwap / n)
    tone_text = (f"{adv} of {n} F&O stocks are up and {dec} down; {vw_share}% trade above VWAP. "
                 f"Nifty {'+' if nifty >= 0 else ''}{nifty:.2f}%. "
                 f"Order flow: {sides['BULL']} bullish, {sides['BEAR']} bearish, {sides['FLAT']} mixed.")
    if indices[0].get("orState") in ("above range", "below range"):
        tone_text += f" Nifty is {indices[0]['orState']} of its first 15 minutes."

    # sectors
    secs = sorted(({"sector": s["sector"], "chg": s["avgChgPct"], "n": s["count"], "bull": s["bullCount"],
                    "bear": s["bearCount"], "flowCr": s["flowCr"]} for s in sectors_raw), key=lambda x: -x["chg"])
    adv_by = {}
    for r in rows:
        a = adv_by.setdefault(r.get("sector") or "Other", [0, 0])
        a[0] += (r.get("chgPct") or 0) > 0
        a[1] += 1
    for s in secs:
        s["adv"], s["total"] = adv_by.get(s["sector"], [0, 0])

    # gaps, opening-range breaks
    gaps, orb = [], []
    for r in rows:
        bars = min1.get(r["symbol"]) or []
        pc, ltp = r.get("prev"), r.get("ltp")
        if not bars or not pc or not ltp:
            continue
        op = bars[0][1]
        g = (op - pc) / pc * 100
        if abs(g) >= 1:
            if g > 0:
                st = "filled" if ltp <= pc else "holding" if ltp >= op else "fading"
            else:
                st = "filled" if ltp >= pc else "holding" if ltp <= op else "fading"
            gaps.append({"symbol": r["symbol"], "sector": r.get("sector"), "gapPct": round(g, 2),
                         "chgPct": r.get("chgPct"), "state": st, "side": r.get("side")})
        orh, orl = _open_range(bars)
        if orh and now >= bars[0][0] + OR_MIN * 60:
            if ltp > orh and r.get("side") == "BULL":
                orb.append({"symbol": r["symbol"], "dir": "up", "level": orh, "beyondPct": round((ltp - orh) / orh * 100, 2),
                            "chgPct": r.get("chgPct"), "agree": r.get("agree"), "of": r.get("totalChecks")})
            elif ltp < orl and r.get("side") == "BEAR":
                orb.append({"symbol": r["symbol"], "dir": "down", "level": orl, "beyondPct": round((orl - ltp) / orl * 100, 2),
                            "chgPct": r.get("chgPct"), "agree": r.get("agree"), "of": r.get("totalChecks")})
    gaps.sort(key=lambda g: -abs(g["gapPct"]))
    orb.sort(key=lambda o: -o["beyondPct"])

    # OI build-up
    mix: dict[str, int] = {}
    for r in rows:
        if r.get("doi") is not None and r.get("buildup"):
            mix[r["buildup"]] = mix.get(r["buildup"], 0) + 1

    def oi_top(kind):
        lst = [r for r in rows if r.get("buildup") == kind and r.get("doi") is not None]
        lst.sort(key=lambda r: -abs(r["doi"]))
        return [{"symbol": r["symbol"], "oiChgPct": r["doi"], "chgPct": r.get("chgPct")} for r in lst[:5]]

    # alert-grade setups (the terminal's IN_ZONE / APPROACHING rules)
    min_agree = svc.config.get("minAgree", 4)
    prox = svc.config.get("obProximityPct", 0.5)
    setups = []
    for r in rows:
        ob = r.get("primaryOB")
        if not ob or (r.get("agree") or 0) < min_agree or r.get("side") not in ("BULL", "BEAR"):
            continue
        in_zone = ob.get("status") == "IN_ZONE"
        near = ob.get("status") in ("UNTESTED", "RETESTED_HELD") and ob.get("distPct") is not None and 0 < ob["distPct"] <= prox
        if not (in_zone or near):
            continue
        caution = [x for x in ob.get("qualityNotes") or [] if x in ("after 14:30", "against VWAP")]
        setups.append({"symbol": r["symbol"], "side": r["side"], "status": ob["status"], "distPct": ob.get("distPct"),
                       "zone": [ob.get("bot"), ob.get("top")], "quality": ob.get("quality"),
                       "notes": ob.get("qualityNotes") or [], "agree": r.get("agree"), "of": r.get("totalChecks"),
                       "chgPct": r.get("chgPct"), "clean": (ob.get("quality") or 0) >= 75 and not caution})
    setups.sort(key=lambda s: (s["status"] != "IN_ZONE", not s["clean"], -(s["quality"] or 0)))

    movers = sorted(rows, key=lambda r: -(r.get("chgPct") or 0))
    mv = lambda r: {"symbol": r["symbol"], "chgPct": r.get("chgPct"), "ltp": r.get("ltp"), "sector": r.get("sector")}  # noqa: E731
    turnover = sorted((r for r in rows if r.get("tv")), key=lambda r: -r["tv"])[:6]

    return {
        "ready": True, "asOf": svc.last_poll_at, "session": E.session_day(now), "marketOpen": E.market_open(now),
        "tone": {"label": tone, "cls": tcls, "text": tone_text},
        "indices": indices,
        "breadth": {"n": n, "adv": adv, "dec": dec, "unch": n - adv - dec, "aboveVwap": above_vwap,
                    "sides": sides, "medianChg": round(median(chg), 2), "path": breadth_path},
        "sectors": secs,
        "gaps": {"up": [g for g in gaps if g["gapPct"] > 0][:6], "down": [g for g in gaps if g["gapPct"] < 0][:6],
                 "count": len(gaps)},
        "orb": {"up": [o for o in orb if o["dir"] == "up"][:6], "down": [o for o in orb if o["dir"] == "down"][:6]},
        "oi": {"mix": mix, "long": oi_top("LONG BUILD-UP"), "short": oi_top("SHORT BUILD-UP")},
        "setups": setups[:10], "minAgree": min_agree, "proximity": prox,
        "movers": {"up": [mv(r) for r in movers[:5]], "down": [mv(r) for r in movers[::-1][:5]]},
        "turnover": [{"symbol": r["symbol"], "tvCr": r["tv"], "chgPct": r.get("chgPct")} for r in turnover],
    }
