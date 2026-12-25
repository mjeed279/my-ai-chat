"""``exit_mode: stop``: the exit is the position's own stop, moved. Isolated: no configuration can switch it on."""
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from unittest import mock

from tests.trading.stop_fake import LIVE, StopAlpaca, StopWire, moving, own
from tests.trading.test_network_faults import FAULTS, Killed, boom, tape
from tests.trading.test_paper import CFG, TODAY, FakeAlpaca, calls, hold, kinds, utc
from trading import closer, exposure
from trading import paper as P

BIG = 1e9


def measured(r):
    """From the broker's own records, with the replaced orders asked for by id."""
    b = r.broker
    rows = b.with_replaced(b.orders("QQQ", "2026-01-20T00:00:00Z"))
    ex = {i: [(t.replace(tzinfo=exposure.NY), q) for t, q, _ in v] for i, v in b.executions("QQQ", "2026-01-20T00:00:00Z").items()}
    return exposure.report(rows, "t", r.now(), (), ex)


class Moving(unittest.TestCase):
    def clean(self, r, b, wire, covered=True):
        self.assertIsNone(b.position("QQQ"))
        self.assertGreaterEqual(min(q for _, q in wire.signs), 0)
        self.assertEqual([o["client_order_id"] for o in b._all() if o["status"] in LIVE and o["client_order_id"] != "someone-else-limit"], [])
        r.broker.http = StopWire(b)
        rep = measured(r)
        if covered:
            self.assertEqual((rep["status"], rep["worst_no_stop_s"]), ("ok", 0.0))
        sold = sum(own(o) for o in b._all() if o["side"] == "sell")
        self.assertEqual(sold, sum(c[2] for c in calls(b, "entry")))
        return rep

    def test_the_same_exit_without_a_second_bare(self):
        """Every way a fill can come; ``cancel`` under the same conditions beside it."""
        for kw in ({}, {"exit_delay": 3}, {"exit_delay": 8}, {"parts": True}, {"parts": True, "exit_delay": 3}):
            with self.subTest(kw):
                r, b, w, _ = moving(**kw)
                r.run(max_minutes=80)
                self.clean(r, b, w)
                self.assertFalse(r.failed)
                self.assertNotIn("exit", [x[0] for x in b.log])         # no second order was ever sent
                old, c, _, _ = moving(mode="cancel", **kw)
                old.run(max_minutes=80)
                self.assertGreaterEqual(measured(old)["worst_no_stop_s"], kw.get("exit_delay", 0))
                self.assertEqual([x[1:4] for x in calls(b, "entry")], [x[1:4] for x in calls(c, "entry")])

    def test_a_slow_fill_is_no_breach_any_more(self):
        r, b, w, _ = moving(exit_delay=25)
        r.run(max_minutes=80)
        self.clean(r, b, w)

    def test_a_stop_that_stood_on_its_own_is_moved_and_measured_the_same(self):
        """An entry without a leg gets a stop of ours; found by the storm, seed 3: once moved, its
        predecessor was read as an inactive leg, and an hour of protection as an hour without."""
        r, b, w, _ = moving(stop_leg=False)
        r.run(max_minutes=80)
        rep = self.clean(r, b, w, covered=False)
        self.assertLess(rep["worst_no_stop_s"], 1)
        self.assertEqual([o["client_order_id"].split("-")[1] for o in b.gone], ["s"])

    def test_every_answer_lost_before_and_after(self):
        for name in FAULTS:
            for when in ("before", "after"):
                for n in (1, 2, 5):
                    with self.subTest(name, when=when, n=n):
                        hit = []

                        def plan(i, m, p, at):
                            if m == "PATCH" and len(hit) < n:
                                hit.append(p)
                                return FAULTS[name], when
                        r, b, w, _ = moving(plan)
                        r.run(max_minutes=80)
                        self.clean(r, b, w)
                        self.assertTrue(hit)

    def test_the_old_stop_fills_while_it_is_moved(self):
        for race in ("full", "part", "part_shown", "rest"):
            with self.subTest(race):
                r, b, w, _ = moving(race=race)
                r.run(max_minutes=80)
                self.clean(r, b, w)
                if race != "full":                              # both orders are in the measurement
                    self.assertEqual(sum(o["status"] == "replaced" and int(o["filled_qty"]) > 0 for o in b.gone), 1)

    def test_a_successor_of_the_wrong_size_is_never_silent(self):
        """If a broker gave the successor the full size after a partial fill, it could sell too much
        before anybody can act. That cannot be prevented here, only seen: the job is red."""
        r, b, w, _ = moving(race="loose")
        r.run(max_minutes=80)
        self.assertTrue({"position_flipped", "foreign_position"} & set(kinds(r)), kinds(r)[-12:])      # it sold too much at once
        self.assertTrue(r.failed)
        self.assertIsNotNone(r.entries_blocked)
        self.assertIsNone(b.position("QQQ"))
        r, b, w, _ = moving(race="loose", exit_delay=5)         # with time to act it is withdrawn
        r.run(max_minutes=80)
        self.assertIn("exit_move_wrong_size", kinds(r))
        self.assertGreaterEqual(min(q for _, q in w.signs), 0)
        self.assertIsNone(b.position("QQQ"))

    def test_close_to_the_stop_it_is_watched_and_then_moved_never_taken_away(self):
        """0.03% above its stop, for good. The stop is watched for 20 s; then it is moved like any other. The 48 stress
        sessions of 2026-12-24 over 5 s had one cause: here the stop was cancelled and a market order had to fill."""
        data = [replace(x, open=100.23, high=100.24, low=100.21, close=100.23) if x.ts.date() == TODAY and x.ts.hour * 60 + x.ts.minute >= 11 * 60 - 1 else x for x in tape(None)]
        for race in (None, "full", "part", "part_shown", "rest"):
            for delay in (0, 3, 25):
                with self.subTest(race=race, delay=delay):
                    r, b, w, _ = moving(data=data, race=race, exit_delay=delay)
                    r.run(max_minutes=80)
                    self.assertIn("exit_near_stop", kinds(r))
                    self.assertFalse(r.failed)
                    self.clean(r, b, w)
                    self.assertEqual(measured(r)["positions"][0]["exit_no_stop_s"], 0.0)

    def test_the_rest_of_the_entry_fills_while_it_is_cancelled(self):
        """Whatever the cancel finds, the shares are counted again and exactly one stop covers them all."""
        lost = lambda when: lambda i, m, p, at: (FAULTS["timeout"], when) if m == "DELETE" and not done.append(1) and len(done) == 1 else None  # noqa: E731
        # ``over``: working stops and exits together never exceeded the position, at any request.
        for rest in (None, "at_cancel", 0.3, 2, 9, 11, 15):
            for when in (None, "before", "after"):
                for delay, family in ((0, False), (2, False), (0, True)):
                    with self.subTest(rest=rest, when=when, delay=delay, family=family):
                        done = []
                        r, b, w, _ = moving(lost(when) if when else None, partial=20, rest=rest, exit_delay=delay, family=family)
                        r.run(max_minutes=80)
                        self.assertIsNone(b.position("QQQ"))
                        self.assertGreaterEqual(min(q for _, q in w.signs), 0)
                        rep = measured(r)
                        self.assertNotEqual(rep["status"], "unknown", rep)
                        self.assertFalse(any(x["flipped"] for x in rep["positions"]))
                        if rest in (None, "at_cancel", 0.3, 2):
                            self.assertLess(rep["worst_no_stop_s"], 5)
                        else:                                   # a cancel that Alpaca leaves pending this long is over the limit, and it is counted
                            self.assertEqual(rep["status"], "breach")
                        self.assertLessEqual(w.over, 0)

    def test_the_new_stop_is_placed_while_the_rest_fills(self):
        """The answer to the replacement stop is lost at the same time: one stop, the right size, nothing sold twice."""
        for rest in (None, "at_cancel", 0.3, 2, 11, 15):
            for when in ("before", "after"):
                with self.subTest(rest=rest, when=when):
                    posts = []
                    r, b, w, _ = moving(lambda i, m, p, at: (FAULTS["timeout"], when) if m == "POST" and not posts.append(1) and len(posts) == 2 else None, partial=20, rest=rest)
                    r.run(max_minutes=80)
                    self.assertIsNone(b.position("QQQ"))
                    self.assertGreaterEqual(min(q for _, q in w.signs), 0)
                    self.assertLessEqual(w.over, 0)
                    self.assertNotEqual(measured(r)["status"], "unknown")

    def test_the_wait_for_the_fill_is_told_apart_from_protection(self):
        r, b, w, _ = moving(exit_delay=7)
        r.run(max_minutes=80)
        x = measured(r)["positions"][0]
        self.assertEqual((x["no_stop_s"], x["triggered_s"], x["unknown_s"], x["without_s"]), (0.0, 7.0, 0.0, 0.0))
        self.assertAlmostEqual(x["working_s"] + 7, x["seconds"], places=2)
        self.assertIsNotNone(next(e for e in r.events if e["kind"] == "exit_moved")["slippage_bps"])

    def test_death_at_every_request_around_the_exit(self):
        r, b, w, _ = moving()
        r.run(max_minutes=80)
        around = [i for i, m, p, at in w.seen if utc(11, 0) <= at <= utc(11, 1)]
        self.assertGreater(len(around), 10)
        for kw in ({}, {"exit_delay": 8}):
            for n in around:
                for when in ("before", "after"):
                    with self.subTest(n=n, when=when, **kw):
                        r, b, w, clock = moving(lambda i, m, p, at: (boom(Killed), when) if i == n else None, **kw)
                        try:
                            r.run(max_minutes=80)
                        except Killed:
                            clock.sleep(40)
                            r, _, w2, _ = moving(fake=b, clock=clock)
                            r.run(max_minutes=60)
                            w.signs += w2.signs
                        self.clean(r, b, w)

    def test_the_price_runs_away(self):
        """The price jumps up after the move: the stop follows, the position is covered all the time."""
        up = lambda m: 100.0 if m < 30 else 100.7 + .1 * (m - 29) if m < 90 else 100.9 + .3 * (m - 90) if m < 100 else 104.0  # noqa: E731
        for kw in ({}, {"above": False}):
            with self.subTest(kw):
                r, b, w, _ = moving(path=up, **kw)
                r.run(max_minutes=390)
                self.assertGreaterEqual(min(q for _, q in w.signs), 0)
                self.assertIsNone(b.position("QQQ"))
                if not kw:
                    self.clean(r, b, w)

    def test_a_halt_during_the_move(self):
        for start in (utc(10, 59, 50), utc(11, 0, 2), utc(11, 0, 4)):
            for kw in ({}, {"exit_delay": 3}, {"parts": True, "exit_delay": 1}):
                with self.subTest(start=start, **kw):
                    r, b, w, _ = moving(halts=[(start, start + timedelta(minutes=5))], **kw)
                    r.run(max_minutes=80)
                    self.clean(r, b, w)
                    self.assertNotIn("exit", [x[0] for x in b.log])

    def test_the_last_minute_may_take_the_stop_away_and_says_so(self):
        r, b, w, _ = moving(path=hold, start=utc(9, 55), above=False)
        with mock.patch.object(StopAlpaca, "move_stop", side_effect=RuntimeError("PATCH /v2/orders -> 422: no")):
            r.run(max_minutes=400)
        self.assertIsNone(b.position("QQQ"))
        self.assertIn("unsafe_exit", kinds(r))
        self.assertTrue(r.failed)

    def test_others_shares_and_orders_stay(self):
        r, b, w, _ = moving(foreign_qty=100)
        r.run(max_minutes=80)
        self.assertEqual(b.position("QQQ")["qty"], "100")
        self.assertEqual(b.foreign_open["status"], "new")

    def test_the_closer_and_the_runner_move_the_same_stop(self):
        """The closer steps in at every request of the runner's exit, or the other way round."""
        r, b, w, _ = moving()
        r.run(max_minutes=80)
        around = [i for i, m, p, at in w.seen if utc(11, 0) <= at <= utc(11, 1)]
        for kw in ({}, {"exit_delay": 4}, {"parts": True}):
            for n in around:
                with self.subTest(n=n, **kw):
                    box = {}

                    def plan(i, m, p, at):
                        if i == n:
                            box["on"] = True
                            other, _, w2, _ = moving(fake=box["b"], clock=box["c"])
                            other.close_out("closer_bare", box["c"].now() + timedelta(minutes=2))
                            box["w"] = w2
                    r, b, w, c = moving(None, **kw)
                    box.update(b=b, c=c)
                    r.broker.http = w = StopWire(b, plan)
                    r.run(max_minutes=80)
                    w.signs += box["w"].signs
                    self.clean(r, b, w)


