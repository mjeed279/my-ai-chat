"""Walk-forward machine-learning baseline: CatBoost on minute-bar features (paper data only).

Question: can a gradient-boosted model, with fixed settings and no tuning, predict the
return over the next h minutes well enough to beat the round-trip cost out of sample?

- Features use only bars up to the close of bar t (tested): returns over 1-60 minutes,
  return since the open, overnight gap, previous session, range, realised volatility,
  volume ratio, distance to session VWAP, time of day, day of week, and the move since
  the open over its usual size at that minute (the noise-boundary idea), plus the symbol.
- Target: the return from the open of bar t+1 to the open of bar t+1+h, inside the session
  (the backtester's fills).
- Walk-forward: refit every ``refit_months`` on every earlier session (expanding), test on
  the next months only. Hyper-parameters are fixed; nothing is selected on test data.
- Trading: one position per symbol at a time, $5,000 at the last known close, held h minutes,
  long when the prediction exceeds the round-trip cost *expected at the decision* (the exit is
  priced from the last 30 minutes, see ``limit_bps``), short when below minus it. The cost the
  trade really met is charged afterwards.
- Gaps: every distance is counted on the clock, not in rows. A minute without a bar has no
  value; an entry minute without a bar is no trade; a missing exit bar means out at the next
  bar's open (at the last price if none follows), counted in ``gap_exits``.
- Between training and test one whole session is left out (``purged``); a target never leaves
  its session, so no training outcome can touch the test.
- Fills: a trade gets at most ``PARTICIPATION`` of the entry minute's volume; what the exit minute
  cannot take is sold at the next opens (``executed``). A short pays for one day of borrowed shares.
  Trades of several symbols in one minute in one direction pay their joint impact (``crowd``).
- Verdict: the project's rule (100+ trades, deflated Sharpe >= 0.95 over every trial in
  trading/trials.json, mean > 0, profit factor > 1.1); the account's loss limits (trading/risk.py),
  judged with the worst price of every open trade, must leave it running; a fifth of the volume and
  doubled costs must still earn something; and the data must have a record of their origin. t is
  clustered by day (``day_t``), the 5-95 % range of the Sharpe ratio is reported. Compared with
  the simplest predictor (the sign of the last h minutes) traded the same way.

Version note: the stored study (trials.json, run 50946062605, 2026-12-22) was made
by `git show 7a2e606:trading/ml.py`: its threshold knew the exit's cost, its
size the entry's open, its t took trades as independent, it had no loss limits. It is not a
result of this code, and it was not run again.

    python -m trading.ml --csv-dir data/cache --symbols SPY,QQQ,IWM --horizons 5,15,30,60 \\
        --costs calibrated --calibration sip-calibration.json --out ml.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import timedelta
from itertools import groupby

import numpy as np
import pandas as pd

from .backtest import LIQUIDITY, PARTICIPATION, survives
from .costs import BORROW_ANNUAL, DYNAMIC, CostModel
from .data import DataError, doubts, known_file, provenance, separate
from .horizon import FIXED, calibrated
from .hours import close_time
from .metrics import TRADING_DAYS, deflated_sharpe, interval, probabilistic_sharpe
from .research import trials_total
from .risk import RiskLimits

PARAMS = dict(iterations=300, depth=6, learning_rate=0.05, loss_function="RMSE", random_seed=0,
              verbose=False, allow_writing_files=False)
NOTIONAL, EQUITY = 5000.0, 20000.0
RENT_BPS = BORROW_ANNUAL / 360 * 1e4             # of a short trade: one day of borrowed shares
THIN = PARTICIPATION * LIQUIDITY["a_fifth_of_the_volume"]["share"]
MAX_UNREAL = 0.01                                # of the trades may have a fill that the data do not support
FIRST_DECISION, LAST_DECISION = 15, 330          # minutes after 09:30: 09:45 .. 15:00
FEATURES = ["ret_1", "ret_5", "ret_15", "ret_30", "ret_60", "ret_open", "gap", "prev_day", "range_5",
            "range_15", "rv_30", "vol_ratio", "vwap_dist", "minute", "dow", "noise_ratio", "symbol"]


def load(path: str, symbol: str) -> pd.DataFrame:
    """The session's bars. Refuses what trading/data.py refuses: a file out of order or with two
    bars for one minute is a broken download, and sorting it would hide that."""
    known_file(path)
    df = pd.read_csv(path, parse_dates=["timestamp"]).rename(columns={"timestamp": "ts"})
    ts = df["ts"]
    if df.empty:
        raise DataError(f"no bars in {path}")
    if not pd.api.types.is_datetime64_dtype(ts):
        raise DataError(f"timestamps of {path} must be exchange-local, without an offset")
    if not ts.is_monotonic_increasing:
        raise DataError(f"bars out of order at {symbol} {ts[ts.diff() < pd.Timedelta(0)].min()}")
    twice = ts.dt.floor("min").duplicated()
    if twice.any():
        raise DataError(f"duplicate bar {symbol} {ts[twice].iloc[0]}")
    px = df[["open", "high", "low", "close"]].to_numpy(float)
    bad = ~(np.isfinite(px) & (px > 0)).all(axis=1) | (px[:, 1] < px.max(axis=1)) | (px[:, 2] > px.min(axis=1)) | (df["volume"] < 0)
    if bad.any():
        raise DataError(f"impossible bar {symbol} {ts[bad].iloc[0]}")
    df["symbol"] = symbol
    df = df[ts.dt.time < ts.dt.date.map(close_time)].reset_index(drop=True)      # no prints after a half day's close
    return df[["ts", "open", "high", "low", "close", "volume", "symbol"]]


def at(d: pd.DataFrame, col: str, k: int) -> np.ndarray:
    """``col`` of the bar exactly ``k`` steps away on the clock, NaN when there is none. ``d`` is
    one symbol in time order; ``key`` = session number x 1440 + step."""
    key = d["key"].to_numpy()
    j = np.minimum(np.searchsorted(key, key + k), len(key) - 1)
    return np.where(key[j] == key + k, d[col].to_numpy(float)[j], np.nan)


def fills(d: pd.DataFrame, h: int, last: pd.Series) -> pd.DataFrame:
    """The trade decided at each bar: in at the next step's open, out at the open h steps later or
    at the first bar after it. ``last``: the session's last scheduled step (the clock, not the data).

    ``target`` bps, ``out`` step of the exit, ``ref`` row of the last bar before it, ``late`` = the
    planned exit bar was missing. No target where the plan passes the close or no entry bar came."""
    key, op = d["key"].to_numpy(), d["open"].to_numpy(float)
    sess, pos = key // 1440, d["pos"].to_numpy()
    end = np.searchsorted(sess, sess, side="right")                # one past the session's last row
    i = np.searchsorted(key, key + 1 + h)
    later = i < end                                                # a bar at or after the planned exit
    ref = np.where(later, i, end) - 1
    px = np.where(later, op[np.minimum(i, len(d) - 1)], d["close"].to_numpy(float)[ref])
    out = np.where(later, pos[np.minimum(i, len(d) - 1)], pos[ref] + 1)
    enter = at(d, "open", 1)
    ok = (pos + 1 + h <= last.to_numpy()) & ~np.isnan(enter)
    return pd.DataFrame({"target": np.where(ok, (px / enter - 1) * 1e4, np.nan), "enter": enter, "out": out,
                         "ref": np.where(ok, ref, np.arange(len(d))), "late": ok & (out != pos + 1 + h)}, index=d.index)


def executed(d: pd.DataFrame, share: float, tag: str = "", per: float = 1.0) -> pd.DataFrame:
    """What the trades of ``fills`` really get when an order may take ``share`` of the volume of its minute
    (``per``: minutes in a bar). ``filled``: the part of the wanted shares that was bought. ``move`` bps: to
    the average price of the sale, which goes on at the next opens for as long as the volume does not
    suffice; ``out``: the step of its last part. ``unreal``: sold at the end without a market, or a
    volume nobody reported. ``low_move``/``high_move`` follow the longer stay."""
    key, pos, op, cl, vol = (d[k].to_numpy(float) for k in ("key", "pos", "open", "close", "volume"))
    n, sess = len(d), key // 1440
    room = np.where(np.isnan(vol), np.inf, np.floor(share * vol / per + 1e-9))
    end = np.searchsorted(sess, sess, side="right")
    want, tgt = _shares(d).astype(float), d["target"].to_numpy(float)
    ok, i, j = ~np.isnan(tgt), np.minimum(np.searchsorted(key, key + 1), n - 1), d["ref"].to_numpy() + 1
    got = np.where(ok, np.minimum(want, room[i]), 0.0)
    move, out, enter = tgt.copy(), d["out"].to_numpy(float).copy(), d["enter"].to_numpy(float)
    low, high = (d[k].to_numpy(float).copy() for k in ("low_move", "high_move"))
    unreal = ok & (np.isnan(vol[i]) | (j >= end) | np.isnan(vol[np.minimum(j, n - 1)]))
    lows, highs = d["low"].to_numpy(float), d["high"].to_numpy(float)
    for r in np.flatnonzero(ok & (got > 0) & (j < end) & (got > room[np.minimum(j, n - 1)])):
        left, value, k = got[r], 0.0, j[r]
        while left > 0 and k < end[r]:
            q = min(left, room[k])
            left, value, k = left - q, value + q * op[k], k + 1
        if left > 0:                                            # the session is over: the rest at its last price
            value, unreal[r] = value + left * cl[end[r] - 1], True
        out[r] = pos[k - 1] + (left > 0)
        move[r] = (value / got[r] / enter[r] - 1) * 1e4
        low[r], high[r] = min(low[r], (lows[j[r]:k].min() / enter[r] - 1) * 1e4), max(high[r], (highs[j[r]:k].max() / enter[r] - 1) * 1e4)
    return pd.DataFrame({"filled" + tag: got / want, "move" + tag: move, "out" + tag: out, "low_move" + tag: low, "high_move" + tag: high, "unreal" + tag: unreal}, index=d.index)


def with_fills(d: pd.DataFrame, per: float = 1.0) -> pd.DataFrame:
    """``d`` with the fills of the default share and, under ``_thin``, of a fifth of it; and what each leg
    takes of its last known volume (``p_in``, ``p_out``)."""
    a, b = executed(d, PARTICIPATION, per=per), executed(d, THIN, "_thin", per)
    qty, vol = _shares(d), np.maximum(d["volume"].to_numpy(float) / per, 1.0)
    part = np.where(np.isnan(vol), 1.0, qty / vol)
    return d.drop(columns=["out", "low_move", "high_move"]).join(a).join(b).assign(p_in=part, p_out=qty / np.where(np.isnan(vol), qty, vol)[d["ref"].to_numpy()])


def features(df: pd.DataFrame, h: int) -> pd.DataFrame:
    """One row per bar: features known at its close, the forward target (see ``fills``) and
    ``pos``, the minute of its session. ``df`` is one symbol, time-ordered, exchange-local."""
    d = df.copy()
    d["date"] = d["ts"].dt.date
    d["minute"] = (d["ts"].dt.hour * 60 + d["ts"].dt.minute) - (9 * 60 + 30)
    d["pos"] = d["minute"]
    d["key"] = pd.factorize(d["date"])[0] * 1440 + d["minute"]
    g = d.groupby("date", sort=False)
    c, o = d["close"], d["open"]
    for k in (1, 5, 15, 30, 60):
        d[f"ret_{k}"] = (c / at(d, "close", -k) - 1) * 1e4
    first_open = g["open"].transform("first")
    d["ret_open"] = (c / first_open - 1) * 1e4
    sess = g.agg(o=("open", "first"), c=("close", "last"))
    prev_close = sess["c"].shift(1)
    prev_ret = (sess["c"] / sess["o"] - 1) * 1e4
    d["gap"] = d["date"].map((sess["o"] / prev_close - 1) * 1e4)
    d["prev_day"] = d["date"].map(prev_ret.shift(1))
    past = lambda k, col, need: d.rolling(f"{k}min", on="ts", min_periods=need)[col]  # noqa: E731  minutes, not rows; a night is longer than any window
    for k in (5, 15):
        d[f"range_{k}"] = (past(k, "high", 1).max() - past(k, "low", 1).min()) / c * 1e4
    d["rv_30"] = past(30, "ret_1", 10).std()
    d["vol_ratio"] = d["volume"] / past(30, "volume", 5).mean().replace(0, np.nan)
    tp = (d["high"] + d["low"] + d["close"]) / 3
    pv = (tp * d["volume"]).groupby(d["date"], sort=False).cumsum()
    vv = d["volume"].groupby(d["date"], sort=False).cumsum()
    d["vwap_dist"] = (c / (pv / vv.replace(0, np.nan)) - 1) * 1e4
    d["dow"] = d["ts"].dt.dayofweek
    # |move since open| over its mean at this minute in the 14 previous sessions
    piv = d.pivot_table(index="date", columns="minute", values="ret_open", aggfunc="last").abs()
    usual = piv.rolling(14, min_periods=10).mean().shift(1).replace(0, np.nan)
    key = pd.MultiIndex.from_arrays([d["date"], d["minute"]])
    usual_s = usual.stack()
    d["noise_ratio"] = d["ret_open"].abs().values / usual_s.reindex(key).values
    bell = d["date"].map({x: close_time(x).hour * 60 + close_time(x).minute - 571 for x in sess.index})
    d = d.join(fills(d, h, bell))
    ref = d["ref"].to_numpy()                    # how far the price went for and against while held
    d["low_move"] = (past(h, "low", 1).min().to_numpy()[ref] / d["enter"] - 1) * 1e4
    d["high_move"] = (past(h, "high", 1).max().to_numpy()[ref] / d["enter"] - 1) * 1e4
    return with_fills(d)


class _Ref:
    """What CostModel reads of the bar before a fill."""
    __slots__ = ("high", "low", "close", "volume")

    def __init__(self, high, low, close, volume):
        self.high, self.low, self.close, self.volume = high, low, close, volume


def _shares(d: pd.DataFrame) -> np.ndarray:
    """$5,000 at the last known close: the next open is not known when the order is sized."""
    return np.maximum(1, np.floor(NOTIONAL / d["close"].to_numpy(float))).astype(int)


def _one_way(model: CostModel, d: pd.DataFrame, rows: np.ndarray, qty: np.ndarray) -> np.ndarray:
    """The cost model itself, one call per fill: a second, vectorised formula could drift from it."""
    bars = (d[k].to_numpy(float)[rows].tolist() for k in ("high", "low", "close", "volume"))
    return np.array([model.cost_bps(_Ref(*b), q) for *b, q in zip(*bars, qty.tolist())], float)


def _fees(model: CostModel, d: pd.DataFrame, qty: np.ndarray, price) -> np.ndarray:
    dated = getattr(model, "on", lambda day: model)                # a model with dated fees gives the day's
    by = {x: dated(x) for x in d["date"].unique()}
    return np.array([by[x].fees(-1, q, p) / (q * p) * 1e4 for x, q, p in zip(d["date"], qty.tolist(), np.asarray(price, float).tolist())], float)


def cost_bps(model: CostModel, d: pd.DataFrame, h: int) -> pd.Series:
    """Round trip per row as it turned out: entry priced from bar t, exit from the bar before the
    exit fill, plus sell-side fees. It uses the exit, so it may be charged, never decided on."""
    qty = _shares(d)
    legs = _one_way(model, d, np.arange(len(d)), qty) + _one_way(model, d, d["ref"].to_numpy(), qty)
    return pd.Series(legs + _fees(model, d, qty, d["enter"] * (1 + d["target"] / 1e4)), index=d.index).where(d["target"].notna())


def impacts(model: CostModel, d: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """The part of the two legs of ``cost_bps`` that is the impact of our own size."""
    now = _one_way(model, d, np.arange(len(d)), _shares(d)) - _one_way(model, d, np.arange(len(d)), np.zeros(len(d), int))
    return now, now[d["ref"].to_numpy()]


def limit_bps(model: CostModel, d: pd.DataFrame) -> pd.Series:
    """The round trip expected at the close of bar t, from bars up to t only: the entry's own cost
    and, for the exit, the average one-way cost of the last 30 minutes. This decides the entry."""
    qty = _shares(d)
    now = _one_way(model, d, np.arange(len(d)), qty)
    usual = pd.DataFrame({"ts": d["ts"], "x": now}).rolling("30min", on="ts", min_periods=1)["x"].mean()
    return usual + now + _fees(model, d, qty, d["close"])


def decision_rows(d: pd.DataFrame) -> pd.Series:
    return (d["minute"] >= FIRST_DECISION) & (d["minute"] <= LAST_DECISION) & d["target"].notna()


def purged(rows: pd.DataFrame, first, embargo: int = 1) -> pd.DataFrame:
    """The training rows for a test that begins on ``first``: every session before it except the
    last ``embargo``. Targets end inside their session, so one session is more than any horizon."""
    days = sorted(rows["date"].unique())
    k = sum(x < first for x in days) - embargo
    return rows[rows["date"] < days[k]] if k > 0 else rows.iloc[:0]


def no_infinite(d: pd.DataFrame, cols) -> None:
    """A missing value (NaN) is information; an infinite one is a broken calculation."""
    bad = [c for c in cols if pd.api.types.is_numeric_dtype(d[c]) and np.isinf(d[c].to_numpy(float)).any()]
    if bad:
        raise DataError(f"infinite values in {bad}")


def standardised(Xtr: np.ndarray, Xte: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(train, test, unusable test rows) for a linear model. A missing value becomes the training
    mean *and* a 1 in an extra column, so the model can tell it from an average one. A test row that
    lacks a measure which training never lacked has no honest prediction: it is marked unusable."""
    if np.isinf(Xtr).any() or np.isinf(Xte).any():
        raise DataError("infinite feature")
    use = ~np.isnan(Xtr).all(axis=0)
    Xtr, Xte = Xtr[:, use], Xte[:, use]
    mu, sd, holes = np.nanmean(Xtr, 0), np.nanstd(Xtr, 0), np.isnan(Xtr).any(axis=0)
    sd = np.where(sd > 0, sd, 1)

    def fill(X):
        return np.column_stack([np.where(np.isnan(X), 0.0, (X - mu) / sd), np.isnan(X)[:, holes]])
    return fill(Xtr), fill(Xte), np.isnan(Xte)[:, ~holes].any(axis=1)


