"""From predictions to a book that an account of 100,000 dollars could hold: only names whose expected move is worth the fee.

    python -m discovery.book --panel P --auctions A --preds DIR --last 2021-12-31 --out out

Expected move of a share = prediction x 3 x its volatility (the model's own unit). A name is traded when that is over ``edge`` bp;
equal risk per name, at most ``cap`` of the equity in one, gross at most 1, neutral to the common movements. Every number is told
at 0, 1, 2 and 3 bp a side, by year, for longs and shorts, without the best 1 % of days and of trades, and by liquidity."""
import argparse
import glob
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.learn3 import Auctions
from discovery.risk import Neutral


def told(x, days):
    ys, eq = np.array([d[:4] for d in days]), np.cumsum(x)
    return {"bps": round(float(1e4 * x.mean()), 2), "t": round(S.tstat(x), 2), "sharpe": round(float(x.mean() / (x.std() + 1e-12) * 252 ** .5), 2), "annual_pct": round(float(100 * x.mean() * 252), 1), "drawdown_pct": round(float(100 * (np.maximum.accumulate(eq) - eq).max()), 1),
            "without_best_1pct_days": round(float(1e4 * np.sort(x)[:-max(1, len(x) // 100)].sum() / len(x)), 2), "years": {str(y): round(float(1e4 * x[ys == y].mean()), 2) for y in sorted(set(ys))}}


def weights(pred, q, p, edge, cap=0.02, sides="both"):
    """T x N. The hedge against the common bets is spread over the traded names only."""
    T = len(pred)
    out = np.zeros(pred.shape, np.float32)
    for t in np.flatnonzero(np.isfinite(pred).any(1)):
        n = q.ok[t]
        j, v = q.idx[t, n], q.vol[t, n]
        e = np.nan_to_num(pred[t, j]) * 3 * v * 1e4
        on = np.abs(e) > edge
        if on.sum() < 20:
            continue
        s, A = np.where(on, np.sign(e), 0)[on], q.Q[t, n][on]
        k, _ = np.linalg.qr(A)
        s = s - k @ (k.T @ s) if on.sum() > 3 * A.shape[1] else s - A[:, :2] @ np.linalg.lstsq(A[:, :2], s, rcond=None)[0]
        s = np.where(np.sign(s) == np.sign(e[on]), s, 0)                                    # never against its own prediction
        w = s / v[on]
        if sides != "both":
            w = np.maximum(w, 0) if sides == "long" else np.minimum(w, 0)
        w /= max(np.abs(w).sum(), 1e-9)
        out[t, j[on]] = np.clip(w, -cap, cap)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("preds", ""), ("part", ""), ("last", "2021-12-31"), ("first", ""), ("out", "out"), ("edges", "0,3,6,10,15,20,30")):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    au, q, rows = Auctions(a.auctions, p), Neutral(p), []
    for what in ("day", "night"):
        files = sorted(glob.glob(os.path.join(a.preds, "**", f"pred-{what}-*.npz"), recursive=True))
        pred = np.mean([np.load(f)["pred"][:len(p.days)].astype(np.float32) for f in files], 0)
        on = np.flatnonzero(np.isfinite(pred).any(1) & (p.days >= (a.first or "0")))
        k = on[on < len(p.days) - 2]
        for edge in map(float, a.edges.split(",")):
            w = weights(pred, q, p, edge)
            w = np.where(au.can[what], w, 0)
            one = w * au.move[what]
            gross, short = np.abs(w).sum(1), np.maximum(-w, 0).sum(1) * S.BORROW * (what == "night")
            r = {"what": what, "edge": edge, "models": len(files), "names_a_day": round(float((w[k] != 0).sum(1).mean()), 1), "gross": round(float(gross[k].mean()), 2), "bps_of_traded": round(float(1e4 * one[k].sum() / (gross[k].sum() + 1e-9)), 2)}
            for bps in (0, 1, 2, 3):
                r[f"at_{bps}"] = told((one.sum(1) - gross * (2 * bps * 1e-4 + S.SEC * (bps > 0)) - short * (bps > 0))[k], p.days[k])
            trades = np.sort(one[k][w[k] != 0])
            r["without_best_1pct_trades_bps_of_traded"] = round(float(1e4 * trades[:-max(1, len(trades) // 100)].sum() / (gross[k].sum() + 1e-9)), 2)
            for side, m in (("long", w > 0), ("short", w < 0), ("rank<300", (w != 0) & (p.place < 300)), ("rank300-1000", (w != 0) & (p.place >= 300))):
                r[side + "_bps_of_traded"] = round(float(1e4 * one[k][m[k]].sum() / (np.abs(w[k])[m[k]].sum() + 1e-9)), 2)
            v = au.vo if what == "day" else au.vc
            share = np.abs(w[:-1]) * 1e5 / np.maximum(v[1:], 1)
            r["share_of_auction_p50_p99"] = [round(float(x), 5) for x in np.nanquantile(share[k[:-1]][w[k[:-1]] != 0], [.5, .99])] if (w[k] != 0).any() else None
            rows.append(r)
            print(json.dumps(r), flush=True)
    os.makedirs(a.out, exist_ok=True)
    json.dump(rows, open(os.path.join(a.out, "book.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
