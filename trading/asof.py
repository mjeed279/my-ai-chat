"""Was the quantity that the strategy was told the true one at the moment of its decision?

A local model for review: nothing calls it, and the record (``capture.py``) does not yet hold what it needs. It judges one
decision after the day, from three things that do not come from the strategy:

  the read     which process read the book, when it began and ended, and the broker's own filled quantity of every order in
               that answer. This is the reference: it says which executions the answer already held, without a clock;
  the fills    every single execution of the day, with its order, time and signed quantity;
  the final    signed filled quantity of every order, from the order list after the day: the fills must add up to it.

"proven"    the fills that the answer held add up to what was told, and none came between that answer and the decision.
"differs"   the answer held another quantity than was told, or by the time of the decision the account surely did.
"unproven"  everything else, with its reason. That the quantity was equal at some moment while the book was read is no proof:
            it may have changed before the decision. A change that comes back to the same quantity proves nothing either.

The broker stamps the fills and the bot's machine the read and the decision, so ``SKEW`` lies between "before" and "after";
inside it nothing is decided. Only our own orders belong here. ``filled`` is what an order did itself: a moved order that
shows the fills of the one before it has to be corrected first (``paper.own_fills``). Shares of ours that others closed are
not seen: such a day must not be judged by this.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby

EPS = 1e-6
SKEW = timedelta(seconds=1)


@dataclass(frozen=True)
class Fill:
    id: str
    order: str
    ts: datetime
    qty: float                 # signed


@dataclass(frozen=True)
class Read:
    run: str                   # the process that read
    began: datetime
    ended: datetime
    filled: dict | None        # {order id: signed filled quantity in that answer}; None: not recorded
    fallback: bool = False     # an older book, used because the newer read failed (``last_book``)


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


def judge(told: float, at: datetime, run: str, read: Read | None, fills: list[Fill], final: dict, skew: timedelta = SKEW) -> tuple[str, str]:
    """``told``: signed, 0 when the strategy was told that nothing is held. ``at``: when it was asked. (verdict, reason)"""
    no = lambda why: ("unproven", why)  # noqa: E731
    if read is None or read.filled is None:
        return no("no reference of the read")
    if read.run != run:
        return no("the book was read by another process")
    if read.fallback:
        return no("an older book stood in for one that could not be read")
    if not read.began <= read.ended <= at:
        return no("the read does not end before the decision")
    if not all(map(math.isfinite, [told, *read.filled.values(), *final.values(), *(f.qty for f in fills)])):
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
    inside, why = held(fills, read.filled)
    if why:
        return no(why)
    if any(f.ts > read.ended + skew for f in fills if f.id in inside):
        return no("the answer held a fill from after it")
    if abs(sum(f.qty for f in fills if f.id in inside) - told) >= EPS:
        return "differs", "the answer held another quantity"
    after = [f for f in fills if f.id not in inside and f.ts <= at + skew]
    if not after:
        return "proven", "nothing changed between the answer and the decision"
    if all(f.ts < at - skew for f in after) and abs(sum(f.qty for f in after)) >= EPS:
        return "differs", "the quantity had changed before the decision"
    return no("fills between the answer and the decision")
