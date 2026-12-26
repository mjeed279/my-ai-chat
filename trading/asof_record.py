"""The record that ``asof.py`` judges from: its contract, and a reader that never fills a gap.

A local model for review, with made-up records only: nothing writes such a record yet, and ``paper.py`` knows nothing of it.
One file holds one day. Every line is a JSON object with ``"v": 1``, a ``kind``, and exactly the fields of that kind:

  run        run, account, began                                 one process of the bot. ``run`` is new for every attempt, a restart too
  decision   run, n, symbol, account, at, told                   ``n`` counts the decisions of that run from 0; the id is "run:n"
  read       decision, account, run, symbol, began, ended, filled, fallback      the reference of ``asof.Read``, one line per decision
  clock      run, bot, broker, began, ended, skew, measured      what stamped the bot's times and the broker's, and the largest
                                                                 difference in seconds that was measured between them from began to ended
  position   account, symbol, edge, at, qty, source              the broker's own; edge: "start" or "end". Holding nothing is said: 0
  fills      account, symbol, began, ended, source, whole, rows  rows: id, order, ts, qty, symbol
  orders     account, symbol, began, ended, source, whole, rows  rows: id, qty, symbol, ours; qty: what was filled, signed
  events     account, symbol, began, ended, source, whole, rows  everything else that moved shares (the list in ``asof.py``);
                                                                 one row, whatever it holds, and nothing in that scope is judged
  close      record, day, lines, decisions, last                 the last line, once: which record this is, the day in New York,
                                                                 how many lines stand before it, how many decisions, and for every
                                                                 run its last ``n``, null for a run that decided nothing

Times are UTC and say so ("Z" or "+00:00"). Quantities are numbers, signed; never text, never a truth value.

Whoever records a list writes the account it asked and the symbol and times it asked for; each row has the symbol that the
broker gave. The reader compares them with the decision's. It never takes a label from the decision to complete the evidence.
``ours`` is the recorder's word, from its own order ids, and ``whole`` its word that every page was read.

A line that says the same as another one (same fields and values) counts once. Two that share a name and differ are both no
evidence: which one is right is not guessed. A damaged line spoils what it names: that decision, that run, that account and symbol. When it
does not even name that, it is counted in ``unread``: it may have contradicted any of the lines that are judged. ``skipped``
counts the numbers missing between the decisions of a run.

Every decision keeps its verdict, to look for faults. Only ``certified`` may be used as evidence or as a sign of readiness:
the decisions that are "proven" in a file without a flaw. Any line unread, damaged or contradicted, any number skipped, any read
without its decision, any decision of another day, and nothing of that file is certified; ``flaws`` says what was found.

A file cut off after a whole line shows it by its closing line alone. It has to be there once (a second one is a flaw even when it
says the same), as the last line, and to say what the reader counts and what the caller asked for: ``day`` and ``record`` come from
whoever opens the file, never from the file. ``lines`` counts what was written, so a line that is there twice counts twice and one
that cannot be read counts too; ``decisions`` counts each id once. Empty lines are none.

Two things are kept apart. ``flaws`` is about the file: is all of it here, as it was written. Whether the evidence was enough at its
source (``whole``, ``ours``, ``measured``) is in the verdicts: a file without a flaw proves nothing about that, and the other way round.
This finds damage, not a forger; the digests of ``capture.py`` and the seal are not part of it.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .asof import Decision, Fill, Read, Scope, judge

VERSION = 1
NY = ZoneInfo("America/New_York")
FIELDS = {
    "run": {"run", "account", "began"},
    "decision": {"run", "n", "symbol", "account", "at", "told"},
    "read": {"decision", "account", "run", "symbol", "began", "ended", "filled", "fallback"},
    "clock": {"run", "bot", "broker", "began", "ended", "skew", "measured"},
    "position": {"account", "symbol", "edge", "at", "qty", "source"},
    "fills": {"account", "symbol", "began", "ended", "source", "whole", "rows"},
    "orders": {"account", "symbol", "began", "ended", "source", "whole", "rows"},
    "events": {"account", "symbol", "began", "ended", "source", "whole", "rows"},
    "close": {"record", "day", "lines", "decisions", "last"},
}
NAMES = {"run": ("run",), "decision": ("run", "n"), "read": ("decision",), "clock": ("run",), "position": ("account", "symbol", "edge"),
         "fills": ("account", "symbol"), "orders": ("account", "symbol"), "events": ("account", "symbol")}
LISTS = ("fills", "orders", "events")
TWICE = "\0twice"                          # a field given twice in one object: no kind has this one, so the line is damaged


class Bad(ValueError):
    """Why a decision cannot be judged."""


def once(pairs) -> dict:
    out = dict(pairs)
    return out if len(out) == len(pairs) else {**out, TWICE: None}


def text(x) -> str:
    if not isinstance(x, str) or not x.strip():
        raise Bad("a name that is none")
    return x


def number(x) -> float:
    try:
        if type(x) in (int, float) and math.isfinite(x):
            return float(x)
    except OverflowError:                  # a whole number of hundreds of digits
        pass
    raise Bad("a quantity that is none")


def utc(x) -> datetime:
    """Without an offset it is not known whose hour it is; another one than UTC is not in the contract."""
    try:
        t = datetime.fromisoformat(x)
    except (TypeError, ValueError):
        raise Bad("a time that is none") from None
    if t.utcoffset() != timedelta(0):
        raise Bad("a time that is not said to be UTC")
    return t


def fields(row, want: set, what: str) -> dict:
    if not isinstance(row, dict) or row.keys() != want:
        raise Bad(f"{what}: fields missing or unknown")
    return row


class Book:
    """The lines by kind and name. ``get`` gives the one line of that name, or says why there is none to rely on."""

    def __init__(self, lines):
        self.rows: dict[tuple, dict[str, dict]] = {}       # (kind, name...) -> {its text in one fixed form: the line}
        self.closes: list[tuple[int, dict]] = []           # (how many lines stand before it, the line)
        self.lines = self.unread = 0
        for line in lines:
            if not line.strip():
                continue
            self.lines += 1
            try:
                row = json.loads(line, object_pairs_hook=once)
                kind = row["kind"]
                if kind == "close":
                    self.closes.append((self.lines - 1, row))
                    continue
                name = tuple(row[k] for k in NAMES[kind])
                if not all(type(x) is int and x >= 0 if k == "n" else isinstance(x, str) and x.strip() for k, x in zip(NAMES[kind], name)):
                    raise ValueError
                self.rows.setdefault((kind, *name), {})[json.dumps(row, sort_keys=True)] = row
            except (ValueError, KeyError, TypeError, RecursionError):        # not JSON, not UTF-8, no kind, no name
                self.unread += 1

    def get(self, kind: str, *name) -> dict:
        same = list(self.rows.get((kind, *name), {}).values())
        if not same:
            raise Bad(f"{kind}: not recorded")
        if len(same) > 1:
            raise Bad(f"{kind}: recorded twice, not the same")
        if type(same[0].get("v")) is not int or same[0]["v"] != VERSION:
            raise Bad(f"{kind}: another version of the record")
        return fields(same[0], FIELDS[kind] | {"v", "kind"}, kind)

    def flaws(self) -> list[str]:
        """Every name that has no line to rely on, whether a decision asks for it or not."""
        out = []
        for key in self.rows:
            try:
                self.get(*key)
            except Bad as e:
                out.append(f"{e} ({', '.join(map(str, key[1:]))})")
        return sorted(out)


def scope_of(book: Book, account: str, symbol: str) -> tuple[Scope, list[Fill], dict]:
    """From the broker's side of the record alone. The times of every list have to hold both positions."""
    start, end = (book.get("position", account, symbol, e) for e in ("start", "end"))
    lists = {k: book.get(k, account, symbol) for k in LISTS}
    began, ended = utc(start["at"]), utc(end["at"])
    for x in (start, end, *lists.values()):
        text(x["source"])
    for kind, x in lists.items():
        if not (utc(x["began"]) <= began and ended <= utc(x["ended"])):
            raise Bad(f"{kind}: does not reach from one position to the other")
        if x["whole"] is not True:
            raise Bad(f"{kind}: not known to be whole")
        if not isinstance(x["rows"], list):
            raise Bad(f"{kind}: no list")
    if lists["events"]["rows"]:
        raise Bad("events: shares moved without an order")
    fills = []
    for r in lists["fills"]["rows"]:
        fields(r, {"id", "order", "ts", "qty", "symbol"}, "a fill")
        fills.append(Fill(text(r["id"]), text(r["order"]), utc(r["ts"]), number(r["qty"]), text(r["symbol"]), account))
    final, foreign = {}, 0
    for r in lists["orders"]["rows"]:
        fields(r, {"id", "qty", "symbol", "ours"}, "an order")
        if text(r["id"]) in final:
            raise Bad("an order is listed twice")
        if r["symbol"] != symbol:
            raise Bad("an order in another symbol")
        final[r["id"]] = number(r["qty"])
        foreign += r["ours"] is not True
    return Scope(symbol, account, began, ended, number(start["qty"]), number(end["qty"]), True, foreign), fills, final


