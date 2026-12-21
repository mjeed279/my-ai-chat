"""Read-only download of Alpaca minute bars to a local CSV cache.

Feeds: ``iex`` (one exchange, a few percent of volume) or ``sip`` (the consolidated
tape: official open/close, full range and volume). The free plan serves SIP
history except the most recent 15 minutes, so ``end`` must be older than that.

Uses only paper-account keys (checked) and the market-data host; it never talks to
a trading endpoint. Raw data stays in the cache directory and is not committed:
market data licences generally forbid redistribution.
"""

from __future__ import annotations

import csv
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, time
from zoneinfo import ZoneInfo

from .guard import LiveTradingBlocked

DATA_URL = "https://data.alpaca.markets/v2/stocks/bars"
NY = ZoneInfo("America/New_York")
SESSION = (time(9, 30), time(16, 0))


def _get(url: str, headers: dict) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def fetch_bars(symbols: list[str], start: str, end: str, key_id: str, secret: str,
               feed: str = "iex", timeframe: str = "1Min", getter=_get) -> dict[str, list[dict]]:
    if not key_id or not key_id.startswith("PK"):
        raise LiveTradingBlocked("data download needs an Alpaca paper key (PK...)")
    if feed not in ("iex", "sip"):
        raise ValueError(f"unknown feed {feed!r}")
    headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
    out: dict[str, list[dict]] = {s: [] for s in symbols}
    token = None
    while True:
        q = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end,
             "feed": feed, "adjustment": "all", "limit": 10000, "sort": "asc"}
        if token:
            q["page_token"] = token
        page = getter(DATA_URL + "?" + urllib.parse.urlencode(q), headers)
        for sym, rows in (page.get("bars") or {}).items():
            out.setdefault(sym, []).extend(rows)
        token = page.get("next_page_token")
        if not token:
            return out


def to_session_rows(rows: list[dict]) -> list[dict]:
    """UTC bars -> exchange-local regular-session rows."""
    res = []
    for r in rows:
        ts = datetime.fromisoformat(r["t"].replace("Z", "+00:00")).astimezone(NY).replace(tzinfo=None)
        if SESSION[0] <= ts.time() < SESSION[1]:
            res.append({"timestamp": ts.isoformat(), "open": r["o"], "high": r["h"], "low": r["l"],
                        "close": r["c"], "volume": r["v"]})
    return res


def write_csv(path: str, symbol: str, rows: list[dict]) -> int:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, ["timestamp", "open", "high", "low", "close", "volume", "symbol"])
        w.writeheader()
        for r in rows:
            w.writerow({**r, "symbol": symbol})
    return len(rows)
