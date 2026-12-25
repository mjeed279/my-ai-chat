"""Leverage up to 40x, by simulation only. No broker offers most of it on US stocks.

Four different things, never mixed:

1. opportunity multiplier: size of one trade relative to an ordinary one (trading/skill.py);
2. isolated leverage: a trade gets ``margin`` (a share of equity) and controls margin x leverage;
   it is liquidated on its own margin and cannot take more, except through a gap;
3. portfolio exposure: everything held, over equity. This is what decides profit and ruin;
4. broker buying power: 2x on the project's account today; maintenance 25% long, 30% short.

Two margin regimes:
- ``broker``: exposure capped by the maintenance rule, liquidation on breach;
- ``hypothetical``: a futures-like rule for any level: initial margin 1/leverage, maintenance
  half of it, liquidation 5 bps worse than its price. An assumption, labelled as such.

Inside a minute, prices reach the nearer level first. So when both the stop and the
liquidation price lie on the losing side, the nearer one is hit first and no trade-by-trade
data is needed; a bar that *opens* beyond a level fills at that open. For several positions at
once the worst case is taken: every position at its worst price of the minute together.

Holes in liquidity: a level is a price where the sale starts, not where it fills. Bars show a jump
over a level (fill at the open), and a ``thin`` book is simulated by selling at the worst price of
the minute. ``halted``: from the moment a stop or a liquidation is due, the stock cannot be sold for
``HALT_MIN`` minutes, and then at the worst price since: a long trading halt, on every such exit. A jump past every
bar of these years is not in the data: ``gap`` in ``study`` states what one costs. ``below_zero`` counts the
times the account would owe money. A short pays for one day of borrowed shares.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from .costs import BORROW_ANNUAL
from .skill import expected_shortfall

LEVELS = (0.25, 0.5, 1, 2, 3, 4, 5, 10, 15, 20, 25, 30, 35, 40)
MARGINS = (0.01, 0.025, 0.05, 0.10, 0.25, 1.0)
MAINT = {1: 0.25, -1: 0.30}
LIQ_SLIP = 5e-4
HALT_MIN = 30
YEAR = 252


@dataclass
class Path:
    """One trade, prices relative to the entry reference price. Round-trip cost as a fraction of
    notional = ``cost`` + ``impact`` x sqrt(shares): it grows with the position."""
    side: int
    entry_ts: datetime
    stop: float                    # adverse distance to the stop (positive fraction)
    cost: float                    # round trip: spreads, slippage, fees
    opens: np.ndarray              # signed move in the trade's favour at each minute's open
    worst: np.ndarray              # ... at its worst price
    last: float                    # signed move at the planned exit, if nothing stops it earlier
    exit_at_open: bool             # the planned exit is the last bar's open, not its close
    minutes: int = 0
    impact: float = 0.0            # round-trip impact per sqrt(share)
    price: float = 1.0

    def round_trip(self, exposure: float, account: float, mult: float = 1.0) -> float:
        return mult * (self.cost + self.impact * math.sqrt(max(0.0, exposure) * account / self.price))


def from_book(book) -> list[list[Path]]:
    """Paths of every session of a ``trading.sizing.Book`` (prices and costs of the base trade)."""
    out = []
    for d in book.days:
        rows = []
        book.costs.day = d
        for s, stop, why, bars, e in book.trades[d]:
            ref, seg = bars[e].open, bars[e:]
            at_open = why in ("signal_exit", "stop_gap")
            leave = bars[-1] if not at_open and why != "stop" else bars[-2] if len(bars) > 1 else bars[-1]
            cost = impact = 0.0
            for r in (bars[0] if e else None, leave):                  # the bars the engine prices each fill from
                c0 = book.costs.cost_bps(r)
                cost += c0 / 1e4
                impact += (book.costs.cost_bps(r, 1) - c0) / 1e4       # the model adds coef x range x sqrt(shares / volume)
            cost += book.costs.fees(-1, 1, ref) / ref + (BORROW_ANNUAL / 360 if s < 0 else 0.0)
            opens = np.array([s * (b.open / ref - 1) for b in seg])
            worst = np.array([s * ((b.low if s > 0 else b.high) / ref - 1) for b in seg])
            last = opens[-1] if at_open else s * (seg[-1].close / ref - 1)
            rows.append(Path(s, bars[e].ts, s * (1 - stop / ref), cost, opens, worst, float(last), at_open, len(seg), impact, ref))
        out.append(rows)
    return out


def outcome(p: Path, liq: float | None, thin: bool = False, halt: int = 0) -> tuple[float, str]:
    """(signed price move at the exit, reason). ``liq``: adverse distance to liquidation. ``thin``:
    stops and liquidations fill at the worst price of their minute instead of at their level; ``halt``: at the worst price of
    the next ``halt`` minutes as well."""
    n = len(p.opens)
    if halt:
        move, why = outcome(p, liq, True)
        if why == "planned":
            return move, why
        near = p.stop if liq is None else min(p.stop, liq)
        j = next(j for j in range(n) if p.opens[j] <= -near or p.worst[j] <= -near)
        return min(move, float(p.worst[j:j + halt + 1].min()) - (LIQ_SLIP if why == "liquidated" else 0.0)), why
    near = p.stop if liq is None else min(p.stop, liq)
    for j in range(n):
        if p.opens[j] <= -near and j > 0 or (liq is not None and p.opens[j] <= -liq):
            why = "liquidated" if liq is not None and p.opens[j] <= -liq else "stop"
            return float(p.opens[j]) - (LIQ_SLIP if why == "liquidated" else 0.0), why
        if j == n - 1 and p.exit_at_open:
            return p.last, "planned"
        if p.worst[j] <= -near:
            worst = float(p.worst[j]) if thin else math.inf
            if liq is not None and liq < p.stop:
                return min(-liq, worst) - LIQ_SLIP, "liquidated"
            return min(-p.stop, worst), "stop"
    return p.last, "planned"


def isolated(p: Path, margin: float, lev: float, extra_cost: float = 0.0, mult: float = 1.0, account: float = 100_000.0) -> tuple[float, str]:
    """Return on equity of one trade with its own margin. Liquidation when half the margin is gone."""
    move, why = outcome(p, 0.5 / lev)
    pnl = margin * lev * (move - p.round_trip(margin * lev, account, mult) - extra_cost)
    return (max(pnl, -margin) if why == "liquidated" and move > -1.0 / lev else pnl), why


def portfolio(p: Path, exposure: float, regime: str, extra_cost: float = 0.0, mult: float = 1.0,
              account: float = 100_000.0, thin: bool = False, halt: int = 0) -> tuple[float, str, float]:
    """(return on equity, reason, exposure really taken) with the whole account behind the trade."""
    if regime == "broker":
        m = MAINT[p.side]
        exposure = min(exposure, 1 / m)
        # equity 1 - E*a (adverse move a) meets maintenance m*E*(1 - side*a)
        liq = (1 / exposure - m) / (1 - p.side * m) if exposure > 0 else math.inf
        liq = max(liq, 0.0)
    else:
        liq = 0.5 / exposure if exposure > 1 else 1.0
    move, why = outcome(p, liq, thin, halt)
    return exposure * (move - p.round_trip(exposure, account, mult) - extra_cost), why, exposure


def session_returns(sessions: list[list[Path]], fn, daily_limit: float | None = None) -> tuple[np.ndarray, dict]:
    """Compounds the trades of each session. ``fn(path) -> (return, reason, ...)``."""
    out, count = np.zeros(len(sessions)), {"planned": 0, "stop": 0, "liquidated": 0, "below_zero": 0}
    for i, rows in enumerate(sessions):
        eq = 1.0
        for p in rows:
            r = fn(p)
            count[r[1]] += 1
            count["below_zero"] += int(r[0] < -1)
            eq *= max(0.0, 1 + r[0])
            if eq == 0.0 or (daily_limit is not None and eq <= 1 - daily_limit):
                break
        out[i] = eq - 1
    return out, count


def together(positions: list[tuple[Path, float]], maintenance: float, account: float = 100_000.0) -> dict:
    """Several positions opened at once, aligned by minute, worst prices together.

    ``positions``: (path, exposure). Liquidates everything when equity falls to
    ``maintenance`` x the exposure still held. Returns the session's return and what happened."""
    n = max(len(p.opens) for p, _ in positions)
    fee = {id(p): p.round_trip(x, account) for p, x in positions}
    realised, live = 0.0, {k: v for k, v in enumerate(positions)}
    done = {}
    for j in range(n):
        for k in list(live):
            p, x = live[k]
            for level, tag in ((p.opens[j], "open"), (p.worst[j], "worst")):
                planned = j == len(p.opens) - 1 and p.exit_at_open and tag == "worst"
                if planned or level <= -p.stop:
                    move = p.last if planned else (level if tag == "open" and j else -p.stop)
                    realised += x * (move - fee[id(p)])
                    done[k] = "planned" if planned else "stop"
                    del live[k]
                    break
        held = sum(x for _, x in live.values())
        equity = 1 + realised + sum(x * (p.worst[j] - fee[id(p)]) for p, x in live.values())
        if live and equity <= maintenance * held:
            for k, (p, x) in live.items():
                realised += x * (p.worst[j] - LIQ_SLIP - fee[id(p)])
                done[k] = "liquidated"
            live = {}
        for k in list(live):
            p, x = live[k]
            if j == len(p.opens) - 1:
                realised += x * (p.last - fee[id(p)])
                done[k] = "planned"
                del live[k]
        if not live:
            break
    return {"return": max(-1.0, realised), "liquidated": sum(v == "liquidated" for v in done.values()), "ends": done}


