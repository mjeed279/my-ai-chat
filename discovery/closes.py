"""Nothing but closing auctions: bought and sold there, held 1, 3, 5 or 10 sessions, decided at 15:48 with the price of 15:33.

    python -m discovery.closes --panel P --auctions A --pre F --late L --part i/4 --last 2023-12-14 --out out

One side a name and a stay costs one auction, not two, and what stays is not sold and bought again. The share's own part of the move (``target``
of learn3) is learned by half years from the past only. Each day's wish gets 1/h of the account; the book is the sum of the last h wishes,
and only its change is traded. Costs as in ``joint``: 1 bp and the push, fees, 3 % a year for shorts; then doubled."""
import argparse
import json
import os

import numpy as np

from discovery import joint as J
from discovery import score as S
from discovery import signals as G
from discovery.learn3 import Auctions, alone_blocks, features, late_blocks, morning_blocks, target
from discovery.risk import Neutral

HOLD = (1, 3, 5, 10)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("pre", "data/pre.npz"), ("late", "data/late.npz"), ("part", "0/4"), ("last", "2023-12-14"), ("out", "out"), ("iterations", 500), ("longer", 0)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    from catboost import CatBoostRegressor
    from discovery.honest import told
    h = ((21, 63) if a.longer else HOLD)[int(a.part.split("/")[0])]
    p = G.Panel(a.panel, last=a.last)
    au, q, T = Auctions(a.auctions, p), Neutral(p), len(p.days)
    f = lambda x, k: np.vstack([x[k:], np.full((k, x.shape[1]), np.nan, np.float32)])                        # noqa: E731
    close = np.where(np.isfinite(au.ac), au.ac, p.c)
    move = f(close, 1 + h) / f(au.ac, 1) - 1                                                                # row t: from the close of t+1
    known = np.isfinite(move)
    au.move["cc"] = np.clip(np.nan_to_num(move), -1, 1) / h ** .5
    y = target(au, q, "cc")
    ti, pi = np.nonzero(q.ok)
    ni, y = q.idx[ti, pi], y[ti, pi].astype(np.float32)
    fine = known[ti, ni]
    extra = morning_blocks(a.pre, p, au, "night", 2) | late_blocks(a.late, p, au)
    extra |= alone_blocks(p, au, q, extra, a.late)
    X, names = features(p, au, ti, ni, extra)
    half = np.array([f"{d[:4]}.{(int(d[5:7]) - 1) // 6}" for d in p.days])
    pred = np.full(p.ret.shape, np.nan, np.float32)
    for s in sorted(x for x in set(half) if x >= "2019"):
        first = int(np.flatnonzero(half == s)[0])
        tr, te = np.flatnonzero((ti < first - 4 - h) & fine), np.flatnonzero(half[ti] == s)
        out = 0
        for depth, seed in ((6, 1), (4, 1)):
            c = CatBoostRegressor(iterations=a.iterations, depth=depth, learning_rate=0.03, l2_leaf_reg=50, subsample=0.4, rsm=0.25, bootstrap_type="Bernoulli", random_seed=seed, thread_count=-1, verbose=False)
            c.fit(X[tr].astype(np.float32), y[tr])
            out = out + c.predict(X[te].astype(np.float32)) / 2
        pred[ti[te], ni[te]] = out
        print(f"{h} sessions, {s}: correlation {np.corrcoef(out, y[te])[0, 1]:.4f} " + str(sorted(zip(np.round(c.get_feature_importance(), 1).tolist(), names))[::-1][:6]), flush=True)
    step = np.nan_to_num(np.clip(f(close, 2) / f(close, 1) - 1, -1, 3))                                        # what a position held at the close of t+1 earns to the next
    sig = np.nan_to_num(np.clip(G.rstd(p.ret, 63), .005, .3), nan=.05)
    on = np.flatnonzero(np.isfinite(pred).any(1) & (np.arange(T) < T - 3))
    days, rows, nets = p.days[on + 1], [], []
    for gamma in (30.0, 100.0):
        for times in (1.0, 2.0):
            w = J.chosen(pred * h ** .5, q, p, au, "night", gamma * h ** .5, times, "no_ssr", .02, 1e5 / h) / h
            pos, held = np.zeros_like(w), np.zeros(w.shape[1], np.float32)
            for t in range(on[0], T - 2):
                want = w[max(on[0], t - h + 1):t + 1].sum(0)
                pos[t] = held = np.where(np.isfinite(au.ac[t + 1]), want, held)                          # no closing auction: nothing changes hands
            d = np.abs(np.diff(pos, axis=0, prepend=np.zeros((1, w.shape[1]), np.float32)))
            fee = (d * (1e-4 + .1 * sig * np.sqrt(d * 1e5 / np.maximum(np.nan_to_num(f(au.vc, 1), nan=1e4), 1e4)))).sum(1) + d.sum(1) * S.SEC / 2 + np.maximum(-pos, 0).sum(1) * S.BORROW
            g = (pos * step).sum(1)
            r = {"hold": h, "gamma": gamma, "costs_counted": times, "gross": round(float(np.abs(pos[on]).sum(1).mean()), 2), "turnover": round(float(d[on].sum(1).mean()), 2), "before": told(g[on], days), "real": told((g - fee)[on], days), "double": told((g - 2 * fee)[on], days)}
            rows.append(r)
            nets.append((g - fee)[on])
            print(json.dumps(r), flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"closes-{h}.npz"), days=days, net=np.array(nets))


if __name__ == "__main__":
    main()
