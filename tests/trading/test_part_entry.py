"""An entry that fills in part: its own stop sleeps until the rest has filled, so the part is bare. In every exit mode."""
import unittest
from datetime import timedelta

from tests.trading.test_network_faults import FAULTS, session
from tests.trading.test_paper import calls, hold, kinds
from trading import exposure


def measured(r, b):
    ex = {i: [(t.replace(tzinfo=exposure.NY), q) for t, q, _ in v] for i, v in b.executions("QQQ", "").items()}
    return exposure.report(b.orders_, "t", r.now(), (), ex)


def slow(r, wire, clock, s):
    """Every request takes ``s`` seconds."""
    def send(*a):
        clock.sleep(s / 2)
        out = wire(*a)
        clock.sleep(s / 2)
        return out
    r.broker.http = send


class PartEntry(unittest.TestCase):
    def test_the_part_is_covered_within_the_limit(self):
        for lag, most in ((0, 1.51), (0.15, 3), (0.28, 4.7)):
            with self.subTest(lag=lag):
                r, b, w, clock = session(path=hold, partial=20)
                slow(r, w, clock, lag)
                r.run(max_minutes=20)
                x = measured(r, b)["positions"][0]
                self.assertLess(x["entry_no_stop_s"], most)
                self.assertEqual((x["exit_no_stop_s"], x["other_no_stop_s"]), (0.0, 0.0))
                self.assertEqual([c[1:3] for c in calls(b, "stop")], [(20, 100.2)])
                self.assertEqual(b.held_for_stops("sell"), 20)
                self.assertIn("part_covered", kinds(r))

    def test_a_broker_too_slow_to_protect_a_part_gets_no_entry(self):
        for lag in (0.35, 0.55, 2.0):
            with self.subTest(lag=lag):
                r, b, w, clock = session(path=hold, partial=20)
                slow(r, w, clock, lag)
                r.run(max_minutes=20)
                self.assertEqual(calls(b, "entry"), [])
                self.assertIn("broker_slow", [e.get("reason") for e in r.events])

    def test_every_request_around_the_entry_fails_once(self):
        """One stop, exactly the part, whatever is lost; what takes longer is a breach, not a silence."""
        r, b, w, _ = session(path=hold, partial=20)
        r.run(max_minutes=10)
        first = next(n for n, m, *_ in w.seen if m == "POST")
        for n in range(first, first + 18):
            for fault in ("timeout", "503", "empty"):
                for when in ("before", "after"):
                    with self.subTest(n=n, fault=fault, when=when):
                        r, b, w, _ = session(lambda i, m, p, at: (FAULTS[fault], when) if i == n else None, path=hold, partial=20)
                        r.run(max_minutes=20)
                        self.assertEqual(int(float((b.position("QQQ") or {"qty": 0})["qty"])), b.held_for_stops("sell"))
                        self.assertLessEqual(len(calls(b, "stop")), 1)
                        rep = measured(r, b)
                        self.assertTrue(rep["status"] == "ok" or r.failed, rep)

    def test_the_causes_found_case_by_case(self):
        """24 stress sessions of 2026-12-24 were over 5 s at the entry. What could be removed stays removed. The broker
        takes 0.4 s a request, and one answer after the entry goes wrong."""
        def once(method, part, fault, when):
            done = []
            return lambda i, m, p, at: (FAULTS[fault], when) if box and m == method and part in p and not done.append(1) and len(done) == 1 else None
        for name, plan in (("the cancel never arrived, but something said 200", ("DELETE", "/orders/id", "empty", "before")),
                           ("the cancel of the sleeping stop likewise", ("DELETE", "/orders/leg", "empty", "before")),
                           ("the position came as nonsense", ("GET", "/positions/", "wrong_shape", "after")),
                           ("the first look failed", ("GET", "/orders/id", "timeout", "after"))):
            with self.subTest(name):
                box = []
                r, b, w, clock = session(once(*plan), path=hold, partial=20)
                send = b.submit_entry
                b.submit_entry = lambda *a: (box.append(1), send(*a))[1]
                slow(r, w, clock, .4)
                r.broker.slow = lambda: None        # the live run refuses to enter with so slow a broker; what follows an entry is tested here
                r.run(max_minutes=20)
                self.assertLess(measured(r, b)["positions"][0]["entry_no_stop_s"], 5)
                self.assertEqual(b.held_for_stops("sell"), 20)
                self.assertEqual(len(calls(b, "stop")), 1)

    def test_no_wait_for_the_rest_when_the_broker_is_slow(self):
        for lag in (.42, .55, .6):                              # without any fault three of the 24 were over
            r, b, w, clock = session(path=hold, partial=20)
            slow(r, w, clock, lag)
            r.broker.slow = lambda: None        # the live run refuses to enter with so slow a broker; what follows an entry is tested here
            r.run(max_minutes=20)
            self.assertLess(measured(r, b)["positions"][0]["entry_no_stop_s"], 5, lag)

    def test_a_sleeping_stop_that_ends_slowly_does_not_cost_the_new_one(self):
        """The broker shows ``pending_cancel`` for a while: 49 and 20 looked like the wrong size, and both went."""
        for seconds in (.3, 1, 2, 4, 90):
            with self.subTest(seconds):
                r, b, w, clock = session(path=hold, partial=20)
                real, tick, ends = b.cancel, b.tick, {}

                def cancel(oid, b=b, clock=clock, real=real, ends=ends, seconds=seconds):
                    o = next(x for x in b._all() if x["id"] == oid)
                    if oid.startswith("leg") and o["status"] == "held":
                        o["status"], ends[oid] = "pending_cancel", clock.now() + timedelta(seconds=seconds)
                    elif oid not in ends:
                        real(oid)

                def step(b=b, clock=clock, tick=tick, ends=ends):
                    for o in b._all():
                        if clock.now() >= ends.get(o["id"], clock.now() + timedelta(1)):
                            o["status"] = "canceled"
                            o["canceled_at"] = o["updated_at"] = clock.now().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                            del ends[o["id"]]
                    tick()

                def entry(*a, send=b.submit_entry):
                    o = send(*a)
                    for x in o["legs"]:
                        x["status"] = "held"
                        x.pop("_live_from", None)
                    return o
                b.cancel, b.tick, b.submit_entry = cancel, step, entry
                slow(r, w, clock, .07)
                r.run(max_minutes=20)
                self.assertEqual([(o["client_order_id"][-1], o["qty"], o["status"]) for o in b._all() if o["type"] == "stop" and o["status"] == "new"], [("0", "20", "new")])
                self.assertEqual(len(calls(b, "stop")), 1)
                self.assertLessEqual([e["kind"] for e in r.events].count("extra_stop_ending"), 1)
                self.assertEqual(r.failed, seconds > 60)        # a stop too many for so long is no good day

    def test_the_looks_at_what_nobody_can_repair_become_slower(self):
        r, b, w, clock = session(path=hold)
        r.run(max_minutes=35)
        real = b.position
        b.position = lambda s: {**(real(s) or {}), "qty": "60"}
        r.exposed, r.exposed_at = True, None
        slow(r, w, clock, .07)
        n = len(w.seen)
        r.pause(60)
        self.assertLess(len(w.seen) - n, 110)

    def test_a_refused_stop_goes_the_old_way(self):
        r, b, w, _ = session(path=hold, partial=20, stop_fail=True)
        r.run(max_minutes=20)
        self.assertIn("part_cover_failed", kinds(r))
        self.assertIsNone(b.position("QQQ"))                    # no stop to be had: closed
        self.assertTrue(r.failed)

    def test_a_whole_entry_is_as_before(self):
        r, b, w, _ = session(path=hold)
        r.run(max_minutes=20)
        self.assertEqual(calls(b, "stop"), [])
        self.assertNotIn("part_covered", kinds(r))


if __name__ == "__main__":
    unittest.main()
