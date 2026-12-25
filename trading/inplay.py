"""Stocks in play: decision, order simulation and ranking tests. No network, and no market result here.

Registration: trading/prereg/stocks-in-play.draft.json. Times are seconds after 09:30 New York.

- ``decide`` sees a tape only through ``Tape.known(t)``: rows that had *arrived* by the moment
  the orders leave. Cutting or scrambling everything later must not change one order.
- ``simulate`` works on SIP trades and quotes. A touch of the trigger is not a fill: shares come
  only from the displayed ask, at or under the limit after slippage, and only part of it.
- Missing fees, quotes, history or arrival times stop the run (``MissingData``); nothing is assumed.
- Halts are inferred from the tape inside ``simulate``; an official list is added to them, never
  used instead. Shares caught overnight are sold against the next session's displayed bids.
- Each partial fill has its own stop, ``PROTECT`` seconds after that fill. The size is set by the worst
  allowed entry: every share bought at the limit, the stop 10% of ATR under the trigger. Losses may still
  exceed that planned risk (a gap, the first two seconds); they are measured, never clipped.
- Doubled costs keep the same fills and debit the extra cost afterwards, so the spread is not
  counted twice and no buy is ever booked above its limit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .flow import tick_signs
from .opportunity import ranks

WINDOW, CLOSE = 300.0, 23400.0
TOP, MIN_RVOL, STOP_ATR = 20, 1.0, 0.10
RISK, MAX_WEIGHT, MAX_OPEN_VOLUME = 0.0002, 0.05, 0.01
PROTECT = 2.0            # seconds from a fill to a working stop
REACT = 1.0              # seconds from a trigger to the order reaching the book (assumed; 0.25, 5 and 10 are reported)
TAKE = 0.10              # share of the displayed size we may take (assumed; 5, 25 and 50 % are reported)
REFILL = 60.0            # seconds before size we took at a price may be counted again at that price
SLIP = 1e-4              # one basis point a side
MAX_QUOTE_AGE = 5.0      # an older quote fills nothing (assumed)
NEXT_DAY = 86400.0       # added to the times of forced sales in the next session
WORTHLESS = "worthless"  # next session: the stock no longer trades and is written off
HALT_GAP = 290.0         # no valid trade for this long in such an active stock: treated as a halt
FEATURES = ("relative_volume", "trade_imbalance", "candle_strength", "acceleration", "spread_cost")
SIGNS = (1, 1, 1, 1, -1)


# ---------------------------------------------------------------- data as it arrived

class MissingData(ValueError):
    """Something the result depends on is absent. Nothing is assumed in its place: the run stops."""


class Fees:
    """Dated sale fees. There is no default and no rate outside the verified period."""

    def __init__(self, sec_usd_per_million: list, taf_per_share: list, verified_through: str):
        if not sec_usd_per_million or not taf_per_share:
            raise MissingData("fee tables are empty")
        self.sec, self.taf = sorted((d, float(v)) for d, v in sec_usd_per_million), sorted((d, float(v)) for d, v in taf_per_share)
        self.end = verified_through
        if not all(math.isfinite(v) and v >= 0 for _, v in self.sec + self.taf):
            raise MissingData("a fee rate is not a number")

    def on(self, day: str):
        """The fee function of one session: (shares, price) -> dollars."""
        if day > self.end or day < self.sec[0][0] or day < self.taf[0][0]:
            raise MissingData(f"no verified fee rates for {day}")
        sec, taf = (max((x for x in t if x[0] <= day))[1] for t in (self.sec, self.taf))
        return lambda n, p: n * p * sec / 1e6 + n * taf


@dataclass
class Tape:
    """Trades valid for the last price, and quotes. ``*_seen``: when each row reached us."""
    t: np.ndarray
    p: np.ndarray
    s: np.ndarray
    qt: np.ndarray
    bid: np.ndarray
    ask: np.ndarray
    bs: np.ndarray        # shares, not round lots
    as_: np.ndarray
    seen: np.ndarray | None = None
    qseen: np.ndarray | None = None

    def __post_init__(self):
        for group in ((self.t, self.p, self.s), (self.qt, self.bid, self.ask, self.bs, self.as_)):
            if len({len(a) for a in group}) != 1 or not all(np.isfinite(a).all() for a in group):
                raise MissingData("columns of different length, or a value that is not a number")
        if (self.p <= 0).any() or (self.s < 0).any() or (self.bs < 0).any() or (self.as_ < 0).any():
            raise MissingData("a price or size that cannot exist")
        for t in (self.t, self.qt):
            if len(t) and np.any(np.diff(t) < 0):
                raise ValueError("rows are not in time order")
        self.seen = self.t if self.seen is None else self.seen
        self.qseen = self.qt if self.qseen is None else self.qseen
        if len(self.seen) != len(self.t) or len(self.qseen) != len(self.qt) or not (np.all(self.seen >= self.t) and np.all(self.qseen >= self.qt)):
            raise ValueError("a row was seen before it happened, or has no arrival time")

    def known(self, now: float) -> "Tape":
        a, b = self.seen <= now, self.qseen <= now
        return Tape(self.t[a], self.p[a], self.s[a], self.qt[b], self.bid[b], self.ask[b], self.bs[b], self.as_[b], self.seen[a], self.qseen[b])


@dataclass
class Stock:
    """Everything but ``tape`` comes from earlier sessions: volumes from 14, the ATR from 15."""
    atr: float
    open_volume: float        # mean opening volume on the version's own feed
    sip_open_volume: float    # mean opening volume on the SIP: the size cap, known the day before
    tape: Tape                # the version's own feed, opening window
    bar: tuple[float, float] | None = None    # (shares, arrival) of the 5-minute bar on the same feed


@dataclass(frozen=True)
class Order:
    symbol: str
    sent: float
    trigger: float
    limit: float
    atr: float
    qty: int
    x: tuple                  # the five features, NaN when not measurable

    def __post_init__(self):
        if not (math.isfinite(self.sent) and self.sent >= WINDOW):
            raise MissingData(f"{self.symbol}: an order without a valid sending time")
        if not all(math.isfinite(v) for v in (self.trigger, self.limit, self.atr)) or not (0 < self.trigger <= self.limit and self.atr > 0 and self.qty > 0):
            raise MissingData(f"{self.symbol}: a price or size that cannot exist")

    @property
    def risk(self) -> float:
        """The most the plan can lose, known before the first fill."""
        return self.qty * (self.limit - self.trigger + STOP_ATR * self.atr)


def opening(k: Tape) -> dict | None:
    """The first five minutes from the rows known at the decision."""
    m = (k.t >= 0) & (k.t < WINDOW)                             # nothing from before the bell
    t, p, s = k.t[m], k.p[m], k.s[m]
    if not len(p):
        return None
    at = lambda u: p[np.searchsorted(t, u, "left") - 1] if t[0] < u else p[0]  # noqa: E731
    q = (k.qt >= WINDOW - 60) & (k.qt < WINDOW) & (k.ask > k.bid) & (k.bid > 0)
    return {"open": p[0], "high": p.max(), "close": p[-1], "volume": float(s.sum()),
            "imbalance": float((tick_signs(p) * s).sum() / s.sum()) if s.sum() > 0 else math.nan,
            "acceleration": (p[-1] - at(180.0)) - (at(120.0) - p[0]),
            "spread": float(np.median((k.ask - k.bid)[q])) if q.any() else math.nan}


def shortlist(day: dict[str, Stock], sent: float) -> tuple[list[tuple[float, str]], list[dict]]:
    """[(relative volume, symbol)] of the first twenty, and the others with their reason.

    A real run ranks on the opening bar's volume, the same measure as the earlier sessions'
    mean: reading every trade of about a thousand stocks a day is beyond the free plan.
    Without a bar (invented prices) the trades of the tape are added up."""
    if not (math.isfinite(sent) and sent >= WINDOW):            # NaN is later and earlier than everything
        raise ValueError("the opening range is not complete, or the sending time is not known")
    rows, no = [], []
    for s in sorted(day):
        k = day[s]
        if k.bar is not None:
            if not (math.isfinite(k.bar[1]) and k.bar[1] >= WINDOW):
                raise MissingData(f"{s}: a bar without a valid arrival time")
            v = k.bar[0] if k.bar[1] <= sent else math.nan
            if math.isfinite(v) and v < 0 or not math.isfinite(k.bar[0]):
                raise MissingData(f"{s}: a volume that cannot exist")
        else:
            o = opening(k.tape.known(sent))
            v = o["volume"] if o else math.nan
        if not (k.atr > 0 and k.open_volume > 0 and v > 0):
            no.append({"symbol": s, "reason": "no_data_at_decision"})
        elif v / k.open_volume < MIN_RVOL:
            no.append({"symbol": s, "reason": "low_relative_volume"})
        else:
            rows.append((-v / k.open_volume, s))
    rows.sort()                                                 # a tie goes to the alphabet
    return [(-v, s) for v, s in rows[:TOP]], no + [{"symbol": s, "reason": "outside_top_20"} for _, s in rows[TOP:]]


def decide(day: dict[str, Stock], sent: float, equity: float) -> tuple[list[Order], list[dict]]:
    """Orders leaving at ``sent``, and every stock refused with its reason. Only the twenty of
    ``shortlist`` need a tape."""
    if not (math.isfinite(sent) and sent >= WINDOW):
        raise ValueError("the opening range is not complete, or the sending time is not known")
    if not (math.isfinite(equity) and equity > 0):
        raise MissingData("no equity")
    for s, k in day.items():
        if not all(math.isfinite(v) and v >= 0 for v in (k.atr, k.open_volume, k.sip_open_volume)):
            raise MissingData(f"{s}: the 14 previous sessions are incomplete")
    first, no = shortlist(day, sent)
    out = []
    for v, s in first:                                          # first the twenty, then the direction: no replacement
        k = day[s]
        if k.tape is None:
            raise MissingData(f"{s}: one of the twenty has no tape")
        o = opening(k.tape.known(sent))
        if o is None:
            no.append({"symbol": s, "reason": "no_valid_trade"})
            continue
        if o["close"] <= o["open"]:
            no.append({"symbol": s, "reason": "candle_not_rising"})
            continue
        trigger = round(o["high"] + 0.01, 2)
        limit = math.floor((trigger + STOP_ATR * k.atr) * 100 + 1e-6) / 100
        qty = int(min(RISK * equity / (limit - trigger + STOP_ATR * k.atr), MAX_WEIGHT * equity / limit, MAX_OPEN_VOLUME * k.sip_open_volume) + 1e-9)
        if qty < 1:
            no.append({"symbol": s, "reason": "size_below_one_share"})
            continue
        x = (v, o["imbalance"], (o["close"] - o["open"]) / k.atr, o["acceleration"] / k.atr, o["spread"] / (STOP_ATR * k.atr))
        out.append(Order(s, sent, trigger, limit, k.atr, qty, x))
    return out, no


# ---------------------------------------------------------------- execution

def infer_halts(t: np.ndarray, gap: float = HALT_GAP, end: float = CLOSE) -> list[tuple[float, float]]:
    """Long silences of the tape, the one from the bell to the first trade included (a stock that opens
    late was not tradable before). Used with, not instead of, any official halt list."""
    e = np.r_[0.0, t[(t >= 0) & (t < end)], end]
    return [(float(a), float(b)) for a, b in zip(e, e[1:]) if b - a >= gap]


def after_halt(t: float, halts) -> float:
    for a, b in sorted(halts):
        if a <= t < b:
            t = b
    return t


def take(side: int, start: float, end: float, qty: int, k: Tape, halts=(), limit: float = math.inf, share: float = TAKE,
         lots=None, max_age: float = MAX_QUOTE_AGE) -> list[tuple[float, int, float, float]]:
    """[(time, shares, price, half spread)] against the displayed size from ``start`` to ``end``.

    What we took at a price stays taken for ``REFILL`` seconds: neither a repeated quote nor a
    price that flickers away and back gives the same shares twice. A quote older than ``max_age``
    or from before a halt fills nothing: we wait for the next one.
    ``lots``: [(time, shares)] when parts of ``qty`` may only trade from a later moment."""
    if not 0 < share <= 1:
        raise ValueError("share of the displayed size")
    due = sorted((max(start, t), n) for t, n in (lots or [(start, qty)]))
    if sum(n for _, n in due) != qty:
        raise ValueError("the lots do not add up to the order")
    fills, sold = [], 0
    used: dict[float, list[tuple[float, int]]] = {}
    px, sz = (k.ask, k.as_) if side > 0 else (k.bid, k.bs)
    i, e = int(np.searchsorted(k.qt, start, "right")), 0
    while sold < qty:                                           # each new quote, and each moment a lot is released
        t = min(float(k.qt[i]) if i < len(k.qt) else math.inf, due[e][0] if e < len(due) else math.inf)
        if t >= end:
            break
        while e < len(due) and due[e][0] <= t:
            e += 1
        while i < len(k.qt) and k.qt[i] <= t:
            i += 1
        j = i - 1                                               # the newest quote at that moment
        if j < 0 or any(a <= t < b for a, b in halts) or t - k.qt[j] > max_age or k.qt[j] < max((b for _, b in halts if b <= t), default=-math.inf):
            continue
        p, price = float(px[j]), float(px[j]) * (1 + side * SLIP)
        if k.bid[j] > 0 and k.ask[j] > k.bid[j] and (side < 0 or price <= limit):
            gone = sum(n for u, n in used.get(p, ()) if u > t - REFILL)
            n = min(sum(n for _, n in due[:e]) - sold, int(share * sz[j] + 1e-9) - gone)
            if n > 0:
                fills.append((t, n, price, float(k.ask[j] - k.bid[j]) / 2))
                used.setdefault(p, []).append((t, n))
                sold += n
    return fills


def first_trade(k: Tape, start: float, end: float, hit, halts=()) -> float | None:
    """First moment from ``start`` at which the last valid trade satisfies ``hit``."""
    j = int(np.searchsorted(k.t, start, "right")) - 1
    if j >= 0 and hit(k.p[j]) and start < end:
        return after_halt(start, halts)
    m = np.flatnonzero((k.t > start) & (k.t < end) & hit(k.p))
    return float(k.t[m[0]]) if len(m) else None


@dataclass
class Result:
    symbol: str
    status: str                          # filled, partial, not_triggered, not_filled
    qty: int = 0
    pnl: float = 0.0                     # after spread, slippage and fees
    stress: float = 0.0                  # what doubled costs would take on top
    planned_risk: float = 0.0            # of every part at its own price, down to the stop; at most ``Order.risk``
    planned_value: float = 0.0           # ordered shares x limit, known before the entry
    unprotected: float = 0.0             # worst paper loss before the stop existed
    reason: str = ""                     # stop, close, forced_overnight, worthless
    carried: float = 0.0                 # value kept into the next session against our will
    entry: list = field(default_factory=list)
    exit: list = field(default_factory=list)
    entry_from: float = math.nan         # the trade that triggered the entry
    exit_from: float = math.nan          # the trade that hit the stop; for the timed exit, one reaction before it

    @property
    def value(self) -> float:
        return sum(n * p for _, n, p, _ in self.entry)

    @property
    def bps(self) -> float:
        """The outcome of every per-trade test: net profit in bps of the value ORDERED.

        Dividing by the value filled is biased upwards: a stock that runs away fills few shares
        yet would count as a whole trade. The rehearsal showed it as a gross profit on prices
        that cannot be predicted."""
        return self.pnl / self.planned_value * 1e4 if self.planned_value else 0.0

    @property
    def r(self) -> float:
        return self.pnl / self.planned_risk if self.planned_risk else 0.0


def unprotected(buys, k: Tape, halts=()) -> float:
    """Worst paper loss of all shares without a working stop, marked together at the bid.
    A halt inside the two seconds prolongs them to the first quote after it."""
    lots = []
    for t, n, p, _ in buys:
        end = after_halt(t + PROTECT, halts)
        j = int(np.searchsorted(k.qt, end, "left")) + (end > t + PROTECT)
        lots.append((int(np.searchsorted(k.qt, t, "left")), j, n, p))
    worst = 0.0
    for q in range(min(a for a, *_ in lots), min(max(b for _, b, *_ in lots), len(k.qt))):
        if k.bid[q] > 0:
            worst = min(worst, sum(n * (float(k.bid[q]) - p) for a, b, n, p in lots if a <= q < b))
    return worst


def simulate(o: Order, k: Tape, fee, halts=(), close: float = CLOSE, next_day: "Tape | str | None" = None, share: float = TAKE, react: float = REACT,
             infer: bool = True, max_age: float = MAX_QUOTE_AGE, next_close: float = CLOSE) -> Result:
    """One order on the full SIP tape of its session.

    ``fee``: the session's function from ``Fees.on``; it has no default. ``halts``: the official
    list; silences of the tape are always added (``infer=False`` is for hand-worked tests only).
    ``next_day``: the next session's tape, ``next_close`` its own closing time. No position is *meant* to cross sessions; a halt can
    force it. That trade is sold against the bids displayed after the next open, keeps its real
    loss, is marked ``forced_overnight``, and its value is money the next session cannot use
    (``carried``)."""
    if fee is None:
        raise MissingData("no fees for this session")
    if not len(k.t) or not len(k.qt):
        raise MissingData(f"{o.symbol}: no SIP trades or quotes for the session")
    cancel, flat = close - 1800, close - 300
    halts = sorted([*halts, *(infer_halts(k.t, end=close) if infer else ())])
    hit = first_trade(k, o.sent, cancel, lambda p: p >= o.trigger, halts)
    if hit is None:
        return Result(o.symbol, "not_triggered")
    buys = take(1, hit + react, cancel, o.qty, k, halts, o.limit, share, max_age=max_age)
    if not buys:
        return Result(o.symbol, "not_filled")
    t0, first = buys[0][0], buys[0][2]
    stop, live = first - STOP_ATR * o.atr, t0 + PROTECT
    # A first fill under the trigger puts the stop lower, and a later part may still cost the limit: what is
    # left of the order is cut at once, so that all of it at the limit stays inside the planned risk.
    room = buys[0][1] + int((o.risk - buys[0][1] * STOP_ATR * o.atr) / (o.limit - stop) + 1e-9)
    kept = []
    for t, n, p, h in buys:
        if room > 0:
            kept.append((t, min(n, room), p, h))
            room -= n
    buys = kept
    m = k.t >= t0
    ts = first_trade(Tape(k.t[m], k.p[m], k.s[m], *(np.zeros(0),) * 5), live, flat, lambda p: p <= stop, halts)
    if ts is not None:                                          # the rest of the buy dies with the stop
        buys = [b for b in buys if b[0] < ts + react]           # our cancel needs the same time to arrive
        start = ts + react                                      # each lot also waits for its own stop
    else:
        start = flat
    qty = sum(b[1] for b in buys)
    sells = take(-1, start, close, qty, k, halts, share=share, lots=[(t + PROTECT, n) for t, n, *_ in buys], max_age=max_age)
    left, reason, carried = qty - sum(b[1] for b in sells), "close" if ts is None else "stop", 0.0
    if left:
        if next_day is None:
            raise MissingData(f"{o.symbol}: {left} shares could not be sold and the next session is unknown")
        carried = left * float(k.p[k.t < close][-1])
        if isinstance(next_day, str):
            if next_day != WORTHLESS:
                raise MissingData(f"{o.symbol}: unknown next session {next_day!r}")
            late, reason = [(0.0, left, 0.0, 0.0)], WORTHLESS
        else:
            reason = "forced_overnight"
            late = take(-1, react, next_close, left, next_day, infer_halts(next_day.t, end=next_close) if infer else (), share=share, max_age=max_age)
        if sum(n for _, n, *_ in late) < left:
            raise MissingData(f"{o.symbol}: the next session's bids do not cover {left} shares")
        sells += [(NEXT_DAY + t, n, p, h) for t, n, p, h in late]
    fees = sum(fee(n, p) for _, n, p, _ in sells)
    if not (math.isfinite(fees) and fees >= 0):
        raise MissingData("the fee is not a number")
    cost = sum(n * (h + p * SLIP) for _, n, p, h in buys + sells)
    return Result(o.symbol, "filled" if qty == o.qty else "partial", qty,
                  sum(n * p for _, n, p, _ in sells) - sum(n * p for _, n, p, _ in buys) - fees,
                  cost + fees, sum(n * (p - stop) for _, n, p, _ in buys), o.qty * o.limit, unprotected(buys, k, halts), reason, carried, buys, sells, hit, start - react)


# ---------------------------------------------------------------- models, fixed on the training years

def check_training(X, y, least: int = 100) -> None:
    if len(X) != len(y) or len(y) < least or not np.isfinite(y).all() or np.isnan(X).all(axis=0).any() or np.isinf(X).any():
        raise MissingData("the training trades are too few or incomplete")


class Model:
    """Trained once on 2016-2023 and never refitted. Missing values take the training median,
    features are clipped to the training 1st-99th percentile and standardised there.
    ``ridge``: net bps, penalty 10. ``logistic``: top 20 % of the training trades, L2 penalty 10."""

    def __init__(self, kind: str, X: np.ndarray, y: np.ndarray, penalty: float = 10.0):
        self.kind = kind
        check_training(X, y)
        self.med = np.nanmedian(X, axis=0)
        X = np.where(np.isnan(X), self.med, X)
        self.lo, self.hi = np.quantile(X, .01, axis=0), np.quantile(X, .99, axis=0)
        Z = np.clip(X, self.lo, self.hi)
        self.mu, sd = Z.mean(0), Z.std(0)
        self.sd = np.where(sd > 0, sd, 1.0)
        A = (Z - self.mu) / self.sd
        eye = penalty * np.eye(A.shape[1])
        if kind == "ridge":
            self.b0, self.w = float(y.mean()), np.linalg.solve(A.T @ A + eye, A.T @ (y - y.mean()))
        elif kind == "logistic":
            z = (y >= np.quantile(y, .8)).astype(float)
            B, P, w = np.c_[np.ones(len(A)), A], np.zeros((A.shape[1] + 1,) * 2), np.zeros(A.shape[1] + 1)
            P[1:, 1:] = eye
            for _ in range(50):                                 # Newton steps
                q = 1 / (1 + np.exp(-np.clip(B @ w, -30, 30)))
                step = np.linalg.solve(B.T @ (B * (q * (1 - q))[:, None]) + P + 1e-9 * np.eye(len(w)), B.T @ (z - q) - P @ w)
                w = w + step
                if np.abs(step).max() < 1e-10:
                    break
            else:                                               # a model that is still moving is not the registered one
                raise MissingData("the logistic model did not converge in 50 steps")
            self.b0, self.w = float(w[0]), w[1:]
        else:
            raise ValueError(kind)
        self.cut = float(np.quantile(self.score(X), .8))        # "top 20 %" is this fixed line

    def score(self, X: np.ndarray) -> np.ndarray:
        X = np.clip(np.where(np.isnan(X), self.med, X), self.lo, self.hi)
        return self.b0 + (X - self.mu) / self.sd @ self.w


def scores(train_x, train_y, x) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """{predictor: (score, chosen)} for the 7 predictors; chosen = above the training 80th percentile."""
    check_training(train_x, train_y)
    out = {}
    med = np.nanmedian(train_x, axis=0)
    for j, (name, sg) in enumerate(zip(FEATURES, SIGNS)):
        a, b = (sg * np.where(np.isnan(v[:, j]), med[j], v[:, j]) for v in (train_x, x))
        out[name] = b, b > np.quantile(a, .8)
    for kind in ("ridge", "logistic"):
        m = Model(kind, train_x, train_y)
        s = m.score(x)
        out[kind] = s, s > m.cut
    return out


# ---------------------------------------------------------------- tests

def draws(sessions: int, n: int, block: float = 10, seed: int = 20261222) -> np.ndarray:
    """(n, sessions): how often each session appears in each stationary-bootstrap draw."""
    rng, out, pos = np.random.default_rng(seed), np.zeros((n, sessions), np.float32), np.arange(sessions)
    for j in range(n):
        new = rng.random(sessions) < 1 / block
        new[0] = True
        run = np.maximum.accumulate(np.where(new, pos, 0))
        out[j] = np.bincount((rng.integers(0, sessions, sessions)[run] + pos - run) % sessions, minlength=sessions)
    return out


def p_value(obs: float, boot: np.ndarray) -> float:
    boot = np.where(np.isfinite(boot), boot, np.inf)            # a draw that cannot be computed counts against us
    return float((1 + np.sum(boot - obs >= obs)) / (len(boot) + 1))


def within(score, y, day, sessions: int, W: np.ndarray | None = None) -> tuple[float, np.ndarray, dict]:
    """The registered measure: rank correlation inside the session.

    1. ``a``, ``b`` = mid-ranks of the scores and of the net returns over all filled trades.
    2. Each is centred on the mean of its own session.
    3. r = sum(a b) / sqrt(sum(a^2) sum(b^2)) over all trades.

    Good and bad sessions cancel in step 2, so scores shuffled inside their sessions give 0 on
    average and no baseline is subtracted. A session with one trade carries no information."""
    a, b = ranks(np.asarray(score, float)), ranks(np.asarray(y, float))
    a, b = a - a.mean(), b - b.mean()
    f = lambda v: np.bincount(day, weights=v, minlength=sessions)  # noqa: E731
    n, sa, sb = np.maximum(f(np.ones(len(a))), 1), f(a), f(b)
    ab, aa, bb = f(a * b) - sa * sb / n, f(a * a) - sa * sa / n, f(b * b) - sb * sb / n

    def ratio(w):
        with np.errstate(divide="ignore", invalid="ignore"):
            return (w @ ab) / np.sqrt((w @ aa) * (w @ bb))
    obs = float(ratio(np.ones(sessions))) if aa.sum() > 1e-9 and bb.sum() > 1e-9 else 0.0
    raw = float((a @ b) / math.sqrt((a @ a) * (b @ b))) if a.any() and b.any() else 0.0
    return obs, ratio(W) if W is not None else np.zeros(0), {"spearman_over_all": raw, "sessions_with_two_trades": int((f(np.ones(len(a))) >= 2).sum())}


def gap(chosen, y, day, sessions: int, W: np.ndarray) -> tuple[float, np.ndarray]:
    """Mean net of the chosen trades minus the mean of the rest."""
    f = lambda v: np.bincount(day, weights=v, minlength=sessions)  # noqa: E731
    c = np.asarray(chosen, float)
    n1, s1, n0, s0 = f(c), f(c * y), f(1 - c), f((1 - c) * y)

    def d(w):
        with np.errstate(divide="ignore", invalid="ignore"):
            return (w @ s1) / (w @ n1) - (w @ s0) / (w @ n0)
    obs = float(d(np.ones(sessions)))
    return (obs, d(W)) if math.isfinite(obs) else (0.0, np.full(len(W), np.inf))


def rank_test(score, chosen, y, day, sessions: int, W: np.ndarray) -> dict:
    """Both halves must hold, so the p-value is the larger of the two."""
    imp, bi, info = within(score, y, day, sessions, W)
    g, bg = gap(chosen, y, day, sessions, W)
    ok = bi[np.isfinite(bi)]
    return {"within_session": imp, "ci95": [float(np.quantile(ok, q)) for q in (.025, .975)] if len(ok) else None, "top_minus_rest_bps": g,
            "chosen": int(np.sum(chosen)), "chosen_mean_bps": float(np.mean(y[chosen])) if np.any(chosen) else 0.0,
            "p": max(p_value(imp, bi), p_value(g, bg)), **info}


def daily_test(x: np.ndarray, W: np.ndarray) -> float:
    return p_value(float(x.mean()), W @ x / len(x))


def holm(p: dict[str, float], alpha: float = 0.05) -> dict[str, dict]:
    if not all(math.isfinite(v) and 0 <= v <= 1 for v in p.values()):
        raise MissingData("a test has no p-value")
    out, last, m = {}, 0.0, len(p)
    for i, k in enumerate(sorted(p, key=lambda k: (p[k], k))):
        last = min(1.0, max(last, (m - i) * p[k]))
        out[k] = {"p": p[k], "adjusted": last, "reject": last < alpha}
    return out


def without(days: np.ndarray, symbols, day_pnl: np.ndarray, trade_pnl: np.ndarray, best: int = 5) -> dict:
    """Profit left without the best sessions, and without the best single stock."""
    by: dict[str, float] = {}
    for s, v in zip(symbols, trade_pnl):
        by[s] = by.get(s, 0.0) + float(v)
    top = max(by, key=by.get) if by else None
    order = np.argsort(-day_pnl, kind="stable")[:best]
    total = float(day_pnl.sum())
    return {"total": total, "best_sessions": [str(days[i]) for i in order], "without_best_sessions": total - float(day_pnl[order].sum()),
            "best_stock": top, "without_best_stock": total - by.get(top, 0.0)}


# ---------------------------------------------------------------- data checks before the lock

def delay_report(rows: list[tuple[str, str, float | None]], resolution: float) -> dict:
    """``rows``: (session, symbol, seconds until its data arrived, None = never). Every symbol must be
    there in every session: a late one that was left out would make the delay look short. Only a session in
    which nothing at all arrived is an outage, and it is listed: such a session has no trades."""
    got = [(d, s, x) for d, s, x in rows if x is not None]
    if not got:
        raise ValueError("nothing measured")
    if not all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for *_, x in got) or not (math.isfinite(resolution) and resolution >= 0):
        raise MissingData("a delay that is not a time")
    want = {(d, s) for d in {r[0] for r in rows} for s in {r[1] for r in rows}}
    if len(rows) != len(want) or {r[:2] for r in rows} != want:
        raise MissingData("a symbol without its row in some session, or with two")
    part_of = {r[0] for r in got}
    lost = [r[:2] for r in rows if r[2] is None and r[0] in part_of]
    if lost:
        raise MissingData(f"arrivals nobody saw: {lost[:5]}")
    v = np.array([x for *_, x in got])
    days = sorted({r[0] for r in rows})
    q = lambda a: {"n": len(a), **{f"p{p}": float(np.quantile(a, p / 100)) for p in (50, 95, 99)}, "max": float(np.max(a))}  # noqa: E731
    part = lambda i, key: q(np.array([r[2] for r in got if r[i] == key]))  # noqa: E731
    return {"all": q(v), "sessions": len(days), "resolution_s": resolution, "missing": [r[:2] for r in rows if r[2] is None],
            "by_session": {d: part(0, d) for d in days if any(r[0] == d for r in got)},
            "by_symbol": {s: part(1, s) for s in sorted({r[1] for r in got})},
            "stress_delay_s": float(v.max()) + resolution,
            "note": "p99 is an estimate from this sample, not a bound; symbols of one session are not independent"}


def finra_symbols(text: str) -> dict[str, float]:
    """{ticker: reported volume} of one FINRA consolidated daily file: a roster of that day,
    delisted companies included, that does not depend on the price source.

    It audits the universe after the fact. It chooses no stock: ``decide`` never receives it."""
    lines = text.strip().splitlines()
    head = [h.replace(" ", "") for h in lines[0].split("|")]
    if head[:2] != ["Date", "Symbol"] or "TotalVolume" not in head:
        raise ValueError("unknown FINRA layout")
    i, out = head.index("TotalVolume"), {}
    for ln in lines[1:]:
        c = ln.split("|")
        if len(c) == len(head) and c[1]:
            out[c[1]] = out.get(c[1], 0.0) + float(c[i])
    return out


def roster_before(roster: dict[str, dict[str, float]], day: str) -> dict[str, float]:
    """The newest roster published before ``day``. FINRA posts a day's file that evening, so the
    file of the day itself may never reach an opening decision."""
    past = [d for d in roster if d < day]
    if not past:
        raise MissingData(f"no FINRA file before {day}")
    return roster[max(past)]


def preflight(days: list[str], fees: Fees, elig: dict[str, set], data: dict[str, set], cover: dict, max_missing: float = 0.02) -> None:
    """Refuses the whole run, before any profit, when something needed is absent."""
    if not days:
        raise MissingData("no sessions")
    for d in days:
        fees.on(d)
        want = elig.get(d)
        if not want:
            raise MissingData(f"{d}: no eligible stocks")
        lost = len(want - data.get(d, set())) / len(want)
        if lost > max_missing:
            raise MissingData(f"{d}: SIP data absent for {lost:.1%} of the eligible stocks")
    if not cover.get("ok"):
        raise MissingData("the historical universe is below the required coverage")


def coverage(roster: dict[str, dict[str, float]], have: dict[str, set], known_other: set = frozenset(), min_volume: float = 250_000,
             total: float = 0.99, worst: float = 0.97) -> dict:
    """Share of each day's active tickers for which the price source has a bar."""
    day, lost = {}, {}
    n = got = 0
    for d in sorted(roster):
        want = {s for s, v in roster[d].items() if v >= min_volume and s not in known_other}
        miss = want - have.get(d, set())
        for s in miss:
            lost[s] = lost.get(s, 0) + 1
        day[d] = 1 - len(miss) / len(want) if want else 0.0
        n, got = n + len(want), got + len(want) - len(miss)
    share = got / n if n else 0.0
    return {"coverage": share, "worst_day": min(day.values(), default=0.0), "missing": dict(sorted(lost.items(), key=lambda x: (-x[1], x[0]))),
            "ok": bool(day) and share >= total and min(day.values()) >= worst}
