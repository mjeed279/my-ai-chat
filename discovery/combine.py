"""From the training screen to one book, then one look at the years 2022 and 2023.

    python -m discovery.combine --panel P --screen DIR --out out

1. What passes in training after costs, corrected for all tests: Benjamini-Hochberg on the net t (two-sided for the chosen sign).
2. The strongest first, none that moves with a chosen one by more than ``MAX_CORR``.
3. Equal weights and equal risk: the book is the mean of the members' weights, and costs are paid on the netted trades.
4. Validation 2022-2023, the members alone and the book, with single and double costs. Nothing is chosen by it but yes or no.
The years from ``score.HOLDOUT`` are not opened here."""
import argparse
import glob
import json
import math
import os

import numpy as np

from discovery import score as S
from discovery import signals as G

MAX_CORR, MOST, FDR, LAST = 0.5, 40, 0.05, "2023-12-31"


def load(folder):
    rows, nets, days = [], [], None
    for f in sorted(glob.glob(os.path.join(folder, "**", "screen-*.jsonl"), recursive=True)):
        r = [x for x in map(json.loads, open(f)) if "hold" in x]
        z = np.load(f.replace(".jsonl", ".npz"))
        days = z["days"]
        for j, s in zip(z["index"], z["net"]):
            r[j]["net"] = s
        rows += r
    return rows, days


def bh(rows, fdr):
    """The best that Benjamini-Hochberg lets through; the sign was chosen on the same data, so every p counts twice."""
    p = sorted((math.erfc(r["t_net"] / math.sqrt(2)) if r["t_net"] > 0 else 1.0, i) for i, r in enumerate(rows))
    cut = max((k for k, (x, _) in enumerate(p, 1) if x <= fdr * k / len(rows)), default=0)
    return [rows[i] for _, i in p[:cut]]


def pick(rows):
    out = []
    for r in sorted(rows, key=lambda r: -r["t_net"]):
        if "net" in r and all(abs(np.corrcoef(r["net"], q["net"])[0, 1]) < MAX_CORR for q in out):
            out.append(r)
        if len(out) == MOST:
            break
    return out


def told(x, days, name):
    if not len(x):
        return {"name": name}
    eq = np.cumsum(x)
    return {"name": name, "bps": round(float(1e4 * x.mean()), 3), "t": round(S.tstat(x), 2), "sharpe": round(float(x.mean() / (x.std() + 1e-12) * 252 ** .5), 2),
            "drawdown_pct": round(float(100 * (np.maximum.accumulate(eq) - eq).max()), 2), "without_best_1pct_bps": round(float(1e4 * np.sort(x)[:-max(1, len(x) // 100)].sum() / len(x)), 3),
            "years": {y: round(float(1e4 * x[np.array([d[:4] for d in days]) == y].mean()), 2) for y in sorted({d[:4] for d in days})}}


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k in ("panel", "screen", "out", "part"):
        ap.add_argument("--" + k, default="")
    a = ap.parse_args(argv)
    rows, _ = load(a.screen)
    passed = bh(rows, FDR)
    chosen = pick(passed)
    res = {"tests": len(rows), "passed_bh": len(passed), "chosen": [{k: v for k, v in r.items() if k != "net"} for r in chosen], "by_hold": {}}
    print(json.dumps({"tests": len(rows), "t_gross_over_4": sum(r["t_gross"] > 4 for r in rows), "net_positive": sum(r["net_bps"] > 0 for r in rows), "passed_bh": len(passed), "chosen": len(chosen)}))
    for r in sorted(rows, key=lambda r: -r["t_net"])[:25]:
        print({k: v for k, v in r.items() if k != "net"})
    if chosen:
        p = G.Panel(a.panel, last=LAST)
        one, two = S.Market(p), S.Market(p, 2.0)
        v = np.flatnonzero(p.days[:-2] >= "2022-01-01")
        for hold in S.HOLDS:
            book, mine = 0, [r for r in chosen if r["hold"] == hold]
            for r in mine:
                w = r["sign"] * S.smooth(S.weights(G.signal(p, r["name"])), r["span"])
                g, fee, _ = one.pnl(w, hold)
                r["validation"] = told((g - fee)[v], p.days[v], r["name"])
                book = book + w
                print("member", json.dumps(r["validation"]))
            if mine:
                book = book / np.maximum(np.abs(book).sum(1, keepdims=True), 1e-9)
                for label, m in (("costs x1", one), ("costs x2", two)):
                    g, fee, turn = m.pnl(book, hold)
                    for span, k in (("training", np.arange(260, v[0])), ("validation", v)):
                        x = told((g - fee)[k], p.days[k], f"{hold} book of {len(mine)}, {label}, {span}")
                        x["turnover"] = round(float(turn[k].mean()), 3)
                        res["by_hold"][x["name"]] = x
                        print("BOOK", json.dumps(x))
        res["chosen"] = [{k: v for k, v in r.items() if k != "net"} for r in chosen]
    os.makedirs(a.out or ".", exist_ok=True)
    json.dump(res, open(os.path.join(a.out or ".", "combine.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
