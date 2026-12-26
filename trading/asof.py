"""Was the quantity that the strategy was told the true one at the moment of its decision?

A local model for review: nothing calls it, and the record (``capture.py``) does not yet hold what it needs. It judges one
``Decision`` after the day: what the strategy was told, when, about which symbol, in which process and account. Four things that
do not come from the strategy are held against it, and each has to be of that same decision, symbol and account:

  the read     for which decision, which process read the book, when it began and ended, and the broker's own filled quantity of every order in
               that answer. This is the reference: it says which executions the answer already held, without a clock;
  the fills    every single execution of the day, with its order, time and signed quantity;
  the final    signed filled quantity of every order, from the order list after the day: the fills must add up to it;
  the scope    one symbol, from when to when the lists reach, whether they are whole, the broker's own position in that symbol
               at both ends, and the orders of the account in it that are not ours. Without it nothing is judged: that the
               fills add up says only that the listed orders are whole, not that nothing else was held or done.

"proven"    the start and the fills that the answer held add up to what was told, and none came between that answer and the
            decision.
"differs"   the answer held another quantity than was told, or by the time of the decision the account surely did.
"unproven"  everything else, with its reason. That the quantity was equal at some moment while the book was read is no proof:
            it may have changed before the decision. A change that comes back to the same quantity proves nothing either.

The broker stamps the fills and the bot's machine the read and the decision, so ``SKEW`` lies between "before" and "after";
inside it nothing is decided. Only our own orders belong here. ``filled`` is what an order did itself: a moved order that
shows the fills of the one before it has to be corrected first (``paper.own_fills``). One order of somebody else, or a position
at the end that our fills do not explain (closed by hand, a split, an assignment), and no decision of that scope is judged.

Two changes that cancel out leave no trace in the position at the end. Whoever fills a ``Scope`` from a broker may say ``whole``
only after ruling out, in the account's activities of that symbol, everything that moves shares without an order of ours:
orders by hand or from another program, corrections and cancellations of fills, transfers and journals in or out, splits,
share dividends, mergers, spin-offs and symbol changes, exercises and assignments of options, and closing by the broker.
``SKEW`` is an assumption for made-up data, not a measurement; a real use needs a bound that was measured.

``account`` is a label that whoever records gives to one paper account. It is never the account's number: records are public.
A missing label or id matches nothing, not even another missing one.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby

EPS = 1e-6
SKEW = timedelta(seconds=1)


@dataclass(frozen=True)
class Decision:
    id: str
    symbol: str
    account: str
    run: str                   # the process that asked the strategy
    at: datetime               # when it was asked
    told: float                # signed; 0 when the strategy was told that nothing is held


@dataclass(frozen=True)
class Fill:
    id: str
    order: str
    ts: datetime
    qty: float                 # signed
    symbol: str
    account: str


@dataclass(frozen=True)
class Read:
    decision: str              # the id of the decision that this reference was recorded for
    account: str
    run: str                   # the process that read
    began: datetime
    ended: datetime
    filled: dict | None        # {order id: signed filled quantity in that answer}; None: not recorded
    symbol: str
    fallback: bool             # an older book, used because the newer read failed (``last_book``); only a plain False says no


@dataclass(frozen=True)
class Scope:
    symbol: str
    account: str               # the one that both positions and both lists were read from
    began: datetime            # the broker's position ``start`` is of this moment, before every fill of the lists
    ended: datetime            # the lists and the position ``end`` were read then, after the day
    start: float | None        # signed; None: not known, which is not 0
    end: float | None
    whole: bool                # every page of the orders and of the fills of the ACCOUNT in this symbol was read
    foreign: int               # how many of those orders are not ours


def held(fills: list[Fill], filled: dict) -> tuple[set, str | None]:
    """(ids of the fills that an answer with these quantities held, why that cannot be said or None)."""
    inside: set[str] = set()
    mine: dict[str, list[Fill]] = {}
    for f in fills:
        mine.setdefault(f.order, []).append(f)
    for order, want in filled.items():
        total = 0.0
        for _, same in groupby(sorted(mine.get(order, []), key=lambda f: f.ts), key=lambda f: f.ts):
            if abs(total - want) < EPS:
                break
            same = list(same)              # one instant: their order is not known, so all of them or none
            total += sum(f.qty for f in same)
            inside |= {f.id for f in same}
        if abs(total - want) >= EPS:
            return set(), "the answer's quantity is at no step of that order's fills"
    return inside, None


def judge(decision: Decision, read: Read | None, fills: list[Fill], final: dict, scope: Scope | None,
          skew: timedelta = SKEW) -> tuple[str, str]:
    """(verdict, reason)"""
    told, at = decision.told, decision.at
    no = lambda why: ("unproven", why)  # noqa: E731
    if skew < timedelta(0):
        raise ValueError("the clocks' difference cannot be negative: it would leave out fills from before the decision")
    if scope is None or scope.start is None or scope.end is None:
        return no("no position to start from, or none at the end")
    if scope.whole is not True:
        return no("the lists are not known to be whole")
    if scope.foreign != 0:
        return no("orders that are not ours")
    if read is None or read.filled is None:
        return no("no reference of the read")
    if not decision.id or read.decision != decision.id:
        return no("the reference of another decision")
    if not decision.account or {read.account, scope.account, *(f.account for f in fills)} != {decision.account}:
        return no("another account")
    if not decision.run or read.run != decision.run:
        return no("the book was read by another process")
    if read.fallback is not False:
        return no("an older book stood in for one that could not be read, or it is not said that none did")
    if not read.began <= read.ended <= at:
        return no("the read does not end before the decision")
    if not decision.symbol or {read.symbol, scope.symbol, *(f.symbol for f in fills)} != {decision.symbol}:
        return no("another symbol")
    if not (scope.began + skew < read.began and at + skew < scope.ended and all(scope.began + skew < f.ts <= scope.ended + skew for f in fills)):
        return no("outside the scope")
    if not all(map(math.isfinite, [told, scope.start, scope.end, *read.filled.values(), *final.values(), *(f.qty for f in fills)])):
        return no("a quantity that is none")
    if len({f.id for f in fills}) != len(fills):
        return no("a fill is listed twice")
    sums = dict.fromkeys(final, 0.0)
    for f in fills:
        if f.order not in sums:
            return no("a fill of an unknown order")
        if f.qty * final[f.order] <= 0:
            return no("a fill against its order's side")
        sums[f.order] += f.qty
    if any(abs(sums[o] - q) >= EPS for o, q in final.items()) or not read.filled.keys() <= final.keys():
        return no("the fills are not whole")
    if abs(scope.start + sum(final.values()) - scope.end) >= EPS:
        return no("the position at the end is not what our fills make of the one at the start")
    inside, why = held(fills, read.filled)
    if why:
        return no(why)
    if any(f.ts > read.ended + skew for f in fills if f.id in inside):
        return no("the answer held a fill from after it")
    if abs(scope.start + sum(f.qty for f in fills if f.id in inside) - told) >= EPS:
        return "differs", "the answer held another quantity"
    after = [f for f in fills if f.id not in inside and f.ts <= at + skew]
    if not after:
        return "proven", "nothing changed between the answer and the decision"
    if all(f.ts < at - skew for f in after) and abs(sum(f.qty for f in after)) >= EPS:
        return "differs", "the quantity had changed before the decision"
    return no("fills between the answer and the decision")