def judge_one(book: Book, run: str, n: int) -> tuple[str, str]:
    try:
        d, process, clock = book.get("decision", run, n), book.get("run", run), book.get("clock", run)
        me = Decision(f"{run}:{n}", text(d["symbol"]), text(d["account"]), run, utc(d["at"]), number(d["told"]))
        if process["account"] != me.account:
            raise Bad("run: another account")
        r = book.get("read", me.id)
        if r["filled"] is not None and not isinstance(r["filled"], dict):
            raise Bad("read: no quantities")
        filled = None if r["filled"] is None else {text(k): number(q) for k, q in r["filled"].items()}
        read = Read(r["decision"], text(r["account"]), text(r["run"]), utc(r["began"]), utc(r["ended"]), filled, text(r["symbol"]), r["fallback"])
        if not utc(process["began"]) <= read.began:
            raise Bad("run: began after the read")
        text(clock["bot"]), text(clock["broker"])
        if clock["measured"] is not True:
            raise Bad("clock: the difference was not measured")
        if not (utc(clock["began"]) <= read.began and me.at <= utc(clock["ended"])):
            raise Bad("clock: measured at another time")
        skew = number(clock["skew"])
        if not 0 <= skew <= 86_400:
            raise Bad("clock: a difference that cannot be")
        scope, fills, final = scope_of(book, me.account, me.symbol)
    except Bad as e:
        return "unproven", str(e)
    try:
        return judge(me, read, fills, final, scope, timedelta(seconds=skew))
    except OverflowError:                  # a time at the edge of the calendar, moved by the clocks' difference
        return "unproven", "a time that cannot be reckoned with"


