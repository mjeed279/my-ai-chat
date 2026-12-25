"""P0 of 2026-12-24 (storm seed 279): the runner dies right after an entry and nobody placed a stop for 43.5 s.
Both processes run on one clock and one broker account; every request takes time. The runner dies for good
at every single request around entry, partial fill, protection and exit. Judged by the broker's records."""
import unittest
from datetime import timedelta
from unittest import mock

from tests.trading.storm import Shared
from tests.trading.stop_fake import StopAlpaca, StopWire, moving
from tests.trading.test_closer import beside
from tests.trading.test_network_faults import FAULTS, Killed, boom, ours_working, tape
from tests.trading.test_paper import breakout, calls, hold, kinds, utc
from trading import closer, exposure

LAG = 0.07                                          # before and after each request: 0.14 s, as measured live


def both(plan=None, plan2=None, mode="cancel", path=breakout, lag=LAG, minutes=100, alive=None, **kw):
    clock = Shared(utc(9, 58))
    data = tape(path)
    fake, state = StopAlpaca(clock, data, **kw), {"working": True}

    def timed(wire):
        def send(*a):
            clock.sleep(lag)
            try:
                return wire(*a)
            finally:
                clock.sleep(lag)
        return send
    r, _, wire, _ = moving(plan, fake=fake, clock=clock, data=data, mode=mode)
    r.broker.http = timed(wire)
    c, cr, _ = beside(fake, clock, alive or (lambda: state["working"]))
    wire2 = StopWire(fake, plan2)
    cr.exit_mode, cr.quote_fn, cr.broker.http = mode, fake.quote, timed(wire2)
    red = []

    def runner():
        try:
            r.run(max_minutes=minutes)
        except Killed:
            state["dead"] = clock.now()
        finally:
            state["working"] = False
    clock.together(runner, lambda: red.append(not c.run(max_minutes=minutes)))
    r2 = moving(fake=fake, clock=clock, data=data)[0]
    ex = {i: [(t.replace(tzinfo=exposure.NY), q) for t, q, _ in v] for i, v in fake.executions("QQQ", "").items()}
    rep = exposure.report(r2.broker.with_replaced(fake.orders_), "t", clock.now(), (), ex)
    return dict(r=r, cr=cr, b=fake, w=wire, w2=wire2, rep=rep, red=red[0], dead=state.get("dead"))


