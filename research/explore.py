"""Second-round ideas: cross-sectional momentum and the "stocks in play" ORB, with a compact exit set.

    .venv/bin/python -m research.explore rs
    .venv/bin/python -m research.explore orb5
"""
from __future__ import annotations

import sys

from . import lib, strategies as S
from .run import candidates, table, top_k_per_day

EXITS = {
    "T2": dict(target_r=2),
    "T3": dict(target_r=3),
    "EOD": dict(),
    "BE1+EOD": dict(be_r=1),
    "trail1R@1R": dict(trail_after_r=1, trail_r=1),
    "trail2R@2R": dict(trail_after_r=2, trail_r=2),
    "trailATR3@1R": dict(trail_after_r=1, trail_atr=3),
}


def main():
    what = sys.argv[1]
    test = "--test" in sys.argv
    data = lib.load_all()
    if what == "rs":
        for at in (10 * 60, 10 * 60 + 30, 11 * 60 + 30):
            for sf in (0.25, 0.5):
                c = candidates(data, S.rs_momentum, at_min=at, stop_atr_frac=sf)
                for k in (5, 10):
                    longs = top_k_per_day([e for e in c if e["bull"]], k, key="score", min_val=0)
                    shorts = top_k_per_day([e for e in c if not e["bull"]], k, key="score", min_val=0)
                    tag = f"RS @{at // 60}:{at % 60:02d} stop {sf}ATR top{k}"
                    table(longs, tag + " LONG", test, EXITS)
                    table(shorts, tag + " SHORT", test, EXITS)
                    lv = [e for e in longs if e["aboveVwap"] and e["mkt"] is not None and e["mkt"] > 0]
                    sv = [e for e in shorts if e["aboveVwap"] and e["mkt"] is not None and e["mkt"] < 0]
                    table(lv + sv, tag + " with VWAP + NIFTY", test, EXITS)


if __name__ == "__main__":
    main()
