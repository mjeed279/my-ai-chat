"""MLForecast and tsfresh against simple statistical models, out of sample (paper research only).

Two of the adopted libraries, used for what each does best, and judged the same way as
everything else (walk-forward, costs, the project's verdict rule):

- MLForecast (Nixtla, Apache-2.0) builds time-series features fast: lags of the 5-minute
  return, rolling means and volatility, and seasonal rolling means at the same time of day
  over the last 5 sessions. LightGBM and ridge regression learn on them.
- tsfresh (MIT) summarises the last 60 one-minute returns before a decision into shape
  measures (autocorrelation, partial autocorrelation, trend, entropy, energy, crossings...);
  its FRESH test keeps only the measures related to the target in the first training block.
- Simple statistical models: AR(1) on the last 5-minute return, the last move (sign of the
  last h bars), and no trade at all (zero).

Decisions at the close of each 5-minute bar (tsfresh: every 30 minutes); the trade buys or
sells at the next bar's open and leaves h bars later, one position per symbol, only when the
predicted move beats the round trip expected at the decision (``outcomes``: the NBBO model on the minute
bars before the fill, the exit priced from the last 30 minutes; the cost really met is charged). Volume,
borrowed shares, joint impact, loss limits and the harsher runs are those of trading/ml.py. Refit every
quarter on all earlier data but the last session, the first 6 months training only. Bars, windows and
exits are placed by the clock, so a missing minute leaves a hole and never shifts the rows after it.
MLForecast counts rows, so what it gives is kept only where its rows are the clock's (``on_the_clock``),
and the mean of the same time of day over the last 5 sessions is made here (``same_time``).

Missing values reach the models as missing (trees) or as mean + flag (ridge); infinite ones stop the
study. A study without enough data says ``insufficient_evidence`` instead of failing.

Version note: the stored study (trials.json, run 51036623430, 2026-12-22) was made before these
rules by `git show cd48822:trading/forecast.py`. It is not a result of this code and was not run again.

Needs trading/requirements-forecast.txt (MLForecast requires pandas < 3, so it has its own
environment).

    python -m trading.forecast --csv-dir data/cache --symbols SPY,QQQ,IWM --out forecast.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re

import numpy as np
import pandas as pd

from .costs import NBBO
from .data import DataError, doubts, provenance, separate
from .hours import close_time
from .ml import RENT_BPS, _fees, _one_way, _shares, corr, fills, harsher, load, mean_ic, no_infinite, purged, simulate, standardised, summarize, with_fills

COST_BPS = 2 * (0.37 + 0.25) + 0.28       # a quiet bar; used only for rows that bring no cost of their own
HORIZONS = (1, 3, 6)                        # 5-minute bars: 5, 15, 30 minutes
BARS_PER_DAY = 78
TS_EVERY = 6                                # tsfresh decisions every 30 minutes
TS_WINDOW = 60                              # one-minute returns per tsfresh window
TS_PARAMS = {
    "mean": None, "standard_deviation": None, "skewness": None, "kurtosis": None, "abs_energy": None,
    "sum_values": None, "count_above_mean": None, "longest_strike_above_mean": None,
    "longest_strike_below_mean": None, "last_location_of_maximum": None, "last_location_of_minimum": None,
    "cid_ce": [{"normalize": True}], "autocorrelation": [{"lag": 1}, {"lag": 2}, {"lag": 5}],
    "partial_autocorrelation": [{"lag": 1}, {"lag": 2}],
    "agg_autocorrelation": [{"f_agg": "mean", "maxlag": 10}],
    "linear_trend": [{"attr": "slope"}, {"attr": "rvalue"}], "number_crossing_m": [{"m": 0}],
    "ratio_beyond_r_sigma": [{"r": 2}], "binned_entropy": [{"max_bins": 10}], "c3": [{"lag": 1}],
    "time_reversal_asymmetry_statistic": [{"lag": 1}],
    "energy_ratio_by_chunks": [{"num_segments": 4, "segment_focus": 3}],
    "fft_aggregated": [{"aggtype": "centroid"}],
}
LGBM = dict(n_estimators=300, learning_rate=0.03, num_leaves=15, min_child_samples=200, subsample=0.8,
            subsample_freq=1, colsample_bytree=0.8, random_state=0, verbose=-1)


def bars5(df1: pd.DataFrame) -> pd.DataFrame:
    """Five-minute session bars; ``r1`` keeps each day's one-minute returns for tsfresh."""
    if df1.empty:
        raise DataError("no bars")
    d = df1.copy()
    d["date"] = d["ts"].dt.date
    d["m"] = d["ts"].dt.hour * 60 + d["ts"].dt.minute - 570
    d["k"] = d["m"] // 5
    b = d.groupby(["date", "k"], sort=True).agg(ts=("ts", "last"), open=("open", "first"), high=("high", "max"),
                                               low=("low", "min"), close=("close", "last"),
                                               volume=("volume", "sum")).reset_index()
    b["symbol"] = df1["symbol"].iloc[0]
    g = b.groupby("date", sort=False)
    prev = g["close"].shift(1).where(g["k"].diff() == 1)       # after a hole the bar's own move, not the hole's
    b["y"] = np.where(prev.isna(), b["close"] / b["open"] - 1, b["close"] / prev - 1) * 1e4   # intraday only
    b["range"] = (b["high"] - b["low"]) / b["close"] * 1e4
    b["vol_ratio"] = b["volume"] / g["volume"].transform(lambda s: s.expanding().mean()).replace(0, np.nan)
    b["pos"] = b["k"]
    b["key"] = pd.factorize(b["date"])[0] * 1440 + b["k"]
    return b


