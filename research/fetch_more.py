"""Download the longer history the second research round needs.

    .venv/bin/python -m research.fetch_more

1. Daily candles for every F&O stock, NIFTY, BANKNIFTY and India VIX from 2015 (two requests per
   symbol: Upstox serves at most a decade of daily candles per request) -> data/research/1d/.
2. 3-minute NIFTY and BANKNIFTY candles from Jan 2022 (Upstox's minute history starts then; one
   month per request) -> merged into data/research/3m/{NIFTY,BANKNIFTY}.json.

Resumable, ~1.1 s between requests (shares Upstox's limits with the live app). Run after the close.
Note: the stock list is today's F&O list, so the daily history has survivorship bias (stocks that
left the F&O list or were delisted since 2015 are missing).
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from app.upstox import INDEX_KEYS, UpstoxFeed  # noqa: E402

from .fetch import chunks  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent / "data" / "research"
D1, M3 = ROOT / "1d", ROOT / "3m"
GAP = 1.1
EXTRA_DAILY = {"INDIAVIX": "NSE_INDEX|India VIX"}
log = logging.getLogger("fetch_more")
_last = [0.0]


def pace():
    wait = GAP - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()


def grab(feed, path: Path, key: str, unit: str, interval: int, parts) -> int:
    cur = json.loads(path.read_text()) if path.exists() else {"months": [], "candles": []}
    have = {c[0]: c for c in cur["candles"]}
    for s, e in parts:
        tag = f"{unit}{interval}:{s:%Y-%m-%d}/{e:%Y-%m-%d}"
        if tag in cur["months"]:
            continue
        pace()
        try:
            for c in feed._candles(key, unit, interval, s, e):
                have[c["t"]] = [c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]]
            cur["months"].append(tag)
        except Exception as ex:   # leave the part for a re-run
            log.warning("%s %s failed: %s", path.stem, tag, ex)
            if "token" in str(ex).lower():
                raise
    cur["candles"] = [have[t] for t in sorted(have)]
    path.write_text(json.dumps(cur))
    return len(cur["candles"])


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    feed = UpstoxFeed()
    if not feed.token:
        raise SystemExit("No UPSTOX_ACCESS_TOKEN in .env")
    feed._instruments()
    today = datetime.now()
    D1.mkdir(parents=True, exist_ok=True)
    M3.mkdir(parents=True, exist_ok=True)

    # 1. index intraday first (smallest, most needed)
    parts = list(chunks(datetime(2022, 1, 1), today))
    for sym, key in INDEX_KEYS.items():
        n = grab(feed, M3 / f"{sym}.json", key, "minutes", 3, parts)
        log.info("3m %-10s %7d candles", sym, n)

    # 2. daily for everything
    keys = {**feed.eq_key, **INDEX_KEYS, **EXTRA_DAILY}
    dparts = [(datetime(2015, 1, 1), datetime(2024, 12, 31)), (datetime(2025, 1, 1), today)]
    for i, (sym, key) in enumerate(sorted(keys.items()), 1):
        n = grab(feed, D1 / f"{sym}.json", key, "days", 1, dparts)
        log.info("1d %-12s %5d days  (%d/%d)", sym, n, i, len(keys))


if __name__ == "__main__":
    main()
