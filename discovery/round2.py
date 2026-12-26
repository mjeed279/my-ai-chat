"""Round 2: the same signals without the common bets, traded in the opening and closing auctions.

An auction has one price for buyers and sellers, so no spread is paid; 1 bp a side stands for the push of our own order and for
a price that is not quite the auction's (doubled: 2 bp). ``open`` (held for days) keeps the full spread as in round 1.
    python -m discovery.round2 --panel P --part 0/10 --n 6400 --last 2021-12-31 --out out"""
import argparse
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.risk import Neutral

AUCTION = 1e-4


def books(m, w, hold):
    """(gross, fee, turnover) a day; ``night`` and ``day`` in the auctions, ``open`` with the spread."""
    w = np.where(m.trades, w, 0)
    g, a = (w * m.move[hold]).sum(1), np.abs(w).sum(1)
    if hold == "open":
        return m.pnl(w, hold)
    return g, 2 * a * AUCTION + a * S.SEC + np.maximum(-w, 0).sum(1) * S.BORROW * (hold == "night"), 2 * a


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("part", "0/1"), ("n", 6400), ("seed", 1), ("last", "2021-12-31"), ("out", "out"), ("limit", 0)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    i, n = map(int, a.part.split("/"))
    todo = sorted(G.names(a.n, a.seed)[i::n], key=lambda s: s.split("|")[0])
    todo = todo[:a.limit] if a.limit else todo
    p, t0 = G.Panel(a.panel, last=a.last), time.time()
    m, q, start = S.Market(p), Neutral(p), 261
    print(f"risk model in {time.time() - t0:.0f} s", flush=True)
    years = np.array([d[:4] for d in p.days[start:-2]])
    rows, series = [], []
    for k, name in enumerate(todo):
        sig = G.signal(p, name)
        for tail in (0.0, 0.8):
            w0 = q.weights(sig, tail)
            for hold, spans in (("open", (1, 5, 21)), ("day", (1,)), ("night", (1,))):
                for span in spans:
                    g, fee, turn = (x[start:-2] for x in books(m, S.smooth(w0, span), hold))
                    t = S.tstat(g)
                    net = np.sign(t) * g - fee
                    rows.append({"name": name, "hold": hold, "span": span, "tail": tail, "sign": int(np.sign(t)), "gross_bps": round(float(1e4 * abs(g.mean())), 3), "t_gross": round(abs(t), 2), "net_bps": round(float(1e4 * net.mean()), 3),
                                 "t_net": round(S.tstat(net), 2), "t_net2": round(S.tstat(net - fee), 2), "sharpe_net": round(float(net.mean() / (net.std() + 1e-12) * 252 ** .5), 2), "turnover": round(float(turn.mean()), 3),
                                 "years_up": int(sum(net[years == y].mean() > 0 for y in sorted(set(years)))), "years": len(set(years))})
                    series.append(net.astype(np.float32) if rows[-1]["t_net"] > 1.5 else None)
        if k % 50 == 0:
            print(f"{k}/{len(todo)} {time.time() - t0:.0f} s", flush=True)
    os.makedirs(a.out, exist_ok=True)
    keep = [j for j, s in enumerate(series) if s is not None]
    np.savez_compressed(os.path.join(a.out, f"round2-{i}.npz"), days=p.days[start:-2], index=np.array(keep), net=np.stack([series[j] for j in keep]) if keep else np.zeros((0, 1)))
    with open(os.path.join(a.out, f"round2-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
