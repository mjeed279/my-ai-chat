"""What earns the words ``whole``, ``ours`` and ``measured`` in the record of ``asof_record.py``.

A local model for review, with made-up answers only: it asks nobody anything, writes no record, and ``paper.py`` knows nothing of
it. Each function gets what was sent and what came back, and either gives the evidence or raises ``Bad`` with the reason, whatever
shape the broker's answer has: a whole list is refused for one row that is not in the shape described here. Nothing
is completed or guessed; whoever writes a record later puts False where ``Bad`` was raised.

whole     One list, read page by page (``Page``). Every page asks the same question (account, symbol, list, from, to, limit), was
          sent after the end of that time and after the answer before it, and was answered in full. That a page is shorter than the
          limit we asked for is NOT the end: the server may have a limit of its own that it does not tell. The end is
            by "id"    (the next page starts behind the id of the last row): an empty page;
            by "time"  (the next page starts behind a time, so rows of one instant could be lost between two pages): each page
                       starts before the last row of the one before and shows again all that it has to. The end is a page with
                       nothing new that is shorter than another page of the same list. So it was not cut, provided that the
                       server's limit did not shrink in between. When every page has the same length, nothing is known.
ours      One order of the broker. Its client id was saved before it was sent, once, and the broker confirmed that id with this
          very order id. A leg has no such line: it is ours when the broker lists it under an order that is. An order that took the
          place of another needs both: its own line, and that the two name each other and the other one is ours. So an order of ours
          that somebody else moved is not ours. Two orders or two lines with one client id, or two lines with one order id: none of
          them is. An order that was confirmed and is not in the list, or one whose fate is not known: ``Bad``, the list is not to
          be relied on.
measured  The largest difference between the bot's clock and the clock that stamps the executions, from the executions themselves:
          a fill happened after its order was sent and before the first answer that showed it, both by the bot's clock. No other
          time of the broker can be given here, a header of the answer neither: another layer may have written it. The stamp is
          taken to be as coarse as it is written, zeros at its end not counted, and to be rounded either way.

What stays open: that a list was read after its end does not say that the broker had entered everything by then, and between two
fills the clocks are assumed not to jump and come back; ``gap`` is how long that is believed, and no value for it is proposed here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .asof_record import Bad, text, utc


@dataclass(frozen=True)
class Ask:
    """One question to one list; the same for all its pages."""
    source: str
    account: str
    symbol: str
    began: datetime
    ended: datetime
    limit: int


@dataclass(frozen=True)
class Page:
    ask: Ask
    cursor: str | None         # None: the first page. By "id": an id; by "time": a time, rows after it are asked for
    sent: datetime             # by the bot's clock, as ``ended`` of the question
    received: datetime | None  # None: the answer did not come or did not end
    status: int | None
    rows: list | None          # each with at least id, ts and symbol, as the broker gave them


def whole(ask: Ask, pages: list[Page], by: str) -> list[dict]:
    """Every row of the list, each once, or ``Bad``."""
    if by not in ("id", "time"):
        raise ValueError("by: id or time")
    for name in (ask.source, ask.account, ask.symbol):
        text(name)
    if not pages:
        raise Bad("nothing was asked")
    seen: dict[str, dict] = {}
    last, before = None, ask.ended         # the last row so far; when the answer before came
    for i, p in enumerate(pages):
        if p.ask != ask:
            raise Bad("a page of another question")
        if p.status != 200 or p.received is None or not isinstance(p.rows, list):
            raise Bad("a page without a full answer")
        if not before <= p.sent <= p.received:
            raise Bad("asked before the end of the time, or before the answer it goes on from")
        before = p.received
        if len(p.rows) > ask.limit:
            raise Bad("more rows than were asked for")
        since = ask.began
        if i == 0:
            if p.cursor is not None:
                raise Bad("the first page does not start at the beginning")
        elif last is None:
            raise Bad("a page after the end")
        elif by == "id":
            if p.cursor != last["id"]:
                raise Bad("a page does not go on where the one before ended")
        else:
            since = max(since, utc(p.cursor))
            if not since < utc(last["ts"]):
                raise Bad("a page does not reach back to the one before")
        new, here, at = [], set(), None
        for r in p.rows:
            if not isinstance(r, dict) or r.get("symbol") != ask.symbol:
                raise Bad("a row of another symbol")
            name, ts = text(r.get("id")), utc(r.get("ts"))
            if not since <= ts <= ask.ended:
                raise Bad("a row from outside the time that was asked for")
            if at is not None and ts < at:
                raise Bad("rows out of order")
            if name in here:
                raise Bad("a row twice in one page")
            if name in seen and (by == "id" or seen[name] != r):
                raise Bad("a row came again" if by == "id" else "a row changed between two pages")
            here.add(name)
            at = ts
            if name not in seen:
                new.append(r)
        if by == "id" and last is not None and p.rows and utc(p.rows[0]["ts"]) < utc(last["ts"]):
            raise Bad("rows out of order")
        if by == "time" and i and any(utc(r["ts"]) > since and k not in here for k, r in seen.items()):
            raise Bad("a row is gone that has to come again")
        if not new:
            if i != len(pages) - 1:
                raise Bad("a page after the end")
            if p.rows and len(p.rows) >= max(len(q.rows) for q in pages):
                raise Bad("the last page may have been cut")
            return list(seen.values())
        seen.update((r["id"], r) for r in new)
        last = p.rows[-1]
    raise Bad("the end was not reached")


@dataclass(frozen=True)
class Sent:
    """One line of what the bot saved about an order: the first three before it was sent, the rest from the answer."""
    client: str
    symbol: str
    saved: datetime
    sent: datetime
    order: str | None          # the broker's id for this client id, in its answer to the order or to the question after it
    refused: bool = False      # the broker said that it did not take it


def listed(x, what: str) -> list:
    if not isinstance(x, list):
        raise Bad(f"{what}: no list")
    return x


def ours(orders: list[dict], journal: list[Sent]) -> dict[str, bool]:
    """{order id: is it ours}, legs included, or ``Bad``. ``orders``: the whole list as the broker nests it
    (id, client_order_id, symbol, replaces, replaced_by, legs)."""
    rows: dict[str, dict] = {}
    parent: dict[str, str] = {}
    todo = [(o, None) for o in listed(orders, "orders")]
    for o, above in todo:                  # grows while it is read
        if not isinstance(o, dict):
            raise Bad("an order that is none")
        name = text(o.get("id"))
        if name in rows:
            raise Bad("an order is listed twice")
        rows[name] = o
        for k in ("client_order_id", "replaces", "replaced_by"):
            if o.get(k) is not None:       # an order without one is somebody else's, or was never moved
                text(o[k])
        text(o.get("symbol"))
        if above:
            parent[name] = above
        todo += [(x, name) for x in ([] if o.get("legs") is None else listed(o["legs"], "legs"))]
    times = lambda xs: {x: xs.count(x) for x in set(xs)}  # noqa: E731
    clients, lines = times([o.get("client_order_id") for o in rows.values()]), times([s.client for s in journal])
    confirmed = times([s.order for s in journal if s.order is not None])
    for s in journal:
        text(s.client)
        if s.refused is not False:
            if s.refused is not True or s.order is not None or s.client in clients:
                raise Bad("an order both refused and taken")
        elif s.order is None:
            raise Bad("an order whose fate is not known")
        elif s.order not in rows:
            raise Bad("an order that was confirmed is not in the list")
    line = {s.order: s for s in journal if s.order is not None}

    def saved(name: str) -> bool:
        s, o = line.get(name), rows[name]
        return s is not None and confirmed[name] == lines[s.client] == clients.get(s.client) == 1 \
            and o.get("client_order_id") == s.client and o.get("symbol") == s.symbol and s.saved <= s.sent

    def own(name: str) -> bool:
        path = set()
        while name not in path:
            path.add(name)
            o = rows[name]
            if clients[o.get("client_order_id")] != 1:
                return False
            old = o.get("replaces")
            if old:
                if not saved(name) or old not in rows or rows[old].get("replaced_by") != name or rows[old].get("symbol") != o.get("symbol"):
                    return False
                name = old
            elif name in parent:
                if name in line or rows[parent[name]].get("symbol") != o.get("symbol"):
                    return False
                name = parent[name]
            else:
                return saved(name)
        return False                       # they replace each other in a circle
    return {name: own(name) for name in rows}


@dataclass(frozen=True)
class Clocks:
    began: datetime            # by the bot's clock
    ended: datetime
    skew: float                # seconds


def grain(ts: str) -> timedelta:
    """How coarse a stamp is, by the digits it is written with: "05Z" and "05.000Z" 1 s, "05.120Z" 0.01 s."""
    digits = re.search(r"\.(\d+)", ts)
    n = len(digits[1].rstrip("0")) if digits else 0
    return timedelta(seconds=10.0 ** -min(n, 6))


def measured(fills: list[dict], sent: dict[str, datetime], seen: dict[str, datetime], width: timedelta, gap: timedelta) -> Clocks:
    """``fills``: id, order, ts, as the broker gave them. ``sent``: {order id: when it was sent; for a leg, its parent};
    ``seen``: {fill id: when the first answer that showed it had come}. ``width``: a fill that is known less exactly measures
    nothing, but it still has to agree. ``gap``: the longest time between two that measure."""
    used, near = [], []
    for f in listed(fills, "fills"):
        if not isinstance(f, dict):
            raise Bad("a fill that is none")
        a, b, ts = sent.get(text(f.get("order"))), seen.get(text(f.get("id"))), utc(f.get("ts"))
        if a is None or b is None:
            continue
        if not a <= b:
            raise Bad("the bot's clock went back")
        low, high = ts - b - grain(f["ts"]), ts - a + grain(f["ts"])        # the broker's clock less the bot's lies between them
        near.append(max(low, -high, timedelta(0)))                          # so it is at least this far from 0
        if high - low <= width:
            used.append((a, b, max(-low, high)))                            # and at most this far
    if not used:
        raise Bad("no fill that measures the clocks")
    used.sort()
    end = used[0][1]
    for a, b, _ in used:
        if a - end > gap:
            raise Bad("too long between two fills that measure")
        end = max(end, b)
    skew = max(far for *_, far in used)
    if max(near) > skew:
        raise Bad("a fill shows a larger difference")
    return Clocks(used[0][0], end, skew.total_seconds())
