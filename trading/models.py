"""Plain data types shared by the engine. Times are exchange-local and naive.

``Bar`` and ``Signal`` carry what a feed or a strategy said, right or wrong: ``live_guard`` has to
hold a broken bar to name what is wrong with it. What "wrong" means stands here once: ``bad_bar`` and
``bad_signal``. Every way into an engine asks them (``data.validate`` in the loaders and the backtester,
``live_guard.BarFilter`` live, the backtester and ``RiskManager.size`` for signals), and a test walks the
source for a ``Bar(`` made anywhere else. ``Trade`` is a fact the engine produced: it refuses nonsense.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

UNKNOWN = math.nan      # a volume nobody reported. 0.0 means: reported, and nothing traded.


@dataclass(frozen=True)
class Bar:
    symbol: str
    ts: datetime  # bar open time, exchange-local
    open: float
    high: float
    low: float
    close: float
    volume: float = UNKNOWN


@dataclass(frozen=True)
class Signal:
    """A strategy's intent, produced at a bar's close and filled at the next bar's open.

    side: +1 enter long, -1 enter short, 0 exit the open position.
    stop: protective stop price. Required for entries: the risk layer sizes the
    position from the distance to it. Strategies never choose quantity.
    target: optional take-profit price.
    """

    symbol: str
    side: int
    stop: float | None = None
    target: float | None = None
    reason: str = ""


def bad_bar(b) -> str | None:
    """What makes this bar impossible, or None. An unknown volume (NaN) is no fault: it is known to be unknown."""
    px = (b.open, b.high, b.low, b.close)
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in (*px, b.volume)):
        return "a field that is not a number"
    if not all(math.isfinite(x) and x > 0 for x in px):
        return "non-positive or non-finite price"
    if b.high < max(b.open, b.close) or b.low > min(b.open, b.close):
        return "OHLC inconsistent"
    if not (math.isnan(b.volume) or 0 <= b.volume < math.inf):
        return f"impossible volume {b.volume}"
    if not isinstance(b.symbol, str) or not b.symbol or not isinstance(b.ts, datetime) or b.ts.tzinfo is not None:
        return "no symbol, or a time that is not exchange-local"
    return None


def bad_signal(s: Signal) -> bool:
    """A signal no fill may be computed from (NaN compares false, so it would pass every later check)."""
    return s.side not in (-1, 0, 1) or any(x is not None and not (math.isfinite(x) and x > 0)
                                           for x in ((s.stop, s.target) if s.side else ()))


@dataclass
class Position:
    symbol: str
    qty: int  # signed: >0 long, <0 short
    entry_price: float
    stop: float
    target: float | None
    entry_ts: datetime
    entry_fees: float
    reason: str

    @property
    def side(self) -> int:
        return (self.qty > 0) - (self.qty < 0)      # 0 when flat: nothing is not a short


@dataclass(frozen=True)
class Trade:
    symbol: str
    side: int
    qty: int
    entry_ts: datetime
    exit_ts: datetime
    entry_price: float
    exit_price: float
    fees: float
    net_pnl: float
    risk_amount: float  # money at risk to the initial stop
    exit_reason: str
    reason: str

    def __post_init__(self):
        if (self.side not in (1, -1) or not self.qty > 0 or self.exit_ts < self.entry_ts
                or not all(math.isfinite(x) for x in (self.qty, self.fees, self.net_pnl, self.risk_amount))
                or not all(math.isfinite(x) and x > 0 for x in (self.entry_price, self.exit_price))):
            raise ValueError(f"impossible trade: {self}")

    @property
    def r_multiple(self) -> float:
        return self.net_pnl / self.risk_amount if self.risk_amount > 0 else 0.0
