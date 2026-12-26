"""Try to break the day book: another record of the prices, other sizes, worse shorts, a day late, names mixed up, its best names away.

    python -m discovery.stress --panel P --auctions A --preds DIR --first 2019-01-01 --last 2021-12-31 --out out

The book is fixed: predictions averaged, ``joint.chosen(day, gamma 100, costs counted twice, no_ssr, at most 2 % in a name)``, whole shares, 100,000 dollars."""
import argparse
import json
import os

import numpy as np

from discovery import book as B
from discovery import joint as J
from discovery import score as S
from discovery import signals as G
from discovery.learn3 import Auctions
from discovery.risk import Neutral

GAMMA, TIMES, RULE, EQUITY, CAP = 100.0, 2.0, "no_ssr", 1e5, 0.02             # v3 (v1: 50 and 0.02; v2: 100 and 0.01)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("last", "2021-12-31"), ("first", ""), ("out", "out"), ("pre", "data/pre.npz")):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    au, q = Auctions(a.auctions, p), Neutral(p)
    pred, models = J.read(a.preds, "day", len(p.days))
    on = np.flatnonzero(np.isfinite(pred).any(1) & (p.days >= (a.first or "0")))
    k = on[on < len(p.days) - 2]
    seen = J.morning_price(p, a.pre)
    zero, rows, vol = np.zeros_like(p.ret), [], G.rstd(p.ret, 63)

    def tell(name, w, paid=None, equity=EQUITY, extra=0.0, keep=None):
        """``extra``: a further cost a side, in parts of a day's volatility."""
        real = au.paid["day"]
        if paid is not None:
            au.paid["day"] = paid
        d, n, _ = J.real_orders(p, au, w, zero, equity, seen)
        g, c, _ = J.account(p, au, d, n, equity)
        c = c + 2 * (np.abs(d) * np.nan_to_num(vol, nan=.05)).sum(1) * extra
        r = {"test": name, "names": round(float((d[k] != 0).sum(1).mean()), 1), "gross": round(float(np.abs(d[k]).sum(1).mean()), 2), "net": round(float(d[k].sum(1).mean()), 3), "cost_bps_a_side": round(float(1e4 * c[k].sum() / (2 * np.abs(d[k]).sum() + 1e-9)), 2),
             "before": B.told(g[k], p.days[k]), "real": B.told((g - c)[k], p.days[k]), "double": B.told((g - 2 * c)[k], p.days[k])}
        if keep is not None:
            r |= keep(d, au.paid["day"])
        au.paid["day"] = real
        rows.append(r)
        print(json.dumps(r), flush=True)
        return d, (g - c)

    def anatomy(d, paid):
        one = d * paid
        lo = lambda m: [round(float(1e4 * one[k][m[k]].sum() / len(k)), 2), round(float(1e4 * one[k][m[k]].sum() / (np.abs(d[k])[m[k]].sum() + 1e-9)), 1)]      # noqa: E731   bps of the account a day, bps of what was traded
        by_name = np.sort(one[k].sum(0))[::-1]
        beta = np.nan_to_num(np.clip(p.beta(126), -1, 4), nan=1)
        g, spy = one.sum(1)[k], np.nan_to_num(au.paid["day"][k][:, np.flatnonzero(p.names == "SPY")[0]])
        return {"longs": lo(d > 0), "shorts": lo(d < 0), "rank": {f"{x}-{y}": lo((d != 0) & (p.place >= x) & (p.place < y)) for x, y in ((0, 100), (100, 300), (300, 600), (600, 1001))}, "volatility_pct": {f"{x}-{y}": lo((d != 0) & (vol >= x / 100) & (vol < y / 100)) for x, y in ((0, 2), (2, 3), (3, 4.5), (4.5, 7), (7, 99))},
                "price": {f"{x}-{y}": lo((d != 0) & (p.raw >= x) & (p.raw < y)) for x, y in ((0, 10), (10, 30), (30, 100), (100, 1e6))}, "share_of_best_10_names": round(float(by_name[:10].sum() / one[k].sum()), 3), "names_that_won": round(float((by_name > 0).sum() / (by_name != 0).sum()), 3),
                "beta_expected": round(float((d * beta)[k].sum(1).mean()), 3), "correlation_with_SPY": round(float(np.corrcoef(g, spy)[0, 1]), 3), "worst_day_pct": round(float(100 * g.min()), 2), "days_up": round(float((g > 0).mean()), 3), "weekday_bps": {str(i): round(float(1e4 * g[(np.arange(len(k)) % 5) == i].mean()), 1) for i in range(5)}}
    book = J.chosen(pred, q, p, au, "day", GAMMA, TIMES, RULE, CAP)
    first, net = tell("the book", book, keep=anatomy)
    tell("only calm shorts", J.chosen(pred, q, p, au, "day", GAMMA, TIMES, "calm_shorts", CAP))
    tell("only the 300 most traded", J.chosen(pred, q, p, au, "day", GAMMA, TIMES, "liquid", CAP))
    nxt = lambda x: np.vstack([x[1:], np.full((1, x.shape[1]), np.nan, np.float32)])                        # noqa: E731
    tell("the tape's opening and closing prices", book, paid=np.nan_to_num(nxt(p.c / p.o - 1)))
    tell("bought at the average of the first price and the day's average", book, paid=np.nan_to_num(nxt(au.ac / ((au.ao + p.w) / 2) - 1)))
    tell("bought at the day's average price", book, paid=np.nan_to_num(nxt(au.ac / p.w - 1)))
    tell("2 % of a day's volatility more a side", book, extra=.02)
    tell("5 % of a day's volatility more a side", book, extra=.05)
    for e in (25e3, 5e5, 2e6):
        tell(f"account of {e:.0f}", J.chosen(pred, q, p, au, "day", GAMMA, TIMES, RULE, CAP, equity=e), equity=e)
    late = np.vstack([np.full((1, pred.shape[1]), np.nan, np.float32), pred[:-1]])
    tell("a day late", J.chosen(late, q, p, au, "day", GAMMA, TIMES, RULE, CAP))
    r, mixed = np.random.default_rng(0), pred.copy()
    for t in on:
        j = np.flatnonzero(np.isfinite(pred[t]))
        mixed[t, j] = pred[t, r.permutation(j)]
    tell("names mixed up", J.chosen(mixed, q, p, au, "day", GAMMA, TIMES, RULE, CAP))
    won = (first * au.paid["day"])[k].sum(0)
    less = pred.copy()
    less[:, np.argsort(-won)[:25]] = np.nan
    tell("without its 25 best names of all", J.chosen(less, q, p, au, "day", GAMMA, TIMES, RULE, CAP))
    less = pred.copy()
    less[:, np.argsort(-won)[:25]] = less[:, np.argsort(won)[:25]] = np.nan
    tell("without its 25 best and its 25 worst names", J.chosen(less, q, p, au, "day", GAMMA, TIMES, RULE, CAP))
    for part in (.05, .2):                                                                  # nobody lends a part of the most volatile shorts
        z = book.copy()
        z[(z < 0) & (r.random(z.shape) < part * np.nan_to_num(vol) / .045)] = 0
        tell(f"{part:.0%} of the shorts refused, more of the volatile", z)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "stress.npz"), days=p.days[k], net=net[k], weights=first[k].astype(np.float32), gains=(first * au.paid["day"])[k].astype(np.float32), wish=book[k].astype(np.float32))
    json.dump({"models": models, "rows": rows}, open(os.path.join(a.out, "stress.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
