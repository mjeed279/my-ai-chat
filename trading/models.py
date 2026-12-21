"""Plain data types shared by the engine. Times are exchange-local and naive."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Bar:
    symbol: str
    ts: datetime  # bar open time, exchange-local
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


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
        return 1 if self.qty > 0 else -1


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

    @property
    def r_multiple(self) -> float:
        return self.net_pnl / self.risk_amount if self.risk_amount > 0 else 0.0