def path_table(x: np.ndarray, idx: np.ndarray) -> dict:
    """Five-year outcomes of daily returns ``x`` over the bootstrap paths ``idx``."""
    eq = np.cumprod(np.maximum(1 + x[idx], 0.0), axis=1)
    peak = np.maximum(np.maximum.accumulate(eq, axis=1), 1.0)
    dd, low = (1 - eq / peak).max(axis=1), eq.min(axis=1)
    ann = eq[:, -1] ** (YEAR / idx.shape[1]) - 1
    return {"annual_median": round(float(np.median(ann)), 4), "annual_p05": round(float(np.quantile(ann, .05)), 4),
            "drawdown_median": round(float(np.median(dd)), 4),
            "p_lose": {f"{int(100 * L)}%": round(float((low <= 1 - L).mean()), 4) for L in (.10, .20, .50, .90)}}


def describe(x: np.ndarray, count: dict, idx: np.ndarray) -> dict:
    eq = np.concatenate([[1.0], np.cumprod(np.maximum(1 + x, 0.0))])
    return {"annual_return": round(float(eq[-1] ** (YEAR / len(x)) - 1), 4), "max_drawdown": round(float((1 - eq / np.maximum.accumulate(eq)).max()), 4),
            "worst_day": round(float(x.min()), 4), "es95": round(expected_shortfall(x), 5), "es99": round(expected_shortfall(x, .99), 5),
            "ends": count, "paths": path_table(x, idx)}


