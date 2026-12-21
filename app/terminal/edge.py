"""Alerts, alert outcomes, the edge report and the order-block rule trend.

Alert evaluation on each poll, outcome tracking, the alerts/outcomes tables, the one-day order-block
backtest and the rule trend, driving /app/edge.
"""
from __future__ import annotations

import json
import logging
import math
import random
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import engine as E

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent.parent
DB = ROOT / "data" / "alerts.db"
CACHE3 = ROOT / "data" / "backtest-cache-3m"
TREND = ROOT / "data" / "ob-rule-trend.json"
HORIZONS = [5, 15, 30, 60]
OUT_COLS = ["alert_id", "symbol", "type", "side", "dir", "entry_price", "stop_price", "t1_price", "t2_price",
            "created_at", "session_date", "source_mode", "status", "ret_5m", "ret_15m", "ret_30m", "ret_60m",
            "ret_close", "mfe_pct", "mae_pct", "stop_hit_at", "t1_hit_at", "t2_hit_at", "first_hit",
            "last_price", "last_seen_at", "updated_at"]


def _fp(v):
    return "—" if v is None else f"₹{float(v):,.2f}"


def _fb(v, sell=False):
    if v is None:
        return "—"
    return str(round(100 - v if sell else v))


def _ist_key(ms):
    return E.ist_day(ms / 1000)


def _close_ms(day):
    return datetime.strptime(day + " 15:30", "%Y-%m-%d %H:%M").replace(tzinfo=E.IST).timestamp() * 1000


def _r3(v):
    return round(v * 1000) / 1000 if E.is_num(v) else None


def _dir_ret(d, entry, price):
    if not E.is_num(entry) or entry <= 0 or not E.is_num(price):
        return None
    return _r3((price - entry) / entry * 100 * d)


