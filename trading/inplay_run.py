"""The stocks-in-play study on market data: downloader, runner and judge.

    dry      selection and orders only: coverage, request cost, orders a day. No fill, no price
             after the order leaves. Allowed before the lock.
    collect  simulates one stretch of sessions. Refused until the registration is locked.
    judge    joins the stretches, trains, runs the 16 tests once and writes the record that
             trading/evidence.py reads. Refused until locked, and refused a second time.
    env      writes the system, the processor's instructions, Python and all package versions of this
             machine for the lock; ``locked`` refuses any other. Run it on the runner that will judge.

The lock (trading/prereg/stocks-in-play.lock.json) holds the hash of every file the result
depends on and names the public comment that approves exactly those files (trading/gate.py). Every way to an
outcome asks for it, and a judgement first takes its tag in the repository, once.

Every session starts with the same equity, less what a forced overnight position still holds,
so stretches can be computed apart. Each one repeats the session before it for that value. A stretch is
saved after every session: when market hours or a crash stop it, go on from the next day in a new file.

Each part names the sha256 of every answer it read, and of its own rows. The judged record carries that of
the lock, the code, the data and the approval. The judgement is taken only after everything it needs was
checked, because a crash after the tag costs the only permission there is.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import threading
import urllib.parse
from importlib import metadata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta

import numpy as np

from . import inplay as I
from . import inplay_data as D
from . import scanner_data as SD
from .alpaca_data import next_token
from .flow import Client, market_busy
from .evidence import CLAIMS, is_real, load, ratios
from .halts import Halts, until_it_trades
from .gate import NotLocked, claim, digest_of, reviewed, write_json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PREREG = os.path.join(ROOT, "trading", "prereg")
FROZEN = ("trading/inplay.py", "trading/inplay_data.py", "trading/inplay_run.py", "trading/scanner_data.py", "trading/flow.py", "trading/opportunity.py", "trading/alpaca_data.py",
          "trading/guard.py", "trading/requirements-ml.txt", "trading/prereg/stocks-in-play.json", "trading/prereg/fees.json", "trading/prereg/stocks-in-play.delay.json",
          "trading/prereg/unnamed.json", "trading/prereg/halts.json", "trading/halts.py", "trading/gate.py", "trading/evidence.py", "trading/confirm.py", "trading/metrics.py", "trading/research.py",
          "trading/sizing.py", "trading/prereg/nyse-2016-2026.json", "trading/__init__.py", "trading/strategies/__init__.py", "trading/strategies/noise.py", "trading/backtest.py", "trading/costs.py", "trading/data.py",
          "trading/fills.py", "trading/models.py", "trading/paper.py", "trading/risk.py", "trading/strategy.py", "trading/prereg/stocks-in-play.env.json", ".github/workflows/batch2.yml",
          "trading/atomic.py", "trading/exposure.py", "trading/hours.py", "trading/live_guard.py", "trading/public.py", "trading/pulse.py", "trading/run_journal.py", "trading/sealed.py", "trading/trials.json", "trading/prereg/nyse-2027-2028.json")
EQUITY = 100_000.0
SENT_B = I.WINDOW + 5.0            # IEX bars of 21 stocks had arrived 3.0 s after the window on 2026-12-22
BAR_B = 3.0
TRAIN = {"B": ("2020-08-17", "2023-12-29"), "C": ("2016-01-26", "2023-12-29")}
JUDGE = ("2024-01-02", "2026-12-21")
MIN_DELAY_SESSIONS = 5
ATR_RANGES = 14                    # a true range needs the close before it: 14 of them need 15 daily bars
BACK = ATR_RANGES + 1
MAX_JUMP = 2.7                     # overnight, after known splits: beyond it nobody can tell a split from a price
SPLITS, NEAR = (.5, 2.0), .1       # nor within a tenth of these, the most common splits
TESTS = 16                         # what this study adds to trading/trials.json, whatever its result
MAX_UNKNOWN = 0.02                 # of a session's eligible stocks (missing_data_policy of the registration)
WORKERS = 8


# ---------------------------------------------------------------- the lock

def digest(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def machine() -> dict[str, str]:
    """What the numbers may depend on below Python: the system, its C library and mathematics, the kind of
    processor and the instructions that numpy really uses on it (``NPY_DISABLE_CPU_FEATURES`` and
    ``OPENBLAS_CORETYPE`` can hold two processors to the same ones). The build of GitHub's image changes
    every week without any of these changing: it is not compared by name, but ``arithmetic`` compares its results."""
    try:
        names = platform.freedesktop_os_release()
    except OSError:
        names = {}
    from numpy._core._multiarray_umath import __cpu_features__ as cpu
    return {"os": f"{names.get('ID', platform.system())} {names.get('VERSION_ID', platform.release())}".lower(), "os-libc": " ".join(platform.libc_ver()), "os-machine": platform.machine(),
            "cpu-features": " ".join(sorted(k for k, on in cpu.items() if on)), "cpu-blas": os.environ.get("OPENBLAS_CORETYPE", "its own choice"), "cpu-arithmetic": arithmetic()}


def arithmetic() -> str:
    """A fingerprint of what this machine computes, to the last bit: the kinds of calculation that the study
    is made of, on fixed numbers. Two machines that agree here may differ in name; two that do not are not the same."""
    rng = np.random.default_rng(20261222)
    X, y = rng.standard_normal((400, 24)), rng.standard_normal(400)
    parts = [X, X.T @ X, np.linalg.solve(X.T @ X + 10 * np.eye(24), X.T @ y), np.exp(X), np.log(np.abs(X)), np.sqrt(np.abs(X)), np.abs(X) ** 1.7, np.tanh(X), X.sum(0), X.mean(1), X.std(0),
             np.cumsum(y), np.quantile(y, [.05, .5, .95]), np.array([math.exp(v) + math.log(abs(v)) + math.erf(v) for v in y])]
    return hashlib.sha256(b"".join(np.ascontiguousarray(p).tobytes() for p in parts)).hexdigest()


def environment() -> dict[str, str]:
    """The machine, Python and every installed package, those nobody asked for by name too."""
    return {**machine(), "python": platform.python_version(), **{str(d.metadata["Name"]).lower().replace("_", "-"): d.version for d in metadata.distributions() if d.metadata["Name"]}}


def locked(root: str = ROOT) -> dict:
    """The lock, if it is complete, reviewed by somebody else, and nothing changed since, with the
    fingerprints a result has to carry."""
    path = os.path.join(root, "trading", "prereg", "stocks-in-play.lock.json")
    if not os.path.exists(path):
        raise NotLocked("not locked: no outcome may be computed")
    with open(path, "rb") as f:
        raw = f.read()
    k = json.loads(raw)
    if set(k.get("sha256", {})) != set(FROZEN):
        raise NotLocked("not locked: the list of files is not the registered one")
    bad = [p for p, h in k["sha256"].items() if not os.path.exists(os.path.join(root, p)) or digest(os.path.join(root, p)) != h]
    if bad:
        raise NotLocked(f"changed after the lock: {bad}")
    with open(os.path.join(root, "trading", "prereg", "stocks-in-play.env.json"), encoding="utf-8") as f:
        want, here = json.load(f), environment()
    if want != here:
        raise NotLocked(f"not the locked packages or machine: {sorted(p for p in {*want, *here} if want.get(p) != here.get(p))[:10]}")
    with open(os.path.join(root, "trading", "trials.json"), encoding="utf-8") as f:
        n = sum(int(e["configs"]) * len(e["symbols"]) for e in json.load(f)["trials"] if e.get("id") == "stocks-in-play")
    if n < TESTS:
        raise NotLocked(f"not locked: trading/trials.json counts {n} trials of stocks-in-play, not {TESTS}")
    body, _ = reviewed(k, "stocks-in-play")
    return {**k, "names": {"lock_sha256": hashlib.sha256(raw).hexdigest(), "code_sha256": digest_of(k["sha256"]),
                           "approval": {"comment": k["review"]["comment"], "sha256": hashlib.sha256(body.encode()).hexdigest()}}}


_OPEN = None


def permitted() -> None:
    """``locked()``, asked once by a process: for what is called for every order."""
    global _OPEN
    if _OPEN is not locked:
        locked()
        _OPEN = locked


def fees(path: str = os.path.join(PREREG, "fees.json")) -> I.Fees:
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if d.get("verified") is not True:
        raise I.MissingData("the fee table is not verified against the published notices")
    return I.Fees([tuple(x) for x in d["sec_usd_per_million"]], [tuple(x) for x in d["taf_per_share"]], d["verified_through"])


def delays(path: str = os.path.join(PREREG, "stocks-in-play.delay.json")) -> list[float]:
    with open(path, encoding="utf-8") as f:
        s = json.load(f)["sessions"]
    days = [date.fromisoformat(x["day"]).isoformat() for x in s]
    if len(set(days)) != len(days):
        raise I.MissingData("a session of the SIP delay was entered twice")
    if len(days) < MIN_DELAY_SESSIONS:
        raise I.MissingData(f"{len(days)} measured sessions of the SIP delay; {MIN_DELAY_SESSIONS} are required")
    return [valid_delay(x["seconds_after_window"]) for x in s]


def valid_delay(x) -> float:
    """Seconds after the window; the free plan cannot have been early, nor later than the last entry."""
    if type(x) not in (int, float) or not math.isfinite(x) or not 0 < x < I.CLOSE - 1800 - I.WINDOW:
        raise I.MissingData(f"a SIP delay of {x!r} s cannot be")
    return float(x)


def delay_on(day: str, sample: list[float]) -> float:
    """The session's delay, drawn from the measured ones. The draw depends on the day alone, so
    it is the same in whatever stretch the day is computed."""
    return sample[int(np.random.default_rng([20261222, date.fromisoformat(day).toordinal()]).integers(len(sample)))]


# ---------------------------------------------------------------- one session

class Reader:
    """The client, which stops before the first request in market hours, and which remembers what it was
    told: the source may correct its history later, and then the fingerprint says so."""

    def __init__(self, client: Client, busy=market_busy):
        self.client, self.busy, self.answers, self.lock = client, busy, {}, threading.Lock()

    @property
    def requests(self) -> int:
        return self.client.requests

    def keep(self, name: str, answer):
        h = hashlib.sha256(json.dumps(answer, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.lock:
            self.answers[name] = h
        return answer

    def get(self, url: str) -> dict:
        if self.busy():
            raise SystemExit("reached market hours: stopped so the paper session keeps its quota")
        return self.keep(url, self.client.get(url))


class Source:
    """What the study reads, for one stretch of sessions."""

    def __init__(self, client: Client, broker_get, first: str, last: str, funds=frozenset(), log=print, busy=market_busy):
        self.client = client = Reader(client, busy)
        ask, broker_get = broker_get, lambda path: client.keep(path, ask(path))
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
        seen = [d for d in self.days if d <= last]           # what the tape denies, or shows and nobody announced: no history across that day
        self.doubt = {"splits": self.who.check_splits(self.daily), "renames": self.who.check_renames(self.daily), "breaks": self.who.check_breaks(self.daily, seen), "stocks": len(self.who.doubtful)}
        self.open5: dict[tuple[str, str], dict[str, float]] = {}
        log(f"{first}..{last}: {len(self.daily)} tickers, {client.requests} requests", flush=True)

    @staticmethod
    def fan(jobs, work) -> list:
        with ThreadPoolExecutor(WORKERS) as pool:
            return list(pool.map(work, jobs))

    def before(self, day: str, n: int = SD.LOOKBACK) -> list[str]:
        i = self.days.index(day)
        if i < n:
            raise I.MissingData(f"{day}: fewer than {n} earlier sessions")
        return self.days[i - n:i]

    def eligible(self, day: str) -> dict[str, float]:
        """{ticker: ATR} from earlier sessions, in today's shares: price and volume of the last 14, and 14
        true ranges, the first of which needs the close of a 15th."""
        back, out = self.before(day, BACK), {}
        for s in self.daily:
            b = self.who.past(lambda t, d: self.daily.get(t, {}).get(d), s, day, back)
            if len(b) < BACK or b[-1]["c"] <= SD.MIN_PRICE or sum(x["v"] for x in b[-SD.LOOKBACK:]) / SD.LOOKBACK < SD.MIN_VOLUME:
                continue
            tr = [max(x["h"] - x["l"], abs(x["h"] - p["c"]), abs(x["l"] - p["c"])) for p, x in zip(b, b[1:])]
            if sum(tr) / len(tr) > SD.MIN_ATR:
                out[s] = sum(tr) / len(tr)
        if not out:
            raise I.MissingData(f"{day}: not one eligible stock: the daily bars are missing")
        return out

    def traded(self, day: str, feed: str, names: list[str]) -> set[str]:
        """Which of them have a trade in 09:30-09:35 that should have made a bar."""
        out, seen, page = set(), set(), {"symbols": ",".join(names), "start": D.rfc(day, 0), "end": D.rfc(day, I.WINDOW - 1e-3), "feed": feed, "limit": 10000, "asof": "-"}
        while True:
            got = self.client.get("https://data.alpaca.markets/v2/stocks/trades?" + urllib.parse.urlencode(page))
            out |= {s for s, rs in (got.get("trades") or {}).items() if any(D.valid(r.get("c")) for r in rs)}
            token = next_token(got, seen)
            if not token:
                return out
            page["page_token"] = token

    def opening(self, day: str, feed: str, names: list[str]) -> dict[str, float]:
        """{ticker: shares of the 09:30-09:35 bar}; each (day, ticker) is read once. No bar is a zero only
        when the tape of those minutes shows no trade either. Otherwise the volume is unknown (NaN)."""
        have = self.open5.setdefault((day, feed), {})
        want = sorted(set(names) - set(have))
        if want:
            t = D.rfc(day, 0)
            for got in self.fan([want[i:i + 200] for i in range(0, len(want), 200)], lambda x: SD.bars(self.client, x, t, t, "5Min", feed)):
                have.update({s: float(r[0]["v"]) for s, r in got.items()})
            if not have:
                raise I.MissingData(f"{day}: not one {feed} opening bar for {len(want)} stocks: the data is missing")
            none = [s for s in want if s not in have]
            lost = set().union(*self.fan([none[i:i + 200] for i in range(0, len(none), 200)], lambda x: self.traded(day, feed, x)))
            have.update({s: math.nan if s in lost else 0.0 for s in none})
        return have

    def usual(self, day: str, feed: str, names: list[str]) -> dict[str, float]:
        """Mean opening volume of the 14 earlier sessions, in today's shares; NaN when one is unknown."""
        back = self.before(day)
        own = {(s, d): self.who.owner(s, day, d) for s in names for d in back}
        for d in back:
            self.opening(d, feed, sorted({own[s, d] for s in names if own[s, d]}))
        return {s: sum(self.open5[d, feed][own[s, d]] * self.who.shares({s, own[s, d]}, day, d) if own[s, d] else math.nan for d in back) / len(back) for s in names}

    def tape(self, day: str, s: str, start: float, end: float, feed: str = "sip", lag: float = 0.0) -> I.Tape:
        return D.tape(day, D.rows(self.client, "trades", s, day, start, end, feed), D.rows(self.client, "quotes", s, day, start, end, feed), lag)

    def next_day(self, day: str, s: str) -> tuple[I.Tape, str, str] | None:
        """(tape, session, ticker) of the same company the next session, or None: never a guess that it is
        worthless, and never the tape of another company that took over the ticker. The tape is in shares of
        ``day``, the ones we hold: after a 1:10 reverse split a price of 500 is 50 for each of them."""
        i = self.days.index(day)
        if i + 1 >= len(self.days):
            return None
        n = self.days[i + 1]
        new = next((x for x, v in self.who.before.items() for d, old in v if old == s and day < d <= n), None)
        if new is None and any(day < d <= n for d in self.who.ended.get(s, ())):
            return None
        k = self.tape(n, new or s, 0, self.close[n])
        if not len(k.t) or not len(k.qt):
            return None
        f = self.who.shares({s, new or s}, n, day)              # shares of that session for one of ours
        if not (math.isfinite(f) and f > 0):
            raise I.MissingData(f"{n} {s}: a split of {f!r}")
        if f != 1:
            k = I.Tape(k.t, k.p * f, k.s / f, k.qt, k.bid * f, k.ask * f, k.bs / f, k.as_ / f, k.seen, k.qseen)
        return k, n, new or s


