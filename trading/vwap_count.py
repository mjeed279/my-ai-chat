"""How often would VWAP Reclaim signal? A count, made before the registration is locked.

It stops at the signal: no fill, no later price, no profit of any kind is read or computed.
It answers three questions of trading/prereg/vwap-reclaim.draft.json: are there enough
signals a year, how often is a minute missing on IEX, and is the assumed cost of 6 bps for
the round trip covered by the spreads quoted just before the order leaves?

    python -m trading.vwap_count --start 2020-07-27 --end 2026-12-21 --out count.json
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np

from . import inplay as I
from . import inplay_data as D
from . import scanner_data as SD
from . import vwap_reclaim as V
from .flow import Client, market_busy

MIN_PRICE, MIN_DOLLARS, ATR_DAYS, MIN_ATR = 5.0, 20e6, 14, 0.50
WORKERS, BATCH = 8, 200  # the client's own lock keeps every thread together under the request limit
ARRIVAL = 2.0            # seconds from the end of a minute to its bar (assumed for history)


def passes(b: list[dict]) -> tuple[bool, float, float]:
    """(eligible, mean dollar volume, mean share volume) from exactly the previous 20 daily bars."""
    if len(b) < V.LOOKBACK:
        return False, 0.0, 0.0
    usd = float(np.mean([x["c"] * x["v"] for x in b]))
    last = b[-(ATR_DAYS + 1):]
    tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(last, last[1:])]
    return b[-1]["c"] >= MIN_PRICE and usd >= MIN_DOLLARS and float(np.mean(tr)) > MIN_ATR, usd, float(np.mean([x["v"] for x in b]))


def eligible(daily: dict, days: list[str], who: SD.Identity) -> dict[str, dict[str, float]]:
    """{day: {ticker: mean dollar volume}} from the 20 sessions before each day."""
    num, out = {d: i for i, d in enumerate(days)}, {d: {} for d in days[V.LOOKBACK:]}
    moved = set(who.ended) | set(who.before) | set(who.factors)
    for s, rows in daily.items():
        if s in moved:
            for i in range(V.LOOKBACK, len(days)):
                if rows.get(days[i - 1]):
                    ok, usd, _ = passes(who.past(lambda t, d: daily.get(t, {}).get(d), s, days[i], days[i - V.LOOKBACK:i]))
                    if ok:
                        out[days[i]][s] = usd
            continue
        a = np.full((5, len(days)), np.nan)
        for d, r in rows.items():
            if d in num:
                a[:, num[d]] = r["o"], r["h"], r["l"], r["c"], r["v"]
        _, h, lo, c, v = a
        n = V.LOOKBACK
        usd = np.convolve(c * v, np.ones(n) / n, "valid")                       # NaN whenever a session is missing
        prev = np.r_[np.nan, c[:-1]]
        tr = np.convolve(np.maximum.reduce([h - lo, abs(h - prev), abs(lo - prev)]), np.ones(ATR_DAYS) / ATR_DAYS, "valid")
        for i in range(n, len(days)):
            if c[i - 1] >= MIN_PRICE and usd[i - n] >= MIN_DOLLARS and tr[i - ATR_DAYS] > MIN_ATR:
                out[days[i]][s] = float(usd[i - n])
    return out


class MarketHours(RuntimeError):
    """The paper session needs the request budget: every phase stops, not only the last."""


def fan(jobs: list, work, busy=market_busy) -> list:
    """work(job) for every job, in order. The first error, or market hours, stops the study."""
    def one(job):
        if busy():
            raise MarketHours("market hours: the paper session keeps its quota")
        return work(job)
    with ThreadPoolExecutor(WORKERS) as pool:
        try:
            return list(pool.map(one, jobs))
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


def batches(names: list[str]) -> list[list[str]]:
    return [names[i:i + BATCH] for i in range(0, len(names), BATCH)]


def months(start: str, end: str) -> list[tuple[str, str]]:
    a, z, out = date.fromisoformat(start), date.fromisoformat(end), []
    while a <= z:
        b = date(a.year + a.month // 12, a.month % 12 + 1, 1)
        out.append((a.isoformat(), min(z, date.fromordinal(b.toordinal() - 1)).isoformat()))
        a = b
    return out


def mornings(client: Client, names: list[str], start: str, end: str, log=print, busy=market_busy) -> dict[str, dict[str, tuple]]:
    """{day: {ticker: (volume, first price, last price)}} of 09:30-10:00 on IEX."""
    out = defaultdict(dict)

    def part(job):
        a, b, some = job
        got = []
        for s, rs in SD.bars(client, some, D.rfc(a, 0), D.rfc(b, 0), "30Min", "iex").items():
            for r in rs:
                d = r["t"][:10]
                if r["t"][11:16] in ("13:30", "14:30") and abs(D.seconds(d, [r["t"]])[0]) < 1:
                    got.append((d, s, (r["v"], r["o"], r["c"])))
        return got
    for rows in fan([(a, b, x) for a, b in months(start, end) for x in batches(names)], part, busy):
        for d, s, v in rows:
            out[d][s] = v
    log(f"mornings: {client.requests} requests", flush=True)
    return out


def minute_bars(day: str, rs: list[dict]) -> V.Bars:
    f = lambda k: np.array([r[k] for r in rs], float)  # noqa: E731
    t = D.seconds(day, [r["t"] for r in rs])
    return V.Bars(t, f("o"), f("h"), f("l"), f("c"), f("v"), f("vw"), t + 60 + ARRIVAL)


def quote_at(client: Client, day: str, symbol: str, sent: float, feed: str) -> tuple[float, float, float] | None:
    """(bid, ask, age) of the last quote before the order leaves, one minute back at most. Nothing
    from the moment of sending on is asked for. IEX is what the live bot sees and is what the
    rule uses; SIP is the cost the order will meet and is only described."""
    r = D.rows(client, "quotes", symbol, day, sent - 60, sent, feed)
    return (float(r[-1]["bp"]), float(r[-1]["ap"]), float(sent - D.seconds(day, [r[-1]["t"]])[0])) if r else None


def chosen(elig: dict[str, float], now: dict, past: list[dict[str, float]]) -> tuple[list[tuple[str, int, float]], Counter]:
    """The registered selection on 30-minute bars: [(ticker, rank, relative volume)]."""
    rows, no = [], Counter()
    for s, usd in elig.items():
        v = [p.get(s, 0.0) for p in past]
        usual = float(np.median(v))
        if sum(x > 0 for x in v) < V.MIN_DAYS or usual <= 0:
            no["too_few_iex_sessions"] += 1
        elif s not in now:
            no["no_data_at_selection"] += 1
        elif now[s][0] / usual < V.MIN_RVOL:
            no["low_relative_volume"] += 1
        else:
            rows.append((-now[s][0] / usual, -usd, s))
    rows.sort()
    no["outside_top_20"] = max(0, len(rows) - V.TOP)
    out = [(s, i, -rv) for i, (rv, _, s) in enumerate(rows[:V.TOP]) if now[s][2] / now[s][1] - 1 <= -V.FALL + 1e-12]
    no["did_not_fall"] = min(len(rows), V.TOP) - len(out)
    return out, no


def run(client: Client, broker_get, start: str, end: str, log=print, busy=market_busy, first: str = "", known: str = "") -> dict:
    """Counts the sessions from `first` on; the ones before it only feed the 20-session averages.
    Company events are read up to `known`: a name delisted after `end` still traded inside it."""
    known = max(known, end)
    days = [c["date"] for y in range(int(start[:4]), int(end[:4]) + 1)
            for c in broker_get(f"/v2/calendar?start={max(start, f'{y}-01-01')}&end={min(end, f'{y}-12-31')}")]
    early = {c["date"] for y in range(int(start[:4]), int(end[:4]) + 1)
             for c in broker_get(f"/v2/calendar?start={max(start, f'{y}-01-01')}&end={min(end, f'{y}-12-31')}") if c.get("close") != "16:00"}
    gone, splits = defaultdict(list), defaultdict(list)
    for y in range(int(start[:4]), int(known[:4]) + 1):
        for types, into in ((SD.GONE, gone), (SD.SPLITS, splits)):
            for k, v in SD.actions(client, types, max(start, f"{y}-01-01"), min(known, f"{y}-12-31")).items():
                into[k] += v
    who = SD.Identity(gone, splits)
    names, unnamed = SD.candidates(broker_get("/v2/assets?asset_class=us_equity"), who.departed)
    daily = defaultdict(dict)
    for y in range(int(start[:4]), int(end[:4]) + 1):
        def part(some, y=y):                                    # millions of rows: only what is used
            got = SD.bars(client, some, max(start, f"{y}-01-01"), min(end, f"{y}-12-31"), "1Day", "sip")
            return {s: {r["t"][:10]: {k: r[k] for k in "ohlcv"} for r in rs} for s, rs in got.items()}
        for got in fan(batches(sorted(names)), part, busy):
            for s, rs in got.items():
                daily[s].update(rs)
        log(f"daily {y}: {len(daily)} tickers, {client.requests} requests", flush=True)
    elig = {d: v for d, v in eligible(daily, days, who).items() if d >= first}
    ever = sorted(set().union(*elig.values()))
    log(f"{len(ever)} tickers were eligible at least once; {np.mean([len(v) for v in elig.values()]):.0f} a day", flush=True)
    vol = mornings(client, sorted(set(ever) | {o for s in ever for _, o in who.before.get(s, ())}), start, end, log, busy)
    total, todo = defaultdict(Counter), []
    for i in range(V.LOOKBACK, len(days)):
        d = days[i]
        if d < first:
            continue
        back = days[i - V.LOOKBACK:i]
        past = []
        for q in back:                                          # earlier volumes of today's company, in today's shares
            row = {}
            for s in elig[d]:
                o = who.owner(s, d, q) if s in who.before or s in who.ended else s
                x = vol[q].get(o) if o else None
                if x:
                    row[s] = x[0] * (who.shares({s, o}, d, q) if s in who.factors or o in who.factors else 1.0)
            past.append(row)
        sel, no = chosen(elig[d], vol[d], past)
        c = total[d[:4]]
        c.update(no)
        c["sessions"] += 1
        c["watched"] += len(sel)
        c["early_close"] += d in early
        if sel:
            todo.append((d, sel))
    log(f"{sum(len(s) for _, s in todo)} stock-days to read minute by minute", flush=True)

    def one(job):
        d, sel = job
        c, found = Counter(), []
        minute = SD.bars(client, [s for s, *_ in sel], D.rfc(d, 0), D.rfc(d, V.LAST_END - 60), "1Min", "iex")
        for s, rank, rv in sel:
            c["minutes_expected"] += 120
            try:
                b = minute_bars(d, minute.get(s, []))
            except I.MissingData:                               # counted, never repaired and never silently skipped
                c["impossible_bars"] += 1
                continue
            c["minutes_present"] += len(b.t)
            hit = V.signal(b)
            if hit is None:
                c["no_signal"] += 1
                continue
            k, stop = hit
            close = float(b.c[k])
            far = (close - stop) / close
            sent = float(b.t[k]) + 60 + V.SEND_AFTER
            iex, sip = (quote_at(client, d, s, sent, feed) for feed in ("iex", "sip"))
            why = "stop_too_close" if far < V.MIN_STOP else "signals" if V.affordable(iex, close, stop) else "spread_too_wide_or_unknown"
            c[why] += 1
            bps = lambda q: None if q is None or not q[1] > q[0] > 0 else round((q[1] / q[0] - 1) * 1e4, 2)  # noqa: E731
            found.append({"day": d, "symbol": s, "rank": rank, "relative_volume": round(rv, 2), "minute": int(b.t[k] // 60), "stop_distance_pct": round(100 * far, 3),
                        "iex_spread_bps": bps(iex), "iex_quote_age_s": iex and round(iex[2], 3), "spread_bps": bps(sip), "sip_quote_age_s": sip and round(sip[2], 3),
                        "kept": why == "signals", "why": why, "unnamed": s in unnamed})
        return d, c, found
    out = []
    for got in fan(todo, one, busy):
        total[got[0][:4]].update(got[1])
        out += got[2]
    return {"start": start, "end": end, "missing_years": [], "sessions": len(elig), "ever_eligible": len(ever), "by_year": {y: dict(c) for y, c in total.items()}, "signals": out,
            "requests": client.requests}


def years(start: str, end: str) -> list[tuple[str, str, str]]:
    """(download from, count from, count to) a calendar year at a time: a part that was read is kept."""
    out = []
    for y in range(int(start[:4]), int(end[:4]) + 1):
        out.append((max(start, f"{y - 1}-11-15"), max(start, f"{y}-01-01"), min(end, f"{y}-12-31")))
    return out


def joined(parts: list[dict], start: str, end: str) -> dict:
    done = {y for p in parts for y in p["by_year"]}
    return {"start": start, "end": end, "missing_years": [str(y) for y in range(int(start[:4]), int(end[:4]) + 1) if str(y) not in done],
            "sessions": sum(p["sessions"] for p in parts), "ever_eligible": max((p["ever_eligible"] for p in parts), default=0),
            "by_year": {y: c for p in parts for y, c in p["by_year"].items()}, "signals": [x for p in parts for x in p["signals"]],
            "requests": sum(p["requests"] for p in parts)}


def summary(r: dict) -> str:
    L = [f"INCOMPLETE: not read: {', '.join(r['missing_years'])}"] if r["missing_years"] else []
    L += [f"{r['start']}..{r['end']}: {r['sessions']} sessions, {r['ever_eligible']} tickers eligible in the busiest part, {r['requests']} requests",
         f"{'year':<6}{'sessions':>9}{'watched':>9}{'signals':>9}{'too close':>10}{'spread':>8}{'no signal':>10}{'IEX minutes present':>21}"]
    for y, c in sorted(r["by_year"].items()):
        L.append(f"{y:<6}{c['sessions']:>9}{c.get('watched', 0):>9}{c.get('signals', 0):>9}{c.get('stop_too_close', 0):>10}{c.get('spread_too_wide_or_unknown', 0):>8}{c.get('no_signal', 0):>10}{c.get('minutes_present', 0) / max(1, c.get('minutes_expected', 0)):>21.1%}")
    k = [x for x in r["signals"] if x["kept"]]
    q = lambda v: "none" if not v else " / ".join(f"{np.quantile(v, p):.2f}" for p in (.1, .5, .9))  # noqa: E731
    sp = [x["spread_bps"] for x in k if x["spread_bps"] is not None]
    for name, a, b in (("judge", "2020-09-01", "2023-12-29"), ("confirm", "2024-01-02", "2026-12-21")):
        L.append(f"{name} {a}..{b}: {sum(a <= x['day'] <= b for x in k)} signals (200 filled trades are required)")
    sip_ok = [x for x in r["signals"] if x["why"] != "stop_too_close" and x["spread_bps"] is not None and x["spread_bps"] <= V.MAX_SPREAD * x["stop_distance_pct"] * 100]
    odd = sum(c.get("impossible_bars", 0) for c in r["by_year"].values())
    if odd:
        L.append(f"stock-days left out for a bar that cannot exist: {odd}")
    L += [f"kept signals: stop distance % p10/p50/p90 {q([x['stop_distance_pct'] for x in k])}; IEX spread bps {q([x['iex_spread_bps'] for x in k])}; SIP spread bps {q(sp)}",
          f"IEX quote age s p10/p50/p90 {q([x['iex_quote_age_s'] for x in r['signals'] if x['iex_quote_age_s'] is not None])}; with the SIP spread in the same rule: {len(sip_ok)} signals instead of {len(k)}",
          f"round trip before any price move = one SIP spread + 2 bps slippage: median {np.median(sp) + 2:.1f} bps; doubled {2 * np.median(sp) + 4:.1f}. Fees come on top" if sp else "no spreads",
          f"signals on tickers without a name: {sum(x['unnamed'] for x in k)}", "The count stops at the signal. No outcome was read or computed."]
    return "\n".join(L)


def save(path: str, x: dict) -> None:
    """All of it or nothing: dying while writing leaves the years that were saved before."""
    with open(path + ".part", "w", encoding="utf-8") as f:
        json.dump(x, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".part", path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=D.IEX_FROM)
    ap.add_argument("--end", default="2026-12-21")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if market_busy():
        raise SystemExit("market hours: the paper session keeps its quota")
    from .fills import read_only
    from .paper import AlpacaPaper, _http
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret, http=read_only(_http))
    parts = []
    for lo, first, hi in years(a.start, a.end):
        try:
            parts.append(run(Client(key, secret), lambda p: broker._call("GET", p), lo, hi, first=first, known=a.end))
        except MarketHours as e:
            print(e, flush=True)
            break
        finally:
            save(a.out, joined(parts, a.start, a.end))          # after every year: a stop loses one year at most
        print(f"{first[:4]} done", flush=True)
    print(summary(joined(parts, a.start, a.end)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
