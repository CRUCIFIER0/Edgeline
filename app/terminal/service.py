"""Order Block Terminal service: the poll cycle behind the terminal, running on the Upstox feed.

Each poll: the F&O list comes from the broker's futures, prices/book/VWAP from quotes, POC / CVD /
buy % from each stock's own 1-minute tape (or the live aggressor split once reliable),
OI change and build-up from near + next-month futures. Then the same scoring, order-block
location and the funnel snapshot served at /api/ob/live/snapshot.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

from . import engine as E

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent.parent
FNO_META = json.loads((ROOT / "frontend" / "fno-sectors.json").read_text())
SETTINGS = ROOT / "data" / "settings.json"
DEFAULT_CONFIG = {"pollIntervalSec": 60, "topN": 5, "minAgree": 4, "confirmPolls": 2,
                  "obProximityPct": 0.5, "cooldownMinutes": 20, "minPrice": 0, "sectors": [],
                  "watchlist": [], "ignoreSymbols": [], "soundOnInZone": True,
                  "soundOnApproach": True, "openSummaryAlert": True}


class TerminalService:
    def __init__(self, provider, edge=None) -> None:
        self.provider = provider
        self.edge = edge
        self.config = dict(DEFAULT_CONFIG)
        if SETTINGS.exists():
            try:
                self.config.update(json.loads(SETTINGS.read_text()))
            except Exception:
                pass
        self.lock = threading.Lock()
        self.stocks: dict[str, dict] = {}
        self.detail: dict[str, dict] = {}       # symbol -> {candles (3m tuples), candle_min}
        self.flow_by: dict[str, dict] = {}
        self.all_ranked: list[dict] = []
        self.top_bull: list[dict] = []
        self.top_bear: list[dict] = []
        self.sectors: list[dict] = []
        self.last_poll_at = None
        self.next_poll_at = None
        self.poll_count = 0
        self.last_error: str | None = None
        self.oi_live = 0
        self.tape_cache: dict[str, tuple] = {}

    # ---------------------------------------------------------------- loop
    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="ob-terminal").start()

    def ready(self) -> bool:
        return bool(getattr(self.provider, "quotes", None))

    def _loop(self) -> None:
        while not self.ready():
            time.sleep(2)
        while True:
            interval = max(15, int(self.config.get("pollIntervalSec") or 60))
            try:
                if E.market_open() or self.poll_count == 0 or self.config.get("pollAlways") \
                        or time.time() - (self.last_poll_at or 0) / 1000 > 300:
                    self.run_poll()
            except Exception as e:
                log.exception("ob terminal poll failed")
                self.last_error = str(e)
            self.next_poll_at = int((time.time() + interval) * 1000)
            time.sleep(interval)

    # ---------------------------------------------------------------- poll cycle
    def _build_stocks(self) -> list[dict]:
        p = self.provider
        now = time.time()
        with p.lock:
            quotes = dict(p.quotes)
            min1 = {s: [list(b) for b in bars if E.OPEN_MIN <= E.ist_minute(b[0]) < E.CLOSE_MIN]
                    for s, bars in p.min1.items()}
        universe = sorted(s for s in p.fut_keys if s in p.eq_key and s not in ("NIFTY", "BANKNIFTY"))
        out = []
        for sym in universe:
            meta = FNO_META.get(sym, {})
            s = self.stocks.get(sym) or {"symbol": sym}
            s.update(name=meta.get("name") or sym, sector=meta.get("sector") or "Other", listSrc="BROKER")
            q = quotes.get(sym)
            if q and q["ltp"] > 0:          # mergeUpstoxTicks
                s["ltp"] = q["ltp"]
                if q["prev"] > 0:
                    s["prev"] = q["prev"]
                s["chg_pct"] = q["chg_pct"]
                if q["vwap"] and q["vwap"] > 0:
                    s["vwap"], s["vwap_src"] = q["vwap"], "LIVE_QUOTE"
                elif s.get("vwap_src") != "LIVE_QUOTE":
                    s["vwap"] = None
                ag = p.aggr.get(sym)
                if ag and ag["reliable"]:
                    s["buy_pct"], s["buy_pct_src"], s["aggr_coverage_pct"] = ag["buyPct"], "UPSTOX_AGGR", ag["coveragePct"]
                if q["book_buy_pct"] is not None:
                    s["book_buy_pct"] = q["book_buy_pct"]
                if q["imb"] is not None:
                    s["imb"] = q["imb"]
                if q["tbq"] > 0 or q["tsq"] > 0:
                    s["depth"] = {"tbq": q["tbq"], "tsq": q["tsq"]}
                if q["volume"] > 0:
                    s["volume"] = q["volume"]
                if q["ltt"]:
                    s["ltt"] = max(s.get("ltt") or 0, q["ltt"])
                if q["lastTradeDate"]:
                    s["quoteDate"] = q["lastTradeDate"]
            if not s.get("ltp"):
                continue
            bars = min1.get(sym) or []
            # applyTapeFlow: POC / CVD / buy % from the stock's own 1-minute tape
            if len(bars) >= 5:
                key = (len(bars), bars[-1][4], bars[-1][5])
                hit = self.tape_cache.get(sym)
                if not hit or hit[0] != key:
                    v = E.tape_flow_stats(bars)
                    hit = (key, v)
                    self.tape_cache[sym] = hit
                v = hit[1]
                if v:
                    s["poc"], s["cvd"] = v["poc"], v["cvd"]
                    if not (s.get("vwap") or 0) > 0 and v["vwap"]:
                        s["vwap"] = v["vwap"]
                    if not (s.get("volume") or 0) >= v["volume"]:
                        s["volume"] = v["volume"]
                    if s.get("buy_pct_src") != "UPSTOX_AGGR" and v["buyPct"] is not None:
                        s["buy_pct"], s["buy_pct_src"] = v["buyPct"], "UPSTOX_TAPE"
                    s["flow_src"] = "UPSTOX_TAPE"
            # 3-minute candles for order blocks, lanes and ATR
            c3 = E.aggregate(bars, 3)
            if len(c3) >= 2:
                self.detail[sym] = {"candles": c3, "candle_min": 3, "m5": E.aggregate(bars, 5)}
            out.append(s)

        # applyLiveOi
        day = E.session_day(now)
        n = 0
        for s in out:
            keys = p.fut_keys.get(s["symbol"]) or []
            live = None
            if keys and all(k in p.fut_live for k in keys):
                live = sum(p.fut_live[k] for k in keys)
            v = E.stock_oi(keys, p.fut_series, live, day, s.get("chg_pct"))
            if v:
                s.update(doi=v["oiChgPct"], buildup=v["buildup"], fut_oi=v["oi"], fut_prev_oi=v["prevOi"],
                         fut_oi_kind=v["src"], oi_src="UPSTOX_FUT")
                n += 1
            else:
                s.update(doi=None, buildup=None, fut_oi=None, fut_prev_oi=None, oi_src=None)
        self.oi_live = n
        # applyBrokerTurnover
        for s in out:
            px = s["vwap"] if (s.get("vwap") or 0) > 0 else s.get("ltp")
            if (s.get("volume") or 0) > 0 and px and px > 0:
                s["tv"] = round(s["volume"] * px / 1e7)
        return out

    def run_poll(self) -> dict:
        stocks = self._build_stocks()
        if not stocks:
            return {"ok": False}
        vol_pct = {}
        for sym, d in self.detail.items():
            v = E.trailing_range_pct(d["candles"], 14)
            if v:
                vol_pct[sym] = v
        ranked = E.score_and_rank_universe(stocks, {**self.config, "volPctBySymbol": vol_pct})
        ob_cache: dict[str, dict] = {}
        all_ranked = [self._enrich(x["stock"], x["flow"], ob_cache) for x in ranked["rankedStocks"]]
        with self.lock:
            self.stocks = {s["symbol"]: s for s in stocks}
            self.flow_by = ranked["bySymbol"]
            self.sectors = ranked["sectors"]
            self.all_ranked = all_ranked
            by = {c["symbol"]: c for c in all_ranked}
            self.top_bull = [by[x["stock"]["symbol"]] for x in ranked["topBull"]]
            self.top_bear = [by[x["stock"]["symbol"]] for x in ranked["topBear"]]
            self.last_poll_at = int(time.time() * 1000)
            self.poll_count += 1
            self.last_error = None
        n = 0
        if self.edge:
            try:
                n = self.edge.on_poll(self)
            except Exception:
                log.exception("alerts / outcomes failed")
        log.info("ob terminal: %d stocks ranked, %d with live OI, %d alerts", len(stocks), self.oi_live, n)
        return {"ok": True, "alertsTriggered": n}

    def _enrich(self, stock: dict, flow: dict, cache: dict) -> dict:
        d = self.detail.get(stock["symbol"]) or {}
        ob = cache.get(stock["symbol"]) or E.locate_actionable_ob(stock, d.get("candles") or [],
                                                                    d.get("candle_min") or 3, flow)
        cache[stock["symbol"]] = ob
        chg, cvd = stock.get("chg_pct") or 0, stock.get("cvd") or 0
        inferred = stock.get("buildup") or ("LONG BUILD-UP" if chg >= 0 and cvd >= 0 else
                                            "SHORT COVERING" if chg >= 0 else
                                            "SHORT BUILD-UP" if cvd < 0 else "LONG UNWINDING")
        return {
            "symbol": stock["symbol"], "name": stock.get("name"), "sector": stock.get("sector") or "Other",
            "ltp": stock.get("ltp"), "prev": stock.get("prev"), "chgPct": stock.get("chg_pct"),
            "vwap": stock.get("vwap"), "poc": stock.get("poc"), "val": stock.get("val"), "vah": stock.get("vah"),
            "buyPct": stock.get("buy_pct"), "buyPctSource": stock.get("buy_pct_src"),
            "bookBuyPct": stock.get("book_buy_pct"), "cvd": stock.get("cvd"), "tv": stock.get("tv"),
            "buildup": str(inferred).upper(), "doi": stock.get("doi"), "futOi": stock.get("fut_oi"),
            "futPrevOi": stock.get("fut_prev_oi"), "futOiKind": stock.get("fut_oi_kind"),
            "oiSrc": stock.get("oi_src"), "lastTradeAt": stock.get("ltt"), "imb": flow["imb"],
            "rupeeFlowCr": round(flow["rupeeFlowCr"], 2), "side": flow["side"], "agree": flow["agree"],
            "totalChecks": flow["n"], "score": flow["score"], "strengthScore": flow["strengthScore"],
            "rank": flow["rank"], "chgRank": flow["chgRank"], "tag": flow["tag"], "checks": flow["checks"],
            "primaryOB": ob["primaryOB"], "bestBullOB": ob["bestBullOB"], "bestBearOB": ob["bestBearOB"],
            "keyLevels": ob["keyLevels"], "levels": [], "profile": None,
            "referencePlan": ob["referencePlan"], "allOBs": ob["allOBs"], "summaryOB": None,
        }

    # ---------------------------------------------------------------- funnel snapshot
    def snapshot(self, sector="ALL", side="ALL", sort="MAX_GAINS") -> dict:
        with self.lock:
            all_ = list(self.all_ranked)
        sec_stats: dict[str, dict] = {}
        for c in all_:
            sec = str(c.get("sector") or "OTHER").upper()
            st = sec_stats.setdefault(sec, {"sec": sec, "sumChg": 0.0, "adv": 0, "n": 0})
            chg = c.get("chgPct") or 0
            st["sumChg"] += chg
            if chg > 0 or (chg == 0 and c.get("side") != "BEAR"):
                st["adv"] += 1
            st["n"] += 1
        all_sectors = sorted(({"sec": s["sec"], "chg": round(s["sumChg"] / max(1, s["n"]), 2),
                               "adv": s["adv"], "n": s["n"]} for s in sec_stats.values()),
                             key=lambda x: -x["chg"])
        norm = str(sector or "ALL").strip().upper()
        filt = [c for c in all_ if str(c.get("sector") or "OTHER").upper() == norm] if norm != "ALL" else all_
        bulls, bears = [], []
        for c in filt:
            chg = c.get("chgPct") or 0
            (bulls if chg > 0 or (chg == 0 and c.get("side") != "BEAR") else bears).append(c)
        counts = {"all": len(filt), "bull": len(bulls), "bear": len(bears), "universeTotal": len(all_)}
        bulls = E.sort_candidates(bulls, True, sort)
        bears = E.sort_candidates(bears, False, sort)
        max_bull = min(20, max(3, len(bulls))) if norm != "ALL" else 20
        max_bear = min(20, max(3, len(bears))) if norm != "ALL" else 20

        now = time.time()
        sday = E.session_day(now)
        open_now = E.market_open(now)
        p = self.provider

        def fmt(c, idx, total, is_bull):
            ltp = float(c.get("ltp") or 100)
            chg = float(c.get("chgPct") or 0)
            if is_bull and chg <= 0:
                chg = 0.08
            if not is_bull and chg >= 0:
                chg = -0.08
            prev = float(c.get("prev") or ltp / (1 + chg / 100))
            frac = idx / (total - 1) if total > 1 else 0
            pp = round(0.999 - frac * 0.495, 4) if is_bull else round(0.001 + frac * 0.495, 4)
            w = round(max(0.55, min(4.2, 0.7 + abs(float(c.get("rupeeFlowCr") or 1)) / 22)), 3)
            is_top = idx < (min(20, max_bull) if is_bull else min(20, max_bear))
            dm = E.directional_flow_metrics(c, is_bull)
            ob = (c.get("bestBullOB") or c.get("primaryOB")) if is_bull else (c.get("bestBearOB") or c.get("primaryOB"))
            item = {
                "s": c["symbol"], "n": c.get("name") or c["symbol"], "et": None, "isin": None,
                "sec": str(c.get("sector") or "OTHER").upper(), "g": "bull" if is_bull else "bear",
                "c": round(chg, 2), "cp": round(ltp - prev, 2), "p": pp, "o": round(prev, 2),
                "l": round(ltp, 2), "top": is_top, "fo": True, "w": w,
                "bu": c.get("buildup") or ("LONG BUILD-UP" if is_bull else "SHORT BUILD-UP"),
                "flowSide": c.get("side") or ("BULL" if is_bull else "BEAR"),
                "flowAgree": dm["agreeInDir"], "flowTotal": dm["total"],
                "flowCr": float(c.get("rupeeFlowCr") or 0), "strengthScore": dm["strengthInDir"],
                "setupScore": E.compute_setup_score(c, is_bull),
                "obStr": float((ob or {}).get("str") or 1.5),
            }
            d = self.detail.get(c["symbol"]) or {}
            lane = E.compact_intraday_path(d.get("candles") or [], c.get("prev") or prev, 3, sday)
            if lane:
                item["q"] = lane
            num = lambda v: None if v is None or not E.is_num(float(v)) else float(v)  # noqa: E731
            item["f"] = {"vw": num(c.get("vwap")), "poc": num(c.get("poc")), "bp": num(c.get("buyPct")),
                         "oi": num(c.get("doi")), "oiN": num(c.get("futOi")), "oiP": num(c.get("futPrevOi")),
                         "oiK": c.get("futOiKind"), "imb": num(c.get("imb")), "cvd": num(c.get("cvd")),
                         "la": E.trade_age_sec(c.get("lastTradeAt"), now * 1000, open_now)}
            m5 = d.get("m5") or []
            if is_top and len(m5) >= 2:
                qd = (self.stocks.get(c["symbol"]) or {}).get("quoteDate") or ""
                x = E.build_order_block_real_data(m5, is_bull, ltp, prev, qd)
                if x:
                    item["x"] = x
                    ag = p.aggr.profile(c["symbol"], 48)
                    if ag:
                        item["x"]["a"] = ag
            return item

        bull_items = [fmt(c, i, len(bulls), True) for i, c in enumerate(bulls)]
        bear_items = [fmt(c, i, len(bears), False) for i, c in enumerate(bears)]
        out = bull_items + bear_items
        active = {s["sec"] for s in out}
        act_secs = [s for s in all_sectors if s["sec"] in active]
        ist = datetime.now(E.IST)
        el = min(375, max(3, round(ist.hour * 60 + ist.minute + ist.second / 60 - (9 * 60 + 15)))) \
            if open_now else 375
        return {
            "meta": {
                "generated_at_ist": datetime.utcnow().isoformat() + "Z", "quietSec": E.QUIET_SEC,
                "universe": {"total_stocks": len(out), "priced": len(out), "bullish": len(bull_items),
                             "bearish": len(bear_items), "mosaic_cells": sum(1 for s in out if s["top"]),
                             "real_charts": sum(1 for s in out if "x" in s), "source": "BROKER",
                             "note": f"All {len(all_)} F&O stocks from Upstox."},
                "status": "live", "clock": ist.strftime("%H:%M:%S"), "el": el, "open": "09:15",
                "close": "15:30",
                "filter": {"sector": norm, "side": str(side or "ALL").upper(), "sort": sort},
                "counts": counts, "allSectors": all_sectors, "flowAsof": None, "flowSource": "UPSTOX_TAPE",
                "oiLive": self.oi_live, "realLanes": sum(1 for s in out if "q" in s),
                "session": sday, "sessionLive": E.session_live(now),
            },
            "sectors": act_secs or all_sectors,
            "stocks": out,
        }

    # ---------------------------------------------------------------- public state
    def broker_status(self) -> dict:
        p = self.provider
        ws = p.ws_healthy()
        return {"provider": "upstox", "connected": self.ready(), "wsConnected": ws,
                "mode": "ws" if ws else "rest",
                "lastTickAt": int(p.last_tick_at * 1000) if p.last_tick_at else None,
                "wsTickAt": int(p.ws_tick_at * 1000) if p.ws_tick_at else None,
                "wsActiveStocks": sum(1 for t in list(p.ws_tick_by.values()) if time.time() - t <= 60),
                "wsSilentReconnects": p.ws_reconnects, "wsError": p.ws_error,
                "tokenExpired": bool(p.last_error and "rejected" in p.last_error),
                "hasToken": bool(p.token), "lastError": p.last_error}

    def live_state(self) -> dict:
        """What the terminal's live stream reads (live-feed.js): poll time and broker status."""
        b = self.broker_status()
        return {"lastPollAt": self.last_poll_at, "nextPollAt": self.next_poll_at, "broker": b, "upstox": b,
                "market": {"open": E.market_open()}}

    def public_state(self) -> dict:
        with self.lock:
            return {
                "sourceMode": "UPSTOX_LIVE", "authStatus": "BROKER_ONLY", "hasCredentials": False,
                "marketProvider": "upstox", "broker": self.broker_status(), "upstox": self.broker_status(),
                "zerodhaMcp": {"connected": False}, "lastError": self.last_error,
                "universeSource": "BROKER", "universeNote": None,
                "lastPollAt": self.last_poll_at, "nextPollAt": self.next_poll_at, "pollCount": self.poll_count,
                "market": {"open": E.market_open()}, "alertsPaused": None if E.market_open() else "MARKET_CLOSED",
                "orderflowMeta": None, "topBull": self.top_bull, "topBear": self.top_bear,
                "universe": self.all_ranked, "sectors": self.sectors,
                "alerts": self.edge.store.list_alerts(50) if self.edge else [], "config": self.config,
            }

    def update_config(self, partial: dict) -> dict:
        clean = {}

        def num(k, lo, hi):
            if k in partial:
                try:
                    v = float(partial[k])
                except (TypeError, ValueError):
                    raise ValueError(f"{k} must be a number")
                clean[k] = max(lo, min(hi, v))
        num("topN", 1, 15); num("pollIntervalSec", 15, 300); num("minAgree", 1, 5)
        num("confirmPolls", 1, 5); num("obProximityPct", 0.05, 5); num("cooldownMinutes", 1, 240)
        num("minPrice", 0, float("inf"))
        for k in ("pollAlways", "soundOnInZone", "soundOnApproach"):
            if k in partial:
                clean[k] = bool(partial[k])
        if isinstance(partial.get("sectors"), list):
            clean["sectors"] = [str(x).strip() for x in partial["sectors"] if str(x).strip()]
        for k in ("watchlist", "ignoreSymbols"):
            if isinstance(partial.get(k), list):
                clean[k] = [str(x).strip().upper() for x in partial[k] if str(x).strip()]
        self.config.update(clean)
        SETTINGS.parent.mkdir(exist_ok=True)
        SETTINGS.write_text(json.dumps(self.config, indent=2))
        return self.config


