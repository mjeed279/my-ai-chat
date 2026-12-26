"""Is the book the same book on every machine? Development years only.   python -m discovery.converge --panel P --preds DIR
The prices of the common bets are found by 12 Newton steps. What is left of the bets, and how far is the book from the one after 200 steps?"""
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
    books = {n: J.chosen(pred, q, p, au, "day", GAMMA, TIMES, RULE, CAP, steps=n) for n in (12, 13, 50, 200, 201)}
    left = {n: np.array([np.linalg.norm(q.Q[t, q.ok[t]].T @ (w[t, q.idx[t, q.ok[t]]] * q.vol[t, q.ok[t]])) / (np.linalg.norm(w[t] ) * .03 + 1e-9) for t in on]) for n, w in books.items()}
    for n in books:
        print(json.dumps({"steps": n, "left_median": round(float(np.median(left[n])), 5), "left_p99": round(float(np.quantile(left[n], .99)), 4), "left_max": round(float(left[n].max()), 3), "days_over_1pct": int((left[n] > .01).sum())}))
    for x, y in ((12, 13), (12, 200), (50, 200), (200, 201)):
        d = np.abs(books[x][on] - books[y][on]).sum(1) / np.maximum(np.abs(books[y][on]).sum(1), 1e-9)
        print(json.dumps({"books": [x, y], "part_that_differs_median": round(float(np.median(d)), 5), "p99": round(float(np.quantile(d, .99)), 4), "max": round(float(d.max()), 3), "days_over_1pct": int((d > .01).sum()), "of": len(on), "worst": [str(p.days[on[i]]) for i in np.argsort(-d)[:5]]}))


if __name__ == "__main__":
    main()
