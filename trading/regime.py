"""Market regimes and dynamic strategy selection on minute bars (paper research only).

The bot should not be tied to one strategy. This module asks whether choosing the strategy
family by the current market state beats any one family, out of sample.

- Regime at each decision, from bars up to its close only: volatility (30-minute realised
  volatility above or below the training median for that symbol) x direction quality
  (60-minute efficiency ratio |net move| / path length, above or below its training median):
  calm-range, calm-trend, wild-range, wild-trend.
- Families, each a rule with no fitted parameter: momentum (sign of the last 30 minutes),
  reversal (against the last 15), VWAP reversion and VWAP trend (when price is more than two
  1-minute volatilities from the session VWAP), opening-range breakout (outside the first 30
  minutes' range).
  A decision whose volatility or efficiency cannot be measured yet (the first hour) has the
  regime "unknown", a state of its own, not "calm-range".
- Selection, walk-forward by month over the previous 6 months less the last session, in each
  regime. "select_t1" (the name of the first version, which asked for t > 1 after picking the
  best): first keep the families whose mean net bps per decision is proven positive, t clustered
  by day above ``PROVEN`` = one-sided 5 % shared by the five families, then take the best mean
  of those; none proven = flat. "select_any" takes the best mean above zero without any proof: a
  comparison that can never be a candidate.
- Trades: decisions every 5 minutes 10:00-15:00, one position per symbol, held h minutes,
  costs from the SIP-calibrated NBBO model. Verdict by the project rule. The families need no
  prediction to beat a threshold, so no cost enters a decision except through past results.

Version note: the stored study (trials.json, run 50985188653, 2026-12-22, and the leverage table made
from it) was made before these rules by `git show 4d10949:trading/regime.py`. It is not a result of
this code and was not run again.

    python -m trading.regime --csv-dir data/cache --symbols SPY,QQQ,IWM --out regime.json
"""

from __future__ import annotations

import argparse
import json
import os
from statistics import NormalDist

import numpy as np
import pandas as pd

from .costs import NBBO
from .data import doubts, provenance, separate
from .ml import NOTIONAL, RENT_BPS, at, cost_bps, day_lows, day_t, features, harsher, impacts, load, purged, simulate, summarize

FAMILIES = ("momentum", "reversal", "vwap_revert", "vwap_trend", "orb")
SELECTORS = ("select_t1", "select_any")
HORIZONS = (15, 30)
LOOKBACK_MONTHS = 6
PROVEN = NormalDist().inv_cdf(1 - 0.05 / len(FAMILIES))       # 2.33


def regime_features(d: pd.DataFrame) -> pd.DataFrame:
    c = d["close"]
    step = pd.DataFrame({"ts": d["ts"], "x": (c - at(d, "close", -1)).abs()})
    path = step.rolling("60min", on="ts", min_periods=30)["x"].sum()
    d["er_60"] = (c - at(d, "close", -60)).abs() / path.where(path > 1e-9 * c)
    first30 = d["pos"] < 30
    d["or_high"] = d["high"].where(first30).groupby(d["date"]).transform("max")
    d["or_low"] = d["low"].where(first30).groupby(d["date"]).transform("min")
    return d


def signals(d: pd.DataFrame) -> dict[str, np.ndarray]:
    band = 2 * d["rv_30"].fillna(np.inf)
    far = d["vwap_dist"].abs() > band
    s = {"momentum": np.sign(d["ret_30"].fillna(0)),
         "reversal": -np.sign(d["ret_15"].fillna(0)),
         "vwap_revert": np.where(far, -np.sign(d["vwap_dist"]), 0),
         "vwap_trend": np.where(far, np.sign(d["vwap_dist"]), 0),
         "orb": np.where(d["pos"] < 30, 0, np.where(d["close"] > d["or_high"], 1,
                                                     np.where(d["close"] < d["or_low"], -1, 0)))}
    return {k: np.asarray(v, dtype=int) for k, v in s.items()}


def prepare(csv_dir: str, symbols: list[str], h: int) -> pd.DataFrame:
    frames = []
    for sym in symbols:
        f = regime_features(features(load(os.path.join(csv_dir, f"{sym}.csv"), sym), h))
        f["cost"] = cost_bps(NBBO, f, h)
        f["imp_in"], f["imp_out"] = impacts(NBBO, f)
        frames.append(f)
    d = pd.concat(frames, ignore_index=True)
    rows = d[(d["minute"] >= 30) & (d["minute"] <= 330) & (d["pos"] % 5 == 0) & d["target"].notna()].copy()
    rows["month"] = pd.to_datetime(rows["date"]).dt.to_period("M")
    return rows


def label(rows: pd.DataFrame, train: pd.DataFrame) -> pd.Series:
    rv_med = train.groupby("symbol")["rv_30"].median()
    er_med = train.groupby("symbol")["er_60"].median()
    wild = rows["rv_30"] > rows["symbol"].map(rv_med)
    trend = rows["er_60"] > rows["symbol"].map(er_med)
    known = rows["rv_30"].notna() & rows["er_60"].notna() & rows["symbol"].map(rv_med).notna() & rows["symbol"].map(er_med).notna()
    return (pd.Series(np.where(wild, "wild", "calm"), index=rows.index) + np.where(trend, "-trend", "-range")).where(known, "unknown")


