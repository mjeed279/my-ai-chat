"""When does the free plan really serve the full tape of the opening five minutes? Read-only.

Version C of the stocks-in-play design picks stocks from the consolidated tape (SIP), which
the free plan withholds for about 15 minutes. This probe measures, on a live session:

- when the 09:30-09:35 SIP bar and the trades of that window first become available;
- when IEX's own opening bar arrives (version B);
- how long a request takes;
- whether the first answer was complete, by asking again later and comparing the volume.

At most 4 requests a minute, so the paper runner keeps its quota (200 a minute, same key).

    python -m trading.sip_delay --out delay.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, time, timedelta, timezone

from .alpaca_data import DATA_URL, NY
from .guard import LiveTradingBlocked

SYMBOLS = ("QQQ", "SPY", "AAPL", "NVDA", "AMD", "TSLA", "META", "PLTR", "COIN", "HOOD", "MARA", "RIOT", "SMCI", "MSTR",
           "SOFI", "RIVN", "SNAP", "CVNA", "AFRM", "GME", "DKNG")
TRADES_URL = "https://data.alpaca.markets/v2/stocks/trades"
GAP = 15.0                                   # seconds between requests


def http(url: str, headers: dict) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, {"message": e.read().decode(errors="replace")[:200]}
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, {"message": str(e)[:200]}


class Probe:
    def __init__(self, key: str, secret: str, day, http=http, now=None, sleep=_time.sleep, clock=_time.monotonic):
        if not key.startswith("PK"):
            raise LiveTradingBlocked("market data needs an Alpaca paper key (PK...)")
        self.h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.http, self.sleep, self.clock = http, sleep, clock
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.open = datetime.combine(day, time(9, 30), NY).astimezone(timezone.utc)
        self.log: list[dict] = []
        self.last = -1e9

    def at(self, minutes: float) -> datetime:
        return self.open + timedelta(minutes=minutes)

    def until(self, t: datetime) -> None:
        self.sleep(max(0.0, (t - self.now()).total_seconds()))

    def ask(self, kind: str) -> dict:
        self.sleep(max(0.0, GAP - (self.clock() - self.last)))
        iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        if kind == "sip_trades":
            q = {"symbols": "QQQ", "start": iso(self.at(4.9)), "end": iso(self.at(5)), "feed": "sip", "limit": 1000}
            url = TRADES_URL
        else:
            q = {"symbols": ",".join(SYMBOLS), "timeframe": "5Min", "start": iso(self.open), "end": iso(self.open),
                 "feed": kind[:3], "limit": 1000}
            url = DATA_URL
        t0, sent = self.clock(), self.now()
        self.last = t0
        status, data = self.http(url + "?" + urllib.parse.urlencode(q), self.h)
        rows = data.get("trades" if kind == "sip_trades" else "bars") or {}
        r = {"kind": kind, "sent": sent.strftime("%H:%M:%S.%f")[:-3], "after_window_s": round((sent - self.at(5)).total_seconds(), 1),
             "took_s": round(self.clock() - t0, 3), "status": status, "symbols": len(rows)}
        if status != 200:
            r["message"] = data.get("message")
        elif kind != "sip_trades":
            r["volume"] = {s: b[0]["v"] for s, b in rows.items() if b}
        else:
            r["trades"] = sum(len(v) for v in rows.values())
        self.log.append(r)
        return r

    def first(self, kind: str, start: float, stop: float) -> dict | None:
        self.until(self.at(start))
        while self.now() < self.at(stop):
            r = self.ask(kind)
            if r["status"] == 200 and r["symbols"]:
                return r
        return None

    def run(self) -> dict:
        out = {"open_utc": self.open.isoformat(), "gap_s": GAP}
        if self.now() < self.at(9):
            iex = self.first("iex", 5.05, 10)
            self.until(self.at(12))
            later = self.ask("iex")
            out["iex_bar"] = self.verdict(iex, later)
        bar = self.first("sip", 19.5, 30)
        trades = self.first("sip_trades", 19.5, 30)
        self.until(self.at(45))
        out["sip_bar"] = self.verdict(bar, self.ask("sip"))
        out["sip_trades"] = None if trades is None else {k: trades[k] for k in ("after_window_s", "took_s", "trades")}
        out["requests"] = self.log
        return out

    @staticmethod
    def verdict(first: dict | None, later: dict) -> dict | None:
        if first is None:
            return None
        a, b = first["volume"], later.get("volume") or {}
        same = [abs(b[s] / a[s] - 1) for s in a if s in b and a[s]]
        return {"after_window_s": first["after_window_s"], "took_s": first["took_s"], "symbols_first": len(a), "symbols_later": len(b),
                "largest_volume_change": round(max(same), 5) if same else None}


def summary(r: dict) -> str:
    L = [f"opening window 09:30-09:35, session {r['open_utc'][:10]} (seconds after 09:35; polled every {r['gap_s']:.0f} s)"]
    for k in ("iex_bar", "sip_bar", "sip_trades"):
        v = r.get(k)
        L.append(f"{k:<11} " + ("not measured" if v is None else ", ".join(f"{a} {b}" for a, b in v.items())))
    refused = [x for x in r["requests"] if x["status"] != 200]
    if refused:
        L.append(f"refused {len(refused)}: last at +{refused[-1]['after_window_s']} s, {refused[-1]['status']} {refused[-1].get('message')}")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="delay.json")
    a = ap.parse_args(argv)
    from .fills import read_only
    from .paper import AlpacaPaper, _http
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    today = datetime.now(NY).date()
    cal = AlpacaPaper(key, secret, http=read_only(_http))._call("GET", f"/v2/calendar?start={today}&end={today}")
    if not cal or cal[0]["date"] != today.isoformat():
        print("no session today")
        return 0
    p = Probe(key, secret, today)
    if p.now() > p.at(19) or p.now() < p.at(-60):
        print(f"started at {datetime.now(NY):%H:%M} New York: outside the window, nothing measured", file=sys.stderr)
        return 0
    res = p.run()
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    print(summary(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
