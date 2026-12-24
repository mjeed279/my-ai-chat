"""The stocks-in-play study on market data: downloader, runner and judge.

    dry      selection and orders only: coverage, request cost, orders a day. No fill, no price
             after the order leaves. Allowed before the lock.
    collect  simulates one stretch of sessions. Refused until the registration is locked.
    judge    joins the stretches, trains, runs the 16 tests once and writes the record that
             trading/evidence.py reads. Refused until locked, and refused a second time.

The lock (trading/prereg/stocks-in-play.lock.json) holds the hash of every file the result
depends on and names the public comment that approves exactly those files (trading/gate.py). Every way to an
outcome asks for it, and a judgement first takes its tag in the repository, once.

Every session starts with the same equity, less what a forced overnight position still holds,
so stretches can be computed apart. Each one repeats the session before it for that value.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import numpy as np

from . import inplay as I
from . import inplay_data as D
from . import scanner_data as SD
from .flow import Client, market_busy
from .halts import Halts, until_it_trades
from .gate import NotLocked, claim, reviewed

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREREG = os.path.join(ROOT, "trading", "prereg")
FROZEN = ("trading/inplay.py", "trading/inplay_data.py", "trading/inplay_run.py", "trading/scanner_data.py", "trading/flow.py", "trading/opportunity.py", "trading/alpaca_data.py",
          "trading/guard.py", "trading/requirements-ml.txt", "trading/prereg/stocks-in-play.json", "trading/prereg/fees.json", "trading/prereg/stocks-in-play.delay.json",
          "trading/prereg/unnamed.json", "trading/prereg/halts.json", "trading/halts.py", "trading/gate.py", "trading/evidence.py", "trading/confirm.py", "trading/metrics.py", "trading/research.py",
          "trading/sizing.py", "trading/prereg/nyse-2016-2026.json")
EQUITY = 100_000.0
SENT_B = I.WINDOW + 5.0            # IEX bars of 21 stocks had arrived 3.0 s after the window on 2026-12-22
BAR_B = 3.0
TRAIN = {"B": ("2020-08-17", "2023-12-29"), "C": ("2016-01-26", "2023-12-29")}
JUDGE = ("2024-01-02", "2026-12-21")
MIN_DELAY_SESSIONS = 5
WORKERS = 8


# ---------------------------------------------------------------- the lock

def digest(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def locked(root: str = ROOT) -> dict:
    """The lock, if it is complete, reviewed by somebody else, and nothing changed since."""
    path = os.path.join(root, "trading", "prereg", "stocks-in-play.lock.json")
    if not os.path.exists(path):
        raise NotLocked("not locked: no outcome may be computed")
    with open(path, encoding="utf-8") as f:
        k = json.load(f)
    if set(k.get("sha256", {})) != set(FROZEN):
        raise NotLocked("not locked: the list of files is not the registered one")
    bad = [p for p, h in k["sha256"].items() if not os.path.exists(os.path.join(root, p)) or digest(os.path.join(root, p)) != h]
    if bad:
        raise NotLocked(f"changed after the lock: {bad}")
    reviewed(k, "stocks-in-play")
    return k


def fees(path: str = os.path.join(PREREG, "fees.json")) -> I.Fees:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if d.get("verified") is not True:
        raise I.MissingData("the fee table is not verified against the published notices")
    return I.Fees([tuple(x) for x in d["sec_usd_per_million"]], [tuple(x) for x in d["taf_per_share"]], d["verified_through"])


def delays(path: str = os.path.join(PREREG, "stocks-in-play.delay.json")) -> list[float]:
    with open(path, encoding="utf-8") as f:
        s = json.load(f)["sessions"]
    if len({x["day"] for x in s}) < MIN_DELAY_SESSIONS:
        raise I.MissingData(f"{len({x['day'] for x in s})} measured sessions of the SIP delay; {MIN_DELAY_SESSIONS} are required")
    return [float(x["seconds_after_window"]) for x in s]


def delay_on(day: str, sample: list[float]) -> float:
    """The session's delay, drawn from the measured ones. The draw depends on the day alone, so
    it is the same in whatever stretch the day is computed."""
    return sample[int(np.random.default_rng([20261222, date.fromisoformat(day).toordinal()]).integers(len(sample)))]


# ---------------------------------------------------------------- one session

class Source:
    """What the study reads, for one stretch of sessions."""

    def __init__(self, client: Client, broker_get, first: str, last: str, funds=frozenset(), log=print):
        self.client = client
        start = (date.fromisoformat(first) - timedelta(days=50)).isoformat()
        end = (date.fromisoformat(last) + timedelta(days=7)).isoformat()
        cal = broker_get(f"/v2/calendar?start={start}&end={end}")
        self.days = [c["date"] for c in cal]
        self.close = {c["date"]: (int(c["close"][:2]) * 60 + int(c["close"][3:]) - 570) * 60.0 for c in cal}
        self.who = SD.Identity(SD.actions(client, SD.GONE, start, end), SD.actions(client, SD.SPLITS, start, end))
        names, self.unnamed = SD.candidates(broker_get("/v2/assets?asset_class=us_equity"), self.who.departed)
        names = sorted(names - set(funds))
        parts = self.fan([names[i:i + 200] for i in range(0, len(names), 200)], lambda x: SD.bars(client, x, start, last, "1Day", "sip"))
        self.daily = {s: {r["t"][:10]: r for r in rs} for p in parts for s, rs in p.items()}
        self.open5: dict[tuple[str, str], dict[str, float]] = {}
        log(f"{first}..{last}: {len(self.daily)} tickers, {client.requests} requests", flush=True)

    @staticmethod
    def fan(jobs, work) -> list:
        with ThreadPoolExecutor(WORKERS) as pool:
            return list(pool.map(work, jobs))

    def before(self, day: str) -> list[str]:
        i = self.days.index(day)
        if i < SD.LOOKBACK:
            raise I.MissingData(f"{day}: fewer than {SD.LOOKBACK} earlier sessions")
        return self.days[i - SD.LOOKBACK:i]

    def eligible(self, day: str) -> dict[str, float]:
        """{ticker: ATR} from the 14 earlier sessions, in today's shares."""
        back, out = self.before(day), {}
        for s in self.daily:
            b = self.who.past(lambda t, d: self.daily.get(t, {}).get(d), s, day, back)
            if len(b) < SD.LOOKBACK or b[-1]["c"] <= SD.MIN_PRICE or sum(x["v"] for x in b) / len(b) < SD.MIN_VOLUME:
                continue
            tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b, b[1:])]
            if sum(tr) / len(tr) > SD.MIN_ATR:
                out[s] = sum(tr) / len(tr)
        return out

    def opening(self, day: str, feed: str, names: list[str]) -> dict[str, float]:
        """{ticker: shares of the 09:30-09:35 bar}; each (day, ticker) is read once."""
        have = self.open5.setdefault((day, feed), {})
        want = sorted(set(names) - set(have))
        if want:
            t = D.rfc(day, 0)
            for got in self.fan([want[i:i + 200] for i in range(0, len(want), 200)], lambda x: SD.bars(self.client, x, t, t, "5Min", feed)):
                have.update({s: float(r[0]["v"]) for s, r in got.items()})
            for s in want:
                have.setdefault(s, 0.0)
        return have

    def usual(self, day: str, feed: str, names: list[str]) -> dict[str, float]:
        """Mean opening volume of the 14 earlier sessions, in today's shares."""
        back = self.before(day)
        own = {(s, d): self.who.owner(s, day, d) for s in names for d in back}
        for d in back:
            self.opening(d, feed, sorted({own[s, d] for s in names if own[s, d]}))
        return {s: sum(self.open5[d, feed].get(own[s, d], 0.0) * self.who.shares({s, own[s, d]}, day, d) for d in back if own[s, d]) / len(back) for s in names}

    def tape(self, day: str, s: str, start: float, end: float, feed: str = "sip", lag: float = 0.0) -> I.Tape:
        return D.tape(day, D.rows(self.client, "trades", s, day, start, end, feed), D.rows(self.client, "quotes", s, day, start, end, feed), lag)

    def next_day(self, day: str, s: str):
        """The next session of the same company, or None: never a guess that it is worthless."""
        i = self.days.index(day)
        if i + 1 >= len(self.days):
            return None
        n = self.days[i + 1]
        new = next((x for x, v in self.who.before.items() for d, old in v if old == s and day < d <= n), s)
        k = self.tape(n, new, 0, self.close[n])
        return k if len(k.t) and len(k.qt) else None


