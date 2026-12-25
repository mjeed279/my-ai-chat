"""Stocks in play: is the free data good enough? A data study. It computes no profit, no
signal outcome and no strategy result (design: coordination/DESIGN-stocks-in-play.md).

Two questions, over the most recent sessions:
1. Universe without survivorship bias. Alpaca keeps the price history of delisted companies
   but its asset list omits many of them, so tickers come from the SEC's fails-to-deliver
   files (every ticker with an open fail on a settlement date), joined with the asset list.
   How many eligible stocks would a list of today's active tickers have missed?
2. Can the live free feed (IEX) pick the stocks the full tape (SIP) would pick? Opening
   5-minute relative volume on both: overlap of the top 5/10/20, rank correlation, direction
   of the opening bar, and how far the opening-range high and low differ.

    python -m trading.scanner_data --sessions 100 --out scanner.json
"""

from __future__ import annotations

import argparse
import os
import re
import urllib.parse
from datetime import date, datetime, time, timedelta, timezone

import numpy as np

from .alpaca_data import DATA_URL, NY, next_token
from .atomic import write_json
from .flow import Client, market_busy
from .opportunity import ranks

ACTIONS_URL = "https://data.alpaca.markets/v1/corporate-actions"
GONE = "cash_merger,stock_merger,stock_and_cash_merger,name_change,worthless_removal,reorganization"
OLD_SYMBOL = ("acquiree_symbol", "old_symbol", "symbol")
SPLITS = "forward_split,reverse_split,stock_dividend"
FUND = re.compile(r"\b(ETFS?|ETNS?|FUNDS?|TRUST SERIES|ISHARES|PROSHARES|DIREXION|SPDR|INVESCO QQQ|GRAYSCALE|21SHARES|VANECK|WISDOMTREE TRUST|(BITCOIN|ETHEREUM|ETHER) TRUST|PHYSICAL (GOLD|SILVER|PLATINUM)|GOLD SHARES|"
                  r"DAILY (TARGET|BULL|BEAR|LEVERAGED)|[23]X|ULTRA(PRO|SHORT)|WARRANTS?|WTS?|(?<!COMMON )UNITS?(?! CORP)|RIGHTS?|PFD|PREFERRED|NOTES?)\b", re.I)
SYMBOL = re.compile(r"^[A-Z]{1,5}$")
LOOKBACK, MIN_PRICE, MIN_VOLUME, MIN_ATR = 14, 5.0, 1_000_000, 0.50


def actions(client: Client, types: str, start: str, end: str) -> dict[str, list[dict]]:
    """{group: rows} of the corporate actions of the period."""
    out: dict[str, list[dict]] = {}
    seen: set = set()
    q = {"types": types, "start": start, "end": end, "limit": 1000}
    while True:
        page = client.get(ACTIONS_URL + "?" + urllib.parse.urlencode(q))
        for k, rows in (page.get("corporate_actions") or {}).items():
            out.setdefault(k, []).extend(rows)
        token = next_token(page, seen)
        if not token:
            return out
        q["page_token"] = token


