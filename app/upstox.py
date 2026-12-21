"""Upstox market data for the Order Block Terminal (free with an Upstox account).

Token: UPSTOX_ACCESS_TOKEN in .env. An Analytics Token from the Upstox developer console is
read-only and lasts a year (no daily login). It can also be saved from /app/settings.

What it keeps, and how it stays inside Upstox's limits (50/s, 500/min, 2000 per 30 min):
  * The F&O list: every stock with NSE futures (from Upstox's public instrument file), plus each
    stock's near + next-month future.
  * Once per session: each stock's 1-minute candles (09:15-15:30) and its futures' daily OI.
    Saved to data/upstox-day-cache.json, so a restart the same day makes no history calls.
  * While NSE trades: the Market Data Feed V3 WebSocket, "full" mode, for every stock and its
    near + next-month futures (~650 instruments; Upstox allows 2,000 and 2 connections). Each tick
    updates price, VWAP, order book and OI, extends the current 1-minute candle and feeds the
    aggressor (buy / sell) tracker. One REST call (authorize) per connect.
    Reconnects wait 45 s, then 90 s, 180 s, up to 5 min; a socket that stays open but goes quiet
    (fewer than 10% of stocks ticking in a minute) is dropped and reconnected on the same schedule.
    While the socket is down, quotes are polled over REST every 5 s instead (1 request per 500).
  * Every 15 min while NSE trades, and once after the close: the 1-minute candles are re-fetched
    (quote snapshots miss trades between polls).
Data from your account is for your own use; do not redistribute it.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import asyncio
import math
import ssl

import certifi

import httpx
import websockets

from .proto import MarketDataFeedV3_pb2 as pb

from .terminal import engine as E

log = logging.getLogger(__name__)

API = "https://api.upstox.com"
INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
POLL_SECONDS = 5
INDEX_KEYS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank"}   # for the Market X-Ray
REQ_GAP = 0.13  # ~7.5 requests a second: under the 500 / minute limit
WS_BACKOFF = [45, 90, 180, 300]   # seconds before reconnect attempt 1, 2, 3, 4+
WS_SILENT_GRACE = 45               # first quiet-socket check after a connect; doubles per quiet reconnect
DAY_CACHE = Path(__file__).resolve().parent.parent / "data" / "upstox-day-cache.json"


def _ts(iso: str) -> int:
    return int(datetime.fromisoformat(iso).timestamp())


class UpstoxFeed:
    def __init__(self) -> None:
        self.token = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
        self.http = httpx.Client(timeout=30, headers={"Accept": "application/json"})
        if self.token:
            self.http.headers["Authorization"] = f"Bearer {self.token}"
        self.lock = threading.Lock()
        self.req_lock = threading.Lock()
        self.last_req = 0.0
        self.eq_key: dict[str, str] = {}             # symbol -> instrument key
        self.fut_keys: dict[str, list[str]] = {}     # symbol -> [near, next] future keys
        self.key_sym: dict[str, str] = {}            # instrument key -> symbol
        self.fut_series: dict[str, list[dict]] = {}  # future key -> daily OI series
        self.fut_live: dict[str, float] = {}         # future key -> live OI
        self.quotes: dict[str, dict] = {}            # symbol -> normalized latest quote
        self.idx_quotes: dict[str, dict] = {}        # NIFTY / BANKNIFTY -> latest quote
        self.min1: dict[str, list[list]] = {}        # symbol -> session 1-minute candles
        self.min1_vol0: dict[str, float] = {}
        self.min1_day: str | None = None
        self.min1_at = 0.0
        self.loaded_day: str | None = None
        self.aggr = E.AggressorTracker()
        self.last_tick_at = 0.0
        self.last_error: str | None = None
        # WebSocket state
        self.ws_connected = False
        self.ws_opened_at = 0.0
        self.ws_tick_at = 0.0                       # last stock tick from the socket
        self.ws_tick_by: dict[str, float] = {}      # symbol -> last tick time
        self.ws_attempts = 0
        self.ws_silent_streak = 0
        self.ws_reconnects = 0
        self.ws_error: str | None = None

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="upstox").start()

    def _run(self) -> None:
        while not self.token:              # no token yet: /app/settings can save one
            self.last_error = "No Upstox token: add UPSTOX_ACCESS_TOKEN to .env or save one in Settings."
            time.sleep(5)
        while True:
            try:
                self._instruments()
                self._load_day()
                break
            except Exception as e:
                self.last_error = str(e)
                log.warning("upstox: start failed (%s), retrying in 60 s", e)
                time.sleep(60)
        if not E.market_open():
            try:
                self._poll_once(live=False)  # one snapshot after hours: OI and order book
            except Exception as e:
                log.warning("upstox snapshot: %s", e)
        threading.Thread(target=self._refresh_loop, daemon=True, name="upstox-1m").start()
        threading.Thread(target=lambda: asyncio.run(self._ws_loop()), daemon=True, name="upstox-ws").start()
        self._poll_loop()

    def set_token(self, token: str) -> None:
        self.token = token
        self.http.headers["Authorization"] = f"Bearer {token}"
        self.last_error = None

    # ---------------------------------------------------------------- plumbing
    def _get(self, path: str, params: dict | None = None, pace: bool = True) -> dict:
        for attempt in range(4):
            if pace:
                with self.req_lock:
                    wait = REQ_GAP - (time.time() - self.last_req)
                    if wait > 0:
                        time.sleep(wait)
                    self.last_req = time.time()
            r = self.http.get(API + path, params=params)
            if r.status_code == 429:
                time.sleep(2 ** attempt * 2)
                continue
            if r.status_code == 401:
                raise RuntimeError("Upstox token rejected (expired or wrong). Generate a new one.")
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Upstox rate limit on {path}")

    def _instruments(self) -> None:
        """Every NSE stock with futures (the F&O list) and its near + next-month contracts."""
        if self.eq_key:
            return
        rows = json.loads(gzip.decompress(httpx.get(INSTRUMENTS, timeout=60).content))
        today_ms = int(time.time() * 1000)
        eq, futs = {}, {}
        for x in rows:
            seg, typ = x.get("segment"), x.get("instrument_type")
            if seg == "NSE_EQ" and typ == "EQ":
                eq[x["trading_symbol"]] = x["instrument_key"]
            elif seg == "NSE_FO" and typ == "FUT" and x.get("underlying_type") != "INDEX":
                exp = int(x.get("expiry") or 0)
                if exp >= today_ms - 86400000:
                    futs.setdefault(x["underlying_symbol"], []).append((exp, x["instrument_key"]))
        self.fut_keys = {u: [k for _, k in sorted(v)[:2]] for u, v in futs.items() if u in eq}
        self.eq_key = {u: eq[u] for u in self.fut_keys}
        self.key_sym = {k: s for s, k in self.eq_key.items()}
        for u, ks in self.fut_keys.items():
            for k in ks:
                self.key_sym[k] = u
        for n, k in INDEX_KEYS.items():
            self.key_sym[k] = n
        log.info("upstox: %d F&O stocks", len(self.eq_key))

    def _candles(self, key: str, unit: str, interval: int, start: datetime, end: datetime) -> list[dict]:
        path = f"/v3/historical-candle/{key}/{unit}/{interval}/{end:%Y-%m-%d}/{start:%Y-%m-%d}"
        data = self._get(path)["data"]["candles"]
        return [{"t": _ts(c[0]), "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5],
                 **({"oi": c[6]} if len(c) > 6 else {})} for c in reversed(data)]

    def _intraday(self, key: str, minutes: int) -> list[dict]:
        data = self._get(f"/v3/historical-candle/intraday/{key}/minutes/{minutes}")["data"]["candles"]
        return [{"t": _ts(c[0]), "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": c[5]} for c in reversed(data)]

    def _session_1m(self, key: str, day: str) -> list[list]:
        """The session's 1-minute candles [t, o, h, l, c, v], 09:15-15:30 only."""
        if day == datetime.now(E.IST).strftime("%Y-%m-%d"):
            cs = self._intraday(key, 1)
        else:
            d = datetime.strptime(day, "%Y-%m-%d")
            # a one-day range (from = to) returns nothing; ask for a few days and keep the one wanted
            cs = self._candles(key, "minutes", 1, d - timedelta(days=4), d)
        return [[c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]] for c in cs
                if E.ist_day(c["t"]) == day and E.OPEN_MIN <= E.ist_minute(c["t"]) < E.CLOSE_MIN]

    # ---------------------------------------------------------------- session history
    def _cache_ok(self, now: datetime) -> dict | None:
        """Today's saved history, if still current: saved after the close, or under 15 minutes ago."""
        try:
            d = json.loads(DAY_CACHE.read_text())
        except Exception:
            return None
        # keyed by trading session (after midnight the session on screen is still the last one)
        sday = E.session_day(now.timestamp())
        if (d.get("session") or d.get("day")) != sday:
            return None
        saved = datetime.fromtimestamp(d.get("saved", 0), E.IST)
        after_close = saved.strftime("%Y-%m-%d") > sday or saved.hour * 60 + saved.minute >= 15 * 60 + 35
        if (not E.market_open() and after_close) or time.time() - d.get("saved", 0) < 900:
            return d
        return None

    def _load_day(self) -> None:
        now = datetime.now(E.IST)
        sday = E.session_day(now.timestamp())
        cached = self._cache_ok(now)
        if cached:
            with self.lock:
                self.min1 = {s: [b for b in bars if E.OPEN_MIN <= E.ist_minute(b[0]) < E.CLOSE_MIN]
                             for s, bars in cached["min1"].items() if s in self.eq_key or s in INDEX_KEYS}
                self.fut_series = cached["fut_series"]
            self.min1_day, self.min1_at = sday, cached["saved"]
            self.loaded_day = now.strftime("%Y-%m-%d")
            missing = [n for n in INDEX_KEYS if n not in self.min1]   # caches from before indices were added
            for n in missing:
                try:
                    self.min1[n] = self._session_1m(INDEX_KEYS[n], sday)
                except Exception as e:
                    log.warning("upstox 1m %s: %s", n, e)
            if missing:
                self._save_cache(now)
            log.info("upstox: session for %d stocks from cache (%d API calls)", len(self.min1), len(missing))
            return
        for sym, key in list(self.eq_key.items()) + list(INDEX_KEYS.items()):
            try:
                m1 = self._session_1m(key, sday)
                with self.lock:
                    self.min1[sym] = m1
                    self.min1_vol0.pop(sym, None)
            except Exception as e:
                log.warning("upstox 1m %s: %s", sym, e)
        self.min1_day, self.min1_at = sday, time.time()
        for keys in self.fut_keys.values():
            for key in keys:
                try:
                    self.fut_series[key] = E.daily_oi_series(self._candles(key, "days", 1, now - timedelta(days=21), now))
                except Exception as e:
                    log.debug("upstox futures OI %s: %s", key, e)
        self._save_cache(now)
        self.loaded_day = now.strftime("%Y-%m-%d")
        log.info("upstox: session for %d stocks, %d futures", len(self.min1), len(self.fut_series))

    def _save_cache(self, now: datetime) -> None:
        with self.lock:
            snap = {"day": now.strftime("%Y-%m-%d"), "session": E.session_day(now.timestamp()),
                    "saved": time.time(), "min1": self.min1,
                    "fut_series": self.fut_series}
        try:
            DAY_CACHE.parent.mkdir(exist_ok=True)
            DAY_CACHE.write_text(json.dumps(snap))
        except Exception as e:
            log.warning("upstox: could not save day cache: %s", e)

    def _refresh_loop(self) -> None:
        """Re-fetch the 1-minute candles every 15 minutes while NSE trades, at a new session,
        and once after the close (and the futures' daily OI with the new session)."""
        done_after_close = None
        while True:
            time.sleep(30)
            now = datetime.now(E.IST)
            sday = E.session_day(now.timestamp())
            live = E.market_open()
            new_session = sday != self.min1_day
            after_close = (not live and sday == now.strftime("%Y-%m-%d") and done_after_close != sday
                           and now.hour * 60 + now.minute >= 15 * 60 + 35)
            if not ((live and time.time() - self.min1_at > 900) or new_session or after_close):
                continue
            for sym, key in list(self.eq_key.items()) + list(INDEX_KEYS.items()):
                try:
                    m1 = self._session_1m(key, sday)
                    with self.lock:
                        cur = [] if new_session else self.min1.get(sym, [])
                        merged = {b[0]: b for b in cur}
                        merged.update({b[0]: b for b in m1})
                        self.min1[sym] = [merged[t] for t in sorted(merged)]
                except Exception as e:
                    log.debug("upstox 1m refresh %s: %s", sym, e)
            if new_session:
                for keys in self.fut_keys.values():
                    for key in keys:
                        try:
                            self.fut_series[key] = E.daily_oi_series(
                                self._candles(key, "days", 1, now - timedelta(days=21), now))
                        except Exception as e:
                            log.debug("upstox futures OI %s: %s", key, e)
            self.min1_day, self.min1_at = sday, time.time()
            if after_close:
                done_after_close = sday
            self._save_cache(now)

    # ---------------------------------------------------------------- live quotes
    def _poll_loop(self) -> None:
        while True:
            t0 = time.time()
            try:
                if E.market_open() and not self.ws_healthy():
                    self._poll_once()
            except Exception as e:
                self.last_error = str(e)
                log.warning("upstox quotes: %s", e)
            time.sleep(max(0.5, POLL_SECONDS - (time.time() - t0)))

    def _poll_once(self, live: bool = True) -> None:
        keys = list(self.eq_key.values()) + [k for ks in self.fut_keys.values() for k in ks] + list(INDEX_KEYS.values())
        quotes: dict[str, dict] = {}
        for i in range(0, len(keys), 500):
            data = self._get("/v2/market-quote/quotes", {"instrument_key": ",".join(keys[i:i + 500])},
                             pace=False)["data"]
            for q in data.values():
                if q.get("instrument_token"):
                    quotes[q["instrument_token"]] = q
        now = int(time.time())
        self.last_tick_at = time.time()
        self.last_error = None
        with self.lock:
            for key, q in quotes.items():
                sym = self.key_sym.get(key)
                if not sym:
                    continue
                if key in self.fut_keys.get(sym, []):
                    if q.get("oi"):
                        self.fut_live[key] = float(q["oi"])
                    continue
                if sym in INDEX_KEYS:
                    iq = self.idx_quotes[sym] = _normalize_quote(q)
                    if live:
                        self._update_min1(sym, iq, now)
                    continue
                nq = self.quotes[sym] = _normalize_quote(q)
                if live:
                    self._update_min1(sym, nq, now)
                    self.aggr.update(sym, nq["ltp"], nq["volume"], _best(q, "buy"), _best(q, "sell"), nq["ltt"])

    # ---------------------------------------------------------------- WebSocket
    def ws_healthy(self) -> bool:
        return self.ws_connected and time.time() - self.ws_tick_at < 30

    @staticmethod
    def _ws_window() -> bool:
        """Keep the socket open 09:10-15:35 IST on trading days only."""
        now = time.time()
        m = E.ist_minute(now)
        return E.is_trading_date(E.ist_day(now)) and 9 * 60 + 10 <= m < 15 * 60 + 35

    async def _ws_loop(self) -> None:
        while True:
            if not (self.token and self.eq_key and self._ws_window()):
                self.ws_attempts = 0
                await asyncio.sleep(20)
                continue
            if self.ws_attempts:
                delay = WS_BACKOFF[min(self.ws_attempts, len(WS_BACKOFF)) - 1]
                log.info("upstox ws: reconnecting in %d s (attempt %d)", delay, self.ws_attempts + 1)
                await asyncio.sleep(delay)
                if not self._ws_window():
                    continue
            try:
                await self._ws_session()
            except Exception as e:
                self.ws_error = str(e)
                log.warning("upstox ws: %s", e)
            self.ws_connected = False
            self.ws_attempts += 1

    async def _ws_session(self) -> None:
        auth = await asyncio.to_thread(self._get, "/v3/feed/market-data-feed/authorize")
        url = (auth.get("data") or {}).get("authorized_redirect_uri")
        if not url:
            raise RuntimeError("authorize returned no WebSocket URL")
        stocks = list(self.eq_key.values())
        futs = [k for ks in self.fut_keys.values() for k in ks]
        keys = (stocks[:500] + futs)[:1490] + list(INDEX_KEYS.values())
        ctx = ssl.create_default_context(cafile=certifi.where())   # python.org builds ship no CA store
        async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {self.token}"},
                                      ssl=ctx, max_size=None, open_timeout=20, ping_interval=20) as ws:
            for i in range(0, len(keys), 100):
                msg = {"guid": f"zb-{int(time.time())}-{i}", "method": "sub",
                       "data": {"mode": "full", "instrumentKeys": keys[i:i + 100]}}
                await ws.send(json.dumps(msg).encode())   # Upstox wants binary frames
            self.ws_connected, self.ws_opened_at, self.ws_error = True, time.time(), None
            log.info("upstox ws: connected, %d instruments in full mode", len(keys))
            watchdog = asyncio.create_task(self._ws_watchdog(ws, min(len(stocks), 500)))
            got_ticks = False
            try:
                async for frame in ws:
                    if isinstance(frame, (bytes, bytearray)):
                        if self._ws_frame(frame) and not got_ticks:
                            got_ticks = True
                    if not self._ws_window():
                        log.info("upstox ws: market window over, closing")
                        break
                    if got_ticks and time.time() - self.ws_opened_at > 60:
                        self.ws_attempts = 0          # a connection that delivered resets the backoff
            finally:
                watchdog.cancel()
                self.ws_connected = False

    async def _ws_watchdog(self, ws, n_stocks: int) -> None:
        """Every 10 s: an open socket with almost no stocks ticking for a minute is dropped
        (feed-health.js). Grace after each connect: 45 s, doubling per quiet reconnect, max 5 min."""
        while True:
            await asyncio.sleep(10)
            now = time.time()
            active = sum(1 for t in list(self.ws_tick_by.values()) if now - t <= 60)
            need = max(5, math.ceil(n_stocks * 0.1))
            if active >= need:
                self.ws_silent_streak = 0
                continue
            grace = min(300, WS_SILENT_GRACE * 2 ** self.ws_silent_streak)
            if E.market_open() and now - self.ws_opened_at > grace:
                log.warning("upstox ws: open but only %d/%d stocks ticked in the last minute; reconnecting",
                            active, n_stocks)
                self.ws_silent_streak += 1
                self.ws_reconnects += 1
                self.ws_error = f"feed went quiet ({active}/{n_stocks} stocks ticking); reconnected"
                await ws.close()
                return

    def _ws_frame(self, frame: bytes) -> bool:
        """Apply one FeedResponse. Returns True when it carried stock ticks."""
        try:
            resp = pb.FeedResponse.FromString(bytes(frame))
        except Exception:
            return False
        now = time.time()
        n = 0
        with self.lock:
            for key, feed in resp.feeds.items():
                sym = self.key_sym.get(key)
                if not sym:
                    continue
                if sym in INDEX_KEYS:
                    il = feed.fullFeed.indexFF.ltpc if feed.fullFeed.HasField("indexFF") else feed.ltpc
                    if il.ltp:
                        cp = float(il.cp or (self.idx_quotes.get(sym) or {}).get("prev") or 0)
                        iq = {"ltp": float(il.ltp), "prev": cp, "volume": 0.0,
                              "chg_pct": round((il.ltp - cp) / cp * 100, 2) if cp > 0 else 0}
                        self.idx_quotes[sym] = iq
                        self._update_min1(sym, iq, int(now))
                    continue
                mff = feed.fullFeed.marketFF
                if key in self.fut_keys.get(sym, []):
                    if mff.oi > 0:
                        self.fut_live[key] = float(mff.oi)
                    continue
                lt = mff.ltpc if mff.HasField("ltpc") else feed.ltpc
                if not lt.ltp:
                    continue
                prev_q = self.quotes.get(sym) or {}
                ltp, cp = float(lt.ltp), float(lt.cp or prev_q.get("prev") or 0)
                tbq, tsq = float(mff.tbq), float(mff.tsq)
                tot = tbq + tsq
                vol = float(mff.vtt) if mff.vtt else prev_q.get("volume", 0.0)
                ltt = int(lt.ltt) if lt.ltt else prev_q.get("ltt")
                q = {
                    "ltp": ltp, "prev": cp, "chg_pct": round((ltp - cp) / cp * 100, 2) if cp > 0 else 0,
                    "volume": vol, "vwap": float(mff.atp) or prev_q.get("vwap"),
                    "tbq": tbq, "tsq": tsq,
                    "book_buy_pct": round(tbq / tot * 100, 2) if tbq > 0 and tsq > 0 else None,
                    "imb": round((tbq - tsq) / tot * 100, 2) if tot > 0 else None,
                    "ltt": ltt, "lastTradeDate": E.ist_day(ltt / 1000) if ltt else "",
                }
                self.quotes[sym] = q
                self._update_min1(sym, q, int(now))
                best = mff.marketLevel.bidAskQuote[0] if len(mff.marketLevel.bidAskQuote) else None
                self.aggr.update(sym, ltp, vol, best.bidP if best else None, best.askP if best else None, ltt)
                self.ws_tick_by[sym] = now
                n += 1
            if n:
                self.ws_tick_at = self.last_tick_at = now
        return n > 0

    def _update_min1(self, sym: str, q: dict, now: int) -> None:
        """Extend the current 1-minute candle from a quote snapshot."""
        ltp, vol = q["ltp"], q["volume"]
        if not ltp or not (E.OPEN_MIN <= E.ist_minute(now) < E.CLOSE_MIN):
            return
        t = now - now % 60
        bars = self.min1.setdefault(sym, [])
        if bars and bars[-1][0] == t:
            b = bars[-1]
            b[2], b[3], b[4] = max(b[2], ltp), min(b[3], ltp), ltp
            b[5] = max(0.0, vol - self.min1_vol0.get(sym, vol))
        else:
            booked = sum(b[5] for b in bars)   # volume already in earlier candles
            self.min1_vol0[sym] = booked if booked <= vol else vol
            bars.append([t, ltp, ltp, ltp, ltp, max(0.0, vol - self.min1_vol0[sym])])


