"""Before anything is learned: are all sessions there, with their prices? Dates and shares of names only; no price, no move, no result.

    python -m discovery.gate --panel P --auctions A --pre F --late L --first 2024-01-02 --last 2026-12-10 --settle 2026-12-24 --holdout ...
    python -m discovery.gate ... --first 2019-01-03 --last 2023-12-14 --settle 2023-12-29 --measure 1        (years of development only)

Leaves with 3 and INCOMPLETE if a day is missing or thinner than ``honest.LIMITS``; then no learning starts. The limits come from
``--measure``: twice the worst gap of the development sessions for the auctions, the 15:33 prices and the universe, half of the worst share
for the prices by 09:12 (many names simply do not trade so early); 2019-08-12, a hole of the source, left out."""
import argparse
import json

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.calendar_nyse import SHORT, sessions
from discovery.honest import Incomplete, coverage, raw_prices, sample


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("pre", "data/pre.npz"), ("late", "data/late.npz"), ("first", "2019-01-03"), ("last", "2023-12-14"), ("settle", "2023-12-29"), ("known", ""), ("holdout", ""), ("measure", ""), ("preds", ""), ("out", "")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    judged = max(a.last, a.settle) >= S.HOLDOUT
    if judged and (a.holdout != "opened-once-after-the-review" or a.measure):
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.settle)
    n, z = len(p.days), {}
    for k in ("auctions", "pre", "late"):
        f = np.load(getattr(a, k))
        if len(f["days"]) < n or not (f["days"][:n] == p.days).all() or not (f["names"] == p.names).all():
            raise Incomplete(f"{k}: other days or names than the panel")
        z[k] = f
    r = raw_prices(p, z["auctions"], z["pre"], z["late"])                                 # what the ledger pays, from the same lines
    opened, closed, morning, late = r["opened"], r["closed"], r["morning"], r["late"]
    if a.measure:
        at, rows = {str(d): i for i, d in enumerate(p.days)}, []
        for d in sessions(a.first, a.last):
            if d != "2019-08-12":
                rows.append((d, str(p.days[at[d] - 1]), coverage(at[d] - 1, at[d], p.universe, opened, closed, morning, late)))
        for k in rows[0][2]:
            v = sorted((r[2][k], r[0]) for r in rows if not (k == "prices at 15:33" and r[1] in SHORT))
            print(json.dumps({"coverage": k, "lowest": [(round(x, 4), d) for x, d in v[:6]], "median": round(v[len(v) // 2][0], 4), "limit": round(v[0][0] / 2 if k == "prices by 09:12" else 1 - 2 * (1 - v[0][0]), 3)}))
        return
    on, plan = sample(a.first, a.last, a.settle, p.days, None, p.universe, opened, closed, morning, tuple(a.known.split(",")) if a.known else (), late)
    print(json.dumps({"gate": "OPEN", "sessions": len(plan), "first": str(plan[0]), "last": str(plan[-1]), "to_settle": len([d for d in sessions(a.last, a.settle) if d > a.last])}))


if __name__ == "__main__":
    main()
