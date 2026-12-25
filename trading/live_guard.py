"""Checks between the live world and the engine (E3).

``trading/risk.py`` and ``trading/data.py`` are frozen by the hashes of registered results, so
the live runner wraps them instead of changing them: with valid numbers ``LiveRiskManager``
decides exactly as ``RiskManager`` does; with an invalid one it refuses and says why.

- ``LiveRiskManager``: a NaN or infinite price, stop, target, equity, position or mark, and a
  signal from the future, are refused by name. Equity that is not a number stops the day:
  ``RiskManager.update(nan)`` compares false with every limit and would let trading go on.
- ``BarFilter``: a live bar that cannot be true never reaches the strategy. A bar that is
  possible but extreme waits for the next one: confirmed, both are passed on; alone, it is dropped. A wick far beyond
  the usual minute is cut.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, time, timedelta
from statistics import median

from .models import Bar
from .risk import RiskManager


def finite(*xs) -> bool:
    return all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in xs)


def price(x) -> bool:
    return finite(x) and x > 0


class LiveRiskManager(RiskManager):
    invalid = False                       # the day was stopped by a number that is not one

    def on_new_day(self, day, equity: float) -> None:
        ok = price(equity)
        super().on_new_day(day, equity if ok else self.day_start)
        self.invalid = False
        if not ok:
            self.day_halted = self.invalid = True

    def update(self, equity: float) -> bool:
        if not finite(equity):
            self.day_halted = self.invalid = True
            return True
        return super().update(equity)

    def size(self, signal, price_, equity, positions, marks, ts, signal_ts, max_age=None):
        if not price(price_):
            return 0, "invalid_price"
        if not price(equity):
            return 0, "invalid_equity"
        if signal.stop is not None and not price(signal.stop):
            return 0, "invalid_stop"
        if signal.target is not None and not price(signal.target):
            return 0, "invalid_target"
        for s, p in positions.items():
            if not finite(p.qty) or not price(marks.get(s, p.entry_price)):
                return 0, "invalid_position"
        if signal_ts > ts:
            return 0, "future_signal"
        return super().size(signal, price_, equity, positions, marks, ts, signal_ts, max_age)


@dataclass
class BarFilter:
    max_minute_move: float = 0.05         # close to close inside a session
    max_overnight_move: float = 0.20      # first bar of a session against the last close
    confirm: float = 0.01                 # the next close this near to the extreme one confirms it,
                                          # and so does one that jumped the same way from the last good close
    open: time = time(9, 30)
    close: time = time(16, 0)
    last: Bar | None = None               # newest bar passed on
    held: Bar | None = None
    jumped: datetime | None = None        # the last confirmed jump: two bad bars in a row can confirm each other
    dropped: list = field(default_factory=list)      # (bar time, reason)
    wick: float = 0.005                   # a wick longer than this and than ``wick_ranges`` usual minutes is cut:
    wick_ranges: float = 8.0              # no later bar can confirm it, and it would move the session's VWAP
    cut: list = field(default_factory=list)          # (bar time, high or low, as it came, as it is used)
    ranges: deque = field(default_factory=lambda: deque(maxlen=30))

    def why_impossible(self, b: Bar, now: datetime) -> str | None:
        if not price(b.open) or not price(b.high) or not price(b.low) or not price(b.close):
            return "invalid_price"
        if not finite(b.volume) or b.volume < 0:
            return "invalid_volume"
        if b.high < max(b.open, b.close) or b.low > min(b.open, b.close):
            return "inconsistent_ohlc"
        if b.ts.second or b.ts.microsecond or not self.open <= b.ts.time() < self.close:
            return "outside_session"
        if b.ts + timedelta(minutes=1) > now:
            return "not_finished"
        newest = self.held or self.last
        if newest and b.ts <= newest.ts:
            return "duplicate_or_late"
        return None

    def extreme(self, b: Bar) -> bool:
        """The close jumped. (A spike with an ordinary close is dropped at once: no later bar
        can tell whether that wick traded.)"""
        return self.last is not None and abs(b.close / self.last.close - 1) > self.limit(b)

    def limit(self, b: Bar) -> float:
        return self.max_minute_move if b.ts.date() == self.last.ts.date() else self.max_overnight_move

    def take(self, b: Bar, now: datetime) -> list[Bar]:
        """The bars that may be used now, in time order: none, this one, or a held one and this one."""
        why = self.why_impossible(b, now)
        if why:
            self.dropped.append((b.ts, why))
            return []
        if self.held is not None:
            held, self.held = self.held, None
            moved, still = held.close / self.last.close - 1, b.close / self.last.close - 1
            if abs(b.close / held.close - 1) <= self.confirm or (moved * still > 0 and abs(still) > self.limit(held)):
                held = self.trim(held)
                self.last, self.jumped = self.trim(b), b.ts
                return [held, self.last]
            self.dropped.append((held.ts, "unconfirmed_extreme"))
        if self.extreme(b):
            self.held = b
            return []
        if self.last is not None and any(abs(x / self.last.close - 1) > self.limit(b) for x in (b.high, b.low)):
            self.dropped.append((b.ts, "extreme_wick"))
            return []
        b = self.trim(b)
        self.last = b
        return [b]

    def trim(self, b: Bar) -> Bar:
        """The same bar with a wick that no usual minute has cut to the longest one believed. Open and close stay:
        the close was judged above."""
        top, low = max(b.open, b.close), min(b.open, b.close)
        most = max(self.wick, self.wick_ranges * median(self.ranges)) if len(self.ranges) >= 10 else self.max_minute_move
        self.ranges.append((b.high - b.low) / b.close)
        hi, lo = min(b.high, top * (1 + most)), max(b.low, low * (1 - most))
        self.cut += [(b.ts, k, was, now) for k, was, now in (("high", b.high, hi), ("low", b.low, lo)) if was != now]
        return b if (hi, lo) == (b.high, b.low) else replace(b, high=hi, low=lo)
