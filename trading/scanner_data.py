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
import csv
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, time, timedelta, timezone

import numpy as np

from .alpaca_data import DATA_URL, NY
from .flow import Client, market_busy
from .opportunity import ranks

FTD_PAGE = "https://www.sec.gov/foia/docs/failsdata.htm"
FTD_FILE = "https://www.sec.gov/files/data/fails-deliver-data/cnsfails{}.zip"
UA = {"User-Agent": "MY-AI research github.com/mjeed279/my-ai-chat"}
FUND = re.compile(r"\b(ETF|ETN|FUND|TRUST SERIES|ISHARES|PROSHARES|DIREXION|SPDR|INVESCO QQQ|2X|3X|ULTRA(PRO|SHORT)?|WARRANTS?|WTS?|UNITS?|RIGHTS?|PFD|PREFERRED|NOTES?)\b", re.I)
SYMBOL = re.compile(r"^[A-Z]{1,5}$")
LOOKBACK, MIN_PRICE, MIN_VOLUME, MIN_ATR = 14, 5.0, 1_000_000, 0.50


def _read(url: str) -> bytes:
    if urllib.parse.urlparse(url).hostname != "www.sec.gov":
        raise ValueError(f"unexpected host in {url}")
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read()


def ftd_links(page: str) -> dict[str, str]:
    """{'202611a': url} for every half-month file linked on the SEC page."""
    out = {}
    for href in re.findall(r'href="([^"]*cnsfails\d{6}[ab][^"]*\.zip)"', page):
        out[re.search(r"cnsfails(\d{6}[ab])", href).group(1)] = urllib.parse.urljoin("https://www.sec.gov/", href)
    return out