def corr(p, y) -> float:
    """Correlation over the pairs that exist; NaN when either side is constant (it has none)."""
    p, y = np.asarray(p, float), np.asarray(y, float)
    ok = np.isfinite(p) & np.isfinite(y)
    p, y = p[ok], y[ok]
    return float(np.corrcoef(p, y)[0, 1]) if len(p) > 2 and np.ptp(p) > 0 and np.ptp(y) > 0 else float("nan")


def mean_ic(ics) -> tuple[float | None, int]:
    """(mean over the folds that have a correlation, folds without one). The second number belongs
    next to the first: a model that was constant in nine folds of ten was not measured in them."""
    x = np.array([v for v in ics if v is not None and np.isfinite(v)], float)
    return (round(float(x.mean()), 4) if len(x) else None), len(ics) - len(x)


def day_t(x, days, lags: int = 5) -> tuple[float, float]:
    """t and two-sided p of a mean whose errors hang together within a day and between near days
    (sums by day, Newey-West up to ``lags`` days). Trades of one day are not independent draws.
    The variance never goes below the day-clustered one. NaN when there is too little to judge."""
    from scipy import stats
    x = np.asarray(x, float)
    if not np.isfinite(x).all():
        raise ValueError("a missing outcome in a test statistic")
    if not len(x):
        return float("nan"), float("nan")
    u = np.bincount(pd.factorize(np.asarray(days), sort=True)[0], weights=x - x.mean())
    k = len(u)
    own = u @ u
    near = 2 * sum((1 - j / (lags + 1)) * (u[j:] @ u[:-j]) for j in range(1, lags + 1) if k >= 10 * j)
    se = math.sqrt(max(own, own + near) * k / max(1, k - 1)) / len(x)
    if k < 3 or se <= 1e-12 * max(1.0, abs(x.mean())):
        return float("nan"), float("nan")
    t = float(x.mean() / se)
    return t, float(2 * stats.t.sf(abs(t), k - 1))


