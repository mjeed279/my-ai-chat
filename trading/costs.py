"""Execution cost model.

Fixed part: deliberately conservative floors for liquid US equities and ETFs traded
commission-free (as on Alpaca). Regulatory fee rates change over time: treat the
defaults as assumptions and override them when the current rates are known.

Dynamic part (off unless set, see ``DYNAMIC``): costs widen with the *previous* bar's
high-low range (a volatility proxy known before the fill, never the fill bar itself)
and with order size relative to that bar's volume (square-root market impact). The
dynamic terms only ever add to the fixed floors, so a dynamic model is never cheaper
than the fixed one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class CostModel:
    half_spread_bps: float = 1.0      # floor paid on every market fill
    slippage_bps: float = 0.5         # floor for adverse move on market and stop fills
    commission_per_share: float = 0.0
    sec_fee_rate: float = 27.80e-6    # per dollar sold (assumed; check current SEC rate)
    taf_per_share: float = 0.000166   # FINRA TAF on shares sold (assumed)
    taf_max: float = 8.30
    # dynamic terms; 0 keeps the model fixed
    spread_range_frac: float = 0.0    # half-spread >= frac x previous bar range (bps)
    impact_coef: float = 0.0          # + coef x range_bps x sqrt(qty / (volume x volume_scale))
    volume_scale: float = 1.0         # > 1 when bar volume covers part of the market (IEX ~ 2-3 %)
    max_cost_bps: float = 100.0       # cap on spread + slippage + impact for one fill

    def cost_bps(self, ref_bar=None, qty: int = 0) -> float:
        """One-way market-order cost in bps, from what was known before the fill."""
        half, slip = self.half_spread_bps, self.slippage_bps
        if ref_bar is not None and ref_bar.close > 0:
            rng = max(0.0, (ref_bar.high - ref_bar.low) / ref_bar.close * 1e4)
            half = max(half, self.spread_range_frac * rng)
            vol = ref_bar.volume * self.volume_scale
            if qty and self.impact_coef and vol > 0:
                slip += self.impact_coef * rng * math.sqrt(abs(qty) / vol)
        return min(half + slip, max(self.max_cost_bps, self.half_spread_bps + self.slippage_bps))

    def market_fill(self, side: int, ref_price: float, ref_bar=None, qty: int = 0) -> float:
        """Price for a market order of direction ``side`` (+1 buy, -1 sell)."""
        return ref_price * (1 + side * self.cost_bps(ref_bar, qty) / 1e4)

    def fees(self, side: int, qty: int, price: float) -> float:
        """Commission plus sell-side regulatory fees for one fill of ``abs(qty)`` shares."""
        shares = abs(qty)
        fee = self.commission_per_share * shares
        if side < 0:
            fee += self.sec_fee_rate * shares * price
            fee += min(self.taf_per_share * shares, self.taf_max)
        return fee


# Provisional dynamic parameters, to be replaced by calibrate.py output on IEX quotes.
# volume_scale stays 1 (IEX volume as if it were the whole market), which overstates
# impact: conservative until calibrated.
DYNAMIC = CostModel(spread_range_frac=0.15, impact_coef=0.5, volume_scale=1.0)
