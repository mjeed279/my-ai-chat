"""The stop for a part of an entry, while another process works on the same position or the entry's own stop
sells in the same moment. Checked at every request: working stops and exits never exceed the position."""
import unittest
from datetime import datetime, timedelta

from tests.trading.test_closer import beside
from tests.trading.test_network_faults import FAULTS, session
from tests.trading.test_part_entry import measured
from tests.trading.test_paper import calls, hold, kinds

LIVE = ("new", "accepted", "held", "partially_filled")


def held(b):
    return sum((1 if o["side"] == "buy" else -1) * int(float(o.get("filled_qty") or 0)) for o in b._all() if o["client_order_id"] != "someone-else-limit")


def outgoing(b):
    """What could still be sold: working stops and exits. A leg sleeps until its entry is complete."""
    asleep = {x["id"] for o in b.orders_ if o["status"] != "filled" for x in o.get("legs") or []}
    return [o for o in b._all() if o["side"] == "sell" and o["status"] in LIVE and o["id"] not in asleep]


def left(o):
    return int(o["qty"]) - int(float(o.get("filled_qty") or 0))


class Case(unittest.TestCase):
    def begin(self, act=None, at=None, fault=None, **kw):
        """A runner whose entry fills in part (20 of 49). ``act(broker, clock)`` runs just before request ``at``."""
        seen = {"over": -10 ** 9, "low": 0, "stops": 0}
        box = {}

        def plan(i, method, path, t):
            b = box.get("b")
            if b is None:
                return None
            self.look(b, seen)
            if act and i == at:
                act(b, box["clock"])
                self.look(b, seen)
            return fault if fault and i == at else None
        r, b, w, clock = session(plan, path=hold, partial=20, **kw)
        box.update(b=b, clock=clock)
        return r, b, w, clock, seen

    def look(self, b, seen):
        out = outgoing(b)
        seen["over"] = max(seen["over"], sum(map(left, out)) - max(0, held(b)))
        seen["low"] = min(seen["low"], held(b))
        seen["stops"] = max(seen["stops"], sum(o["type"] == "stop" for o in out))

    def around(self):
        r, b, w, _, _ = self.begin()
        r.run(max_minutes=10)
        first = next(n for n, m, *_ in w.seen if m == "POST")
        return range(first + 1, max(n for n, *_ in w.seen if n < first + 26) + 1)

    def placing(self):
        """The number of the request that places the stop."""
        r, b, w, _, _ = self.begin()
        r.run(max_minutes=10)
        return [n for n, m, *_ in w.seen if m == "POST"][1]

    def sound(self, r, b, seen, flat=None):
        self.look(b, seen)
        self.assertLessEqual(seen["over"], 0)
        self.assertEqual(seen["low"], 0)
        self.assertLessEqual(seen["stops"], 1)
        self.assertEqual(len({c[-1] for c in calls(b, "stop")}), len(calls(b, "stop")))
        self.assertEqual(sum(left(o) for o in outgoing(b) if o["type"] == "stop"), held(b))      # exactly the position, also when it is 0
        if flat is not None:
            self.assertEqual(held(b) == 0, flat)


class Together(Case):
    def test_the_closer_closes_at_every_moment_of_it(self):
        """The closer acts only after 45 bare seconds; here it does at any moment, and its answers may be lost."""
        for n in self.around():
            for lost in (None, "POST", "DELETE"):
                with self.subTest(n=n, lost=lost):
                    def act(b, clock):
                        done = []
                        c, cr, wire = beside(b, clock, plan=lambda i, m, p, t: (FAULTS["timeout"], "after") if m == lost and not done.append(1) and len(done) == 1 else None)
                        cr.flatten("bare")
                    r, b, w, clock, seen = self.begin(act, n)
                    r.run(max_minutes=20)
                    if n == self.placing():                     # between the last look and the stop: no client can see that
                        self.assertEqual((seen["over"], seen["low"]), (20, 0))
                        gone = next(o for o in b._all() if o["client_order_id"].startswith("t-s-"))
                        self.assertEqual(gone["status"], "canceled")
                        self.assertLess(datetime.fromisoformat(gone["canceled_at"].replace("Z", "+00:00")) - datetime.fromisoformat(gone["submitted_at"].replace("Z", "+00:00")), timedelta(seconds=2))
                        self.assertEqual((held(b), outgoing(b)), (0, []))
                        continue
                    self.sound(r, b, seen, flat=True)

    def test_another_process_protects_at_every_moment_of_it(self):
        for n in self.around():
            for fault in (None, (FAULTS["timeout"], "before"), (FAULTS["timeout"], "after")):
                with self.subTest(n=n, fault=fault and fault[1]):
                    r, b, w, clock, seen = self.begin(lambda b, c: beside(b, c)[1].reconcile(), n, fault)
                    r.run(max_minutes=20)
                    self.sound(r, b, seen)


class Surplus(Case):
    def test_a_surplus_stop_that_sells_is_a_critical_breach(self):
        """The one moment no client can close: the position goes between the last look and the stop, and the stop
        sells at once, in whole or in part. The position is reversed: red, closed, and no entry any more today."""
        n = self.placing()
        for sold in (1, 7, 20):
            with self.subTest(sold=sold):
                r, b, w, clock, seen = self.begin(lambda b, k: beside(b, k)[1].flatten("bare"), n)
                real = b.submit_stop

                def submit(*a):
                    o = real(*a)
                    b._fill(o, sold, 100.2)
                    return o
                b.submit_stop = submit
                r.run(max_minutes=60)
                self.look(b, seen)
                self.assertEqual(seen["low"], -sold)             # it did happen
                self.assertTrue(r.failed)
                self.assertIn("position_flipped", kinds(r))
                self.assertIn("position_flipped", r.blocks)
                self.assertEqual((held(b), outgoing(b)), (0, []))
                self.assertEqual(len(calls(b, "entry")), 1)
                rep = measured(r, b)
                self.assertEqual(rep["status"], "breach")
                self.assertTrue(any(x["flipped"] for x in rep["positions"]))
                # the next process of the day finds it in the broker's records and does not enter either
                r2, _, _, _ = session(fake=b, clock=clock, path=hold)
                r2.run(max_minutes=30)
                self.assertTrue(r2.failed)
                self.assertIsNotNone(r2.entries_blocked)
                self.assertEqual(len(calls(b, "entry")), 1)


class Sold(Case):
    def test_the_own_stop_sells_while_it_is_cancelled(self):
        """It should be asleep. If the broker lets it sell all the same, the new stop is for what is left."""
        for sold in (1, 3, 19, 20):
            for when in ("before", "at", "after"):
                with self.subTest(sold=sold, when=when):
                    r, b, w, clock, seen = self.begin()
                    real, done = b.cancel, []

                    def cancel(oid):
                        o = b.order(oid)
                        if o["type"] != "stop" or o["id"][:3] != "leg" or done:
                            return real(oid)
                        done.append(1)
                        if when == "after":
                            real(oid)
                            status, ended = o["status"], o["canceled_at"]
                        b._fill(o, sold, 100.2)
                        if when == "after":
                            o.update(status=status, canceled_at=ended)
                        elif when == "at":
                            o.update(status="canceled", canceled_at=o["updated_at"])
                        else:
                            real(oid)
                    b.cancel = cancel
                    r.run(max_minutes=20)
                    self.assertTrue(done)
                    self.sound(r, b, seen, flat=sold == 20)
                    self.assertEqual(held(b), 20 - sold)


if __name__ == "__main__":
    unittest.main()
