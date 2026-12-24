"""An invented broker that moves stops as Alpaca paper did on 2026-12-23 (e2a-stop-move): the old order
becomes ``replaced`` and leaves the list, its successor stands in its place at the same moment, and
a stop at or through the price is triggered at the next trade."""
from datetime import timedelta

from tests.trading.test_network_faults import Wire, session
from tests.trading.test_paper import ET, FakeAlpaca, utc

iso = lambda t: t.isoformat()             # to the microsecond, as the broker writes it  # noqa: E731
LIVE = ("new", "accepted", "held", "partially_filled")


def own(o):
    return int(float(o.get("filled_qty") or 0)) - o.get("_took", 0)


class StopAlpaca(FakeAlpaca):
    """``exit_delay``: seconds from the trigger to the fill, for a moved stop as for a market order.
    ``parts``: it fills in thirds. ``halts``: [(from, to)] without a trade. ``race``: what the old stop does
    while it is moved: None, "full" (it filled first, the move is refused), "part" (it filled in part
    and the new one shows the whole size and those fills too, as Alpaca paper did on 2026-12-24; "part_shown": as
    ``partially_filled`` from the start), "rest" (the new one is for the rest), "loose" (in part, and the new one is wrongly for everything).
    ``rest``: with ``partial``, "at_cancel": the rest of the entry fills in the moment its cancel arrives; a number: the cancel stays
    pending and the rest fills that many seconds later all the same, and the entry's own stop begins to work.
    ``family``: True when a cancelled entry takes its waiting stop with it. Not seen on Alpaca yet, so the
    default is the slower case: that stop has to be cancelled too.
    ``late``: the answer to a move is lost and the broker carries it out so many seconds later, after we looked for
    it. ``exec_lag``: executions are listed so many seconds after they happened (seen on 2026-12-24: about one).
    ``quote_age``: seconds, or a function of the time: how old the quote is that we get; None = no answer.
    ``near``: the position's price is always 0.03% from its stop, so no exit may move that stop.
    ``above``: False refuses a stop on the far side of the price, as a live exchange might."""

    def __init__(self, *a, parts=False, halts=(), race=None, above=True, rest=None, family=False, near=False, late=None, exec_lag=0, quote_age=0, **kw):
        super().__init__(*a, **kw)
        self.parts, self.halts, self.race, self.above, self.gone, self.rest, self.family, self.near = parts, halts, race, above, [], rest, family, near
        self.late, self.exec_lag, self.quote_age, self.moves_due, self.patched, self.asked = late, exec_lag, quote_age, [], [], {}

    def _all(self):
        yield from super()._all()
        yield from getattr(self, "gone", ())

    def executions(self, symbol, after):
        """An order's own fills only: what it took over from the one before it is not an execution of its own."""
        out = super().executions(symbol, after)
        if self.exec_lag:
            seen = (self.c.now() - timedelta(seconds=self.exec_lag)).astimezone(ET).replace(tzinfo=None)
            out = {i: r for i, v in out.items() if (r := [x for x in v if x[0] <= seen])}
        for o in self._all():
            if o.get("_took") and not o.get("_ex"):
                out.pop(o["id"], None)
        return out

    def position(self, symbol):
        self.tick()
        q = sum((1 if o["side"] == "buy" else -1) * own(o) for o in self._all())
        p = {"qty": str(q), "avg_entry_price": "100", **({"current_price": str(self._last().close)} if self.price else {})} if q else None
        st = next((o for o in self._all() if o["type"] == "stop" and o["status"] in LIVE and not o.get("_moved")), None) if p and self.near else None
        return {**p, "current_price": f"{float(st['stop_price']) * (1 + (.0003 if int(p['qty']) > 0 else -.0003)):.4f}"} if st else p

    def _add(self, o, parent=None):
        o = super()._add(o, parent)
        o["submitted_at"] = iso(self.c.now())
        return o

    def _fill(self, o, qty, px):
        super()._fill(o, qty, px)
        o["updated_at"] = iso(self.c.now())
        if o.get("filled_at"):
            o["filled_at"] = o["updated_at"]

    def cancel(self, oid):
        o = self.order(oid)
        if self.rest == "at_cancel" and o.get("order_class") == "oto" and o["status"] in LIVE:
            self._fill(o, int(o["qty"]) - int(o["filled_qty"]), self._last().close)      # the rest was faster than the cancel
            self.rest = None
            raise RuntimeError("DELETE /v2/orders -> 422: order is already filled")
        if isinstance(self.rest, (int, float)) and o.get("order_class") == "oto" and o["status"] in LIVE:
            o["status"], o["_rest_at"], self.rest = "pending_cancel", self.c.now() + timedelta(seconds=self.rest), None
            self.log.append(("cancel", o["client_order_id"]))
            return
        super().cancel(oid)
        for x in (o.get("legs") or []) if self.family and o["status"] == "canceled" else ():
            if x["status"] in LIVE:                            # a parent that is cancelled takes its waiting leg with it
                x["status"], x["canceled_at"], x["updated_at"] = "canceled", iso(self.c.now()), iso(self.c.now())
        if o["status"] == "canceled":
            o["canceled_at"] = o["updated_at"] = iso(self.c.now())

    def quote(self, symbol):
        """(bid, ask, time) of the market as it was ``quote_age`` seconds ago."""
        age = self.quote_age(self.c.now()) if callable(self.quote_age) else self.quote_age
        if age is None:
            raise RuntimeError("no quote")
        st = next((o for o in self._all() if o["type"] == "stop" and o["status"] in LIVE and not o.get("_moved")), None) if self.near else None
        px = float(st["stop_price"]) * (1.0003 if st["side"] == "sell" else .9997) if st else self._last().close
        return px, px, self.c.now() - timedelta(seconds=age)

    def halted(self):
        return any(a <= self.c.now() < b for a, b in self.halts)

    def tick(self):
        for due in [x for x in self.moves_due if self.c.now() >= x[0]]:
            self.moves_due.remove(due)
            try:
                self.move_stop(*due[1:])
            except RuntimeError:
                pass
        if self.halted():
            return
        super().tick()
        for o in list(self._all()):
            if o.get("_rest_at") and self.c.now() >= o["_rest_at"]:
                del o["_rest_at"]
                self._fill(o, int(o["qty"]) - int(o["filled_qty"]), self._last().close)
            if o["type"] != "stop" or o["status"] not in LIVE:
                continue
            st, px, sell = float(o["stop_price"]), self._last().close, o["side"] == "sell"
            if not o.get("_moved") or not (o.get("_fill_at") or (px <= st if sell else px >= st)):
                continue
            o["_fill_at"] = o.get("_fill_at") or max(self.c.now(), o["_moved"]) + timedelta(seconds=self.exit_delay)
            while o["status"] in LIVE and self.c.now() >= o["_fill_at"]:
                left = int(o["qty"]) - int(o["filled_qty"])
                n = min(left, max(1, int(o["qty"]) // 3)) if self.parts else left
                self._fill(o, n, px)
                if self.parts:
                    o["_fill_at"] = self.c.now() + timedelta(seconds=1)
                if o["status"] in LIVE and self.c.now() < o["_fill_at"]:
                    break

    def submit_market(self, *a):
        if self.halted():
            delay, self.exit_delay = self.exit_delay, max((b - self.c.now()).total_seconds() for a_, b in self.halts if a_ <= self.c.now() < b)
            try:
                return super().submit_market(*a)
            finally:
                self.exit_delay = delay
        return super().submit_market(*a)

    def move_stop(self, oid, stop, cid):
        o = self.order(oid)
        px, sell = self._last().close, o["side"] == "sell"
        if self.race == "full" and o["status"] in LIVE:
            self._fill(o, int(o["qty"]) - int(o["filled_qty"]), px)
            self.race = None
        if o["status"] not in LIVE:
            raise RuntimeError("PATCH /v2/orders -> 422: order is not replaceable")
        if not self.above and (stop >= px if sell else stop <= px):
            raise RuntimeError("PATCH /v2/orders -> 422: stop price must be on the other side of the price")
        if self.by_client_id(cid):
            raise RuntimeError("PATCH /v2/orders -> 422: client_order_id must be unique")
        full = int(o["qty"])
        how, self.race = self.race, None
        if how in ("part", "part_shown", "rest", "loose"):
            self._fill(o, max(1, full // 3), px)
        took = int(o["filled_qty"]) if how not in ("rest", "loose") else 0       # as Alpaca: whole size, and its fills so far
        left = full - int(o["filled_qty"]) if how == "rest" else full
        self.n += 1
        now = iso(self.c.now())
        new = {k: v for k, v in o.items() if k not in ("_ex", "filled_avg_price", "_fill_at")} | {
            "id": f"m{self.n}", "client_order_id": cid, "stop_price": f"{stop:.2f}", "qty": str(left), "filled_qty": "0", "status": "new", "submitted_at": now,
            "replaces": oid, "_moved": self.c.now(), "_live_from": None}
        if took:
            new.update(_took=took, filled_qty=str(took), filled_avg_price=o["filled_avg_price"], filled_at=o["updated_at"], status="partially_filled" if how == "part_shown" else "new")
        o.update(status="replaced", replaced_at=now, updated_at=now, replaced_by=new["id"])
        for p in self.orders_:
            if o in (p.get("legs") or []):
                p["legs"][p["legs"].index(o)] = new
        if o in self.orders_:
            self.orders_[self.orders_.index(o)] = new
        self.gone.append(o)
        self.patched.append(oid)
        self.log.append(("move", self.c.now(), round(stop, 2), cid))
        self.tick()
        return new


class StopWire(Wire):
    """``over``: by how many shares the working stops and exits together ever exceeded the position."""
    over = -10 ** 9

    def __call__(self, *a, **kw):
        try:
            return super().__call__(*a, **kw)
        finally:
            b = self.b
            q = sum((1 if o["side"] == "buy" else -1) * own(o) for o in b._all())
            asleep = {x["id"] for o in b.orders_ if o["status"] != "filled" for x in o.get("legs") or []}
            out = sum(int(o["qty"]) - int(o.get("filled_qty") or 0) for o in b._all() if o["status"] in LIVE and o["id"] not in asleep
                      and o["type"] in ("stop", "market") and o["client_order_id"].split("-")[1:2] != ["e"] and (o["side"] == "sell") == (q >= 0))
            self.over = max(self.over, out - abs(q))

    def answer(self, method, path, body):
        if method != "PATCH":
            return super().answer(method, path, body)
        self.b.asked.setdefault(path.rsplit("/", 1)[1], set()).add(body["client_order_id"])
        if self.b.late is not None:
            wait, self.b.late = self.b.late, None
            self.b.moves_due.append((self.b.c.now() + timedelta(seconds=wait), path.rsplit("/", 1)[1], float(body["stop_price"]), body["client_order_id"]))
            raise TimeoutError("timed out")
        try:
            return 200, self.b.move_stop(path.rsplit("/", 1)[1], float(body["stop_price"]), body["client_order_id"])
        except RuntimeError as e:
            head, _, msg = str(e).partition(": ")
            return int(head.rsplit(" ", 1)[1]), {"message": msg}


def moving(plan=None, start=utc(9, 55), fake=None, clock=None, path=None, data=None, mode="stop", **kw):
    """A runner with ``exit_mode: stop`` on that broker: (runner, broker, wire, clock)."""
    from tests.trading.test_network_faults import tape
    from tests.trading.test_paper import Clock
    clock = clock or Clock(start)
    data = data or tape(path)
    fake = fake or StopAlpaca(clock, data, **kw)
    r, _, _, _ = session(plan, data=data, fake=fake, clock=clock)
    wire = StopWire(fake, plan)
    r.broker.http, r.exit_mode, r.quote_fn = wire, mode, fake.quote
    return r, fake, wire, clock
