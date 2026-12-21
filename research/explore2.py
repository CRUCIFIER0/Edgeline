"""Close-confirmed breakouts (fair entries) and prior-day fades.

    .venv/bin/python -m research.explore2 orb | pdhl  [--test]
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
    "trailATR3@1R": dict(trail_after_r=1, trail_atr=3),
}


def main():
    what, test = sys.argv[1], "--test" in sys.argv
    data = lib.load_all()
    if what == "orb":
        for ob in (2, 5):
            for sm, sf in (("range", 0), ("atr", 0.1), ("atr", 0.25)):
                c = candidates(data, S.orb_close, or_bars=ob, stop_mode=sm, stop_atr_frac=sf)
                tag = f"ORB-close {ob * 3}min stop={sm}{sf or ''}"
                table(c, tag + " all", test, EXITS)
                table(top_k_per_day(c, 20, min_val=1.0), tag + " top-20 RV", test, EXITS)
                table(top_k_per_day(c, 10, min_val=1.5), tag + " top-10 RV>=1.5", test, EXITS)
    elif what == "pdhl":
        for sf in (0.15, 0.25, 0.5):
            table(candidates(data, S.pdhl_close, stop_atr_frac=sf), f"PDHL-close go stop {sf}ATR", test, EXITS)
        table(candidates(data, S.pdhl_close, mode="fade"), "PDHL-close FADE (stop past day extreme)", test, EXITS)


if __name__ == "__main__":
    main()