def orders(src: Source, day: str, version: str, delay: float | None, equity: float) -> tuple[list[I.Order], list[dict], dict]:
    feed = "iex" if version == "B" else "sip"
    atr = src.eligible(day)
    names = sorted(atr)
    sent = SENT_B if version == "B" else I.WINDOW + float(delay)
    seen = I.WINDOW + BAR_B if version == "B" else sent
    now, usual, sip = src.opening(day, feed, names), src.usual(day, feed, names), src.usual(day, "sip", names)
    stocks = {s: I.Stock(atr[s], usual[s], sip[s], None, (now[s], seen)) for s in names}
    top, _ = I.shortlist(stocks, sent)
    lag = 0.0 if version == "B" else sent - I.WINDOW                 # B: the source's stamp is IEX's own; C: everything is late
    for (_, s), k in zip(top, src.fan([s for _, s in top], lambda s: src.tape(day, s, 0, I.WINDOW, feed, lag))):
        stocks[s].tape = k
    out, no = I.decide(stocks, sent, equity)
    return out, no, {"eligible": len(names), "with_volume": sum(now[s] > 0 for s in names), "unnamed": sorted(set(names) & src.unnamed), "no": dict(Counter(r["reason"] for r in no))}


HALTS: Halts | None = None


def halt_list() -> Halts:
    global HALTS
    if HALTS is None:
        with open(os.path.join(PREREG, "halts.json"), encoding="utf-8") as f:
            HALTS = Halts(json.load(f))
    return HALTS


