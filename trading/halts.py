"""The official list of trading halts, from Nasdaq's public feed (all listing markets, free).

    python -m trading.halts --first 2020-08-17 --last 2026-12-21 --out halts.json

One request a session and, as Nasdaq asks, never two within a minute. What cannot be verified is UNKNOWN, never "no halts": a day whose answer is
missing, damaged, about another day, or empty (there are halts somewhere on every session).
``Halts.of`` raises on an unknown day, so nothing can be simulated there.
"""

from __future__ import annotations

import argparse
import json
import math
import time as _time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta

FEED = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts&haltdate={:%m%d%Y}"
FIELDS = ("IssueSymbol", "HaltDate", "HaltTime", "ReasonCode", "Mkt", "ResumptionDate", "ResumptionTradeTime")
CLOSE = 23400.0
EVERY = 61.0             # "Please do not query the data more than once a minute"


class UnknownDay(ValueError):
    """Whether the stock could trade is not known."""


def clock(s: str) -> float:
    """Seconds after 09:30 of a wall-clock time, with or without milliseconds."""
    t = time.fromisoformat(s)
    return round(t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6 - 34200, 3)


def parse(text: str, day: str) -> list[dict]:
    """The feed's rows of that day. Raises when it is not what was asked for."""
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise UnknownDay("not the feed")
    try:
        items = ET.fromstring(text.strip().lstrip("\ufeff")).iter("item")
    except ET.ParseError as e:
        raise UnknownDay(f"damaged: {e}") from None
    out = []
    for it in items:
        r = {c.tag.rsplit("}", 1)[-1]: (c.text or "").strip() for c in it}
        bad = [k for k in FIELDS if k not in r] + [k for k in ("IssueSymbol", "HaltDate", "HaltTime") if not r.get(k)]
        if bad:
            raise UnknownDay(f"a row without {', '.join(bad)}: {json.dumps(r)[:300]}")
        if datetime.strptime(r["HaltDate"], "%m/%d/%Y").date().isoformat() != day:
            raise UnknownDay(f"a row of {r['HaltDate']}")
        end = datetime.strptime(r["ResumptionDate"], "%m/%d/%Y").date().isoformat() if r["ResumptionDate"] else None
        out.append({"symbol": r["IssueSymbol"], "from": clock(r["HaltTime"]), "reason": r["ReasonCode"], "market": r["Mkt"],
                    "until_day": end, "to": clock(r["ResumptionTradeTime"]) if end and r["ResumptionTradeTime"] else None})
    if not out:
        raise UnknownDay("an empty list")
    return out


def fetch(day: str, get=None, tries: int = 3, sleep=_time.sleep) -> list[dict]:
    get = get or (lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read().decode("utf-8-sig"))
    for i in range(tries):
        try:
            return parse(get(FEED.format(date.fromisoformat(day))), day)
        except (OSError, ValueError) as e:
            why = e
            if i + 1 < tries:
                sleep(EVERY)
    raise UnknownDay(f"{type(why).__name__}: {why}"[:500])


def build(days: list[str], get=None, sleep=_time.sleep, log=print, save=None) -> dict:
    """{day: {ticker: [[from, to, reason]]}}. A halt over several sessions covers each of them. One
    without a resumption has no end here; ``Halts`` carries it on until there is evidence."""
    known, halts = {}, {d: {} for d in days}
    out = lambda: {"source": "Nasdaq Trader trade halts feed, by halt date", "days": known, "halts": {d: {s: sorted(v, key=lambda x: x[0]) for s, v in sorted(h.items())} for d, h in halts.items() if h}}  # noqa: E731
    for n, d in enumerate(days):
        if n:
            sleep(EVERY)
        if save and n % 20 == 0:
            save(out())
        try:
            rows = fetch(d, get, sleep=sleep)
            known[d] = len(rows)
        except UnknownDay as e:
            known[d] = str(e)
            log(f"{d}: UNKNOWN: {e}", flush=True)
            continue
        for r in rows:
            put = lambda x, a, b: halts[x].setdefault(r["symbol"], []).append([a, b, r["reason"]])  # noqa: E731, B023
            if r["until_day"] == d and r["to"] is not None and r["to"] >= r["from"]:
                put(d, r["from"], r["to"])
                continue
            put(d, r["from"], None)
            if r["until_day"] and r["until_day"] > d:       # an end before its start is no end: carried on, like none
                for x in (x for x in days if d < x <= r["until_day"]):
                    put(x, -34200.0, r["to"] if x == r["until_day"] else None)
    return out()


START = -34200.0