class Identity:
    """Which company a ticker meant on a date, and the splits known by then.

    A renamed company keeps its history under the old ticker. A ticker taken over by another
    company starts from nothing: the bars before the first owner left are not its own.

    The broker's list is the only list of renames and splits; ``unread`` counts its rows without a usable
    ticker, date or ratio. The second witness is the tape: ``check_splits`` and ``check_renames`` ask it
    about every row, ``check_breaks`` looks for what the list left out. Whatever the tape denies or cannot
    decide is ``doubtful``: ``past`` gives nothing across that day, so the stock is not eligible, and it is counted.

    A rename that nobody lists joins nothing: the new ticker starts without a history and is not eligible for
    ``LOOKBACK`` sessions. A ticker that somebody else takes over after even one session without a trade is not eligible
    either while that session is in the window. What prices cannot show is a takeover from one session to the
    next near the old price; the SEC's files of failed deliveries can (``check_cusips``), when they are given."""

    def __init__(self, gone: dict[str, list[dict]] | None = None, splits: dict[str, list[dict]] | None = None):
        self.ended: dict[str, list[str]] = {}              # ticker -> first dates that belong to somebody else
        self.before: dict[str, list[tuple[str, str]]] = {}  # new ticker -> [(first date, old ticker)]
        self.departed: dict[str, str] = {}
        self.factors: dict[str, list[tuple[str, float]]] = {}
        self.doubtful: dict[str, set[str]] = {}            # ticker -> split days the prices deny
        self.unread = 0
        for kind, rows in (gone or {}).items():
            for r in rows:
                s = next((r[k] for k in OLD_SYMBOL if r.get(k)), "")
                day = str(r.get("effective_date") or r.get("process_date") or "")
                new = r.get("new_symbol") if kind.startswith("name_change") else None
                if not SYMBOL.match(s) or not day or new == s:
                    self.unread += not day or not s
                    continue
                self.departed[s] = max(self.departed.get(s, ""), day)
                first = day if new else (date.fromisoformat(day) + timedelta(days=1)).isoformat()
                self.ended.setdefault(s, []).append(first)
                if new and SYMBOL.match(new):
                    self.before.setdefault(new, []).append((day, s))
        for kind, rows in (splits or {}).items():
            for r in rows:
                s, day = r.get("symbol") or r.get("old_symbol") or "", str(r.get("ex_date") or r.get("process_date") or "")
                f = 1 + float(r.get("rate") or 0) if kind.startswith("stock_div") else float(r.get("new_rate") or 0) / float(r.get("old_rate") or 1)
                if not s or not day or not 0 < f < float("inf"):
                    self.unread += 1
                elif f != 1:
                    self.factors.setdefault(s, []).append((day, f))
                    if any(d == day and x != f for d, x in self.factors[s]):
                        self.doubtful.setdefault(s, set()).add(day)      # two ratios for one day

    @staticmethod
    def usual_gap(rows: dict[str, dict], day: str, skip=frozenset(), n: int = 20) -> float | None:
        """Standard deviation of the overnight moves (log) of the ``n`` sessions before ``day``; None from fewer than 10."""
        days = sorted(d for d in rows if d < day)[-n - 1:]
        moves = [np.log(rows[b]["o"] / rows[a]["c"]) for a, b in zip(days, days[1:]) if b not in skip]
        return float(np.sqrt(np.mean(np.square(moves)))) if len(moves) >= 10 else None

    def check_splits(self, table: dict[str, dict[str, dict]]) -> dict:
        """Does the raw price jump by the announced ratio? A split the price denies would put a false
        jump into the history. A ratio under 1.2 is asked only when it stands out of the stock's own
        nights (four of their standard deviations); a volume is far too noisy to show 5 %. One that does
        not stand out is ``undecided`` and treated like a denied one. ``unchecked``: no price on one side, so
        nothing is computed across that day either."""
        out = {"confirmed": 0, "denied": 0, "undecided": 0, "unchecked": 0}
        for s, rows in self.factors.items():
            days = sorted(table.get(s, ()))
            for day, f in set(rows):
                before, after = [d for d in days if d < day], [d for d in days if d >= day]
                if not before or not after:
                    out["unchecked"] += 1
                    continue
                if abs(np.log(f)) < np.log(1.2):
                    night = self.usual_gap(table[s], day, {d for d, _ in rows})
                    if night is None or abs(np.log(f)) < 4 * night:
                        out["undecided"] += 1
                        self.doubtful.setdefault(s, set()).add(day)
                        continue
                jump = np.log(table[s][before[-1]]["c"] / table[s][after[0]]["o"])
                good = abs(jump - np.log(f)) < abs(jump)
                out["confirmed" if good else "denied"] += 1
                if not good:
                    self.doubtful.setdefault(s, set()).add(day)
        return out

    def check_renames(self, table: dict[str, dict[str, dict]]) -> dict:
        """Does the tape show one company that changed its ticker? The old one traded until that day and no
        longer (unless somebody else took it over), the new one from that day and not before (unless
        somebody else had left it), and the price goes on: within half, after announced splits."""
        out = {"confirmed": 0, "denied": 0, "unchecked": 0}
        for new, rows in self.before.items():
            for day, old in rows:
                a, b = table.get(old, {}), table.get(new, {})
                until, since = [d for d in sorted(a) if d < day], [d for d in sorted(b) if d >= day]
                if not until or not since:
                    out["unchecked"] += 1
                    continue
                goes_on = any(d >= day for d in a) and not any(d >= day for d, _ in self.before.get(old, ()))
                was_there = any(d < day for d in b) and not any(d <= day for d in self.ended.get(new, ()))
                f = self.shares({old, new}, since[0], until[-1])
                good = not goes_on and not was_there and abs(np.log(b[since[0]]["o"] * f / a[until[-1]]["c"])) < np.log(1.5)
                out["confirmed" if good else "denied"] += 1
                if not good:
                    self.doubtful.setdefault(new, set()).add(day)
        return out

    def check_breaks(self, table: dict[str, dict[str, dict]], sessions: list[str]) -> dict:
        """What the list does not mention. ``split``: overnight the price moved to within 4 % of a usual split ratio
        while the money traded stayed within a factor of three (news of that size multiplies it).
        ``taken_over``: ten sessions without a trade, then a price more than half away: likely another company."""
        out, num = {"split": 0, "taken_over": 0}, {d: i for i, d in enumerate(sessions)}
        usual = [np.log(x) for k in (2, 3, 4, 5, 6, 7, 8, 10, 15, 20, 25, 30, 40, 50) for x in (k, 1 / k)] + [np.log(1.5), -np.log(1.5)]
        for s, rows in table.items():
            told = {d for d, _ in self.factors.get(s, ())} | {d for d, _ in self.before.get(s, ())} | set(self.ended.get(s, ()))
            days = [d for d in sorted(rows) if d in num]
            for a, b in zip(days, days[1:]):
                p, q = rows[a], rows[b]
                jump = np.log(p["c"] / q["o"])
                if abs(jump) < np.log(1.4) or any(a < d <= b for d in told):
                    continue
                money = [x["c"] * x["v"] if x.get("v") else None for x in (p, q)]
                if num[b] - num[a] > 10 and abs(jump) > np.log(1.5):
                    kind = "taken_over"
                elif min(abs(jump - u) for u in usual) < np.log(1.04) and None not in money and abs(np.log(money[1] / money[0])) < np.log(3):
                    kind = "split"
                else:
                    continue
                out[kind] += 1
                self.doubtful.setdefault(s, set()).add(b)
        return out

    def check_cusips(self, rows: list[dict]) -> dict:
        """A witness that does not come from the broker: the CUSIP that the SEC's files give each ticker on
        each settlement date (``failed_deliveries``). The first six characters are the issuer. ``agree`` and ``denied``: listed
        renames whose two tickers had the same issuer, or not. ``other_issuer``: a ticker that changed its issuer
        while the list says nothing. ``not_listed``: an issuer that went on under another ticker, unlisted; it
        costs the new one its first sessions and falsifies nothing. ``silent``: renames without rows on both sides."""
        out = {"agree": 0, "denied": 0, "silent": 0, "other_issuer": 0, "not_listed": 0}
        by: dict[str, list[tuple[str, str]]] = {}
        for r in sorted(rows, key=lambda r: r["day"]):
            seen = by.setdefault(r["symbol"], [])
            if not seen or seen[-1][1] != r["cusip"][:6]:
                seen.append((r["day"], r["cusip"][:6]))
        last = {}
        for r in rows:
            last[r["symbol"], r["cusip"][:6]] = max(last.get((r["symbol"], r["cusip"][:6]), ""), r["day"])
        listed = {(o, new) for new, v in self.before.items() for _, o in v}
        for new, v in self.before.items():
            for day, old in v:
                a = [c for d, c in by.get(old, ()) if d <= day]
                b = [c for d, c in by.get(new, ()) if last[new, c] >= day]
                if not a or not b:
                    out["silent"] += 1
                elif a[-1] == b[0]:
                    out["agree"] += 1
                else:
                    out["denied"] += 1
                    self.doubtful.setdefault(new, set()).add(day)
        for s, seen in by.items():
            for (_, a), (day, _) in zip(seen, seen[1:]):
                since = last[s, a]                                # the last day the ticker surely was the first issuer's
                told = {d for d, _ in self.before.get(s, ())} | set(self.ended.get(s, ()))
                if not any(since < d <= day for d in told):
                    out["other_issuer"] += 1
                    # Fails are not reported every day: it changed somewhere between the two, so every day of it is in doubt.
                    self.doubtful.setdefault(s, set()).update(str(date.fromisoformat(since) + timedelta(days=i)) for i in range(1, (date.fromisoformat(day) - date.fromisoformat(since)).days + 1))
        first: dict[str, tuple[str, str]] = {}
        for s, seen in by.items():
            for d, c in seen:
                old = first.get(c)
                if old and old[1] != s and last[old[1], c] < d and (old[1], s) not in listed:
                    out["not_listed"] += 1
                if not old or d >= old[0]:
                    first[c] = (d, s)
        return out

    def owner(self, s: str, today: str, day: str) -> str | None:
        """The ticker under which today's company ``s`` traded on the earlier ``day``; None if it did not."""
        while True:                                         # ends: ``today`` moves back at every step
            old = max(((d, o) for d, o in self.before.get(s, ()) if day < d <= today), default=None)
            cut = max((d for d in self.ended.get(s, ()) if day < d <= today), default=None)
            if old is None or (cut and cut > old[0]):
                return None if cut else s
            today, s = (date.fromisoformat(old[0]) - timedelta(days=1)).isoformat(), old[1]

    def shares(self, names: set[str], today: str, day: str) -> float:
        """Shares today for one share on ``day``, from splits effective by today."""
        out = {(d, f) for n in names for d, f in self.factors.get(n, ()) if day < d <= today}
        return float(np.prod([f for _, f in out])) if out else 1.0

    def past(self, table, s: str, today: str, days: list[str]) -> list[dict]:
        """Bars of today's company ``s`` on ``days`` in today's shares. ``table(ticker, day)`` -> raw bar or None."""
        if s not in self.ended and s not in self.before and s not in self.factors and s not in self.doubtful:
            return [b for b in (table(s, d) for d in days) if b]
        own = {d: self.owner(s, today, d) for d in days}
        names = {s} | {o for o in own.values() if o}
        if any(min(days, default=today) < x <= today for n in names for x in self.doubtful.get(n, ())):
            return []
        out = []
        for d in days:
            b = table(own[d], d) if own[d] else None
            if b:
                f = self.shares(names, today, d)
                out.append({"o": b["o"] / f, "h": b["h"] / f, "l": b["l"] / f, "c": b["c"] / f, "v": None if b.get("v") is None else b["v"] * f})
        return out


