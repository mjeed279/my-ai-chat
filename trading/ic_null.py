"""The null line for rank correlations (IC) between a price *level* and the next move.

A feature such as "distance from today's open", ranked within one day against the next
move, is negatively correlated with it even when prices are a pure random walk: a level is
the sum of the moves before it, so within a finite day a high level is followed, on average,
by lower ones (the small-sample bias behind the Dickey-Fuller test). Its t-statistic against
zero is therefore meaningless. The right comparison is the IC the same code gives on prices
that have no signal. Two nulls, both seeded:

- ``random_walk``: simulated days, correlated symbols, with a volatility U-shape, volatility
  clustering, day-to-day volatility and fat tails (or none of them, ``plain=True``).
- ``sign_flip``: the study's own days with the sign of every 5-minute step flipped at random,
  the same flip for all symbols. Volatility and cross-correlation stay, direction goes. It
  rebuilds only the distance from the open; VWAP and POC need the volume at each price.

Equal values share their rank and a constant has no correlation (NaN), and a NaN never enters a null:
the comparison with it would be false and read as significance.

Version note: the null of the stored study (trials.json, run 50986179944) and the table in
trading/README.md come from `git show a8bf3c6:trading/ic_null.py`, which ranked ties by their order.

    python -m trading.ic_null            # table for the 40- and 120-day order-flow runs
"""

from __future__ import annotations

import argparse
import json
import math

import numpy as np

# measures that are price levels relative to a point of the same day: never judge them vs 0
LEVELS = ("ret_open", "vwap_dist", "poc_dist")
# the order-flow study's published 5-minute ICs (trials.json): run -> days, IC by measure
PUBLISHED = {"40-day run 50964901940": (39, {"ret_open": -0.16, "vwap_dist": -0.15, "poc_dist": -0.11}),
             "120-day run 50986179944": (118, {"ret_open": -0.14, "vwap_dist": -0.13, "poc_dist": -0.09})}
FIRST, LAST, STEP, SESSION = 15, 380, 5, 390


def _rank(x: np.ndarray) -> np.ndarray:
    _, inv, cnt = np.unique(x, return_inverse=True, return_counts=True)
    return (np.cumsum(cnt) - (cnt + 1) / 2)[inv]