def official(day: str, symbol: str) -> list[tuple[float, float]]:
    """The official halts of that stock; raises when that day is UNKNOWN."""
    return halt_list().of(day, symbol)


def halts_known(sessions: list[str], day: str, back: int = 20) -> None:
    """Raises unless the halts of ``day`` and of the 20 sessions before it are known. A stock is
    only chosen after 14 full sessions, so an older halt that never ended cannot reach us."""
    i = sessions.index(day)
    if i < back:
        raise I.MissingData(f"{day}: fewer than {back} sessions before it")
    halt_list().whole(sessions[i - back:i + 1])


def tradable(k: I.Tape, halts) -> I.Tape:
    """The tape without the quotes shown while the stock was officially halted."""
    m = np.ones(len(k.qt), bool)
    for a, b in until_it_trades(halts, k.t):
        m &= (k.qt < a) | (k.qt >= b)
    return I.Tape(k.t, k.p, k.s, k.qt[m], k.bid[m], k.ask[m], k.bs[m], k.as_[m], k.seen, k.qseen[m])


def both(o: I.Order, k: I.Tape, fee, close: float, nxt=None, halts=()) -> tuple[I.Result, I.Result]:
    """The order twice: a long silence of the tape is a halt, and it is a quiet open market. The
    tape cannot tell them apart, so the registration must hold under both. An official halt is one in both."""
    halts = until_it_trades(halts, k.t)
    return tuple(I.simulate(o, k, fee, halts, close=close, next_day=nxt, infer=halt) for halt in (True, False))


def play(src: Source, day: str, os_: list[I.Order], fee) -> list[tuple[I.Result, I.Result]]:
    def one(o):
        k, close = src.tape(day, o.symbol, 0, src.close[day]), src.close[day]
        try:
            return both(o, k, fee, close, halts=official(day, o.symbol))
        except I.MissingData as e:
            if "next session is unknown" not in str(e):
                raise
        nxt = src.next_day(day, o.symbol)
        if nxt is None:
            raise I.MissingData(f"{day} {o.symbol}: held overnight and no trade the next session: decide by hand whether it was worthless, and register it")
        after = src.days[src.days.index(day) + 1]
        return both(o, k, fee, close, tradable(nxt, official(after, o.symbol)), official(day, o.symbol))
    return src.fan(os_, one)


