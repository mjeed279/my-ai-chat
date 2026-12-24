"""Market data for the stocks-in-play study: units, valid trades, tapes, and what it costs to
fetch them. It never computes a profit, a fill or any outcome of a rule.

Facts read from the source on 2026-12-23, each checked again by ``probe``:
- IEX bars begin on 2020-07-27. Version B cannot be trained or judged before that.
- SIP quote sizes are round lots through 2025-10-31 and shares from 2025-11-03 (the source's
  own notice). Reading them as one unit is wrong by a factor of 100.
- The free plan allows 200 requests a minute and 10,000 rows a page.

    python -m trading.inplay_data probe --days 2021-02-10,2024-05-15 --out probe.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import date, datetime, time, timedelta, timezone

import numpy as np

from . import inplay as I
from . import scanner_data as SD
from .alpaca_data import NY
from .flow import Client, market_busy

IEX_FROM = "2020-07-27"
SHARES_FROM = "2025-11-03"
ROUND_LOT = 100.0
# Not allowed to set the last price (Alpaca's published answers, DESIGN-stocks-in-play.md): average
# price, contingent, derivatively priced, bunched, cash, next day, seller, price variation, odd lot.
NOT_LAST = frozenset("BW479CGHI")


def size_unit(day: str) -> float:
    """Shares in one unit of a SIP quote size on that day."""
    return 1.0 if day >= SHARES_FROM else ROUND_LOT


def valid(conditions) -> bool:
    return not NOT_LAST.intersection(c.strip() for c in conditions or ())


def bell(day: str) -> datetime:
    return datetime.combine(date.fromisoformat(day), time(9, 30), NY).astimezone(timezone.utc)


def rfc(day: str, seconds: float) -> str:
    return (bell(day) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def seconds(day: str, stamps: list[str]) -> np.ndarray:
    """Seconds after 09:30 New York, to the nanosecond the source gives."""
    if not stamps:
        return np.zeros(0)
    t0 = np.datetime64(bell(day).replace(tzinfo=None), "ns")
    return (np.array([s.rstrip("Z") for s in stamps], "datetime64[ns]") - t0).astype("int64") / 1e9


def rows(client: Client, kind: str, symbol: str, day: str, start: float, end: float, feed: str = "sip", asof: str = "-") -> list[dict]:
    """Every row of [start, end) in time order. The source includes ``end``; the last instant is dropped here."""
    import urllib.parse
    out, token = [], None
    while True:
        q = {"symbols": symbol, "start": rfc(day, start), "end": rfc(day, end), "feed": feed, "limit": 10000, "sort": "asc", "asof": asof}
        if token:
            q["page_token"] = token
        page = client.get(f"https://data.alpaca.markets/v2/stocks/{kind}?" + urllib.parse.urlencode(q))
        out += (page.get(kind) or {}).get(symbol) or []
        token = page.get("next_page_token")
        if not token:
            break
    t = seconds(day, [r["t"] for r in out])
    return [r for r, u in zip(out, t) if start <= u < end]


def tape(day: str, trades: list[dict], quotes: list[dict], lag: float = 0.0) -> I.Tape:
    """The engine's tape: trades that may set the last price, quotes with sizes in shares.
    ``lag``: seconds until each row reached us. Quotes with an empty side are dropped."""
    tr = [r for r in trades if valid(r.get("c")) and r["p"] > 0]
    q = [r for r in quotes if r["bp"] > 0 and r["ap"] > 0]
    u = size_unit(day)
    f = lambda rs, k, m=1.0: np.array([r[k] * m for r in rs], float)  # noqa: E731
    t, qt = np.maximum.accumulate(seconds(day, [r["t"] for r in tr]) if tr else np.zeros(0)), seconds(day, [r["t"] for r in q])
    qt = np.maximum.accumulate(qt) if len(qt) else qt
    return I.Tape(t, f(tr, "p"), f(tr, "s"), qt, f(q, "bp"), f(q, "ap"), f(q, "bs", u), f(q, "as", u), t + lag, qt + lag)


# ---------------------------------------------------------------- selection for one day (volumes only)

def day_before(client: Client, broker_get, day: str) -> tuple[list[str], list[str], dict, SD.Identity]:
    """(sessions, eligible tickers, daily bars, identities) from the sessions before ``day``."""
    end = date.fromisoformat(day)
    cal = broker_get(f"/v2/calendar?start={end - timedelta(days=60)}&end={end}")
    days = [c["date"] for c in cal][-(2 * SD.LOOKBACK + 1):]
    if days[-1] != day:
        raise SystemExit(f"{day} was not a session")
    who = SD.Identity(SD.actions(client, SD.GONE, days[0], day), SD.actions(client, SD.SPLITS, days[0], day))
    names, _ = SD.candidates(broker_get("/v2/assets?asset_class=us_equity"), who.departed)
    daily = {s: {r["t"][:10]: r for r in rs} for s, rs in SD.bars(client, sorted(names), days[0], days[-2], "1Day", "sip").items()}
    return days, SD.eligible({s: d for s, d in daily.items()}, days, len(days) - 1, who), daily, who


def most_active(client: Client, days: list[str], names: list[str], feed: str = "sip", n: int = I.TOP) -> list[tuple[str, float]]:
    """The ``n`` highest relative opening volumes of the last day in ``days``. No price is used."""
    vol = []
    for d in days[-(SD.LOOKBACK + 1):]:
        t = rfc(d, 0)
        vol.append({s: r[0]["v"] for s, r in SD.bars(client, names, t, t, "5Min", feed).items()})
    now, past = vol[-1], vol[:-1]
    rv = {s: v / m for s, v in now.items() if (m := sum(p.get(s, 0) for p in past) / len(past)) > 0}
    return sorted(rv.items(), key=lambda x: (-x[1], x[0]))[:n]


# ---------------------------------------------------------------- what the data is like, and what it costs

def stock_day(client: Client, day: str, symbol: str) -> dict:
    """Counts, units and agreement of one stock's full day. Nothing about direction or profit."""
    a = client.requests
    tr = rows(client, "trades", symbol, day, 0, I.CLOSE)
    b = client.requests
    qu = rows(client, "quotes", symbol, day, 0, I.CLOSE)
    c = client.requests
    k = tape(day, tr, qu)
    bars = SD.bars(client, [symbol], rfc(day, 0), rfc(day, I.CLOSE - 60), "1Min", "sip").get(symbol, [])
    m = (k.t // 60).astype(int)
    hi = {int(i): float(k.p[m == i].max()) for i in np.unique(m)}
    lo = {int(i): float(k.p[m == i].min()) for i in np.unique(m)}
    bt = (seconds(day, [r["t"] for r in bars]) // 60).astype(int) if bars else []
    same = [abs(hi[i] - r["h"]) < 1e-6 and abs(lo[i] - r["l"]) < 1e-6 for i, r in zip(bt, bars) if i in hi]
    age = np.diff(k.qt) if len(k.qt) > 1 else np.zeros(1)
    raw = [r[s] for r in qu for s in ("as", "bs") if r[s] > 0]
    spread = (k.ask - k.bid) / ((k.ask + k.bid) / 2) * 1e4
    ok = spread > 0
    return {"symbol": symbol, "trades": len(tr), "valid_trades": len(k.t), "quotes": len(qu), "requests_trades": b - a, "requests_quotes": c - b,
            "bars": len(bars), "minutes_high_low_equal": round(float(np.mean(same)), 4) if same else None,
            "smallest_raw_size": min(raw, default=None), "raw_sizes_multiple_of_100": round(float(np.mean([r % 100 == 0 for r in raw])), 4) if raw else None,
            "median_shares_shown": float(np.median(np.r_[k.bs, k.as_])) if len(k.bs) else None,
            "locked_or_crossed": round(float(1 - ok.mean()), 5) if len(ok) else None,
            "spread_bps_median": round(float(np.median(spread[ok])), 2) if ok.any() else None,
            "spread_bps_1000_1130": round(float(np.median(spread[ok & (k.qt >= 1800) & (k.qt < 7200)])), 2) if (ok & (k.qt >= 1800) & (k.qt < 7200)).any() else None,
            "quote_gap_p99_s": round(float(np.quantile(age, .99)), 3), "quote_gaps_over_5s": int((age > I.MAX_QUOTE_AGE).sum()),
            "silences": len(I.infer_halts(k.t))}


def probe(client: Client, broker_get, days: list[str], per_day: int = I.TOP, log=print) -> dict:
    out = {"days": {}, "facts": {}}
    first = SD.bars(client, ["AAPL", "F", "XOM"], "2016-01-04", "2021-01-29", "1Day", "iex")
    out["facts"]["iex_first_bar"] = {s: r[0]["t"][:10] for s, r in sorted(first.items())}
    for day in days:
        a = client.requests
        cal, names, _, _ = day_before(client, broker_get, day)
        sip = most_active(client, cal, names)
        iex = most_active(client, cal, names, "iex") if cal[-(SD.LOOKBACK + 1)] >= IEX_FROM else []
        select = client.requests - a
        rowsd = []
        for s, rv in sip[:per_day]:
            r = {**stock_day(client, day, s), "relative_volume": round(rv, 2)}
            rowsd.append(r)
            log(day, json.dumps(r), flush=True)
        out["days"][day] = {"eligible": len(names), "requests_to_select": select, "also_in_iex_top20": len({s for s, _ in sip} & {s for s, _ in iex}) if iex else None, "stocks": rowsd}
    out["requests"] = client.requests
    return out


def summary(r: dict) -> str:
    L = [f"first IEX bar: {r['facts']['iex_first_bar']}"]
    for d, v in r["days"].items():
        x = v["stocks"]
        g = lambda k, q=.5: float(np.quantile([y[k] for y in x if y[k] is not None], q)) if any(y[k] is not None for y in x) else math.nan  # noqa: E731
        L += [f"{d}: {v['eligible']} eligible, {v['requests_to_select']} requests to select, IEX agrees on {v['also_in_iex_top20']} of 20",
              f"   full tape per stock: trades {g('trades'):.0f} (p90 {g('trades', .9):.0f}), quotes {g('quotes'):.0f} (p90 {g('quotes', .9):.0f}); requests mean "
              f"{np.mean([y['requests_trades'] for y in x]):.1f} + {np.mean([y['requests_quotes'] for y in x]):.1f}",
              f"   minutes whose high and low match the source's bars: {g('minutes_high_low_equal'):.1%} (worst {g('minutes_high_low_equal', 0):.1%})",
              f"   raw size multiple of 100: {g('raw_sizes_multiple_of_100'):.1%}, smallest {min(y['smallest_raw_size'] for y in x)}; shares shown, median {g('median_shares_shown'):.0f}",
              f"   spread {g('spread_bps_median'):.1f} bps all day, {g('spread_bps_1000_1130'):.1f} from 10:00 to 11:30 (p90 {g('spread_bps_1000_1130', .9):.1f}); quote gaps over 5 s a day {g('quote_gaps_over_5s'):.0f} (max {g('quote_gaps_over_5s', 1):.0f}); silences {sum(y['silences'] for y in x)}"]
    return "\n".join(L + [f"{r['requests']} requests. No outcome was computed."])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["probe"])
    ap.add_argument("--days", required=True)
    ap.add_argument("--stocks", type=int, default=I.TOP)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if market_busy():
        raise SystemExit("market hours: the paper session keeps its quota")
    from .fills import read_only
    from .paper import AlpacaPaper, _http
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret, http=read_only(_http))
    r = probe(Client(key, secret), lambda p: broker._call("GET", p), a.days.split(","), a.stocks)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=1)
    print(summary(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
