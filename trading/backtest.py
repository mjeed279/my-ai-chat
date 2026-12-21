"""Event-driven intraday backtester.

Rules that keep results honest:
- A signal made at a bar's close is filled at the next bar's open, never the same bar.
- Pending signals never carry across sessions; every position is flat by ``flatten_at``.
- When a bar touches both the stop and the target, the stop is assumed to fill first.
- A bar that opens beyond the stop fills at the open (gap), with slippage.
- Targets fill only when the price trades through them, at the target price.
- The risk layer sizes every entry and flattens everything when a loss limit is hit.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import groupby

from .costs import CostModel
from .models import Bar, Position, Signal, Trade
from .risk import RiskLimits, RiskManager


@dataclass
class Result:
    initial_equity: float
    equity_curve: list[tuple[datetime, float]] = field(default_factory=list)
    trades: list[Trade] = field(default_factory=list)
    rejections: Counter = field(default_factory=Counter)
    delayed_fills: int = 0   # entries filled more than one minute after the signal (data gaps)
    halted: bool = False


class Backtester:
    def __init__(self, strategy, limits: RiskLimits | None = None,
                 costs: CostModel | None = None, initial_equity: float = 100_000.0):
        self.strategy = strategy
        self.limits = limits or RiskLimits()
        self.costs = costs or CostModel()
        self.initial_equity = initial_equity

    def run(self, bars: list[Bar]) -> Result:
        bars = sorted(bars, key=lambda b: (b.ts, b.symbol))
        groups = [(ts, list(g)) for ts, g in groupby(bars, key=lambda b: b.ts)]
        res = Result(self.initial_equity)
        risk = RiskManager(self.limits, self.initial_equity)
        self._cash = self.initial_equity
        self._pos: dict[str, Position] = {}
        self._marks: dict[str, float] = {}
        self._prev: dict = {}   # last completed bar per symbol: the cost model's reference
        pending: dict[str, tuple[Signal, datetime]] = {}
        day = None

        for i, (ts, group) in enumerate(groups):
            if ts.date() != day:
                day = ts.date()
                pending.clear()
                risk.on_new_day(day, self._equity())
                if hasattr(self.strategy, "on_day"):
                    self.strategy.on_day(day)
            last_of_day = i + 1 == len(groups) or groups[i + 1][0].date() != day

            for bar in group:
                sym = bar.symbol
                ref = self._prev.get(sym)
                if sym in pending:
                    sig, sig_ts = pending.pop(sym)
                    if sig.side == 0:
                        if sym in self._pos:
                            p = self._pos[sym]
                            self._close(sym, self.costs.market_fill(-p.side, bar.open, ref, p.qty),
                                        ts, "signal_exit", res)
                    else:
                        self._enter(sig, sig_ts, bar, risk, res)
                if sym in self._pos:
                    hit = self._exit_hit(self._pos[sym], bar, ref)
                    if hit:
                        self._close(sym, hit[0], ts, hit[1], res)
                self._marks[sym] = bar.close
                self._prev[sym] = bar

            stop_all = risk.update(self._equity())
            if stop_all and (self._pos or pending):
                pending.clear()
                self._flatten(ts, "risk_halt", res)
                stop_all = risk.update(self._equity())
            closing = ts.time() >= self.limits.flatten_at or last_of_day
            if closing:
                pending.clear()
                self._flatten(ts, "end_of_day", res)
            # Strategies see every bar so their indicators stay current; signals are
            # kept only while new orders are allowed.
            for bar in group:
                for sig in self.strategy.on_bar(bar, self._pos.get(bar.symbol)) or []:
                    if sig.symbol != bar.symbol:
                        continue
                    if closing or stop_all:
                        res.rejections["after_flatten" if closing else "blocked_halt"] += 1
                    else:
                        pending[sig.symbol] = (sig, ts)
            res.equity_curve.append((ts, self._equity()))

        res.halted = risk.halted
        return res

    # internals -----------------------------------------------------------
    def _equity(self) -> float:
        return self._cash + sum(p.qty * self._marks.get(s, p.entry_price) for s, p in self._pos.items())

    def _enter(self, sig: Signal, sig_ts: datetime, bar: Bar, risk: RiskManager, res: Result) -> None:
        ref = self._prev.get(sig.symbol)
        price = self.costs.market_fill(sig.side, bar.open, ref)
        marks = dict(self._marks)
        qty, why = risk.size(sig, price, self._equity(), self._pos, marks, bar.ts, sig_ts,
                             getattr(self.strategy, "max_signal_age", None))
        if not qty:
            res.rejections[why] += 1
            return
        price = self.costs.market_fill(sig.side, bar.open, ref, qty)   # add size-dependent impact
        if sig.target is not None and (sig.target - price) * sig.side <= 0:
            risk.trades_today -= 1   # sized but not taken
            res.rejections["target_passed"] += 1
            return
        if bar.ts - sig_ts > timedelta(minutes=1):
            res.delayed_fills += 1
        signed = qty * sig.side
        fees = self.costs.fees(sig.side, qty, price)
        self._cash -= signed * price + fees
        self._pos[sig.symbol] = Position(sig.symbol, signed, price, sig.stop, sig.target,
                                         bar.ts, fees, sig.reason)

    def _exit_hit(self, p: Position, bar: Bar, ref=None) -> tuple[float, str] | None:
        s = p.side
        exit_side = -s
        if (bar.open - p.stop) * s <= 0:
            return self.costs.market_fill(exit_side, bar.open, ref, p.qty), "stop_gap"
        if ((bar.low if s > 0 else bar.high) - p.stop) * s <= 0:
            return self.costs.market_fill(exit_side, p.stop, ref, p.qty), "stop"
        if p.target is not None:
            if (bar.open - p.target) * s > 0:
                return self.costs.market_fill(exit_side, bar.open, ref, p.qty), "target_gap"
            if ((bar.high if s > 0 else bar.low) - p.target) * s > 0:
                return p.target, "target"
        return None

    def _close(self, sym: str, price: float, ts: datetime, why: str, res: Result) -> None:
        p = self._pos.pop(sym)
        exit_side = -p.side
        fees = self.costs.fees(exit_side, p.qty, price)
        self._cash += p.qty * price - fees
        self._marks[sym] = price
        total_fees = p.entry_fees + fees
        pnl = p.qty * (price - p.entry_price) - total_fees
        risk_amt = abs(p.qty) * abs(p.entry_price - p.stop)
        res.trades.append(Trade(sym, p.side, abs(p.qty), p.entry_ts, ts, p.entry_price, price,
                                total_fees, pnl, risk_amt, why, p.reason))

    def _flatten(self, ts: datetime, why: str, res: Result) -> None:
        for sym in list(self._pos):
            p = self._pos[sym]
            self._close(sym, self.costs.market_fill(-p.side, self._marks.get(sym, p.entry_price),
                                                    self._prev.get(sym), p.qty), ts, why, res)