def outcome(r: I.Result) -> dict:
    f = lambda xs: [[round(t, 6), n, round(p, 6), round(h, 6)] for t, n, p, h in xs]  # noqa: E731
    return {"status": r.status, "qty": r.qty, "pnl": r.pnl, "stress": r.stress, "entry_from": r.entry_from, "exit_from": r.exit_from, "bps": r.bps, "planned_risk": r.planned_risk,
            "unprotected": r.unprotected, "reason": r.reason, "carried": r.carried, "entry": f(r.entry), "exit": f(r.exit)}


def row(day: str, o: I.Order, r: tuple[I.Result, I.Result]) -> dict:
    """``quiet``: the same order when a silence is not a halt."""
    return {"day": day, "symbol": o.symbol, "sent": o.sent, "trigger": o.trigger, "limit": o.limit, "atr": round(o.atr, 6), "ordered": o.qty, "x": [None if math.isnan(v) else v for v in o.x],
            **outcome(r[0]), "quiet": outcome(r[1])}


def stretch(src: Source, days: list[str], versions: str, sample: list[float] | None, table: I.Fees | None, busy=market_busy, log=print) -> dict:
    """One row per order. ``table`` None = dry: nothing after the order leaves is read."""
    if table is not None:
        locked()                                                # also for whoever calls this without main()
    out = {"days": days, "versions": versions, "dry": table is None, "orders": {v: [] for v in versions}, "sessions": {v: {} for v in versions}}
    i = src.days.index(days[0])
    for v in versions:
        held = 0.0
        for d in ([src.days[i - 1]] if table is not None and i > SD.LOOKBACK else []) + days:
            if busy():
                raise SystemExit("reached market hours: stopped so the paper session keeps its quota")
            os_, _, info = orders(src, d, v, delay_on(d, sample) if sample else 900.0, EQUITY - held)
            held = 0.0
            rows = [{"day": d, "symbol": o.symbol, "sent": o.sent, "ordered": o.qty} for o in os_]
            if table is not None:
                halts_known(src.days, d)
                rows = [row(d, o, r) for o, r in zip(os_, play(src, d, os_, table.on(d)))]
                held = sum(max(r["carried"], r["quiet"]["carried"]) for r in rows)      # the same orders under both
            if d in days:
                out["orders"][v] += rows
                out["sessions"][v][d] = info
        log(f"{v} {days[0]}..{days[-1]}: {len(out['orders'][v])} orders, {src.client.requests} requests", flush=True)
    return out


# ---------------------------------------------------------------- the judgement

def join(parts: list[dict], calendar: list[str]) -> dict:
    """{version: (sessions, rows)}; every session of the version's years exactly once."""
    out = {}
    for v in "BC":
        rows, seen = [], []
        for p in parts:
            if p["dry"]:
                raise I.MissingData("a dry stretch has no outcomes")
            if v in p["versions"]:
                seen += p["days"]
                rows += p["orders"][v]
        want = [d for d in calendar if TRAIN[v][0] <= d <= JUDGE[1]]
        if sorted(seen) != want:
            raise I.MissingData(f"{v}: {len(set(want) - set(seen))} sessions missing, {len(seen) - len(set(seen))} computed twice")
        out[v] = sorted(rows, key=lambda r: (r["day"], r["sent"], r["symbol"]))
    return out