def simulate(rows: pd.DataFrame, signal: pd.Series, h: int, step: int = 1) -> list[dict]:
    """One position per symbol at a time, held h steps of ``step`` minutes (longer over a gap in the
    data or while the volume does not suffice). ``signal`` is +1, -1 or 0. ``worst_bps``: the lowest point
    of the trade, costs included. ``weight``: the part of the wanted size that was filled."""
    trades = []
    rows = rows.assign(sig=signal)
    plan = {"out": rows["pos"] + 1 + h, "late": False, "low_move": rows["target"], "high_move": rows["target"]}
    plan |= {"move": rows["target"], "filled": 1.0, "unreal": False, "imp_in": 0.0, "imp_out": 0.0, "p_in": 1.0, "p_out": 1.0}
    rows = rows.assign(**{k: v for k, v in plan.items() if k not in rows})
    cols = ["pos", "sig", "move", "cost", "ts", "out", "late", "low_move", "high_move", "filled", "unreal", "imp_in", "imp_out", "p_in", "p_out"]
    for (sym, day), grp in rows.groupby(["symbol", "date"], sort=True):
        busy = -1
        for pos, sig, tgt, cst, ts, out, late, lo, hi, part, odd, *legs in zip(*(grp[c] for c in cols)):
            if sig == 0 or pos < busy or not part > 0:
                continue
            cst = cst + RENT_BPS * (sig < 0)
            net = float(sig * tgt - cst)
            trades.append({"symbol": sym, "date": day, "ts": ts, "side": int(sig), "exit_ts": ts + timedelta(minutes=int(out - pos) * step),
                           "gross_bps": float(sig * tgt), "net_bps": net, "worst_bps": min(0.0, net, float((lo if sig > 0 else -hi) - cst)),
                           "late": bool(late), "weight": float(part), "unreal": bool(odd), "legs": legs, "enter_ts": ts + timedelta(minutes=step)})
            busy = out                           # in at t+1, out at t+1+h
    return crowd(trades)


