"""Within the day: known at the end of half hour k, bought and sold at the open of the next one, out later the same day,
at the close or at the next open. The 600 most traded shares of the month; half the spread paid twice.

    python -m discovery.intraday --panel P --half H --part 0/12 --last 2021-12-31 --out out"""
import argparse
import itertools
import json
import os
import time

import numpy as np

from discovery import score as S
from discovery import signals as G

DAILY = ("mom5", "mom21", "mom252_21", "vol21", "ret1", "night1", "day1", "high_near252", "max21", "volume_shock1", "tug21", "residual5", "illiq21", "clv1", "range1")
OPS = ("alone", "product", "where_high", "where_low", "blend", "contrast")


class Half:
    def __init__(self, panel, half, last):
        p, z = G.Panel(panel, last=last), np.load(half)
        n, self.cols = len(p.days), z["cols"]
        assert (z["days"][:n] == p.days).all()
        self.p, self.days = p, p.days
        self.o, self.c, self.v = z["o"][:n], z["c"][:n], z["v"][:n]
        t = lambda x: G.lag(x[:, self.cols], 1)                                         # known the evening before          # noqa: E731
        self.mask = t(p.universe.astype(np.float32)) == 1
        self.mask &= (t(p.place.astype(np.float32)) < 600) & np.isfinite(self.o[:, 0])
        self.cost = t(S.costs(p))
        self.night = p.night[:, self.cols]                                               # known at the open
        self.next_open = 1 + np.nan_to_num(G.lag(p.night[:, self.cols][::-1], 1)[::-1])        # from the close to the next open
        with np.errstate(all="ignore"):
            self.bar = self.c / self.o - 1
            self.vol = G.lag(G.rmean(self.v.reshape(n, -1), 20), 1).reshape(self.v.shape)         # until yesterday
        self.t, self.memo = t, {}

    def feature(self, name, k):
        """Everything here uses bars 0..k of today and earlier days only."""
        c, o, v = self.c, self.o, self.v
        if name.startswith("d:"):
            if name not in self.memo:
                self.memo[name] = self.t(self.p.prim(name[2:]))
            return self.memo[name]
        if name == "night":
            return self.night
        if name == "sofar":
            return c[:, k] / o[:, 0] - 1
        if name == "since_close":
            return (1 + self.night) * c[:, k] / o[:, 0] - 1
        if name == "last":
            return self.bar[:, k]
        if name == "last2":
            return c[:, k] / o[:, max(0, k - 1)] - 1
        if name == "first":
            return self.bar[:, 0]
        if name == "without_last":
            return o[:, k] / o[:, 0] - 1
        if name == "vwap":
            return c[:, k] / (np.nansum(c[:, :k + 1] * v[:, :k + 1], 1) / np.nansum(v[:, :k + 1], 1)) - 1
        if name == "place":
            hi, lo = np.nanmax(np.maximum(c, o)[:, :k + 1], 1), np.nanmin(np.minimum(c, o)[:, :k + 1], 1)
            return (c[:, k] - lo) / (hi - lo + 1e-9)
        if name == "volume":
            return np.nansum(v[:, :k + 1], 1) / np.nansum(self.vol[:, :k + 1], 1)
        if name == "volume_last":
            return v[:, k] / self.vol[:, k]
        if name == "gap_kept":
            return np.sign(self.night) * (c[:, k] / o[:, 0] - 1)
        w = int(name.split("_")[1])
        if name.startswith("same_"):                                                    # what the coming half hour did on the last w days
            return G.lag(G.rmean(self.bar[:, min(k + 1, 12)], w), 1)
        if name.startswith("rest_"):                                                    # what the rest of the day did
            return G.lag(G.rmean(c[:, 12] / o[:, min(k + 1, 12)] - 1, w), 1)
        if name.startswith("usualvol_"):
            return self.vol[:, min(k + 1, 12)] / np.nansum(self.vol, 1)
        raise KeyError(name)


FEATURES = ["night", "sofar", "since_close", "last", "last2", "first", "without_last", "vwap", "place", "volume", "volume_last", "gap_kept",
            "same_5", "same_20", "same_40", "rest_5", "rest_20", "usualvol_20"] + ["d:" + d for d in DAILY]