def _normalize_quote(val: dict) -> dict:
    """The quote fields the terminal uses, derived from an Upstox full quote."""
    ltp = float(val.get("last_price") or 0)
    nc = val.get("net_change")
    ohlc = val.get("ohlc") or {}
    prev = round(ltp - float(nc), 4) if nc is not None else float(ohlc.get("close") or ltp)
    tbq = float(val.get("total_buy_quantity") or 0)
    tsq = float(val.get("total_sell_quantity") or 0)
    tot = tbq + tsq
    lt = val.get("last_trade_time")
    ltt = int(lt) if lt else None
    return {
        "ltp": ltp, "prev": prev, "chg_pct": round((ltp - prev) / prev * 100, 2) if prev > 0 else 0,
        "volume": float(val.get("volume") or 0), "vwap": float(val.get("average_price") or 0) or None,
        "tbq": tbq, "tsq": tsq, "book_buy_pct": round(tbq / tot * 100, 2) if tbq > 0 and tsq > 0 else None,
        "imb": round((tbq - tsq) / tot * 100, 2) if tot > 0 else None,
        "ltt": ltt, "lastTradeDate": E.ist_day(ltt / 1000) if ltt else "",
    }


def _best(q: dict, side: str):
    lv = (q.get("depth") or {}).get(side) or []
    return lv[0].get("price") if lv and lv[0].get("price") else None
