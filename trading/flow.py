"""Order flow from the free SIP tape (national trades and best bid/offer), paper research only.

What the free plan really serves, and what we build from it:

- SIP trades (every print on every venue, history older than 15 minutes): signed volume by
  the tick rule, cumulative volume delta, large-print imbalance, retail imbalance (off-exchange
  sub-penny prints, Boehmer-Jones-Zhang-Zhang), trade intensity, VWAP and the volume profile.
- SIP quotes = the national best bid/offer, level 1 only: spread, the sizes at the best prices
  (bid/ask imbalance), the microprice, Cont-Kukanov-Stoikov order-flow imbalance (OFI) from the
  changes of the best quote, quote rate, and Lee-Ready aggressor classification (trade against
  the prevailing quote). The quote stream is fetched in full for the minute before each
  decision only (a day of quotes is millions of rows).
- NOT available free: depth beyond the best price (level 2 / full order book) and the
  exchanges' own order-by-order feeds. Nothing here pretends to see the book behind the touch.

Decisions every 5 minutes, 09:45 .. 15:55 exchange time. Entry and exit are priced on the
real quote at the decision time: buy at the ask, sell at the bid (+ slippage, swept, + the
SEC and FINRA fees on the sale), so the spread is the one measured at that moment, not a model.

    python -m trading.flow fetch --symbols SPY,QQQ,IWM --days 40 --out data/flow
    python -m trading.flow study --dir data/flow --out flow.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import numpy as np

from .alpaca_data import NY
from .guard import LiveTradingBlocked

DATA = "https://data.alpaca.markets/v2/stocks"
# Prints that are not a regular trade at the current market (CTA/UTP codes): bunched, cash,
# price variation, official open/close, next day, prior reference, seller, form T, sold out of
# sequence, contingent, average price, derivatively priced, reopening/closing prints, QCT,
# corrected close. Intermarket sweeps (F) and odd lots (I) stay: they are real aggression.
BAD_CONDITIONS = frozenset("BCGHMNOPQRTUVWZ45679")
SESSION_MIN = 390
FIRST, LAST, STEP = 15, 385, 5                    # decision minutes after 09:30
WINDOW_S = 60                                      # full quote stream before each decision
LARGE_DOLLARS = 500_000


# ---------------------------------------------------------------- download (read-only)

class Client:
    """Market-data GETs only, paper keys only, at most ``per_min`` requests a minute, with
    retries on rate limits and server errors."""

    def __init__(self, key_id: str, secret: str, per_min: int = 180, getter=None, sleep=_time.sleep):
        if not key_id or not key_id.startswith("PK"):
            raise LiveTradingBlocked("market data needs an Alpaca paper key (PK...)")
        self.headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
        self.gap = 60.0 / per_min
        self.last = 0.0
        self.getter = getter or self._urlopen
        self.sleep = sleep
        self.requests = 0
        self.lock = threading.Lock()

    @staticmethod
    def _urlopen(url, headers):
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
            return json.load(r)

    def get(self, url: str) -> dict:
        for attempt in range(7):
            with self.lock:                              # shared by the worker threads
                now = _time.monotonic()
                slot = max(now, self.last + self.gap)
                self.last = slot
                self.requests += 1
            if slot > now:
                self.sleep(slot - now)
            try:
                return self.getter(url, self.headers)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503, 504) or attempt == 6:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 6:
                    raise
            self.sleep(min(60.0, 2.0 ** attempt))
        raise RuntimeError("unreachable")

    def pages(self, kind: str, symbol: str, start: str, end: str) -> list[dict]:
        out, token = [], None
        while True:
            q = {"symbols": symbol, "start": start, "end": end, "feed": "sip", "limit": 10000, "sort": "asc"}
            if token:
                q["page_token"] = token
            page = self.get(f"{DATA}/{kind}?" + urllib.parse.urlencode(q))
            out.extend((page.get(kind) or {}).get(symbol) or [])
            token = page.get("next_page_token")
            if not token:
                return out


def _rfc(ns: int) -> str:
    s, frac = divmod(int(ns), 10**9)
    return datetime.fromtimestamp(s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{frac:09d}Z"


def _ns(ts: list[str]) -> np.ndarray:
    if not ts:
        return np.zeros(0, dtype="int64")
    return np.array([t[:-1] if t.endswith("Z") else t for t in ts], dtype="datetime64[ns]").astype("int64")


def session_open_ns(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 9, 30, tzinfo=NY).timestamp()) * 10**9


# ---------------------------------------------------------------- trade-side measures

def trade_arrays(rows: list[dict]) -> dict:
    t = _ns([r["t"] for r in rows])
    p = np.array([r["p"] for r in rows], dtype=float)
    s = np.array([r["s"] for r in rows], dtype=float)
    regular = np.array([not (set(r.get("c") or ()) & BAD_CONDITIONS) for r in rows], dtype=bool)
    venue_d = np.array([r.get("x") == "D" for r in rows], dtype=bool)
    order = np.argsort(t, kind="stable")
    return {k: v[order] for k, v in dict(t=t, p=p, s=s, regular=regular, d=venue_d).items()}


def tick_signs(p: np.ndarray) -> np.ndarray:
    """+1 uptick / -1 downtick against the last different price (zero ticks inherit); 0 until
    the first price change."""
    if len(p) == 0:
        return np.zeros(0)
    d = np.sign(np.diff(p, prepend=p[0]))
    idx = np.where(d != 0, np.arange(len(d)), 0)
    np.maximum.accumulate(idx, out=idx)
    return d[idx]


def retail_signs(p: np.ndarray, venue_d: np.ndarray) -> np.ndarray:
    """Off-exchange prints with a sub-penny price: retail buys just under a whole cent above,
    retail sells just above (internalisers give price improvement). 0 for everything else."""
    cents = p * 100.0
    frac = np.round(cents - np.floor(cents), 4)
    sign = np.where((frac > 0.6) & (frac < 1.0), 1.0, np.where((frac > 0.0) & (frac < 0.4), -1.0, 0.0))
    return np.where(venue_d, sign, 0.0)


def minute_table(tr: dict, open_ns: int) -> dict[str, np.ndarray]:
    """Per session minute (0..389): volume, prints, tick-signed volume, retail and large-print
    signed volume, dollar volume, last price. Regular prints only."""
    keep = tr["regular"]
    t, p, s, d = tr["t"][keep], tr["p"][keep], tr["s"][keep], tr["d"][keep]
    m = (t - open_ns) // (60 * 10**9)
    inside = (m >= 0) & (m < SESSION_MIN)
    sign = tick_signs(p)                     # over the whole day so the first minute is signed
    t, p, s, d, m, sign = t[inside], p[inside], s[inside], d[inside], m[inside].astype(int), sign[inside]
    out = {}
    out["vol"] = np.bincount(m, weights=s, minlength=SESSION_MIN)
    out["n"] = np.bincount(m, minlength=SESSION_MIN).astype(float)
    out["signed"] = np.bincount(m, weights=s * sign, minlength=SESSION_MIN)
    r = retail_signs(p, d)
    out["retail_signed"] = np.bincount(m, weights=s * r, minlength=SESSION_MIN)
    out["retail_vol"] = np.bincount(m, weights=s * (r != 0), minlength=SESSION_MIN)
    big = (s * p) >= LARGE_DOLLARS
    out["large_signed"] = np.bincount(m, weights=s * sign * big, minlength=SESSION_MIN)
    out["large_vol"] = np.bincount(m, weights=s * big, minlength=SESSION_MIN)
    out["dollars"] = np.bincount(m, weights=s * p, minlength=SESSION_MIN)
    last = np.full(SESSION_MIN, np.nan)
    if len(m):
        last[m] = p                          # later prints overwrite: last price of the minute
    out["close"] = _ffill(last)
    out["open_px"] = float(p[0]) if len(p) else float("nan")
    return out


def _ffill(a: np.ndarray) -> np.ndarray:
    idx = np.where(~np.isnan(a), np.arange(len(a)), 0)
    np.maximum.accumulate(idx, out=idx)
    return a[idx]


# ---------------------------------------------------------------- quote-side measures

def quote_arrays(rows: list[dict]) -> dict:
    q = {"t": _ns([r["t"] for r in rows]),
         "bid": np.array([r.get("bp", 0) for r in rows], dtype=float),
         "ask": np.array([r.get("ap", 0) for r in rows], dtype=float),
         "bs": np.array([r.get("bs", 0) for r in rows], dtype=float),
         "as": np.array([r.get("as", 0) for r in rows], dtype=float)}
    ok = (q["bid"] > 0) & (q["ask"] > q["bid"]) & (q["bs"] > 0) & (q["as"] > 0)   # drop locked/crossed/empty
    order = np.argsort(q["t"][ok], kind="stable")
    return {k: v[ok][order] for k, v in q.items()}


def ofi(q: dict) -> float:
    """Cont, Kukanov & Stoikov (2014): bid-side size added minus ask-side size added, from
    each change of the best quote; in units of the mean size at the touch."""
    b, a, bs, as_ = q["bid"], q["ask"], q["bs"], q["as"]
    if len(b) < 2:
        return 0.0
    e = (np.where(b[1:] >= b[:-1], bs[1:], 0) - np.where(b[1:] <= b[:-1], bs[:-1], 0)
         - np.where(a[1:] <= a[:-1], as_[1:], 0) + np.where(a[1:] >= a[:-1], as_[:-1], 0))
    depth = float(np.mean((bs + as_) / 2))
    return float(e.sum() / depth) if depth > 0 else 0.0


def lee_ready(tt: np.ndarray, tp: np.ndarray, ts: np.ndarray, q: dict) -> tuple[float, float, int]:
    """Signed-volume share of the trades by the Lee-Ready rule against the prevailing quote
    (above the mid = buyer-initiated, below = seller, at the mid = tick rule), and how often
    the tick rule alone agrees with it. Returns (imbalance, tick agreement, trades)."""
    if len(tt) == 0 or len(q["t"]) == 0:
        return 0.0, float("nan"), 0
    i = np.searchsorted(q["t"], tt, side="right") - 1
    have = i >= 0
    tt, tp, ts, i = tt[have], tp[have], ts[have], i[have]
    if len(tt) == 0:
        return 0.0, float("nan"), 0
    mid = (q["bid"][i] + q["ask"][i]) / 2
    tick = tick_signs(tp)
    lr = np.where(tp > mid, 1.0, np.where(tp < mid, -1.0, tick))
    agree = float(np.mean(lr[tick != 0] == tick[tick != 0])) if np.any(tick != 0) else float("nan")
    vol = ts.sum()
    return (float((lr * ts).sum() / vol) if vol > 0 else 0.0), agree, int(len(tt))


def touch(q: dict) -> dict:
    """The national best bid/offer at the end of the window and its level-1 measures."""
    if len(q["t"]) == 0:
        return {}
    b, a, bs, as_ = q["bid"][-1], q["ask"][-1], q["bs"][-1], q["as"][-1]
    mid = (b + a) / 2
    micro = (b * as_ + a * bs) / (bs + as_)
    last10 = q["t"] >= q["t"][-1] - 10 * 10**9
    di = (q["bs"] - q["as"]) / (q["bs"] + q["as"])
    return {"bid": b, "ask": a, "mid": mid, "spread_bps": (a - b) / mid * 1e4,
            "depth_imb": (bs - as_) / (bs + as_), "depth_imb_10s": float(np.mean(di[last10])),
            "micro_dev_bps": (micro - mid) / mid * 1e4, "touch_size": (bs + as_) / 2}


# ---------------------------------------------------------------- one symbol-day

def decision_times(open_ns: int) -> list[tuple[int, int]]:
    return [(m, open_ns + m * 60 * 10**9) for m in range(FIRST, LAST + 1, STEP)]


def symbol_day(symbol: str, day: date, client: Client) -> list[dict]:
    open_ns = session_open_ns(day)
    tr = trade_arrays(client.pages("trades", symbol, _rfc(open_ns - 15 * 60 * 10**9),
                                   _rfc(open_ns + SESSION_MIN * 60 * 10**9)))
    if not tr["regular"].any():
        return []                                    # holiday or no data
    mt = minute_table(tr, open_ns)
    last_trade_min = int((tr["t"][tr["regular"]].max() - open_ns) // (60 * 10**9))
    rows = []
    for m, T in decision_times(open_ns):
        if m > last_trade_min:                       # early close
            break
        q = quote_arrays(client.pages("quotes", symbol, _rfc(T - WINDOW_S * 10**9), _rfc(T - 1000)))
        tq = touch(q)
        if not tq:
            continue
        w = (tr["t"] >= T - WINDOW_S * 10**9) & (tr["t"] < T) & tr["regular"]
        lr, agree, n_lr = lee_ready(tr["t"][w], tr["p"][w], tr["s"][w], q)
        rows.append({"symbol": symbol, "date": day.isoformat(), "minute": m, **tq,
                     "ofi_60": ofi(q), "ofi_10": ofi({k: v[q["t"] >= T - 10 * 10**9] for k, v in q.items()}),
                     "quote_rate": len(q["t"]) / WINDOW_S, "lr_imb_60": lr, "lr_tick_agree": agree,
                     "lr_trades": n_lr, **bar_flow(mt, m, tq["mid"])})
    return rows


def _share(num: np.ndarray, den: np.ndarray, lo: int, hi: int) -> float:
    d = den[max(lo, 0):hi].sum()
    return float(num[max(lo, 0):hi].sum() / d) if d > 0 else 0.0


def bar_flow(mt: dict, m: int, mid: float) -> dict:
    """Everything known at the start of minute m from the per-minute trade table."""
    c = mt["close"]
    out = {}
    for k in (1, 5, 15, 30):
        out[f"ret_{k}"] = (c[m - 1] / c[m - 1 - k] - 1) * 1e4 if m - 1 - k >= 0 else float("nan")
    out["ret_open"] = (c[m - 1] / mt["open_px"] - 1) * 1e4
    r1 = np.diff(np.log(c[max(0, m - 31):m])) * 1e4
    out["rv_30"] = float(np.std(r1)) if len(r1) > 5 else float("nan")
    vol, n = mt["vol"], mt["n"]
    per_min = vol[:m].mean() if m else float("nan")
    out["vol_ratio_5"] = float(vol[m - 5:m].mean() / per_min) if per_min > 0 else float("nan")
    out["trade_rate_5"] = float(n[m - 5:m].mean() / n[:m].mean()) if n[:m].mean() > 0 else float("nan")
    for k in (1, 5, 15):
        out[f"imb_{k}"] = _share(mt["signed"], vol, m - k, m)
    out["cvd_day"] = _share(mt["signed"], vol, 0, m)
    out["retail_imb_30"] = _share(mt["retail_signed"], mt["retail_vol"], m - 30, m)
    out["retail_share_30"] = _share(mt["retail_vol"], vol, m - 30, m)
    out["large_imb_15"] = _share(mt["large_signed"], mt["large_vol"], m - 15, m)
    dollars = mt["dollars"][:m].sum()
    vwap = dollars / vol[:m].sum() if vol[:m].sum() > 0 else float("nan")
    out["vwap_dist"] = (mid / vwap - 1) * 1e4
    out["poc_dist"] = (mid / volume_poc(mt, m) - 1) * 1e4
    # Amihud illiquidity: |1-minute move| in bps per $1M traded, last 15 minutes
    lo = max(1, m - 15)
    absr = np.abs(np.log(c[lo:m] / c[lo - 1:m - 1])) * 1e4
    dv = mt["dollars"][lo:m] / 1e6
    out["amihud_15"] = float(np.mean(absr[dv > 0] / dv[dv > 0])) if np.any(dv > 0) else float("nan")
    return out


def volume_poc(mt: dict, m: int, bin_bps: float = 2.0) -> float:
    """Point of control: the price bin (2 bps wide) holding the most volume since the open,
    from each minute's average price."""
    vol = mt["vol"][:m]
    px = np.where(vol > 0, mt["dollars"][:m] / np.where(vol > 0, vol, 1), np.nan)
    ok = ~np.isnan(px)
    if not ok.any():
        return float("nan")
    width = mt["open_px"] * bin_bps / 1e4
    b = np.floor(px[ok] / width).astype(int)
    w = np.bincount(b - b.min(), weights=vol[ok])
    return float((np.argmax(w) + b.min() + 0.5) * width)


