"""Noise-boundary intraday momentum, after Zarattini, Aziz & Barbon (2024),
"Beat the Market: An Effective Intraday Momentum Strategy for S&P500 ETF (SPY)".

Idea: most intraday moves stay inside a "noise area" whose width, at each time of
day, is the average absolute move from the open at that time over the last
``lookback`` sessions. A close outside it at a half-hour check suggests real
demand imbalance, which tends to persist into the close. Why this should survive
costs where ORB did not: it trades at most a few times a day, only at half-hour
checks, and its stop sits at the gap-adjusted open, about one noise width away
(typically 30-60 bps on SPY), so a 3-4 bps round trip costs well under 0.1 R.

Rules, all fixed before any test on real data (one trial per symbol and side setting):
- sigma(k) = mean over the previous ``lookback`` sessions of |close / open - 1| at
  half-hour check k (the first bar closing at or after 10:00, 10:30, ...).
- upper = max(open, previous close) * (1 + sigma); lower = min(open, previous close) * (1 - sigma).
- At a check up to ``last_check``: flat and close > upper -> long, protective stop at
  max(open, previous close); short mirror only when ``allow_short``.
- At every check while in a position: exit if the close is back inside
  max(upper, VWAP) (long) or min(lower, VWAP) (short). The engine flattens at 15:55.
- No trades without ``min_history`` of the last ``lookback`` values for the check,
  a previous close, or a session that starts after ``max_open_delay``.

Session VWAP comes from minute HLC3 x volume. IEX volume is partial, so VWAP is an
approximation. While the session has shown no volume at all there is no VWAP: nothing is entered, and an
open position is judged by the noise area alone, so its exit never waits for a volume.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from math import isfinite

from ..hours import close_time
from ..models import Bar, Position, Signal
from ..strategy import Strategy


@dataclass
class _Day:
    date: object
    open: float
    prev_close: float | None
    valid: bool
    moves: dict = field(default_factory=dict)  # check index -> |close/open - 1|
    last_check: int = 0
    pv: float = 0.0
    vol: float = 0.0
    close: float = 0.0
    last: datetime | None = None                # its newest bar

    def whole(self) -> bool:
        """Did we see its close? The last price before a hole in the data is not the previous close."""
        end = datetime.combine(self.date, close_time(self.date))
        return self.valid and self.last is not None and end - self.last <= timedelta(minutes=10)


class NoiseBoundaryMomentum(Strategy):
    name = "noise_momentum"
    max_signal_age = timedelta(minutes=1)

    def __init__(self, lookback: int = 14, every: int = 30, allow_short: bool = False,
                 min_history: int = 10, last_check: time = time(15, 30),
                 session_open: time = time(9, 30), max_open_delay: int = 5, trade_from=None):
        self.trade_from = trade_from  # warm-up: no entries before this date
        self.lookback, self.every, self.allow_short = lookback, every, allow_short
        self.min_history, self.last_check = min_history, last_check
        self.session_open, self.max_open_delay = session_open, max_open_delay
        self.history: dict[str, deque] = {}
        self.today: dict[str, _Day] = {}

    def on_day(self, day) -> None:
        # Sessions roll over inside on_bar, so state survives the engine's per-day hook.
        pass

    def _roll(self, bar: Bar) -> _Day:
        sym, d = bar.symbol, self.today.get(bar.symbol)
        if d is not None and d.date == bar.ts.date():
            return d
        prev_close = None
        if d is not None:
            if d.valid:
                self.history.setdefault(sym, deque(maxlen=self.lookback)).append(d.moves)
            # Four days: the longest weekend. Further back, a session is missing and its close is unknown.
            prev_close = d.close if d.close and d.whole() and (bar.ts.date() - d.date).days <= 4 else None
        opened = datetime.combine(bar.ts.date(), self.session_open)
        valid = (bar.ts - opened) <= timedelta(minutes=self.max_open_delay) and bar.open > 0
        d = _Day(bar.ts.date(), bar.open, prev_close, valid)
        self.today[sym] = d
        return d

    def sigma(self, symbol: str, check: int) -> float | None:
        vals = [m[check] for m in self.history.get(symbol, ()) if check in m]
        if len(vals) < self.min_history:
            return None
        return sum(vals) / len(vals)

    def on_bar(self, bar: Bar, position: Position | None) -> list[Signal]:
        if not all(isfinite(x) for x in (bar.open, bar.high, bar.low, bar.close)):
            return []
        d = self._roll(bar)
        if bar.volume > 0 and isfinite(bar.volume):
            d.pv += (bar.high + bar.low + bar.close) / 3 * bar.volume
            d.vol += bar.volume
        d.close, d.last = bar.close, bar.ts
        opened = datetime.combine(bar.ts.date(), self.session_open)
        closes_at = bar.ts + timedelta(minutes=1)
        check = int((closes_at - opened).total_seconds() // 60) // self.every
        if check <= d.last_check or not d.valid:
            return []
        d.last_check = check
        d.moves[check] = abs(bar.close / d.open - 1)
        sig = self.sigma(bar.symbol, check)
        if (sig is None or d.prev_close is None) and position is None:
            return []
        # A position is never left without its exit because history is missing: the area then has no width,
        # and the reference is the open alone.
        sig, before = sig or 0.0, d.open if d.prev_close is None else d.prev_close
        hi_ref, lo_ref = max(d.open, before), min(d.open, before)
        upper, lower = hi_ref * (1 + sig), lo_ref * (1 - sig)
        vwap = d.pv / d.vol if d.vol > 0 else None
        sym, c = bar.symbol, bar.close
        if position is not None:
            if position.side > 0 and c < (upper if vwap is None else max(upper, vwap)):
                return [Signal(sym, 0, reason="noise trail")]
            if position.side < 0 and c > (lower if vwap is None else min(lower, vwap)):
                return [Signal(sym, 0, reason="noise trail")]
            return []
        if vwap is None or closes_at.time() > self.last_check or (self.trade_from and bar.ts.date() < self.trade_from):
            return []
        if c > upper:
            return [Signal(sym, 1, stop=hi_ref, reason=f"noise up k{check}")]
        if self.allow_short and c < lower:
            return [Signal(sym, -1, stop=lo_ref, reason=f"noise down k{check}")]
        return []
