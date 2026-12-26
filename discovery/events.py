"""What happens after a filing, an insider's trade or a burst of short selling: books of events, hedged with the common movements.

    python -m discovery.events --panel P --auctions A --news F --part 0/1 --last 2021-12-31 --out out

An event is known before the opening of t+1. A share enters there and stays 1, 3, 5, 10, 21 or 63 sessions (or only the first day, or the
first night). Equal risk per event, a day's names at most 1/20 each. The return is what is left after beta, sector-like factors and
size (the same residual as the learner's). Costs by liquidity (spread) for multi-day books; 1 bp a side for one-day books in the auctions."""
import argparse
import itertools
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.learn3 import Auctions, news_blocks
from discovery.risk import Neutral


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("news", "data/news.npz"), ("part", "0/1"), ("last", "2021-12-31"), ("out", "out")):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    p = G.Panel(a.panel, last=a.last)
    au, q, f, start = Auctions(a.auctions, p), Neutral(p), news_blocks(a.news, p), 261
    T, N = p.ret.shape
    late = lambda x, k: np.vstack([x[k:], np.zeros((k, N), x.dtype)])                                     # noqa: E731

    def residual(move):
        """The part of tomorrow's move that the common movements do not explain, T x N."""
        y = np.take_along_axis(move, q.idx, 1) / q.vol
        y = np.where(q.ok, np.clip(y, -12, 12), 0)
        y -= np.einsum("tnk,tk->tn", q.Q, np.einsum("tnk,tn->tk", q.Q, y))
        out = np.zeros((T, N), np.float32)
        t, k = np.nonzero(q.ok)
        out[t, q.idx[t, k]] = (y * q.vol)[t, k]
        return out
    day = residual(au.move["day"])                                                        # opening to closing auction of t+1
    night = residual(au.move["night"])                                                    # closing auction of t+1 to the opening of t+2
    one = day + night
    u, vol = p.universe, np.clip(G.rstd(p.ret, 63), .008, .15)
    ext = lambda x, c: (G.crank(x, u) > c)                                                                # noqa: E731
    e = {}
    if "n_results" in f:
        e = {"results": f["n_results"] > 0, "report": f["n_report1"] > 0, "offering": f["n_offering1"] > 0, "holder": f["n_holder1"] > 0, "late": f["n_late1"] > 0, "other8k": f["n_other8k1"] > 0}
        after = G.lag(e["results"].astype(np.float32), 1) > 0
        for name, x in (("ret", p.ret), ("night", p.night), ("day", p.day)):
            z = x / vol
            for c in (1, 2, 4):
                e[f"results_{name}_up{c}"], e[f"results_{name}_down{c}"] = after & (z > c), after & (z < -c)
        e["gapped_up_faded"], e["gapped_down_bought"] = after & (p.night / vol > 1) & (p.day < 0), after & (p.night / vol < -1) & (p.day > 0)
        e["before_results"] = (f["n_since_results"] >= 58) & (f["n_since_results"] <= 62)
        for w in (1, 5, 21):
            b, s = f[f"n_bought{w}"], f[f"n_sold{w}"]
            e[f"insider_buy{w}"], e[f"insider_buy_big{w}"], e[f"insider_sale{w}"], e[f"insider_sale_big{w}"] = b > 0, b > .01, s > 0, s > .1
            e[f"insider_cluster{w}"] = f[f"n_buyers{w}"] >= 3
    for w in (1, 3, 5, 21):
        e[f"short_much{w}"], e[f"short_little{w}"] = ext(f[f"n_short{w}"], .9), ext(-f[f"n_short{w}"], .9)
    e["short_burst"], e["short_gone"] = f["n_short_shock"] > 2, f["n_short_shock"] < -2
    for w in (1, 5, 21):
        e[f"off_much{w}"], e[f"off_little{w}"] = ext(f[f"n_off{w}"], .9), ext(-f[f"n_off{w}"], .9)
    e["off_burst"] = ext(f["n_off_new"], .95)
    when = {"": np.ones((T, N), bool), "fallen": ext(-G.rsum(p.ret, 21), .5), "risen": ext(G.rsum(p.ret, 21), .5), "large": p.place < 300, "small": p.place >= 500, "just_down": p.ret / vol < -1, "just_up": p.ret / vol > 1, "volume": p.v / G.lag(p.adv, 1) > 2}
    cost, years, rows, series = S.costs(p), np.array([d[:4] for d in p.days[start:-3]]), [], []
    for (name, x), (cond, c), hold in itertools.product(e.items(), when.items(), ("day", "night", 1, 3, 5, 10, 21, 63)):
        on = (x & c & u).astype(np.float32)
        if on[start:].sum() < 200:
            continue
        base = np.nan_to_num(on / vol)
        if isinstance(hold, str):
            w, y = base, day if hold == "day" else night
        else:
            w, y = np.nan_to_num(G.rsum(np.nan_to_num(base), hold, 0)), one
        w[:start] = 0
        g = w.sum(1, keepdims=True)
        w = w / np.maximum(g, 20 * np.nanmedian(1 / vol[u]))                                 # few names: the rest stays in cash
        r = (w * y).sum(1)
        if isinstance(hold, str):
            fee = np.abs(w).sum(1) * (2e-4 + S.SEC)
        else:
            d = np.abs(np.diff(w, axis=0, prepend=np.zeros((1, N), w.dtype)))
            fee = (d * cost).sum(1) + d.sum(1) / 2 * S.SEC
        fee = 2 * fee + np.abs(w).sum(1) * S.BORROW                                       # the hedge is as large as the book
        r, fee = r[start:-3], fee[start:-3]
        t = S.tstat(r)
        net = np.sign(t) * r - fee
        rows.append({"event": name, "when": cond, "hold": hold, "sign": int(np.sign(t)), "events": int(on[start:].sum()), "t_gross": round(abs(t), 2), "t_net": round(S.tstat(net), 2), "t_net2": round(S.tstat(net - fee), 2), "gross_in": round(float(np.abs(w[start:-3]).sum(1).mean()), 2),
                     "bps_of_traded_day": round(float(1e4 * net.sum() / (np.abs(w[start:-3]).sum() + 1e-9)), 2), "sharpe_net": round(float(net.mean() / (net.std() + 1e-12) * 252 ** .5), 2), "without_best5": round(S.tstat(np.sort(net)[:-5], 0), 2),
                     "years": {str(k): round(float(1e4 * net[years == k].mean()), 2) for k in sorted(set(years))}})
        series.append(net.astype(np.float32))
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "events.npz"), days=p.days[start:-3], net=np.stack(series))
    json.dump(rows, open(os.path.join(a.out, "events.json"), "w"))
    t = np.array([r["t_gross"] for r in rows])
    print(f"{len(rows)} books; before costs |t| over 2, 3, 4, 5: {[int((t > k).sum()) for k in (2, 3, 4, 5)]}; net over 2, 3, 4: {[sum(r['t_net'] > k for r in rows) for k in (2, 3, 4)]}")
    for key in ("t_net2", "t_gross"):
        for r in sorted(rows, key=lambda r: -r[key])[:25]:
            print(key, json.dumps(r))


if __name__ == "__main__":
    main()
