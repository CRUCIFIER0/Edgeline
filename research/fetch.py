"""Download 3-minute candles for every F&O stock (and NIFTY / BANKNIFTY) for strategy research.

Run after the market closes (it shares Upstox's rate limit with the live app):
    .venv/bin/python -m research.fetch [--from 2025-12-15] [--to 2026-09-17]

Saves data/research/3m/{SYMBOL}.json as {"months": [...done chunks...], "candles": [[t,o,h,l,c,v], ...]}.
Resumable: chunks already saved are skipped. One request per ~1.1 s keeps it under Upstox's
2,000 requests / 30 minutes even with the app running. Upstox serves 1-15 minute candles at most
one month per request, so a year is ~13 requests per symbol.
"""
from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from app.upstox import INDEX_KEYS, UpstoxFeed  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "data" / "research" / "3m"
GAP = 1.1
log = logging.getLogger("fetch")


def chunks(a: datetime, b: datetime, days: int = 28):
    while a <= b:
        e = min(a + timedelta(days=days - 1), b)
        yield a, e
        a = e + timedelta(days=1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="frm", default="2025-12-15")
    ap.add_argument("--to", default="2026-09-17")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    feed = UpstoxFeed()
    if not feed.token:
        raise SystemExit("No UPSTOX_ACCESS_TOKEN in .env")
    feed._instruments()
    keys = {**{s: k for s, k in feed.eq_key.items()}, **INDEX_KEYS}
    OUT.mkdir(parents=True, exist_ok=True)
    a, b = datetime.strptime(args.frm, "%Y-%m-%d"), datetime.strptime(args.to, "%Y-%m-%d")
    parts = list(chunks(a, b))
    todo = len(keys) * len(parts)
    done = 0
    last = 0.0
    for sym, key in sorted(keys.items()):
        path = OUT / f"{sym}.json"
        cur = json.loads(path.read_text()) if path.exists() else {"months": [], "candles": []}
        have = {c[0]: c for c in cur["candles"]}
        for s, e in parts:
            tag = f"{s:%Y-%m-%d}/{e:%Y-%m-%d}"
            done += 1
            if tag in cur["months"]:
                continue
            wait = GAP - (time.time() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.time()
            try:
                for c in feed._candles(key, "minutes", 3, s, e):
                    have[c["t"]] = [c["t"], c["o"], c["h"], c["l"], c["c"], c["v"]]
                cur["months"].append(tag)
            except Exception as ex:   # leave the chunk for a re-run
                log.warning("%s %s failed: %s", sym, tag, ex)
                if "token" in str(ex).lower():
                    raise
        cur["candles"] = [have[t] for t in sorted(have)]
        path.write_text(json.dumps(cur))
        log.info("%-12s %6d candles  (%d/%d requests)", sym, len(cur["candles"]), done, todo)


if __name__ == "__main__":
    main()
