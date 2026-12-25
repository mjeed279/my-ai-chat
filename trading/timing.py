"""Timing cost: what acting a few seconds after the bar open costs, kept apart from spread,
slippage and fees. Research only; the locked confirmation (qqq-2016-2023) is not touched.

The backtester fills a decision at the open of the next bar. The paper runner sends its order
after that bar has arrived (p50 2.7 s on 2026-12-22) and the order fills a few seconds later.
The move between the bar open and the quote at submission is the timing cost. The fill audit
(``trading/fills.py``) splits each paper fill into three parts that add up exactly:

    vs_bar_open = timing (open -> mid at submission) + half-spread (mid -> touch) + slippage (touch -> fill)

``TimedCosts`` charges ``timing_bps`` on every fill the runner sends at a bar open (entries, the
strategy's exits, the end-of-day flatten) and never on fills the broker makes on its own
(server-side stops, gaps through a stop): there is no runner delay in those. Spread, slippage,
impact and fees come unchanged from the confirmation's cost model, so nothing is counted twice.

The sweep runs the confirmation's exact strategy and costs on QQQ 2016-2026 with timing cost
0, 1, 2, 4 and 6 bps per side, and signals handed over 0, 1 and 2 minutes late (the decision
itself shifts, not only the price). 2016-2023 are the confirmation years; 2024-2026 are later.
Nothing here changes the registered verdict.

    python -m trading.timing --csv data/cache/QQQ.csv --out timing.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import date, time

from .backtest import PARTICIPATION, Backtester
from .confirm import PREREG, Dated, DatedCosts, load_prereg, sessions, stats
from .costs import BORROW_ANNUAL
from .data import doubts, load_csv, provenance
from .risk import RiskLimits
from .strategies.noise import NoiseBoundaryMomentum

LEVELS = (0.0, 1.0, 2.0, 4.0, 6.0)      # bps per side
DELAYS = (0, 1, 2)                       # minutes the signal reaches the engine late
ASSUMED_BPS = 2.0                        # planning value until the paper fills calibrate it
PERIODS = {"2016-2023": (date(2016, 1, 1), date(2023, 12, 31)), "2024-2026": (date(2024, 1, 1), date(2026, 12, 31))}


class TimedCosts:
    """The confirmation's cost model plus a separate timing charge on runner-sent fills."""

    def __init__(self, inner, timing_bps: float):
        self.inner, self.timing_bps = inner, float(timing_bps)
        self.broker_fill = False         # set while the engine prices a stop or target

    @property
    def day(self):
        return self.inner.day

    @day.setter
    def day(self, d):
        self.inner.day = d

    def cost_bps(self, ref_bar=None, qty: int = 0) -> float:
        return self.inner.cost_bps(ref_bar, qty)

    def timing(self) -> float:
        return 0.0 if self.broker_fill else self.timing_bps

    def market_fill(self, side: int, ref_price: float, ref_bar=None, qty: int = 0) -> float:
        return ref_price * (1 + side * (self.inner.cost_bps(ref_bar, qty) + self.timing()) / 1e4)

    def fees(self, side: int, qty: int, price: float) -> float:
        return self.inner.fees(side, qty, price)


class TimedBacktester(Backtester):
    """Marks the fills the broker makes by itself (stops, targets) so they carry no timing cost."""

    def _exit_hit(self, p, bar, ref=None):
        self.costs.broker_fill = True
        try:
            return super()._exit_hit(p, bar, ref)
        finally:
            self.costs.broker_fill = False


