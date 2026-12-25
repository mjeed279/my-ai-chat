"""Execution cost model.

Fixed part: deliberately conservative floors for liquid US equities and ETFs traded
commission-free (as on Alpaca). Regulatory fees are those in force on the day of the sale: every
simulator asks ``on(day)``. A model that names its own SEC or TAF rate keeps it on every day,
also when it is made from another one with ``replace``: ``dated_fees`` is then off, whatever it was. Asked without a day, a model charges the highest
rates of 2016-2026, so nothing is ever charged less than what was due.

A short sale is charged for the borrowed shares: ``BORROW_ANNUAL`` for one whole day (``borrow_fee``),
although the positions here are closed the same day. No free source has the rate of each stock and
day. 3 % is far above the usual rate of large ETFs (well under 1 %) and far below that of a stock that
is hard to borrow: a study of such stocks must set its own rate, and every result states the one it used.

Dynamic part (off unless set, see ``DYNAMIC``): costs widen with the *previous* bar's
high-low range (a volatility proxy known before the fill, never the fill bar itself)
and with order size relative to that bar's volume (square-root market impact). The
dynamic terms only ever add to the fixed floors, so a dynamic model is never cheaper
than the fixed one. ``max_cost_bps`` caps spread and slippage only: impact is the price of our
own size, and a cap there made the largest orders the cheapest per share. A reference bar without
volume (zero or unknown) is the least liquid case, not a free one: see ``impact_bps``.

What a minute bar cannot give is the order book: the impact is a square-root assumption, not a
measurement, and hidden or displayed depth is unknown. That part cannot be computed away. It is
bounded instead: ``stressed`` doubles everything assumed here, the simulators run again with it and with a
fifth of the volume, and no verdict is positive unless the result survives both (``research.verdict``, ``ml.judged``).
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass, fields, replace
from datetime import date

# Section 31 fee in dollars per million sold, from its first charge date (SEC fee rate advisories;
# the values registered in prereg/qqq-2016-2023.json and prereg/batch1b.json).
SEC_PER_MILLION = ((date(2015, 2, 14), 18.4), (date(2016, 2, 16), 21.8), (date(2017, 7, 4), 23.1), (date(2018, 5, 22), 13.0),
                   (date(2019, 4, 16), 20.7), (date(2020, 2, 18), 22.1), (date(2021, 2, 25), 5.1), (date(2022, 5, 14), 22.9),
                   (date(2023, 2, 27), 8.0), (date(2024, 5, 22), 27.8), (date(2025, 5, 14), 0.0), (date(2026, 4, 4), 20.6))
# FINRA trading activity fee: per share sold, most per trade (SR-FINRA-2024-019). The rates before
# 2024 were lower and are not listed there: the 2024 rate is charged, which errs on the dear side.
TAF = ((date(2024, 1, 1), 0.000166, 8.30), (date(2026, 1, 1), 0.000195, 9.79), (date(2029, 1, 1), 0.000232, 11.61),
       (date(2030, 1, 1), 0.000240, 12.05), (date(2031, 1, 1), 0.000249, 12.50))


BORROW_ANNUAL = 0.03          # of the value sold short, a year; charged for one day of 360
SEC_MOST, TAF_MOST, TAF_CAP = 27.80e-6, 0.000195, 9.79         # the highest of 2016-2026


def borrow_fee(value: float, annual: float = BORROW_ANNUAL) -> float:
    """What it costs to borrow shares worth ``value`` dollars for one day."""
    return abs(value) * annual / 360


def _row(table, day: date):
    return table[max(0, bisect_right([r[0] for r in table], day) - 1)]


def impact_bps(coef: float, range_bps: float, half_bps: float, qty: float, volume: float) -> float:
    """Square-root impact of ``qty`` shares after a bar with ``volume`` (already scaled to the market).

    No volume is not no impact. Zero counts as one share, so that the cost never falls when the
    volume does; an unknown volume (NaN) counts as our own size, i.e. the order is the whole market.
    A bar without trades also has no range, so there the range is at least the spread."""
    if not qty or not coef:
        return 0.0
    if volume > 0:
        return coef * range_bps * math.sqrt(abs(qty) / max(volume, 1.0))
    return coef * max(range_bps, 2 * half_bps) * (math.sqrt(abs(qty)) if volume == 0 else 1.0)


@dataclass(frozen=True)
class CostModel:
    half_spread_bps: float = 1.0      # floor paid on every market fill
    slippage_bps: float = 0.5         # floor for adverse move on market and stop fills
    commission_per_share: float = 0.0
    sec_fee_rate: float = SEC_MOST    # per dollar sold, when no day is known
    taf_per_share: float = TAF_MOST   # FINRA TAF on shares sold, when no day is known
    taf_max: float = TAF_CAP
    # dynamic terms; 0 keeps the model fixed
    spread_range_frac: float = 0.0    # half-spread >= frac x previous bar range (bps)
    impact_coef: float = 0.0          # + coef x range_bps x sqrt(qty / (volume x volume_scale))
    volume_scale: float = 1.0         # > 1 when bar volume covers part of the market (IEX ~ 2-3 %)
    max_cost_bps: float = 100.0       # cap on spread + slippage for one fill (impact is never capped)
    dated_fees: bool | None = None    # the rates of the day of the sale; never when this model names its own

    def __post_init__(self):
        if self.dated_fees is not False:                  # ``replace`` hands over the True of the model it copies
            object.__setattr__(self, "dated_fees", (self.sec_fee_rate, self.taf_per_share, self.taf_max) == (SEC_MOST, TAF_MOST, TAF_CAP))
        for f in fields(self):
            v = getattr(self, f.name)
            if not math.isfinite(v) or v < 0 or (f.name == "volume_scale" and v == 0):
                raise ValueError(f"impossible cost {f.name}={v}")      # a negative cost pays us to trade

    def on(self, day: date) -> "CostModel":
        """The model as it stands on ``day``."""
        if not self.dated_fees:
            return self
        _, taf, most = _row(TAF, day)
        return replace(self, sec_fee_rate=_row(SEC_PER_MILLION, day)[1] / 1e6, taf_per_share=taf, taf_max=most, dated_fees=False)

    def stressed(self, times: float = 2.0) -> "CostModel":
        """Everything that is an assumption, ``times`` as dear. The published fees stay."""
        return replace(self, **{k: getattr(self, k) * times for k in ("half_spread_bps", "slippage_bps", "spread_range_frac", "impact_coef", "max_cost_bps")})

    def cost_bps(self, ref_bar=None, qty: int = 0) -> float:
        """One-way market-order cost in bps, from what was known before the fill."""
        half, slip, impact = self.half_spread_bps, self.slippage_bps, 0.0
        if ref_bar is not None and ref_bar.close > 0:
            rng = max(0.0, (ref_bar.high - ref_bar.low) / ref_bar.close * 1e4)
            half = max(half, self.spread_range_frac * rng)
            impact = impact_bps(self.impact_coef, rng, half, qty, ref_bar.volume * self.volume_scale)
        return min(half + slip, max(self.max_cost_bps, self.half_spread_bps + self.slippage_bps)) + impact

    def market_fill(self, side: int, ref_price: float, ref_bar=None, qty: int = 0) -> float:
        """Price for a market order of direction ``side`` (+1 buy, -1 sell)."""
        bps = self.cost_bps(ref_bar, qty)
        return ref_price * (1 + side * (bps if side > 0 else min(bps, 9_900.0)) / 1e4)   # a sale still gets a price

    def fees(self, side: int, qty: int, price: float) -> float:
        """Commission plus sell-side regulatory fees for one fill of ``abs(qty)`` shares."""
        shares = abs(qty)
        fee = self.commission_per_share * shares
        if side < 0:
            fee += self.sec_fee_rate * shares * price
            fee += min(self.taf_per_share * shares, self.taf_max)
        return fee


# Calibrated on free IEX quotes, research run 50848288922 (2026-12-21): 15 sessions x
# 5 sampled minutes each for SPY, QQQ, IWM (70-75 samples per symbol).
#   quoted half-spread bps  p50 0.44-0.54   p75 0.69-1.72 (SPY widest)   p90 0.98-2.85
#   half-spread / previous-minute range   p50 0.16-0.25   p75 0.33 (QQQ, IWM), 0.68 (SPY)
# half_spread_bps stays 1.0: at or above p75 for QQQ and IWM and about 2x every p50.
# spread_range_frac 0.33 = the QQQ/IWM p75 (0.15 before this was below every p50).
# Both inputs lean conservative: IEX quotes are often wider than the national best
# bid/offer, and IEX-only bars understate the range, which inflates the ratio.
# impact_coef is not calibrated (that needs our own fills); volume_scale 1 treats IEX
# volume as the whole market, which overstates impact.
DYNAMIC = CostModel(spread_range_frac=0.33, impact_coef=0.5, volume_scale=1.0)

# Calibrated on SIP national best bid/offer quotes (free history), research run 50943440042
# (2026-12-22): 30 sessions x 13 times a day, 10-second windows, 385-388 samples per symbol.
#   half-spread bps        p50 SPY 0.13  QQQ 0.20  IWM 0.24    p75 0.18 / 0.29 / 0.37    p90 0.27 / 0.41 / 0.49
#   half-spread / previous-minute SIP range    p75 0.055 / 0.056 / 0.075
# IEX quotes (DYNAMIC above) were 2-5x wider than the national quote. NBBO takes the widest
# upper quartile (IWM) for every symbol, adds 0.25 bps slippage, and keeps DYNAMIC's impact
# term with SIP volume (the whole market). Slippage and impact are still assumptions until
# our own paper fills measure them.
NBBO = CostModel(half_spread_bps=0.37, slippage_bps=0.25, spread_range_frac=0.075, impact_coef=0.5,
                 volume_scale=1.0)
