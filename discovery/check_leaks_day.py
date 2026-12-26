"""Everything the day model reads for the opening auction of t+1 must stay the same when all that comes after 09:12 of t+1 is nonsense.

    python -m discovery.check_leaks_day --panel P --auctions A --pre data/pre.npz --late data/late.npz --cut 2021-03-05

Panel, auctions, 15:33 prices: every row after t is multiplied by noise (price and raw price by the same, so that a split stays what it
is: that is announced). Morning prices: every row after t+1, and what was seen at 09:27. The risk model, the universe, the learner's own
features, the choice of the book are all made twice and compared at t. The other way round the same change at t itself must be seen."""
import argparse
import os
import tempfile

import numpy as np

from discovery import joint as J
from discovery import signals as G
from discovery.learn3 import Auctions, alone_blocks, features, morning_blocks
from discovery.risk import Neutral


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("pre", "data/pre.npz"), ("late", "data/late.npz"), ("cut", "2021-03-05"), ("part", ""), ("out", "out")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    if a.part:
        a.cut = ("2019-03-05", "2020-03-17", "2021-06-10", "2022-10-04", "2023-08-14")[int(a.part.split("/")[0])]
    files = {k: dict(np.load(getattr(a, k))) for k in ("panel", "auctions", "pre", "late")}
    days = files["panel"]["days"]
    t = int(np.searchsorted(days, a.cut))
    keep = slice(max(0, t - 700), t + 40)                                                # enough past for every window
    t -= keep.start
    seen = {}
    for name in ("true", "later poisoned", "that day poisoned"):
        rng, r = np.random.default_rng(1), t + 1 if name != "that day poisoned" else t
        z = {k: {n: (x[keep].copy() if n not in ("names", "etf", "active") else x) for n, x in f.items()} for k, f in files.items()}
        if name != "true":
            shape = z["panel"]["c"][r:].shape
            m = 2.0 ** rng.integers(-1, 2, shape).astype(np.float32)                    # powers of two: the split factor stays the same to the last bit
            for n in ("o", "h", "l", "w"):
                z["panel"][n][r:] *= m * np.exp(rng.normal(0, .1, shape)).astype(np.float32)
            for n in ("c", "raw"):
                z["panel"][n][r:] *= m
            for n in ("v", "n"):
                z["panel"][n][r:] *= np.exp(rng.normal(0, 2, shape)).astype(np.float32)
            for n in ("ao", "ac", "vo", "vc"):
                x = z["auctions"][n][r:]
                x *= (m if n[0] == "a" else 1) * np.exp(rng.normal(0, .05, x.shape)).astype(np.float32)
            for n in ("price", "dollars"):
                x = z["late"][n][r:]
                x *= np.exp(rng.normal(0, 1, x.shape)).astype(np.float32)
            for n in ("p912", "v912", "w912", "first"):
                x = z["pre"][n][r + 1:]
                x *= np.exp(rng.normal(0, 1, x.shape)).astype(np.float32)
            for n in ("p927", "v927"):
                z["pre"][n][r:] = 1.0
        with tempfile.TemporaryDirectory() as d:
            for k, f in z.items():
                np.savez(os.path.join(d, k + ".npz"), **f)
            p = G.Panel(os.path.join(d, "panel.npz"))
            au, q = Auctions(os.path.join(d, "auctions.npz"), p), Neutral(p)
            extra = morning_blocks(os.path.join(d, "pre.npz"), p, au, "day")
            extra |= alone_blocks(p, au, q, extra, os.path.join(d, "late.npz"))
            j = np.flatnonzero(p.universe[t])
            X, names = features(p, au, np.full(len(j), t), j, extra)
            fake = np.full(p.ret.shape, np.nan, np.float32)
            fake[t, j] = np.random.default_rng(3).normal(0, .12, len(p.names))[j]
            book = J.chosen(fake, q, p, au, "day", 100.0, 2.0, "no_ssr", 0.02)[t]
            seen[name] = (j, X, names, q.Q[t, q.ok[t]].copy(), book, J.morning_price(p, os.path.join(d, "pre.npz"))[t])
    j, X, names, Q, book, price = seen["true"]
    for name in ("later poisoned", "that day poisoned"):
        j2, X2, _, Q2, book2, price2 = seen[name]
        same = len(j) == len(j2) and (j == j2).all()
        bad = [n for k, n in enumerate(names) if not same or not np.array_equal(X[:, k], X2[:, k])]
        far = float(np.abs(X - X2).max()) if same else -1
        print(f"{name}: largest change {far:.5f}; universe the same {same}; {len(bad)} of {len(names)} inputs changed {bad[:12]}; risk model the same {same and np.allclose(np.abs(Q), np.abs(Q2), atol=1e-5)}; book the same {np.allclose(book, book2, atol=1e-7)} ({int((book != 0).sum())} names); prices for the shares the same {np.allclose(price, price2, equal_nan=True, rtol=1e-6)}")


if __name__ == "__main__":
    main()