def orders(src: Source, day: str, version: str, delay: float | None, equity: float) -> tuple[list[I.Order], list[dict], dict]:
    feed = "iex" if version == "B" else "sip"
    atr = src.eligible(day)
    names = sorted(atr)
    sent = SENT_B if version == "B" else I.WINDOW + valid_delay(delay)
    seen = I.WINDOW + BAR_B if version == "B" else sent
    now, usual, sip = src.opening(day, feed, names), src.usual(day, feed, names), src.usual(day, "sip", names)
    dark = [s for s in names if not math.isfinite(now[s] + usual[s] + sip[s])]
    if len(dark) > MAX_UNKNOWN * len(names):
        raise I.MissingData(f"{day}: opening volumes unknown for {len(dark)} of {len(names)} eligible stocks")
    names = sorted(set(names) - set(dark))
    stocks = {s: I.Stock(atr[s], usual[s], sip[s], None, (now[s], seen)) for s in names}
    top, _ = I.shortlist(stocks, sent)
    lag = 0.0 if version == "B" else sent - I.WINDOW                 # B: the source's stamp is IEX's own; C: everything is late
    for (_, s), k in zip(top, src.fan([s for _, s in top], lambda s: src.tape(day, s, 0, I.WINDOW, feed, lag))):
        stocks[s].tape = k
    out, no = I.decide(stocks, sent, equity)
    no += [{"symbol": s, "reason": "opening_volume_unknown"} for s in dark]
    return out, no, {"orders": len(out), "eligible": len(atr), "with_volume": sum(now[s] > 0 for s in names), "unnamed": sorted(set(names) & src.unnamed), "no": dict(Counter(r["reason"] for r in no))}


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