class Compound(unittest.TestCase):
    """ChatGPT's eight points of 2026-12-24 at once: fills during the move, its answer lost and the move carried out
    late, executions listed late, the network and the quotes gone for a while. Judged by the broker's records."""

    def one(self, race=None, late=None, lag=0, out=None, **kw):
        s = utc(11, 0, 2) + timedelta(seconds=(out or (0, 0))[0])
        dark = lambda at: bool(out) and s <= at < s + timedelta(seconds=out[1])  # noqa: E731
        r, b, w, clock = moving(lambda i, m, p, at: (FAULTS["timeout"], "before") if dark(at) else None, race=race, late=late, exec_lag=lag,
                                quote_age=lambda now: None if dark(now) else 0, **kw)
        r.run(max_minutes=80)
        clock.sleep(30)
        b.exec_lag = 0
        self.assertIsNone(b.position("QQQ"))                                                             # out
        self.assertEqual([o["id"] for o in b._all() if o["status"] in LIVE and o["client_order_id"] != "someone-else-limit"], [])   # 8: nothing left
        self.assertGreaterEqual(min(q for _, q in w.signs), 0)
        self.assertLessEqual(w.over, 0)
        self.assertTrue(all(len(v) == 1 for v in b.asked.values()))                                      # 5: one stop, one id, however often it is asked
        self.assertEqual(len(b.patched), len(set(b.patched)))
        r.broker.http = StopWire(b)
        r.broker.replaced.clear()
        rep = measured(r)
        self.assertNotEqual(rep["status"], "unknown", rep)
        x = rep["positions"][0]
        self.assertLessEqual(max(x["exit_no_stop_s"], x["other_no_stop_s"]), 5)                          # 6, 7
        return r, b

    def test_all_of_them_together(self):
        for race in ("full", "part", "part_shown", "rest"):
            for late in (None, .6, 5, 20):
                for lag, out, d in ((0, None, 0), (4, None, 3), (1, (0, 12), 3), (4, (1, 45), 0), (1, (3, 8), 3), (4, (-1, 20), 3)):
                    with self.subTest(race=race, late=late, lag=lag, out=out, delay=d):
                        self.one(race, late, lag, out, exit_delay=d)

    def test_without_a_fresh_quote_the_stop_stays(self):
        start = utc(11, 0, 2)
        for age, flat in ((lambda n: None if n < start + timedelta(seconds=30) else 0, "11:00"), (lambda n: 2.5 if n < start + timedelta(minutes=5) else 0, "11:05"), (lambda n: 1.5, "11:00")):
            r, b, w, _ = moving(quote_age=age, exit_delay=1)
            r.run(max_minutes=80)
            x = measured(r)["positions"][0]
            self.assertEqual((x["end"][11:16], x["exit_no_stop_s"], x["other_no_stop_s"]), (flat, 0.0, 0.0))
        r, b, w, _ = moving(quote_age=lambda n: 20, exit_delay=1)           # never one: only the last minute takes the stop away
        r.run(max_minutes=390)
        x = measured(r)["positions"][0]
        self.assertEqual((x["end"][11:16], x["exit_no_stop_s"], r.failed), ("15:59", 1.0, True))

    def test_a_quote_that_grows_old_before_it_is_used_is_read_again(self):
        r, b, w, clock = moving(exit_delay=1)
        real, slow = r.near, []

        def near(*x):
            if len(slow) < 2:
                slow.append(1)
                clock.sleep(3)                                  # something between the read and the request took long
            return real(*x)
        r.near = near
        r.run(max_minutes=80)
        self.assertEqual(kinds(r).count("exit_price_stale"), 2)
        self.assertLessEqual(next(e for e in r.events if e["kind"] == "exit_moved")["price_age_s"], 2)
        self.assertEqual((len(b.patched), measured(r)["positions"][0]["no_stop_s"], b.position("QQQ")), (1, 0.0, None))

    def test_the_position_changes_while_a_quote_is_awaited(self):
        """Somebody sells 20 of the 49 in the four seconds without a quote: the stop for 49 is not sent through the price."""
        start = utc(11, 0, 2)
        for gone in (20, 49):
            r, b, w, clock = moving(quote_age=lambda n: None if n < start + timedelta(seconds=4) else 0, exit_delay=1)
            real, sold = b.quote, []

            def quote(s, b=b, real=real, sold=sold, gone=gone):
                if b.position("QQQ") and not sold:
                    sold.append(b._add(dict(client_order_id="somebody", side="sell", type="market", qty=str(gone), filled_qty="0", status="new")))
                    b._fill(sold[0], gone, 100.3)
                return real(s)
            r.quote_fn = quote
            r.run(max_minutes=80)
            self.assertGreaterEqual(min(q for _, q in w.signs), 0, gone)
            self.assertIsNone(b.position("QQQ"))
            self.assertEqual([o["id"] for o in b._all() if o["status"] in LIVE and o["client_order_id"] != "someone-else-limit"], [])

    def test_the_owner_s_order_to_close_does_not_wait_for_a_quote(self):
        r, b, w, clock = moving(quote_age=lambda n: None, path=hold)
        r.run(max_minutes=20)
        t0 = clock.now()
        self.assertTrue(r.close_out("manual_emergency", t0 + timedelta(minutes=5)))
        self.assertLess((clock.now() - t0).total_seconds(), 60)
        self.assertIsNone(b.position("QQQ"))

    def test_the_price_leaves_the_stop_in_time_or_the_old_exit_comes(self):
        start = utc(11, 0, 2)
        r, b, w, _ = moving(exit_delay=1)
        real = b.quote
        b.near = True
        r.quote_fn = lambda s: (setattr(b, "near", r.now() < start + timedelta(seconds=8)), real(s))[1]
        r.run(max_minutes=80)
        self.assertIn("exit_moved", kinds(r))
        self.assertNotIn("exit_near_stop", kinds(r))
        self.assertEqual(measured(r)["positions"][0]["no_stop_s"], 0.0)


