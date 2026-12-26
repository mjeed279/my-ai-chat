"""Not the opening auction: decided at the end of half hour k, bought during the next half hour, out in the closing auction. Learned, 600 shares.

    python -m discovery.midday --panel P --half H --auctions A --part 0/4 --last 2021-12-31 --out out        (k = 0, 1, 3, 7: 10:00, 10:30, 11:30, 13:30)

Price in: the middle of the next half hour (never the print the signal saw, so the bounce between bid and ask is not earned). Costs: the spread of
that share's size going in, 1 bp in the closing auction, a tenth of the volatility times the root of our share of the half hour and of the auction,
fees. Single rules on these bars found nothing (round 27); why again: single rules on daily data found nothing either, and the learner did."""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.intraday import FEATURES, Half
from discovery.joint import best
from discovery.learn3 import Auctions, alone_blocks
from discovery.risk import Neutral

HOURS = (0, 1, 3, 7)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("half", "data/half.npz"), ("auctions", "data/auctions.npz"), ("part", "0/4"), ("last", "2021-12-31"), ("out", "out"), ("iterations", 700)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    from catboost import CatBoostRegressor
    k, t0 = HOURS[int(a.part.split("/")[0])], time.time()
    h = Half(a.panel, a.half, a.last)
    p, cols = h.p, h.cols
    au, q = Auctions(a.auctions, p), Neutral(p)
    T, n = h.o.shape[0], len(cols)
    entry = (h.o[:, k + 1] + h.c[:, k + 1]) / 2
    out = au.ac[:, cols] * (p.raw / p.c)[:, cols]
    out = np.where(np.isfinite(out), out, h.c[:, 12])
    move = out / entry - 1
    fine = h.mask & np.isfinite(h.c[:, k]) & np.isfinite(entry) & np.isfinite(move) & (np.abs(np.nan_to_num(move)) < .5)
    slot = np.full(len(p.names), -1)
    slot[cols] = np.arange(n)
    A, vol = np.zeros((T, n, q.Q.shape[2]), np.float32), np.full((T, n), np.nan, np.float32)                   # the bets known the evening before
    for t in range(q.start + 1, T):
        on = q.ok[t - 1]
        s = slot[q.idx[t - 1, on]]
        A[t, s[s >= 0]], vol[t, s[s >= 0]] = q.Q[t - 1, on][s >= 0], q.vol[t - 1, on][s >= 0]
    ok = fine & np.isfinite(vol)
    y = np.full((T, n), np.nan, np.float32)
    for t in np.flatnonzero(ok.sum(1) > 100):
        j = ok[t]
        v, B = np.clip(move[t, j] / vol[t, j], -8, 8).astype(float), A[t, j].astype(float)
        y[t, j] = np.clip(v - B @ np.linalg.solve(B.T @ B + 1e-6 * np.eye(B.shape[1]), B.T @ v), -5, 5) / 3
    ok &= np.isfinite(y)
    blocks = {f: h.feature(f, k) for f in FEATURES}
    for f in ("night", "sofar", "since_close", "last", "first", "vwap"):
        blocks["v_" + f] = blocks[f] / vol
    blocks |= {"d_" + f: h.t(p.prim(f)) for f in G.NAMES if f in G.PRIM}
    blocks |= {"d_" + f: h.t(x) for f, x in (au.blocks | alone_blocks(p, au, q, {}, "")).items()}
    ti, ni = np.nonzero(ok)
    X = np.empty((len(ti), len(blocks)), np.float16)
    for i, x in enumerate(blocks.values()):
        X[:, i] = np.nan_to_num(G.crank(np.where(ok, x, np.nan).astype(np.float32), ok)[ti, ni])
    print(f"after half hour {k}: {X.shape} in {time.time() - t0:.0f} s", flush=True)
    names, yy = list(blocks), y[ti, ni]
    part = np.array([f"{d[:4]}.{(int(d[5:7]) - 1) // 6}" for d in p.days])
    pred, seen = np.full((T, n), np.nan, np.float32), sorted(set(part[np.unique(ti)]))
    for s in seen[3:]:
        first = int(np.flatnonzero(part == s)[0])
        tr, te = ti < first - 1, np.flatnonzero(part[ti] == s)
        f = 0
        for depth, seed in ((6, 1), (4, 1), (5, 2)):
            c = CatBoostRegressor(iterations=a.iterations, depth=depth, learning_rate=.03, l2_leaf_reg=50, subsample=.4, rsm=.25, bootstrap_type="Bernoulli", random_seed=seed, thread_count=-1, verbose=False)
            c.fit(X[tr].astype(np.float32), yy[tr])
            f = f + c.predict(X[te].astype(np.float32)) / 3
        pred[ti[te], ni[te]] = f
        print(f"{s}: correlation {np.corrcoef(f, yy[te])[0, 1]:.4f}, {time.time() - t0:.0f} s; " + str(sorted(zip(np.round(c.get_feature_importance(), 1).tolist(), names))[::-1][:6]), flush=True)
    usual_bar, usual_close = h.vol[:, k + 1], G.lag(G.rmean(au.vc, 21), 1)[:, cols]
    d, days = np.flatnonzero(np.isfinite(pred).any(1)), p.days
    ssr = h.t(np.asarray(p.l / G.lag(p.c, 1) - 1 < -.1, np.float32)) == 1                                       # fell 10 % yesterday: not sold short
    for gamma, times in ((100., 1.), (100., 2.), (30., 2.)):
        net, net2, gross, count = [], [], [], []
        for t in d:
            j = np.isfinite(pred[t])
            v, e = vol[t, j].astype(float), pred[t, j].astype(float) * 3 * vol[t, j]
            now = np.nan_to_num(np.minimum(h.night[t, j], 0) + blocks["sofar"][t, j])
            c = np.nan_to_num(h.cost[t, j], nan=5e-4) + 1e-4 + S.SEC
            m = .1 * v * (np.sqrt(1e5 / np.maximum(np.nan_to_num(usual_bar[t, j]), 1e5)) + np.sqrt(1e5 / np.maximum(np.nan_to_num(usual_close[t, j]), 1e5)))
            w = best(e, v, A[t, j].astype(float), times * c, times * m, gamma * v * v, np.ones(len(v), bool), ~ssr[t, j] & (now > -.09), .02)
            w = w / max(1., np.abs(w).sum())
            g, s = (w * move[t, j]).sum(), np.abs(w)
            real = (s * c + m * s ** 1.5).sum()
            net.append(g - real), net2.append(g - 2 * real), gross.append(s.sum()), count.append((s > 0).sum())
        x, x2, ys = np.array(net), np.array(net2), np.array([z[:4] for z in days[d]])
        print(json.dumps({"after_half_hour": k, "gamma": gamma, "costs_counted": times, "net": round(1e4 * x.mean(), 2), "t": round(S.tstat(x), 2), "net2": round(1e4 * x2.mean(), 2), "t2": round(S.tstat(x2), 2), "gross": round(float(np.mean(gross)), 2), "names": round(float(np.mean(count))),
                          "years": {str(z): round(1e4 * x[ys == z].mean(), 2) for z in sorted(set(ys))}, "years2": {str(z): round(1e4 * x2[ys == z].mean(), 2) for z in sorted(set(ys))}}), flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"mid-{k}.npz"), days=days, cols=cols, pred=pred.astype(np.float16))


if __name__ == "__main__":
    main()