def both(o: I.Order, k: I.Tape, fee, close: float, nxt=None, halts=(), next_close: float = I.CLOSE) -> tuple[I.Result, I.Result]:
    """The order twice: a long silence of the tape is a halt, and it is a quiet open market. The
    tape cannot tell them apart, so the registration must hold under both. An official halt is one in both."""
    permitted()
    halts = until_it_trades(halts, k.t)
    return tuple(I.simulate(o, k, fee, halts, close=close, next_day=nxt, infer=halt, next_close=next_close) for halt in (True, False))


def play(src: Source, day: str, os_: list[I.Order], fee) -> list[tuple[I.Result, I.Result, str, bool]]:
    """The two results of each order, the session after it, and whether the tapes it was simulated on hold a
    long silence: only then can the two results differ."""
    permitted()
    after = next((d for d in src.days if d > day), "")

    def one(o):
        k, close = src.tape(day, o.symbol, 0, src.close[day]), src.close[day]
        silent = bool(I.infer_halts(k.t, end=close))
        try:
            return *both(o, k, fee, close, halts=official(day, o.symbol)), after, silent
        except I.MissingData as e:
            if "next session is unknown" not in str(e):
                raise
        nxt = src.next_day(day, o.symbol)
        if nxt is None:
            raise I.MissingData(f"{day} {o.symbol}: held overnight and no trade the next session: decide by hand whether it was worthless, and register it")
        jump = float(nxt[0].p[0] / k.p[-1])
        if not 1 / MAX_JUMP < jump < MAX_JUMP or any(abs(jump / x - 1) <= NEAR for x in SPLITS):                   # a split the source did not report would be a profit out of nothing
            raise I.MissingData(f"{day} {o.symbol}: held overnight and the next price is {jump:.2f} times the last: decide by hand whether it was a split, and register it")
        tape, then, name = nxt                                  # its own session: name, halts and closing time of that day
        return *both(o, k, fee, close, tradable(tape, official(then, name)), official(day, o.symbol), src.close[then]), then, silent or bool(I.infer_halts(tape.t, end=src.close[then]))
    return src.fan(os_, one)