def crowd(trades: list[dict]) -> list[dict]:
    """Orders of several symbols in one minute and one direction meet books that thin out together. With the
    square-root model an order that takes the part p of its volume pays as if it took p plus what the
    others take of theirs: the dearest case, all of them one book. Changes ``net_bps`` and ``worst_bps``."""
    at_: dict = {}
    for t in trades:
        at_.setdefault((t["enter_ts"], t["side"]), []).append((t, t["legs"][0], t["legs"][2]))
        at_.setdefault((t["exit_ts"], -t["side"]), []).append((t, t["legs"][1], t["legs"][3]))
    for legs in at_.values():
        total = sum(p for _, _, p in legs)
        for t, impact, p in legs if len(legs) > 1 else ():
            more = impact * (math.sqrt(total / p) - 1) if p > 0 else 0.0
            t["net_bps"], t["worst_bps"], t["joint_bps"] = t["net_bps"] - more, t["worst_bps"] - more, t.get("joint_bps", 0.0) + more
    return trades


def harsher(rows: pd.DataFrame, signal: pd.Series, h: int, step: int = 1) -> dict[str, list[dict]] | None:
    """The same decisions under every case of ``backtest.LIQUIDITY``; None when the rows know no volumes."""
    if "filled_thin" not in rows:
        return None
    thin = rows.drop(columns=[c[:-5] for c in rows if c.endswith("_thin") and c[:-5] in rows]).rename(columns=lambda c: c.removesuffix("_thin"))
    dear = rows.assign(**{k: 2 * rows[k] for k in ("cost", "imp_in", "imp_out") if k in rows})
    return dict(zip(LIQUIDITY, (simulate(thin, signal, h, step), simulate(dear, signal, h, step))))