def ftd_rows(raw: bytes) -> list[tuple[str, str, str]]:
    """(settlement date YYYYMMDD, ticker, description) from one zipped, pipe-delimited file."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        text = z.read(z.namelist()[0]).decode("latin-1")
    return [(r[0], r[2].strip(), r[4]) for r in csv.reader(io.StringIO(text), delimiter="|", quoting=csv.QUOTE_NONE)
            if len(r) >= 6 and r[0].isdigit() and SYMBOL.match(r[2].strip())]


def bars(client: Client, symbols: list[str], start: str, end: str, timeframe: str, feed: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for i in range(0, len(symbols), 200):
        q = {"symbols": ",".join(symbols[i:i + 200]), "timeframe": timeframe, "start": start, "end": end, "feed": feed,
             "adjustment": "split", "limit": 10000}
        while True:
            page = client.get(DATA_URL + "?" + urllib.parse.urlencode(q))
            for s, rows in (page.get("bars") or {}).items():
                out.setdefault(s, []).extend(rows)
            if not page.get("next_page_token"):
                break
            q["page_token"] = page["next_page_token"]
    return out


def eligible(daily: dict[str, dict[str, dict]], days: list[str], i: int) -> list[str]:
    """Tickers that qualify on days[i] from the previous 14 sessions only."""
    past = days[i - LOOKBACK:i]
    out = []
    for s, by in daily.items():
        b = [by[d] for d in past if d in by]
        if len(b) < LOOKBACK or b[-1]["c"] <= MIN_PRICE or np.mean([x["v"] for x in b]) < MIN_VOLUME:
            continue
        tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b, b[1:])]
        if np.mean(tr) > MIN_ATR:
            out.append(s)
    return sorted(out)


def compare(names: list[str], now: dict, before: list[dict]) -> dict | None:
    """One session. ``now`` and each of ``before``: {'sip': {ticker: opening bar}, 'iex': ...}."""
    rv = {}
    for s in names:
        v = {}
        for f in ("sip", "iex"):
            past = [d[f][s]["v"] if s in d[f] else 0 for d in before]
            v[f] = now[f][s]["v"] / np.mean(past) if s in now[f] and sum(past) > 0 else 0.0
        if s in now["sip"]:
            rv[s] = (v["sip"], v["iex"])
    if len(rv) < 40:
        return None
    k = sorted(rv)
    a, b = (np.array([rv[s][j] for s in k]) for j in (0, 1))
    top = lambda x, n: {k[i] for i in np.argsort(-x, kind="stable")[:n]}  # noqa: E731
    out = {"eligible": len(k), "rank_corr": round(float(np.corrcoef(ranks(a), ranks(b))[0, 1]), 3),
           "no_iex_bar": sum(s not in now["iex"] for s in k)}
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


def run(client: Client, assets: list[dict], sessions: list[str], n: int, read=_read, log=print, busy=market_busy) -> dict:
    need = sorted({d[:4] + d[5:7] for d in sessions})
    problems = []
    try:
        links = ftd_links(read(FTD_PAGE).decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError) as e:
        problems.append(f"SEC page: {e}")
        links = {}
    links = links or {m + h: FTD_FILE.format(m + h) for m in need for h in "ab"}
    files, seen = [], {}
    for f in [k for k in sorted(links) if k[:6] in need]:
        try:
            rows = ftd_rows(read(links[f]))
        except (urllib.error.URLError, TimeoutError, zipfile.BadZipFile) as e:      # newest halves are not out yet
            problems.append(f"SEC file {f}: {e}")
            continue
        files.append(f)
        for _, s, name in rows:
            seen.setdefault(s, name)
    if not files:                                # without it the universe would be today's survivors
        raise SystemExit(f"no SEC ticker file could be read: {problems[:3]}")
    log(f"SEC files {files}: {len(seen)} tickers", flush=True)
    by = {a["symbol"]: a for a in assets}
    active = {s for s, a in by.items() if a["status"] == "active"}
    names = {s for s, nm in seen.items() if not FUND.search(by.get(s, {}).get("name") or nm)}
    names |= {s for s, a in by.items() if SYMBOL.match(s) and a["exchange"] in ("NYSE", "NASDAQ", "AMEX") and not FUND.search(a["name"] or "")}
    names -= {s for s, a in by.items() if a["exchange"] in ("ARCA", "BATS", "OTC") and a["status"] == "active"}
    daily = {s: {r["t"][:10]: r for r in rows} for s, rows in
             bars(client, sorted(names), sessions[0], sessions[-1], "1Day", "sip").items()}
    log(f"{len(names)} candidate tickers, {len(daily)} with daily prices, {client.requests} requests", flush=True)
    study = range(max(2 * LOOKBACK, len(sessions) - n), len(sessions))
    elig = {i: eligible(daily, sessions, i) for i in study}
    want = sorted(set().union(*elig.values())) if elig else []
    opening = {}
    for i in range(study.start - LOOKBACK, len(sessions)):
        if busy():
            raise SystemExit("reached market hours: stopped so the paper session keeps its quota")
        t = datetime.combine(date.fromisoformat(sessions[i]), time(9, 30), NY).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        opening[i] = {f: {s: r[0] for s, r in bars(client, want, t, t, "5Min", f).items()} for f in ("sip", "iex")}
    out = {}
    for i in study:
        c = compare(elig[i], opening[i], [opening[j] for j in range(i - LOOKBACK, i)])
        if c:
            c["not_active_today"] = sum(s not in active for s in elig[i])
            c["not_in_asset_list"] = sum(s not in by for s in elig[i])
            out[sessions[i]] = c
    return {"sec_files": files, "sec_problems": problems, "tickers_sec": len(seen), "candidates": len(names), "with_prices": len(daily), "ever_eligible": len(want),
            "ever_eligible_not_active_today": sorted(s for s in want if s not in active), "sessions": out, "requests": client.requests}


def summary(r: dict) -> str:
    v = list(r["sessions"].values())
    if not v:
        return "no sessions"
    m = lambda k: np.array([x[k] for x in v if x[k] is not None], float)  # noqa: E731
    lines = [f"{len(v)} sessions, eligible stocks per day {m('eligible').mean():.0f}; tickers: SEC {r['tickers_sec']}, candidates {r['candidates']}, with prices {r['with_prices']}",
             f"eligible but not active today: {m('not_active_today').mean():.1f} a day; over the period {len(r['ever_eligible_not_active_today'])} of {r['ever_eligible']}; "
             f"not in the broker's list at all: {m('not_in_asset_list').mean():.1f} a day",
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
    res = run(Client(key, secret), broker._call("GET", "/v2/assets?asset_class=us_equity"), days, a.sessions)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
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