def outcome(r: I.Result) -> dict:
    at = lambda t: None if math.isnan(t) else t  # noqa: E731
    f = lambda xs: [[round(t, 6), n, round(p, 6), round(h, 6)] for t, n, p, h in xs]  # noqa: E731
    return {"status": r.status, "qty": r.qty, "pnl": r.pnl, "stress": r.stress, "entry_from": at(r.entry_from), "exit_from": at(r.exit_from), "bps": r.bps, "planned_risk": r.planned_risk,
            "unprotected": r.unprotected, "reason": r.reason, "carried": r.carried, "entry": f(r.entry), "exit": f(r.exit)}


def row(day: str, o: I.Order, r: tuple[I.Result, I.Result, str, bool]) -> dict:
    """``quiet``: the same order when a silence is not a halt. ``after``: the next session."""
    return {"day": day, "after": r[2], "silence": r[3], "symbol": o.symbol, "sent": o.sent, "trigger": o.trigger, "limit": o.limit, "atr": round(o.atr, 6), "ordered": o.qty, "x": [None if math.isnan(v) else v for v in o.x],
            **outcome(r[0]), "quiet": outcome(r[1])}


def rows_sha(p: dict) -> str:
    """The fingerprint of a part's own rows: a file cut short or edited is not the one that was computed."""
    return hashlib.sha256(json.dumps([p["days"], p["versions"], p["dry"], p["orders"], p["sessions"], p["data_sha256"]], sort_keys=True, separators=(",", ":"), default=float).encode()).hexdigest()