def exits(b: pd.DataFrame, h: int) -> pd.DataFrame:
    """``ml.fills`` of one symbol's 5-minute bars."""
    return fills(b, h, b["date"].map({x: (close_time(x).hour * 60 + close_time(x).minute - 570) // 5 - 1 for x in b["date"].unique()}))


def targets(b: pd.DataFrame, h: int) -> pd.Series:
    return exits(b, h)["target"]


def outcomes(df1: pd.DataFrame, b: pd.DataFrame, h: int, model=NBBO) -> pd.DataFrame:
    """The trade decided at each 5-minute bar of one symbol: exits, fills by volume, how far the price went,
    the cost expected (``limit``) and the cost met (``cost``), each leg priced from the minute before it."""
    d = b.drop(columns=["target", "out", "late"], errors="ignore").join(exits(b, h))
    ref = d["ref"].to_numpy()
    for col, how in (("low", "min"), ("high", "max")):
        far = getattr(d.rolling(f"{5 * h}min", on="ts", min_periods=1)[col], how)().to_numpy()
        d[f"{col}_move"] = (far[ref] / d["enter"] - 1) * 1e4
    d = with_fills(d, per=5.0)
    minute = df1["ts"].dt.hour * 60 + df1["ts"].dt.minute - 570
    key = pd.factorize(df1["ts"].dt.date)[0] * 1440 + minute.to_numpy()
    m, sess, pos = df1.reset_index(drop=True), d["key"].to_numpy() // 1440, d["pos"].to_numpy()
    now, bare = (_one_way(model, m, np.arange(len(m)), q) for q in (_shares(m), np.zeros(len(m), int)))
    usual = pd.DataFrame({"ts": m["ts"], "x": now}).rolling("30min", on="ts", min_periods=1)["x"].mean().to_numpy()
    e = np.searchsorted(key, sess * 1440 + 5 * pos + 4, side="right") - 1
    x = np.searchsorted(key, sess * 1440 + 5 * d["out"].to_numpy(float).astype(int), side="left") - 1
    qty, sale = _shares(d), d["enter"] * (1 + d["target"].fillna(0) / 1e4)
    d["limit"] = now[e] + usual[e] + _fees(model, d, qty, d["close"])
    d["cost"] = now[e] + now[x] + _fees(model, d, qty, sale.fillna(d["close"]))
    d["imp_in"], d["imp_out"] = (now - bare)[e], (now - bare)[x]
    return d[OUTCOMES]


OUTCOMES = ["target", "late", "cost", "limit", "imp_in", "imp_out", "p_in", "p_out", *(c + t for t in ("", "_thin") for c in ("filled", "move", "out", "low_move", "high_move", "unreal"))]


def scheduled(day) -> int:
    """5-minute bars of that session by the exchange's hours."""
    return (close_time(day).hour * 60 + close_time(day).minute - 570) // 5


def same_time(b: pd.DataFrame, sessions: int = 5) -> pd.Series:
    """Mean return of the bar that comes next, at that place of the clock, over the last ``sessions``
    earlier sessions that have it (three at least). ``b``: one symbol."""
    by = b.pivot(index="date", columns="k", values="y")
    usual = pd.DataFrame({k: by[k].dropna().rolling(sessions, min_periods=3).mean().reindex(by.index).ffill().shift(1) for k in by})
    want = usual.stack().reindex(pd.MultiIndex.from_arrays([b["date"], b["k"] + 1]))
    return pd.Series(want.to_numpy(float), index=b.index)


def on_the_clock(b: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    """For each row-counting feature: is the oldest row it used as old as its name says? Time runs through
    the sessions one after the other, half days with the bars they have. ``b``: one symbol."""
    days = sorted(b["date"].unique())
    start = dict(zip(days, np.concatenate([[0], np.cumsum([scheduled(x) for x in days])[:-1]])))
    t = (b["date"].map(start) + b["k"]).to_numpy(float)
    out = {}
    for c in cols:
        m = re.search(r"window_size(\d+)$", c) or re.fullmatch(r"lag(\d+)", c)
        n = int(m[1]) - 1 if m else 0
        out[c] = np.concatenate([np.full(min(n, len(t)), False), t[n:] - t[:len(t) - n] == n])
    return pd.DataFrame(out, index=b.index)


def mlforecast_features(b: pd.DataFrame) -> pd.DataFrame:
    """Lag features from MLForecast on every symbol's 5-minute return series."""
    from mlforecast import MLForecast
    from mlforecast.lag_transforms import ExponentiallyWeightedMean, RollingMean, RollingStd
    from sklearn.linear_model import Ridge
    df = b.copy()
    df["unique_id"] = df["symbol"]
    df["ds"] = df.groupby("symbol").cumcount()
    df["sym_code"] = df["symbol"].astype("category").cat.codes
    fc = MLForecast(models=[Ridge()], freq=1, lags=[1, 2, 3, 6, 12],
                    lag_transforms={1: [RollingMean(window_size=6), RollingMean(window_size=12),
                                        RollingStd(window_size=12), ExponentiallyWeightedMean(alpha=0.3)]})
    cols = ["unique_id", "ds", "y", "k", "range", "vol_ratio", "sym_code"]
    out = fc.preprocess(df[cols], static_features=["sym_code"], dropna=False)
    own = ("k", "range", "vol_ratio", "sym_code")
    lagged = [c for c in out.columns if c not in ("unique_id", "ds", "y", *own)]
    # MLForecast's row t holds the features that forecast y_t, built from y up to t-1. A
    # decision at the close of bar t knows y_t too, so it uses the features of row t+1.
    out = out.sort_values(["unique_id", "ds"])
    out[lagged] = out.groupby("unique_id")[lagged].shift(-1)
    res = df.merge(out[["unique_id", "ds", *lagged]], on=["unique_id", "ds"], how="left")
    res.index = df.index
    res["same_time_5d"] = np.nan
    for _, one in df.groupby("symbol", sort=False):
        res.loc[one.index, lagged] = res.loc[one.index, lagged].where(on_the_clock(one, lagged))
        res.loc[one.index, "same_time_5d"] = same_time(one)
    res.attrs["features"] = lagged + ["same_time_5d"] + list(own)
    return res


def tsfresh_features(df1: pd.DataFrame, b: pd.DataFrame) -> pd.DataFrame:
    """tsfresh measures of the last 60 one-minute returns at every 30-minute decision."""
    from tsfresh import extract_features
    d = df1.copy()
    d["date"] = d["ts"].dt.date
    by_day = {}
    for day, v in d.groupby("date", sort=False):
        c = np.full(391, np.nan)                             # one place per minute; a hole stays a hole
        c[(v["ts"].dt.hour * 60 + v["ts"].dt.minute - 569).to_numpy()] = v["close"]
        by_day[day] = np.diff(c) / c[:-1] * 1e4
    pick = b[(b["pos"] % TS_EVERY == TS_EVERY - 1) & ((b["pos"] + 1) * 5 >= TS_WINDOW + 1)]
    long, ids = [], {}
    for i, (row, day, pos) in enumerate(zip(pick.index, pick["date"], pick["pos"])):
        end = (pos + 1) * 5
        w = by_day[day][end - TS_WINDOW:end]
        if len(w) == TS_WINDOW and np.isfinite(w).all():      # skips short (half) days and gaps
            long.append(pd.DataFrame({"id": i, "t": np.arange(TS_WINDOW), "v": w}))
            ids[i] = row
    if not long:
        return pd.DataFrame(index=b.index[:0])
    X = extract_features(pd.concat(long), column_id="id", column_sort="t", default_fc_parameters=TS_PARAMS,
                         disable_progressbar=True, n_jobs=2)
    X.index = [ids[int(i)] for i in X.index]
    X.columns = ["ts_" + c.replace("v__", "") for c in X.columns]
    return X.replace([np.inf, -np.inf], np.nan)              # undefined for this window (a flat one): missing


def _ridge(Xtr, ytr, Xte, alpha=10.0):
    from sklearn.linear_model import Ridge
    A, B, unusable = standardised(np.asarray(Xtr, float), np.asarray(Xte, float))
    if not A.shape[1]:
        return np.full(len(Xte), np.nan)                     # nothing to learn from
    return np.where(unusable, np.nan, Ridge(alpha=alpha).fit(A, ytr).predict(B))


def _lgbm(Xtr, ytr, Xte):
    from lightgbm import LGBMRegressor
    return LGBMRegressor(**LGBM).fit(Xtr, ytr).predict(Xte)


def _catboost(Xtr, ytr, Xte):
    from catboost import CatBoostRegressor
    from .ml import PARAMS
    return CatBoostRegressor(**{**PARAMS, "iterations": 200}).fit(Xtr, ytr).predict(Xte)


def walk_forward(data: pd.DataFrame, feats: list[str], h: int, models: dict, n_trials: int,
                 min_train_months: int = 6, refit_months: int = 3, subset=None, tag: str = "", doubt=()) -> dict:
    rows = data[data["target"].notna()].copy()
    if subset is not None:
        rows = rows[subset.reindex(rows.index, fill_value=False)]
    no_infinite(rows, [*feats, "target"])
    rows["month"] = pd.to_datetime(rows["date"]).dt.to_period("M")
    months = sorted(rows["month"].unique())
    if len(months) <= min_train_months:
        return {"verdict": "insufficient_evidence", "months": len(months)}
    preds = {k: [] for k in models}
    ics = {k: [] for k in models}
    for i in range(min_train_months, len(months), refit_months):
        tm = months[i:i + refit_months]
        te = rows[rows["month"].isin(tm)]
        tr = purged(rows, te["date"].min())
        if tr.empty:
            return {"verdict": "insufficient_evidence", "months": len(months)}
        separate(tr["date"].unique(), te["date"].unique(), rows["date"].unique())
        y = tr["target"].clip(-300, 300).to_numpy()
        for name, fn in models.items():
            p = fn(tr, y, te)
            preds[name].append(pd.Series(p, index=te.index))
            both = pd.DataFrame({"p": p, "y": te["target"].to_numpy()}).dropna().rank()
            ics[name].append(corr(both["p"], both["y"]))
    test = rows[rows["month"] >= months[min_train_months]]
    if "limit" not in test:
        test = test.assign(cost=COST_BPS, limit=COST_BPS)
    days = sorted(test["date"].unique())
    out = {"h_bars": h, "h_min": 5 * h, "test_from": str(months[min_train_months]), "test_to": str(months[-1]),
           "decisions": int(len(test))}
    for name in models:
        p = pd.concat(preds[name]).reindex(test.index)                 # no prediction: no trade
        if name == "last_move":
            sig = np.sign(p.fillna(0.0))
        else:
            sig = np.where(p > test["limit"], 1, np.where(p < -test["limit"] - RENT_BPS, -1, 0))
        sig = pd.Series(sig, index=test.index).astype(int)
        s = summarize(simulate(test, sig, h, step=5), days, n_trials, harsher(test, sig, h, step=5), doubt)
        s["ic"], s["ic_undefined"] = mean_ic(ics[name])
        out[tag + name] = s
    return out


def run(csv_dir: str, symbols: list[str], n_trials: int, horizons=HORIZONS, with_tsfresh=True) -> dict:
    raw = {s: load(os.path.join(csv_dir, f"{s}.csv"), s) for s in symbols}
    b = pd.concat([bars5(raw[s]) for s in symbols], ignore_index=True)
    data = mlforecast_features(b)
    feats = data.attrs["features"]
    data.index = b.index
    res = {"features_mlforecast": feats, "data": {s: provenance(os.path.join(csv_dir, f"{s}.csv")) for s in symbols}}
    doubt = doubts(*res["data"].values())
    found = lambda h: pd.concat([outcomes(raw[s], b[b["symbol"] == s], h) for s in symbols]).reindex(b.index)  # noqa: E731
    for h in horizons:
        data[OUTCOMES] = found(h)
        data[f"last_{h}"] = data.groupby(["symbol", "date"])["y"].transform(lambda s: s.rolling(h, min_periods=1).sum())
        models = {
            "mlf_lightgbm": lambda tr, y, te: _lgbm(tr[feats], y, te[feats]),
            "mlf_ridge": lambda tr, y, te: _ridge(tr[feats].to_numpy(float), y, te[feats].to_numpy(float)),
            "ar1": lambda tr, y, te: _ridge(tr[["lag1"]].to_numpy(float), y, te[["lag1"]].to_numpy(float), alpha=0.0),
            "last_move": lambda tr, y, te, h=h: te[f"last_{h}"].to_numpy(),
        }
        res[str(5 * h)] = walk_forward(data, feats, h, models, n_trials, doubt=doubt)
    if with_tsfresh:
        h = 6
        data[OUTCOMES] = found(h)
        data["last_6"] = data.groupby(["symbol", "date"])["y"].transform(lambda s: s.rolling(h, min_periods=1).sum())
        X = pd.concat([tsfresh_features(raw[s], b[b["symbol"] == s]) for s in symbols])
        if X.empty:
            res["tsfresh_30"] = {"verdict": "insufficient_evidence", "reason": "no complete 60-minute window"}
            return res
        ts_cols = list(X.columns)
        data = data.join(X)
        sub = data.index.isin(X.index)
        sub = pd.Series(sub, index=data.index)
        keep = select_on_first_block(data[sub & data["target"].notna()], ts_cols)
        if not keep:
            res["tsfresh_30"] = {"verdict": "insufficient_evidence", "reason": "nothing after the first training block, or no usable measure"}
            return res
        both = keep + [c for c in feats if c != "sym_code"]
        models = {
            "tsfresh_catboost": lambda tr, y, te: _catboost(tr[both], y, te[both]),
            "tsfresh_ridge": lambda tr, y, te: _ridge(tr[keep].to_numpy(float), y, te[keep].to_numpy(float)),
            "mlf_lightgbm": lambda tr, y, te: _lgbm(tr[feats], y, te[feats]),
            "last_move": lambda tr, y, te: te["last_6"].to_numpy(),
        }
        r = walk_forward(data, both, h, models, n_trials, subset=sub, doubt=doubt)
        r["tsfresh_selected"] = keep
        res["tsfresh_30"] = r
    return res


def select_on_first_block(rows: pd.DataFrame, cols: list[str], months: int = 6) -> list[str]:
    """FRESH relevance test (tsfresh.select_features) on the first ``months`` of data only, the
    part every walk-forward fold trains on: no test data leaks into the choice. Falls back to
    every column when none passes; [] when there is no later month to test."""
    m = pd.to_datetime(rows["date"]).dt.to_period("M")
    if m.nunique() <= months:
        return []
    from tsfresh import select_features
    first = purged(rows, rows.loc[m == sorted(m.unique())[months], "date"].min())
    X = first[cols].replace([np.inf, -np.inf], np.nan)
    X = X.loc[:, X.notna().mean() > 0.95].fillna(X.median())
    try:
        sel = select_features(X, first["target"].clip(-300, 300), ml_task="regression", n_jobs=1)
        keep = list(sel.columns)
    except Exception:
        keep = []
    return keep or list(X.columns)


def report(res: dict) -> str:
    lines = []
    for key, r in res.items():
        if not isinstance(r, dict) or "test_from" not in r:
            continue
        lines += [f"{key}: h = {r['h_min']} min, test {r['test_from']}..{r['test_to']}, {r['decisions']} decisions"
                  + (f", tsfresh kept {len(r.get('tsfresh_selected', []))}" if "tsfresh_selected" in r else ""),
                  f"  {'model':<17} {'IC':>7} {'trades':>7} {'net':>7} {'gross':>7} {'hit':>6} {'PF':>6}  verdict"]
        for name, s in r.items():
            if isinstance(s, dict) and "verdict" in s:
                lines.append(f"  {name:<17} {s['ic'] if s.get('ic') is not None else float('nan'):>+7.4f} {s['trades']:>7} {s.get('net_bps_mean', ''):>7} "
                             f"{s.get('gross_bps_mean', ''):>7} {s.get('hit_rate', ''):>6} {s.get('profit_factor', ''):>6}  {s['verdict']}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--symbols", default="SPY,QQQ,IWM")
    ap.add_argument("--no-tsfresh", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    from .research import trials_total
    res = run(a.csv_dir, a.symbols.split(","), trials_total(), with_tsfresh=not a.no_tsfresh)
    print(report(res), flush=True)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
