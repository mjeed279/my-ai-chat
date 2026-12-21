"""Execution cost model.

Defaults are deliberately conservative for liquid US equities and ETFs traded
commission-free (as on Alpaca). Regulatory fee rates change over time: treat
the defaults as assumptions and override them when the current rates are known.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CostModel:
    half_spread_bps: float = 1.0      # paid on every market fill
    slippage_bps: float = 0.5         # extra adverse move on market and stop fills
    commission_per_share: float = 0.0
    sec_fee_rate: float = 27.80e-6    # per dollar sold (assumed; check current SEC rate)
    taf_per_share: float = 0.000166   # FINRA TAF on shares sold (assumed)
    taf_max: float = 8.30

    def market_fill(self, side: int, ref_price: float) -> float:
        """Price for a market order of direction ``side`` (+1 buy, -1 sell)."""
        return ref_price * (1 + side * (self.half_spread_bps + self.slippage_bps) / 1e4)

    def fees(self, side: int, qty: int, price: float) -> float:
        """Commission plus sell-side regulatory fees for one fill of ``abs(qty)`` shares."""
        shares = abs(qty)
        fee = self.commission_per_share * shares
        if side < 0:
            fee += self.sec_fee_rate * shares * price
            fee += min(self.taf_per_share * shares, self.taf_max)
        return fee