def limited(trades: list[dict], limits: RiskLimits = RiskLimits(), notional: float = NOTIONAL, equity: float = EQUITY) -> tuple[list[dict], str | None]:
    """(the trades the account's loss limits would have allowed, the day the drawdown halt fell).

    After ``max_daily_loss_frac`` no entry that day, after ``max_drawdown_frac`` none ever again. Open
    trades count at their worst price, all of them at once: when that breaks a limit they are sold there
    (``cut``: the result becomes ``worst_bps``). The lows need not coincide, so this errs on the dear side."""
    kept, open_, eq, peak, start, day, shut = [], [], equity, equity, equity, None, False
    usd = lambda t, k: notional * t.get("weight", 1.0) * t[k] / 1e4  # noqa: E731

    def settle(done) -> str | None:
        nonlocal eq, peak
        for o in sorted(done, key=lambda o: o["exit_ts"]):
            eq += usd(o, "net_bps")
            peak = max(peak, eq)
            open_.remove(o)
            if eq <= peak * (1 - limits.max_drawdown_frac):
                return str(o["date"])
        return None
    for ts, batch in groupby(sorted(trades, key=lambda t: (t["ts"], t["symbol"])), key=lambda t: t["ts"]):
        batch = list(batch)
        gone = settle([o for o in open_ if o["exit_ts"] <= ts or o["date"] != batch[0]["date"]])
        if gone:
            return kept, gone
        if batch[0]["date"] != day:
            day, start, shut = batch[0]["date"], eq, False
        shut = shut or eq <= start * (1 - limits.max_daily_loss_frac)
        if shut:
            continue
        batch = [dict(t) for t in batch]
        kept += batch
        open_ += batch
        low = eq + sum(usd(o, "worst_bps") for o in open_)
        out = low <= peak * (1 - limits.max_drawdown_frac)
        if out or low <= start * (1 - limits.max_daily_loss_frac):
            for o in open_:
                o.update(net_bps=o["worst_bps"], cut=True)
            eq, shut, open_ = low, True, []
            if out:
                return kept, str(day)
    return kept, settle(list(open_))