def simulate(good: dict, cfg: dict, timing_bps: float, delay: int = 0, borrow_rate: float = 0.0):
    """As ``confirm.simulate``, which leaves borrowed shares to a table of rates; ``sweep`` charges them."""
    s = cfg["strategy"]
    days = sorted(good)
    trade_from = days[cfg["data"]["warmup_sessions"]]
    inner = NoiseBoundaryMomentum(lookback=s["lookback"], every=s["every"], allow_short=s["allow_short"],
                                  min_history=s["min_history"], last_check=time.fromisoformat(s["last_check"]),
                                  trade_from=trade_from)
    costs = TimedCosts(DatedCosts(cfg["costs"]), timing_bps)
    limits = RiskLimits(allow_short=s["allow_short"], max_drawdown_frac=1.0)
    res = TimedBacktester(Dated(inner, costs, delay), limits, costs, cfg["engine"]["equity"], borrow_rate=borrow_rate,
                          max_participation=cfg["engine"].get("max_participation", PARTICIPATION)).run(
        [b for d in days for b in good[d]])
    closes = {ts.date(): eq for ts, eq in res.equity_curve}
    prev, rets = cfg["engine"]["equity"], {}
    for d in days:
        if d >= trade_from:
            rets[d] = closes[d] / prev - 1
        prev = closes[d]
    return res, rets


def by_period(res, rets: dict) -> dict:
    out = {}
    for name, (a, b) in PERIODS.items():
        r = {d: x for d, x in rets.items() if a <= d <= b}
        t = [x for x in res.trades if a <= x.entry_ts.date() <= b]
        if r and t:
            out[name] = stats(r, t)
    return out


def break_even(points: list[tuple[float, float]]) -> float | None:
    """Timing cost per side at which the mean net bps per trade crosses zero (linear between levels)."""
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if y0 > 0 >= y1:
            return round(x0 + (x1 - x0) * y0 / (y0 - y1), 2)
    if points and points[0][1] <= 0:
        return 0.0
    return None


def sweep(good: dict, cfg: dict, levels=LEVELS, delays=DELAYS) -> dict:
    grid = {}
    for delay in delays:
        for lv in levels:
            res, rets = simulate(good, cfg, lv, delay, BORROW_ANNUAL)
            grid[f"{delay}min/{lv:g}bps"] = by_period(res, rets)
    be = {}
    for delay in delays:
        for p in PERIODS:
            pts = [(lv, grid[f"{delay}min/{lv:g}bps"].get(p, {}).get("avg_net_bps")) for lv in levels]
            pts = [(x, y) for x, y in pts if y is not None]
            be[f"{delay}min/{p}"] = break_even(pts)
    return {"borrow_annual_rate": BORROW_ANNUAL, "assumed_bps_per_side": ASSUMED_BPS, "levels_bps_per_side": list(levels), "delays_min": list(delays),
            "grid": grid, "break_even_bps_per_side": be}


def report(r: dict) -> str:
    lines = ["timing cost per side on runner-sent fills (stops excluded); confirmation costs otherwise",
             f"{'delay/timing':<14}{'period':<11}{'trades':>7}{'net bps':>9}{'PF':>7}{'sharpe':>8}{'daily bps':>10}{'max DD':>8}"]
    for key, per in r["grid"].items():
        for p, s in per.items():
            lines.append(f"{key:<14}{p:<11}{s['trades']:>7}{s['avg_net_bps']:>9}{str(s['profit_factor']):>7}"
                         f"{str(s['sharpe']):>8}{s['mean_daily_bps']:>10}{s['max_drawdown']:>8}")
    lines.append("break-even timing cost per side: " + json.dumps(r["break_even_bps_per_side"]))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--prereg", default="qqq-2016-2023")
    ap.add_argument("--calendar", default=os.path.join(PREREG, "nyse-2016-2026.json"))
    ap.add_argument("--end", default="2026-12-31")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    cfg = load_prereg(a.prereg)
    data = dict(cfg["data"], end=a.end)
    with open(a.calendar, encoding="utf-8") as f:
        cal = json.load(f)
    _, good, bad = sessions(load_csv(a.csv, data["symbol"]), cal, data)
    cfg = dict(cfg, data=data)
    src = provenance(a.csv)
    r = {"data": src, "doubts": doubts(src), "sessions": len(good), "excluded": len(bad), **sweep(good, cfg)}
    print(f"{len(good)} sessions ({len(bad)} excluded), {min(good)} .. {max(good)}")
    print(report(r))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(r, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
