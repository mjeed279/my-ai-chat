"""One part of the screen: every signal of the list on the training years only.

    python -m discovery.screen --panel data/panel.npz --part 0/12 --n 6000 --seed 1 --last 2021-12-31 --out out

Refuses a panel cut that reaches the years kept back (``score.HOLDOUT``)."""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", None), ("part", "0/1"), ("n", 6000), ("seed", 1), ("last", "2021-12-31"), ("out", "out"), ("limit", 0)):
        ap.add_argument("--" + k, default=d, type=type(d) if d is not None else str)
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    i, n = map(int, a.part.split("/"))
    todo = sorted(G.names(a.n, a.seed)[i::n], key=lambda s: s.split("|")[0])
    todo = todo[:a.limit] if a.limit else todo
    p = G.Panel(a.panel, last=a.last)
    m, start = S.Market(p), 260                                 # the first year only warms up
    years = np.array([d[:4] for d in p.days[start:-2]])
    os.makedirs(a.out, exist_ok=True)
    rows, series, t0 = [], [], time.time()
    for k, name in enumerate(todo):
        sig = G.signal(p, name)
        if np.isfinite(sig[start:]).sum(1).mean() < 100:
            rows.append({"name": name, "skipped": "too few stocks"})
            continue
        w0 = S.weights(sig)
        for hold, spans in S.HOLDS.items():
            for span in spans:
                g, fee, turn = m.pnl(S.smooth(w0, span), hold)
                g, fee, turn = g[start:-2], fee[start:-2], turn[start:-2]
                t = S.tstat(g)
                net = np.sign(t) * g - fee
                rows.append({"name": name, "hold": hold, "span": span, "sign": int(np.sign(t)), "gross_bps": round(float(1e4 * abs(g.mean())), 3), "t_gross": round(abs(t), 2), "net_bps": round(float(1e4 * net.mean()), 3),
                             "t_net": round(S.tstat(net), 2), "sharpe_net": round(float(net.mean() / (net.std() + 1e-12) * 252 ** .5), 2), "turnover": round(float(turn.mean()), 3),
                             "years_up": int(sum(net[years == y].mean() > 0 for y in sorted(set(years)))), "years": len(set(years))})
                series.append(net.astype(np.float32) if rows[-1]["t_net"] > 1.5 else None)
        if k % 50 == 0:
            print(f"{k}/{len(todo)} {time.time() - t0:.0f} s", flush=True)
    keep = [j for j, x in enumerate([r for r in rows if "hold" in r]) if series[j] is not None]
    np.savez_compressed(os.path.join(a.out, f"screen-{i}.npz"), days=p.days[start:-2], index=np.array(keep), net=np.stack([series[j] for j in keep]) if keep else np.zeros((0, 1)))
    with open(os.path.join(a.out, f"screen-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
