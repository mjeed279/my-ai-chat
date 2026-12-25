"""Thousands of signals from a grammar, each with an idea behind its parts, none written by looking at a result.

A signal is a T x N table known at the close of day t. ``primitives`` are the building blocks (prices, volume, trades,
nights and days apart, risk, seasons); ``names(n, seed)`` lists the primitives and then a reproducible draw of pairs:
a blend, a contrast, a product, or one measure only among the stocks where another one is high or low.
"""
import warnings

import numpy as np

warnings.filterwarnings("ignore", category=RuntimeWarning)
W = (2, 3, 5, 10, 21, 63, 126, 252)


def lag(x, k):
    out = np.full_like(x, np.nan)
    out[k:] = x[:-k] if k else x
    return out


def rsum(x, w, least=0.7):
    """Sum over the last ``w`` rows, scaled for missing ones; NaN when fewer than ``least`` of them are there."""
    ok = np.isfinite(x)
    a = np.cumsum(np.where(ok, x, 0).astype(np.float64), 0)
    n = np.cumsum(ok, 0).astype(np.float32)
    a[w:], n[w:] = a[w:] - a[:-w], n[w:] - n[:-w]
    out = np.where(n >= max(1, least * w), a / np.maximum(n, 1) * w, np.nan).astype(np.float32)
    out[:w - 1] = np.nan
    return out


def rmean(x, w):
    return rsum(x, w) / w


def rstd(x, w):
    return np.sqrt(np.maximum(rmean(x * x, w) - rmean(x, w) ** 2, 0))


def rmax(x, w):
    out = x.copy()
    for k in range(1, w):
        out = np.fmax(out, lag(x, k))
    out[~np.isfinite(x)] = np.nan
    return out


def rcorr(x, y, w):
    y = np.where(np.isfinite(x), y, np.nan)
    x = np.where(np.isfinite(y), x, np.nan)
    c = rmean(x * y, w) - rmean(x, w) * rmean(y, w)
    return c / (rstd(x, w) * rstd(y, w) + 1e-12)


class Panel:
    def __init__(self, path, first=None, last=None):
        z = np.load(path, allow_pickle=False)
        self.days = z["days"]
        i, j = (0 if first is None else int(np.searchsorted(self.days, first))), (len(self.days) if last is None else int(np.searchsorted(self.days, last, "right")))
        self.days = self.days[i:j]
        self.names, self.etf = z["names"], z["etf"]
        for k in ("o", "h", "l", "c", "v", "n", "w", "raw"):
            setattr(self, k, z[k][i:j])
        self.ret = self.c / lag(self.c, 1) - 1
        self.night = self.o / lag(self.c, 1) - 1
        self.day = self.c / self.o - 1
        for x in (self.ret, self.night, self.day):
            x[np.abs(x) > 3] = np.nan                       # a price that trebles in a day is a split nobody announced
        self.adv = rmean(self.v, 60)
        self.universe = self._universe()
        m = np.where(self.universe, self.ret, np.nan)
        self.market = np.nan_to_num(np.nanmean(m, 1))[:, None].astype(np.float32)
        self._memo = {}

    def _universe(self, top=1000):
        """Known at the close: price over 5 dollars, traded today and in nearly all of the last 60 sessions, by dollar volume."""
        a = np.where((self.raw > 5) & np.isfinite(self.c) & ~self.etf[None, :], self.adv, np.nan)
        rank = np.argsort(np.argsort(-np.nan_to_num(a, nan=-1), 1), 1)
        self.place = rank
        return (rank < top) & np.isfinite(a)

    def beta(self, w):
        m = np.broadcast_to(self.market, self.ret.shape)
        return rcorr(self.ret, m, w) * rstd(self.ret, w) / (rstd(np.where(np.isfinite(self.ret), m, np.nan), w) + 1e-9)

    def prim(self, name):
        if name not in self._memo:
            if len(self._memo) > 60:
                self._memo.pop(next(iter(self._memo)))
            self._memo[name] = PRIM[name](self).astype(np.float32)
        return self._memo[name]


