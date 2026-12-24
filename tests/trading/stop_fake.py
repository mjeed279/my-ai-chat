"""An invented broker that moves stops as Alpaca paper did on 2026-12-23 (e2a-stop-move): the old order
becomes ``replaced`` and leaves the list, its successor stands in its place at the same moment, and
a stop at or through the price is triggered at the next trade."""
from datetime import timedelta

from tests.trading.test_network_faults import Wire, session
from tests.trading.test_paper import FakeAlpaca, utc

iso = lambda t: t.isoformat()             # to the microsecond, as the broker writes it  # noqa: E731
LIVE = ("new", "accepted", "held", "partially_filled")


class StopAlpaca(FakeAlpaca):
    """``exit_delay``: seconds from the trigger to the fill, for a moved stop as for a market order.
    ``parts``: it fills in thirds. ``halts``: [(from, to)] without a trade. ``race``: what the old stop does
    while it is moved: None, "full" (it filled first, the move is refused), "part" (it filled in part
    and the new one is for the rest), "loose" (in part, and the new one is wrongly for everything).
    ``above``: False refuses a stop on the far side of the price, as a live exchange might."""

    def __init__(self, *a, parts=False, halts=(), race=None, above=True, **kw):
        super().__init__(*a, **kw)
        self.parts, self.halts, self.race, self.above, self.gone = parts, halts, race, above, []

    def _all(self):
        yield from super()._all()
        yield from getattr(self, "gone", ())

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
        super().cancel(oid)
        o = self.order(oid)
        if o["status"] == "canceled":
            o["canceled_at"] = o["updated_at"] = iso(self.c.now())

    def halted(self):
        return any(a <= self.c.now() < b for a, b in self.halts)

    def tick(self):
        if self.halted():
            return
        super().tick()
        for o in list(self._all()):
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
        if self.race in ("part", "loose"):
            self._fill(o, max(1, full // 3), px)
        left = full if self.race == "loose" else full - int(o["filled_qty"])
        self.race = None
        self.n += 1
        now = iso(self.c.now())
        new = {k: v for k, v in o.items() if k not in ("_ex", "filled_avg_price", "_fill_at")} | {
            "id": f"m{self.n}", "client_order_id": cid, "stop_price": f"{stop:.2f}", "qty": str(left), "filled_qty": "0", "status": "new", "submitted_at": now,
            "replaces": oid, "_moved": self.c.now(), "_live_from": None}
        o.update(status="replaced", replaced_at=now, updated_at=now, replaced_by=new["id"])
        for p in self.orders_:
            if o in (p.get("legs") or []):
                p["legs"][p["legs"].index(o)] = new
        if o in self.orders_:
            self.orders_[self.orders_.index(o)] = new
        self.gone.append(o)
        self.log.append(("move", self.c.now(), round(stop, 2), cid))
        self.tick()
        return new


class StopWire(Wire):
    def answer(self, method, path, body):
        if method != "PATCH":
            return super().answer(method, path, body)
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
    r.broker.http, r.exit_mode = wire, mode
    return r, fake, wire, clock
