"""MY-AI Trading Pro engine core.

Paper trading and simulation only. Nothing in this package may place an order
on a live (real-money) account; see ``guard.py``.
"""

from .models import Bar, Signal, Position, Trade
from .costs import CostModel
from .risk import RiskLimits, RiskManager
from .backtest import Backtester, Result
from .metrics import summarize

__all__ = [
    "Bar", "Signal", "Position", "Trade", "CostModel", "RiskLimits",
    "RiskManager", "Backtester", "Result", "summarize",
]