class Dead(unittest.TestCase):
    def sound(self, x):
        b = x["b"]
        self.assertGreaterEqual(min(q for _, q in x["w"].signs + x["w2"].signs), 0)          # never the other side
        self.assertEqual(len({c[-1] for c in calls(b, "stop")}), len(calls(b, "stop")))
        self.assertLessEqual(len([o for o in b._all() if o["type"] == "stop" and o["status"] == "new" and o["client_order_id"].startswith("t-s-")]), 1)
        self.assertEqual([len(calls(b, k)) <= 1 for k in ("entry", "exit")], [True, True])
        self.assertLessEqual(sum(int(o["filled_qty"]) for o in b._all() if o["side"] == "sell"), sum(int(o["filled_qty"]) for o in b._all() if o["side"] == "buy"))
        self.assertNotEqual(x["rep"]["status"], "unknown", x["rep"])

    def requests(self, first, last, **kw):
        x = both(**kw)
        return [n for n, m, p, at in x["w"].seen if first <= at <= last]

    def test_at_every_request_of_an_entry(self):
        for partial in (None, 20):
            path = {"path": hold, "partial": partial, "minutes": 12}
            for n in self.requests(utc(10, 0), utc(10, 0, 20), **path):
                for when in ("before", "after"):
                    with self.subTest(partial=partial, n=n, when=when):
                        x = both(lambda i, m, p, at: (boom(Killed), when) if i == n else None, **path)
                        self.assertIsNotNone(x["dead"])
                        self.sound(x)
                        for p in x["rep"]["positions"]:
                            self.assertLess(p["no_stop_s"], 5)
                        held = int(float((x["b"].position("QQQ") or {"qty": 0})["qty"]))
                        self.assertIn(held, (0, partial or 49))                              # protected, or closed after five minutes alone
                        self.assertEqual(x["b"].held_for_stops("sell") if held else 0, held)

    def test_at_every_request_of_an_exit(self):
        """``cancel``: dead after the cancel, the exit is finished with the same id. The market order's own time comes on top."""
        for mode in ("cancel", "stop"):
            for n in self.requests(utc(11, 0), utc(11, 0, 20), mode=mode, minutes=70):
                for when in ("before", "after"):
                    with self.subTest(mode=mode, n=n, when=when):
                        x = both(lambda i, m, p, at: (boom(Killed), when) if i == n else None, mode=mode, minutes=70)
                        self.sound(x)
                        self.assertLess(max(p["no_stop_s"] for p in x["rep"]["positions"]), 5)
                        self.assertEqual((x["b"].position("QQQ"), ours_working(x["b"])), (None, []))

    def test_at_the_price_of_the_signal_and_told_apart_from_a_broker_that_is_down(self):
        post = lambda i, m, p, at: (boom(Killed), "after") if m == "POST" else None  # noqa: E731
        x = both(post, path=hold, partial=20, minutes=4, alive=lambda: False)
        stop = next(o for o in x["b"]._all() if o["client_order_id"].startswith("t-s-"))
        self.assertEqual((stop["stop_price"], stop["qty"], stop["side"], stop["status"]), ("100.20", "20", "sell", "new"))
        acting = next(e for e in x["cr"].events if e["kind"] == "closer_acting")
        self.assertEqual((acting["cause"], x["red"]), ("runner_gone", True))
        dark = lambda at: utc(10, 0, 2) <= at < utc(10, 2)  # noqa: E731
        x = both(post, lambda i, m, p, at: (FAULTS["timeout"], "before") if dark(at) else None, path=hold, partial=20, minutes=8)
        blind = next(e for e in x["cr"].events if e["kind"] == "closer_blind")
        self.assertEqual((blind["cause"], x["red"], x["rep"]["status"]), ("broker", True, "breach"))   # no promise while the broker is away
        self.assertEqual(x["b"].held_for_stops("sell"), 20)                                             # and the stop comes right after
        self.assertLess(x["rep"]["positions"][0]["no_stop_s"], 120 + 1)                                 # the failed looks count: no further wait

    def test_two_living_processes_at_once(self):
        """Nobody dies. Slow requests make the closer impatient: still one stop, one exit, and the right size."""
        for mode in ("cancel", "stop"):
            for partial in (None, 20):
                for lag in (0.03, LAG, .2, .35, .6):
                    with self.subTest(mode=mode, partial=partial, lag=lag):
                        x = both(mode=mode, partial=partial, lag=lag, minutes=90)
                        self.sound(x)
                        self.assertEqual((x["b"].position("QQQ"), ours_working(x["b"])), (None, []))
                        if lag <= LAG:
                            self.assertNotIn("closer_acting", kinds(x["cr"]))

    def test_both_act_at_once_and_answers_are_lost(self):
        """The closer waits for nothing here (no ``GRACE``), so it meets the runner inside every entry and exit. On top the
        answer to each order, cancel or look of the one, of the other, or of both is lost, before or after it arrived."""
        met, n_runs = 0, 0
        with mock.patch.object(closer, "GRACE", timedelta(0)), mock.patch.multiple(closer, LOOK_S=.3, IDLE_S=.3, BARE_S=.1):
            for mode, partial, first, last, minutes in (("cancel", 20, utc(10, 0), utc(10, 0, 12), 12), ("cancel", None, utc(11, 0), utc(11, 0, 8), 64), ("stop", None, utc(11, 0), utc(11, 0, 8), 64)):
                kw = dict(mode=mode, partial=partial, minutes=minutes, **({"path": hold} if minutes == 12 else {}))
                for who in ((1,), (2,), (1, 2)):
                    for nth in range(6):
                        for when in ("before", "after"):
                            for writes in (True, False):
                                hits = {1: [], 2: []}

                                def lose(me, hits=hits, who=who, nth=nth, when=when, writes=writes, first=first, last=last):
                                    def plan(i, m, p, at):
                                        if me in who and first <= at <= last and (m != "GET") == writes:
                                            hits[me].append(at)
                                            if len(hits[me]) == nth + 1:
                                                return FAULTS["reset"], when
                                    return plan
                                with self.subTest(mode=mode, partial=partial, who=who, nth=nth, when=when, writes=writes):
                                    x = both(lose(1), lose(2), **kw)
                                    self.sound(x)
                                    self.assertLess(max((p["no_stop_s"] for p in x["rep"]["positions"]), default=0), 5)      # none: the entry never arrived
                                    met += "closer_acting" in kinds(x["cr"])
                                    n_runs += 1
        self.assertEqual(n_runs, 216)
        self.assertGreater(met, 100)                                    # they really met


if __name__ == "__main__":
    unittest.main()
