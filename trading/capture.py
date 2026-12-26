"""What the bot received, written down as it came, and its decisions made again from that alone.

IEX's history cannot say what a session decided on: it is read later, and it misses minutes. This record can. It is a
local simulation so far: nothing in the bot, a workflow or a session uses it, and no order depends on it.

``attach`` listens to a ``Runner`` from outside: every answer of the feed (all its bars, in its order, with the moment asked
for and the moment it came), the warm-up, and every live question to the strategy with the position it was told and the
answer it gave. ``replay`` feeds the same answers through the runner's own warm-up, correction and filter in the same order.
Four results are kept apart, and none stands for another:

  inputs      "complete" only when the record is whole and was made by this code with this configuration;
  scope       how much of the trading day the record covers, and how the run ended. A whole file of ten minutes is "part":
              it says nothing about the day. "whole": the run reached the session's end by itself, and every minute was
              asked about in the minute after it. That is no word about the feed: ``ever_came`` counts the minutes whose finished
              bar came at any time of the run, ``in_time`` those whose bar was there while an entry on it was still allowed;
  decisions   "match" or "differ", about the decisions recorded and no others. "unknown" whenever the inputs are not complete.
              Without a single decision never a match: "no_decisions" on a whole day, "unknown" on a part of one;
  outside     ``compare``: the bars received against another source, as counts. Without it the bot vouches for itself.

A line is the digest of (the digest before it + its own text) and the text; the first tells code and configuration, the last
how many there were. So a line that is lost, moved, changed or cut off shows. This finds damage, not a forger: who can write the
file can write a whole one. Authenticity is the seal's business (``sealed.py``), and the raw record holds positions: it must
never be uploaded unsealed.

The trading thread only puts a reference into memory; another thread writes. When that one fails or falls behind, the record
ends without its last line and the bot goes on: recording may lose the evidence, never a decision, a stop or a second.

Not shown by it: that the position the strategy was told was the true one, what became of a signal (lateness, risk, blocks,
orders), and minutes the bot did not ask about. One record is one process, not a day.
"""

from __future__ import annotations

import functools
import hashlib
import json
import platform
import queue
import threading
from datetime import datetime, time, timedelta
from pathlib import Path

from .hours import close_time
from .live_guard import finite, price
from .models import Bar, Position
from .paper import Runner

MOST_WAITING = 5_000                       # answers and decisions not yet written: far more than a session's worst minutes
BACKWARDS = timedelta(seconds=5)           # a machine's clock may be corrected by a little
NEAR_BPS = 2.0
MINUTE = timedelta(minutes=1)
FLAT = timedelta(minutes=5)                # the runner closes out and stops asking this long before the close
ENDS = ("session_end", "handoff", "emergency_stop")          # what the runner says itself; anything else is "stopped"
SELF = Path(__file__).resolve().parent


def code_id(root: Path = SELF) -> str:
    """Every source file of the engine, and the Python that runs it. Coarse on purpose: replay on the recorded commit."""
    h = hashlib.sha256(".".join(platform.python_version_tuple()[:2]).encode())
    for f in sorted(root.rglob("*.py")):
        h.update(f"\n{f.relative_to(root).as_posix()}\n{hashlib.sha256(f.read_bytes()).hexdigest()}".encode())
    return h.hexdigest()