MOVES = ["night", "sofar", "since_close", "last", "last2", "first", "without_last", "vwap", "place", "same_5", "same_20", "same_40", "rest_20", "d:ret1", "d:mom5", "d:residual5", "d:tug21"]


def plans():
    """(half hour, exit, idea). Exits: after 1 or 3 half hours, the close, the next open."""
    ideas = [(a, "alone", "") for a in FEATURES] + [(a, op, b) for a in MOVES for b in FEATURES if a != b for op in OPS[1:4]] + [(a, op, b) for a, b in itertools.combinations(MOVES, 2) for op in OPS[4:]]
    return [(k, x, i) for k in (0, 1, 3, 6, 9, 11) for x in ("+1", "+3", "close", "next") for i in ideas if not (k == 11 and x in ("+1", "+3"))]


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("half", "data/half.npz"), ("part", "0/1"), ("last", "2021-12-31"), ("out", "out"), ("limit", 0)):
        ap.add_argument("--" + k, default=d, type=type(d))
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    i, n = map(int, a.part.split("/"))
    h, todo = Half(a.panel, a.half, a.last), {}
    for k, x, idea in plans():
        todo.setdefault((k, idea), []).append(x)
    todo = list(todo.items())[i::n]
    todo = todo[:a.limit] if a.limit else todo
    start = 260
    years = np.array([d[:4] for d in h.days[start:-2]])
    rows, series, t0 = [], [], time.time()
    for j, ((k, (one, op, two)), exits) in enumerate(todo):
        with np.errstate(all="ignore"):
            r1 = G.crank(h.feature(one, k), h.mask)
            if op != "alone":
                r2 = G.crank(h.feature(two, k), h.mask)
                r1 = G.crank({"product": r1 * r2, "blend": r1 + r2, "contrast": r1 - r2, "where_high": np.where(r2 > 1 / 3, r1, np.nan), "where_low": np.where(r2 < -1 / 3, r1, np.nan)}[op], h.mask)
            entry = h.o[:, k + 1]
            for x in exits:
                out = h.c[:, min(12, k + int(x))] if x[0] == "+" else h.c[:, 12] * (h.next_open if x == "next" else 1)
                move = np.nan_to_num(out / entry - 1)
                move[np.abs(move) > 1] = 0
                for tail in (0.0, 0.8):
                    w = np.where(np.isfinite(entry) & (np.abs(r1) >= tail), np.nan_to_num(r1), 0)
                    up, down = np.maximum(w, 0), np.maximum(-w, 0)
                    w = (up / np.maximum(up.sum(1, keepdims=True), 1e-9) - down / np.maximum(down.sum(1, keepdims=True), 1e-9)) / 2
                    w[(up.sum(1) == 0) | (down.sum(1) == 0)] = 0
                    g = (w * move).sum(1)[start:-2]
                    fee = (2 * (np.abs(w) * np.nan_to_num(h.cost)).sum(1) + S.SEC + (S.BORROW / 2 if x == "next" else 0))[start:-2]
                    t = S.tstat(g)
                    net = np.sign(t) * g - fee
                    rows.append({"name": f"{one}|{op}|{two}", "after": k, "exit": x, "tail": tail, "sign": int(np.sign(t)), "gross_bps": round(float(1e4 * abs(g.mean())), 3), "t_gross": round(abs(t), 2),
                                 "net_bps": round(float(1e4 * net.mean()), 3), "t_net": round(S.tstat(net), 2), "sharpe_net": round(float(net.mean() / (net.std() + 1e-12) * 252 ** .5), 2),
                                 "years_up": int(sum(net[years == y].mean() > 0 for y in sorted(set(years)))), "years": len(set(years))})
                    series.append(net.astype(np.float32) if rows[-1]["t_net"] > 1.5 else None)
        if j % 100 == 0:
            print(f"{j}/{len(todo)} {time.time() - t0:.0f} s", flush=True)
    os.makedirs(a.out, exist_ok=True)
    keep = [j for j, s in enumerate(series) if s is not None]
    np.savez_compressed(os.path.join(a.out, f"intraday-{i}.npz"), days=h.days[start:-2], index=np.array(keep), net=np.stack([series[j] for j in keep]) if keep else np.zeros((0, 1)))
    with open(os.path.join(a.out, f"intraday-{i}.jsonl"), "w") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


if __name__ == "__main__":
    main()
