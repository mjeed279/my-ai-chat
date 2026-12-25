"""How far IEX-only minute bars are from the consolidated tape (SIP).

The opening print, the previous close and the minute range drive ORB and
noise_momentum, so this measures exactly those, per symbol:

    python -m trading.compare_feeds --iex-dir data/iex --sip-dir data/sip --symbols SPY,QQQ

A file whose record names another feed than its directory is refused: comparing a feed with itself
would report a perfect match. Minutes with an unknown volume do not enter the volume share.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import time
from statistics import median


def _q(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p * len(xs)))] if xs else None


def _bps(a, b):
    return abs(a / b - 1) * 1e4 if b else None


def compare(iex, sip) -> dict:
    """iex, sip: lists of Bar for one symbol."""
    di, ds = defaultdict(list), defaultdict(list)
    for b in iex:
        di[b.ts.date()].append(b)
    for b in sip:
        ds[b.ts.date()].append(b)
    days = sorted(set(di) & set(ds))
    open_gap, close_gap, late_open, per_day_i, per_day_s = [], [], 0, [], []
    for d in days:
        bi, bs = di[d], ds[d]
        per_day_i.append(len(bi))
        per_day_s.append(len(bs))
        if bi[0].ts.time() > time(9, 30):
            late_open += 1
        if bs[0].ts.time() == time(9, 30):
            open_gap.append(_bps(bi[0].open, bs[0].open))
            close_gap.append(_bps(bi[-1].close, bs[-1].close))
    si = {b.ts: b for b in sip}
    rng, vol = [], []
    for b in iex:
        s = si.get(b.ts)
        if s and s.high > s.low:
            rng.append((b.high - b.low) / (s.high - s.low))
        if s and s.volume > 0 and b.volume >= 0:
            vol.append(b.volume / s.volume)
    r = lambda x: round(x, 4) if isinstance(x, float) else x
    return {k: r(v) for k, v in {
        "days_both": len(days), "only_iex_days": len(set(di) - set(ds)), "only_sip_days": len(set(ds) - set(di)),
        "bars_per_day_iex_median": median(per_day_i) if per_day_i else None,
        "bars_per_day_sip_median": median(per_day_s) if per_day_s else None,
        "iex_first_bar_after_930_days": late_open,
        "open_diff_bps_p50": _q(open_gap, .5), "open_diff_bps_p90": _q(open_gap, .9),
        "close_diff_bps_p50": _q(close_gap, .5), "close_diff_bps_p90": _q(close_gap, .9),
        "minute_range_iex_over_sip_p50": _q(rng, .5),
        "volume_iex_share_p50": _q(vol, .5),
    }.items()}


def main(argv=None) -> dict:
    from .data import DataError, load_csv, provenance, record
    from .hours import regular
    ap = argparse.ArgumentParser()
    ap.add_argument("--iex-dir", required=True)
    ap.add_argument("--sip-dir", required=True)
    ap.add_argument("--symbols", default="SPY")
    a = ap.parse_args(argv)
    for folder, feed in ((a.iex_dir, "iex"), (a.sip_dir, "sip")):
        for s in a.symbols.split(","):
            path = os.path.join(folder, f"{s}.csv")
            if (record(path) or {}).get("feed", feed) != feed:
                raise DataError(f"{path} holds {record(path)['feed']} data, not {feed}")
    out = {s: {"data": {feed: provenance(os.path.join(folder, f"{s}.csv")) for folder, feed in ((a.iex_dir, "iex"), (a.sip_dir, "sip"))}} | compare(regular(load_csv(os.path.join(a.iex_dir, f"{s}.csv"), s)), regular(load_csv(os.path.join(a.sip_dir, f"{s}.csv"), s)))
           for s in a.symbols.split(",")}
    print(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    main()
