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
- Trading: one position per symbol at a time, $5,000, held exactly h minutes, long when
  the prediction exceeds that trade's estimated round-trip cost, short when below minus it.
- Verdict: the project's rule (100+ trades, deflated Sharpe >= 0.95 over every trial in
  trading/trials.json, mean > 0, profit factor > 1.1). Compared with the simplest
  predictor (the sign of the last h minutes) traded the same way.

    python -m trading.ml --csv-dir data/cache --symbols SPY,QQQ,IWM --horizons 5,15,30,60 \\
        --costs calibrated --calibration sip-calibration.json --out ml.json
"""

from __future__ import annotations

import argparse
import json
import math
import os

import numpy as np
import pandas as pd

from .costs import DYNAMIC, CostModel
from .horizon import FIXED, calibrated
from .hours import close_time
from .metrics import TRADING_DAYS, deflated_sharpe, probabilistic_sharpe
from .research import trials_total

PARAMS = dict(iterations=300, depth=6, learning_rate=0.05, loss_function="RMSE", random_seed=0,
              verbose=False, allow_writing_files=False)
NOTIONAL, EQUITY = 5000.0, 20000.0
FIRST_DECISION, LAST_DECISION = 15, 330          # minutes after 09:30: 09:45 .. 15:00
FEATURES = ["ret_1", "ret_5", "ret_15", "ret_30", "ret_60", "ret_open", "gap", "prev_day", "range_5",
            "range_15", "rv_30", "vol_ratio", "vwap_dist", "minute", "dow", "noise_ratio", "symbol"]


def load(path: str, symbol: str) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["timestamp"])
    df = df.rename(columns={"timestamp": "ts"}).sort_values("ts").reset_index(drop=True)
    df["symbol"] = symbol
    df = df[df["ts"].dt.time < df["ts"].dt.date.map(close_time)].reset_index(drop=True)      # no prints after a half day's close
    return df[["ts", "open", "high", "low", "close", "volume", "symbol"]]


def features(df: pd.DataFrame, h: int) -> pd.DataFrame:
    """One row per bar: features known at its close, the forward target and the bar index
    in its session. ``df`` is one symbol, time-ordered, exchange-local timestamps."""
    d = df.copy()
    d["date"] = d["ts"].dt.date
    d["minute"] = (d["ts"].dt.hour * 60 + d["ts"].dt.minute) - (9 * 60 + 30)
    g = d.groupby("date", sort=False)
    c, o = d["close"], d["open"]
    for k in (1, 5, 15, 30, 60):
        d[f"ret_{k}"] = (c / g["close"].shift(k) - 1) * 1e4
    first_open = g["open"].transform("first")
    d["ret_open"] = (c / first_open - 1) * 1e4
    sess = g.agg(o=("open", "first"), c=("close", "last"))
    prev_close = sess["c"].shift(1)
    prev_ret = (sess["c"] / sess["o"] - 1) * 1e4
    d["gap"] = d["date"].map((sess["o"] / prev_close - 1) * 1e4)
    d["prev_day"] = d["date"].map(prev_ret.shift(1))
    for k in (5, 15):
        hi = g["high"].transform(lambda s: s.rolling(k, min_periods=1).max())
        lo = g["low"].transform(lambda s: s.rolling(k, min_periods=1).min())
        d[f"range_{k}"] = (hi - lo) / c * 1e4
    d["rv_30"] = g["ret_1"].transform(lambda s: s.rolling(30, min_periods=10).std())
    d["vol_ratio"] = d["volume"] / g["volume"].transform(lambda s: s.rolling(30, min_periods=5).mean())
    tp = (d["high"] + d["low"] + d["close"]) / 3
    pv = (tp * d["volume"]).groupby(d["date"], sort=False).cumsum()
    vv = d["volume"].groupby(d["date"], sort=False).cumsum()
    d["vwap_dist"] = (c / (pv / vv.replace(0, np.nan)) - 1) * 1e4
    d["dow"] = d["ts"].dt.dayofweek
    # |move since open| over its mean at this minute in the 14 previous sessions
    piv = d.pivot_table(index="date", columns="minute", values="ret_open", aggfunc="last").abs()
    usual = piv.rolling(14, min_periods=10).mean().shift(1)
    key = pd.MultiIndex.from_arrays([d["date"], d["minute"]])
    usual_s = usual.stack()
    d["noise_ratio"] = d["ret_open"].abs().values / usual_s.reindex(key).values
    # target: open of t+1 -> open of t+1+h, same session
    nxt = g["open"].shift(-1)
    out = g["open"].shift(-(1 + h))
    d["target"] = (out / nxt - 1) * 1e4
    d["pos"] = g.cumcount()
    return d


def cost_bps(model: CostModel, d: pd.DataFrame, h: int) -> pd.Series:
    """Round trip per row, as CostModel prices it: entry from bar t, exit from bar t+h
    (the bar before each fill), $5,000 of shares, plus sell-side fees."""
    g = d.groupby("date", sort=False)

    def one_way(high, low, close, vol, qty):
        rng = ((high - low) / close * 1e4).clip(lower=0)
        half = np.maximum(model.half_spread_bps, model.spread_range_frac * rng)
        impact = model.impact_coef * rng * np.sqrt(qty / (vol * model.volume_scale).where(vol > 0))
        slip = model.slippage_bps + impact.fillna(0.0)
        return np.minimum(half + slip, max(model.max_cost_bps, model.half_spread_bps + model.slippage_bps))

    entry_px = g["open"].shift(-1)
    qty = np.maximum(1, np.floor(NOTIONAL / entry_px))
    entry = one_way(d["high"], d["low"], d["close"], d["volume"], qty)
    xb = {k: g[k].shift(-h) for k in ("high", "low", "close", "volume")}
    exit_ = one_way(xb["high"], xb["low"], xb["close"], xb["volume"], qty)
    exit_px = g["open"].shift(-(1 + h))
    fees = (model.sec_fee_rate * qty * exit_px + np.minimum(model.taf_per_share * qty, model.taf_max)) / (qty * exit_px) * 1e4
    return entry + exit_ + fees


def decision_rows(d: pd.DataFrame) -> pd.Series:
    return (d["minute"] >= FIRST_DECISION) & (d["minute"] <= LAST_DECISION) & d["target"].notna()


def simulate(rows: pd.DataFrame, signal: pd.Series, h: int) -> list[dict]:
    """One position per symbol at a time, held exactly h minutes. ``signal`` is +1, -1 or 0."""
    trades = []
    for (sym, day), grp in rows.assign(sig=signal).groupby(["symbol", "date"], sort=True):
        busy = -1
        for pos, sig, tgt, cst, ts in zip(grp["pos"], grp["sig"], grp["target"], grp["cost"], grp["ts"]):
            if sig == 0 or pos < busy:
                continue
            trades.append({"symbol": sym, "date": day, "ts": ts, "side": int(sig),
                           "gross_bps": float(sig * tgt), "net_bps": float(sig * tgt - cst)})
            busy = pos + 1 + h                   # in at t+1, out at t+1+h
    return trades


def summarize(trades: list[dict], days: list, n_trials: int) -> dict:
    if not trades:
        return {"trades": 0, "verdict": "insufficient_evidence"}
    net = np.array([t["net_bps"] for t in trades])
    gross = np.array([t["gross_bps"] for t in trades])
    pnl_day = {d: 0.0 for d in days}
    for t in trades:
        pnl_day[t["date"]] = pnl_day.get(t["date"], 0.0) + NOTIONAL * t["net_bps"] / 1e4
    rets = [pnl_day[d] / EQUITY for d in sorted(pnl_day)]
    sd = float(np.std(rets))
    wins, losses = net[net > 0].sum(), -net[net <= 0].sum()
    from scipy import stats
    t_stat, p_val = stats.ttest_1samp(net, 0.0) if len(net) > 2 else (float("nan"), float("nan"))
    by_year = {}
    for t in trades:
        by_year.setdefault(str(t["date"].year), []).append(t["net_bps"])
    s = {"trades": int(len(net)), "days": len(rets), "net_bps_mean": round(float(net.mean()), 3),
         "gross_bps_mean": round(float(gross.mean()), 3), "hit_rate": round(float((net > 0).mean()), 4),
         "profit_factor": round(float(wins / losses), 3) if losses > 0 else None,
         "t_stat": round(float(t_stat), 2), "p_value": round(float(p_val), 4),
         "sharpe": round(float(np.mean(rets) / sd * math.sqrt(TRADING_DAYS)), 3) if sd > 0 else None,
         "psr": probabilistic_sharpe(rets), "dsr": deflated_sharpe(rets, n_trials), "n_trials": n_trials,
         "total_return": round(sum(rets), 4),
         "by_year_net_bps": {y: round(float(np.mean(v)), 3) for y, v in sorted(by_year.items())},
         "long_share": round(float(np.mean([t["side"] > 0 for t in trades])), 3)}
    ok = s["trades"] >= 100 and (s["dsr"] or 0) >= 0.95 and s["net_bps_mean"] > 0 and (s["profit_factor"] or 0) > 1.1
    s["verdict"] = "candidate_for_paper_trading" if ok else ("insufficient_evidence" if s["trades"] < 100
                                                              else "no_edge_after_costs")
    return s


def walk_forward(data: pd.DataFrame, h: int, models: dict[str, dict[str, CostModel]], n_trials: int,
                 refit_months: int = 3, min_train_months: int = 6, train_every: int = 5,
                 params: dict | None = None) -> dict:
    """``data``: features for every symbol (see ``features``). ``models``: cost model name ->
    symbol -> CostModel. Returns per cost model the model's and the baseline's summary."""
    from catboost import CatBoostRegressor
    params = {**PARAMS, **(params or {})}
    rows = data[decision_rows(data)].copy()
    rows["month"] = pd.to_datetime(rows["date"]).dt.to_period("M")
    months = sorted(rows["month"].unique())
    if len(months) <= min_train_months:
        return {"verdict": "insufficient_evidence", "reason": f"{len(months)} months"}
    preds, imp = [], None
    for i in range(min_train_months, len(months), refit_months):
        test_m = months[i:i + refit_months]
        train = rows[(rows["month"] < test_m[0]) & (rows["pos"] % train_every == 0)]
        test = rows[rows["month"].isin(test_m)]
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
        tr = test_rows.assign(cost=data.loc[test_rows.index, f"cost_{name}"])
        sig = np.where(pred > tr["cost"], 1, np.where(pred < -tr["cost"], -1, 0))
        base = np.sign(tr[f"ret_{h}" if f"ret_{h}" in tr else "ret_5"].fillna(0)).astype(int)
        out[name] = {"model": summarize(simulate(tr, pd.Series(sig, index=tr.index), h), days, n_trials),
                     "baseline_last_move": summarize(simulate(tr, pd.Series(base, index=tr.index), h), days, n_trials)}
    return out


def prepare(csv_dir: str, symbols: list[str], h: int, models: dict[str, dict[str, CostModel]]) -> pd.DataFrame:
    frames = []
    for sym in symbols:
        f = features(load(os.path.join(csv_dir, f"{sym}.csv"), sym), h)
        for name, by_sym in models.items():
            f[f"cost_{name}"] = cost_bps(by_sym[sym], f, h)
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
    res = {}
    for h in (int(x) for x in a.horizons.split(",")):
        res[str(h)] = walk_forward(prepare(a.csv_dir, syms, h, models), h, models, n_trials)
        for c in models:
            m, b = res[str(h)][c]["model"], res[str(h)][c]["baseline_last_move"]
            print(f"h={h:>2} {c:<10} model: trades {m['trades']:>6} net {m.get('net_bps_mean')} bps "
                  f"gross {m.get('gross_bps_mean')} hit {m.get('hit_rate')} PF {m.get('profit_factor')} "
                  f"t {m.get('t_stat')} DSR {m.get('dsr')} -> {m['verdict']} | last-move baseline net "
                  f"{b.get('net_bps_mean')} gross {b.get('gross_bps_mean')}", flush=True)
        print(f"     top features: {res[str(h)]['top_features']}", flush=True)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