def day_lows(trades: list[dict], days: list, notional: float = NOTIONAL) -> dict:
    """The lowest point of each day's P&L in dollars, open positions included. Positions held at the
    same time are taken at their worst prices together, so the true low is not below this."""
    out, by = {d: 0.0 for d in days}, {}
    for t in trades:
        by.setdefault(t["date"], []).append(t)
    for d, ts in by.items():
        for t in ts:
            done = sum(o.get("weight", 1.0) * o["net_bps"] for o in ts if o["exit_ts"] <= t["ts"])
            held = sum(o.get("weight", 1.0) * o["worst_bps"] for o in ts if o["ts"] < t["exit_ts"] and o["exit_ts"] > t["ts"])
            out[d] = min(out.get(d, 0.0), notional * (done + held) / 1e4)
        out[d] = min(out[d], notional * sum(t.get("weight", 1.0) * t["net_bps"] for t in ts) / 1e4)
    return out


def _num(x, digits: int):
    return round(float(x), digits) if np.isfinite(x) else None


def earned(trades: list[dict]) -> dict:
    """What ``backtest.survives`` asks of a harsher run."""
    net = [t["net_bps"] for t in trades]
    return {"trades": len(net), "avg_r": round(float(np.mean(net)), 3) if net else None,      # bps a trade: only its sign is asked
            "total_return": round(sum(t.get("weight", 1.0) * t["net_bps"] for t in trades) * NOTIONAL / 1e4 / EQUITY, 6)}