class Records(unittest.TestCase):
    def test_a_replaced_order_is_asked_for_by_id_and_a_strange_one_is_not_believed(self):
        r, b, w, _ = moving(exit_delay=60)
        r.run(max_minutes=66)
        rows = r.broker.orders("QQQ", "2026-01-20T00:00:00Z")
        moved = next(x for o in rows for x in o.get("legs") or [])
        self.assertEqual(moved["replaces"], b.gone[0]["id"])
        r.broker.replaced.clear()
        self.assertIn(moved["replaces"], [x["id"] for o in r.broker.with_replaced(rows) for x in o.get("legs") or []])
        alone = {**moved, "legs": None}
        r.broker.replaced.clear()
        self.assertEqual([x["id"] for x in r.broker.with_replaced([alone])], [moved["replaces"], moved["id"]])
        for bad in ({"status": "canceled"}, {"replaced_by": "other"}, {"replaced_by": None}, {"id": "other"}):
            r.broker.replaced.clear()
            with mock.patch.object(b, "order", lambda oid: {**b.gone[0], **bad}), self.assertRaises(P.BrokerError):
                r.broker.with_replaced(rows)

    def test_the_old_exit_asks_nothing_new(self):
        a, _, wa, _ = moving(mode="cancel")
        a.run(max_minutes=80)
        self.assertEqual(a.broker.replaced, {})

    def test_an_exit_id_is_never_used_twice(self):
        """Moved orders leave the list: the next number comes from the ids, not from how many are shown."""
        o = {"id": "e", "client_order_id": "t-e-K", "side": "buy", "type": "market", "status": "filled", "qty": "5", "filled_qty": "5", "filled_avg_price": "100", "submitted_at": "2026-01-20T15:00:00Z",
             "filled_at": "2026-01-20T15:00:00Z", "legs": [{"id": "s", "client_order_id": "t-x-K-3", "side": "sell", "type": "stop", "status": "new", "qty": "5", "filled_qty": "0", "stop_price": "99", "submitted_at": "2026-01-20T15:10:00Z"}]}
        self.assertEqual(P.build_book([o], "t", utc(10, 0).date()).n_exits, 4)