def stretch(src: Source, days: list[str], versions: str, sample: list[float] | None, table: I.Fees | None, busy=market_busy, log=print, save=None) -> dict:
    """One row per order. ``table`` None = dry: nothing after the order leaves is read. ``save`` gets the
    whole sessions done so far, after each of them."""
    if table is not None:
        locked()                                                # also for whoever calls this without main()
    if not days:
        raise I.MissingData("no session in that period")
    src.client.busy = busy                                      # before every request, not only between sessions
    out = {"days": [], "versions": versions, "dry": table is None, "orders": {v: [] for v in versions}, "sessions": {v: {} for v in versions}}
    i, held = src.days.index(days[0]), dict.fromkeys(versions, 0.0)
    for d in ([src.days[i - 1]] if table is not None and i > BACK else []) + days:
        done = {}
        for v in versions:
            os_, _, info = orders(src, d, v, delay_on(d, sample) if sample else 900.0, EQUITY - held[v])
            held[v] = 0.0
            rows = [{"day": d, "symbol": o.symbol, "sent": o.sent, "ordered": o.qty} for o in os_]
            if table is not None:
                halts_known(src.days, d)
                rows = [row(d, o, r) for o, r in zip(os_, play(src, d, os_, table.on(d)))]
                held[v] = sum(max(r["carried"], r["quiet"]["carried"]) for r in rows)      # the same orders under both
            done[v] = rows, info
        if d in days:
            for v, (rows, info) in done.items():
                out["orders"][v] += rows
                out["sessions"][v][d] = info
            out["days"].append(d)
            out["data_sha256"] = digest_of(dict(src.client.answers))
            out["rows_sha256"] = rows_sha(out)
            if save:
                save(out)
    log(f"{versions} {days[0]}..{days[-1]}: {sum(map(len, out['orders'].values()))} orders, {src.client.requests} requests", flush=True)
    return out