# ---------------------------------------------------------------- store
class Store:
    def __init__(self):
        DB.parent.mkdir(exist_ok=True)
        self.db = sqlite3.connect(DB, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS alerts (
          id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, type TEXT NOT NULL,
          priority TEXT, side TEXT, action TEXT, title TEXT, message TEXT, ltp REAL, chg_pct REAL,
          agree INTEGER, total_checks INTEGER, strength_score REAL, ob_bot REAL, ob_top REAL,
          ob_dist_pct REAL, ob_str REAL, ob_status TEXT, invalidation REAL, target1 REAL, target2 REAL,
          reviewed INTEGER DEFAULT 0, created_at INTEGER NOT NULL, sector TEXT, source_mode TEXT);
        CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at DESC);
        CREATE TABLE IF NOT EXISTS alert_outcomes (
          alert_id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, type TEXT, side TEXT NOT NULL,
          dir INTEGER NOT NULL, entry_price REAL NOT NULL, stop_price REAL, t1_price REAL, t2_price REAL,
          created_at INTEGER NOT NULL, session_date TEXT NOT NULL, source_mode TEXT,
          status TEXT NOT NULL DEFAULT 'TRACKING', ret_5m REAL, ret_15m REAL, ret_30m REAL, ret_60m REAL,
          ret_close REAL, mfe_pct REAL, mae_pct REAL, stop_hit_at INTEGER, t1_hit_at INTEGER,
          t2_hit_at INTEGER, first_hit TEXT, last_price REAL, last_seen_at INTEGER, updated_at INTEGER NOT NULL);
        """)

    def insert_alert(self, a: dict) -> int:
        with self.lock:
            cur = self.db.execute(
                "INSERT INTO alerts (symbol,type,priority,side,action,title,message,ltp,chg_pct,agree,"
                "total_checks,strength_score,ob_bot,ob_top,ob_dist_pct,ob_str,ob_status,invalidation,target1,"
                "target2,reviewed,created_at,sector,source_mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
                (a["symbol"], a["type"], a.get("priority") or "NORMAL", a.get("side") or "FLAT", a.get("action"),
                 a["title"], a["message"], a.get("ltp"), a.get("chgPct"), a.get("agree"), a.get("totalChecks"),
                 a.get("strengthScore"), a.get("obBot"), a.get("obTop"), a.get("obDistPct"), a.get("obStr"),
                 a.get("obStatus"), a.get("invalidation"), a.get("target1"), a.get("target2"),
                 a.get("createdAt") or int(time.time() * 1000), a.get("sector"), a.get("sourceMode")))
            self.db.commit()
            return cur.lastrowid

    def last_alert_time(self, sym, typ):
        with self.lock:
            r = self.db.execute("SELECT created_at FROM alerts WHERE symbol=? AND type=? ORDER BY created_at DESC LIMIT 1",
                                (sym, typ)).fetchone()
        return r[0] if r else None

    def list_alerts(self, limit=50):
        with self.lock:
            rows = self.db.execute("SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "reviewed": bool(r["reviewed"])} for r in rows]

    def insert_outcome(self, row):
        with self.lock:
            self.db.execute(f"INSERT OR IGNORE INTO alert_outcomes ({','.join(OUT_COLS)}) VALUES ({','.join('?' * len(OUT_COLS))})",
                            [row.get(c) for c in OUT_COLS])
            self.db.commit()

    def update_outcome(self, row):
        cols = [c for c in OUT_COLS if c != "alert_id"]
        with self.lock:
            self.db.execute(f"UPDATE alert_outcomes SET {','.join(c + '=?' for c in cols)} WHERE alert_id=?",
                            [row.get(c) for c in cols] + [row["alert_id"]])
            self.db.commit()

    def tracking(self):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM alert_outcomes WHERE status='TRACKING' ORDER BY created_at ASC").fetchall()]

    def outcome_rows(self, since_ms):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT o.*, a.agree, a.total_checks, a.strength_score, a.ob_status, a.ob_dist_pct, a.ob_str, "
                "a.chg_pct, a.sector, a.title FROM alert_outcomes o JOIN alerts a ON a.id=o.alert_id "
                "WHERE o.created_at >= ? AND (o.source_mode IS NULL OR o.source_mode NOT LIKE 'DEMO%') "
                "ORDER BY o.created_at DESC", (since_ms,)).fetchall()]


# ---------------------------------------------------------------- signals.js
class SignalEngine:
    def __init__(self, store: Store):
        self.store = store
        self.streak: dict[str, dict] = {}
        self.watched: dict[str, dict] = {}
        self.cooldowns: dict[str, float] = {}

    def cooling(self, sym, typ, minutes, now):
        key = f"{sym}:{typ}"
        ms = (minutes if minutes is not None else 20) * 60000
        if now - self.cooldowns.get(key, 0) < ms:
            return True
        last = self.store.last_alert_time(sym, typ)
        if last and now - last < ms:
            self.cooldowns[key] = last
            return True
        return False

    def fired(self, sym, typ, now):
        self.cooldowns[f"{sym}:{typ}"] = now

    def evaluate(self, candidates, by_symbol, stocks, config, now) -> list[dict]:
        min_agree = config.get("minAgree", 4)
        confirm = config.get("confirmPolls", 2)
        prox = config.get("obProximityPct", 0.5)
        cool = config.get("cooldownMinutes", 20)
        alerts, top = [], set()

        def base(sym, stock, flow, typ, prio, title, msg, ob, plan, action):
            return {"symbol": sym, "type": typ, "priority": prio, "side": flow["side"], "action": action,
                    "title": title, "message": msg, "ltp": stock.get("ltp"), "chgPct": stock.get("chg_pct"),
                    "agree": flow["agree"], "totalChecks": flow["n"], "strengthScore": flow["strengthScore"],
                    "obBot": (ob or {}).get("bot"), "obTop": (ob or {}).get("top"),
                    "obDistPct": (ob or {}).get("distPct"), "obStr": (ob or {}).get("str"),
                    "obStatus": (ob or {}).get("status"),
                    "invalidation": (plan or {}).get("invalidation"), "target1": (plan or {}).get("target1"),
                    "target2": (plan or {}).get("target2"), "createdAt": now,
                    "obQuality": (ob or {}).get("quality"), "obNotes": (ob or {}).get("qualityNotes") or []}

        for stock, flow, ob_info in candidates:
            sym = stock["symbol"]
            top.add(sym)
            prev = self.streak.get(sym)
            cnt = 1
            if prev and prev["side"] == flow["side"] and flow["agree"] >= min_agree:
                cnt = prev["count"] + 1
            elif flow["agree"] < min_agree:
                cnt = 0
            self.streak[sym] = {"side": flow["side"], "count": cnt, "firstSeenAt": (prev or {}).get("firstSeenAt", now)}
            ob = (ob_info or {}).get("primaryOB")
            plan = (ob_info or {}).get("referencePlan")
            verb = "BUY" if flow["side"] == "BULL" else "SELL"
            label = "Bullish OB" if flow["side"] == "BULL" else "Bearish OB"
            caution = [n for n in (ob or {}).get("qualityNotes", []) if n in ("after 14:30", "against VWAP")]
            ctext = f" Caution: {', '.join(caution)} — weaker setups in the backtest." if caution else ""
            chg = float(stock.get("chg_pct") or 0)
            cr = flow["rupeeFlowCr"]
            if flow["agree"] >= min_agree and ob and ob["status"] == "IN_ZONE" and not self.cooling(sym, "IN_ZONE", cool, now):
                t = f"🎯 {sym} — IN {verb} ORDER BLOCK ({flow['agree']}/{flow['n']} {flow['side']})"
                m = (f"{sym} ({_fp(stock.get('ltp'))}, {'+' if chg >= 0 else ''}{chg:.2f}%) is trading INSIDE the {label} "
                     f"{plan['zoneText']} ({ob['str']}× impulse, {ob['timeIST']}). Flow: {flow['agree']}/{flow['n']} {flow['side']} · "
                     f"Buy {_fb(stock.get('buy_pct'))}% · CVD {'+' if cr >= 0 else ''}{cr:.2f} Cr. Ref invalidation: "
                     f"{_fp(plan['invalidation'])}{' · Ref T1: ' + _fp(plan['target1']) if plan.get('target1') else ''}. "
                     f"Review setup manually.{ctext}")
                a = base(sym, stock, flow, "IN_ZONE", "MEDIUM" if caution else "HIGH", t, m, ob, plan, verb)
                a["obDistPct"] = 0
                alerts.append(a)
                self.fired(sym, "IN_ZONE", now)
                self.watched[sym] = {"side": flow["side"], "obZone": (plan or {}).get("zoneText")}
                continue
            if flow["agree"] >= min_agree and ob and ob["status"] in ("UNTESTED", "RETESTED_HELD") and \
                    ob.get("distPct") is not None and 0 < ob["distPct"] <= prox and \
                    not self.cooling(sym, "APPROACHING_OB", cool, now):
                word = "above" if flow["side"] == "BULL" else "below"
                t = f"⚡ {sym} — {ob['distPct']:.2f}% from {verb} OB ({flow['agree']}/{flow['n']} {flow['side']})"
                m = (f"{sym} ({_fp(stock.get('ltp'))}) is {ob['distPct']:.2f}% {word} "
                     f"{'untested' if ob['status'] == 'UNTESTED' else 'active'} {label} {plan['zoneText']} ({ob['str']}×). "
                     f"Strong {flow['side']} flow ({flow['agree']}/{flow['n']}, score {flow['strengthScore']}/100, Buy "
                     f"{_fb(stock.get('buy_pct'))}%). Ref invalidation: {_fp(plan['invalidation'])}"
                     f"{' · Ref T1: ' + _fp(plan['target1']) if plan.get('target1') else ''}. Review for potential "
                     f"{verb.lower()} entry.{ctext}")
                alerts.append(base(sym, stock, flow, "APPROACHING_OB", "NORMAL" if caution else "MEDIUM", t, m, ob, plan, verb))
                self.fired(sym, "APPROACHING_OB", now)
                self.watched[sym] = {"side": flow["side"], "obZone": (plan or {}).get("zoneText")}
            if flow["agree"] >= min_agree and cnt >= confirm and not self.cooling(sym, "NEW_STRONG_FLOW", cool, now):
                if ob:
                    where = "IN ZONE" if ob["distPct"] == 0 else f"{ob['distPct']:.2f}% away"
                    snip = f"{label}: {plan['zoneText']} ({where}, {ob['str']}×)"
                elif plan and plan.get("zoneText"):
                    snip = f"{label}: {plan['zoneText']}"
                else:
                    snip = "No unmitigated OB in current session yet"
                t = f"{'🟢' if flow['side'] == 'BULL' else '🔴'} {sym} — Top {flow['side']} Flow #{flow['rank']} ({flow['agree']}/{flow['n']})"
                m = (f"{sym} ({_fp(stock.get('ltp'))}, {'+' if chg >= 0 else ''}{chg:.2f}%) has held strong {flow['side']} flow "
                     f"({flow['agree']}/{flow['n']} signals, strength {flow['strengthScore']}/100, Buy {_fb(stock.get('buy_pct'))}%, "
                     f"CVD {'+' if cr >= 0 else ''}{cr:.2f} Cr). {snip}.")
                alerts.append(base(sym, stock, flow, "NEW_STRONG_FLOW", "NORMAL", t, m, ob, plan, verb))
                self.fired(sym, "NEW_STRONG_FLOW", now)
                self.watched[sym] = {"side": flow["side"], "obZone": (plan or {}).get("zoneText")}

        for sym in list(self.streak):
            if sym not in top:
                f = by_symbol.get(sym)
                st = self.streak[sym]
                if not f or f["side"] != st["side"] or f["agree"] < min_agree:
                    del self.streak[sym]

        for sym, w in list(self.watched.items()):
            f, stock = by_symbol.get(sym), stocks.get(sym)
            if not f or not stock:
                continue
            flipped = (w["side"] == "BULL" and f["side"] == "BEAR" or w["side"] == "BEAR" and f["side"] == "BULL") \
                and f["agree"] >= min_agree
            if flipped and not self.cooling(sym, "FLOW_FLIP", cool, now):
                t = f"⚠️ {sym} — Flow Flipped {w['side']} → {f['side']} ({f['agree']}/{f['n']})"
                m = (f"{sym} ({_fp(stock.get('ltp'))}) flipped from {w['side']} to {f['side']} ({f['agree']}/{f['n']} signals, "
                     f"Buy {_fb(stock.get('buy_pct'))}%). Earlier {'BUY' if w['side'] == 'BULL' else 'SELL'} setup"
                     f"{' at ' + w['obZone'] if w.get('obZone') else ''} is invalidated.")
                a = base(sym, stock, f, "FLOW_FLIP", "HIGH", t, m, None, None, "REVIEW / INVALIDATED")
                a["obStatus"] = "FLIPPED"
                alerts.append(a)
                self.fired(sym, "FLOW_FLIP", now)
                self.watched[sym] = {"side": f["side"], "obZone": None}
        return alerts


# ---------------------------------------------------------------- outcomes.js
def outcome_seed(alert_id, a, source_mode):
    side = a.get("side")
    if side not in ("BULL", "BEAR"):
        return None
    entry = a.get("ltp")
    if not E.is_num(entry) or entry <= 0:
        return None
    d = 1 if side == "BULL" else -1
    created = a.get("createdAt") or int(time.time() * 1000)
    tgt = lambda v: v if E.is_num(v) and v > 0 and (v - entry) * d > 0 else None  # noqa: E731
    stp = lambda v: v if E.is_num(v) and v > 0 and (entry - v) * d > 0 else None  # noqa: E731
    return {"alert_id": alert_id, "symbol": a["symbol"], "type": a["type"], "side": side, "dir": d,
            "entry_price": entry, "stop_price": stp(a.get("invalidation")), "t1_price": tgt(a.get("target1")),
            "t2_price": tgt(a.get("target2")), "created_at": created, "session_date": _ist_key(created),
            "source_mode": source_mode, "status": "TRACKING", "ret_5m": None, "ret_15m": None, "ret_30m": None,
            "ret_60m": None, "ret_close": None, "mfe_pct": 0, "mae_pct": 0, "stop_hit_at": None, "t1_hit_at": None,
            "t2_hit_at": None, "first_hit": None, "last_price": entry, "last_seen_at": created, "updated_at": created}


def advance_outcome(row, candles, candle_min, ltp, now, late_tol):
    if row["status"] != "TRACKING":
        return row
    o = dict(row)
    cms = max(1, candle_min or 3) * 60000
    d = o["dir"] or (1 if o["side"] == "BULL" else -1)
    entry, t0 = o["entry_price"], o["created_at"]
    close = _close_ms(o["session_date"])
    live_ok = E.is_num(ltp) and ltp > 0 and now <= close and _ist_key(now) == o["session_date"]
    day = sorted((c for c in candles or [] if _ist_key(c[0] * 1000) == o["session_date"]), key=lambda c: c[0])
    post = [c for c in day if c[0] * 1000 >= t0]
    samples = [(c[0] * 1000, c[2], c[3]) for c in post]
    if live_ok:
        samples.append((now, ltp, ltp))
    for at, hi, lo in samples:
        fav = _dir_ret(1, entry, hi) if d > 0 else _dir_ret(-1, entry, lo)
        adv = -_dir_ret(1, entry, lo) if d > 0 else -_dir_ret(-1, entry, hi)
        if E.is_num(fav) and fav > (o["mfe_pct"] or 0):
            o["mfe_pct"] = fav
        if E.is_num(adv) and adv > (o["mae_pct"] or 0):
            o["mae_pct"] = adv
        reached = lambda lv: hi >= lv if d > 0 else lo <= lv  # noqa: E731
        stopped = lambda lv: lo <= lv if d > 0 else hi >= lv  # noqa: E731
        earlier = lambda cur: at if cur is None or at < cur else cur  # noqa: E731
        if E.is_num(o["stop_price"]) and stopped(o["stop_price"]):
            o["stop_hit_at"] = earlier(o["stop_hit_at"])
        if E.is_num(o["t1_price"]) and reached(o["t1_price"]):
            o["t1_hit_at"] = earlier(o["t1_hit_at"])
        if E.is_num(o["t2_price"]) and reached(o["t2_price"]):
            o["t2_hit_at"] = earlier(o["t2_hit_at"])
    sh, th = o["stop_hit_at"], o["t1_hit_at"]
    o["first_hit"] = "STOP" if E.is_num(sh) and (not E.is_num(th) or sh <= th) else "T1" if E.is_num(th) else None
    for h in HORIZONS:
        k = f"ret_{h}m"
        if o.get(k) is not None:
            continue
        target = t0 + h * 60000
        if target > close or now < target:
            continue
        price = None
        if live_ok and now - target <= late_tol:
            price = ltp
        else:
            closed = [c for c in post if c[0] * 1000 + cms <= target]
            if closed:
                price = closed[-1][4]
        if E.is_num(price):
            o[k] = _dir_ret(d, entry, price)
    if live_ok:
        o["last_price"], o["last_seen_at"] = ltp, now
    if now >= close:
        cp = None
        if day and day[-1][0] * 1000 + cms >= close - 2 * cms:
            cp = day[-1][4]
        elif E.is_num(o["last_seen_at"]) and o["last_seen_at"] >= close - 15 * 60000:
            cp = o["last_price"]
        o["ret_close"] = _dir_ret(d, entry, cp) if E.is_num(cp) else None
        o["status"] = "DONE" if o["ret_close"] is not None else "INCOMPLETE"
    o["mfe_pct"], o["mae_pct"], o["updated_at"] = _r3(o["mfe_pct"]), _r3(o["mae_pct"]), now
    return o


def _avg(v):
    v = [x for x in v if E.is_num(x)]
    return _r3(sum(v) / len(v)) if v else None


def _median(v):
    v = sorted(x for x in v if E.is_num(x))
    if not v:
        return None
    m = len(v) // 2
    return _r3(v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2)


def summarize(rows):
    closed = [r for r in rows if E.is_num(r.get("ret_close"))]
    lv = [r for r in rows if E.is_num(r.get("stop_price")) and E.is_num(r.get("t1_price")) and r["status"] != "TRACKING"]
    pct = lambda a, b: round(a / b * 1000) / 10 if b > 0 else None  # noqa: E731
    w = sum(1 for r in closed if r["ret_close"] > 0)
    l = sum(1 for r in closed if r["ret_close"] < 0)
    flat = len(closed) - w - l
    return {"n": len(rows), "nClosed": len(closed), "winRatePct": pct(w, w + l), "nFlat": flat,
            "flatPct": pct(flat, len(closed)), "avgRet15": _avg([r.get("ret_15m") for r in rows]),
            "avgRet60": _avg([r.get("ret_60m") for r in rows]), "avgRetClose": _avg([r["ret_close"] for r in closed]),
            "medianRetClose": _median([r["ret_close"] for r in closed]), "avgMfe": _avg([r.get("mfe_pct") for r in rows]),
            "avgMae": _avg([r.get("mae_pct") for r in rows]), "nWithLevels": len(lv),
            "t1FirstPct": pct(sum(1 for r in lv if r.get("first_hit") == "T1"), len(lv)),
            "stopFirstPct": pct(sum(1 for r in lv if r.get("first_hit") == "STOP"), len(lv)),
            "t2HitPct": pct(sum(1 for r in lv if E.is_num(r.get("t2_hit_at"))), len(lv))}


def _time_bucket(ms):
    m = E.ist_minute(ms / 1000)
    if m < 600:
        return "1 · Open 09:15–10:00"
    if m < 690:
        return "2 · Morning 10:00–11:30"
    if m < 810:
        return "3 · Midday 11:30–13:30"
    return "4 · Late 13:30–15:30"


def _strength_bucket(v):
    if not E.is_num(v):
        return "n/a"
    return "1 · <50" if v < 50 else "2 · 50–65" if v < 65 else "3 · 65–80" if v < 80 else "4 · 80+"


def _group(rows, fn):
    g: dict[str, list] = {}
    for r in rows:
        k = fn(r)
        g.setdefault(str(k if k is not None else "n/a"), []).append(r)
    return sorted(({"key": k, **summarize(v)} for k, v in g.items()), key=lambda x: x["key"])


def edge_report(rows, min_sample=20):
    valid = [r for r in rows if r.get("status")]
    usable = [r for r in valid if E.market_open(r["created_at"] / 1000)]
    by_sector = sorted(_group(usable, lambda r: r.get("sector") or "n/a"), key=lambda x: -x["n"])
    return {"minSample": min_sample, "excludedOutOfSession": len(valid) - len(usable), "overall": summarize(usable),
            "byAgree": _group(usable, lambda r: f"{r['agree']}/{r.get('total_checks') or '?'}" if E.is_num(r.get("agree")) else "n/a"),
            "byObStatus": _group(usable, lambda r: r.get("ob_status") or "none"),
            "byType": _group(usable, lambda r: r.get("type")), "bySide": _group(usable, lambda r: r.get("side")),
            "byStrength": _group(usable, lambda r: _strength_bucket(r.get("strength_score"))),
            "byTimeOfDay": _group(usable, lambda r: _time_bucket(r["created_at"])), "bySector": by_sector,
            "counts": {"tracking": sum(1 for r in usable if r["status"] == "TRACKING"),
                       "done": sum(1 for r in usable if r["status"] == "DONE"),
                       "incomplete": sum(1 for r in usable if r["status"] == "INCOMPLETE")}}


# ---------------------------------------------------------------- ob-backtest.js (live setup only)
ATR_LB = 14
HORIZON_BARS = 10


def _tavg(day, end, n, pick):
    start = max(0, end - n)
    if end <= start:
        return 0
    return sum(pick(day[i]) for i in range(start, end)) / (end - start)


def _rng(c):
    return max(0, c[2] - c[3])


def find_blocks_causal(day):
    out, n = [], len(day)
    for l in range(3, n - 1):
        r = day[l]
        ar = _tavg(day, l, ATR_LB, _rng) or max(1e-6, abs(r[4]) * 0.0005)
        prev = day[max(0, l - 6):l + 1]
        phi, plo = max(c[2] for c in prev), min(c[3] for c in prev)
        for bull in (True, False):
            if (r[4] >= r[1]) if bull else (r[4] <= r[1]):
                continue
            born, ext = -1, (-math.inf if bull else math.inf)
            for k in range(l + 1, min(l + 3, n - 1) + 1):
                ext = max(ext, day[k][4]) if bull else min(ext, day[k][4])
                broke = ext > phi if bull else ext < plo
                move = ext - r[3] if bull else r[2] - ext
                if broke and move >= 1.8 * ar:
                    born = k
                    break
            if born < 0:
                continue
            move = ext - r[3] if bull else r[2] - ext
            out.append({"side": "BULL" if bull else "BEAR", "bull": bull, "i": l, "born": born,
                        "wickTop": r[2], "wickBot": r[3], "str": move / ar, "atrAtBirth": ar})
    return out


def _simulate(day, j, bull, entry, stop):
    R = abs(entry - stop)
    d = 1 if bull else -1
    n = len(day)
    fh = {1: None, 1.5: None, 2: None}
    stopped = False
    for b in range(j, n):
        c = day[b]
        fav = d * (c[4] - entry) if b == j else (c[2] - entry if bull else entry - c[3])
        hit = c[3] <= stop if bull else c[2] >= stop
        if not stopped:
            if b > j:
                for t in fh:
                    if fh[t] is None and not hit and fav >= t * R:
                        fh[t] = "T"
            if hit:
                stopped = True
                for t in fh:
                    if fh[t] is None:
                        fh[t] = "S"
    eod = -1 if stopped else d * (day[-1][4] - entry) / R
    for t in fh:
        if fh[t] is None:
            fh[t] = "N"
    return {"firstHit": fh, "exp": {t: (t if fh[t] == "T" else -1 if fh[t] == "S" else eod) for t in fh}}


def _vwap_before(day, j):
    pv = v = 0.0
    for c in day[:j]:
        pv += (c[2] + c[3] + c[4]) / 3 * c[5]
        v += c[5]
    return pv / v if v > 0 else None


def backtest_day(day, symbol, date):
    """First retest of each wick-zone block with a 0.5 x ATR stop (the live setup the trend uses)."""
    if len(day) < 20:
        return []
    events, active, n = [], [], len(day)
    for blk in find_blocks_causal(day):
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
            c = day[j]
            if not (c[3] <= top if blk["bull"] else c[2] >= bot):
                in_prev = False
                continue
            if in_prev:
                continue
            in_prev = True
            touches += 1
            if touches > 1:  # later touches only matter for when the block dies
                if (c[4] < bot) if blk["bull"] else (c[4] > top):
                    rec["deadAt"] = j
                    break
                continue
            atr = _tavg(day, j, ATR_LB, _rng) or blk["atrAtBirth"]
            entry = min(top, c[1]) if blk["bull"] else max(bot, c[1])
            vw = _vwap_before(day, j)
            pc = day[j - 1][4]
            stop = bot - 0.5 * atr if blk["bull"] else top + 0.5 * atr
            if (entry > stop) if blk["bull"] else (entry < stop):
                sim = _simulate(day, j, blk["bull"], entry, stop)
                events.append({"symbol": symbol, "date": date, "side": blk["side"], "minuteOfDay": 555 + j * 3,
                               "barsSinceBirth": j - blk["born"], "zoneAtr": (top - bot) / atr, "str": blk["str"],
                               "withVwap": None if vw is None else (pc > vw if blk["bull"] else pc < vw),
                               "riskPct": abs(entry - stop) / entry * 100, **sim})
            if (c[4] < bot) if blk["bull"] else (c[4] > top):
                rec["deadAt"] = j
                break
    return events


# ---------------------------------------------------------------- rule-trend.js
TARGET, RECENT_WEEKS, MIN_N = 1.5, 4, 30
OBR = E.OB_RULES
RULES = [
    ("zoneIdeal", f"Zone {OBR['idealZoneAtr'][0]}–{OBR['idealZoneAtr'][1]} ATR wide",
     lambda e: OBR["idealZoneAtr"][0] <= e["zoneAtr"] < OBR["idealZoneAtr"][1]),
    ("zoneMax", f"Zone under {OBR['maxZoneAtr']} ATR (hard filter)", lambda e: e["zoneAtr"] < OBR["maxZoneAtr"]),
    ("fresh", f"Retest within {OBR['staleBars']} bars of the block", lambda e: e["barsSinceBirth"] < OBR["staleBars"]),
    ("impulse", f"Impulse under {OBR['strongImpulse']}× range", lambda e: e["str"] < OBR["strongImpulse"]),
    ("vwap", "Trade with VWAP", lambda e: None if e["withVwap"] is None else bool(e["withVwap"])),
    ("early", "Retest before 14:30", lambda e: e["minuteOfDay"] < OBR["lateMinuteIST"]),
]


def week_of(date):
    d = datetime.strptime(date, "%Y-%m-%d")
    return (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")


def _stats(evs, cost):
    n = len(evs)
    if not n:
        return {"n": 0, "winPct": None, "expR": None, "netR": None, "sdR": None}
    win = sum(1 for e in evs if e["firstHit"][TARGET] == "T")
    exp = sum(e["exp"][TARGET] for e in evs)
    rs = [e["exp"][TARGET] - cost / e["riskPct"] for e in evs]
    mean = sum(rs) / n
    sd = math.sqrt(max(0, (sum(r * r for r in rs) - n * mean * mean) / (n - 1))) if n > 1 else None
    return {"n": n, "winPct": round(100 * win / n, 1), "expR": round(exp / n, 3), "netR": round(mean, 3),
            "sdR": None if sd is None else round(sd, 3)}


def _gap(s):
    if not (s["met"]["n"] > 1 and s["broken"]["n"] > 1):
        return {"gap": None, "se": None}
    se = math.sqrt(s["met"]["sdR"] ** 2 / s["met"]["n"] + s["broken"]["sdR"] ** 2 / s["broken"]["n"])
    return {"gap": round(s["met"]["netR"] - s["broken"]["netR"], 3), "se": round(se, 3)}


def _verdict(all_, rec):
    if not (rec["met"]["n"] >= MIN_N and rec["broken"]["n"] >= MIN_N):
        return "thin"
    now, whole = _gap(rec), _gap(all_)
    if not (now["se"] and now["se"] > 0):
        return "unclear"
    z = now["gap"] / now["se"]
    if z >= 2:
        return "holding"
    if z <= -2:
        return "fading" if (whole["gap"] or 0) > 0 else "no-edge"
    if z <= -1 and (whole["gap"] or 0) > 0:
        return "weakening"
    return "unclear"


def rule_trend(events, cost=0.05):
    weeks = sorted({week_of(e["date"]) for e in events})
    by_week = {w: [] for w in weeks}
    for e in events:
        by_week[week_of(e["date"])].append(e)
    rec_w = set(weeks[-RECENT_WEEKS:])
    recent = [e for e in events if week_of(e["date"]) in rec_w]

    def split(evs, fn):
        met, broken = [], []
        for e in evs:
            m = fn(e)
            if m is True:
                met.append(e)
            elif m is False:
                broken.append(e)
        return met, broken

    rules = []
    for rid, label, fn in RULES:
        am, ab = split(events, fn)
        rm, rb = split(recent, fn)
        s_all = {"met": _stats(am, cost), "broken": _stats(ab, cost)}
        s_rec = {"met": _stats(rm, cost), "broken": _stats(rb, cost)}
        s_all.update(_gap(s_all))
        s_rec.update(_gap(s_rec))
        weekly = []
        for w in weeks:
            wm, wb = split(by_week[w], fn)
            weekly.append({"week": w, "met": _stats(wm, cost), "broken": _stats(wb, cost)})
        rules.append({"id": rid, "label": label, "all": s_all, "recent": s_rec,
                      "verdict": _verdict(s_all, s_rec), "weekly": weekly})
    return {"target": TARGET, "costPct": cost, "minN": MIN_N, "recentWeeks": RECENT_WEEKS, "trades": len(events),
            "weeks": weeks, "overall": [{"week": w, **_stats(by_week[w], cost)} for w in weeks], "rules": rules}


# ---------------------------------------------------------------- service
class EdgeService:
    """Alerts each poll, outcomes, /api/edge-report and /api/edge/ob-rules."""

    def __init__(self, provider):
        self.provider = provider
        self.store = Store()
        self.signals = SignalEngine(self.store)
        self.trend_running = False
        self.trend_at = 0.0
        self.listeners = []          # called with each new alert (the auto paper trader)

    # alerts from a finished poll (called by TerminalService)
    def on_poll(self, svc) -> int:
        now = int(time.time() * 1000)
        open_ = E.market_open()
        n = 0
        if open_:
            cands = []
            for c in svc.top_bull + svc.top_bear:
                st = svc.stocks.get(c["symbol"])
                fl = svc.flow_by.get(c["symbol"])
                if st and fl:
                    cands.append((st, fl, {"primaryOB": c["primaryOB"], "referencePlan": c["referencePlan"]}))
            for a in self.signals.evaluate(cands, svc.flow_by, svc.stocks, svc.config, now):
                a["sector"] = (svc.stocks.get(a["symbol"]) or {}).get("sector")
                a["sourceMode"] = "UPSTOX_LIVE"
                aid = self.store.insert_alert(a)
                seed = outcome_seed(aid, a, "UPSTOX_LIVE")
                if seed:
                    self.store.insert_outcome(seed)
                n += 1
                a["id"] = aid
                for fn in self.listeners:
                    try:
                        fn(a)
                    except Exception:
                        log.exception("alert listener failed")
        pms = max(15, int(svc.config.get("pollIntervalSec") or 60)) * 1000
        for row in self.store.tracking():
            d = svc.detail.get(row["symbol"]) or {}
            nxt = advance_outcome(row, d.get("candles") or [], 3, (svc.stocks.get(row["symbol"]) or {}).get("ltp"),
                                  now, max(150000, pms * 2.5))
            if nxt != row:
                self.store.update_outcome(nxt)
        self.maybe_refresh_trend()
        return n

    def report(self, days=30):
        d = max(1, min(365, int(days or 30)))
        rows = self.store.outcome_rows(int(time.time() * 1000) - d * 86400000)
        return {"days": d, "generatedAt": int(time.time() * 1000), **edge_report(rows), "recent": rows[:60]}

    def ob_rules(self):
        try:
            return {"ok": True, **json.loads(TREND.read_text())}
        except Exception:
            return {"ok": False, "error": "No rule trend yet: it is built in the background from 90 days of "
                                          "3-minute candles (first run takes ~20 minutes)."}

    # rule trend: rebuilt after each session closes (and on first start)
    def maybe_refresh_trend(self):
        if self.trend_running or E.session_live() or time.time() - self.trend_at < 2 * 3600:
            return
        day = E.session_day()
        if time.time() * 1000 < _close_ms(day) + 20 * 60000:
            return
        try:
            cur = json.loads(TREND.read_text())
            if cur.get("to", "") >= day:
                return
        except Exception:
            pass
        self.trend_at = time.time()
        self.trend_running = True
        threading.Thread(target=self._build_trend, daemon=True, name="rule-trend").start()

    def _build_trend(self):
        try:
            p = self.provider
            CACHE3.mkdir(parents=True, exist_ok=True)
            now = datetime.now(E.IST)
            last_day = E.session_day()
            first = (now - timedelta(days=90)).strftime("%Y-%m-%d")
            syms = sorted(s for s in p.fut_keys if s in p.eq_key and s not in ("NIFTY", "BANKNIFTY"))
            events, sessions, failed = [], 0, 0
            for sym in syms:
                path = CACHE3 / f"{sym}.json"
                cache = json.loads(path.read_text()) if path.exists() else {"candles": [], "to": None}
                start = datetime.strptime(cache["to"], "%Y-%m-%d") + timedelta(days=1) if cache.get("to") \
                    else now.replace(tzinfo=None) - timedelta(days=90)
                try:
                    a = start
                    new = []
                    while a.strftime("%Y-%m-%d") <= last_day:
                        b = min(a + timedelta(days=27), datetime.strptime(last_day, "%Y-%m-%d"))
                        for c in p._candles(p.eq_key[sym], "minutes", 3, a, b):
                            new.append([c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]])
                        a = b + timedelta(days=1)
                        time.sleep(0.3)  # ~3 requests a second: inside the shared rate limit
                    merged = {c[0]: c for c in cache["candles"]}
                    merged.update({c[0]: c for c in new})
                    cands = [merged[t] for t in sorted(merged) if E.ist_day(t) >= first]
                    path.write_text(json.dumps({"to": last_day, "candles": cands}))
                except Exception as e:
                    failed += 1
                    log.debug("rule trend %s: %s", sym, e)
                    cands = cache["candles"]
                days: dict[str, list] = {}
                for c in cands:
                    m = E.ist_minute(c[0])
                    if 555 <= m < 930:
                        days.setdefault(E.ist_day(c[0]), []).append(c)
                for date, bars in days.items():
                    if len(bars) < 100 or E.ist_minute(bars[0][0]) != 555 or date < first or date > last_day:
                        continue
                    sessions += 1
                    events += backtest_day(bars, sym, date)
            if failed > len(syms) * 0.1:
                raise RuntimeError(f"{failed}/{len(syms)} symbols failed; nothing written")
            dates = sorted({e["date"] for e in events})
            trend = rule_trend(events)
            doc = {"generatedAt": int(time.time() * 1000), "symbols": len(syms), "sessions": sessions,
                   "from": dates[0] if dates else None, "to": dates[-1] if dates else None, **trend}
            TREND.write_text(json.dumps(doc))
            log.info("rule trend: %d trades, %d stock-sessions, %s → %s", len(events), sessions, doc["from"], doc["to"])
        except Exception:
            log.exception("rule trend failed")
        finally:
            self.trend_running = False