def bars(client: Client, symbols: list[str], start: str, end: str, timeframe: str, feed: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for i in range(0, len(symbols), 200):
        seen: set = set()
        q = {"symbols": ",".join(symbols[i:i + 200]), "timeframe": timeframe, "start": start, "end": end, "feed": feed,
             "adjustment": "raw", "asof": "-", "limit": 10000}      # prices and tickers as they were that day
        while True:
            page = client.get(DATA_URL + "?" + urllib.parse.urlencode(q))
            for s, rows in (page.get("bars") or {}).items():
                out.setdefault(s, []).extend(rows)
            token = next_token(page, seen)
            if not token:
                break
            q["page_token"] = token
    for s, rows in out.items():
        t = [r["t"] for r in rows]
        if len(set(t)) != len(t) or s not in symbols:
            raise RuntimeError(f"{s}: bars twice or not asked for: the pages do not fit together")
    return out


def eligible(daily: dict[str, dict[str, dict]], days: list[str], i: int, who: Identity | None = None) -> list[str]:
    """Tickers that qualify on days[i] from the previous 14 sessions only, in the shares of days[i]."""
    who = who or Identity()
    out = []
    for s in daily:
        b = who.past(lambda t, d: daily.get(t, {}).get(d), s, days[i], days[i - LOOKBACK:i])
        if len(b) < LOOKBACK or any(x.get("v") is None for x in b) or b[-1]["c"] <= MIN_PRICE or np.mean([x["v"] for x in b]) < MIN_VOLUME:
            continue
        tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b, b[1:])]
        if np.mean(tr) > MIN_ATR:
            out.append(s)
    return sorted(out)


