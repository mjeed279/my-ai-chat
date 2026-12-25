"""P0 of 2026-12-24 (storm seed 279): the runner dies right after an entry and nobody placed a stop for 43.5 s.
Both processes run on one clock and one broker account; every request takes time. The runner dies for good
at every single request around entry, partial fill, protection and exit. Judged by the broker's records."""
import random
import unittest
from datetime import timedelta
from unittest import mock

from tests.trading.storm import Shared
from tests.trading.stop_fake import StopAlpaca, StopWire, moving
from tests.trading.test_closer import beside
from tests.trading.test_network_faults import FAULTS, Killed, boom, on_sale, ours_working, tape
from tests.trading.test_paper import breakout, calls, hold, kinds, utc
from trading import closer, exposure

LAG = 0.07                                          # before and after each request: 0.14 s, as measured live


def both(plan=None, plan2=None, mode="cancel", path=breakout, lag=LAG, minutes=100, alive=None, lags=None, hook=None, **kw):
    clock = Shared(utc(9, 58))
    data = tape(path)
    fake, state = StopAlpaca(clock, data, **kw), {"working": True}

    def timed(wire, wait):
        def send(method, *a):
            clock.sleep(wait())
            try:
                if hook:
                    hook(fake, clock, method, a[0], a[2] if len(a) > 2 else None)
                return wire(method, *a)
            finally:
                clock.sleep(wait())
        return send
    wait1, wait2 = lags or (lambda: lag, lambda: lag)
    r, _, wire, _ = moving(plan, fake=fake, clock=clock, data=data, mode=mode)
    r.broker.http = timed(wire, wait1)
    c, cr, _ = beside(fake, clock, alive or (lambda: state["working"]))
    wire2 = StopWire(fake, plan2)
    cr.exit_mode, cr.quote_fn, cr.broker.http = mode, fake.quote, timed(wire2, wait2)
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
        self.assertLessEqual(max(x["w"].over, x["w2"].over), 0)                              # nor ever more on sale than is held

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

    def test_the_runner_dies_at_a_part_filled_entry_at_the_live_speed(self):
        """Whenever the closer happens to look: counted from its first look, 3 of 150 deaths left more than five seconds (seeds
        115, 118, 132; third review). It now counts from the moment that the broker names."""
        worst = 0
        for seed in (115, 118, 132, *range(30)):
            rng = random.Random(seed)
            off = [rng.uniform(0, 2.4)]
            lag = lambda rng=rng: .0636 * rng.uniform(.4, 1.8)  # noqa: E731
            x = both(lambda i, m, p, at: (boom(Killed), "after") if m == "POST" else None, lags=(lag, lambda off=off, lag=lag: off.pop() if off else lag()), path=hold, minutes=4, partial=20)
            self.sound(x)
            worst = max(worst, x["rep"]["positions"][0]["entry_no_stop_s"])
        self.assertLess(worst, 4.2)

    def test_two_living_processes_and_requests_of_every_length(self):
        """Fixed times never let the closer read the book between two requests of the runner's repair. The seeds are
        those where two stops worked for the same shares (review of #149): forced where the broker takes both."""
        for seed in (21, 50, 173, *range(12)):
            rng = random.Random(seed)
            slow, q = [rng.choice((.07, .1, .13)) for _ in "rc"], rng.choice((.02, .05, .1))

            def lag(n, slow=slow, q=q):
                rng = random.Random(seed + 1 + n)
                return lambda: rng.uniform(.4, 1.5) if rng.random() < q else slow[n] * rng.uniform(.3, 1.7)
            with self.subTest(seed=seed):
                x = both(lags=(lag(0), lag(1)), partial=20, minutes=20, path=hold)
                self.sound(x)

    def test_the_other_process_protects_between_our_cancel_and_our_look(self):
        """The runner ends a stop of the wrong size; meanwhile the closer's new one works. No second one with the next number,
        and "insufficient quantity" is no reason to sell either."""
        for refuses in (False, True):
            r, b, _, _ = moving(data=tape(hold), partial=20)
            r.run(max_minutes=5)
            qty = int(float(b.position("QQQ")["qty"]))
            for o in b._all():
                if o["type"] == "stop" and o["status"] == "new":
                    r.cancel(o["id"])
            was, send = r.safe_book(), r.broker.submit_stop
            theirs = lambda: send("QQQ", qty, -1, 100.2, f"t-s-{was.key}-{was.n_stops}")  # noqa: E731
            if refuses:
                def refused(*a):
                    theirs()
                    raise RuntimeError("POST /v2/orders -> 403: insufficient qty available for order")
                r.broker.submit_stop = refused
            else:
                was.open_ours = [{"id": "gone", "type": "stop", "side": "sell", "stop_price": "100.20", "qty": "7", "filled_qty": "0", "status": "new", "client_order_id": "t-s-old"}]
                r.cancel_and_settle = lambda orders: theirs() is not None
            with self.subTest(refuses=refuses):
                self.assertFalse(r.ensure_protection(was))
                self.assertEqual(on_sale(b), 0)
                self.assertNotIn("protection_failed", r.blocks)
                self.assertTrue(r.ensure_protection(r.safe_book()))
                self.assertEqual(int(float(b.position("QQQ")["qty"])), qty)

    def test_nothing_held_and_a_stop_of_ours_still_working(self):
        """The runner is dead and the owner has sold: the closer ends the stop, or it would open the other side."""
        def by_hand(fake, clock, method, path, body):
            if method == "POST" and body["client_order_id"].startswith("t-s-") and not hasattr(fake, "sold"):
                fake.sold = True
                fake._fill(fake._add({"client_order_id": "owner", "side": "sell", "type": "market", "qty": "20", "filled_qty": "0", "status": "new"}), 20, 100.7)
        fall = lambda m: 100.0 if m < 29 else 100.7 if m < 50 else 99.0  # noqa: E731
        x = both(lambda i, m, p, at: (boom(Killed), "after") if m == "POST" else None, hook=by_hand, path=fall, partial=20, minutes=70)
        self.assertIn("closer_cancelled_leftover", kinds(x["cr"]))
        self.assertEqual((x["b"].position("QQQ"), ours_working(x["b"])), (None, []))

    def test_a_position_that_has_turned_is_closed_and_never_protected(self):
        clock = Shared(utc(10, 30))
        b = StopAlpaca(clock, tape(hold))
        e = b._add({"client_order_id": "t-e-202601200959L", "side": "buy", "type": "market", "qty": "20", "filled_qty": "0", "status": "new", "legs": []})
        b._fill(e, 20, 100.7)
        for n in range(2):
            b._fill(b._add({"client_order_id": f"t-s-202601200959L-{n}", "side": "sell", "type": "stop", "stop_price": "100.20", "qty": "20", "filled_qty": "0", "status": "new"}), 20, 100.2)
        c, cr, _ = beside(b, clock, lambda: False)
        clock.together(lambda: c.run(max_minutes=2))
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(len([o for o in b._all() if o["type"] == "stop"]), 2)
        self.assertEqual(next(e["reason"] for e in cr.events if e["kind"] == "closer_acting"), "flipped")

    def test_a_broker_that_says_too_many_requests_is_asked_less(self):
        clock = Shared(utc(10, 30))
        c, cr, _ = beside(StopAlpaca(clock, tape(hold)), clock, lambda: False)
        c.bare_since = clock.now()
        self.assertEqual(c.pace(), closer.BARE_S)
        clock.t += timedelta(seconds=16)
        self.assertEqual(c.pace(), closer.LOOK_S)
        cr.broker.told_off = cr.mono()
        self.assertEqual(c.pace(), 5.0)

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
