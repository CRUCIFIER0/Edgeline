"""Market data for the strategy engine: daily candles for every F&O stock and the indices, 3-minute
NIFTY bars, and a compact form of each stock's 3-minute bars, kept in data/engine/ and topped up
after each close.

First run: seeded from data/research/ if the research downloads exist (instant); otherwise ~220
requests for daily history from 2016 plus ~60 for NIFTY 3-minute bars from 2022 (a few minutes,
paced well under Upstox's limits). After that, about two requests per symbol per day.
Upstox daily candles come split/bonus adjusted.

Stock 3-minute bars are kept only at the times the intraday stock strategy looks at, one row per
stock per session: [date, open, close at 09:45, 10:15, ... 14:45, close at 15:18, last close]
(stocks3m.json, ~8 MB a year). Seeded from the research caches; new stocks start a month back.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from ..terminal import engine as E
from ..upstox import INDEX_KEYS

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent.parent / "data"
DIR = ROOT / "engine"
RESEARCH = ROOT / "research"
GAP = 0.35                      # seconds between our requests (the feed adds its own pacing)
DAILY_FROM = datetime(2016, 1, 1)
N3_FROM = datetime(2022, 1, 1)
EOD_MIN = 15 * 60 + 35          # a session's daily candle is taken as final after this
S3_TIMES = list(range(9 * 60 + 45, 14 * 60 + 46, 30)) + [15 * 60 + 18]   # bar-close times kept per stock
S3_SOURCES = (RESEARCH / "3m", ROOT / "backtest-cache-3m")
S3_NEW_DAYS = 35                # history fetched for a stock with none (the bands need 14 sessions)


def compact_sessions(candles) -> list[list]:
    """3-minute candles [t, o, h, l, c, v] -> one compact row per full session (see the module doc)."""
    days = defaultdict(list)
    for c in candles:
        if E.OPEN_MIN <= E.ist_minute(c[0]) < E.CLOSE_MIN:
            days[E.ist_day(c[0])].append(c)
    out = []
    for d in sorted(days):
        bars = sorted(days[d])
        if len(bars) < 120 or E.ist_minute(bars[0][0]) != E.OPEN_MIN:
            continue
        close_at = {E.ist_minute(b[0]) + 3: b[4] for b in bars}
        out.append([d, bars[0][1]] + [close_at.get(t) for t in S3_TIMES] + [bars[-1][4]])
    return out


def last_completed_session(now: float) -> str:
    """The latest session whose daily candle is final."""
    day = E.ist_day(now)
    if E.is_trading_date(day) and E.ist_minute(now) >= EOD_MIN:
        return day
    d = datetime.strptime(day, "%Y-%m-%d")
    for _ in range(15):
        d -= timedelta(days=1)
        s = d.strftime("%Y-%m-%d")
        if E.is_trading_date(s):
            return s
    return day


class MarketData:
    def __init__(self, feed) -> None:
        self.feed = feed
        self.lock = threading.RLock()
        self.daily: dict[str, list[list]] = {}     # sym -> [[date, o, h, l, c, v], ...]
        self.n3: list[list] = []                   # NIFTY 3-minute [[t, o, h, l, c, v], ...]
        self.s3: dict[str, list[list]] = {}        # stock -> compact 3-minute rows (compact_sessions)
        self.status = {"daily_last": None, "n3_last": None, "s3_last": None, "updating": False, "progress": "",
                       "error": None, "updated_at": None}
        self.version = 0                           # bumps on every change (backtests key on it)

    # ---------------------------------------------------------------- load / seed
    def universe(self) -> list[str]:
        try:
            if not self.feed.eq_key:
                self.feed._instruments()
        except Exception as e:                     # no token yet: use whatever is cached
            log.warning("engine data: instrument list unavailable: %s", e)
        syms = sorted(self.feed.eq_key) if self.feed.eq_key else sorted(
            s for s in self.daily if s not in INDEX_KEYS)
        return syms

    def load(self) -> None:
        DIR.mkdir(parents=True, exist_ok=True)
        (DIR / "daily").mkdir(exist_ok=True)
        with self.lock:
            for p in (DIR / "daily").glob("*.json"):
                self.daily[p.stem] = json.loads(p.read_text())
            n3 = DIR / "nifty3m.json"
            if n3.exists():
                self.n3 = json.loads(n3.read_text())
            s3 = DIR / "stocks3m.json"
            if s3.exists():
                self.s3 = json.loads(s3.read_text())
        self._seed_from_research()
        self._refresh_status()

    def _seed_from_research(self) -> None:
        src = RESEARCH / "1d"
        if src.exists():
            n = 0
            for p in src.glob("*.json"):
                if p.stem in self.daily or p.stem == "INDIAVIX":
                    continue
                rows = [[E.ist_day(c[0]), c[1], c[2], c[3], c[4], c[5]]
                        for c in json.loads(p.read_text())["candles"] if c[4] > 0]
                if rows:
                    with self.lock:
                        self.daily[p.stem] = rows
                    self._save_daily(p.stem)
                    n += 1
            if n:
                log.info("engine data: seeded %d symbols' daily history from research downloads", n)
        r3 = RESEARCH / "3m" / "NIFTY.json"
        if not self.n3 and r3.exists():
            rows = [c for c in json.loads(r3.read_text())["candles"]
                    if E.OPEN_MIN <= E.ist_minute(c[0]) < E.CLOSE_MIN]
            with self.lock:
                self.n3 = sorted(rows)
            self._save_n3()
            log.info("engine data: seeded NIFTY 3-minute history from research downloads")

    def _seed_s3(self) -> None:
        """Compact the research 3-minute caches into stocks3m.json (once; ~a minute for 350 MB)."""
        syms = sorted({p.stem for src in S3_SOURCES if src.exists() for p in src.glob("*.json")} - set(INDEX_KEYS))
        if not syms:
            return
        self.status["progress"] = "compacting stock 3-minute history"
        out = {}
        for s in syms:
            merged = {}
            for src in S3_SOURCES:
                p = src / f"{s}.json"
                if p.exists():
                    for c in json.loads(p.read_text())["candles"]:
                        merged[c[0]] = c
            rows = compact_sessions(merged.values())
            if rows:
                out[s] = rows
        with self.lock:
            self.s3 = out
        self._save_s3()
        log.info("engine data: compacted 3-minute history for %d stocks", len(out))

    def _save_s3(self) -> None:
        with self.lock:
            txt = json.dumps(self.s3, separators=(",", ":"))
        (DIR / "stocks3m.json").write_text(txt)

    def _save_daily(self, sym: str) -> None:
        (DIR / "daily" / f"{sym}.json").write_text(json.dumps(self.daily[sym]))

    def _save_n3(self) -> None:
        (DIR / "nifty3m.json").write_text(json.dumps(self.n3))

    def _refresh_status(self) -> None:
        with self.lock:
            nd = self.daily.get("NIFTY") or []
            self.status["daily_last"] = nd[-1][0] if nd else None
            self.status["n3_last"] = E.ist_day(self.n3[-1][0]) if self.n3 else None
            lasts = sorted(rows[-1][0] for rows in self.s3.values() if rows)
            self.status["s3_last"] = lasts[len(lasts) // 5] if lasts else None    # 80% of stocks are there
            self.version += 1

    # ---------------------------------------------------------------- update
    def needs_update(self, now: float) -> bool:
        want = last_completed_session(now)
        return (self.status["daily_last"] != want or self.status["n3_last"] != want
                or self.status["s3_last"] != want)

    def update(self, now: float | None = None) -> None:
        """Top up every symbol to the last completed session (blocking; run it in a thread)."""
        now = now or time.time()
        if self.status["updating"]:
            return
        self.status.update(updating=True, error=None)
        try:
            if not self.feed.token:
                raise RuntimeError("no Upstox token")
            want = last_completed_session(now)
            today = E.ist_day(now)
            syms = self.universe() + list(INDEX_KEYS)
            keys = {**self.feed.eq_key, **INDEX_KEYS}
            for i, sym in enumerate(syms, 1):
                rows = self.daily.get(sym) or []
                last = rows[-1][0] if rows else None
                if last and last >= want:
                    continue
                self.status["progress"] = f"daily candles {i}/{len(syms)}"
                start = (datetime.strptime(last, "%Y-%m-%d") + timedelta(days=1)) if last else DAILY_FROM
                end = datetime.strptime(want, "%Y-%m-%d")
                got = {}
                try:
                    only_today = want == today and start.strftime("%Y-%m-%d") == today
                    if start <= end and not only_today:      # today alone: the intraday call below
                        for c in self.feed._candles(keys[sym], "days", 1, start, end):
                            got[E.ist_day(c["t"])] = [E.ist_day(c["t"]), c["o"], c["h"], c["l"], c["c"], c["v"]]
                        time.sleep(GAP)
                    if want == today and today not in got:      # today's candle: intraday endpoint
                        data = self.feed._get(f"/v3/historical-candle/intraday/{keys[sym]}/days/1")["data"]["candles"]
                        for c in data:
                            d = E.ist_day(datetime.fromisoformat(c[0]).timestamp())
                            got[d] = [d, c[1], c[2], c[3], c[4], c[5]]
                        time.sleep(GAP)
                except Exception as e:
                    log.warning("engine data: %s daily update failed: %s", sym, e)
                    if "token" in str(e).lower():
                        raise
                    continue
                if got:
                    with self.lock:
                        merged = {r[0]: r for r in rows}
                        merged.update(got)
                        self.daily[sym] = [merged[d] for d in sorted(merged)]
                    self._save_daily(sym)
            self._update_n3(want, today)
            self._update_s3(want, today)
            self.status["updated_at"] = int(time.time() * 1000)
        except Exception as e:
            log.warning("engine data update stopped: %s", e)
            self.status["error"] = str(e)
        finally:
            self.status.update(updating=False, progress="")
            self._refresh_status()

    def _update_n3(self, want: str, today: str) -> None:
        key = INDEX_KEYS["NIFTY"]
        last = E.ist_day(self.n3[-1][0]) if self.n3 else None
        if last and last >= want:
            return
        self.status["progress"] = "NIFTY 3-minute bars"
        start = (datetime.strptime(last, "%Y-%m-%d") + timedelta(days=1)) if last else N3_FROM
        end = datetime.strptime(want, "%Y-%m-%d")
        have = {c[0]: c for c in self.n3}
        a = start
        while a <= end:
            b = min(a + timedelta(days=27), end)
            try:
                for c in self.feed._candles(key, "minutes", 3, a, b):
                    have[c["t"]] = [c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]]
            except Exception as e:
                log.warning("engine data: NIFTY 3m %s..%s failed: %s", a, b, e)
            time.sleep(GAP)
            a = b + timedelta(days=1)
        if want == today:
            try:
                for c in self.feed._get(f"/v3/historical-candle/intraday/{key}/minutes/3")["data"]["candles"]:
                    t = int(datetime.fromisoformat(c[0]).timestamp())
                    have[t] = [t, c[1], c[2], c[3], c[4], c[5]]
            except Exception as e:
                log.warning("engine data: NIFTY 3m today failed: %s", e)
        with self.lock:
            self.n3 = [have[t] for t in sorted(have) if E.OPEN_MIN <= E.ist_minute(t) < E.CLOSE_MIN]
        self._save_n3()

    def _update_s3(self, want: str, today: str) -> None:
        """Compact 3-minute rows for every F&O stock up to `want`: the historical endpoint for past
        sessions (28-day chunks), the intraday one for today."""
        if not self.s3:
            self._seed_s3()
        syms = self.universe()
        keys = self.feed.eq_key
        end = datetime.strptime(want, "%Y-%m-%d")
        changed = 0
        for i, sym in enumerate(syms, 1):
            rows = self.s3.get(sym) or []
            last = rows[-1][0] if rows else None
            if (last and last >= want) or sym not in keys:
                continue
            self.status["progress"] = f"stock 3-minute bars {i}/{len(syms)}"
            start = (datetime.strptime(last, "%Y-%m-%d") + timedelta(days=1)) if last else end - timedelta(days=S3_NEW_DAYS)
            got = []
            try:
                hist_end = min(end, datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1))
                a = start
                while a <= hist_end:
                    b = min(a + timedelta(days=27), hist_end)
                    got += [[c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]]
                            for c in self.feed._candles(keys[sym], "minutes", 3, a, b)]
                    time.sleep(GAP)
                    a = b + timedelta(days=1)
                if want == today:
                    got += [[c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]] for c in self.feed._intraday(keys[sym], 3)]
                    time.sleep(GAP)
            except Exception as e:
                log.warning("engine data: %s 3-minute update failed: %s", sym, e)
                if "token" in str(e).lower():
                    raise
                continue
            new = [r for r in compact_sessions(got) if not last or r[0] > last]
            if new:
                with self.lock:
                    self.s3[sym] = rows + new
                changed += 1
        if changed:
            self._save_s3()

    # ---------------------------------------------------------------- views
    def s3_rows(self) -> dict[str, list[list]]:
        """Compact 3-minute rows per stock (shared lists: read, don't modify)."""
        with self.lock:
            return dict(self.s3)

    def panel(self):
        """(by, cal): {sym: {date: row}} and NIFTY's trading calendar."""
        with self.lock:
            by = {s: {r[0]: r for r in rows} for s, rows in self.daily.items()}
            cal = [r[0] for r in self.daily.get("NIFTY", [])]
        return by, cal

    def n3_sessions(self) -> dict[str, list]:
        with self.lock:
            days = defaultdict(list)
            for c in self.n3:
                days[E.ist_day(c[0])].append(c)
        return {d: b for d, b in sorted(days.items()) if len(b) >= 120 and E.ist_minute(b[0][0]) == E.OPEN_MIN}