# ---------------------------------------------------------------- the judgement

def whole_row(r: dict) -> bool:
    """Is every figure of a filled order there under both readings, and does it add up?"""
    for x in (r, r["quiet"]):
        if type(x["qty"]) is not int or x["qty"] < 0 or (x["qty"] == 0) != (x["status"] in ("not_triggered", "not_filled")) or x["qty"] > r["ordered"]:
            return False
        if x["qty"] and not (all(is_real(x[k]) for k in ("pnl", "stress", "bps", "planned_risk", "unprotected", "carried", "entry_from", "exit_from")) and x["planned_risk"] > 0 and x["reason"]
                             and all(sum(f[1] for f in x[k]) == x["qty"] and all(len(f) == 4 and all(map(is_real, f)) for f in x[k]) for k in ("entry", "exit"))):
            return False
    if type(r["silence"]) is not bool or not r["silence"] and any(r[k] != v for k, v in r["quiet"].items()):
        return False                                            # nothing to read in two ways, and yet two results
    return len(r["x"]) == len(I.FEATURES) and all(v is None or is_real(v) for v in r["x"])


def join(parts: list[dict], calendar: list[str]) -> dict:
    """{version: rows}; every session of the version's years exactly once, and each with the orders it had."""
    out = {}
    for p in parts:
        if p["dry"]:
            raise I.MissingData("a dry stretch has no outcomes")
        if p.get("rows_sha256") != rows_sha(p):
            raise I.MissingData(f"the part of {(p['days'] or ['no day'])[0]} is not what was computed")
    for v in "BC":
        rows, seen = [], []
        for p in (p for p in parts if v in p["versions"]):
            seen += p["days"]
            rows += p["orders"][v]
            for d in p["days"]:
                info, here = p["sessions"][v].get(d) or {}, [r for r in p["orders"][v] if r["day"] == d]
                if not info.get("eligible") or info.get("orders") != len(here) or len({r["symbol"] for r in here}) != len(here):
                    raise I.MissingData(f"{v} {d}: {len(here)} orders in the file, {info.get('orders')} were sent, {info.get('eligible')} eligible stocks")
                try:
                    bad = [r["symbol"] for r in here if not whole_row(r)]
                except (KeyError, TypeError) as e:
                    raise I.MissingData(f"{v} {d}: an order without {e}") from None
                if bad:
                    raise I.MissingData(f"{v} {d}: incomplete results of {bad[:5]}")
        want = [d for d in calendar if TRAIN[v][0] <= d <= JUDGE[1]]
        if sorted(seen) != want:
            raise I.MissingData(f"{v}: {len(set(want) - set(seen))} sessions missing, {len(seen) - len(set(seen))} computed twice")
        if len(rows) != sum(len(p["orders"][v]) for p in parts if v in p["versions"]) or {r["day"] for r in rows} - set(want):
            raise I.MissingData(f"{v}: orders of a session nobody computed")
        out[v] = sorted(rows, key=lambda r: (r["day"], r["sent"], r["symbol"]))
    return out


