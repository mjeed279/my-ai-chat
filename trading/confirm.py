"""One pre-registered confirmation run of a fixed strategy on years the project never used.

Everything that could be tuned after seeing the result is written down first, in
``trading/prereg/<id>.json`` (rules, costs, test, verdict), and ``<id>.lock.json`` holds the
SHA-256 of every file that can change a number: settings, calendar, strategy, engine, risk,
costs, loaders, this module, the pinned requirements and the workflow. ``run`` refuses to
start when a hash differs or a result already exists.

``qqq-2016-2023`` has run (its result file names commit 82e29f1). The shared engine moved on
afterwards, so ``check`` now names the changed files; ``git show 82e29f1:trading/<file>`` or a
checkout of that commit is the code that reproduces the stored result.

``qqq-2016-2023-r2`` and ``qqq-2024-2026-r2`` are the same rules computed again with the repaired engine
(2026-12-24, ``git show 62761c2^:trading/<file>``). They are recalculations: both periods had been looked
at before, so neither is new proof.

What the code adds to a registration's own rule: ``proven_in_test`` becomes ``inconclusive`` when the mean
does not stay positive with a fifth of the volume or after the highest borrowing rate named in the
registration (``bounds``), or when the data file has no record of its origin (``data``). A new registration has to name
the cap of the TAF, the share of a minute's volume and the borrowing rates before it can be locked.

    python -m trading.confirm lock --id qqq-2016-2023                 # write the lock (before)
    python -m trading.confirm check --id qqq-2016-2023                # verify it
    python -m trading.confirm run --id qqq-2016-2023 --csv data/cache/QQQ.csv --out result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
from collections import deque
from datetime import date, datetime, time, timedelta

import numpy as np

from .backtest import LIQUIDITY, PARTICIPATION, Backtester
from .costs import NBBO, CostModel, impact_bps
from .data import doubts, load_csv, provenance
from .models import Bar
from .risk import RiskLimits
from .strategies.noise import NoiseBoundaryMomentum
from .strategy import Strategy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREREG = os.path.join(ROOT, "trading", "prereg")
FROZEN = ("trading/__init__.py", "trading/strategies/__init__.py", "trading/strategies/noise.py", "trading/strategy.py",
          "trading/models.py", "trading/backtest.py", "trading/risk.py", "trading/costs.py", "trading/data.py",
          "trading/guard.py", "trading/alpaca_data.py", "trading/fetch.py", "trading/confirm.py",
          "trading/requirements-ml.txt", "trading/prereg/nyse-2016-2023.json", "trading/prereg/nyse-2016-2026.json",
          "trading/hours.py", "trading/atomic.py", "trading/metrics.py", "trading/requirements-ml.lock.txt", ".github/workflows/confirm-qqq.yml")
YEAR = 252


# ---------------------------------------------------------------- lock

def sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load_prereg(pid: str, prereg: str = PREREG) -> dict:
    with open(os.path.join(prereg, f"{pid}.json"), encoding="utf-8") as f:
        return json.load(f)


def hashes(pid: str) -> dict:
    return {p: sha256(os.path.join(ROOT, p)) for p in (*FROZEN, f"trading/prereg/{pid}.json")}


def unnamed(cfg: dict) -> list[str]:
    """What a registration has to say and does not."""
    c, e = cfg.get("costs", {}), cfg.get("engine", {})
    return [n for n, ok in (("costs.taf_max", "taf_max" in c), ("costs.borrow_annual_rates, one of them above zero", max(c.get("borrow_annual_rates") or [0]) > 0),
                            ("engine.max_participation", 0 < (e.get("max_participation") or 0) <= 1)) if not ok]


def check_lock(pid: str) -> list[str]:
    """Files whose content differs from the lock ([] = frozen as registered)."""
    with open(os.path.join(PREREG, f"{pid}.lock.json"), encoding="utf-8") as f:
        want = json.load(f)["sha256"]
    now = hashes(pid)
    return sorted(k for k in set(want) | set(now) if want.get(k) != now.get(k))


# ---------------------------------------------------------------- costs and wrappers

class DatedCosts:
    """The NBBO model with a half-cent-per-share floor on the half-spread and the SEC fee
    of the day. ``mult`` scales spread, slippage and impact together (never the fees)."""

    def __init__(self, cfg: dict, mult: float = 1.0, base: CostModel = NBBO):
        self.base, self.mult = base, mult
        self.floor = float(cfg["min_half_spread_usd"])
        self.slip = float(cfg["slippage_bps"])
        self.taf = float(cfg["taf_per_share"])
        self.taf_max = float(cfg.get("taf_max", math.inf))      # not in the first registration, which overcharged above 50,000 shares
        self.sec = [(date.fromisoformat(d), float(r) / 1e6) for d, r in cfg["sec_fee_usd_per_million"]]
        self.day: date | None = None
        for v in (mult, self.floor, self.slip, self.taf, self.taf_max, *(r for _, r in self.sec)):
            if not v >= 0:
                raise ValueError(f"impossible cost {v}")

    def sec_rate(self, day: date) -> float:
        rate = None
        for start, r in self.sec:
            if day >= start:
                rate = r
        if rate is None:
            raise ValueError(f"no SEC fee rate for {day}")
        return rate

    def cost_bps(self, ref_bar=None, qty: int = 0) -> float:
        half, slip = self.base.half_spread_bps, self.slip
        if ref_bar is not None and ref_bar.close > 0:
            rng = max(0.0, (ref_bar.high - ref_bar.low) / ref_bar.close * 1e4)
            half = max(half, self.base.spread_range_frac * rng, self.floor / ref_bar.close * 1e4)
            slip += impact_bps(self.base.impact_coef, rng, half, qty, ref_bar.volume)
        return self.mult * (half + slip)

    def market_fill(self, side: int, ref_price: float, ref_bar=None, qty: int = 0) -> float:
        return ref_price * (1 + side * self.cost_bps(ref_bar, qty) / 1e4)

    def fees(self, side: int, qty: int, price: float) -> float:
        if side >= 0:
            return 0.0
        return abs(qty) * self.sec_rate(self.day) * price + min(abs(qty) * self.taf, self.taf_max)


class Dated(Strategy):
    """Tells the cost model the date, and optionally hands signals over ``delay`` minutes late."""

    def __init__(self, inner: Strategy, costs=None, delay: int = 0):
        self.inner, self.costs, self.delay = inner, costs, delay
        self.name, self.max_signal_age = inner.name, inner.max_signal_age
        self.late: deque = deque()

    def on_day(self, day) -> None:
        if self.costs is not None:
            self.costs.day = day
        self.late.clear()
        self.inner.on_day(day)

    def on_fill(self, signal, qty) -> None:
        self.inner.on_fill(signal, qty)

    def on_bar(self, bar, position):
        sigs = self.inner.on_bar(bar, position) or []
        if not self.delay:
            return sigs
        due = [s for t, s in self.late if t <= bar.ts]
        self.late = deque((t, s) for t, s in self.late if t > bar.ts)
        self.late.extend((bar.ts + timedelta(minutes=self.delay), s) for s in sigs)
        return due


# ---------------------------------------------------------------- sessions

def sessions(bars: list[Bar], cal: dict, cfg: dict) -> tuple[list[date], dict[date, list[Bar]], dict[date, str]]:
    """(expected sessions, usable bars per session, excluded session -> reason)."""
    start, end = date.fromisoformat(cfg["start"]), date.fromisoformat(cfg["end"])
    holidays, early = set(cal["holidays"]), set(cal["early_close_13_00"])
    expected, d = [], start
    while d <= end:
        if d.weekday() < 5 and d.isoformat() not in holidays:
            expected.append(d)
        d += timedelta(days=1)
    by: dict[date, list[Bar]] = {}
    for b in bars:
        close = time(13, 0) if b.ts.date().isoformat() in early else time(16, 0)
        if time(9, 30) <= b.ts.time() < close:
            by.setdefault(b.ts.date(), []).append(b)
    good, bad = {}, {}
    for d in expected:
        bs = by.get(d, [])
        n = 210 if d.isoformat() in early else 390
        if not bs:
            bad[d] = "no bars"
        elif (bs[0].ts - datetime.combine(d, time(9, 30))) > timedelta(minutes=cfg["max_first_bar_delay_min"]):
            bad[d] = f"first bar at {bs[0].ts:%H:%M}"
        elif len(bs) < cfg["min_bar_share"] * n:
            bad[d] = f"{len(bs)} of {n} minutes"
        else:
            good[d] = bs
    return expected, good, bad


def missing_report(expected, good, bad) -> dict:
    """Would dropping these sessions flatter the result? Compare the days next to them."""
    rng = {d: (max(b.high for b in bs) / min(b.low for b in bs) - 1) * 100 for d, bs in good.items()}
    near = set()
    for i, d in enumerate(expected):
        if d in bad:
            near.update(x for x in expected[max(0, i - 2):i + 3] if x in good)
    med = lambda v: round(float(np.median(v)), 3) if len(v) else None  # noqa: E731
    return {"excluded": {str(d): why for d, why in sorted(bad.items())}, "count": len(bad),
            "share": round(len(bad) / len(expected), 4),
            "median_range_pct_all": med(list(rng.values())),
            "median_range_pct_within_2_sessions_of_excluded": med([rng[d] for d in near])}


# ---------------------------------------------------------------- statistics

def block_means(x: np.ndarray, block: float, draws: int, seed: int) -> tuple[np.ndarray, np.ndarray]:
    """Stationary bootstrap (Politis and Romano): (mean, standard deviation) of each draw."""
    rng = np.random.default_rng(seed)
    n = len(x)
    mu, sd = np.empty(draws), np.empty(draws)
    for j in range(draws):
        new = rng.random(n) < 1.0 / block
        new[0] = True
        starts = rng.integers(0, n, n)
        run = np.maximum.accumulate(np.where(new, np.arange(n), 0))
        s = x[(starts[run] + np.arange(n) - run) % n]
        mu[j], sd[j] = s.mean(), s.std()
    return mu, sd


def bootstrap(x: np.ndarray, block: float, draws: int, seed: int) -> dict:
    mu, sd = block_means(x, block, draws, seed)
    m = float(x.mean())
    sr = np.where(sd > 0, mu / np.where(sd > 0, sd, 1), 0.0) * math.sqrt(YEAR)
    return {"p_one_sided": float((1 + np.sum(mu - m >= m)) / (draws + 1)),
            "mean_daily_bps_p05": float(np.quantile(mu, .05) * 1e4), "mean_daily_bps_p95": float(np.quantile(mu, .95) * 1e4),
            "sharpe_p05": float(np.quantile(sr, .05)), "sharpe_p95": float(np.quantile(sr, .95))}


def verdict(p: float, sharpe_upper: float, stressed_mean: float, cfg: dict) -> str:
    if p < cfg["alpha_one_sided"] and stressed_mean > 0:
        return "proven_in_test"
    if sharpe_upper < cfg["economic_minimum_sharpe"]:
        return "not_viable"
    return "inconclusive"


# ---------------------------------------------------------------- one backtest

def simulate(good: dict[date, list[Bar]], cfg: dict, mult: float = 1.0, delay: int = 0, halt: bool = False,
             zero: bool = False, share: float = 1.0, borrow_rate: float = 0.0):
    """``share``: of the registered part of a minute's volume. Borrowed shares are not in the main result: the
    registration has them as a table of rates (``borrow`` in ``run``)."""
    s = cfg["strategy"]
    days = sorted(good)
    trade_from = days[cfg["data"]["warmup_sessions"]]
    inner = NoiseBoundaryMomentum(lookback=s["lookback"], every=s["every"], allow_short=s["allow_short"],
                                  min_history=s["min_history"], last_check=time.fromisoformat(s["last_check"]),
                                  trade_from=trade_from)
    costs = (CostModel(half_spread_bps=0, slippage_bps=0, sec_fee_rate=0, taf_per_share=0) if zero
             else DatedCosts(cfg["costs"], mult))
    limits = RiskLimits(allow_short=s["allow_short"]) if halt else RiskLimits(allow_short=s["allow_short"], max_drawdown_frac=1.0)
    bt = Backtester(Dated(inner, None if zero else costs, delay), limits, costs, cfg["engine"]["equity"],
                    max_participation=share * cfg["engine"].get("max_participation", PARTICIPATION), borrow_rate=borrow_rate)
    res = bt.run([b for d in days for b in good[d]])
    closes = {}
    for ts, eq in res.equity_curve:
        closes[ts.date()] = eq
    prev, rets = cfg["engine"]["equity"], {}
    for d in days:
        if d >= trade_from:
            rets[d] = closes[d] / prev - 1
        prev = closes[d]
    return res, rets


def stats(rets: dict, trades: list) -> dict:
    x = np.array([rets[d] for d in sorted(rets)])
    pnl = [t.net_pnl for t in trades]
    win, loss = sum(p for p in pnl if p > 0), -sum(p for p in pnl if p <= 0)
    eq = np.concatenate([[1.0], np.cumprod(1 + x)])
    sd = x.std()
    return {"sessions": len(x), "trades": len(trades), "mean_daily_bps": round(float(x.mean() * 1e4), 4),
            "sharpe": round(float(x.mean() / sd * math.sqrt(YEAR)), 3) if sd > 0 else None,
            "total_return": round(float(eq[-1] - 1), 5),
            "max_drawdown": round(float((1 - eq / np.maximum.accumulate(eq)).max()), 5),
            "profit_factor": round(win / loss, 3) if loss > 0 else None,
            "win_rate": round(sum(p > 0 for p in pnl) / len(pnl), 4) if pnl else None,
            "avg_r": round(float(np.mean([t.r_multiple for t in trades])), 4) if trades else None,
            "avg_net_bps": round(float(np.mean([t.net_pnl / (t.qty * t.entry_price) * 1e4 for t in trades])), 3) if trades else None}


def run(bars: list[Bar], cfg: dict, cal: dict) -> dict:
    expected, good, bad = sessions(bars, cal, cfg["data"])
    t = cfg["test"]
    res, rets = simulate(good, cfg)
    x = np.array([rets[d] for d in sorted(rets)])
    main = bootstrap(x, t["mean_block_days"], t["draws"], t["seed"])
    stress_res, stress = simulate(good, cfg, mult=cfg["costs"]["stress_multiplier"])
    stressed_mean = float(np.mean(list(stress.values())))
    first = min(rets)
    trades = res.trades
    by_day: dict[date, list] = {}
    for tr in trades:
        by_day.setdefault(tr.entry_ts.date(), []).append(tr)

    def without_best(frac: float) -> dict:
        k = math.ceil(frac * len(trades))
        best = sorted(trades, key=lambda q: q.net_pnl, reverse=True)[:k]
        left = sum(q.net_pnl for q in trades) - sum(q.net_pnl for q in best)
        return {"removed": k, "net_pnl_left": round(left, 2)}

    def borrow(rate: float) -> dict:
        eq = {}
        cur = cfg["engine"]["equity"]
        for d in sorted(rets):
            eq[d] = cur
            cur *= 1 + rets[d]
        y = {d: rets[d] - sum(q.qty * q.entry_price for q in by_day.get(d, []) if q.side < 0) * rate / 360 / eq[d] for d in rets}
        return {**{k: v for k, v in stats(y, trades).items() if k in ("mean_daily_bps", "sharpe", "total_return")},
                "p_one_sided": round(bootstrap(np.array([y[d] for d in sorted(y)]), t["mean_block_days"], t["draws"], t["seed"])["p_one_sided"], 4)}

    def sub(sel) -> dict:
        ts = [q for q in trades if sel(q)]
        return {"trades": len(ts), "net_pnl": round(sum(q.net_pnl for q in ts), 2),
                "avg_r": round(float(np.mean([q.r_multiple for q in ts])), 4) if ts else None}

    thin_res, thin = simulate(good, cfg, share=LIQUIDITY["a_fifth_of_the_volume"]["share"])
    rent = {f"{r:.3f}": borrow(r) for r in cfg["costs"]["borrow_annual_rates"]}
    held = {"a_fifth_of_the_volume": stats(thin, thin_res.trades)["mean_daily_bps"], "assumed_costs_x2": stressed_mean * 1e4,
            "highest_borrow_rate": min(v["mean_daily_bps"] for v in rent.values())}
    said = verdict(main["p_one_sided"], main["sharpe_p95"], stressed_mean, t)
    delays = {}
    for m in (1, 2):
        r, y = simulate(good, cfg, delay=m)
        delays[f"{m}_min"] = stats(y, r.trades)
    halt_res, halt = simulate(good, cfg, halt=True)
    zero_res, zero = simulate(good, cfg, zero=True)
    padded = np.concatenate([x, np.zeros(sum(d >= first for d in bad))])
    return {
        "verdict": "inconclusive" if said == "proven_in_test" and min(held.values()) <= 0 else said,
        "bounds": {k: round(v, 4) for k, v in held.items()}, "assumed": {**res.assumed, "partial_fills": res.partial_fills, "unreal_fills": round(res.unreal(), 5)},
        "main": {**stats(rets, trades), **{k: round(v, 4) for k, v in main.items()}},
        "stressed_costs_x2": stats(stress, stress_res.trades),
        "first_session": str(first), "last_session": str(max(rets)),
        "missing": missing_report(expected, good, bad),
        "by_year": {y: {**stats({d: r for d, r in rets.items() if d.year == y}, [q for q in trades if q.entry_ts.year == y])}
                    for y in sorted({d.year for d in rets})},
        "by_side": {"long": sub(lambda q: q.side > 0), "short": sub(lambda q: q.side < 0)},
        "without_best_trades": {"1%": without_best(.01), "5%": without_best(.05)},
        "delayed_signals": delays,
        "with_5pct_drawdown_halt": {**stats(halt, halt_res.trades), "halted": halt_res.halted},
        "zero_costs": stats(zero, zero_res.trades),
        "borrow": rent,
        "block_sensitivity": {str(b): {k: round(v, 4) for k, v in bootstrap(x, b, t["draws"], t["seed"]).items()}
                              for b in t["sensitivity_blocks"]},
        "excluded_as_zero": {k: round(v, 4) for k, v in bootstrap(padded, t["mean_block_days"], t["draws"], t["seed"]).items()},
        "rejections": dict(res.rejections), "delayed_fills": res.delayed_fills,
        "daily_returns": {"calendar": "NYSE sessions; null = excluded for missing data",
                          "values": {str(d): (round(rets[d], 9) if d in rets else None) for d in expected if d >= first}},
        "trades": [[q.entry_ts.isoformat(), q.exit_ts.isoformat(), q.side, q.qty, round(q.entry_price, 4), round(q.exit_price, 4),
                    round(q.net_pnl, 2), round(q.r_multiple, 4), q.exit_reason] for q in trades],
    }


def report(r: dict) -> str:
    m = r["main"]
    out = [f"VERDICT: {r['verdict']}",
           f"{r['first_session']}..{r['last_session']}: {m['sessions']} sessions, {m['trades']} trades, excluded {r['missing']['count']}",
           f"mean {m['mean_daily_bps']} bps/day, Sharpe {m['sharpe']} (5-95%: {m['sharpe_p05']}..{m['sharpe_p95']}), p {m['p_one_sided']}",
           f"avg R {m['avg_r']}, net {m['avg_net_bps']} bps/trade, PF {m['profit_factor']}, return {m['total_return']:.2%}, max DD {m['max_drawdown']:.2%}",
           "", f"{'case':<22} {'mean bps':>9} {'Sharpe':>7} {'avg R':>8} {'PF':>6} {'trades':>7}"]
    rows = [("zero costs", r["zero_costs"]), ("costs x2", r["stressed_costs_x2"]), ("5% halt on", r["with_5pct_drawdown_halt"]),
            *((f"delay {k}", v) for k, v in r["delayed_signals"].items()), *((str(y), v) for y, v in r["by_year"].items())]
    for k, v in rows:
        out.append(f"{k:<22} {v['mean_daily_bps']:>9} {v['sharpe'] or 0:>7} {v['avg_r'] or 0:>8} {v['profit_factor'] or 0:>6} {v['trades']:>7}")
    for k in ("bounds", "assumed", "by_side", "without_best_trades", "borrow", "block_sensitivity", "excluded_as_zero", "missing", "rejections"):
        out.append(f"{k}: {json.dumps(r[k])}")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["lock", "check", "run"])
    ap.add_argument("--id", required=True)
    ap.add_argument("--csv")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    lock = os.path.join(PREREG, f"{a.id}.lock.json")
    done = os.path.join(PREREG, f"{a.id}.result.json")
    if a.cmd == "lock":
        if os.path.exists(done):
            raise SystemExit("a result exists: the registration can no longer change")
        if unnamed(load_prereg(a.id)):
            raise SystemExit(f"the registration does not name: {', '.join(unnamed(load_prereg(a.id)))}")
        with open(lock, "w", encoding="utf-8") as f:
            json.dump({"id": a.id, "python": "3.12", "sha256": hashes(a.id)}, f, indent=1)
            f.write("\n")
        return 0
    diff = check_lock(a.id)
    if diff:
        raise SystemExit(f"not the registered version: {diff}")
    print("lock ok:", a.id)
    if a.cmd == "check":
        return 0
    if os.path.exists(done):
        raise SystemExit("this registration has already been run")
    cfg = load_prereg(a.id)
    with open(os.path.join(PREREG, cfg["data"].get("calendar", "nyse-2016-2023.json")), encoding="utf-8") as f:
        cal = json.load(f)
    res = run(load_csv(a.csv, cfg["data"]["symbol"]), cfg, cal)
    data = provenance(a.csv)
    if doubts(data) and res["verdict"] == "proven_in_test":
        res["verdict"] = "inconclusive"
    res = {"id": a.id, "data": data, "doubts": doubts(data), "data_sha256": sha256(a.csv), "lock_sha256": sha256(lock), "python": platform.python_version(),
           "numpy": np.__version__, "commit": os.environ.get("GITHUB_SHA"), "run": os.environ.get("GITHUB_RUN_ID"), **res}
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    print(report(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
