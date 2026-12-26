"""Before anything is learned: are all sessions there, with their prices? Dates and shares of names only; no price, no move, no result.

    python -m discovery.gate --panel P --auctions A --pre F --late L --first 2024-01-02 --last 2026-12-10 --settle 2026-12-24 --holdout ...
    python -m discovery.gate ... --first 2019-01-03 --last 2023-12-14 --settle 2023-12-29 --measure 1        (years of development only)

Leaves with 3 and INCOMPLETE if a day is missing or thinner than ``honest.LIMITS``; then no learning starts. The limits come from
``--measure``: twice the worst gap of the development sessions, half of the worst share for the prices by
09:12 (many names simply do not trade so early); 2019-08-12, a hole of the source, left out."""
import argparse
import json

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.calendar_nyse import SHORT, sessions
from discovery.honest import OLD, Incomplete, coverage, held_before, raw_prices, sample


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False)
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
    r = raw_prices(p, z["auctions"], z["pre"], z["late"])                                 # what the ledger and the model read, from the same lines
    if a.measure:
        at, rows, on = {str(d): i for i, d in enumerate(p.days)}, [], []
        for d in sessions(a.first, a.last):
            i = at[d]
            if d != "2019-08-12":
                rows.append((d, str(p.days[i - 1]), coverage(i - 1, i, p.universe, r) | {OLD: held_before(i, on, p.universe, r["opening auctions"])}))
            on.append(i - 1)
        limits = {}
        for k in rows[0][2]:
            v = sorted((x[2][k], x[0]) for x in rows if not (k == "prices at 15:33" and x[1] in SHORT))
            limits[k] = round(v[0][0] / 2 if k == "prices by 09:12" else 1 - 2 * (1 - v[0][0]), 3)
            print(json.dumps({"coverage": k, "lowest": [(round(x, 4), d) for x, d in v[:6]], "median": round(v[len(v) // 2][0], 4), "limit": limits[k]}))
        print("LIMITS = " + json.dumps(limits))
        return
    on, plan = sample(a.first, a.last, a.settle, p.days, None, p.universe, r, tuple(a.known.split(",")) if a.known else ())
    print(json.dumps({"gate": "OPEN", "sessions": len(plan), "first": str(plan[0]), "last": str(plan[-1]), "to_settle": len([d for d in sessions(a.last, a.settle) if d > a.last])}))


if __name__ == "__main__":
    main()
