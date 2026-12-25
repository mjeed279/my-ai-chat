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
  exchanges' own order-by-order feeds. Nothing here pretends to see the book behind the touch: an
  order gets at most ``TAKE`` of the shares shown at the price it takes. The rest of an entry is not
  bought; the rest of an exit waits for the next quoted decision time, five minutes later. Hidden
  shares and shares that vanish before we arrive are both unknown; the study therefore runs again with
  a fifth of the size and with doubled costs, and no verdict is positive unless both still earn something.
  ``beyond_touch`` reports how many orders were larger than the size shown.
- Quote sizes are round lots of 100 shares through 2025-10-31 and shares from 2025-11-03
  (``size_unit``); rows are written in shares.
- A quote older than ``MAX_QUOTE_AGE_S`` is missing data, not a price: no decision row. A measure
  without data (no retail print, no trade in the window) is missing (NaN), not a balanced 0.

Decisions every 5 minutes, 09:45 .. 15:55 exchange time. Entry and exit are priced on the
real quote at the decision time: buy at the ask, sell at the bid (+ slippage, swept, + the
SEC and FINRA fees of that day on the sale, + one day of borrowed shares for a short), so the spread is the one measured at that moment, not a model.
The entry threshold knows the entry's spread and, for the exit, only the usual spread of that symbol
and minute in the training days; the exit's own spread is charged afterwards. An exit without a
quote waits for the next one; without any it is counted (``exits_without_quote``). The account's loss
limits see open trades at the worst quote on the way, lowered by two standard deviations of a
5-minute move, because nothing is known between two decision times.

Version note: both stored studies (trials.json, runs 50964901940 and 50986179944, 2026-12-22) were
made by the code before these rules, `git show a8bf3c6:trading/flow.py` or earlier. They are not results of
this code and were not run again.

    python -m trading.flow fetch --symbols SPY,QQQ,IWM --days 40 --out data/flow
    python -m trading.flow study --dir data/flow --out flow.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import threading
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

import numpy as np

from .alpaca_data import NY, next_token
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
MAX_QUOTE_AGE_S = 5                               # SPY, QQQ, IWM are quoted many times a second
SHARES_FROM = date(2025, 11, 3)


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
        out, token, seen = [], None, set()
        while True:
            q = {"symbols": symbol, "start": start, "end": end, "feed": "sip", "limit": 10000, "sort": "asc"}
            if token:
                q["page_token"] = token
            page = self.get(f"{DATA}/{kind}?" + urllib.parse.urlencode(q))
            out.extend((page.get(kind) or {}).get(symbol) or [])
            token = next_token(page, seen)
            if not token:
                return out


