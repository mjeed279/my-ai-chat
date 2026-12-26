"""Round 3: learned on, and paid at, the official auction prices. Signals of the evening t; the day from the opening to the closing
auction of t+1, the night from there to the opening auction of t+2. New blocks from the auctions themselves.

    python -m discovery.learn3 --panel P --part 0/6 --last 2021-12-31 --out out      (day, night) x (trees seeds 1, 2 / deeper)
Writes the predictions too, so that the book can be built without fitting again."""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.risk import Neutral

JOBS = [("day", 6, 1), ("night", 6, 1), ("day", 6, 2), ("night", 6, 2), ("day", 4, 1), ("night", 4, 1)]


class Auctions:
    def __init__(self, path, p):
        z = np.load(path)
        n = len(p.days)
        assert (z["days"][:n] == p.days).all() and (z["names"] == p.names).all()
        self.ao, self.ac, self.vo, self.vc = (z[k][:n] for k in ("ao", "ac", "vo", "vc"))
        for a, b in ((self.ao, p.o), (self.ac, p.c)):
            a[~(np.abs(a / b - 1) < 0.2)] = np.nan                           # a print 20 % away from the tape is an error of the record
        f = lambda x: np.vstack([x[1:], np.full((1, x.shape[1]), np.nan, np.float32)])                  # noqa: E731
        self.day = self.ac / self.ao - 1
        self.night = self.ao / G.lag(self.ac, 1) - 1
        self.move = {"day": np.nan_to_num(f(self.day)), "night": np.nan_to_num(f(f(self.night)))}
        self.can = {"day": np.isfinite(f(self.day)), "night": np.isfinite(f(self.ac))}
        for m in self.move.values():
            m[np.abs(m) > 1] = 0
        lv = lambda x: np.log(x + 1)                                                                      # noqa: E731
        self.blocks = {"a_day1": self.day, "a_night1": self.night, "a_open_gap": p.o / self.ao - 1, "a_vo": lv(self.vo) - lv(p.adv), "a_vc": lv(self.vc) - lv(p.adv), "a_vc_shock": self.vc / G.lag(G.rmean(self.vc, 21), 1),
                       "a_vo_shock": self.vo / G.lag(G.rmean(self.vo, 21), 1), "a_vc_share21": G.rmean(self.vc, 21) / G.rmean(p.v, 21), "a_vo_share21": G.rmean(self.vo, 21) / G.rmean(p.v, 21), "a_vc_share1": self.vc / p.v,
                       "a_close_vwap": self.ac / p.w - 1, "a_open_vwap": p.w / self.ao - 1}
        for w in (3, 5, 10, 21, 63, 126, 252):
            self.blocks[f"a_day{w}"], self.blocks[f"a_night{w}"] = G.rsum(self.day, w), G.rsum(self.night, w)


def features(p, a, ti, ni, extra=None):
    names = list(G.NAMES) + list(a.blocks) + list(extra or {})
    X = np.empty((len(ti), len(names)), np.float16)
    for k, name in enumerate(names):
        x = p.prim(name) if name in G.PRIM else a.blocks[name] if name in a.blocks else extra[name]
        X[:, k] = np.nan_to_num(G.crank(x, p.universe)[ti, ni])
        p._memo.clear()
    return X, names


def target(a, q, what):
    y = np.take_along_axis(a.move[what], q.idx, 1) / q.vol
    y = np.where(q.ok, np.clip(y, -8, 8), 0)
    y -= np.einsum("tnk,tk->tn", q.Q, np.einsum("tnk,tn->tk", q.Q, y))
    return np.clip(y, -5, 5) / 3


def paid(a, w, what, bps):
    w = np.where(a.can[what], w, 0)
    g = np.abs(w).sum(1)
    return (w * a.move[what]).sum(1), 2 * g * bps * 1e-4 + g * S.SEC + np.maximum(-w, 0).sum(1) * S.BORROW * (what == "night")


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("part", "0/6"), ("last", "2021-12-31"), ("out", "out"), ("first", 2), ("iterations", 600)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    from catboost import CatBoostRegressor
    i = int(a.part.split("/")[0])
    what, depth, seed = JOBS[i]
    p, t0 = G.Panel(a.panel, last=a.last), time.time()
    au, q = Auctions(a.auctions, p), Neutral(p)
    y = target(au, q, what)
    ti, pi = np.nonzero(q.ok)
    ni, y = q.idx[ti, pi], y[ti, pi].astype(np.float32)
    fine = au.can[what][ti, ni]
    X, names = features(p, au, ti, ni)
    print(f"{X.shape} in {time.time() - t0:.0f} s", flush=True)
    years, pred = np.array([d[:4] for d in p.days]), np.full(p.ret.shape, np.nan, np.float32)
    for year in sorted(set(years[260:]))[a.first:]:
        first = int(np.flatnonzero(years == year)[0])
        tr, te = np.flatnonzero((ti < first - 4) & fine), np.flatnonzero(years[ti] == year)
        c = CatBoostRegressor(iterations=a.iterations, depth=depth, learning_rate=0.03, l2_leaf_reg=50, subsample=0.4, rsm=0.25, bootstrap_type="Bernoulli", random_seed=seed, thread_count=-1, verbose=False)
        c.fit(X[tr].astype(np.float32), y[tr])
        f = c.predict(X[te].astype(np.float32))
        pred[ti[te], ni[te]] = f
        print(f"{what} depth {depth} {year}: correlation {np.corrcoef(f, y[te])[0, 1]:.4f}, {time.time() - t0:.0f} s; " + str(sorted(zip(np.round(c.get_feature_importance(), 1).tolist(), names))[::-1][:8]), flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"pred-{what}-{depth}-{seed}.npz"), days=p.days, pred=pred.astype(np.float16))
    start = int(np.flatnonzero(np.isfinite(pred).any(1))[0])
    days, sig, rows = p.days[start:-2], G.crank(pred, p.universe), []
    ys = np.array([d[:4] for d in days])
    for tail in (0.0, 0.8, 0.9, 0.95, 0.98):
        g, one = (x[start:-2] for x in paid(au, q.weights(sig, tail), what, 1.0))
        for bps in (0, 1, 2, 3):
            x = g - (one + 2 * (bps - 1) * 1e-4 if bps else 0)
            rows.append({"what": what, "depth": depth, "seed": seed, "tail": tail, "bps_a_side": bps, "net": round(float(1e4 * x.mean()), 2), "t": round(S.tstat(x), 2), "sharpe": round(float(x.mean() / x.std() * 252 ** .5), 2), "years": {str(z): round(float(1e4 * x[ys == z].mean()), 2) for z in sorted(set(ys))}})
            print(json.dumps(rows[-1]))
    with open(os.path.join(a.out, f"learn3-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