def open_end(book: Book, day: str, record: str, seen: dict[str, set]) -> list[str]:
    """Why the closing line does not show that the file is whole. ``seen``: the numbers of the decisions of every run named in it."""
    if len(book.closes) != 1:
        return [f"close: {'not recorded' if not book.closes else 'recorded more than once'}"]
    before, row = book.closes[0]
    if before != book.lines - 1:
        return ["close: not the last line"]
    want = {"v": VERSION, "kind": "close", "record": record, "day": day, "lines": before, "decisions": sum(map(len, seen.values())),
            "last": {run: max(ns, default=None) for run, ns in seen.items()}}
    if row.keys() != want.keys():
        return ["close: fields missing or unknown"]
    same = lambda a, b: json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)  # noqa: E731  (in Python 1 == True == 1.0)
    return [f"close: another {k}" for k in want if not same(row[k], want[k])]


def on(row: dict, day: str) -> bool:
    """A time that is none belongs to no other day: its decision is unproven by itself."""
    try:
        return utc(row.get("at")).astimezone(NY).date().isoformat() == day
    except Bad:
        return True
    except OverflowError:
        return False


def review(lines, day: str, record: str) -> dict:
    """``lines``: of one day's record, text or bytes; ``day`` ("2026-12-28") and ``record``: which one the caller means to read.
    Every decision named in it gets its verdict, whatever became of the others."""
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("day: YYYY-MM-DD")
    text(record)
    book = Book(lines)
    asked = sorted(k[1:] for k in book.rows if k[0] == "decision")
    known = {f"{run}:{n}" for run, n in asked}
    seen: dict[str, set] = {k[1]: set() for k in book.rows if k[0] in ("run", "clock")}
    for run, n in asked:
        seen.setdefault(run, set()).add(n)
    verdicts = {f"{run}:{n}": judge_one(book, run, n) for run, n in asked}
    skipped = sum(max(ns) + 1 - len(ns) for ns in seen.values() if ns)
    alone = sum(k[0] == "read" and k[1] not in known for k in book.rows)
    other = sum(not all(on(row, day) for row in rows.values()) for k, rows in book.rows.items() if k[0] == "decision")
    flaws = [f"{what}: {n}" for what, n in (("lines unread", book.unread), ("decisions skipped", skipped), ("reads without a decision", alone),
                                              ("decisions of another day", other)) if n] + book.flaws() + open_end(book, day, record, seen)
    return {"verdicts": verdicts, "counts": dict(Counter(v for v, _ in verdicts.values())), "unread": book.unread, "skipped": skipped,
            "reads_without_decision": alone, "flaws": flaws, "certified": [] if flaws else [d for d, (v, _) in verdicts.items() if v == "proven"]}