PRIM = {}
_rng = lambda p: (p.h - p.l) / p.c                                                     # noqa: E731
_clv = lambda p: (2 * p.c - p.h - p.l) / (p.h - p.l + 1e-9)                              # noqa: E731
_res = lambda p: p.ret - p.beta(126) * p.market                                          # noqa: E731
_gk = lambda p: np.sqrt(np.maximum(.5 * np.log(p.h / p.l) ** 2 - .386 * np.log(p.c / p.o) ** 2, 0))  # noqa: E731
for w in W:
    PRIM[f"mom{w}"] = lambda p, w=w: rsum(p.ret, w)
    PRIM[f"night{w}"] = lambda p, w=w: rsum(p.night, w)
    PRIM[f"day{w}"] = lambda p, w=w: rsum(p.day, w)
    PRIM[f"tug{w}"] = lambda p, w=w: rsum(p.night, w) - rsum(p.day, w)
    PRIM[f"rel_volume{w}"] = lambda p, w=w: rmean(p.v, w) / rmean(p.v, 252)
    PRIM[f"close_place{w}"] = lambda p, w=w: rmean(_clv(p), w)
    PRIM[f"vwap_gap{w}"] = lambda p, w=w: rmean(p.c / p.w - 1, w)
    PRIM[f"trade_size{w}"] = lambda p, w=w: rmean(p.v / (p.n + 1), w) / rmean(p.v / (p.n + 1), 252)
    if w >= 5:
        PRIM[f"vol{w}"] = lambda p, w=w: rstd(p.ret, w)
        PRIM[f"range{w}"] = lambda p, w=w: rmean(_rng(p), w)
        PRIM[f"gk{w}"] = lambda p, w=w: rmean(_gk(p), w)
        PRIM[f"max{w}"] = lambda p, w=w: rmax(p.ret, w)
        PRIM[f"min{w}"] = lambda p, w=w: -rmax(-p.ret, w)
        PRIM[f"skew{w}"] = lambda p, w=w: rmean((p.ret - rmean(p.ret, w)) ** 3, w) / (rstd(p.ret, w) ** 3 + 1e-9)
        PRIM[f"illiq{w}"] = lambda p, w=w: np.log(rmean(np.abs(p.ret) / (p.v + 1) * 1e9, w) + 1e-9)
        PRIM[f"volume_wobble{w}"] = lambda p, w=w: rstd(np.log(p.v + 1), w)
        PRIM[f"high_near{w}"] = lambda p, w=w: p.c / rmax(p.h, w)
        PRIM[f"low_near{w}"] = lambda p, w=w: p.c / -rmax(-p.l, w)
        PRIM[f"price_volume{w}"] = lambda p, w=w: rcorr(p.ret, np.log(p.v + 1), w)
        PRIM[f"serial{w}"] = lambda p, w=w: rcorr(p.ret, lag(p.ret, 1), w)
        PRIM[f"day_after_night{w}"] = lambda p, w=w: rcorr(p.day, p.night, w)
        PRIM[f"steady{w}"] = lambda p, w=w: rmean(np.sign(p.ret), w) * np.sign(rsum(p.ret, w))
        PRIM[f"path{w}"] = lambda p, w=w: rsum(p.ret, w) / (rsum(np.abs(p.ret), w) + 1e-9)
        PRIM[f"volume_day{w}"] = lambda p, w=w: rsum(p.ret * p.v, w) / (rsum(p.v, w) + 1)
        PRIM[f"market_link{w}"] = lambda p, w=w: rcorr(p.ret, np.broadcast_to(p.market, p.ret.shape), w)
        PRIM[f"residual{w}"] = lambda p, w=w: rsum(_res(p), w)
        PRIM[f"residual_vol{w}"] = lambda p, w=w: rstd(_res(p), w)
        PRIM[f"half_down{w}"] = lambda p, w=w: np.sqrt(rmean(np.minimum(p.ret, 0) ** 2, w)) / (rstd(p.ret, w) + 1e-9)
PRIM |= {
    "ret1": lambda p: p.ret, "night1": lambda p: p.night, "day1": lambda p: p.day, "clv1": _clv, "range1": _rng, "vwap1": lambda p: p.c / p.w - 1,
    "shock1": lambda p: p.ret / (lag(rstd(p.ret, 21), 1) + 1e-9), "volume_shock1": lambda p: p.v / lag(rmean(p.v, 21), 1), "residual1": _res,
    "mom252_21": lambda p: lag(rsum(p.ret, 231), 21), "mom126_21": lambda p: lag(rsum(p.ret, 105), 21), "mom63_5": lambda p: lag(rsum(p.ret, 58), 5),
    "season_year": lambda p: lag(rsum(p.ret, 21), 231), "season_years": lambda p: np.nanmean(np.stack([lag(rsum(p.ret, 21), 252 * k - 21) for k in (1, 2, 3)]), 0),
    "same_weekday": lambda p: sum(np.nan_to_num(lag(p.ret, 5 * k - 1)) for k in range(1, 9)), "size": lambda p: np.log(p.adv + 1), "price": lambda p: np.log(p.raw),
    "beta63": lambda p: p.beta(63), "beta252": lambda p: p.beta(252), "vol_of_vol": lambda p: rstd(rstd(p.ret, 5), 63), "vol_turn": lambda p: rstd(p.ret, 5) / rstd(p.ret, 63),
    "gap_fill": lambda p: np.sign(p.night) * -p.day, "jump_back5": lambda p: lag(p.ret / (rstd(p.ret, 21) + 1e-9), 5), "big_volume_quiet": lambda p: p.v / rmean(p.v, 21) / (_rng(p) / rmean(_rng(p), 21) + .1),
}
NAMES = sorted(PRIM)
OPS = ("blend", "contrast", "product", "where_high", "where_low")


def names(n, seed=1):
    rng, out, seen = np.random.default_rng(seed), list(NAMES), set()
    while len(out) < n:
        a, b = (NAMES[k] for k in rng.integers(0, len(NAMES), 2))
        op = OPS[rng.integers(len(OPS))]
        if op in OPS[:3] and a > b:
            a, b = b, a
        if a != b and (a, op, b) not in seen:
            seen.add((a, op, b))
            out.append(f"{a}|{op}|{b}")
    return out[:n]


def crank(x, mask):
    """Rank within the day's universe, -1 to 1; nothing outside it."""
    y = np.where(mask & np.isfinite(x), x, np.inf)
    order = np.argsort(y, 1)
    r = np.empty(order.shape, np.float32)
    np.put_along_axis(r, order, np.broadcast_to(np.arange(x.shape[1], dtype=np.float32), order.shape), 1)
    n = np.isfinite(y).sum(1, keepdims=True)
    return np.where(np.isfinite(y), 2 * r / np.maximum(n - 1, 1) - 1, np.nan).astype(np.float32)


def signal(p, name):
    if "|" not in name:
        return crank(p.prim(name), p.universe)
    a, op, b = name.split("|")
    x, y = crank(p.prim(a), p.universe), crank(p.prim(b), p.universe)
    if op == "blend":
        return crank(x + y, p.universe)
    if op == "contrast":
        return crank(x - y, p.universe)
    if op == "product":
        return crank(x * y, p.universe)
    keep = y > 1 / 3 if op == "where_high" else y < -1 / 3
    return crank(np.where(keep, x, np.nan), p.universe)
