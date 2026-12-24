"""Paper fill audit: what each paper order was expected to cost, and what it got. Read-only.

For every filled order of the paper runner (client ids with its prefix, and the stop legs
of its entries) on one day:

- vs_mid_bps: fill against the national best bid/offer midpoint at submission (SIP quote
  stream, last quote before ``submitted_at``): the effective half-spread plus slippage. The
  NBBO cost model assumes 0.37 + 0.25 = 0.62 bps per side.
- vs_touch_bps: against the side we cross (ask for a buy, bid for a sell): slippage beyond
  the quote. Negative = price improvement.
- vs_bar_open_bps: against the open of the minute bar the order was sent in, the fill the
  backtester assumes.
- vs_stop_bps for stops: against the stop price.
- latency_s: submitted to filled.

A bracket's target is a resting order like a stop: it is listed apart and never counted as one. An
order whose side, quantity or price cannot be read stops the audit; it is never guessed.

Positive bps = worse for us. Alpaca paper fills are simulated: they reflect the quote, not
queue position or our own impact, so these numbers bound real slippage from below. The
broker client here refuses anything but GET.

    python -m trading.fills --date 2026-12-22 --out fills.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from datetime import date, datetime, timedelta, timezone

import urllib.parse

from . import public
from .alpaca_data import NY, _get, fetch_bars

MODEL_PER_SIDE_BPS = 0.37 + 0.25
SIDE = {"buy": 1, "sell": -1, "sell_short": -1}
RESTING = ("stop", "target")             # sent long before they fill: no latency, no bar open, and the quote at the fill


def read_only(http):
    def call(method, url, headers, body=None):
        if method != "GET":
            raise PermissionError(f"fill audit is read-only: refused {method} {url}")
        return http(method, url, headers, body)
    return call


def quiet(main):
    """A command whose failure prints, on GitHub, its kind and place only: the text of an error may carry account data."""
    try:
        return main()
    except Exception as e:
        if not public.on_github():
            raise
        at = e.__traceback__
        while at.tb_next:
            at = at.tb_next
        print(f"failed: {type(e).__name__} at {os.path.basename(at.tb_frame.f_code.co_filename)}:{at.tb_lineno}", file=sys.stderr)
        return 1


def number(x, what: str, zero: bool = False) -> float:
    """A positive finite number (or ``zero``), or an error that does not repeat the value."""
    try:
        v = float(x) if not isinstance(x, bool) else math.nan
    except (TypeError, ValueError):
        v = math.nan
    if not math.isfinite(v) or v < 0 or (v == 0 and not zero):
        raise ValueError(f"an order whose {what} is not a positive number")
    return v


def _ts(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.replace("Z", "+00:00")
    if "." in s:                                   # nanoseconds -> microseconds
        head, frac = s.split(".", 1)
        tz = frac[frac.find("+"):] if "+" in frac else ""
        s = f"{head}.{frac[:len(frac) - len(tz)][:6]}{tz}"
    return datetime.fromisoformat(s)


def flatten(orders: list[dict], prefix: str) -> list[dict]:
    out = []
    for o in orders:
        ours = (o.get("client_order_id") or "").startswith(prefix)
        if ours:
            out.append(o)
        for leg in o.get("legs") or []:
            if ours:
                out.append({**leg, "_parent": o.get("client_order_id")})
    return out


def kind(o: dict, prefix: str) -> str:
    cid = o.get("client_order_id") or ""
    if o.get("type") in ("stop", "stop_limit", "trailing_stop"):
        return "stop"
    for tag, name in (("-e-", "entry"), ("-x-", "exit"), ("-s-", "stop")):
        if cid.startswith(prefix + tag):
            return name
    return "target" if o.get("_parent") and o.get("type") == "limit" else "other"


def audit(orders: list[dict], prefix: str, quote_at, bar_open_at) -> list[dict]:
    """``quote_at(symbol, datetime) -> (bid, ask) | None`` and ``bar_open_at(symbol, datetime)
    -> float | None`` supply market data."""
    rows = []
    for o in flatten(orders, prefix):
        qty = number(o.get("filled_qty") or 0, "filled quantity", zero=True)              # a cancelled order may have filled in part
        if not qty:
            continue
        px = number(o.get("filled_avg_price"), "fill price")
        if o.get("side") not in SIDE:
            raise ValueError("an order whose side is unknown")
        if o.get("qty") is not None and qty > number(o["qty"], "quantity") + 1e-6:
            raise ValueError("an order that filled more than its size")
        side = SIDE[o["side"]]
        sub, fil = _ts(o.get("submitted_at")), _ts(o.get("filled_at"))       # none on a part: no other time says when it filled
        k = kind(o, prefix)
        ref_t = fil if k in RESTING else sub             # a stop is sent long before it triggers
        r = {"client_order_id": o.get("client_order_id"), "kind": k, "side": o["side"], "qty": qty,
             "price": px, "submitted_at": o.get("submitted_at"), "filled_at": o.get("filled_at"),
             "latency_s": round((fil - sub).total_seconds(), 3) if sub and fil and k not in RESTING else None}
        q = quote_at(o["symbol"], ref_t) if ref_t else None
        if q:
            bid, ask = (number(x, "quote") for x in q)
            mid = (bid + ask) / 2
            r["quote_bid"], r["quote_ask"] = bid, ask
            r["vs_mid_bps"] = round(side * (px / mid - 1) * 1e4, 3)
            r["vs_touch_bps"] = round(side * (px / (ask if side > 0 else bid) - 1) * 1e4, 3)
        op = bar_open_at(o["symbol"], sub) if sub and k not in RESTING else None
        if op:
            r["bar_open"] = number(op, "bar open")
            r["vs_bar_open_bps"] = round(side * (px / op - 1) * 1e4, 3)
        r.update(decompose(r, side))
        if k == "stop" and o.get("stop_price"):
            r["vs_stop_bps"] = round(side * (px / number(o["stop_price"], "stop price") - 1) * 1e4, 3)
        rows.append(r)
    return rows


def decompose(r: dict, side: int) -> dict:
    """Split a runner-sent fill against the bar open into parts that add up (to first order):
    timing (bar open -> mid at submission), quoted half-spread (mid -> touch), slippage
    (touch -> fill). Timing and half-spread come from market data alone, not from the paper
    fill. A paper fill better than the touch is NOT a real advantage: slippage counts it as 0
    and flags it."""
    out = {}
    if r.get("quote_bid") is None or r["kind"] in RESTING:
        return out
    bid, ask = r["quote_bid"], r["quote_ask"]
    mid = (bid + ask) / 2
    out["half_spread_bps"] = round((ask - bid) / 2 / mid * 1e4, 3)
    out["slippage_bps"] = round(max(0.0, r["vs_touch_bps"]), 3)
    out["paper_improvement"] = r["vs_touch_bps"] < 0
    if r.get("bar_open"):
        out["timing_bps"] = round(side * (mid / r["bar_open"] - 1) * 1e4, 3)
    return out


STAGES = (20, 50, 100, 200)      # round trips: preliminary calibration at 20, re-evaluated at each later stage


def pct(v: list[float], q: float) -> float:
    """Linear-interpolated percentile, standard library only."""
    v = sorted(v)
    if len(v) == 1:
        return v[0]
    k = (len(v) - 1) * q
    lo = int(k)
    return v[lo] + (v[min(lo + 1, len(v) - 1)] - v[lo]) * (k - lo)


def dist(v: list[float]) -> dict:
    d = {"n": len(v), "mean": round(statistics.fmean(v), 3), "median": round(statistics.median(v), 3),
         "p95": round(pct(v, 0.95), 3), "p99": round(pct(v, 0.99), 3)}
    if len(v) > 1:
        d["se"] = round(statistics.stdev(v) / len(v) ** 0.5, 3)
    return d


def calibrate(rows: list[dict], assumed_timing_bps: float = 2.0) -> dict:
    """Timing, half-spread and slippage per side, split by entry/exit and buy/sell, with the
    calibration stage reached. Below 20 round trips the assumption stays; at 20 the value is
    preliminary, and it is re-evaluated at 50, 100 and 200."""
    sent = [r for r in rows if r["kind"] in ("entry", "exit")]
    trips = sum(1 for r in rows if r["kind"] == "entry")
    out = {"round_trips": trips, "fills": len(sent), "assumed_timing_bps": assumed_timing_bps,
           "paper_improvements_ignored": sum(1 for r in sent if r.get("paper_improvement"))}
    groups = {"all": sent}
    for k in ("entry", "exit"):
        groups[k] = [r for r in sent if r["kind"] == k]
    for sd in ("buy", "sell"):
        groups[sd] = [r for r in sent if r["side"] == sd]
    for part in ("timing_bps", "half_spread_bps", "slippage_bps", "vs_bar_open_bps"):
        out[part] = {g: dist(v) for g, rs in groups.items() if (v := [r[part] for r in rs if r.get(part) is not None])}
    stops = [r["vs_stop_bps"] for r in rows if r["kind"] == "stop" and r.get("vs_stop_bps") is not None]
    if stops:
        out["stop_vs_stop_price_bps"] = dist(stops)
    stage = max((s for s in STAGES if trips >= s), default=0)
    out["stage"] = stage
    t = out["timing_bps"].get("all")
    if stage and t:
        out["status"] = "preliminary" if stage == 20 else f"re-evaluated at {stage}"
        out["measured_timing_bps"] = t["mean"]
        if "se" in t:
            out["measured_timing_ci95"] = [round(t["mean"] - 1.96 * t["se"], 3), round(t["mean"] + 1.96 * t["se"], 3)]
    else:
        out["status"] = f"assumption kept ({assumed_timing_bps} bps per side): {trips} of 20 round trips"
    return out


def summarize(rows: list[dict]) -> dict:
    out = {"orders": len(rows), "model_per_side_bps": MODEL_PER_SIDE_BPS}
    for k in ("vs_mid_bps", "vs_touch_bps", "vs_bar_open_bps", "vs_stop_bps", "latency_s"):
        v = [r[k] for r in rows if r.get(k) is not None]
        if v:
            out[k] = {"n": len(v), "mean": round(statistics.fmean(v), 3), "median": round(statistics.median(v), 3),
                      "worst": round(max(v), 3)}
    if "vs_mid_bps" in out:
        out["model_check"] = ("within model" if out["vs_mid_bps"]["mean"] <= MODEL_PER_SIDE_BPS
                              else "worse than the 0.62 bps the NBBO model assumes")
    return out


SIP_DELAY = timedelta(minutes=16)     # the free plan refuses SIP data newer than 15 minutes (HTTP 403)


def bars_end(start: datetime, now: datetime) -> datetime:
    """End of the day's bar request: 17 hours after the 04:00 start, but never inside the delay."""
    return min(start + timedelta(hours=17), now - SIP_DELAY)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="session day, default today (New York)")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "paper.json"))
    ap.add_argument("--since", help="first day of the cumulative calibration, default the book's start_date")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    from . import paper
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    if not key or not secret:
        print("paper keys not set", file=sys.stderr)
        return 2
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    day = date.fromisoformat(a.date) if a.date else datetime.now(NY).date()
    first = date.fromisoformat(a.since or cfg.get("start_date") or day.isoformat())
    first = min(first, day)
    sym, prefix = cfg["symbol"], cfg["client_prefix"]
    broker = paper.AlpacaPaper(key, secret, http=read_only(paper._http))
    start = datetime(first.year, first.month, first.day, 4, 0, tzinfo=NY).astimezone(timezone.utc)
    last = datetime(day.year, day.month, day.day, 4, 0, tzinfo=NY).astimezone(timezone.utc)
    orders = [o for o in broker.orders(sym, start.strftime("%Y-%m-%dT%H:%M:%SZ"))
              if first <= _ts(o["submitted_at"]).astimezone(NY).date() <= day]
    bars = fetch_bars([sym], start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      bars_end(last, datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      key, secret, feed="sip")
    opens = {r["t"][:16]: float(r["o"]) for r in bars.get(sym, [])}
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    def quote_at(s, t):
        """Last valid SIP quote in the 10 seconds up to t (standard library only)."""
        t = t.astimezone(timezone.utc)
        q = {"symbols": s, "feed": "sip", "limit": 10000, "sort": "asc",
             "start": (t - timedelta(seconds=10)).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
             "end": t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")}
        page = _get("https://data.alpaca.markets/v2/stocks/quotes?" + urllib.parse.urlencode(q), headers)
        rows = (page.get("quotes") or {}).get(s) or []
        rows = [r for r in rows if r.get("bp", 0) > 0 and r.get("ap", 0) > r.get("bp", 0)]
        return (float(rows[-1]["bp"]), float(rows[-1]["ap"])) if rows else None

    def bar_open_at(s, t):
        return opens.get(t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M"))

    every = audit(orders, prefix, quote_at, bar_open_at)
    rows = [r for r in every if _ts(r["submitted_at"]).astimezone(NY).date() == day]
    res = {"date": day.isoformat(), "symbol": sym, "summary": summarize(rows),
           "calibration": {"since": first.isoformat(), **calibrate(every)}, "orders": rows}
    print(json.dumps(res["summary"], indent=1))
    print("calibration since", first, json.dumps(res["calibration"], indent=1))
    if public.on_github():                         # this log and its artifact are public: averages in bps, no order
        rows, res = [], {k: v for k, v in res.items() if k != "orders"}
    for r in rows:
        print(f"{r['kind']:<6} {r['side']:<4} {r['qty']:>6g} @ {r['price']:<9} mid {r.get('vs_mid_bps')} "
              f"touch {r.get('vs_touch_bps')} open {r.get('vs_bar_open_bps')} stop {r.get('vs_stop_bps')} "
              f"latency {r.get('latency_s')}s | timing {r.get('timing_bps')} half-spread {r.get('half_spread_bps')} "
              f"slippage {r.get('slippage_bps')}{' (paper improvement ignored)' if r.get('paper_improvement') else ''}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(quiet(main))
