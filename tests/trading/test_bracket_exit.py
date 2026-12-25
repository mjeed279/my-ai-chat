"""E2b on a simulated broker: the exit that never cancels the stop, killed at every step.

``BracketAlpaca`` follows Alpaca's documentation for brackets: legs work only once the entry is
completely filled; one leg filling cancels the other; cancelling a leg cancels the group; a limit
can be moved with PATCH. Whether the real broker behaves so is the paper experiment E2a
(trading/bracket_probe.py). Nothing here is evidence about Alpaca."""
import contextlib
import io
import json
import os
import random
import signal
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

from tests.trading.test_network_faults import FAULTS, Killed, Wire, boom, session
from tests.trading.test_paper import ET, CFG, Clock, FakeAlpaca, calls, hold, iso, kinds, utc
from tests.trading import test_network_faults as N
from trading import bracket_probe, exposure, race_probe
from trading.paper import Book

PREFIX = "t"
RCFG = {**CFG, "exit_mode": "replace"}
LIVE = ("new", "accepted", "held", "partially_filled")


class BracketAlpaca(FakeAlpaca):
    """``move``: what a moved target does: "fill", "rest" (never fills), "part" (fills a third, rests),
    "refuse", or "both" (the stop fills too, as the documentation warns). ``nested``: the moved
    order is listed under its parent, on its own, or "twice". ``loose``: legs never affect each other.
    ``shrink``: a target that fills in part leaves a smaller stop, as documented. The real paper broker
    cancels the whole stop instead (9 of 9 brackets on 2026-12-23), so that is the default here."""

    def __init__(self, *a, move="fill", nested=True, loose=False, shrink=False, **kw):
        super().__init__(*a, **kw)
        self.move, self.nested, self.loose, self.shrink = move, nested, loose, shrink

    def submit_entry(self, symbol, qty, side, stop, cid, target=None):
        assert target is not None and (target - stop) * side > 0
        o = super().submit_entry(symbol, qty, side, stop, cid)
        o["order_class"] = "bracket"
        leg = o["legs"][0]
        o["legs"].append({**{k: v for k, v in leg.items() if k not in ("stop_price", "_live_from")}, "id": leg["id"] + "t",
                          "client_order_id": leg["client_order_id"] + "t", "type": "limit", "limit_price": f"{target:.2f}"})
        for x in o["legs"]:
            x["status"] = "new" if o["status"] == "filled" else "held"
            x["_parent"] = o["id"]
            x["submitted_at"] = o["submitted_at"]
            if o["status"] != "filled":
                x.pop("_live_from", None)
        return o

    def _all(self):
        seen = set()
        for o in super()._all():
            if o["id"] not in seen:
                seen.add(o["id"])
                yield o

    def group(self, x):
        if self.loose:
            return [x]
        return next((o["legs"] for o in self.orders_ if o["id"] == x.get("_parent")), [])

    def _fill(self, o, qty, px):
        super()._fill(o, qty, px)
        if o["status"] == "filled" and o.get("_parent") and self.move != "both":
            for x in self.group(o):
                if x is not o and x["status"] in LIVE:
                    x["status"] = "canceled"
                    x["canceled_at"] = x["updated_at"] = iso(self.c.now())
        elif o.get("_parent") and o["type"] == "limit" and self.move != "both":      # "adjusted to the remaining quantity"
            for x in self.group(o):
                if x["type"] == "stop" and x["status"] in LIVE:
                    if self.shrink:
                        x["qty"] = str(int(x["qty"]) - qty)
                    else:
                        x["status"] = "canceled"
                        x["canceled_at"] = x["updated_at"] = iso(self.c.now())

    def cancel(self, oid):
        o = self.order(oid)
        super().cancel(oid)
        for x in self.group(o) or (o.get("legs") or []):
            if x["status"] in LIVE:
                x["status"] = "canceled"
                x["canceled_at"] = x["updated_at"] = iso(self.c.now())

    def held_for_stops(self, side):
        return sum(int(o["qty"]) - int(o.get("filled_qty") or 0) for o in self._all()
                   if o["type"] in ("stop", "limit") and o["side"] == side and o["status"] in LIVE and o["client_order_id"] != "someone-else-limit")

    def replace(self, oid, limit, cid):
        old = self.order(oid)
        if self.move == "refuse" or old["status"] not in LIVE:
            raise RuntimeError("PATCH /v2/orders -> 422: order is not replaceable")
        stop = next((float(x["stop_price"]) for x in self.group(old) if x["type"] == "stop" and x["status"] in LIVE), None)
        if stop is not None and (limit - stop) * (1 if old["side"] == "sell" else -1) < 0.01 - 1e-9:      # seen on the paper broker, 2026-12-23
            raise RuntimeError("PATCH /v2/orders -> 422: take_profit.limit_price must be > stop_loss.stop_price")
        if self.by_client_id(cid):
            raise RuntimeError("PATCH /v2/orders -> 422: client_order_id must be unique")
        self.n += 1
        left = int(old["qty"]) - int(old["filled_qty"])
        new = {**old, "id": f"r{self.n}", "client_order_id": cid, "limit_price": f"{limit:.2f}", "qty": str(left), "filled_qty": "0",
               "submitted_at": iso(self.c.now()), "status": "new", "replaces": oid}
        old["status"], old["replaced_at"], old["updated_at"] = "replaced", iso(self.c.now()), iso(self.c.now())
        parent = next(o for o in self.orders_ if o["id"] == old["_parent"])
        if self.nested:
            parent["legs"].append(new)
        if self.nested != True:  # noqa: E712
            self.orders_.append(new)
        self.log.append(("replace", self.c.now(), limit, cid))
        px = self._last().close
        crossed = px >= limit if new["side"] == "sell" else px <= limit
        if crossed and self.move in ("fill", "both"):
            if self.move == "both":
                s = next(x for x in self.group(old) if x["type"] == "stop" and x["status"] in LIVE)
                self._fill(s, int(s["qty"]), float(s["stop_price"]))
            self._fill(new, left, px)
        elif crossed and self.move == "part":
            self._fill(new, max(1, left // 3), px)
        return new


class BracketWire(Wire):
    def answer(self, method, path, body):
        try:
            if method == "PATCH":
                return 200, self.b.replace(path.rsplit("/", 1)[1], float(body["limit_price"]), body["client_order_id"])
            if body and body.get("order_class") == "bracket":
                return 200, self.b.submit_entry("QQQ", float(body["qty"]), 1 if body["side"] == "buy" else -1, float(body["stop_loss"]["stop_price"]),
                                                body["client_order_id"], float(body["take_profit"]["limit_price"]))
        except RuntimeError as e:
            head, _, msg = str(e).partition(": ")
            return int(head.rsplit(" ", 1)[1]), {"message": msg}
        return super().answer(method, path, body)


def run(plan=None, fake=None, clock=None, path=None, minutes=80, start=utc(9, 55), **kw):
    clock = clock or Clock(start)
    fake = fake or BracketAlpaca(clock, N.tape(path), **kw)
    was, cfg = N.Wire, N.CFG
    N.Wire, N.CFG = BracketWire, RCFG
    try:
        return session(plan, fake=fake, clock=clock, data=fake.bars)
    finally:
        N.Wire, N.CFG = was, cfg


def measured(b, clock):
    """The exposure report of the fake broker's whole history, with its single executions."""
    ex = {k: [(t.replace(tzinfo=ET), q) for t, q, _ in v] for k, v in b.executions("QQQ", "").items()}
    return exposure.report(b.orders_, PREFIX, clock.now(), (), ex)


def whole(orders):
    """Executions for hand-written orders that filled at once, at the time their record shows."""
    out = {}
    for o in orders:
        for x in (o, *(o.get("legs") or [])):
            try:
                if float(x.get("filled_qty") or 0):
                    out[x["id"]] = [(exposure.ts(x.get("filled_at") or x.get("updated_at")), float(x["filled_qty"]))]
            except (ValueError, KeyError):
                pass
    return out


def working(b):
    """(stop shares, exit shares) working at the broker right now."""
    b.tick()
    w = [o for o in b._all() if o["status"] in LIVE and o["side"] == "sell" and o["client_order_id"] != "someone-else-limit"]
    left = lambda o: int(o["qty"]) - int(o["filled_qty"])  # noqa: E731
    return sum(left(o) for o in w if o["type"] == "stop"), sum(left(o) for o in w if o["type"] == "market" or o["client_order_id"].startswith("t-x-"))


def held(b):
    return int((b.position("QQQ") or {}).get("qty", 0))


class Normal(unittest.TestCase):
    def test_exit_moves_the_target_and_never_touches_the_stop(self):
        for nested in (True, False, "twice"):                               # how the broker lists the new order is unknown yet
            with self.subTest(nested=nested):
                r, b, wire, clock = run(nested=nested)
                r.run(max_minutes=80)
                self.assertEqual((held(b), len(calls(b, "replace")), len(calls(b, "exit")), len(calls(b, "cancel"))), (0, 1, 0, 0), kinds(r))
                self.assertEqual(working(b), (0, 0))
                self.assertFalse(r.failed)
                e = measured(b, clock)
                self.assertEqual((e["status"], e["worst_no_stop_s"]), ("ok", 0.0), e)

    def test_same_trades_as_the_old_exit(self):
        a, ba, *_ = run()
        a.run(max_minutes=400)
        o, bo, *_ = session()
        o.run(max_minutes=400)
        self.assertEqual([c[1:5] for c in calls(ba, "entry")], [c[1:5] for c in calls(bo, "entry")])
        self.assertEqual([c[1] for c in calls(ba, "replace")], [c[1] for c in calls(bo, "exit")])

    def test_entry_is_a_gtc_bracket_with_a_far_target(self):
        sent = []
        r, b, wire, _ = run(path=hold)
        http = r.broker.http
        r.broker.http = lambda m, u, h, body=None: (sent.append(body) if m == "POST" else None, http(m, u, h, body))[1]
        r.run(max_minutes=10)
        self.assertEqual((sent[0]["order_class"], sent[0]["time_in_force"], sent[0]["take_profit"]["limit_price"]), ("bracket", "gtc", "120.84"))

    def test_default_stays_the_old_exit(self):
        r, *_ = session()
        self.assertEqual(r.exit_mode, "cancel")
        with self.assertRaises(ValueError):
            type(r)({**CFG, "exit_mode": "other"}, r.broker, r.bars_fn)


class BadAnswers(unittest.TestCase):
    def finish(self, **kw):
        r, b, wire, clock = run(**kw)
        r.run(max_minutes=400)
        self.assertEqual(held(b), 0, kinds(r))
        self.assertEqual(working(b), (0, 0), kinds(r))
        return r, b, wire, clock

    def test_a_target_that_never_fills_or_never_moves_keeps_its_stop_until_the_last_minute(self):
        for move in ("rest", "refuse"):
            with self.subTest(move):
                r, b, _, clock = self.finish(move=move)
                self.assertEqual([c[2] for c in calls(b, "replace")][:3], [100.21] if move == "rest" else [])
                self.assertEqual(len(calls(b, "exit")), 1)
                self.assertGreaterEqual(calls(b, "exit")[0][1], utc(15, 59))        # nobody took the stop away before
                self.assertLess(calls(b, "exit")[0][1], utc(16, 0))
                self.assertIn("unsafe_exit", kinds(r))
                self.assertTrue(r.failed)
                self.assertLessEqual(measured(b, clock)["worst_no_stop_s"], 5)

    def test_the_moved_target_never_crosses_the_stop(self):
        """Alpaca refuses that (paper, 2026-12-23). Long and short, one cent on the right side of the stop."""
        down = lambda m: 100.0 if m < 29 else (99.3 if m < 89 else 99.7)      # noqa: E731
        for path in (None, down):
            r, b, _, _ = run(path=path)
            r.run(max_minutes=80)
            stop = next(float(x["stop_price"]) for x in b._all() if x["type"] == "stop")
            side = calls(b, "entry")[0][3]
            self.assertEqual(side, 1 if path is None else -1)
            moved = [c[2] for c in calls(b, "replace")]
            self.assertEqual(len(moved), 1)
            self.assertGreaterEqual((moved[0] - stop) * side, .01 - 1e-9)
            self.assertEqual((held(b), calls(b, "exit")), (0, []), kinds(r))

    def test_the_owners_emergency_stop_does_not_wait_for_the_close(self):
        r, b, _, clock = run(path=hold, move="rest")
        r.control_fn = lambda: (clock.now() < utc(10, 20), "flatten")
        r.run(max_minutes=400)
        self.assertEqual(held(b), 0)
        self.assertLess(calls(b, "exit")[0][1], utc(10, 22))
        self.assertIn("unsafe_exit", kinds(r))

    def test_partly_filled_move_sells_exactly_the_rest_within_seconds(self):
        for shrink in (False, True):
            with self.subTest(shrink=shrink):
                r, b, wire, clock = self.finish(move="part", shrink=shrink)
                sold = sum(int(o["filled_qty"]) for o in b._all() if o["side"] == "sell")
                self.assertEqual(sold, 49)
                self.assertGreaterEqual(min(q for _, q in wire.signs), 0)
                if not shrink:                                                    # the stop went with the first part
                    self.assertLess(calls(b, "exit")[0][1], utc(11, 0, 8))
                    e = measured(b, clock)
                    self.assertEqual(e["status"], "ok", e)
                    self.assertLess(e["worst_no_stop_s"], 4)

    def test_a_process_that_dies_after_a_partial_exit_is_finished_by_the_next(self):
        """No stop, a resting exit, nobody there: the next run must sell the rest, not wait for the limit."""
        r, b, wire, clock = run(move="part")
        n = []

        def plan(i, method, path, at):
            if method == "PATCH":
                n.append(i)
                return boom(Killed), "after"
        wire.plan = plan
        with self.assertRaises(Killed):
            r.run(max_minutes=80)
        self.assertEqual(working(b)[0], 0)                                         # really without a stop
        clock.sleep(30)
        r2, _, w2, _ = run(fake=b, clock=clock)
        r2.run(max_minutes=5)
        self.assertEqual((held(b), working(b)), (0, (0, 0)), kinds(r2))
        self.assertLess((calls(b, "exit")[0][1] - calls(b, "replace")[0][1]).total_seconds(), 40)
        self.assertGreaterEqual(min(q for _, q in wire.signs + w2.signs), 0)
        self.assertIn("unprotected_time", r2.blocks)                              # and the bare time is found

    def test_a_broker_that_never_cleans_up_leaves_nothing_behind(self):
        """No leg cancels the other: a forgotten target or stop would later open a new position."""
        for kw in ({"move": "fill"}, {"move": "rest"}, {"move": "part"}, {"move": "refuse"}):
            with self.subTest(**kw):
                r, b, wire, _ = self.finish(loose=True, **kw)
                self.assertGreaterEqual(min(q for _, q in wire.signs), 0)
        r, b, wire, clock = run(path=lambda m: 100.0 if m < 29 else (100.7 if m < 45 else 99.0), loose=True)      # the stop fills
        r.run(max_minutes=30)
        self.assertTrue(calls(b, "stop_fill"))
        self.assertEqual((held(b), working(b)), (0, (0, 0)))

    def test_what_counts_as_covered(self):
        r, *_ = run()
        stop = lambda **kw: {"id": "s", "type": "stop", "side": "sell", "qty": "7", "filled_qty": "0", "status": "held", **kw}  # noqa: E731
        for o, ok in ((stop(), True), (stop(qty="6"), False), (stop(side="buy"), False), (stop(status="pending_cancel"), False), (stop(filled_qty="1"), False)):
            self.assertEqual(r.covered(Book(qty=7.0, open_ours=[o])), ok, o)
        self.assertFalse(r.covered(Book(qty=0.0, open_ours=[])))

    def test_both_legs_filling_is_detected_and_closed(self):
        """Alpaca warns of it. The reversed position must be closed and entries stopped."""
        r, b, _, clock = run(move="both")
        r.run(max_minutes=80)
        self.assertEqual(held(b), 0, kinds(r))
        self.assertIn("position_flipped", r.blocks)
        self.assertTrue(r.failed)
        e = measured(b, clock)
        self.assertEqual((e["status"], [x["flipped"] for x in e["positions"]]), ("breach", [False, True]))

    def test_partly_filled_entry_gets_its_own_stop(self):
        """The bracket's legs do not work until the entry is complete."""
        r, b, _, clock = run(path=hold, partial=3)
        r.run(max_minutes=10)
        self.assertEqual((held(b), working(b)[0]), (3, 3), kinds(r))
        self.assertLessEqual(measured(b, clock)["worst_no_stop_s"], 25)


class Killing(unittest.TestCase):
    def steps(self, **kw):
        r, b, wire, _ = run(**kw)
        r.run(max_minutes=80)
        return [x for x in wire.seen if x[1] != "GET"]

    def test_the_position_is_protected_wherever_the_process_dies(self):
        for kw in ({}, {"move": "part"}, {"move": "rest"}):
            for n, method, path, _ in self.steps(**kw)[:12]:                  # a resting target is moved again every minute
                for when in ("before", "after"):
                    label = f"{kw} {method} #{n} {when}"
                    with self.subTest(label):
                        r, b, wire, clock = run(lambda i, *_: (boom(Killed), when) if i == n else None, **kw)
                        with self.assertRaises(Killed):
                            r.run(max_minutes=80)
                        stop, out = working(b)
                        if not {"unsafe_exit", "exit_fallback"} & set(kinds(r)):      # after a partial exit Alpaca has already taken the stop
                            self.assertTrue(stop == held(b) or out == held(b), (label, held(b), stop, out))
                        clock.sleep(600)
                        r2, _, wire2, _ = run(fake=b, clock=clock)
                        r2.run(max_minutes=400)
                        self.assertEqual((held(b), working(b)), (0, (0, 0)), (label, kinds(r2)))
                        self.assertGreaterEqual(min(q for _, q in wire.signs + wire2.signs), 0, label)

    def test_every_fault_on_every_changing_request(self):
        for n, method, path, _ in self.steps():
            for name, f in FAULTS.items():
                for when in ("before", "after"):
                    with self.subTest(f"{method} #{n} {name} {when}"):
                        r, b, wire, _ = run(lambda i, *_: (f, when) if i == n else None)
                        r.run(max_minutes=80)
                        self.assertEqual((held(b), working(b)), (0, (0, 0)), kinds(r))
                        self.assertGreaterEqual(min(q for _, q in wire.signs), 0)

    def test_ten_minutes_without_network_at_the_exit_leaves_the_stop_working(self):
        n = next(x[0] for x in self.steps() if x[1] == "PATCH")
        t, seen = {}, []

        def plan(i, m, p, at):
            if i == n:
                t["end"] = at + timedelta(minutes=10)
            if "end" in t and at < t["end"]:
                seen.append((working(b), held(b)))
                return FAULTS["timeout"], "before"
        r, b, wire, clock = run(plan)
        r.run(max_minutes=120)
        self.assertGreater(len(seen), 20)
        self.assertTrue(all(w[0] == q for w, q in seen), "the stop covered the position for the whole outage")
        self.assertEqual(held(b), 0)
        self.assertEqual(measured(b, clock)["worst_no_stop_s"], 0)


class Exposure(unittest.TestCase):
    T = "2026-12-22T17:30:%06.3fZ"

    def order(self, cid, kind, side, at, end=None, status="filled", qty=7, filled=None, legs=None, **kw):
        o = {"id": cid, "client_order_id": cid, "type": kind, "side": side, "qty": str(qty), "status": status, "submitted_at": self.T % at,
             "filled_qty": str(qty if status == "filled" else filled or 0), "legs": legs, "updated_at": self.T % (at if end is None else end), **kw}
        if end is not None:
            o["filled_at" if status == "filled" else "canceled_at"] = self.T % end
        return o

    def test_the_first_live_trade(self):
        """Alpaca paper, 2026-12-22: stop cancelled 6.57 s before the exit filled."""
        o = lambda cid, kind, side, a, b, st="filled", legs=None: {"id": cid, "client_order_id": cid, "type": kind, "side": side, "qty": "7", "status": st, "legs": legs,  # noqa: E731
                                                              "filled_qty": "7" if st == "filled" else "0", "submitted_at": a, "filled_at": b if st == "filled" else None,
                                                              "canceled_at": b if st != "filled" else None}
        stop = o("leg", "stop", "buy", "2026-12-22T17:30:12.875285Z", "2026-12-22T18:00:11.0198Z", "canceled")
        rows = [o("t-e-1S", "market", "sell", "2026-12-22T17:30:09.412512Z", "2026-12-22T17:30:12.869482Z", legs=[stop]),
                o("t-x-1S-0", "market", "buy", "2026-12-22T18:00:14.196956Z", "2026-12-22T18:00:17.589552Z")]
        r = exposure.report(rows, PREFIX, utc(13, 0), (), whole(rows))
        self.assertEqual((r["status"], r["worst_no_stop_s"], r["positions"][0]["bare_s"]), ("breach", 6.57, 3.177))

    def case(self, *orders, now=59):
        return exposure.report(list(orders), PREFIX, exposure.ts(self.T % now), (), whole(orders))

    def test_edges(self):
        leg = lambda end, qty=7: self.order("s", "stop", "sell", 1, end, "canceled", qty=qty)  # noqa: E731
        entry = lambda legs: self.order("t-e-1", "market", "buy", 0, 1, legs=legs)  # noqa: E731
        out = lambda a, b: self.order("t-x-1-0", "market", "sell", a, b)  # noqa: E731
        self.assertEqual(self.case(entry([leg(10)]), out(12, 15))["status"], "ok")                 # exactly five seconds
        self.assertEqual(self.case(entry([leg(10)]), out(12, 15.001))["status"], "breach")
        self.assertEqual(self.case(entry([leg(50, qty=6)]), out(12, 30))["worst_no_stop_s"], 29)   # six of seven is not protection
        r = self.case(entry([leg(20)]))                                                            # never closed
        self.assertEqual((r["worst_no_stop_s"], r["positions"][0]["still_open"]), (39, True))
        late = {**leg(50), "submitted_at": self.T % 0}                                             # a leg cannot protect before the fill
        self.assertEqual(self.case(self.order("t-e-1", "market", "buy", 0, 4, legs=[late]), out(30, 40))["worst_no_stop_s"], 0)

    def test_what_cannot_be_read_is_unknown_not_safe(self):
        good = self.order("t-e-1", "market", "buy", 0, 1)
        for bad in ({**good, "filled_at": "soon"}, {**good, "filled_qty": "many"}, {**good, "submitted_at": None}, {k: v for k, v in good.items() if k != "id"}):
            self.assertEqual(self.case(bad)["status"], "unknown")
        self.assertEqual(self.case(good)["status"], "breach")
        self.assertEqual(exposure.report([good], PREFIX, exposure.ts(self.T % 59))["status"], "unknown")      # no single executions

    def test_a_stop_can_only_sell_what_it_has_not_sold_yet(self):
        """Three for five, two sold: one share of stop is left for three."""
        e = self.order("t-e-1", "market", "buy", 0, 1, qty=5)
        s = self.order("t-s-1-0", "stop", "sell", 1, qty=3, status="partially_filled", filled=2, updated_at=self.T % 2)
        ex = {**whole([e]), "t-s-1-0": [(exposure.ts(self.T % 2), 2.0)]}
        r = exposure.report([e, s], PREFIX, exposure.ts(self.T % 50), (), ex)
        self.assertEqual((r["status"], r["worst_no_stop_s"]), ("breach", 49))

    def test_no_rounding_before_the_limit(self):
        e, s = self.order("t-e-1", "market", "buy", 0, 1), self.order("t-s-1-0", "stop", "sell", 6, status="new")
        for t, bad in (("2026-12-22T17:30:06.000000Z", "ok"), ("2026-12-22T17:30:06.000400Z", "breach")):
            r = exposure.report([e, {**s, "submitted_at": t}], PREFIX, exposure.ts(self.T % 50), (), whole([e]))
            self.assertEqual(r["status"], bad)

    def test_a_cancel_under_way_is_not_protection(self):
        e, s = self.order("t-e-1", "market", "buy", 0, 1), self.order("t-s-1-0", "stop", "sell", 1, status="pending_cancel", updated_at=self.T % 10)
        self.assertEqual(self.case(e, s, now=14)["worst_no_stop_s"], 4)
        self.assertEqual(self.case(e, s, now=20)["status"], "breach")

    def test_night(self):
        e = {**self.order("t-e-1", "market", "buy", 0, 1), "legs": [{**self.order("s", "stop", "sell", 1), "status": "new", "filled_qty": "0", "filled_at": None}]}
        r = exposure.report([e], PREFIX, exposure.ts("2026-12-23T14:00:00Z"), (), whole([e]))
        self.assertEqual((r["status"], r["worst_no_stop_s"]), ("breach", 0.0))                     # a GTC stop, but the market is shut


class Experiment(unittest.TestCase):
    """bracket_probe.py on the simulated broker: it asks the right questions and cleans up."""

    def probe(self, start=utc(10, 30), symbol="SPY", path=lambda m: 100.0 if m < 29 else (100.7 if m < 62 else 100.5), **kw):
        clock = Clock(start)
        b = BracketAlpaca(clock, N.tape(path), **kw)
        b.orders_, b.symbol = [], "SPY"                              # nobody else in this symbol
        broker = N.AlpacaPaper("PK-test", "s", http=BracketWire(b), sleep=clock.sleep)
        p = bracket_probe.Probe(broker, symbol, "QQQ", sleep=clock.sleep, now=clock.now)
        p.quote = lambda s: b._last().close
        return p, b

    def test_supported_broker(self):
        p, b = self.probe()
        out = p.run()
        self.assertTrue(out["verdict"]["supported"], out["verdict"])
        self.assertEqual((held(b), working(b)), (0, (0, 0)))
        self.assertEqual(max(int(o["qty"]) for o in b._all()), 1)
        json.dumps(out, default=str)

    def test_a_broker_that_differs_is_reported_and_left_clean(self):
        for kw in ({"move": "rest"}, {"move": "both"}, {"move": "refuse"}, {"path": hold}):          # hold: the stop is never touched
            with self.subTest(**kw):
                p, b = self.probe(**kw)
                try:
                    self.assertFalse(p.run()["verdict"]["supported"])
                except RuntimeError:
                    pass
                self.assertEqual((held(b), working(b)), (0, (0, 0)))
        self.assertFalse(bracket_probe.verdict({})["supported"])

    def test_races(self):
        """The second experiment on brokers that behave and on one whose legs both sell."""
        for kw, fine in (({}, True), ({"move": "part"}, True), ({"move": "refuse"}, True), ({"move": "both"}, False)):
            with self.subTest(**kw):
                clock = Clock(utc(10, 30))
                b = BracketAlpaca(clock, N.tape(lambda m: 100.0 if m < 29 else 100.7), **kw)
                b.orders_, b.symbol = [], "SPY"
                p = race_probe.Race(N.AlpacaPaper("PK-test", "s", http=BracketWire(b), sleep=clock.sleep), "SPY", "QQQ", sleep=clock.sleep, now=clock.now, qty=5, rng=random.Random(1))
                p.quote = lambda s: b._last().close
                out = p.run(6)
                self.assertEqual((held(b), working(b)), (0, (0, 0)))
                self.assertEqual((out["result"]["never_reversed"], out["result"]["net"], out["result"]["position_left"]), (fine, 0, 0))
                self.assertEqual(out["result"]["brackets_where_stop_and_target_both_sold"] > 0, not fine)
                self.assertEqual(max(int(o["qty"]) for o in b._all()), 5)
        with self.assertRaises(RuntimeError):                         # executions missing: no verdict, never a good one
            race_probe.result(b.orders_, {})
        with self.assertRaises(SystemExit):
            race_probe.main(["--out", "x.json"])

    def wire(self, p, fails):
        """``fails(method, path, n)``: this request is lost."""
        real, n = p.b.http, [0]

        def http(method, url, headers, body=None):
            n[0] += 1
            if fails(method, url, n[0]):
                raise TimeoutError()
            return real(method, url, headers, body)
        p.b.http = http

    def test_the_clean_up_outlives_a_broker_that_does_not_answer(self):
        """One failed read ended it, and the share stayed."""
        p, b = self.probe()
        p.enter()
        quiet = [p.now() + timedelta(seconds=100)]
        self.wire(p, lambda m, u, n: p.now() < quiet[0])
        p.close()
        self.assertEqual((held(b), working(b)), (0, (0, 0)))
        p, b = self.probe()
        p.enter()
        self.wire(p, lambda m, u, n: True)
        with self.assertRaises(RuntimeError):                         # never silent
            p.close()

    def test_a_second_process_closes_what_a_killed_one_left(self):
        def again(b, p):
            return bracket_probe.Probe.clean_up(p.b, "SPY", "QQQ", p.sleep, p.now)
        p, b = self.probe()
        self.assertTrue(again(b, p))
        p.enter()                                                     # killed here
        self.assertEqual(held(b), 1)
        self.assertFalse(again(b, p))
        self.assertEqual((held(b), working(b)), (0, (0, 0)))
        self.assertTrue(again(b, p))
        p, b = self.probe()
        p.enter()
        real = p.b.position
        p.b.position = lambda s: {"qty": "6"}                         # somebody else bought five more
        n = len(b.orders_)
        with self.assertRaises(bracket_probe.Foreign):
            again(b, p)
        self.assertEqual(len(b.orders_), n)                           # nothing sold
        p.b.position = real
        with self.assertRaises(bracket_probe.Refused):
            bracket_probe.Probe.clean_up(p.b, "QQQ", "QQQ")

    def main(self, module, argv, github, **kw):
        """The command itself on the simulated broker: (exit code, printed, saved)."""
        p, b = self.probe(**kw)
        cls, name = (bracket_probe.Probe, "Probe") if module is bracket_probe else (race_probe.Race, "Race")

        def make(broker, symbol, bot, **k):
            x = cls(p.b, symbol, bot, sleep=p.sleep, now=p.now, **k)
            type(x).quote = property(lambda s: lambda sym: b._last().close, lambda s, v: None)
            return x
        out, old = io.StringIO(), signal.getsignal(signal.SIGTERM)
        with tempfile.TemporaryDirectory() as d, mock.patch.object(module, name, make), mock.patch.dict("os.environ", {"GITHUB_ACTIONS": "true" if github else "", "ALPACA_PAPER_KEY_ID": "PK-test", "ALPACA_PAPER_SECRET": "s", "MYAI_LOG_KEY": "a-key-for-tests-only-0123456789abcdef"}), contextlib.redirect_stdout(out):
            path = os.path.join(d, "o.json")
            try:
                code = module.main([*argv, "--send-paper-orders", "--out", path])
            finally:
                signal.signal(signal.SIGTERM, old)
                cls.quote = None
            with open(path) as f:
                self.assertEqual(os.listdir(d), ["o.json"])
                return code, out.getvalue(), json.load(f), b

    def test_a_broker_that_differs_is_a_red_job(self):
        self.assertEqual(self.main(bracket_probe, [], False)[0], 0)
        for kw in ({"move": "rest"}, {"path": hold}):
            code, _, saved, _ = self.main(bracket_probe, [], False, **kw)
            self.assertEqual((code, saved["verdict"]["supported"]), (1, False))

    def test_the_public_part_has_no_order_size_or_price_and_a_failure_leaves_a_record(self):
        for module, argv in ((bracket_probe, []), (race_probe, ["--rounds", "3"])):
            code, text, saved, b = self.main(module, argv, True)
            self.assertEqual(code, 0)
            private = {str(o[k]) for o in b._all() for k in ("id", "client_order_id", "filled_avg_price", "stop_price", "limit_price") if o.get(k)}
            for x in private:
                self.assertNotIn(f'"{x}"', text + json.dumps(saved))
            self.assertNotIn("qty", text + json.dumps(saved))
            self.assertRegex(saved["raw_hmac"]["record"], "^[0-9a-f]{64}$")
        with mock.patch.object(bracket_probe.Probe, "listed", side_effect=RuntimeError("7 shares at 663.5")):
            code, text, saved, b = self.main(bracket_probe, [], True)
            self.assertEqual((code, saved["failed"], held(b), working(b)), (1, "RuntimeError", 0, (0, 0)))
            self.assertIn("2_moved_target", saved["answers"])
            self.assertNotIn("663.5", text + json.dumps(saved))

    def test_refuses_to_start(self):
        with self.assertRaises(bracket_probe.Refused):
            self.probe(symbol="QQQ")
        with self.assertRaises(bracket_probe.Refused):
            self.probe(is_open=False)
        with self.assertRaises(SystemExit):
            bracket_probe.main(["--out", "x.json"])
        clock = Clock(utc(10, 30))
        b = BracketAlpaca(clock, N.tape(hold), foreign_qty=5)
        for keep in (1, 2):                                           # somebody's position; then only somebody's open order
            b.orders_ = b.orders_[-keep:] if keep == 1 else b.orders_
            with self.assertRaises(bracket_probe.Refused):
                bracket_probe.Probe(N.AlpacaPaper("PK-test", "s", http=BracketWire(b), sleep=clock.sleep), "SPY", "QQQ", clock.sleep, clock.now)


if __name__ == "__main__":
    unittest.main()