def walk_forward(rows: pd.DataFrame, h: int, n_trials: int, min_train_months: int = 6, doubt=()) -> dict:
    sig = signals(rows)
    months = sorted(rows["month"].unique())
    if len(months) <= min_train_months:
        return {"verdict": "insufficient_evidence", "months": len(months)}
    per = {k: pd.Series(v, index=rows.index) for k, v in sig.items()}
    got = rows["move"] if "move" in rows else rows["target"]
    edge = {k: v * got - (v != 0) * rows["cost"] - (v < 0) * RENT_BPS for k, v in per.items()}   # per decision
    chosen = {s: pd.Series(0, index=rows.index) for s in SELECTORS}
    picks = []
    for i in range(min_train_months, len(months)):
        m = months[i]
        te = rows[rows["month"] == m]
        tr = purged(rows, te["date"].min())
        tr = tr[tr["month"] >= months[max(0, i - LOOKBACK_MONTHS)]]
        if len(tr):
            separate(tr["date"].unique(), te["date"].unique(), rows["date"].unique())
        reg_tr, reg_te = label(tr, tr), label(te, tr)
        for reg in np.unique(reg_te):
            seen = {}
            for f in FAMILIES:
                x = edge[f].loc[tr.index][(reg_tr == reg) & (per[f].loc[tr.index] != 0)]
                if len(x) >= 30:
                    seen[f] = (x.mean(), day_t(x, tr.loc[x.index, "date"])[0])     # NaN t (too few days): not proven
            top = lambda fs: max(fs, key=lambda f: seen[f][0], default=None)  # noqa: E731
            best, proven = top(seen), top([f for f in seen if seen[f][1] > PROVEN])
            idx = te.index[reg_te == reg]
            mu, t = seen.get(best, (None, None))
            picks.append({"month": str(m), "regime": reg, "family": best, "mean": None if best is None else round(float(mu), 3),
                          "t": None if best is None or not np.isfinite(t) else round(float(t), 2), "proven": proven})
            if proven:
                chosen["select_t1"].loc[idx] = per[proven].loc[idx]
            if best and mu > 0:
                chosen["select_any"].loc[idx] = per[best].loc[idx]
    test = rows[rows["month"] >= months[min_train_months]]
    days = sorted(test["date"].unique())
    out = {"h_min": h, "test_from": str(months[min_train_months]), "test_to": str(months[-1])}
    daily, low = {}, {}
    for name, s in [*((f, per[f]) for f in FAMILIES), *chosen.items()]:
        trades = simulate(test, s.loc[test.index], h)
        out[name] = summarize(trades, days, n_trials, harsher(test, s.loc[test.index], h), doubt)
        pnl = {str(d): 0.0 for d in days}
        for t in trades:
            pnl[str(t["date"])] += NOTIONAL * t["weight"] * t["net_bps"] / 1e4
        daily[name] = pnl
        low[name] = {str(d): v for d, v in day_lows(trades, days).items()}
    if out["select_any"]["verdict"] not in ("insufficient_evidence", "no_edge_after_costs", "stopped_by_loss_limits"):
        out["select_any"]["verdict"] = "selection_without_proof"
    regimes = label(test, test)                              # described with the test's own medians; decides nothing
    out["regime_share"] = {k: round(float(v), 3) for k, v in pd.Series(regimes).value_counts(normalize=True).items()}
    out["family_by_regime_net_bps"] = {
        f: {reg: round(float(edge[f].loc[test.index][(regimes == reg) & (per[f].loc[test.index] != 0)].mean()), 3)
            for reg in sorted(np.unique(regimes))} for f in FAMILIES}
    picked = pd.DataFrame(picks)
    out["picks_last_12"] = picks[-12:]
    out["pick_counts"] = picked["family"].fillna("flat").value_counts().to_dict() if len(picked) else {}
    out["daily_pnl_usd"], out["daily_low_usd"] = daily, low
    return out


def report(res: dict) -> str:
    lines = []
    for h in HORIZONS:
        r = res[str(h)]
        if "test_from" not in r:
            lines.append(f"h = {h} min: {r['verdict']}")
            continue
        lines += [f"h = {h} min, test {r['test_from']}..{r['test_to']}; regime share {r['regime_share']}",
                  f"{'config':<12} {'trades':>7} {'net bps':>8} {'gross':>7} {'hit':>6} {'PF':>6} {'DSR':>6}  verdict"]
        for name in (*FAMILIES, *SELECTORS):
            s = r[name]
            lines.append(f"{name:<12} {s['trades']:>7} {s.get('net_bps_mean', ''):>8} {s.get('gross_bps_mean', ''):>7} "
                         f"{s.get('hit_rate', ''):>6} {s.get('profit_factor', ''):>6} {round(s.get('dsr') or 0, 3):>6}  {s['verdict']}")
        lines.append("net bps per decision by regime (test months):")
        for f, by in r["family_by_regime_net_bps"].items():
            lines.append(f"  {f:<12} " + "  ".join(f"{k} {v:+.2f}" for k, v in by.items()))
        lines.append(f"families picked (month x regime): {r['pick_counts']}")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", required=True)
    ap.add_argument("--symbols", default="SPY,QQQ,IWM")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    from .research import trials_total
    n = trials_total()
    data = {s: provenance(os.path.join(a.csv_dir, f"{s}.csv")) for s in a.symbols.split(",")}
    res = {str(h): walk_forward(prepare(a.csv_dir, a.symbols.split(","), h), h, n, doubt=doubts(*data.values())) for h in HORIZONS}
    res["data"] = data
    print(report(res), flush=True)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1, default=str)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