def config_id(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()


def plain(x):
    if isinstance(x, Bar):
        return [x.symbol, x.ts.isoformat(), x.open, x.high, x.low, x.close, x.volume]
    if isinstance(x, datetime):
        return x.isoformat()
    raise TypeError(type(x).__name__)


def bar(row) -> Bar:
    return Bar(row[0], datetime.fromisoformat(row[1]), *row[2:])


def link(before: str, text: str) -> str:
    return hashlib.sha256((before + text).encode()).hexdigest()


class Recorder:
    """``write(line)`` may block or raise: it is called on a thread of its own."""

    def __init__(self, write, cfg: dict, code: str | None = None):
        self.write, self.broken, self.n, self.live, self.warming = write, None, 0, False, False
        self.waiting: queue.Queue = queue.Queue(MOST_WAITING)
        self.thread = threading.Thread(target=self._work, name="capture", daemon=True)
        self.put("start", code=code or code_id(), config=config_id(cfg))
        self.thread.start()

    def put(self, kind: str, **what) -> None:
        """From the trading thread. Never waits, never raises. After one loss nothing more is taken."""
        if self.broken:
            return
        try:
            self.waiting.put_nowait({"n": self.n, "kind": kind, **what})
            self.n += 1
        except Exception as e:             # noqa: BLE001 whatever it is, the session matters more
            self.broken = f"not recorded: {type(e).__name__}"

    def _work(self) -> None:
        before = ""
        while True:
            row = self.waiting.get()
            if self.broken:                # the file stays without its last line
                return
            try:
                text = json.dumps(row, default=plain, separators=(",", ":"))
                before = link(before, text)
                self.write(f"{before} {text}\n")
            except Exception as e:         # noqa: BLE001
                self.broken = f"not written: {type(e).__name__}"
                return
            if row["kind"] == "end":
                return

    def close(self, seconds: float = 5.0) -> bool:
        """After the session. Is the record whole?"""
        self.put("end")
        self.thread.join(seconds)
        if self.thread.is_alive():
            self.broken = self.broken or "not written in time"
        return not self.broken


class Heard:
    """A strategy whose live answers are recorded. It passes everything else on."""

    def __init__(self, strategy, rec: Recorder):
        self._strategy, self._rec = strategy, rec

    def __getattr__(self, name):
        return getattr(self._strategy, name)

    def on_bar(self, b: Bar, position: Position | None):
        if not self._rec.live:
            return self._strategy.on_bar(b, position)
        told = None if position is None else [position.qty, position.entry_price, position.stop]
        try:
            out = self._strategy.on_bar(b, position)
        except Exception as e:
            self._rec.put("decision", bar=b, told=told, said=type(e).__name__)
            raise
        self._rec.put("decision", bar=b, told=told, said=said(out))
        return out


def said(signals) -> list:
    return [[s.symbol, s.side, s.stop, s.target, s.reason] for s in signals or []]


def attach(r: Runner, rec: Recorder) -> None:
    """Listen to a runner before its ``run``. ``rec.close()`` follows when ``run`` has returned; a process that dies
    leaves a record without its end."""
    feed, warm_up, on_bar, new, run = r.bars_fn, r.warm_up, r.on_bar, r.new_strategy, r.run

    def bars_fn(symbol, start, end):
        try:
            got = feed(symbol, start, end)
        except Exception:
            rec.put("unread", asked=end, came=r.now())
            raise
        got = list(got)
        rec.put("warm" if rec.warming else "bars", asked=end, came=r.now(), bars=tuple(got))
        return got

    @functools.wraps(warm_up)
    def warmed(now_utc):
        rec.warming = True
        try:
            warm_up(now_utc)
        except Exception:
            rec.put("warm_failed")
            raise
        finally:
            rec.warming = False
        rec.put("warmed")

    @functools.wraps(on_bar)
    def asked(bar, live, b=None):
        rec.live = live
        try:
            return on_bar(bar, live, b)
        finally:
            rec.live = False

    @functools.wraps(run)
    def ran(*a, **k):
        try:
            out = run(*a, **k)
        except BaseException:
            rec.put("ran", ended="raised")
            raise
        rec.put("ran", ended=next((e["kind"] for e in reversed(r.events) if e["kind"] in ENDS), "stopped"))
        return out

    r.bars_fn, r.warm_up, r.on_bar, r.run = bars_fn, warmed, asked, ran
    r.new_strategy = lambda: Heard(new(), rec)
    r.strategy = r.new_strategy()


def rows(text: str) -> tuple[list[dict], str | None]:
    """(the lines that hold, why the record is not whole or None)."""
    out, before = [], ""
    *lines, rest = text.split("\n")
    for i, line in enumerate(lines):
        digest, _, body = line.partition(" ")
        if digest != link(before, body):
            return out, f"line {i + 1} is not the one that was written there"
        row = json.loads(body)
        if row["n"] != i or (row["kind"] == "start") != (i == 0) or (out and out[-1]["kind"] == "end"):
            return out, f"line {i + 1} is out of its order"
        out.append(row)
        before = digest
    if rest or not out:
        return out, "the last line is cut off" if rest else "no record"
    return out, None if out[-1]["kind"] == "end" else "the record has no end"


def _backwards(found: list[dict]) -> bool:
    times = [datetime.fromisoformat(x) for r in found if "came" in r for x in (r["asked"], r["came"])]
    return any(b - a < -BACKWARDS for a, b in zip(times, times[1:]))


def scope(found: list[dict], cfg: dict) -> dict:
    """What part of its day a whole record covers. Counts and the kind of end, no time. The close is the calendar's: when
    the exchange closes earlier than that, the day counts as a part."""
    r = Runner(cfg, None, None, log=lambda _: None)
    here = r._local
    polls = [(here(datetime.fromisoformat(x["asked"])), x["bars"]) for x in found if x["kind"] == "bars"]
    day = polls[0][0].date()
    first, flat = datetime.combine(day, time(9, 30)), datetime.combine(day, close_time(day)) - FLAT
    minutes = {first + i * MINUTE for i in range((flat - first) // MINUTE)}
    read = {cut.replace(second=0, microsecond=0) - MINUTE for cut, _ in polls} & minutes
    came: dict[datetime, datetime] = {}    # minute -> when its finished bar was first there: the arrival, not the question
    for x in found:
        if x["kind"] == "bars":
            cut, there = here(datetime.fromisoformat(x["asked"])), here(datetime.fromisoformat(x["came"]))
            for b in map(bar, x["bars"]):
                if b.ts in read and b.ts + MINUTE <= cut:
                    came[b.ts] = min(came.get(b.ts, there), there)
    in_time = sum(there - (t + MINUTE) <= r.max_lateness for t, there in came.items())
    ended = found[-2]["ended"] if found[-2]["kind"] == "ran" else "not said"
    whole = ended == "session_end" and read == minutes
    return {"is": "whole" if whole else "part", "ended": ended, "minutes": len(minutes), "read": len(read),
            "ever_came": len(came), "in_time": in_time}


def _again(found: list[dict], cfg: dict) -> tuple[dict, dict[datetime, Bar], dict[datetime, Bar]]:
    """The runner's own steps on the recorded answers: counts, the last version of each minute, and the version (as it came,
    before the filter cut a wick) that each decision was made on. ``differ``: live bars that it judges otherwise than the bot."""
    answer: list[Bar] = []
    r = Runner(cfg, None, lambda *_: answer, log=lambda _: None)
    n = {"decisions": 0, "differ": 0, "corrected": 0, "unread": 0}
    due: list[Bar] = []                    # passed by the filter, not yet put to the strategy
    latest: dict[datetime, Bar] = {}
    decided: dict[datetime, Bar] = {}
    warm = None
    for x in found:
        kind = x["kind"]
        if kind == "decision":
            want = due.pop(0) if due else None
            n["decisions"] += 1
            told = x["told"] and Position(r.sym, *x["told"][:2], x["told"][2], None, want.ts if want else bar(x["bar"]).ts, 0.0, "book")
            if want is None:
                n["differ"] += 1
                continue
            decided[want.ts] = r.came[want.ts]
            try:
                mine = said(r.strategy.on_bar(want, told))
            except Exception as e:         # noqa: BLE001 the bot's strategy may have raised here too
                mine = type(e).__name__
            n["differ"] += want != bar(x["bar"]) or mine != x["said"]
            continue
        n["differ"] += len(due)            # the bot went on without asking about them
        due = []
        if kind == "unread":
            n["unread"] += 1
        elif kind == "warm":
            warm = x
        elif kind == "warmed":
            if warm is None:
                raise ValueError("a warm-up without its bars")
            answer = [bar(b) for b in warm["bars"]]
            r.warm_up(datetime.fromisoformat(warm["asked"]))
            latest.update(r.came)
            warm = None
        elif kind == "bars":
            if not r.warmed:
                raise ValueError("live bars before a warm-up")
            new, cut = [bar(b) for b in x["bars"]], r._local(datetime.fromisoformat(x["asked"]))
            done = [b for b in new if b.ts + timedelta(minutes=1) <= cut]
            later = lambda b: r.last_ts is None or b.ts > r.last_ts  # noqa: E731
            if any(later(b) for b in done):
                n["corrected"] += bool(r.guarded(r.corrected, new, cut))
            for b in sorted((b for b in done if later(b)), key=lambda b: b.ts):
                r.came[b.ts], r.last_ts = b, b.ts
                due += r.filter.take(b, cut)
            r.hist += due
            latest.update((b.ts, b) for b in done)
    n["differ"] += len(due)
    return n, latest, decided


def replay(text: str, cfg: dict, code: str | None = None) -> dict:
    """``cfg`` and ``code``: what the replay runs with. Counts and reasons only, no price, side or time."""
    try:
        found, why = rows(text)
        if why is None and found[0]["code"] != (code or code_id()):
            why = "recorded by other code"
        if why is None and found[0]["config"] != config_id(cfg):
            why = "recorded with another configuration"
        if why is None and _backwards(found):
            why = "the clock ran backwards"
        if why is None and not any(x["kind"] == "bars" for x in found):
            why = "no live bars were asked for"
        n, covers = (_again(found, cfg)[0], scope(found, cfg)) if why is None else ({}, {})
    except Exception as e:                 # noqa: BLE001 what cannot be read proves nothing
        why = f"cannot be replayed: {type(e).__name__}"
    if why:
        return {"inputs": "incomplete", "why": why, "scope": {"is": "unknown"}, "decisions": "unknown", "outside": "not compared"}
    says = "differ" if n["differ"] else "match" if n["decisions"] else "no_decisions" if covers["is"] == "whole" else "unknown"
    return {"inputs": "complete", "scope": covers, "decisions": says, "counts": n, "outside": "not compared"}


def _count(mine: dict[datetime, Bar], other: dict[datetime, Bar]) -> dict:
    px = lambda b: (b.open, b.high, b.low, b.close)  # noqa: E731
    out = dict.fromkeys(("same", "near", "far", "unusable", "volume_same", "volume_other", "volume_unknown"), 0)
    for t in mine.keys() & other.keys():
        a, b = px(mine[t]), px(other[t])
        if not all(map(price, a + b)):
            out["unusable"] += 1
        else:
            out["same" if a == b else "near" if all(abs(x / y - 1) * 1e4 <= NEAR_BPS for x, y in zip(a, b)) else "far"] += 1
        v, w = mine[t].volume, other[t].volume
        out["volume_unknown" if not finite(v, w) or min(v, w) < 0 else "volume_same" if v == w else "volume_other"] += 1
    return {**out, "only_bot": len(mine.keys() - other.keys())}


def compare(text: str, cfg: dict, history: list[Bar]) -> dict:
    """The bars that the bot received on its day against another source's bars of the same day, twice:

      decided   the version it had when it decided on that minute;
      last      the last version of each minute it received, its warm-up of that day included, and ``only_other``: minutes
                it never received.

    ``revised``: minutes whose version changed after their decision. Prices and volume are counted apart: the volume moves
    the VWAP while every price agrees. ``near``: every price within ``NEAR_BPS``; ``unusable``: a price that is none.
    Counts, no verdict: how much may differ is not settled. Another symbol or a minute given twice is refused."""
    if replay(text, cfg)["inputs"] != "complete":
        raise ValueError("only a complete record is compared")
    found, _ = rows(text)
    live = [x for x in found if x["kind"] == "bars"]
    r = Runner(cfg, None, None, log=lambda _: None)
    first, end = (r._local(datetime.fromisoformat(x["asked"])) for x in (live[0], live[-1]))
    dawn, ended = first.replace(hour=0, minute=0, second=0, microsecond=0), end - MINUTE
    _, latest, decided = _again(found, cfg)
    last = {t: b for t, b in latest.items() if dawn <= t <= ended}
    there = [b for b in history if dawn <= b.ts <= ended]
    if any(b.symbol != r.sym for b in [*history, *last.values(), *decided.values()]):
        raise ValueError("bars of another symbol")
    other = {b.ts: b for b in there}
    if len(other) != len(there):
        raise ValueError("a minute is given twice")
    return {"decided": _count(decided, other), "last": {**_count(last, other), "only_other": len(other.keys() - last.keys())},
            "revised": sum(b != last[t] for t, b in decided.items())}
