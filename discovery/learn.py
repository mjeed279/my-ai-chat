"""All building blocks together: a ridge and boosted trees learn the coming return of a share against the others, year by year.

Fitted on the years before, with a gap as long as the horizon; each year is predicted by a model that never saw it.
    python -m discovery.learn --panel P --part 0/6 --last 2021-12-31 --out out        (parts: 3 horizons x 2 models)"""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G

HORIZONS, MODELS, SPANS = (1, 5, 21), ("ridge", "trees"), (1, 3, 5, 10, 21)


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("part", "0/6"), ("last", "2021-12-31"), ("out", "out"), ("every", 2)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    i = int(a.part.split("/")[0])
    horizon, model = [(h, m) for h in HORIZONS for m in MODELS][i]
    p = G.Panel(a.panel, last=a.last)
    m, t0 = S.Market(p), time.time()
    T, N = p.ret.shape
    use = np.zeros((T, N), bool)
    use[260:] = p.universe[260:]
    ti, ni = np.nonzero(use)
    X = np.empty((len(ti), len(G.NAMES)), np.float16)
    for k, name in enumerate(G.NAMES):
        X[:, k] = np.nan_to_num(G.crank(p.prim(name), p.universe)[ti, ni])
        p._memo.clear()
    print(f"{X.shape} features in {time.time() - t0:.0f} s", flush=True)
    ahead = sum(np.vstack([m.move["open"][k:], np.zeros((k, N), np.float32)]) for k in range(horizon))           # open t+1 to open t+1+horizon
    y = np.nan_to_num(G.crank(np.where(use, ahead, np.nan), use)[ti, ni])
    years = np.array([d[:4] for d in p.days])
    pred = np.full((T, N), np.nan, np.float32)
    for year in sorted(set(years[260:]))[2:]:
        first = int(np.flatnonzero(years == year)[0])
        tr = np.flatnonzero((ti < first - horizon - 1) & (ti % a.every == 0))
        te = np.flatnonzero(years[ti] == year)
        A = X[tr].astype(np.float32)
        if model == "ridge":
            c = np.linalg.solve(A.T @ A + 0.01 * len(tr) * np.eye(A.shape[1], dtype=np.float32), A.T @ y[tr])
            f = np.concatenate([X[te[j:j + 200000]].astype(np.float32) @ c for j in range(0, len(te), 200000)])
        else:
            from catboost import CatBoostRegressor
            c = CatBoostRegressor(iterations=400, depth=6, learning_rate=0.04, l2_leaf_reg=30, subsample=0.5, rsm=0.3, bootstrap_type="Bernoulli", random_seed=1, thread_count=-1, verbose=False)
            c.fit(A, y[tr])
            f = c.predict(X[te].astype(np.float32))
        pred[ti[te], ni[te]] = f
        print(f"{model} {horizon} days, {year}: rank correlation {np.corrcoef(f, y[te])[0, 1]:.4f}, {time.time() - t0:.0f} s", flush=True)
    sig, start = G.crank(pred, p.universe), int(np.flatnonzero(np.isfinite(pred).any(1))[0])
    days, rows, series = p.days[start:-2], [], []
    ys = np.array([d[:4] for d in days])
    for kind in ("rank", "tails"):
        w0 = S.weights(sig if kind == "rank" else np.where(np.abs(sig) > 0.8, sig, np.where(np.isfinite(sig), 0, np.nan)))
        for hold in S.HOLDS:
            for span in SPANS:
                g, fee, turn = (x[start:-2] for x in m.pnl(S.smooth(w0, span), hold))
                for times in (1, 2):
                    x = g - fee * times
                    rows.append({"model": model, "horizon": horizon, "kind": kind, "hold": hold, "span": span, "costs": times, "gross_bps": round(float(1e4 * g.mean()), 3), "t_gross": round(S.tstat(g), 2), "net_bps": round(float(1e4 * x.mean()), 3),
                                 "t_net": round(S.tstat(x), 2), "sharpe_net": round(float(x.mean() / x.std() * 252 ** .5), 2), "turnover": round(float(turn.mean()), 3), "years": {z: round(float(1e4 * x[ys == z].mean()), 2) for z in sorted(set(ys))}})
                    series.append(x.astype(np.float32))
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"learn-{i}.npz"), days=days, net=np.stack(series))
    with open(os.path.join(a.out, f"learn-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    for r in sorted(rows, key=lambda r: -r["t_net"])[:8]:
        print(r)


if __name__ == "__main__":
    main()