def compare(names: list[str], now: dict, before: list[dict], volume=None) -> dict | None:
    """One session. ``now`` and each of ``before``: {'sip': {ticker: opening bar}, 'iex': ...}.
    ``volume(s, f)``: earlier opening volumes in today's shares (default: as they stand).

    A stock without an opening bar on a day the feed has others did not trade there: 0. A day the
    feed has nothing at all, or a bar without a volume, is unknown and does not enter the average."""
    rv, unknown = {}, 0
    for s in names:
        if any(s in now[f] and now[f][s].get("v") is None for f in now):
            unknown += 1
            continue
        v = {}
        for f in ("sip", "iex"):
            past = volume(s, f) if volume else [d[f][s].get("v") if s in d[f] else 0 for d in before if d[f]]
            past = [x for x in past if x is not None]
            v[f] = now[f][s]["v"] / np.mean(past) if s in now[f] and sum(past) > 0 else 0.0
        if s in now["sip"]:
            rv[s] = (v["sip"], v["iex"])
    if len(rv) < 40:
        return None
    k = sorted(rv)
    a, b = (np.array([rv[s][j] for s in k]) for j in (0, 1))
    top = lambda x, n: {k[i] for i in np.argsort(-x, kind="stable")[:n]}  # noqa: E731
    ra, rb = ranks(a), ranks(b)                            # a constant has no correlation with anything
    out = {"eligible": len(k), "rank_corr": round(float(np.corrcoef(ra, rb)[0, 1]), 3) if ra.std() > 0 and rb.std() > 0 else None,
           "unknown_volume": unknown, "no_iex_bar": sum(s not in now["iex"] for s in k)}
    for n in (5, 10, 20):
        out[f"top{n}"] = len(top(a, n) & top(b, n))
    pick = [s for s in top(b, 20) if s in now["iex"]]                 # what the live scanner would hold
    sg = lambda x: (x["c"] > x["o"]) - (x["c"] < x["o"])  # noqa: E731
    out["picked_same_direction"] = round(float(np.mean([sg(now["iex"][s]) == sg(now["sip"][s]) for s in pick])), 3) if pick else None
    gap = [abs(now["iex"][s][q] / now["sip"][s][q] - 1) * 1e4 for s in pick for q in ("h", "l")]
    out["picked_level_gap_bps"] = [round(float(np.quantile(gap, p)), 1) for p in (.5, .9)] if gap else None
    out["picked_sip_rvol_median"] = round(float(np.median([rv[s][0] for s in pick])), 2) if pick else None
    out["true_top20_rvol_median"] = round(float(np.median(sorted(a)[-20:])), 2)
    return out