def parkinson(high, low) -> float:
    """Daily volatility from highs and lows (Parkinson 1980)."""
    r = np.log(np.asarray(high, float) / np.asarray(low, float))
    return float(math.sqrt((r ** 2).mean() / (4 * math.log(2))))


def volatility_forecasts(good: dict, window: int = 14) -> dict:
    """Which simple estimate best orders the next session's range? Rank correlation, no money."""
    from .opportunity import ranks
    days = sorted(good)
    hi, lo = (np.array([f(getattr(b, k) for b in good[d]) for d in days]) for f, k in ((max, "high"), (min, "low")))
    close = np.array([good[d][-1].close for d in days])
    nxt, est = [], {"parkinson": [], "mean_range": [], "close_to_close": []}
    for i in range(window + 1, len(days)):
        s = slice(i - window, i)
        est["parkinson"].append(parkinson(hi[s], lo[s]))
        est["mean_range"].append(float((hi[s] / lo[s] - 1).mean()))
        est["close_to_close"].append(float(np.diff(np.log(close[i - window - 1:i])).std()))
        nxt.append(math.log(hi[i] / lo[i]))
    r = ranks(np.array(nxt))
    return {k: round(float(np.corrcoef(ranks(np.array(v)), r)[0, 1]), 4) for k, v in est.items()}


