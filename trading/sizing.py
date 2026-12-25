"""Batch 1-b, track A: position size and leverage, by simulation only.

Nothing here changes the paper runner. Every base trade is repriced minute by minute at each
exposure level: quantity (the engine's own sizing rule, scaled), impact, fees, stop gaps, the
1% daily loss limit checked at each minute close, and margin. The base decisions (when to
enter and leave) do not depend on size, so they come from one engine run. Rules, levels and
scenarios are in ``trading/prereg/batch1b.json``.

Version note: the registered run (51056372366, ``prereg/batch1b.phase1.result.json``) used 20 random
draws of missed trades and is reproduced by the code of commit e85d7a1; quarter Kelly was corrected
in 514b99d. Changed since, without running it again: ``MISSED_DRAWS`` and the spread of the draws; a
position takes at most ``PARTICIPATION`` of its entry minute, a short pays for one day of borrowed
shares, and the loss limit and the margin are judged at the worst price of each minute. An exit larger
than that part of its minute is counted (``beyond_volume``): the base trades end there, so the minutes
in which the rest would have been sold are not part of the replay.
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np

from . import confirm as C
from .backtest import PARTICIPATION
from .costs import borrow_fee
from .opportunity import Row, joint_sharpe
from .risk import RiskLimits

BASE = 0.25                        # the engine's position cap at multiplier 1
MAINT = {1: 0.25, -1: 0.30}
YEAR = 252
MISSED_DRAWS = 500                 # the 5 % quantile of 20 draws is a guess, of 500 it rests on 25


class Book:
    """Replays the base trades at any size. ``k`` = multiplier on the base size (1 = 25%)."""

    def __init__(self, rows: list[Row], good: dict, days: list[date], cfg: dict, mult: float = 1.0, extra_bps: float = 0.0,
                 daily_limit: float | None = 0.01, margin: bool = True, interest: float = 0.0, share: float | None = PARTICIPATION):
        self.cfg, self.costs, self.days, self.extra = cfg, C.DatedCosts(cfg["costs"], mult), days, extra_bps
        self.daily_limit, self.margin, self.interest, self.share = daily_limit, margin, interest, share
        self.lim = RiskLimits()
        self.trades: dict[date, list] = {d: [] for d in days}
        for r in rows:
            t = r.trade
            d = t.entry_ts.date()
            bars = good[d]
            at = {b.ts: j for j, b in enumerate(bars)}
            e, x = at[t.entry_ts], at[t.exit_ts]
            self.trades[d].append((t.side, r.stop, t.exit_reason, bars[max(0, e - 1):x + 1], 1 if e else 0))

    def day(self, d: date, k: float, equity: float = 100_000.0, skip=None) -> dict:
        """One session from ``equity``: return, limit and margin events, largest exposure."""
        c, start, eq = self.costs, equity, equity
        c.day = d
        out = {"halt": False, "liquidated": 0, "capped": 0, "exposure": 0.0, "traded": 0, "beyond_volume": 0}
        room = lambda b: math.inf if self.share is None or math.isnan(b.volume) else math.floor(self.share * b.volume + 1e-9)  # noqa: E731
        for i, (s, stop, why, bars, e) in enumerate(self.trades[d]):
            if out["halt"] or k <= 0:
                break
            if skip is not None and skip[i]:
                continue
            ref = bars[0] if e else None
            px0 = c.market_fill(s, bars[e].open, ref)
            dist = (px0 - stop) * s
            if dist <= 0:
                continue
            q = min(math.floor(eq * self.lim.risk_per_trade * k / dist), math.floor(eq * BASE * k / px0))
            full = c.market_fill(s, bars[e].open, ref, q)               # like the engine: size again at the price that size pays
            if (full - stop) * s <= 0:
                continue
            q = min(q, math.floor(eq * self.lim.risk_per_trade * k / ((full - stop) * s)), math.floor(eq * BASE * k / full))
            if self.margin and q * px0 * MAINT[s] > eq:
                q = math.floor(eq / MAINT[s] / px0)
                out["capped"] += 1
            q = min(q, room(bars[e]))
            if q <= 0:
                continue
            entry = c.market_fill(s, bars[e].open, ref, q)
            cash = eq - s * q * entry - (c.fees(-1, q, entry) + borrow_fee(q * entry) if s < 0 else 0.0)
            out["traded"] += 1
            out["exposure"] = max(out["exposure"], q * entry / eq)
            last, end = len(bars) - 1, None
            for j in range(e, last + 1):
                b, prev = bars[j], bars[j - 1] if j else None
                if j == last and why in ("signal_exit", "stop_gap"):
                    end = c.market_fill(-s, b.open, prev, q)
                elif j == last and why == "stop":
                    end = c.market_fill(-s, stop, prev, q)
                low = b.low if s > 0 else b.high
                if end is None:                                         # inside the minute, before anybody knows its close
                    worst = cash + s * q * low
                    if self.daily_limit is not None and worst <= start * (1 - self.daily_limit):
                        out["halt"], end = True, c.market_fill(-s, low, prev, q)
                    elif self.margin and worst < MAINT[s] * q * low:
                        out["liquidated"] += 1
                        end = c.market_fill(-s, low, prev, q)
                if end is None:
                    now = cash + s * q * b.close
                    if self.daily_limit is not None and now <= start * (1 - self.daily_limit):
                        out["halt"], end = True, c.market_fill(-s, b.close, b, q)
                    elif self.margin and now < MAINT[s] * q * b.close:
                        out["liquidated"] += 1
                        end = c.market_fill(-s, b.close, b, q)
                    elif j == last:                                     # end of day
                        end = c.market_fill(-s, b.close, b, q)
                if end is not None:
                    out["beyond_volume"] += q > room(b)
                    break
            cash += s * q * end - (c.fees(-1, q, end) if s > 0 else 0.0) - self.extra / 1e4 * q * entry
            cash -= max(0.0, q * entry - eq) * self.interest / 360
            eq = cash
            if self.daily_limit is not None and eq <= start * (1 - self.daily_limit):
                out["halt"] = True
            if eq <= 0:
                eq = 0.0
                break
        out["ret"] = eq / start - 1
        return out

    def history(self, k, skip: dict | None = None) -> dict:
        """The whole period in order. ``k``: a number, or a function (day index, returns so far, equity, peak)."""
        eq, peak, rets, rows = 100_000.0, 100_000.0, [], []
        for i, d in enumerate(self.days):
            m = k(i, rets, eq, peak) if callable(k) else k
            r = self.day(d, m, eq, None if skip is None else skip[d])
            eq *= 1 + r["ret"]
            peak = max(peak, eq)
            rets.append(r["ret"])
            rows.append(r)
        return {"rets": np.array(rets), "rows": rows}


def summary(h: dict, days: list[date], limits=(0.05, 0.10, 0.15, 0.20)) -> dict:
    x = h["rets"]
    eq = np.concatenate([[1.0], np.cumprod(1 + x)])
    dd = 1 - eq / np.maximum.accumulate(eq)
    ex = [r["exposure"] for r in h["rows"] if r["traded"]]
    lose = run = 0
    for v in x:
        run = run + 1 if v < 0 else (run if v == 0 else 0)
        lose = max(lose, run)
    return {"annual_return": round(float(eq[-1] ** (YEAR / len(x)) - 1), 5) if eq[-1] > 0 else -1.0,
            "sharpe": round(float(x.mean() / x.std() * math.sqrt(YEAR)), 3) if x.std() > 0 else None,
            "max_drawdown": round(float(dd.max()), 5), "worst_day": round(float(x.min()), 5), "longest_losing_run_sessions": lose,
            "mean_exposure": round(float(np.mean(ex)), 4) if ex else 0.0, "max_exposure": round(max(ex), 4) if ex else 0.0,
            "daily_limit_days": sum(r["halt"] for r in h["rows"]), "liquidations": sum(r["liquidated"] for r in h["rows"]),
            "exits_beyond_volume": sum(r.get("beyond_volume", 0) for r in h["rows"]),
            "margin_capped_entries": sum(r["capped"] for r in h["rows"]),
            "first_day_past_drawdown": {f"{int(L * 100)}%": (str(days[int(np.argmax(dd[1:] > L))]) if (dd[1:] > L).any() else None) for L in limits}}


def missed(book: Book, order: dict, k: float, days: list[date], rng, draws: int = MISSED_DRAWS, share: float = 0.2) -> dict:
    """Yearly return when ``share`` of the trades is missed at random: median, 5 % quantile and worst,
    with the median's own standard error, so that the number of draws can be judged.

    Losing a trade changes the later ones only through the equity they are sized on, so each
    session is replayed once with every set of skipped trades that occurs, from the equity of the
    full book; returns depend on the equity only through whole shares."""
    full = book.history(k)["rets"]
    start = 100_000.0 * np.concatenate([[1.0], np.cumprod(1 + full)[:-1]])
    seen: dict = {}
    ann = np.empty(draws)
    for j in range(draws):
        growth = 1.0
        for i, d in enumerate(days):
            skip = tuple((rng.random(len(order[d])) < share).tolist())
            if not any(skip):
                r = full[i]
            else:
                if (i, skip) not in seen:
                    seen[i, skip] = book.day(d, k, start[i], skip)["ret"] if start[i] > 0 else 0.0
                r = seen[i, skip]
            growth *= 1 + r
        ann[j] = growth ** (YEAR / len(days)) - 1 if growth > 0 else -1.0
    q = lambda p: round(float(np.quantile(ann, p)), 5)  # noqa: E731
    return {"draws": draws, "20pct_at_random_median": q(.5), "20pct_at_random_p05": q(.05), "20pct_at_random_worst": q(0),
            "median_standard_error": round(float(1.2533 * ann.std(ddof=1) / math.sqrt(draws)), 6)}


def draw_index(n: int, paths: int, length: int, block: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    new = rng.random((paths, length)) < 1 / block
    new[:, 0] = True
    st = rng.integers(0, n, (paths, length))
    run = np.maximum.accumulate(np.where(new, np.arange(length), 0), axis=1)
    return (np.take_along_axis(st, run, axis=1) + np.arange(length) - run) % n


def path_risk(x: np.ndarray, idx: np.ndarray, limits, first: np.ndarray | None = None) -> dict:
    """Five-year outcomes; ``first`` replaces the daily returns during the first year."""
    r = x[idx]
    if first is not None:
        r[:, :YEAR] = first[idx[:, :YEAR]]
    eq = np.cumprod(1 + r, axis=1)
    peak = np.maximum(np.maximum.accumulate(eq, axis=1), 1.0)
    dd = (1 - eq / peak).max(axis=1)
    ann = np.maximum(eq[:, -1], 0) ** (YEAR / r.shape[1]) - 1
    q = lambda v, p: round(float(np.quantile(v, p)), 4)  # noqa: E731
    return {"annual_p05": q(ann, .05), "annual_median": q(ann, .5), "annual_p95": q(ann, .95), "drawdown_median": q(dd, .5),
            "drawdown_p95": q(dd, .95), "p_losing_5_years": round(float((ann < 0).mean()), 4),
            "p_lose_half": round(float((eq.min(axis=1) <= .5).mean()), 4),
            "p_drawdown_over": {f"{int(L * 100)}%": round(float((dd > L).mean()), 4) for L in limits}}


def methods(k0: float, day_range: dict, days: list[date], fixed: np.ndarray) -> dict:
    """Multiplier rules around the level ``k0``; each uses only earlier sessions.

    ``fixed``: daily returns of the fixed-size book at multiplier 1. Quarter Kelly estimates the
    edge from it. In the registered batch 1-b run it used its own returns instead: after a losing
    first year its size became zero, its record stopped changing, and it never traded again."""
    allr = [day_range[d] for d in sorted(day_range)]
    where = {d: i for i, d in enumerate(sorted(day_range))}
    ks: list[float] = []

    def vol(i, rets, eq, peak):
        j = where[days[i]]
        past = allr[max(0, j - 14):j]
        return k0 * float(np.clip(np.median(allr[:j]) / np.mean(past), 0.25, 2.0))

    def kelly(i, rets, eq, peak):
        if i == 0:
            ks.clear()
        if i < YEAR:
            return k0
        r = fixed[:i]
        f = max(0.0, 0.25 * 0.5 * r.mean() / r.var()) if r.var() > 0 else 0.0
        ks.append(f)
        m = float(np.mean(ks))
        return k0 * float(np.clip(f / m, 0.0, 2.0)) if m > 0 else 0.0

    def dd(i, rets, eq, peak):
        return k0 * max(0.25, 1 - (1 - eq / peak) / (0.05 * k0))
    return {"vol_target": vol, "quarter_kelly": kelly, "drawdown_aware": dd}


def study(rows, good, eq_start: dict, cfg: dict, reg: dict) -> dict:
    s, days = reg["sizing"], sorted(eq_start)
    t = cfg["test"]
    lim = s["drawdown_limits"]
    kw = dict(rows=rows, good=good, days=days, cfg=cfg)
    net = sum(r.trade.net_pnl for r in rows) / sum(r.trade.qty * r.trade.entry_price for r in rows) * 1e4      # per dollar traded
    idx = draw_index(len(days), 3000, 5 * YEAR, t["mean_block_days"], t["seed"])
    book = Book(**kw)
    ref = Book(**{**kw}, daily_limit=None, margin=False).history(1.0)["rets"]
    out = {"measured_net_bps_per_trade": round(net, 3), "levels": {}, "paths": {}, "daily": {}}
    per_edge = {f: Book(**kw, extra_bps=(1 - f) * net) for f in (0.75, 0.5, 0.25, 0.0, -1.0)}
    for L in s["exposure_levels_pct"] + s["stress_levels_pct"]:
        k = L / 25
        h = book.history(k)
        out["levels"][L] = {**summary(h, days, lim), "available_at_broker_today": L <= 200,
                            "linear_scaling": summary({"rets": np.maximum(ref * k, -1), "rows": [{"exposure": 0, "traded": 0, "halt": 0, "liquidated": 0, "capped": 0}] * len(days)}, days, lim)["annual_return"],
                            "no_daily_limit": {a: b for a, b in summary(Book(**kw, daily_limit=None).history(k), days, lim).items()
                                               if a in ("annual_return", "sharpe", "max_drawdown", "liquidations")},
                            "costs_x2": {a: b for a, b in summary(Book(**kw, mult=2.0).history(k), days, lim).items()
                                         if a in ("annual_return", "sharpe", "max_drawdown")},
                            "interest_7pct_full_day": summary(Book(**kw, interest=0.07).history(k), days, lim)["annual_return"]}
        out["daily"][L] = [round(float(v), 9) for v in h["rets"]]
        if L in s["exposure_levels_pct"]:
            x = {f: b.history(k)["rets"] for f, b in per_edge.items()}
            out["paths"][L] = {"1.00": path_risk(h["rets"], idx, lim), **{f"{f:.2f}": path_risk(x[f], idx, lim) for f in (0.75, 0.5, 0.25, 0.0)},
                               "negative_first_year": path_risk(h["rets"], idx, lim, first=x[-1.0])}
    # stress on missed trades and one adverse gap
    rng = np.random.default_rng(t["seed"])
    best = sorted(range(len(rows)), key=lambda i: -rows[i].trade.net_pnl)[:math.ceil(.01 * len(rows))]
    order: dict[date, list[int]] = {d: [] for d in days}
    for i, r in enumerate(rows):
        order[r.trade.entry_ts.date()].append(i)
    out["missed"], out["gap"] = {}, {}
    for L in (25, 100, 200):
        k = L / 25
        lost = set(best)
        out["missed"][L] = {**missed(book, order, k, days, rng),
                            "best_1pct": summary(book.history(k, skip={d: [i in lost for i in v] for d, v in order.items()}), days, lim)["annual_return"]}
    for L in s["exposure_levels_pct"]:
        m = min(L / 100, out["levels"][L]["max_exposure"])
        out["gap"][L] = {f"{int(g * 100)}%": round(-m * g, 4) for g in (.03, .05, .10)}
    # sizing methods against fixed at the same mean exposure, at the current level
    rngs = {d: max(b.high for b in bs) / min(b.low for b in bs) - 1 for d, bs in good.items()}
    k0 = 1.0
    series, out["methods"] = {"fixed": book.history(k0)}, {}
    for n, rule in methods(k0, rngs, days, series["fixed"]["rets"] / k0).items():
        series[n] = book.history(rule)
    expo = {n: float(np.sum([r["exposure"] for r in h["rows"]])) for n, h in series.items()}
    # One constant per method over the whole period: a measuring scale, not a size anybody could have
    # chosen on the day. Sharpe and its test do not depend on it; the return and drawdown shown do.
    same = {n: h["rets"] * expo["fixed"] / expo[n] for n, h in series.items()}
    test = joint_sharpe(same["fixed"], {n: v for n, v in same.items() if n != "fixed"}, t["mean_block_days"], t["draws"], t["seed"])
    for n in series:
        out["methods"][n] = {**{a: b for a, b in summary({"rets": same[n], "rows": series[n]["rows"]}, days, lim).items()
                                if a in ("annual_return", "sharpe", "max_drawdown")}, **test.get(n, {})}
        out["daily"][f"method_{n}"] = [round(float(v), 9) for v in same[n]]
    out["sessions"] = [str(d) for d in days]
    return out