def failed_deliveries(folder: str) -> list[dict]:
    """The rows of the SEC's fails-to-deliver files in ``folder``, as published (text, fields between bars, the
    settlement date as YYYYMMDD): [{day, cusip, symbol, name}]. A file in another shape is refused, not guessed."""
    out = []
    for name in sorted(os.listdir(folder)):
        with open(os.path.join(folder, name), encoding="latin-1") as f:
            head, *rows = f.read().splitlines()
        col = [h.strip().upper() for h in head.split("|")]
        if not {"SETTLEMENT DATE", "CUSIP", "SYMBOL", "DESCRIPTION"} <= set(col):
            raise ValueError(f"{name}: not a file of failed deliveries")
        at = {k: col.index(k) for k in ("SETTLEMENT DATE", "CUSIP", "SYMBOL", "DESCRIPTION")}
        for line in rows:
            x = line.split("|")
            if len(x) < len(col):
                continue                                          # the closing lines with the totals
            d, c, s = (x[at[k]].strip() for k in ("SETTLEMENT DATE", "CUSIP", "SYMBOL"))
            if not re.fullmatch(r"\d{8}", d) or not re.fullmatch(r"[0-9A-Z*@#]{9}", c):
                raise ValueError(f"{name}: a row without a date or a CUSIP")
            if SYMBOL.match(s):
                out.append({"day": f"{d[:4]}-{d[4:6]}-{d[6:]}", "cusip": c, "symbol": s, "name": x[at["DESCRIPTION"]].strip()})
    if not out:
        raise ValueError(f"no rows in {folder}")
    return out