def summarize(trades: list[dict], days: list, n_trials: int, harsh: dict | None = None, doubt=()) -> dict:
    """``harsh``: the trades of the same decisions under harsher assumptions (``harsher``); without them the
    verdict is never positive. ``doubt``: reasons from ``data.doubts``."""
    if not trades:
        return {"trades": 0, "verdict": "insufficient_evidence"}
    net = np.array([t["net_bps"] for t in trades])
    gross = np.array([t["gross_bps"] for t in trades])
    t_stat, p_val = day_t(net, [t["date"] for t in trades])        # refuses a missing outcome
    pnl_day = {d: 0.0 for d in days}
    for t in trades:
        pnl_day[t["date"]] = pnl_day.get(t["date"], 0.0) + NOTIONAL * t.get("weight", 1.0) * t["net_bps"] / 1e4
    rets = [pnl_day[d] / EQUITY for d in sorted(pnl_day)]
    sd = float(np.std(rets))
    wins, losses = net[net > 0].sum(), -net[net <= 0].sum()
    kept, halted = limited(trades)
    by_year = {}
    for t in trades:
        by_year.setdefault(str(t["date"].year), []).append(t["net_bps"])
    s = {"trades": int(len(net)), "days": len(rets), "net_bps_mean": round(float(net.mean()), 3),
         "gross_bps_mean": round(float(gross.mean()), 3), "hit_rate": round(float((net > 0).mean()), 4),
         "profit_factor": round(float(wins / losses), 3) if losses > 0 else None,
         "t_stat": _num(t_stat, 2), "p_value": _num(p_val, 4),
         "sharpe": round(float(np.mean(rets) / sd * math.sqrt(TRADING_DAYS)), 3) if sd > 0 else None,
         "psr": probabilistic_sharpe(rets), "dsr": deflated_sharpe(rets, n_trials), "n_trials": n_trials,
         **interval(rets), "partial_fills": sum(t.get("weight", 1.0) < 1 for t in trades), "unreal_fills": round(sum(t.get("unreal", False) for t in trades) / len(trades), 4),
         "joint_impact_bps_mean": round(float(np.mean([t.get("joint_bps", 0.0) for t in trades])), 4), "borrow_bps_per_short": round(RENT_BPS, 3),
         "bounds": None if harsh is None else {k: earned(v) for k, v in harsh.items()}, "doubts": list(doubt),
         "total_return": round(sum(rets), 4),
         "by_year_net_bps": {y: round(float(np.mean(v)), 3) for y, v in sorted(by_year.items())},
         "long_share": round(float(np.mean([t["side"] > 0 for t in trades])), 3),
         "gap_exits": sum(t.get("late", False) for t in trades),
         "with_loss_limits": {"trades": len(kept), "net_bps_mean": round(float(np.mean([t["net_bps"] for t in kept])), 3) if kept else None,
                              "halted_on": halted, "cut_at_their_worst": sum(t.get("cut", False) for t in kept)}}
    s["verdict"] = judged(s, s["net_bps_mean"], s["profit_factor"])
    return s


def judged(s: dict, net: float, pf: float | None) -> str:
    if s["trades"] < 100 or (s.get("unreal_fills") or 0) > MAX_UNREAL:
        return "insufficient_evidence"
    if not ((s["dsr"] or 0) >= 0.95 and net > 0 and (pf or 0) > 1.1):
        return "no_edge_after_costs"
    lim = s["with_loss_limits"]
    if lim["halted_on"] is not None or not (lim["net_bps_mean"] or 0) > 0:
        return "stopped_by_loss_limits"
    if s.get("doubts"):
        return "unverified_data"
    if not s.get("bounds"):
        return "liquidity_not_bounded"
    return "candidate_for_paper_trading" if survives(s["bounds"]) else "not_robust_to_liquidity"