def readings(data: dict):
    """(version, name of the assumption, its filled training trades, its filled judged trades)"""
    for v, rows in data.items():
        for name in (None, "quiet"):
            done = [r for r in (rows if name is None else [{**r, **r[name]} for r in rows]) if r["qty"]]
            yield v, name, done


def split(v: str, done: list[dict], calendar: list[str]) -> tuple[list[dict], list[dict]]:
    last_train = max((d for d in calendar if d <= TRAIN[v][1]), default="")
    return ([r for r in done if r["day"] <= TRAIN[v][1] and not (r["day"] == last_train and r["reason"] in ("forced_overnight", I.WORTHLESS))],
            [r for r in done if JUDGE[0] <= r["day"] <= JUDGE[1]])


def table_of(rs: list[dict]) -> np.ndarray:
    return np.array([[math.nan if a is None else a for a in r["x"]] for r in rs], float).reshape(len(rs), len(I.FEATURES))


def ready(data: dict, calendar: list[str], sources: dict[str, str] | None) -> None:
    """Everything the judgement will need, looked at before its tag is taken. Of the judged years it reads
    only that there are filled trades; the models are fitted on the training years alone."""
    if set(data) != set("BC") or not sources:
        raise I.MissingData("not both versions, or parts without the fingerprints of their data")
    if not [d for d in calendar if JUDGE[0] <= d <= JUDGE[1]]:
        raise I.MissingData("no judged session")
    for v, name, done in readings(data):
        tr, te = split(v, done, calendar)
        if not te:
            raise I.MissingData(f"{v}{name or ''}: not one filled trade in the judged years: there is nothing to judge")
        if any(not whole_row(r) for r in done if name is None) or any(I.NEXT_DAY <= r["exit"][-1][0] and not r["after"] for r in done):
            raise I.MissingData(f"{v}: incomplete results")
        X, y = table_of(tr), np.array([r["bps"] for r in tr], float)
        I.check_training(X, y)
        for kind in ("ridge", "logistic"):
            I.Model(kind, X, y)


def stamp(r: dict, seconds: float) -> str:
    """New York wall time of a moment of that order, in the next session when it was carried there."""
    day, s = (r["after"], seconds - I.NEXT_DAY) if seconds >= I.NEXT_DAY else (r["day"], seconds)
    return (datetime.fromisoformat(f"{day}T09:30:00") + timedelta(seconds=round(s, 6))).isoformat()


def as_trade(r: dict) -> list:
    """The times are those of the first and the last fill, the prices the averages of all."""
    mean = lambda k: sum(n * p for _, n, p, _ in r[k]) / r["qty"]  # noqa: E731
    return [stamp(r, r["entry"][0][0]), stamp(r, r["exit"][-1][0]), 1, r["qty"], mean("entry"), mean("exit"), r["pnl"], r["pnl"] / r["planned_risk"], r["reason"]]


