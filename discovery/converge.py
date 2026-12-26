"""Is the book the same book on every machine? Development years only.   python -m discovery.converge --panel P --preds DIR
The best book is searched from the start used and from two others far away: is it one book, and what is left of the common bets?"""
import argparse
import json

import numpy as np

from discovery import joint as J
from discovery import signals as G
from discovery.honest import CAP, GAMMA, RULE, TIMES, predictions
from discovery.learn3 import Auctions
from discovery.risk import Neutral


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("last", "2023-12-14"), ("out", "")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    assert a.last < "2024"
    p = G.Panel(a.panel, last=a.last)
    au, q, pred = Auctions(a.auctions, p), Neutral(p), predictions(a.preds, "discovery/manifest.json", p.days)
    on = np.flatnonzero(np.isfinite(pred).any(1))
    far = lambda size: lambda t, n: np.random.default_rng([size, int(t)]).normal(0, size / 100, n)                          # noqa: E731
    books = {n: J.chosen(pred, q, p, au, "day", GAMMA, TIMES, RULE, CAP, start=x) for n, x in (("zero", None), ("near", far(1)), ("far", far(30)))}
    left = {n: np.array([np.abs(q.Q[t, q.ok[t]].T @ (w[t, q.idx[t, q.ok[t]]].astype(float) * q.vol[t, q.ok[t]])).max() for t in on]) for n, w in books.items()}
    for n in books:
        print(json.dumps({"start": n, "left_max": float(left[n].max()), "empty_days": int((np.abs(books[n][on]).sum(1) == 0).sum()), "gross_lowest": np.sort(np.abs(books[n][on]).sum(1))[:12].round(4).tolist()}))
    for x, y in (("zero", "near"), ("zero", "far")):
        d = np.abs(books[x][on] - books[y][on]).sum(1) / np.maximum(np.abs(books[y][on]).sum(1), 1e-9)
        print(json.dumps({"books": [x, y], "part_that_differs_median": float(np.median(d)), "p99": float(np.quantile(d, .99)), "max": float(d.max()), "days_over_1pct": int((d > .01).sum()), "of": len(on), "worst": [str(p.days[on[i]]) for i in np.argsort(-d)[:5]]}))


if __name__ == "__main__":
    main()