def _rfc(ns: int) -> str:
    s, frac = divmod(int(ns), 10**9)
    return datetime.fromtimestamp(s, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + f".{frac:09d}Z"


def _ns(ts: list[str]) -> np.ndarray:
    if not ts:
        return np.zeros(0, dtype="int64")
    return np.array([t[:-1] if t.endswith("Z") else t for t in ts], dtype="datetime64[ns]").astype("int64")


def size_unit(day: date) -> float:
    """Shares in one unit of a SIP quote size on that day (the source's own notice)."""
    return 1.0 if day >= SHARES_FROM else 100.0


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

def quote_arrays(rows: list[dict], unit: float = 1.0) -> dict:
    """Usable quotes in time order. ``unit``: shares per unit of size (``size_unit`` of the day)."""
    q = {"t": _ns([r["t"] for r in rows]),
         "bid": np.array([r.get("bp", 0) for r in rows], dtype=float),
         "ask": np.array([r.get("ap", 0) for r in rows], dtype=float),
         "bs": np.array([r.get("bs", 0) for r in rows], dtype=float) * unit,
         "as": np.array([r.get("as", 0) for r in rows], dtype=float) * unit}
    ok = (q["bid"] > 0) & (q["ask"] > q["bid"]) & (q["bs"] > 0) & (q["as"] > 0)   # drop locked/crossed/empty
    order = np.argsort(q["t"][ok], kind="stable")
    return {k: v[ok][order] for k, v in q.items()}


def ofi(q: dict) -> float:
    """Cont, Kukanov & Stoikov (2014): bid-side size added minus ask-side size added, from
    each change of the best quote; in units of the mean size at the touch. One quote = nothing
    changed = 0; no quote at all = unknown."""
    b, a, bs, as_ = q["bid"], q["ask"], q["bs"], q["as"]
    if len(b) == 0:
        return float("nan")
    if len(b) < 2:
        return 0.0
    e = (np.where(b[1:] >= b[:-1], bs[1:], 0) - np.where(b[1:] <= b[:-1], bs[:-1], 0)
         - np.where(a[1:] <= a[:-1], as_[1:], 0) + np.where(a[1:] >= a[:-1], as_[:-1], 0))
    depth = float(np.mean((bs + as_) / 2))
    return float(e.sum() / depth) if depth > 0 else 0.0


def lee_ready(tt: np.ndarray, tp: np.ndarray, ts: np.ndarray, q: dict) -> tuple[float, float, int]:
    """Signed-volume share of the trades by the Lee-Ready rule against the prevailing quote
    (above the mid = buyer-initiated, below = seller, at the mid = tick rule), and how often
    the tick rule alone agrees with it. Returns (imbalance, tick agreement, trades). A trade
    without a quote younger than ``MAX_QUOTE_AGE_S`` cannot be judged; none left = NaN."""
    if len(tt) == 0 or len(q["t"]) == 0:
        return float("nan"), float("nan"), 0
    i = np.searchsorted(q["t"], tt, side="right") - 1
    have = (i >= 0) & (tt - q["t"][np.maximum(i, 0)] <= MAX_QUOTE_AGE_S * 10**9)
    tt, tp, ts, i = tt[have], tp[have], ts[have], i[have]
    if len(tt) == 0:
        return float("nan"), float("nan"), 0
    mid = (q["bid"][i] + q["ask"][i]) / 2
    tick = tick_signs(tp)
    lr = np.where(tp > mid, 1.0, np.where(tp < mid, -1.0, tick))
    agree = float(np.mean(lr[tick != 0] == tick[tick != 0])) if np.any(tick != 0) else float("nan")
    vol = ts.sum()
    return (float((lr * ts).sum() / vol) if vol > 0 else float("nan")), agree, int(len(tt))


def touch(q: dict, now: int | None = None) -> dict:
    """The national best bid/offer at the end of the window and its level-1 measures; {} when the
    last usable quote is older than ``MAX_QUOTE_AGE_S`` at ``now`` (ns)."""
    if len(q["t"]) == 0 or (now is not None and now - q["t"][-1] > MAX_QUOTE_AGE_S * 10**9):
        return {}
    b, a, bs, as_ = q["bid"][-1], q["ask"][-1], q["bs"][-1], q["as"][-1]
    mid = (b + a) / 2
    micro = (b * as_ + a * bs) / (bs + as_)
    last10 = q["t"] >= q["t"][-1] - 10 * 10**9
    di = (q["bs"] - q["as"]) / (q["bs"] + q["as"])
    return {"bid": b, "ask": a, "mid": mid, "spread_bps": (a - b) / mid * 1e4,
            "depth_imb": (bs - as_) / (bs + as_), "depth_imb_10s": float(np.mean(di[last10])),
            "micro_dev_bps": (micro - mid) / mid * 1e4, "touch_size": (bs + as_) / 2, "bid_size": bs, "ask_size": as_}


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
        q = quote_arrays(client.pages("quotes", symbol, _rfc(T - WINDOW_S * 10**9), _rfc(T - 1000)), size_unit(day))
        tq = touch(q, T)
        if not tq:
            continue
        w = (tr["t"] >= T - WINDOW_S * 10**9) & (tr["t"] < T) & tr["regular"]
        lr, agree, n_lr = lee_ready(tr["t"][w], tr["p"][w], tr["s"][w], q)
        rows.append({"symbol": symbol, "date": day.isoformat(), "minute": m, "sizes": "shares", **tq,
                     "ofi_60": ofi(q), "ofi_10": ofi({k: v[q["t"] >= T - 10 * 10**9] for k, v in q.items()}),
                     "quote_rate": len(q["t"]) / WINDOW_S, "lr_imb_60": lr, "lr_tick_agree": agree,
                     "lr_trades": n_lr, **bar_flow(mt, m, tq["mid"])})
    return rows


def _share(num: np.ndarray, den: np.ndarray, lo: int, hi: int) -> float:
    d = den[max(lo, 0):hi].sum()
    return float(num[max(lo, 0):hi].sum() / d) if d > 0 else float("nan")      # nothing traded: unknown, not balanced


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
    """09:00-16:15 New York on a session day: the paper runner needs the same key's request
    budget, so research downloads stand aside."""
    t = (now or datetime.now(timezone.utc)).astimezone(NY)
    from .data import trading_days as sessions
    return (9 * 60) <= t.hour * 60 + t.minute < (16 * 60 + 15) and bool(sessions(t.date(), t.date()))


def fetch(symbols: list[str], days: list[date], out_dir: str, client: Client, log=print,
          workers: int = 3, busy=market_busy) -> int:
    """One CSV per symbol-day (derived measures only; raw prints are not kept), newest days
    first, ``workers`` symbol-days at a time under the client's shared rate limit. Stops
    taking new symbol-days while the market is open."""
    import csv
    from concurrent.futures import ThreadPoolExecutor
    from .atomic import write_json
    from .data import fingerprint
    os.makedirs(out_dir, exist_ok=True)
    todo = [(d, s) for d in sorted(days, reverse=True) for s in symbols
            if not os.path.exists(os.path.join(out_dir, f"{s}_{d.isoformat()}.csv"))]
    stopped, written, record = threading.Event(), threading.Lock(), os.path.join(out_dir, "origin.json")
    known: dict = {}
    if os.path.exists(record):
        with open(record, encoding="utf-8") as f:
            known = json.load(f)["sha256"]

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
            with written:
                known[os.path.basename(path)] = fingerprint(path)
                write_json(record, {"source": "Alpaca SIP trades and quotes, trading/flow.py", "sha256": known}, indent=1)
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
NOTIONAL = 5000.0
TAKE = 1.0                                         # of the shares shown at the price an order takes


def load_dir(path: str):
    """Every decision row. Files written before ``sizes`` existed hold the source's own unit, which
    is converted here. The size of each side stands in newer files; in older ones it follows from the
    mean of both and their imbalance."""
    import pandas as pd
    from .data import DataError
    frames = [pd.read_csv(os.path.join(path, f)) for f in sorted(os.listdir(path)) if f.endswith(".csv")]
    if not any(len(f) for f in frames):
        raise DataError(f"no decision rows in {path}")
    d = pd.concat([f for f in frames if len(f)], ignore_index=True)
    d["date"] = pd.to_datetime(d["date"]).dt.date
    if d.duplicated(["symbol", "date", "minute"]).any():
        raise DataError(f"a decision appears twice in {path}")
    raw = d["sizes"].isna() if "sizes" in d else pd.Series(True, index=d.index)
    d["touch_size"] = d["touch_size"].where(~raw, d["touch_size"] * d["date"].map(size_unit))
    tilt = d["depth_imb"].clip(-1, 1)
    for col, side in (("bid_size", 1), ("ask_size", -1)):
        old = d["touch_size"] * (1 + side * tilt)
        d[col] = d[col].where(d[col].notna(), old) if col in d else old
    return d.sort_values(["date", "minute", "symbol"]).reset_index(drop=True)


def add_targets_and_cross(d, horizons=HORIZONS):
    """Forward mid move over exactly h minutes (``move_h``: what models learn); the exit as a trade
    meets it, at the first quoted decision time from h minutes on (``exit_move_h``,
    ``exit_half_h``, ``exit_min_h``); the other symbols' recent moves and flow at the same instant."""
    import pandas as pd
    key = ["symbol", "date"]
    d = d.sort_values(key + ["minute"]).copy()
    d["half_spread_bps"] = d["spread_bps"] / 2
    d["fee_bps"] = fees_bps(d)
    day = pd.factorize(pd.MultiIndex.from_frame(d[key]))[0] * 1440
    t, minute, mid, half = day + d["minute"].to_numpy(), d["minute"].to_numpy(), d["mid"].to_numpy(float), d["half_spread_bps"].to_numpy(float)
    for h in horizons:
        i = np.searchsorted(t, t + h)
        j = np.minimum(i, len(d) - 1)
        ok = (i < len(d)) & (day[j] == day)
        move = np.where(ok, (mid[j] / mid - 1) * 1e4, np.nan)
        d[f"move_{h}"] = np.where(t[j] == t + h, move, np.nan)
        d[f"exit_move_{h}"], d[f"exit_half_{h}"] = move, np.where(ok, half[j], np.nan)
        d[f"exit_min_{h}"] = np.where(ok, minute[j], np.nan)
    for col, src in (("x_ret_1", "ret_1"), ("x_ret_5", "ret_5"), ("x_ofi_60", "ofi_60"), ("x_imb_5", "imb_5")):
        tot = d.groupby(["date", "minute"])[src].transform("sum") - d[src].fillna(0)
        others = d.groupby(["date", "minute"])[src].transform("count") - d[src].notna()
        d[col] = (tot / others.where(others > 0))
    d["dow"] = pd.to_datetime(d["date"]).dt.dayofweek
    return d.sort_values(["date", "minute", "symbol"]).reset_index(drop=True)


def fees_bps(d) -> np.ndarray:
    """SEC fee and FINRA TAF of the day on the sale of one ordinary trade, once per round trip."""
    from .costs import CostModel
    on = {x: CostModel().on(x) for x in d["date"].unique()}
    return np.array([on[x].fees(-1, q, p) / (q * p) * 1e4 for x, p in zip(d["date"], d["mid"].tolist()) for q in (max(1, int(NOTIONAL // p)),)], float)


def describe(d) -> dict:
    """What each measure says about the next 5 minutes, before any model: rank correlation
    (information coefficient) with the forward mid move, per day then averaged. ``t`` compares
    with zero, which is the wrong baseline for price levels (distance from the open, VWAP or
    POC): on a pure random walk they already score about -0.09..-0.14 (trading/ic_null.py).
    Those rows carry ``level_measure`` and must be read against that null. ``days_undefined``:
    days on which the measure or the move was constant and no correlation exists."""
    from .ic_null import LEVELS
    from .ml import corr, day_t
    out = {}
    for f in FLOW + BARS[:-1] + CROSS:
        ics, none = {}, 0
        for day, g in d[[f, "move_5"]].dropna().groupby(d["date"]):
            if len(g) > 20:
                v = corr(g[f].rank(), g["move_5"].rank()) if g[f].nunique() > 2 else float("nan")
                if np.isfinite(v):
                    ics[day] = v
                else:
                    none += 1
        if ics:
            t, _ = day_t(list(ics.values()), list(ics))
            out[f] = {"ic": round(float(np.mean(list(ics.values()))), 4), "t": round(t, 2) if np.isfinite(t) else None,
                      "days": len(ics), "days_undefined": none}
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
    from .ml import corr
    out = {}
    syms = sorted(d["symbol"].unique())
    p = d.pivot_table(index=["date", "minute"], columns="symbol", values=["ret_1", "ret_5", "move_5"])
    for a in syms:
        for b in syms:
            for lag in ("ret_1", "ret_5"):
                x, y = p[(lag, a)], p[("move_5", b)]
                ok = x.notna() & y.notna()
                if ok.sum() > 100:
                    out[f"{a}.{lag} -> {b}.move_5"] = _r4(corr(x[ok].rank(), y[ok].rank()))
    return out


def _r4(x):
    return round(float(x), 4) if np.isfinite(x) else None


def _trade(rows, sig, h, slip, take=TAKE, dear=1.0):
    """One position per symbol, held h minutes on the 5-minute grid (longer when the exit has no
    quote, or too few shares on it); long buys the ask and sells the bid. ``dear``: factor on spread and
    slippage. Returns the trades and how many had no exit quote for the rest of the day: their result
    is unknown, so they are counted, never dropped silently."""
    from .ml import RENT_BPS
    trades, lost = [], 0
    cols = ["minute", "sig", f"exit_move_{h}", "half_spread_bps", f"exit_half_{h}", f"exit_min_{h}", "mid", "bid_size", "ask_size", "fee_bps", "rv_30"]
    for (sym, day), g in rows.assign(sig=sig).groupby(["symbol", "date"], sort=True):
        busy, bell = -1, datetime(day.year, day.month, day.day, 9, 30)
        minute, signs, moves, half, exit_half, exits, mid, bid, ask, fee, rv = (g[c].to_numpy(float) for c in cols)
        for k in range(len(g)):
            s = int(signs[k])
            if s == 0 or minute[k] < busy:
                continue
            want = max(1, int(NOTIONAL // mid[k]))
            got = min(want, int(take * (ask if s > 0 else bid)[k] + 1e-9))
            if not got:
                continue                             # nothing to take: no trade
            if not np.isfinite(moves[k]):
                lost += 1
                break                                # still open: no other trade of this symbol today
            j = int(np.searchsorted(minute, exits[k]))
            left, gross, cost, last, unreal = got, 0.0, 0.0, k, False
            away = [(exits[k], moves[k], exit_half[k])] + [(minute[i], (mid[i] / mid[k] - 1) * 1e4, half[i]) for i in range(j + 1, len(g))]
            for n, (out, move, spread) in enumerate(away):
                i = min(j + n, len(g) - 1)
                q = min(left, int(take * (bid if s > 0 else ask)[i] + 1e-9))
                if n == len(away) - 1 and q < left:
                    q, unreal = left, True           # the last quote of the day: more than it showed
                left, gross, cost, last = left - q, gross + q * s * move, cost + q * spread, i
                if not left:
                    break
            gross, spreads = gross / got, half[k] + cost / got
            pay = dear * (spreads + 2 * slip) + fee[k] + RENT_BPS * (s < 0)
            path = s * (mid[k:max(last, k) + 1] / mid[k] - 1) * 1e4
            worst = float(path.min()) - 2 * (rv[k] if np.isfinite(rv[k]) else 0.0) * math.sqrt(STEP) - pay
            trades.append({"symbol": sym, "date": day, "ts": bell + timedelta(minutes=int(minute[k])), "exit_ts": bell + timedelta(minutes=int(out)), "side": s,
                           "gross_bps": gross, "net_bps": gross - pay, "worst_bps": min(0.0, gross - pay, worst), "weight": got / want, "unreal": unreal,
                           "beyond_touch": bool(want > (ask if s > 0 else bid)[k])})
            busy = out
    return trades, lost


def _summary(trades, lost, all_days, n_trials, harsh=None, doubt=()):
    from .metrics import deflated_sharpe, interval
    from .ml import EQUITY, RENT_BPS, day_t, earned, judged, limited
    if not trades:
        return {"trades": 0, "exits_without_quote": lost, "verdict": "insufficient_evidence"}
    net, gross, days, part = (np.array([t[k] for t in trades]) for k in ("net_bps", "gross_bps", "date", "weight"))
    t_stat, _ = day_t(net, days)                     # refuses a missing outcome
    kept, halted = limited(trades)
    pnl = {d: 0.0 for d in all_days}
    for x, dd in zip(net * part, days):
        pnl[dd] += NOTIONAL * x / 1e4 / EQUITY
    rets = [pnl[k] for k in sorted(pnl)]
    sd = float(np.std(rets))
    wins, losses = net[net > 0].sum(), -net[net <= 0].sum()
    s = {"trades": int(len(net)), "net_bps": round(float(net.mean()), 3), "gross_bps": round(float(gross.mean()), 3),
         "hit": round(float((gross > 0).mean()), 4),
         "pf": round(float(wins / losses), 3) if losses > 0 else None,
         "t": round(t_stat, 2) if np.isfinite(t_stat) else None,
         "sharpe": round(float(np.mean(rets) / sd * math.sqrt(252)), 2) if sd > 0 else None, **interval(rets),
         "dsr": deflated_sharpe(rets, n_trials), "exits_without_quote": lost,
         "beyond_touch": round(float(np.mean([t["beyond_touch"] for t in trades])), 4), "partial_fills": int((part < 1).sum()),
         "unreal_fills": round(sum(t["unreal"] for t in trades) / len(trades), 4), "borrow_bps_per_short": round(RENT_BPS, 3),
         "bounds": None if harsh is None else {k: earned(v) for k, v in harsh.items()}, "doubts": list(doubt),
         "with_loss_limits": {"trades": len(kept), "net_bps_mean": round(float(np.mean([t["net_bps"] for t in kept])), 3) if kept else None,
                              "halted_on": halted, "cut_at_their_worst": sum(t.get("cut", False) for t in kept)}}
    s["verdict"] = judged(s, s["net_bps"], s["pf"])
    if s["verdict"] == "candidate_for_paper_trading" and lost > 0.01 * len(trades):
        s["verdict"] = "insufficient_evidence"       # too many results nobody knows
    return s


def harsher(rows, sig, h, slip) -> dict:
    """The same decisions under every case of ``backtest.LIQUIDITY``."""
    from .backtest import LIQUIDITY
    return {name: _trade(rows, sig, h, slip, TAKE * how.get("share", 1.0), how.get("times", 1.0))[0] for name, how in LIQUIDITY.items()}


def _ridge(Xtr, ytr, Xte, lam=10.0):
    """Predictions; NaN where a test row lacks what training always had (no trade there)."""
    from .ml import standardised
    A, B, unusable = standardised(Xtr, Xte)
    mu = A.mean(axis=0)
    A, B = A - mu, B - mu
    w = np.linalg.solve(A.T @ A + lam * len(A) / 100 * np.eye(A.shape[1]), A.T @ (ytr - ytr.mean()))
    return np.where(unusable, np.nan, B @ w + ytr.mean())


def expected_exit(train, test, h):
    """Half-spread to expect at the exit: the symbol's average at that minute over the training days,
    else its average over the day; NaN (no trade) for a symbol never seen."""
    import pandas as pd
    seen = train[train[f"exit_min_{h}"].notna()]
    by = seen.groupby(["symbol", f"exit_min_{h}"])[f"exit_half_{h}"].mean()
    usual = by.reindex(pd.MultiIndex.from_arrays([test["symbol"], test["minute"] + float(h)])).to_numpy()
    return np.where(np.isnan(usual), test["symbol"].map(seen.groupby("symbol")[f"exit_half_{h}"].mean()).to_numpy(float), usual)


MODELS = ("catboost_bars", "catboost_flow", "ridge_flow", "rule_ofi", "rule_micro", "rule_imb5",
          "rule_momentum", "rule_reversal")


def walk_forward(d, h, n_trials, min_train_days=20, refit_days=5, params=None, doubt=()) -> dict:
    """Expanding window by day: refit every ``refit_days`` on every earlier day, predict the
    next ones; the last day before the test is left out. Regressors trade when |prediction| beats
    the cost expected at the decision; rules trade when their measure is in its top or bottom
    fifth over the training days. Whether an exit quote will exist is not known at the decision, so
    every decision early enough to leave before the last one of the day is judged."""
    from catboost import CatBoostRegressor
    from .hours import close_time
    from .data import separate
    from .ml import PARAMS, RENT_BPS, corr, mean_ic, no_infinite, purged
    params = {**PARAMS, "iterations": 200, **(params or {})}
    end = d["date"].map({x: min(LAST, close_time(x).hour * 60 + close_time(x).minute - 575) for x in d["date"].unique()})
    rows = d[d["minute"] + h <= end].copy()
    no_infinite(rows, [*BARS, *FLOW, *CROSS, f"move_{h}", f"exit_move_{h}", f"exit_half_{h}"])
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
        tr, te = purged(rows, test_days[0]), rows[rows["date"].isin(test_days)]
        tr = tr[tr[f"move_{h}"].notna()]
        if tr.empty:
            return {"verdict": "insufficient_evidence", "days": len(days)}
        y = tr[f"move_{h}"].clip(-200, 200)
        separate(tr["date"].unique(), test_days, days)
        cost = te["half_spread_bps"].to_numpy() + expected_exit(tr, te, h) + 2 * VERDICT_SLIP + te["fee_bps"].to_numpy()
        for name, cols in (("catboost_bars", cols_b), ("catboost_flow", cols_f)):
            m = CatBoostRegressor(**params, cat_features=["symbol"])
            m.fit(tr[cols], y)
            p = m.predict(te[cols])
            pred[name].append(np.where(p > cost, 1, np.where(p < -cost - RENT_BPS, -1, 0)))
            ics[name].append(corr(p, te[f"move_{h}"]))
        num = BARS + FLOW + CROSS
        p = _ridge(tr[num].to_numpy(float), y.to_numpy(float), te[num].to_numpy(float))
        pred["ridge_flow"].append(np.where(p > cost, 1, np.where(p < -cost - RENT_BPS, -1, 0)))
        ics["ridge_flow"].append(corr(p, te[f"move_{h}"]))
        for name, f in rules.items():
            lo, hi = np.nanquantile(tr[f], [0.2, 0.8]) if tr[f].notna().any() else (np.nan, np.nan)
            x = te[f].to_numpy(float)                # missing: neither high nor low, no trade
            s = np.where(x >= hi, 1, np.where(x <= lo, -1, 0))
            if name == "rule_reversal":
                s = -s
            pred[name].append(s)
            ics[name].append(corr(x, te[f"move_{h}"]) * (-1 if name == "rule_reversal" else 1))
    test = rows[rows["date"] >= days[min_train_days]]
    test_days = sorted(test["date"].unique())
    out = {"h_min": h, "test_days": len(test_days), "train_days_first": min_train_days}
    for name in MODELS:
        sig = np.concatenate(pred[name]).astype(int)
        ic, undefined = mean_ic(ics[name])
        res = {"ic_mean": ic, "ic_undefined": undefined}
        for slip in SLIPPAGE:
            res[f"slip_{slip}"] = _summary(*_trade(test, sig, h, slip), test_days, n_trials, harsher(test, sig, h, slip) if slip == VERDICT_SLIP else None, doubt)
        res["verdict"] = res[f"slip_{VERDICT_SLIP}"]["verdict"]
        out[name] = res
    return out


def origin(path: str) -> dict:
    """Which symbol-days the directory holds and whether ``fetch`` wrote them (it leaves ``origin.json``)."""
    from .data import DataError, fingerprint, trading_days as calendar
    files = {f: fingerprint(os.path.join(path, f)) for f in sorted(os.listdir(path)) if f.endswith(".csv")}
    try:
        with open(os.path.join(path, "origin.json"), encoding="utf-8") as f:
            known = json.load(f)["sha256"]
    except (FileNotFoundError, KeyError):
        known = {}
    changed = [f for f, h in files.items() if f in known and known[f] != h]
    if changed:
        raise DataError(f"not the files that were fetched: {changed[:5]}")
    days = {}
    for f in files:
        m = re.fullmatch(r"(.+)_(\d{4}-\d\d-\d\d)\.csv", f)
        if m:
            days.setdefault(m[1], set()).add(date.fromisoformat(m[2]))
    every = calendar(min(map(min, days.values())), max(map(max, days.values()))) if days else []
    return {"file": path, "origin": "fetched" if files and set(files) <= set(known) else "made by hand", "sessions": len(every) * len(days),
            "missing": [f"{s} {d}" for s in sorted(days) for d in every if d not in days[s]],
            "sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()}


def study(path: str, n_trials: int, horizons=HORIZONS) -> dict:
    from .data import doubts
    d, src = add_targets_and_cross(load_dir(path), horizons), origin(path)
    from .ic_null import sign_flip
    res = {"data": src, "rows": int(len(d)), "days": int(d["date"].nunique()), "symbols": sorted(d["symbol"].unique()),
           "open_distance_null": sign_flip(d),
           "information_coefficient_5m": describe(d), "liquidity": liquidity(d), "lead_lag": lead_lag(d)}
    for h in horizons:
        res[f"h{h}"] = walk_forward(d, h, n_trials, doubt=doubts(src))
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
            lines.append(f"{name:<15} {m['ic_mean'] if m['ic_mean'] is not None else float('nan'):>+7.4f} {v['trades']:>7} {v.get('gross_bps', 0):>7} "
                         + " ".join(f"{m[f'slip_{s}'].get('net_bps', 0):>6}" for s in SLIPPAGE)
                         + f" {v.get('t') or 0:>6} {v.get('sharpe') or 0:>6} {round(v.get('dsr') or 0, 3):>6}  {m['verdict']}"
                         + (f" (IC undefined in {m['ic_undefined']} folds)" if m.get("ic_undefined") else ""))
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
