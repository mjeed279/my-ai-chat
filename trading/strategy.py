"""Strategy interface and reference strategies.

A strategy receives each bar after it closes, with the open position for that
symbol (or None), and returns Signals. It never chooses quantity: the risk layer
does. Research strategies belong to ChatGPT's track (see coordination/TASKS.md);
the ones here exist to exercise the engine and serve as baselines to beat.
"""

from __future__ import annotations

import random
from datetime import date, time

from .models import Bar, Position, Signal


class Strategy:
    name = "base"
    # Optional: a stricter signal age than RiskLimits.max_signal_age (e.g. timedelta(minutes=1)).
    max_signal_age = None

    def on_day(self, day: date) -> None:  # called before the first bar of each session
        pass

    def on_fill(self, signal: Signal, qty: int) -> None:
        """Called by the backtester when an entry signal became a position. A refused signal is
        not reported. A strategy that wraps another one passes the call on."""

    def on_bar(self, bar: Bar, position: Position | None) -> list[Signal]:
        raise NotImplementedError


class OpeningRangeBreakout(Strategy):
    """Baseline: break of the first ``minutes`` range, stop at the opposite side,
    target at ``r_target`` times the risk. One entry per symbol per day.

    A range with a missing minute is not the opening range (its high and low may be the missing
    ones): no trade that day, unless ``min_bars`` accepts fewer. The day's entry is used up by a
    fill, not by a signal: after a refusal the next fresh break (a close outside after one inside)
    signals again."""

    name = "orb"

    def __init__(self, minutes: int = 15, r_target: float = 2.0, allow_short: bool = False,
                 session_open: time = time(9, 30), min_bars: int | None = None):
        self.minutes = minutes
        self.min_bars = minutes if min_bars is None else min_bars
        self.r_target = r_target
        self.allow_short = allow_short
        self.session_open = session_open
        self.on_day(None)

    def on_day(self, day) -> None:
        self.hi: dict[str, float] = {}
        self.lo: dict[str, float] = {}
        self.done: set[str] = set()
        self.count: dict[str, int] = {}
        self.last: dict[str, float] = {}      # the previous close

    def on_fill(self, signal, qty) -> None:
        self.done.add(signal.symbol)

    def on_bar(self, bar: Bar, position: Position | None) -> list[Signal]:
        m = (bar.ts.hour * 60 + bar.ts.minute) - (self.session_open.hour * 60 + self.session_open.minute)
        sym = bar.symbol
        before, self.last[sym] = self.last.get(sym, bar.close), bar.close
        if m < 0:
            return []
        if m < self.minutes:
            self.count[sym] = self.count.get(sym, 0) + 1
            self.hi[sym] = max(self.hi.get(sym, bar.high), bar.high)
            self.lo[sym] = min(self.lo.get(sym, bar.low), bar.low)
            return []
        if position is not None:
            self.done.add(sym)                # for a runner that does not call on_fill
        if sym in self.done or self.count.get(sym, 0) < max(1, self.min_bars):
            return []
        hi, lo = self.hi[sym], self.lo[sym]
        if bar.close > hi and before <= hi:
            return [Signal(sym, 1, stop=lo, target=bar.close + self.r_target * (bar.close - lo),
                           reason=f"orb{self.minutes} up")]
        if self.allow_short and bar.close < lo <= before:
            return [Signal(sym, -1, stop=hi, target=bar.close - self.r_target * (hi - bar.close),
                           reason=f"orb{self.minutes} down")]
        return []


class RandomEntry(Strategy):
    """Control: random entries with a fixed stop and target. On data with no edge
    its expected result is a loss about equal to costs; tests rely on this."""

    name = "random"

    def __init__(self, p: float = 0.05, stop_bps: float = 20, target_bps: float = 20,
                 allow_short: bool = True, seed: int = 0):
        self.p, self.stop, self.target, self.allow_short = p, stop_bps / 1e4, target_bps / 1e4, allow_short
        self.rng = random.Random(seed)

    def on_bar(self, bar: Bar, position: Position | None) -> list[Signal]:
        if position is not None or self.rng.random() >= self.p:
            return []
        side = self.rng.choice((1, -1)) if self.allow_short else 1
        c = bar.close
        return [Signal(bar.symbol, side, stop=c * (1 - side * self.stop),
                       target=c * (1 + side * self.target), reason="random")]


STRATEGIES = {"orb": OpeningRangeBreakout, "random": RandomEntry}
