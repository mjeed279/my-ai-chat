"""Round 2 of learning: the target is what a share does apart from the common movements, for the night, the day or five days.

    python -m discovery.learn2 --panel P --part 0/6 --last 2021-12-31 --out out        (3 targets x ridge, trees)"""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.risk import Neutral
from discovery.round2 import books

TARGETS, MODELS = ("night", "day", "open5"), ("ridge", "trees")


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("part", "0/6"), ("last", "2021-12-31"), ("out", "out"), ("first", 2)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    i = int(a.part.split("/")[0])
    target, model = [(h, m) for h in TARGETS for m in MODELS][i]
    horizon = 5 if target == "open5" else 1
    p, t0 = G.Panel(a.panel, last=a.last), time.time()
    m, q = S.Market(p), Neutral(p)
    T, N = p.ret.shape
    move = m.move["open"] if target == "open5" else m.move[target]
    ahead = sum(np.vstack([move[k:], np.zeros((k, N), np.float32)]) for k in range(horizon))
    y = np.take_along_axis(ahead, q.idx, 1) / q.vol
    y = np.where(q.ok, np.clip(y, -8, 8), 0)
    y -= np.einsum("tnk,tk->tn", q.Q, np.einsum("tnk,tn->tk", q.Q, y))
    y = np.clip(y, -5, 5) / 3
    ti, pi = np.nonzero(q.ok)
    ni, y = q.idx[ti, pi], y[ti, pi].astype(np.float32)
    X = np.empty((len(ti), len(G.NAMES)), np.float16)
    for k, name in enumerate(G.NAMES):
        X[:, k] = np.nan_to_num(G.crank(p.prim(name), p.universe)[ti, ni])
        p._memo.clear()
    print(f"{X.shape} in {time.time() - t0:.0f} s", flush=True)
    years, pred = np.array([d[:4] for d in p.days]), np.full((T, N), np.nan, np.float32)
    for year in sorted(set(years[260:]))[a.first:]:
        first = int(np.flatnonzero(years == year)[0])
        tr, te = np.flatnonzero(ti < first - horizon - 2), np.flatnonzero(years[ti] == year)
        if model == "ridge":
            K = X.shape[1]
            A, b = np.zeros((K, K)), np.zeros(K)
            for j in range(0, len(tr), 200000):
                x = X[tr[j:j + 200000]].astype(np.float32)
                A += x.T @ x
                b += x.T @ y[tr[j:j + 200000]]
            c = np.linalg.solve(A + 0.02 * len(tr) * np.eye(K), b).astype(np.float32)
            f = np.concatenate([X[te[j:j + 200000]].astype(np.float32) @ c for j in range(0, len(te), 200000)])
        else:
            from catboost import CatBoostRegressor
            c = CatBoostRegressor(iterations=500, depth=6, learning_rate=0.03, l2_leaf_reg=50, subsample=0.4, rsm=0.25, bootstrap_type="Bernoulli", random_seed=1, thread_count=-1, verbose=False)
            c.fit(X[tr].astype(np.float32), y[tr])
            f = c.predict(X[te].astype(np.float32))
            if year == sorted(set(years))[-1]:
                print("weights of the parts:", sorted(zip(np.round(c.get_feature_importance(), 1).tolist(), G.NAMES))[::-1][:15])
        pred[ti[te], ni[te]] = f
        print(f"{model} {target} {year}: correlation {np.corrcoef(f, y[te])[0, 1]:.4f}, {time.time() - t0:.0f} s", flush=True)
    sig, start = G.crank(pred, p.universe), int(np.flatnonzero(np.isfinite(pred).any(1))[0])
    days, rows, series = p.days[start:-2], [], []
    ys = np.array([d[:4] for d in days])
    for tail in (0.0, 0.8, 0.9, 0.95):
        w0 = q.weights(sig, tail)
        for hold, spans in (("open", (1, 3, 5, 10, 21)), ("day", (1,)), ("night", (1,))):
            for span in spans:
                g, fee, turn = (x[start:-2] for x in books(m, S.smooth(w0, span), hold))
                for times in (0, 1, 2):
                    x = g - fee * times
                    rows.append({"model": model, "target": target, "tail": tail, "hold": hold, "span": span, "costs": times, "bps": round(float(1e4 * x.mean()), 3), "t": round(S.tstat(x), 2), "sharpe": round(float(x.mean() / x.std() * 252 ** .5), 2),
                                 "turnover": round(float(turn.mean()), 3), "years": {str(z): round(float(1e4 * x[ys == z].mean()), 2) for z in sorted(set(ys))}})
                    series.append(x.astype(np.float32))
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, f"learn2-{i}.npz"), days=days, net=np.stack(series))
    with open(os.path.join(a.out, f"learn2-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)
    for r in sorted([r for r in rows if r["costs"] == 1], key=lambda r: -r["t"])[:8]:
        print(r)


if __name__ == "__main__":
    main()