def judge(data: dict, calendar: list[str], draws: int = 10_000) -> dict:
    """The 16 registered tests, once. The verdict itself belongs to trading/evidence.py."""
    locked()
    claim("stocks-in-play")
    days = [d for d in calendar if JUDGE[0] <= d <= JUDGE[1]]
    num, W, p, info = {d: i for i, d in enumerate(days)}, I.draws(len(days), draws), {}, {}
    records = {}
    for v, name, rows in ((v, name, rows if name is None else [{**r, **r[name]} for r in rows]) for v, rows in data.items() for name in (None, "quiet")):
        tag = f":{name}" if name else ""
        last_train = max((d for d in calendar if d <= TRAIN[v][1]), default="")
        done = [r for r in rows if r["qty"]]
        tr = [r for r in done if r["day"] <= TRAIN[v][1] and not (r["day"] == last_train and r["reason"] == "forced_overnight")]
        te = [r for r in done if r["day"] in num]
        X = lambda rs: np.array([[math.nan if a is None else a for a in r["x"]] for r in rs], float)  # noqa: E731
        y, day = np.array([r["bps"] for r in te]), np.array([num[r["day"]] for r in te])
        usd, stress = np.array([r["pnl"] for r in te]), np.array([r["stress"] for r in te])
        daily = np.bincount(day, weights=usd, minlength=len(days)) / EQUITY
        doubled = np.bincount(day, weights=usd - stress, minlength=len(days)) / EQUITY
        tests = {v: I.daily_test(daily, W)}
        for k, (s, chosen) in I.scores(X(tr), np.array([r["bps"] for r in tr]), X(te)).items():
            r = I.rank_test(s, chosen, y, day, len(days), W)
            tests[f"{v}:{k}"], info[f"{v}:{k}" + tag] = r["p"], r
        if not all(math.isfinite(q) for q in tests.values()):
            raise I.MissingData(f"{v}{tag}: a test without a number")
        p |= {k: max(q, p.get(k, 0.0)) for k, q in tests.items()}   # a test is as good as its worse assumption
        value = sum(n * q for r in te for _, n, q, _ in r["entry"])
        info[v + tag] = {"trained_on": len(tr), "trades": len(te), "net_bps_of_value": float(usd.sum() / value * 1e4), "without": I.without(np.array(days), [r["symbol"] for r in te], daily * EQUITY, usd)}
        rec = {"id": f"stocks-in-play:{v}", "developer": "claude", "equity_basis": "constant", "daily_returns": {"values": {d: float(a) for d, a in zip(days, daily)}},
                      "trades": [[r["day"] + "T09:35:00", r["day"] + "T16:00:00", 1, r["qty"], r["entry"][0][2], r["exit"][0][2], r["pnl"], r["pnl"] / r["planned_risk"], r["reason"]] for r in te],
                      "fills": [{k: r[k] for k in ("entry", "exit", "entry_from", "exit_from")} for r in te],
                      "stressed_costs_x2": {"mean_daily_bps": float(doubled.mean() * 1e4)}}
        if name is None:
            records[v] = rec
        else:
            records[v]["variants"] = {name: rec}
    return {"tests": I.holm(p), "info": info, "records": records}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["dry", "collect", "judge"])
    ap.add_argument("--first")
    ap.add_argument("--last")
    ap.add_argument("--versions", default="BC")
    ap.add_argument("--parts", nargs="*", default=[])
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd != "dry":
        locked()                                                # before anything is read
    with open(os.path.join(PREREG, "nyse-2016-2026.json"), encoding="utf-8") as f:
        off = set(json.load(f)["holidays"])
    d0, calendar = date(2016, 1, 4), []
    while d0 <= date.fromisoformat(JUDGE[1]):
        if d0.weekday() < 5 and d0.isoformat() not in off:
            calendar.append(d0.isoformat())
        d0 += timedelta(days=1)
    if a.cmd == "judge":
        if os.path.exists(os.path.join(PREREG, "stocks-in-play.result.json")):
            raise SystemExit("this registration has already been judged")
        parts = []
        for p in a.parts:
            with open(p, encoding="utf-8") as f:
                parts.append(json.load(f))
        r = judge(join(parts, calendar), calendar)
    else:
        if market_busy():
            raise SystemExit("market hours: the paper session keeps its quota")
        from .fills import read_only
        from .paper import AlpacaPaper, _http
        key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
        broker = AlpacaPaper(key, secret, http=read_only(_http))
        days = [d for d in calendar if a.first <= d <= a.last]
        src = Source(Client(key, secret), lambda p: broker._call("GET", p), days[0], days[-1])
        dry = a.cmd == "dry"
        r = stretch(src, days, a.versions, None if dry else delays(), None if dry else fees())
        r["requests"] = src.client.requests
        for v in a.versions:
            s = r["sessions"][v].values()
            print(f"{v}: {len(days)} sessions, {len(r['orders'][v])} orders, eligible {np.mean([x['eligible'] for x in s]):.0f} a day, with opening volume {np.mean([x['with_volume'] for x in s]):.0f}")
        print(f"{r['requests']} requests, {r['requests'] / len(days):.0f} a session" + (". Nothing after the orders was read." if dry else ""))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(r, f, separators=(",", ":"), default=float)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