def judge(data: dict, calendar: list[str], sources: dict[str, str] | None = None, draws: int = 10_000) -> dict:
    """The 16 registered tests, once. The verdict itself belongs to trading/evidence.py. ``sources``:
    {part: the fingerprint of what it read}."""
    names = locked()["names"]
    ready(data, calendar, sources)
    names = {**names, "data_sha256": digest_of(sources), "commit": claim("stocks-in-play")}
    days = [d for d in calendar if JUDGE[0] <= d <= JUDGE[1]]
    num, W, p, info = {d: i for i, d in enumerate(days)}, I.draws(len(days), draws), {}, {}
    records, sent = {}, {v: [r for r in rows if r["day"] in num] for v, rows in data.items()}
    place = {v: {(r["day"], r["symbol"]): i for i, r in enumerate(rows)} for v, rows in sent.items()}
    for v, name, done in readings(data):
        tag = f":{name}" if name else ""
        tr, te = split(v, done, calendar)
        y, day = np.array([r["bps"] for r in te]), np.array([num[r["day"]] for r in te])
        usd, stress = np.array([r["pnl"] for r in te]), np.array([r["stress"] for r in te])
        daily = np.bincount(day, weights=usd, minlength=len(days)) / EQUITY
        doubled = np.bincount(day, weights=usd - stress, minlength=len(days)) / EQUITY
        tests = {v: I.daily_test(daily, W)}
        for k, (s, chosen) in I.scores(table_of(tr), np.array([r["bps"] for r in tr]), table_of(te)).items():
            r = I.rank_test(s, chosen, y, day, len(days), W)
            tests[f"{v}:{k}"], info[f"{v}:{k}" + tag] = r["p"], r
        if not all(math.isfinite(q) for q in tests.values()):
            raise I.MissingData(f"{v}{tag}: a test without a number")
        p |= {k: max(q, p.get(k, 0.0)) for k, q in tests.items()}   # a test is as good as its worse assumption
        value = sum(n * q for r in te for _, n, q, _ in r["entry"])
        info[v + tag] = {"trained_on": len(tr), "trades": len(te), "net_bps_of_value": float(usd.sum() / value * 1e4), "without": I.without(np.array(days), [r["symbol"] for r in te], daily * EQUITY, usd)}
        m = ratios([float(a) for a in daily], [r["pnl"] for r in te])
        rec = {"id": f"stocks-in-play:{v}", "developer": "claude", "equity_basis": "constant", **names, "main": {k: m[k] for k in CLAIMS}, "daily_returns": {"values": {d: float(a) for d, a in zip(days, daily)}},
               "assumption": name or "halt", "order_of": [place[v][r["day"], r["symbol"]] for r in te], "trades": [as_trade(r) for r in te],
               "fills": [{k: r[k] for k in ("entry", "exit", "entry_from", "exit_from")} for r in te],
               "stressed_costs_x2": {"mean_daily_bps": float(doubled.mean() * 1e4)}}
        if name is None:
            records[v] = {**rec, "orders": [[f"{r['day']} {r['symbol']}", r["day"], r["ordered"], r["limit"], r["silence"]] for r in sent[v]]}
        else:
            records[v]["variants"] = {name: rec}
    return {"tests": I.holm(p), "info": info, "records": records, "sources": sources}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["dry", "collect", "judge", "env"])
    ap.add_argument("--first")
    ap.add_argument("--last")
    ap.add_argument("--versions", default="BC")
    ap.add_argument("--parts", nargs="*", default=[])
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd not in ("dry", "env"):
        locked()                                                # before anything is read
    if os.path.exists(a.out):                                   # an earlier part, a registered file: nothing is written over
        raise SystemExit(f"{a.out} exists already: name another file")
    if not os.path.isdir(os.path.dirname(os.path.abspath(a.out))):
        raise SystemExit(f"no folder for {a.out}")              # found out now, not after the only judgement
    if a.cmd == "env":
        write_json(a.out, environment(), indent=1, sort_keys=True)
        return 0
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
        parts = [load(p) for p in a.parts]
        r = judge(join(parts, calendar), calendar, {f"{x['versions']} {x['days'][0]}..{x['days'][-1]}": x["data_sha256"] for x in parts})
    else:
        days = [d for d in calendar if (a.first or "9") <= d <= (a.last or "")]
        if not days or a.first < calendar[0] or a.last > calendar[-1] or not a.versions or set(a.versions) - set("BC") or len(set(a.versions)) != len(a.versions):
            raise SystemExit(f"no sessions from {a.first} to {a.last} for versions {a.versions!r}: give --first and --last inside {calendar[0]}..{calendar[-1]}")
        if market_busy():
            raise SystemExit("market hours: the paper session keeps its quota")
        from .fills import read_only
        from .paper import AlpacaPaper, _http
        key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
        broker = AlpacaPaper(key, secret, http=read_only(_http))
        src = Source(Client(key, secret), lambda p: broker._call("GET", p), days[0], days[-1])
        dry = a.cmd == "dry"
        r = stretch(src, days, a.versions, None if dry else delays(), None if dry else fees(), save=lambda x: write_json(a.out, x, separators=(",", ":")))
        r["requests"] = src.client.requests
        for v in a.versions:
            s = r["sessions"][v].values()
            print(f"{v}: {len(days)} sessions, {len(r['orders'][v])} orders, eligible {np.mean([x['eligible'] for x in s]):.0f} a day, with opening volume {np.mean([x['with_volume'] for x in s]):.0f}")
        print(f"{r['requests']} requests, {r['requests'] / len(days):.0f} a session" + (". Nothing after the orders was read." if dry else ""))
    write_json(a.out, r, separators=(",", ":"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