def candidates(assets: list[dict], gone: dict[str, str], names: dict[str, str] | None = None) -> tuple[set[str], set[str]]:
    """(tickers of ordinary shares, those of them whose name nobody gave us).

    ``names``: from ``failed_deliveries``, for those the broker has no name for: a fund among them goes, a company
    is no longer unnamed. The unnamed ones may hide a closed fund. They are listed in the result, with their share of the
    eligible stocks (``unnamed_share``, the most that this can bias a count by), and sorted by hand
    in ``prereg/unnamed.json`` before any strategy sees the universe.

    The exchange on file is today's. A company that is on OTC now was listed before, and the check
    against FINRA (2026-12-24) found hundreds of them missing: leaving them out keeps the survivors.
    Only NYSE Arca, where funds are listed, is left out. OTC trades are not on the tape we read."""
    by = {s: {"symbol": s, "name": n, "exchange": "", "status": "unknown"} for s, n in (names or {}).items() if s in gone and n}
    by |= {a["symbol"]: a if (a.get("name") or "").strip() else {**a, "name": (names or {}).get(a["symbol"])} for a in assets}
    keep = {s for s, a in by.items() if SYMBOL.match(s) and a["exchange"] != "ARCA" and not FUND.search(a["name"] or "")}
    unnamed = {s for s in keep | set(gone) if not (by.get(s, {}).get("name") or "").strip()}
    return keep | unnamed, unnamed


def run(client: Client, assets: list[dict], sessions: list[str], n: int, log=print, busy=market_busy, funds: set[str] = frozenset(), fails: list[dict] = ()) -> dict:
    who = Identity(actions(client, GONE, sessions[0], sessions[-1]), actions(client, SPLITS, sessions[0], sessions[-1]))
    gone = who.departed
    log(f"{len(gone)} tickers left the market or changed name", flush=True)
    by = {a["symbol"]: a for a in assets}
    active = {s for s, a in by.items() if a["status"] == "active"}
    names, unnamed = candidates(assets, gone, {r["symbol"]: r["name"] for r in sorted(fails, key=lambda r: r["day"])})
    names -= set(funds)
    daily = {s: {r["t"][:10]: r for r in rows} for s, rows in
             bars(client, sorted(names), sessions[0], sessions[-1], "1Day", "sip").items()}
    log(f"{len(names)} candidate tickers, {len(daily)} with daily prices, {client.requests} requests", flush=True)
    # Self-check of the ticker mapping: a rename joins when the old ticker traded before it and the new one from it on.
    pairs = [(d, o, new) for new, v in who.before.items() for d, o in v if o in daily and new in daily]
    joined = sum(any(x < d for x in daily[o]) and not any(x >= d for x in daily[o] if o not in who.before)
                 and any(x >= d for x in daily[new]) for d, o, new in pairs)
    splits, renames, breaks = who.check_splits(daily), who.check_renames(daily), who.check_breaks(daily, sessions)
    issuers = who.check_cusips(list(fails)) if fails else None
    study = range(max(2 * LOOKBACK, len(sessions) - n), len(sessions))
    elig = {i: eligible(daily, sessions, i, who) for i in study}
    ever = set().union(*elig.values()) if elig else set()
    want = sorted(ever | {o for s in ever for _, o in who.before.get(s, ())})      # and their earlier tickers
    opening = {}
    for i in range(study.start - LOOKBACK, len(sessions)):
        if busy():
            raise SystemExit("reached market hours: stopped so the paper session keeps its quota")
        t = datetime.combine(date.fromisoformat(sessions[i]), time(9, 30), NY).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        opening[i] = {f: {s: r[0] for s, r in bars(client, want, t, t, "5Min", f).items()} for f in ("sip", "iex")}
    out = {}
    for i in study:
        num = {d: j for j, d in enumerate(sessions)}
        back = sessions[i - LOOKBACK:i]

        def volume(s, f):
            """The known earlier volumes: 0 on a day the feed has other stocks only, nothing on a day it is empty."""
            rows = who.past(lambda t, d: opening[num[d]][f].get(t), s, sessions[i], back)
            known = [b["v"] for b in rows if b.get("v") is not None]
            return known + [0] * (sum(bool(opening[num[d]][f]) for d in back) - len(rows))
        c = compare(elig[i], opening[i], [opening[num[d]] for d in back], volume)
        if c:
            c["not_active_today"] = sum(s not in active for s in elig[i])
            c["not_in_asset_list"] = sum(s not in by for s in elig[i])
            out[sessions[i]] = c
    return {"tickers_departed": len(gone), "candidates": len(names), "with_prices": len(daily), "ever_eligible": len(ever),
            "ever_eligible_not_active_today": sorted(s for s in ever if s not in active), "ever_eligible_unnamed": sorted(ever & unnamed),
            "renamed": sum(map(len, who.before.values())), "renames_checked": len(pairs), "renames_joined": joined,
            "splits": sum(map(len, who.factors.values())), "split_check": splits, "rename_check": renames, "unannounced": breaks, "issuer_check": issuers, "stocks_with_doubt": len(who.doubtful),
            "unnamed_share": round(len(ever & unnamed) / len(ever), 5) if ever else None, "unread_actions": who.unread, "sessions": out, "requests": client.requests}


