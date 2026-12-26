"""Funds within the day, learned. The shares' lesson (``midday``): the learner sees something, but less than the spread; a fund's spread is a tenth of it.

    python -m discovery.fundday --panel P --half H --part 0/2 --last 2021-12-31 --out out        (0: the fund's own move; 1: its move beside the others)

At the end of each half hour, for each of some sixty funds: what it, its peers and the big markets did so far. Learned: from the middle of the next
half hour to the close, in units of the fund's usual day. One model for all funds and hours. Costs a side: half a cent or half a bp, the dearer, and
a tenth of the volatility times the root of our share of the half hour; then all of it twice."""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.etfs import GROUPS
from discovery.intraday import FEATURES, Half
from discovery.joint import best

HOURS = tuple(range(0, 11))


def main(argv=None):
    ap = argparse.ArgumentParser(allow_abbrev=False)
    for k, d in (("panel", ""), ("half", "data/half.npz"), ("more", ""), ("part", "0/2"), ("last", "2021-12-31"), ("out", "out"), ("iterations", 600)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    from catboost import CatBoostRegressor
    beside, t0 = int(a.part.split("/")[0]), time.time()
    if a.more:                                                                             # the later years are in a file of their own, funds only
        x, y = (np.load(f) for f in (a.half, a.more))
        assert (x["days"] == y["days"]).all()
        keep, late = [j for j, c in enumerate(x["cols"]) if c in set(y["cols"])], x["days"] >= "2022"
        to = [int(np.flatnonzero(y["cols"] == x["cols"][j])[0]) for j in keep]
        a.half = os.path.join(os.path.dirname(a.half), "joined.npz")
        np.savez(a.half, days=x["days"], names=x["names"][keep], cols=x["cols"][keep], **{k: np.where(late[:, None, None], y[k][:, :, to], x[k][:, :, keep]) for k in "ocv"})
    h = Half(a.panel, a.half, a.last)
    names, p = np.array([str(x) for x in np.load(a.half)["names"]]), h.p
    g = np.flatnonzero(np.isin(names, sorted({s for v in GROUPS.values() for s in v})))
    names, T, n = names[g], len(h.days), len(g)
    team = np.zeros((n, n), np.float32)                                                  # who is a peer of whom
    for v in GROUPS.values():
        x = np.isin(names, v).astype(np.float32)
        team = np.maximum(team, np.outer(x, x))
    ret, raw = p.ret[:, h.cols[g]], p.raw[:, h.cols[g]]
    vol, cents = G.lag(G.rstd(ret, 20), 1), G.lag(np.maximum(.005 / raw, .5e-4), 1)
    month = G.lag(G.rstd(ret, 126), 1)
    big = [int(np.flatnonzero(names == s)[0]) for s in ("SPY", "IWM", "TLT", "HYG", "GLD", "EEM", "QQQ", "USO") if s in names]
    daily = {f"d{w}": G.lag(G.rsum(ret, w), 1) / (vol * w ** .5) for w in (1, 2, 5, 21, 63, 252)} | {"calm": vol / month, "vol": vol, "slot": np.repeat(np.arange(n, dtype=np.float32)[None], T, 0)}
    week = np.array([(np.datetime64(d) - np.datetime64("2016-01-04")).astype(int) % 7 for d in h.days], np.float32)
    end = h.c[:, 12][:, g]
    X, Y, M, at, names_x = [], [], [], [], None
    for k in HOURS:
        entry = (h.o[:, k + 1][:, g] + h.c[:, k + 1][:, g]) / 2
        move = end / entry - 1
        ok = np.isfinite(move) & (np.nan_to_num(vol) > 1e-4) & np.isfinite(h.c[:, k][:, g]) & (np.abs(np.nan_to_num(move)) < .3)
        f = {s: h.feature(s, k)[:, g] for s in FEATURES}
        left = ((12 - k) / 13) ** .5
        x = dict(daily)
        for s, v in f.items():
            x[s] = v / vol if s in ("night", "sofar", "since_close", "last", "last2", "first", "without_last", "vwap", "gap_kept") or s.startswith(("same_", "rest_")) else v
        for s in ("night", "sofar", "since_close", "last", "volume"):
            v = np.where(np.isfinite(x[s]), x[s], 0)
            here = np.isfinite(x[s]).astype(np.float32)
            x["peers_" + s] = x[s] - (v @ team) / np.maximum(here @ team, 1)
            x["all_" + s] = np.repeat((v.sum(1) / np.maximum(here.sum(1), 1))[:, None], n, 1)
        for b in big:
            for s in ("night", "sofar", "last"):
                x[f"{names[b]}_{s}"] = np.repeat(x[s][:, [b]], n, 1)
        x["hour"], x["weekday"] = np.full((T, n), k, np.float32), np.repeat(week[:, None], n, 1)
        y = np.clip(np.nan_to_num(move / vol) / left, -5, 5)
        if beside:
            y = y - np.where(ok, y, 0).sum(1, keepdims=True) / np.maximum(ok.sum(1, keepdims=True), 1)
        names_x = list(x)
        ti, ni = np.nonzero(ok)
        X.append(np.column_stack([np.clip(np.nan_to_num(v[ti, ni]), -50, 50) for v in x.values()]).astype(np.float32))
        Y.append(y[ti, ni])
        at.append(np.column_stack([ti, np.full(len(ti), k), ni]))
        M.append((move, ok, h.vol[:, k + 1][:, g], left))
    X, Y, at = np.concatenate(X), np.concatenate(Y).astype(np.float32), np.concatenate(at)
    print(f"{X.shape}, {n} funds, in {time.time() - t0:.0f} s", flush=True)
    part = np.array([f"{d[:4]}.{(int(d[5:7]) - 1) // 6}" for d in h.days])
    pred, seen = np.full((T, 13, n), np.nan, np.float32), sorted(set(part[np.unique(at[:, 0])]))
    for s in seen[3:]:
        first = int(np.flatnonzero(part == s)[0])
        tr, te, f = at[:, 0] < first - 1, part[at[:, 0]] == s, 0
        for depth, seed in ((6, 1), (4, 2), (5, 3)):
            c = CatBoostRegressor(iterations=a.iterations, depth=depth, learning_rate=.03, l2_leaf_reg=100, subsample=.4, rsm=.25, bootstrap_type="Bernoulli", random_seed=seed, thread_count=-1, verbose=False)
            c.fit(X[tr], Y[tr])
            f = f + c.predict(X[te]) / 3
        pred[at[te, 0], at[te, 1], at[te, 2]] = f
        print(f"{s}: correlation {np.corrcoef(f, Y[te])[0, 1]:.4f}, {time.time() - t0:.0f} s; " + str(sorted(zip(np.round(c.get_feature_importance(), 1).tolist(), names_x))[::-1][:6]), flush=True)
    d = np.flatnonzero(np.isfinite(pred).any((1, 2)))
    ys, sum1, sum2 = np.array([z[:4] for z in h.days[d]]), 0, 0

    def tell(name, x, x2, more):
        print(json.dumps({"kind": "beside" if beside else "own", "hour": name, **more, "net": round(1e4 * x.mean(), 2), "t": round(S.tstat(x), 2), "net2": round(1e4 * x2.mean(), 2), "t2": round(S.tstat(x2), 2),
                          "years2": {str(z): round(1e4 * x2[ys == z].mean(), 2) for z in sorted(set(ys))}}), flush=True)
    for k in HOURS:
        move, ok, bar, left = M[k]
        net, net2, gross = [], [], []
        for t in d:
            j = np.isfinite(pred[t, k]) & ok[t]
            if j.sum() < 5:
                net.append(0), net2.append(0), gross.append(0)
                continue
            v = vol[t, j].astype(float) * left
            e = pred[t, k, j].astype(float) * v
            fee = np.nan_to_num(cents[t, j], nan=1e-3).astype(float) + S.SEC / 2
            push = .1 * v * 2 * np.sqrt(1e5 / np.maximum(np.nan_to_num(bar[t, j]), 1e5))
            B = np.column_stack([1 / v]) * .01 if beside else np.zeros((len(v), 1))                    # beside: as much sold as bought
            w = best(e, v, B, 2 * 2 * fee, 2 * push, 30 * v * v, np.ones(len(v), bool), np.ones(len(v), bool), .25)
            w = w / max(1., np.abs(w).sum())
            s = np.abs(w)
            cost = (2 * s * fee + push * s ** 1.5).sum()
            r = (w * move[t, j]).sum()
            net.append(r - cost), net2.append(r - 2 * cost), gross.append(s.sum())
        x, x2 = np.array(net), np.array(net2)
        sum1, sum2 = sum1 + x / len(HOURS), sum2 + x2 / len(HOURS)
        tell(k, x, x2, {"gross": round(float(np.mean(gross)), 2)})
    tell("all, a part each", sum1, sum2, {})
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"fund-{beside}.npz"), days=h.days, names=names, pred=pred.astype(np.float16))


if __name__ == "__main__":
    main()