def rank_ic(x, y) -> float:
    """Rank correlation; NaN when a side is constant. Missing values are refused."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    if not (np.isfinite(x).all() and np.isfinite(y).all()):
        raise ValueError("missing values in a rank correlation")
    a, b = _rank(x), _rank(y)
    if len(x) < 2 or np.ptp(a) == 0 or np.ptp(b) == 0:
        return float("nan")
    return float(np.corrcoef(a, b)[0, 1])


def random_walk(days: int = 2000, symbols: int = 3, seed: int = 0, plain: bool = False) -> dict[str, np.ndarray]:
    """Daily IC of each level measure with the next 5-minute move, on prices with no signal."""
    from .flow import volume_poc
    rng = np.random.default_rng(seed)
    x = np.linspace(-1, 1, SESSION)
    out = {k: np.empty(days) for k in LEVELS}
    for i in range(days):
        if plain:
            vol, draw = np.ones(SESSION), rng.standard_normal
        else:
            ar = np.zeros(SESSION)
            e = 0.12 * rng.standard_normal(SESSION)
            for k in range(1, SESSION):
                ar[k] = 0.97 * ar[k - 1] + e[k]
            vol = (0.7 + 0.9 * x ** 2) * np.exp(ar) * rng.lognormal(0, 0.4)
            draw = lambda n: rng.standard_t(4, n) / math.sqrt(2)  # noqa: E731  unit variance
        common = draw(SESSION)
        X = {k: [] for k in LEVELS}
        Y = []
        for _ in range(symbols):
            r = 3e-4 * vol * (0.92 * common + 0.39 * draw(SESSION))
            p = 100 * np.exp(np.concatenate([[0.0], np.cumsum(r)]))
            px = (p[:-1] + p[1:]) / 2
            v = (1 + 2 * x ** 2) * rng.lognormal(0, 0.4, SESSION)
            mt = {"vol": v, "dollars": v * px, "open_px": 100.0}
            for m in range(FIRST, LAST + 1, STEP):
                X["ret_open"].append(p[m] / 100 - 1)
                X["vwap_dist"].append(p[m] / (mt["dollars"][:m].sum() / v[:m].sum()) - 1)
                X["poc_dist"].append(p[m] / volume_poc(mt, m) - 1)
                Y.append(p[m + STEP] / p[m] - 1)
        for k in LEVELS:
            out[k][i] = rank_ic(X[k], Y)
    return out


def interval(daily: np.ndarray, days: int, draws: int = 5000, seed: int = 1) -> tuple[float, float, float]:
    """Mean null IC and the 5-95 % range of the average over ``days`` days."""
    if not np.isfinite(daily).all():
        raise ValueError("missing values in a null distribution")
    rng = np.random.default_rng(seed)
    m = rng.choice(daily, size=(draws, days)).mean(axis=1)
    return float(daily.mean()), float(np.quantile(m, 0.05)), float(np.quantile(m, 0.95))


def sign_flip(d, draws: int = 200, seed: int = 0) -> dict | None:
    """Null for ``ret_open`` on the study's own rows (columns date, symbol, minute, ret_open,
    move_5). Returns the null mean, its 5-95 % range and how often it is at or below the
    observed IC."""
    rng = np.random.default_rng(seed)
    days = []
    for _, g in d[["date", "symbol", "minute", "ret_open", "move_5"]].dropna().groupby("date"):
        if len(g) > 20:
            p = g.pivot(index="minute", columns="symbol", values=["ret_open", "move_5"]).sort_index().dropna()
            if len(p) > 10 and np.ptp(p["ret_open"].to_numpy(float)) > 0 and p["move_5"].to_numpy(float).any():      # a flat day has no rank
                days.append((p["ret_open"].to_numpy(float), p["move_5"].to_numpy(float)))
    if len(days) < 3:
        return None
    obs = np.mean([rank_ic(a.ravel(), y.ravel()) for a, y in days])
    null = np.empty(draws)
    for j in range(draws):
        ics = []
        for a, y in days:
            s = rng.choice((-1.0, 1.0), size=(len(y) + 1, 1))
            fy = y * s[1:]
            lvl = a[:1] * s[:1] + np.vstack([np.zeros((1, y.shape[1])), np.cumsum(fy, axis=0)[:-1]])
            ics.append(rank_ic(lvl.ravel(), fy.ravel()))
        null[j] = np.mean(ics)
    if not (np.isfinite(obs) and np.isfinite(null).all()):
        raise ValueError("missing values in a null distribution")
    return {"observed": round(float(obs), 4), "null_mean": round(float(null.mean()), 4),
            "null_p05": round(float(np.quantile(null, .05)), 4), "null_p95": round(float(np.quantile(null, .95)), 4),
            "p_at_or_below": round(float((null <= obs).mean()), 4), "days": len(days)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=2000)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    sims = {"plain": random_walk(a.days, plain=True), "realistic": random_walk(a.days)}
    res = {}
    print(f"{'run':<26} {'measure':<10} {'published':>9} {'null':<10} {'mean':>7} {'5%':>7} {'95%':>7}  inside")
    for run, (n, ics) in PUBLISHED.items():
        for k, ic in ics.items():
            for name, sim in sims.items():
                mu, lo, hi = interval(sim[k], n)
                res[f"{run}|{k}|{name}"] = {"published": ic, "mean": round(mu, 4), "p05": round(lo, 4), "p95": round(hi, 4)}
                print(f"{run:<26} {k:<10} {ic:>9.2f} {name:<10} {mu:>7.3f} {lo:>7.3f} {hi:>7.3f}  {lo <= ic <= hi}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