class Halts:
    """``data``: one or more results of ``build``, together."""

    def __init__(self, *data: dict):
        self.days, self.halts = {}, {}
        for x in data:
            self.days |= x.get("days") or {}
            for d, h in (x.get("halts") or {}).items():
                for s, v in h.items():
                    self.halts.setdefault(d, {}).setdefault(s, []).extend(v)
        self.carried, left = {}, set()
        for d in sorted(self.days):
            here = self.halts.get(d, {})
            self.carried[d] = frozenset(s for s in left if not any(a == START for a, *_ in here.get(s, [])))
            for s, v in here.items():
                a, b, _ = max(v, key=lambda x: x[0])
                (left.add if b is None else left.discard)(s)

    def of(self, day: str, symbol: str) -> list[tuple[float, float]]:
        """The halts of that day. A halt of an earlier day whose end nobody published goes on until
        the stock trades again: only a trade on the tape is evidence (``until_it_trades``)."""
        n = self.days.get(day)
        if type(n) is not int or n < 1:
            raise UnknownDay(f"{day}: the official halts are UNKNOWN ({n or 'never read'})")
        return [(START, START)] * (symbol in self.carried[day]) + [(a, math.inf if b is None else b) for a, b, _ in self.halts.get(day, {}).get(symbol, [])]

    def whole(self, sessions) -> None:
        """Every session must be known, those before the first one too: a halt that began on a day
        nobody read would not show later."""
        bad = [d for d in sessions if type(self.days.get(d)) is not int or self.days[d] < 1]
        if bad:
            raise UnknownDay(f"{len(bad)} sessions with UNKNOWN halts, the first {bad[0]}")


def join(parts: list[dict]) -> dict:
    """One list from several parts. Each day comes from one part, a known reading before an unknown one;
    what a halt of an earlier part does to it (from START on) is kept from every part."""
    days, halts = {}, {}
    for x in parts:
        for d, n in x["days"].items():
            if type(days.get(d)) is not int:
                days[d], halts[d] = n, {s: [v for v in vs if v[0] != START] for s, vs in x["halts"].get(d, {}).items()}
    for x in parts:
        for d, h in x["halts"].items():
            for s, vs in h.items():
                for v in vs:
                    if v[0] == START and d in days and v not in halts[d].setdefault(s, []):
                        halts[d][s].append(v)
    clean = {d: {s: sorted(v, key=lambda x: x[0]) for s, v in sorted(h.items()) if v} for d, h in sorted(halts.items())}
    return {"source": parts[0]["source"], "days": dict(sorted(days.items())), "halts": {d: h for d, h in clean.items() if h}}


def until_it_trades(halts, t) -> list[tuple[float, float]]:
    """The scheduled resumption is not the resumption: a halt lasts to the first trade from then on.
    ``t``: the times of the valid trades."""
    out = []
    for a, b in halts:
        after = t[t >= b] if math.isfinite(b) else t[:0]
        out.append((a, float(after[0]) if len(after) else math.inf))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--first")
    ap.add_argument("--last")
    ap.add_argument("--join", nargs="+", metavar="FILE", help="put finished parts together instead of reading the feed; a day read twice must be known once")
    ap.add_argument("--calendar", default="trading/prereg/nyse-2016-2026.json")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.join:
        parts = []
        for p in a.join:
            with open(p, encoding="utf-8") as f:
                parts.append(json.load(f))
        r = join(parts)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(r, f, separators=(",", ":"))
        print(f"{len(r['days'])} sessions, {sum(type(n) is not int for n in r['days'].values())} UNKNOWN")
        return 0
    with open(a.calendar, encoding="utf-8") as f:
        off = set(json.load(f)["holidays"])
    d, days = date.fromisoformat(a.first), []
    while d <= date.fromisoformat(a.last):
        if d.weekday() < 5 and d.isoformat() not in off:
            days.append(d.isoformat())
        d += timedelta(days=1)
    def save(r):
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(r, f, separators=(",", ":"))
    r = build(days, save=save)
    save(r)
    ok = [n for n in r["days"].values() if type(n) is int]
    every = [(x[1] - x[0], x[2]) for h in r["halts"].values() for v in h.values() for x in v if x[1] is not None and x[0] >= 0 and x[1] <= CLOSE]
    long = sorted(s for s, _ in every)
    pick = lambda p: long[min(len(long) - 1, int(p * len(long)))] if long else None  # noqa: E731
    print(f"{len(days)} sessions, {len(ok)} read, {len(days) - len(ok)} UNKNOWN, {sum(ok)} halts; inside the session {len(every)}: "
          f"seconds p50/p95/p99 {pick(.5)}/{pick(.95)}/{pick(.99)}, shorter than 290 s {sum(s < 290 for s in long)}")
    for d, n in r["days"].items():
        if type(n) is not int:
            print(f"UNKNOWN {d}: {n}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