def walk_forward(data: pd.DataFrame, h: int, models: dict[str, dict[str, CostModel]], n_trials: int,
                 refit_months: int = 3, min_train_months: int = 6, train_every: int = 5,
                 params: dict | None = None, doubt=()) -> dict:
    """``data``: features for every symbol (see ``features``). ``models``: cost model name ->
    symbol -> CostModel. ``data`` holds for each of them ``limit_<name>`` (known at the decision,
    sets the entry) and ``cost_<name>`` (met by the trade, charged). Returns per cost model the
    model's and the baseline's summary."""
    from catboost import CatBoostRegressor
    params = {**PARAMS, **(params or {})}
    rows = data[decision_rows(data)].copy()
    no_infinite(rows, [*FEATURES, "target"])
    rows["month"] = pd.to_datetime(rows["date"]).dt.to_period("M")
    months = sorted(rows["month"].unique())
    if len(months) <= min_train_months:
        return {"verdict": "insufficient_evidence", "reason": f"{len(months)} months"}
    preds, imp = [], None
    for i in range(min_train_months, len(months), refit_months):
        test_m = months[i:i + refit_months]
        test = rows[rows["month"].isin(test_m)]
        train = purged(rows, test["date"].min())
        train = train[train["pos"] % train_every == 0]
        if train.empty:
            return {"verdict": "insufficient_evidence", "reason": "no training rows"}
        separate(train["date"].unique(), test["date"].unique(), rows["date"].unique())
        y = train["target"].clip(-300, 300)
        m = CatBoostRegressor(**params, cat_features=["symbol"])
        m.fit(train[FEATURES], y)
        preds.append(pd.Series(m.predict(test[FEATURES]), index=test.index))
        imp = dict(zip(FEATURES, m.get_feature_importance()))
    pred = pd.concat(preds)
    test_rows = rows.loc[pred.index]
    days = sorted(test_rows["date"].unique())
    out = {"h_min": h, "test_from": str(months[min_train_months]), "test_to": str(months[-1]),
           "train_rows_last": int(len(train)), "top_features": dict(sorted(imp.items(), key=lambda kv: -kv[1])[:8])}
    for name, by_sym in models.items():
        tr = test_rows.assign(cost=data.loc[test_rows.index, f"cost_{name}"], **{k: data.loc[test_rows.index, f"{k}_{name}"] for k in ("imp_in", "imp_out") if f"{k}_{name}" in data})
        limit = data.loc[test_rows.index, f"limit_{name}"]
        sig = np.where(pred > limit, 1, np.where(pred < -limit - RENT_BPS, -1, 0))
        base = np.sign(tr[f"ret_{h}" if f"ret_{h}" in tr else "ret_5"].fillna(0)).astype(int)
        judge = lambda x: summarize(simulate(tr, x, h), days, n_trials, harsher(tr, x, h), doubt)  # noqa: E731, B023
        out[name] = {"model": judge(pd.Series(sig, index=tr.index)), "baseline_last_move": judge(pd.Series(base, index=tr.index))}
    return out


def prepare(csv_dir: str, symbols: list[str], h: int, models: dict[str, dict[str, CostModel]]) -> pd.DataFrame:
    frames = []
    for sym in symbols:
        f = features(load(os.path.join(csv_dir, f"{sym}.csv"), sym), h)
        for name, by_sym in models.items():
            f[f"cost_{name}"], f[f"limit_{name}"] = cost_bps(by_sym[sym], f, h), limit_bps(by_sym[sym], f)
            f[f"imp_in_{name}"], f[f"imp_out_{name}"] = impacts(by_sym[sym], f)
        frames.append(f)
    return pd.concat(frames, ignore_index=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--symbols", default="SPY,QQQ,IWM")
    ap.add_argument("--horizons", default="5,15,30,60")
    ap.add_argument("--costs", default="calibrated,dynamic", help="comma list of calibrated, dynamic, fixed")
    ap.add_argument("--calibration")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    syms = a.symbols.split(",")
    cal = json.load(open(a.calibration, encoding="utf-8")) if a.calibration else {}
    pick = {"dynamic": lambda s: DYNAMIC, "fixed": lambda s: FIXED, "calibrated": lambda s: calibrated(cal[s])}
    models = {c: {s: pick[c](s) for s in syms} for c in a.costs.split(",")}
    n_trials = trials_total()
    res = {"data": {s: provenance(os.path.join(a.csv_dir, f"{s}.csv")) for s in syms}}
    doubt = doubts(*res["data"].values())
    for h in (int(x) for x in a.horizons.split(",")):
        res[str(h)] = walk_forward(prepare(a.csv_dir, syms, h, models), h, models, n_trials, doubt=doubt)
        for c in models if "test_from" in res[str(h)] else ():
            m, b = res[str(h)][c]["model"], res[str(h)][c]["baseline_last_move"]
            print(f"h={h:>2} {c:<10} model: trades {m['trades']:>6} net {m.get('net_bps_mean')} bps "
                  f"gross {m.get('gross_bps_mean')} hit {m.get('hit_rate')} PF {m.get('profit_factor')} "
                  f"t {m.get('t_stat')} DSR {m.get('dsr')} -> {m['verdict']} | last-move baseline net "
                  f"{b.get('net_bps_mean')} gross {b.get('gross_bps_mean')}", flush=True)
        print(f"     top features: {res[str(h)].get('top_features', res[str(h)].get('verdict'))}", flush=True)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