def summary(r: dict) -> str:
    v = list(r["sessions"].values())
    if not v:
        return "no sessions"
    m = lambda k: np.array([x[k] for x in v if x[k] is not None] or [np.nan], float)  # noqa: E731
    lines = [f"{len(v)} sessions, eligible stocks per day {m('eligible').mean():.0f}; tickers: departed {r['tickers_departed']}, candidates {r['candidates']}, with prices {r['with_prices']}",
             f"eligible but not active today: {m('not_active_today').mean():.1f} a day; over the period {len(r['ever_eligible_not_active_today'])} of {r['ever_eligible']}; "
             f"not in the broker's list at all: {m('not_in_asset_list').mean():.1f} a day",
             f"eligible with no name on file: {len(r['ever_eligible_unnamed'])}; renames joined {r['renames_joined']} of {r['renames_checked']}; renames against the tape {r.get('rename_check')}; splits {r['splits']} (against the price: {r.get('split_check')}); not announced {r.get('unannounced')}; against the SEC's issuers {r.get('issuer_check') or "not asked"}, actions not readable: {r.get('unread_actions')}",
             f"IEX vs SIP: rank correlation {m('rank_corr').mean():.2f} (worst day {m('rank_corr').min():.2f}); no IEX bar for {m('no_iex_bar').mean():.1f} stocks a day"]
    for n in (5, 10, 20):
        x = m(f"top{n}") / n
        lines.append(f"top {n:>2}: overlap {x.mean():.0%} (5th percentile day {np.quantile(x, .05):.0%}), by chance {n / m('eligible').mean():.0%}")
    g = np.array([x["picked_level_gap_bps"] for x in v if x["picked_level_gap_bps"]])
    lines += [f"IEX picks: same opening direction {m('picked_same_direction').mean():.0%}; high/low differ by {g[:, 0].mean():.1f} bps median, {g[:, 1].mean():.1f} at p90",
              f"relative volume on the full tape: IEX picks {m('picked_sip_rvol_median').mean():.2f}, true top 20 {m('true_top20_rvol_median').mean():.2f}",
              "No profit was computed."]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", type=int, default=100)
    ap.add_argument("--out", default="scanner.json")
    ap.add_argument("--fails", help="folder with the SEC's fails-to-deliver files of the period (unpacked): the second source for renames and names")
    a = ap.parse_args(argv)
    if market_busy():
        raise SystemExit("market hours: the paper session keeps its quota")
    from .fills import read_only
    from .paper import AlpacaPaper, _http
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret, http=read_only(_http))
    end = datetime.now(NY).date() - timedelta(days=1)
    cal = broker._call("GET", f"/v2/calendar?start={end - timedelta(days=int(1.5 * a.sessions) + 60)}&end={end}")
    days = [c["date"] for c in cal][-(a.sessions + 2 * LOOKBACK):]
    res = run(Client(key, secret), broker._call("GET", "/v2/assets?asset_class=us_equity"), days, a.sessions, fails=failed_deliveries(a.fails) if a.fails else ())
    write_json(a.out, res, indent=1)
    print(summary(res))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except (Exception, SystemExit) as e:         # name the cause on the run page
        if not (isinstance(e, SystemExit) and e.code in (0, None)):
            print(f"::error::{type(e).__name__}: {str(e)[:300]}")
        raise
    raise SystemExit(code)