# ---------------------------------------------------------------- stock chart page
def _trend_verdicts() -> dict:
    """Latest verdict of each order-block rule from the 90-day backtest (data/ob-rule-trend.json)."""
    try:
        t = json.loads((ROOT / "data" / "ob-rule-trend.json").read_text())
    except Exception:
        return {}
    out = {r["id"]: {"label": r["label"], "verdict": r["verdict"],
                     "met": r["all"]["met"], "broken": r["all"]["broken"]} for r in t.get("rules", [])}
    trades = [w for w in t.get("overall", []) if w.get("n")]
    n = sum(w["n"] for w in trades)
    out["_overall"] = {"trades": n, "from": t.get("from"), "to": t.get("to"),
                       "winPct": round(sum(w["winPct"] * w["n"] for w in trades) / n, 1) if n else None,
                       "netR": round(sum(w["netR"] * w["n"] for w in trades) / n, 3) if n else None}
    return out


def stock_detail(svc: "TerminalService", sym: str) -> dict | None:
    """Everything the chart page needs for one stock: the session's 1-minute candles, every
    order block found on its 3-minute candles, the actionable one with its reference plan,
    the five flow checks, OI, and the 90-day rule verdicts behind the suggestion."""
    sym = sym.upper()
    with svc.lock:
        c = next((x for x in svc.all_ranked if x["symbol"] == sym), None)
        raw = dict(svc.stocks.get(sym) or {})
    if not c:
        return None
    p = svc.provider
    with p.lock:
        m1 = [list(b) for b in p.min1.get(sym, []) if E.OPEN_MIN <= E.ist_minute(b[0]) < E.CLOSE_MIN]
    d = svc.detail.get(sym) or {}
    c3 = d.get("candles") or []
    # every block on the session, each side, not just the four the terminal keeps
    flow = svc.flow_by.get(sym) or {}
    obs_all = E.locate_actionable_ob(raw, c3, 3, flow)
    blocks = []
    for ob in E.detect_order_blocks(E.closed_candles(c3, 3, time.time()), max_blocks=8):
        enriched = next((o for o in obs_all["allOBs"] if o["t"] == ob["t"] and o["bull"] == ob["bull"]), None)
        blocks.append(enriched or {**ob, "status": "MITIGATED" if ob["invalidated"] else
                                   ("RETESTED_HELD" if ob["mit"] else "UNTESTED"),
                                   "distPct": E.ob_distance(raw.get("ltp"), ob), "quality": None, "qualityNotes": []})
    for b in blocks:
        b["endT"] = c3[min(len(c3) - 1, b["breakIdx"])][0] if b.get("breakIdx") is not None and c3 else b["t"]
    is_bull = (c.get("chgPct") or 0) > 0 or ((c.get("chgPct") or 0) == 0 and c.get("side") != "BEAR")
    m5 = d.get("m5") or []
    card = E.build_order_block_real_data(m5, is_bull, raw.get("ltp"), raw.get("prev"), raw.get("quoteDate") or "") \
        if len(m5) >= 2 else None
    return {
        "symbol": sym, "name": c.get("name"), "sector": c.get("sector"),
        "ltp": raw.get("ltp"), "prev": raw.get("prev"), "chgPct": c.get("chgPct"),
        "vwap": raw.get("vwap"), "poc": raw.get("poc"), "volume": raw.get("volume"),
        "buyPct": c.get("buyPct"), "buyPctSource": c.get("buyPctSource"), "cvdCr": c.get("rupeeFlowCr"),
        "imb": c.get("imb"), "side": c.get("side"), "agree": c.get("agree"), "totalChecks": c.get("totalChecks"),
        "strength": c.get("strengthScore"), "tag": c.get("tag"), "checks": c.get("checks"),
        "setupScore": E.compute_setup_score(c, True if c.get("side") == "BULL" else False if c.get("side") == "BEAR" else is_bull),
        "buildup": c.get("buildup"), "oiChgPct": c.get("doi"), "futOi": c.get("futOi"), "oiKind": c.get("futOiKind"),
        "primaryOB": c.get("primaryOB"), "bestBullOB": c.get("bestBullOB"), "bestBearOB": c.get("bestBearOB"),
        "plan": c.get("referencePlan"), "blocks": blocks, "card": card,
        "candles1m": m1, "session": E.session_day(), "marketOpen": E.market_open(),
        "lastPollAt": svc.last_poll_at, "rules": _trend_verdicts(),
        "obRules": E.OB_RULES,
    }