def trading_days(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return sorted(out)


def market_busy(now: datetime | None = None) -> bool:
    """09:00-16:15 New York on a weekday: the paper runner needs the same key's request
    budget, so research downloads stand aside."""
    t = (now or datetime.now(timezone.utc)).astimezone(NY)
    return t.weekday() < 5 and (9 * 60) <= t.hour * 60 + t.minute < (16 * 60 + 15)


def fetch(symbols: list[str], days: list[date], out_dir: str, client: Client, log=print,
          workers: int = 3, busy=market_busy) -> int:
    """One CSV per symbol-day (derived measures only; raw prints are not kept), newest days
    first, ``workers`` symbol-days at a time under the client's shared rate limit. Stops
    taking new symbol-days while the market is open."""
    import csv
    from concurrent.futures import ThreadPoolExecutor
    os.makedirs(out_dir, exist_ok=True)
    todo = [(d, s) for d in sorted(days, reverse=True) for s in symbols
            if not os.path.exists(os.path.join(out_dir, f"{s}_{d.isoformat()}.csv"))]
    stopped = threading.Event()

    def one(task):
        day, sym = task
        if stopped.is_set() or busy():
            if not stopped.is_set():
                log("market hours: research download stops so the paper session keeps its quota", flush=True)
            stopped.set()
            return 0
        t0 = _time.monotonic()
        rows = symbol_day(sym, day, client)
        if rows:
            path = os.path.join(out_dir, f"{sym}_{day.isoformat()}.csv")
            with open(path + ".tmp", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=list(rows[0]))
                w.writeheader()
                w.writerows(rows)
            os.replace(path + ".tmp", path)
        log(f"{sym} {day}: {len(rows)} decisions, {_time.monotonic() - t0:.0f}s, "
            f"{client.requests} requests so far", flush=True)
        return 1 if rows else 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return sum(ex.map(one, todo))


# ---------------------------------------------------------------- study

FLOW = ["imb_1", "imb_5", "imb_15", "cvd_day", "retail_imb_30", "retail_share_30", "large_imb_15",
        "ofi_60", "ofi_10", "depth_imb", "depth_imb_10s", "micro_dev_bps", "lr_imb_60",
        "spread_bps", "quote_rate", "trade_rate_5", "amihud_15", "poc_dist"]
BARS = ["ret_1", "ret_5", "ret_15", "ret_30", "ret_open", "rv_30", "vol_ratio_5", "vwap_dist", "minute"]
CROSS = ["x_ret_1", "x_ret_5", "x_ofi_60", "x_imb_5"]
HORIZONS = (5, 15, 30)
SLIPPAGE = (0.0, 0.1, 0.25, 0.5, 1.0)              # bps per side, on top of the quoted spread
VERDICT_SLIP = 0.25
FEE_BPS = 0.28                                     # SEC fee 27.8e-6 of the sale + FINRA TAF, once per round trip


def load_dir(path: str):
    import pandas as pd
    frames = [pd.read_csv(os.path.join(path, f)) for f in sorted(os.listdir(path)) if f.endswith(".csv")]
    d = pd.concat(frames, ignore_index=True)
    d["date"] = pd.to_datetime(d["date"]).dt.date
    return d.sort_values(["date", "minute", "symbol"]).reset_index(drop=True)


def add_targets_and_cross(d, horizons=HORIZONS):
    """Forward mid move over h minutes and the quoted half-spreads at entry and exit; the
    other symbols' recent moves and flow at the same instant."""
    import pandas as pd
    key = ["symbol", "date"]
    d = d.sort_values(key + ["minute"]).copy()
    g = d.groupby(key, sort=False)
    d["half_spread_bps"] = d["spread_bps"] / 2
    for h in horizons:
        k = h // STEP
        fut_mid = g["mid"].shift(-k)
        fut_min = g["minute"].shift(-k)
        ok = fut_min == d["minute"] + h
        d[f"move_{h}"] = np.where(ok, (fut_mid / d["mid"] - 1) * 1e4, np.nan)
        d[f"exit_half_{h}"] = np.where(ok, g["half_spread_bps"].shift(-k), np.nan)
    for col, src in (("x_ret_1", "ret_1"), ("x_ret_5", "ret_5"), ("x_ofi_60", "ofi_60"), ("x_imb_5", "imb_5")):
        tot = d.groupby(["date", "minute"])[src].transform("sum")
        cnt = d.groupby(["date", "minute"])[src].transform("count")
        d[col] = ((tot - d[src]) / (cnt - 1)).where(cnt > 1)
    d["dow"] = pd.to_datetime(d["date"]).dt.dayofweek
    return d.sort_values(["date", "minute", "symbol"]).reset_index(drop=True)


def describe(d) -> dict:
    """What each measure says about the next 5 minutes, before any model: rank correlation
    (information coefficient) with the forward mid move, per day then averaged. ``t`` compares
    with zero, which is the wrong baseline for price levels (distance from the open, VWAP or
    POC): on a pure random walk they already score about -0.09..-0.14 (trading/ic_null.py).
    Those rows carry ``level_measure`` and must be read against that null."""
    from .ic_null import LEVELS
    out = {}
    for f in FLOW + BARS[:-1] + CROSS:
        ics = []
        for _, g in d[[f, "move_5"]].dropna().groupby(d["date"]):
            if len(g) > 20 and g[f].nunique() > 2:
                ics.append(g[f].rank().corr(g["move_5"].rank()))
        if ics:
            ics = np.array(ics)
            out[f] = {"ic": round(float(ics.mean()), 4),
                      "t": round(float(ics.mean() / (ics.std(ddof=1) / math.sqrt(len(ics)))), 2) if len(ics) > 2 else None,
                      "days": len(ics)}
            if f in LEVELS:
                out[f]["level_measure"] = True
    return dict(sorted(out.items(), key=lambda kv: -abs(kv[1]["ic"])))


def liquidity(d) -> dict:
    """Spread, size at the touch and quote rate by time of day; Lee-Ready vs tick rule."""
    import pandas as pd
    b = pd.cut(d["minute"], [0, 30, 120, 270, 360, 390], labels=["open_30m", "morning", "midday", "afternoon", "close_30m"])
    by = d.groupby([d["symbol"], b], observed=True).agg(spread_bps=("spread_bps", "median"),
                                                         touch_size=("touch_size", "median"),
                                                         quote_rate=("quote_rate", "median"),
                                                         abs_move_5=("move_5", lambda s: float(s.abs().mean())))
    res = {f"{s}|{t}": {k: round(float(v), 3) for k, v in row.items()} for (s, t), row in by.iterrows()}
    res["tick_rule_agrees_with_lee_ready"] = round(float(d["lr_tick_agree"].mean()), 4)
    return res


def lead_lag(d) -> dict:
    """Does one symbol's last minute (or last 5 minutes) predict another's next 5 minutes?"""
    out = {}
    syms = sorted(d["symbol"].unique())
    p = d.pivot_table(index=["date", "minute"], columns="symbol", values=["ret_1", "ret_5", "move_5"])
    for a in syms:
        for b in syms:
            for lag in ("ret_1", "ret_5"):
                x, y = p[(lag, a)], p[("move_5", b)]
                ok = x.notna() & y.notna()
                if ok.sum() > 100:
                    out[f"{a}.{lag} -> {b}.move_5"] = round(float(x[ok].rank().corr(y[ok].rank())), 4)
    return out


def _trade(rows, sig, h, slip):
    """One position per symbol, held h minutes on the 5-minute grid; long buys the ask and
    sells the bid h minutes later. Returns per-trade net bps and the day of each trade."""
    net, gross, days = [], [], []
    for (sym, day), g in rows.assign(sig=sig).groupby(["symbol", "date"], sort=True):
        busy = -1
        for m, s, mv, e0, e1 in zip(g["minute"], g["sig"], g[f"move_{h}"], g["half_spread_bps"], g[f"exit_half_{h}"]):
            if s == 0 or m < busy or not np.isfinite(mv):
                continue
            gross.append(s * mv)
            net.append(s * mv - e0 - e1 - 2 * slip - FEE_BPS)
            days.append(day)
            busy = m + h
    return np.array(net), np.array(gross), days


def _summary(net, gross, days, all_days, n_trials):
    from .metrics import deflated_sharpe
    if len(net) == 0:
        return {"trades": 0, "verdict": "insufficient_evidence"}
    pnl = {d: 0.0 for d in all_days}
    for x, dd in zip(net, days):
        pnl[dd] += 5000 * x / 1e4 / 20000
    rets = [pnl[k] for k in sorted(pnl)]
    sd = float(np.std(rets))
    wins, losses = net[net > 0].sum(), -net[net <= 0].sum()
    s = {"trades": int(len(net)), "net_bps": round(float(net.mean()), 3), "gross_bps": round(float(gross.mean()), 3),
         "hit": round(float((gross > 0).mean()), 4),
         "pf": round(float(wins / losses), 3) if losses > 0 else None,
         "t": round(float(net.mean() / (net.std(ddof=1) / math.sqrt(len(net)))), 2) if len(net) > 2 else None,
         "sharpe": round(float(np.mean(rets) / sd * math.sqrt(252)), 2) if sd > 0 else None,
         "dsr": deflated_sharpe(rets, n_trials)}
    ok = s["trades"] >= 100 and (s["dsr"] or 0) >= 0.95 and s["net_bps"] > 0 and (s["pf"] or 0) > 1.1
    s["verdict"] = "candidate_for_paper_trading" if ok else (
        "insufficient_evidence" if s["trades"] < 100 else "no_edge_after_costs")
    return s


def _ridge(Xtr, ytr, Xte, lam=10.0):
    mu, sd = np.nanmean(Xtr, 0), np.nanstd(Xtr, 0)
    sd[sd == 0] = 1
    A = np.nan_to_num((Xtr - mu) / sd)
    B = np.nan_to_num((Xte - mu) / sd)
    w = np.linalg.solve(A.T @ A + lam * len(A) / 100 * np.eye(A.shape[1]), A.T @ (ytr - ytr.mean()))
    return B @ w + ytr.mean()


MODELS = ("catboost_bars", "catboost_flow", "ridge_flow", "rule_ofi", "rule_micro", "rule_imb5",
          "rule_momentum", "rule_reversal")


def walk_forward(d, h, n_trials, min_train_days=20, refit_days=5, params=None) -> dict:
    """Expanding window by day: refit every ``refit_days`` on every earlier day, predict the
    next ones. Regressors trade when |prediction| beats that trade's quoted cost; rules trade
    when their measure is in its top or bottom fifth over the training days."""
    from catboost import CatBoostRegressor
    from .ml import PARAMS
    params = {**PARAMS, "iterations": 200, **(params or {})}
    rows = d[d[f"move_{h}"].notna()].copy()
    days = sorted(rows["date"].unique())
    if len(days) <= min_train_days:
        return {"verdict": "insufficient_evidence", "days": len(days)}
    cols_b = BARS + ["dow", "symbol"]
    cols_f = BARS + FLOW + CROSS + ["dow", "symbol"]
    rules = {"rule_ofi": "ofi_60", "rule_micro": "micro_dev_bps", "rule_imb5": "imb_5",
             "rule_momentum": "ret_15", "rule_reversal": "ret_15"}
    pred = {k: [] for k in MODELS}
    ics = {k: [] for k in MODELS}
    for i in range(min_train_days, len(days), refit_days):
        test_days = days[i:i + refit_days]
        tr, te = rows[rows["date"] < test_days[0]], rows[rows["date"].isin(test_days)]
        y = tr[f"move_{h}"].clip(-200, 200)
        cost = te["half_spread_bps"] + te[f"exit_half_{h}"] + 2 * VERDICT_SLIP + FEE_BPS
        for name, cols in (("catboost_bars", cols_b), ("catboost_flow", cols_f)):
            m = CatBoostRegressor(**params, cat_features=["symbol"])
            m.fit(tr[cols], y)
            p = m.predict(te[cols])
            pred[name].append(np.where(p > cost, 1, np.where(p < -cost, -1, 0)))
            ics[name].append(np.corrcoef(p, te[f"move_{h}"])[0, 1])
        num = BARS + FLOW + CROSS
        p = _ridge(tr[num].to_numpy(float), y.to_numpy(float), te[num].to_numpy(float))
        pred["ridge_flow"].append(np.where(p > cost, 1, np.where(p < -cost, -1, 0)))
        ics["ridge_flow"].append(np.corrcoef(p, te[f"move_{h}"])[0, 1])
        for name, f in rules.items():
            lo, hi = np.nanquantile(tr[f], [0.2, 0.8])
            x = te[f].to_numpy(float)
            s = np.where(x >= hi, 1, np.where(x <= lo, -1, 0))
            if name == "rule_reversal":
                s = -s
            pred[name].append(s)
            ics[name].append(float(np.corrcoef(np.nan_to_num(x), te[f"move_{h}"])[0, 1]) * (-1 if name == "rule_reversal" else 1))
    test = rows[rows["date"] >= days[min_train_days]]
    test_days = sorted(test["date"].unique())
    out = {"h_min": h, "test_days": len(test_days), "train_days_first": min_train_days}
    for name in MODELS:
        sig = np.concatenate(pred[name]).astype(int)
        res = {"ic_mean": round(float(np.nanmean(ics[name])), 4)}
        for slip in SLIPPAGE:
            net, gross, dd = _trade(test, sig, h, slip)
            res[f"slip_{slip}"] = _summary(net, gross, dd, test_days, n_trials)
        res["verdict"] = res[f"slip_{VERDICT_SLIP}"]["verdict"]
        out[name] = res
    return out


def study(path: str, n_trials: int, horizons=HORIZONS) -> dict:
    d = add_targets_and_cross(load_dir(path), horizons)
    from .ic_null import sign_flip
    res = {"rows": int(len(d)), "days": int(d["date"].nunique()), "symbols": sorted(d["symbol"].unique()),
           "open_distance_null": sign_flip(d),
           "information_coefficient_5m": describe(d), "liquidity": liquidity(d), "lead_lag": lead_lag(d)}
    for h in horizons:
        res[f"h{h}"] = walk_forward(d, h, n_trials)
    return res


def report(res: dict) -> str:
    lines = [f"{res['rows']} decisions, {res['days']} days, {', '.join(res['symbols'])}", "",
             "information coefficient with the next 5 minutes (rank corr per day, mean, t):"]
    for f, v in list(res["information_coefficient_5m"].items())[:14]:
        lines.append(f"  {f:<16} {v['ic']:+.4f}  t {v['t']}" + ("  (level: t vs 0 is not valid)" if v.get("level_measure") else ""))
    if res.get("open_distance_null"):
        lines.append(f"distance from the open against its sign-flip null: {res['open_distance_null']}")
    lines.append(f"tick rule agrees with Lee-Ready: {res['liquidity']['tick_rule_agrees_with_lee_ready']}")
    for h in HORIZONS:
        r = res.get(f"h{h}", {})
        if "h_min" not in r:
            continue
        lines += ["", f"h = {h} min, {r['test_days']} test days; net bps per trade by slippage per side "
                  f"(verdict at {VERDICT_SLIP}):",
                  f"{'model':<15} {'IC':>7} {'trades':>7} {'gross':>7} " + " ".join(f"{s:>6}" for s in SLIPPAGE)
                  + f" {'t':>6} {'sharpe':>6} {'DSR':>6}  verdict"]
        for name in MODELS:
            m = r[name]
            v = m[f"slip_{VERDICT_SLIP}"]
            lines.append(f"{name:<15} {m['ic_mean']:>+7.4f} {v['trades']:>7} {v.get('gross_bps', 0):>7} "
                         + " ".join(f"{m[f'slip_{s}'].get('net_bps', 0):>6}" for s in SLIPPAGE)
                         + f" {v.get('t') or 0:>6} {v.get('sharpe') or 0:>6} {round(v.get('dsr') or 0, 3):>6}  {m['verdict']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--symbols", default="SPY,QQQ,IWM")
    f.add_argument("--days", type=int, default=40)
    f.add_argument("--end", help="last day (default yesterday)")
    f.add_argument("--out", default="data/flow")
    s = sub.add_parser("study")
    s.add_argument("--dir", default="data/flow")
    s.add_argument("--out")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
        now = datetime.now(NY)                      # today counts once its session has closed
        end = date.fromisoformat(a.end) if a.end else (now.date() if now.hour * 60 + now.minute >= 16 * 60 + 30
                                                        else now.date() - timedelta(days=1))
        client = Client(key, secret)
        n = fetch(a.symbols.split(","), trading_days(end, a.days), a.out, client)
        print(f"{n} symbol-days written, {client.requests} requests")
        return 0
    from .research import trials_total
    res = study(a.dir, trials_total())
    print(report(res))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