def study(sessions: list[list[Path]], net: float, draws: int = 2000, seed: int = 20261222) -> dict:
    """All levels, both regimes, isolated margins, edge scenarios and one-off gaps."""
    from .sizing import draw_index
    idx = draw_index(len(sessions), draws, 5 * YEAR, 10, seed)
    edges = {"full": 0.0, "half": 0.5 * net, "none": net, "negative": 1.5 * net}
    out = {"portfolio": {}, "isolated": {}, "gap": {}, "note": "Hypothetical above 2x exposure: the account's broker does not offer it."}
    for L in LEVELS:
        row = {}
        for reg in ("broker", "hypothetical"):
            if reg == "broker" and L >= 1 / max(MAINT.values()):
                row[reg] = None                                   # at or past the maintenance limit: the order is refused
                continue
            row[reg] = {}
            for e, c in edges.items():
                row[reg][e] = describe(*session_returns(sessions, lambda p: portfolio(p, L, reg, c)), idx)
            row[reg]["costs_x2"] = describe(*session_returns(sessions, lambda p: portfolio(p, L, reg, 0.0, 2.0)), idx)
            row[reg]["thin_book"] = describe(*session_returns(sessions, lambda p: portfolio(p, L, reg, thin=True)), idx)
            row[reg]["halted"] = describe(*session_returns(sessions, lambda p: portfolio(p, L, reg, halt=HALT_MIN)), idx)
        out["portfolio"][f"{L:g}"] = row
        out["gap"][f"{L:g}"] = {f"{int(100 * g)}%": round(max(-1.0, -L * g), 4) for g in (.03, .05, .10, .20)}
        if L >= 1:
            out["isolated"][f"{L:g}"] = {f"{m:g}": {"exposure": round(m * L, 4), **{e: describe(*session_returns(sessions, lambda p: isolated(p, m, L, c)), idx)
                                                                                   for e, c in (("full", 0.0), ("half", 0.5 * net))}} for m in MARGINS}
    base = out["portfolio"]["1"]["hypothetical"]["full"]["es95"]
    for L, row in out["portfolio"].items():                       # the same tail risk as 1x
        f = row["hypothetical"]["full"]
        row["return_at_es_of_1x"] = round(f["annual_return"] * base / f["es95"], 4) if f["es95"] > 0 else None
    return out


def report(r: dict) -> str:
    L = [r["note"], f"{'exposure':>8} | broker rule: yr, maxDD, liquidated | hypothetical: yr, half edge, ES95, liquidated | P(lose 20/50/90%) full | half"]
    for k, v in r["portfolio"].items():
        b, h, f = v["broker"] and v["broker"]["full"], v["hypothetical"]["full"], v["hypothetical"]["half"]
        p, q = h["paths"]["p_lose"], f["paths"]["p_lose"]
        bro = f"{b['annual_return']:>8.1%} {b['max_drawdown']:>6.0%} {b['ends']['liquidated']:>5}" if b else f"{'refused':>21}"
        L.append(f"{k:>7}x | {bro} | {h['annual_return']:>8.1%} {f['annual_return']:>8.1%} "
                 f"{h['es95']:>6.1%} {h['ends']['liquidated']:>5} | {p['20%']:>4.0%} {p['50%']:>4.0%} {p['90%']:>4.0%} | {q['20%']:>4.0%} {q['50%']:>4.0%} {q['90%']:>4.0%}")
    L.append("isolated margin (full edge): leverage x margin -> exposure: yr, maxDD, liquidated, P(lose 50%)")
    for k, by in r["isolated"].items():
        L.append(f"{k:>7}x | " + " | ".join(f"{m}: {v['exposure']:g}x {v['full']['annual_return']:+.1%} {v['full']['max_drawdown']:.0%} {v['full']['ends']['liquidated']} "
                                             f"{v['full']['paths']['p_lose']['50%']:.0%}" for m, v in by.items()))
    if "volatility" in r:
        L.append(f"forecast of the next session's range (rank correlation): {r['volatility']}")
    return "\n".join(L)