class Inherited(unittest.TestCase):
    """What Alpaca paper showed on 2026-12-24 (run 51611830844): 5 of 6 sold, moved, cancelled, the last one sold.
    Same shape and order of events, with invented ids, times and prices: the real records are not public."""

    def rows(self):
        t = lambda s: f"2026-01-20T15:00:{s:06.3f}+00:00"  # noqa: E731
        o = lambda i, cid, typ, side, status, qty, filled, at, **kw: {"id": i, "client_order_id": cid, "symbol": "QQQ", "type": typ, "side": side, "status": status, "qty": str(qty), "filled_qty": str(filled),  # noqa: E731
                                                                     "filled_avg_price": "100" if filled else None, "created_at": t(at), "submitted_at": t(at), "updated_at": t(at), **kw}
        entry = o("e", "p-e-2", "market", "buy", "filled", 6, 6, 1, filled_at=t(3))
        s0 = o("s0", "u0", "stop", "sell", "replaced", 6, 0, 1, replaced_at=t(7), replaced_by="s1")
        s1 = o("s1", "p-x-2", "stop", "sell", "replaced", 6, 5, 7, filled_at=t(8), replaced_at=t(8.4), replaced_by="s2", replaces="s0")
        s2 = o("s2", "p-y-2", "stop", "sell", "canceled", 6, 5, 8.4, filled_at=t(8), canceled_at=t(8.8), replaces="s1")
        out = o("m", "p-x-close1", "market", "sell", "filled", 1, 1, 10, filled_at=t(11))
        ex = {"e": [(3, 6)], "s1": [(8, -5)], "m": [(11, -1)]}
        return [{**entry, "legs": [s2, s1, s0]}, out], {i: [(datetime.fromisoformat(t(a)), float(q)) for a, q in v] for i, v in ex.items()}, "p"

    def test_the_real_records_add_up_only_when_taken_over_fills_count_once(self):
        rows, ex, tag = self.rows()
        now = datetime.fromisoformat("2026-01-20T15:01:00+00:00")
        self.assertEqual(exposure.report(rows, tag, now, (), ex)["status"], "unknown")
        mine = P.own_fills(rows, {i: sum(abs(q) for _, q in v) for i, v in ex.items()})
        rep = exposure.report(mine, tag, now, (), ex)
        self.assertEqual(([x["flipped"] for x in rep["positions"]], rep["status"]), ([False], "ok"))
        all_ = {x["id"]: x for o in mine for x in (o, *(o.get("legs") or []))}
        new = next(x for x in all_.values() if x["client_order_id"] == "p-y-2")
        self.assertEqual((new["qty"], new["filled_qty"], new["filled_at"]), ("1", "0", None))
        for x in all_.values():
            self.assertEqual(sum(abs(q) for _, q in ex.get(x["id"], [])), float(x["filled_qty"]))

    def test_orders_and_executions_read_while_it_sells_are_not_mixed(self):
        """12 of 38 sold, moved, 12 more sold and shown as 24; then 12 more before the executions are read: 24 of its own.
        The pair looks like a new order that took over nothing. It is read again until it stands still."""
        o = lambda i, qty, filled, status, **kw: {"id": i, "client_order_id": i, "symbol": "QQQ", "side": "sell", "type": "stop", "qty": str(qty), "filled_qty": str(filled), "filled_avg_price": "100", "status": status, "submitted_at": "2026-01-20T15:00:00Z", **kw}  # noqa: E731
        first = [o("a", 38, 12, "replaced", replaced_by="b"), o("b", 38, 24, "partially_filled", replaces="a")]
        for fills, left in (([36, 36], 2), ([36, 38], None), ([36, 37, 38, 38], None)):
            b, seen = P.AlpacaPaper("PK-test", "s", http=None, sleep=lambda s: None), list(fills)
            b.order = lambda i, seen=seen: o("b", 38, seen.pop(0) if len(seen) > 1 else seen[0], "partially_filled", replaces="a")
            now = [24]
            b.executions = lambda *a, seen=seen: {"a": [(0, -12, 100)], "b": [(0, -(seen[0] - 12), 100)]}
            if left is None and len(fills) > 3:
                with self.assertRaises(P.BrokerError):
                    b.with_replaced(first)
                continue
            new = b.with_replaced(first)[1]
            self.assertEqual(float(new["qty"]) - float(new["filled_qty"]), 38 - seen[0])

    def test_every_other_shape(self):
        old = {"id": "a", "qty": "6", "filled_qty": "5", "filled_avg_price": "10"}
        new = lambda did, **kw: P.own_fills([old, {"id": "b", "replaces": "a", "filled_avg_price": "10.5", "filled_at": "x", **kw}], {"b": did})[1]  # noqa: E731
        self.assertEqual({k: new(1, qty="6", filled_qty="6")[k] for k in ("qty", "filled_qty", "filled_avg_price")}, {"qty": "1", "filled_qty": "1", "filled_avg_price": "13.000000"})
        self.assertEqual(new(1, qty="1", filled_qty="1")["filled_qty"], "1")            # for the rest only
        self.assertEqual(new(6, qty="6", filled_qty="6")["filled_qty"], "6")            # it really sold all of it again: seen as such
        with self.assertRaises(P.BrokerError):                                          # not listed yet, or not understood
            new(0, qty="6", filled_qty="6")


class NotApproved(unittest.TestCase):
    def test_no_configuration_switches_it_on(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "c.json")
            with open(p, "w") as f:
                json.dump({**CFG, "exit_mode": "stop"}, f)
            with mock.patch.object(P, "AlpacaPaper", side_effect=AssertionError("no broker may be reached")):
                for main in (P.main, closer.main):
                    with self.assertRaises(SystemExit):
                        main(["--config", p])
        with open(os.path.join(os.path.dirname(P.__file__), "paper.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f).get("exit_mode", "cancel"), "cancel")


if __name__ == "__main__":
    unittest.main()
