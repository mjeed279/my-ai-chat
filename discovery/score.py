"""What a signal would have earned, after costs, with orders that could have been sent.

A signal known at the close of t is traded at the open of t+1 (``open``: held from open to open), or only for that day
(``day``: open to close), or from the close of t+1 to the next open (``night``). Weights: rank minus mean, gross 1, dollar-neutral;
``long`` the best tenth minus nothing. ``span`` smooths the weights and saves turnover. Costs per side by liquidity, SEC fee,
3 % a year for every share sold short. Everything is per dollar of gross exposure and day.
"""
import numpy as np

HOLDS = {"open": (1, 5, 21), "day": (1, 5), "night": (1, 5)}
SIDE_BPS = ((100, 1.5), (300, 2.5), (600, 4.0), (1000, 7.0), (10 ** 9, 15.0))
SEC, BORROW = 0.21e-4, 0.03 / 252
HOLDOUT = "2024-01-01"


def costs(p, times=1.0):
    c = np.full(p.place.shape, SIDE_BPS[-1][1], np.float32)
    for n, b in reversed(SIDE_BPS):
        c[p.place < n] = b
    return times * c * 1e-4


def smooth(w, span):
    if span == 1:
        return w
    out, a = np.empty_like(w), 1.0 / span
    s = np.zeros(w.shape[1], w.dtype)
    for t in range(len(w)):
        s = (1 - a) * s + a * w[t]
        out[t] = s
    return out


def weights(sig, kind="neutral"):
    x = np.nan_to_num(sig)
    if kind == "neutral":
        n = np.isfinite(sig).sum(1, keepdims=True)
        x = np.where(np.isfinite(sig), x - x.sum(1, keepdims=True) / np.maximum(n, 1), 0)
    else:
        x = (x > 0.8).astype(np.float32)
    return (x / np.maximum(np.abs(x).sum(1, keepdims=True), 1e-9)).astype(np.float32)


class Market:
    def __init__(self, p, times=1.0):
        f = lambda x: np.vstack([x[1:], np.full((1, x.shape[1]), np.nan, np.float32)])                   # noqa: E731
        o1, o2, c1 = f(p.o), f(f(p.o)), f(p.c)
        self.move = {"open": o2 / o1 - 1, "day": c1 / o1 - 1, "night": o2 / c1 - 1}
        for k, m in self.move.items():
            m[np.abs(m) > 3] = np.nan
            self.move[k] = np.nan_to_num(m)
        self.trades = np.isfinite(o1)
        self.cost = costs(p, times)

    def pnl(self, w, hold):
        """Daily return and turnover of weights decided at the close of t. ``open`` pays for changes, the others for all, twice."""
        w = np.where(self.trades, w, 0)
        g = (w * self.move[hold]).sum(1)
        if hold == "open":
            d = np.abs(np.diff(w, axis=0, prepend=np.zeros((1, w.shape[1]), w.dtype)))
            fee, turn = (d * self.cost).sum(1) + d.sum(1) / 2 * SEC, d.sum(1)
        else:
            a = np.abs(w)
            fee, turn = 2 * (a * self.cost).sum(1) + a.sum(1) * SEC, 2 * a.sum(1)
        short = np.maximum(-w, 0).sum(1) * BORROW
        return g, fee + short, turn


def tstat(x, lags=5):
    """Newey-West t of the mean."""
    x = x - 0.0
    n, m = len(x), x.mean()
    e = x - m
    v = (e @ e) / n
    for k in range(1, lags + 1):
        v += 2 * (1 - k / (lags + 1)) * (e[k:] @ e[:-k]) / n
    return float(m / np.sqrt(max(v, 1e-18) / n))
