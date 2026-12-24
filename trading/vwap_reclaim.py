"""VWAP Reclaim on stocks with unusual volume: selection, signal and order simulation.

Registration: trading/prereg/vwap-reclaim.draft.json. No network, and no market result here.
Every decision input is IEX as it arrived; execution uses the SIP tape and the engine of
trading/inplay.py. Times are seconds after 09:30 New York.

The hypothesis was withdrawn on 2026-12-24, before any lock, after a count of its signals. Three rules were
tightened afterwards (audit notes 129-131): a late bar enters nothing before it arrived, a bar's average price
lies inside its range, and the quote behind the size has an age limit. Each can only refuse or correct a
signal, none was run on data, and the count in the draft keeps its numbers: the code that made it is
``git show 5b165b2:trading/vwap_reclaim.py``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from . import inplay as I

LOOKBACK, MIN_DAYS = 20, 15
MIN_RVOL, TOP, FALL = 2.0, 20, 0.02
MORNING = 1800.0                 # the first half hour
SELECT_AT = 1805.0
FIRST_END, LAST_END = 1860.0, 7200.0       # signal bars that end from 10:01 to 11:30
VOLUME_X, VOLUME_MINUTES = 2.0, 20
SEND_AFTER = 5.0                 # from the end of the signal bar
LIMIT_UP = 0.002
WORK = 30.0                      # life of the entry order
STOP_BARS, TICK, MIN_STOP = 5, 0.01, 0.003
MAX_SPREAD = 0.20                # of the distance from the signal close to the stop
TARGET_R, HOLD = 1.5, 1200.0
RISK, MAX_WEIGHT, MAX_VOLUME = 0.0002, 0.05, 0.01


@dataclass
class Bars:
    """IEX minute bars of one stock. ``t``: start of the minute; ``vw``: the source's own average
    price; ``seen``: when each bar reached us. A minute without a trade has no bar."""
    t: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    v: np.ndarray
    vw: np.ndarray
    seen: np.ndarray

    def __post_init__(self):
        cols = (self.t, self.o, self.h, self.l, self.c, self.v, self.vw, self.seen)
        if len({len(a) for a in cols}) != 1 or not all(np.isfinite(a).all() for a in cols):
            raise I.MissingData("bars: columns of different length, or a value that is not a number")
        if len(self.t) and ((np.diff(self.t) <= 0).any() or (self.t % 60 != 0).any() or (self.seen < self.t + 60).any()):
            raise ValueError("bars: out of order, repeated, not on a minute, or seen before they ended")
        if (self.v <= 0).any() or (np.minimum.reduce([self.o, self.h, self.l, self.c, self.vw]) <= 0).any() if len(self.t) else False:
            raise I.MissingData("bars: a price or volume that cannot exist")
        if len(self.t) and ((self.h < np.maximum(self.o, self.c)).any() or (self.l > np.minimum(self.o, self.c)).any()):
            raise I.MissingData("bars: high and low do not contain open and close")
        if len(self.t) and ((self.vw > self.h + 1e-4) | (self.vw < self.l - 1e-4)).any():      # written with up to four decimals
            raise I.MissingData("bars: an average price outside the range of its own minute")

    def known(self, now: float) -> "Bars":
        """What had arrived by ``now``, from the bell on."""
        m = (self.seen <= now) & (self.t >= 0)
        return Bars(*(a[m] for a in (self.t, self.o, self.h, self.l, self.c, self.v, self.vw, self.seen)))


@dataclass
class Candidate:
    past_volume: list[float]     # IEX shares of 09:30-10:00 in each of the previous 20 sessions, oldest first
    dollar_volume: float         # mean SIP dollar volume of the previous 20 sessions
    sip_morning_volume: float    # mean SIP shares of 09:30-10:00 in them: the size cap
    bars: Bars


@dataclass(frozen=True)
class Reclaim:
    symbol: str
    sent: float
    limit: float
    stop: float
    qty: int
    rank: int
    signal_close: float


def morning(b: Bars) -> tuple[float, float, float] | None:
    """(volume, first price, last price) of 09:30-10:00 from the bars that had arrived."""
    m = b.t < MORNING
    return (float(b.v[m].sum()), float(b.o[m][0]), float(b.c[m][-1])) if m.any() else None


def select(day: dict[str, Candidate], now: float = SELECT_AT) -> tuple[list[tuple[str, int]], list[dict]]:
    """[(symbol, rank)] watched until 11:30, and every stock left out with its reason."""
    if now < MORNING:
        raise ValueError("the first half hour is not complete")
    rows, no = [], []
    for s in sorted(day):
        k = day[s]
        if len(k.past_volume) != LOOKBACK or not all(math.isfinite(v) and v >= 0 for v in (*k.past_volume, k.dollar_volume, k.sip_morning_volume)):
            raise I.MissingData(f"{s}: the {LOOKBACK} previous sessions are incomplete")
        usual, a = float(np.median(k.past_volume)), morning(k.bars.known(now))
        if sum(v > 0 for v in k.past_volume) < MIN_DAYS or usual <= 0:
            no.append({"symbol": s, "reason": "too_few_iex_sessions"})
        elif a is None:
            no.append({"symbol": s, "reason": "no_data_at_selection"})
        elif a[0] / usual < MIN_RVOL:
            no.append({"symbol": s, "reason": "low_relative_volume"})
        else:
            rows.append((-a[0] / usual, -k.dollar_volume, s, a))
    rows.sort(key=lambda r: r[:3])
    no += [{"symbol": r[2], "reason": "outside_top_20"} for r in rows[TOP:]]
    out = []
    for rank, (_, _, s, (_, first, last)) in enumerate(rows[:TOP]):         # first the twenty, then the fall: no replacement
        if last / first - 1 <= -FALL + 1e-12:
            out.append((s, rank))
        else:
            no.append({"symbol": s, "reason": "did_not_fall"})
    return out, no


def signal(b: Bars) -> tuple[int, float] | None:
    """(index of the first signal bar, stop price). Every figure (the VWAP, the usual volume, the stop) uses
    only bars up to that index that had arrived ``SEND_AFTER`` seconds after it ended. One that arrived later
    counts from then on, for later signals, exactly as a live bot would have seen it."""
    minute = (b.t // 60).astype(int)
    for i in range(1, len(b.t)):
        end = b.t[i] + 60
        if not FIRST_END <= end <= LAST_END or minute[i] != minute[i - 1] + 1:
            continue
        if b.seen[i] > end + SEND_AFTER or b.seen[i - 1] > end + SEND_AFTER:
            continue                                            # it came too late to act on
        here = np.flatnonzero(b.seen[:i + 1] <= end + SEND_AFTER)       # the last two are i - 1 and i
        vwap = np.cumsum(b.vw[here] * b.v[here]) / np.cumsum(b.v[here])
        if not (b.c[i - 1] < vwap[-2] and b.c[i] > vwap[-1]):
            continue
        before = np.zeros(VOLUME_MINUTES)                       # a minute without a bar traded nothing, as far as we knew
        j = minute[i] - 1 - minute[here[:-1]]
        near = j < VOLUME_MINUTES
        before[j[near]] = b.v[here[:-1]][near]
        usual = float(np.median(before))
        if usual <= 0 or b.v[i] < VOLUME_X * usual:
            continue
        return i, round(float(b.l[here[-STOP_BARS:]].min()) - TICK, 2)
    return None


def affordable(quote: tuple[float, float, float] | None, close: float, stop: float) -> bool:
    """Is the spread we can see when the order leaves small against the risk? ``quote``: the last
    IEX (bid, ask, age in seconds) that had arrived. An empty side, no quote, or one that is old or of
    unknown age (the engine's own limit for a quote that fills) refuses: unknown is not small."""
    return (quote is not None and len(quote) == 3 and all(math.isfinite(x) for x in quote) and 0 <= quote[2] <= I.MAX_QUOTE_AGE
            and quote[1] > quote[0] > 0 and quote[1] - quote[0] <= MAX_SPREAD * (close - stop) + 1e-9)


def decide(day: dict[str, Candidate], equity: float, quote) -> tuple[list[Reclaim], list[dict]]:
    """Every order of the session in sending order, and every refusal. A later bar never changes
    an earlier order: each stock is read bar by bar and stops at its first signal.
    ``quote(symbol, sent)``: the last IEX (bid, ask, age) that had arrived by then, or None."""
    if not (math.isfinite(equity) and equity > 0):
        raise I.MissingData("no equity")
    watched, no = select(day)
    out = []
    for s, rank in watched:
        k = day[s]
        b = k.bars.known(math.inf)
        hit = signal(b)
        if hit is None:
            no.append({"symbol": s, "reason": "no_signal"})
            continue
        i, stop = hit
        close = float(b.c[i])
        limit = math.floor(close * (1 + LIMIT_UP) * 100 + 1e-6) / 100
        if stop <= 0 or (close - stop) / close < MIN_STOP:
            no.append({"symbol": s, "reason": "stop_too_close"})
            continue
        if not affordable(quote(s, float(b.t[i]) + 60 + SEND_AFTER), close, stop):
            no.append({"symbol": s, "reason": "spread_too_wide_or_unknown"})
            continue
        if limit < close - 1e-9:
            no.append({"symbol": s, "reason": "no_room_for_the_limit"})
            continue
        qty = int(min(RISK * equity / (limit - stop), MAX_WEIGHT * equity / limit, MAX_VOLUME * k.sip_morning_volume))
        if qty < 1:
            no.append({"symbol": s, "reason": "size_below_one_share"})
            continue
        out.append(Reclaim(s, float(b.t[i]) + 60 + SEND_AFTER, limit, stop, qty, rank, close))
    return sorted(out, key=lambda o: (o.sent, o.rank)), no


def simulate(o: Reclaim, k: I.Tape, fee, halts=(), close: float = I.CLOSE, next_day=None, share: float = I.TAKE, react: float = I.REACT,
             infer: bool = True, max_age: float = I.MAX_QUOTE_AGE) -> I.Result:
    """One order on the SIP tape. It leaves at the stop, the target or after twenty minutes,
    whichever comes first; the stop wins a tie. The target sells only to a displayed bid at or
    above it, after slippage. Until our cancel arrives, target sales are not credited."""
    if fee is None:
        raise I.MissingData("no fees for this session")
    if not len(k.t) or not len(k.qt):
        raise I.MissingData(f"{o.symbol}: no SIP trades or quotes for the session")
    halts = sorted([*halts, *(I.infer_halts(k.t, end=close) if infer else ())])
    buys = I.take(1, o.sent + react, min(o.sent + react + WORK, close - 300), o.qty, k, halts, o.limit, share, max_age=max_age)
    if not buys:
        return I.Result(o.symbol, "not_filled")
    t0, first = buys[0][0], buys[0][2]
    over = min(t0 + HOLD, close - 300)
    target = first + TARGET_R * (first - o.stop)
    m = k.t >= t0
    ts = I.first_trade(I.Tape(k.t[m], k.p[m], k.s[m], *(np.zeros(0),) * 5), t0 + I.PROTECT, over, lambda p: p <= o.stop, halts)
    if ts is not None:
        buys = [b for b in buys if b[0] < ts + react]
    qty, used = sum(b[1] for b in buys), {}
    lots = [(t + I.PROTECT, n) for t, n, *_ in buys]
    end = over if ts is None else ts
    sells = I.take(-1, t0, end, qty, k, halts, share=share, lots=lots, max_age=max_age, floor=target, used=used)
    gone, rest = sum(n for _, n, *_ in sells), []
    for t, n in lots:                                           # the oldest shares left first
        out = min(n, gone)
        gone -= out
        if n > out:
            rest.append((t, n - out))
    reason = "target"
    if rest:
        reason = "time" if ts is None else "stop"
        sells += I.take(-1, over if ts is None else ts + react, close, sum(n for _, n in rest), k, halts, share=share, lots=rest, max_age=max_age, used=used)
    return I.settle(o, k, fee, halts, buys, sells, reason, qty * (first - o.stop), close, next_day, share, react, infer, max_age)
