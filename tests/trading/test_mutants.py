"""Edges that no other test looked at: each of these was written for a change of the code that every
test had passed (tests/trading/mutate.py)."""
import unittest
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

from trading import closer, exposure, paper
from trading.live_guard import BarFilter
from trading.models import Bar, Position, Signal
from trading.risk import RiskLimits, RiskManager

T = datetime(2026, 1, 20, 11, 0)


class Filter(unittest.TestCase):
    """The bar after an extreme one: what confirms the jump."""

    def after(self, held, then, **k):
        f = BarFilter(**k)
        bar = lambda i, c: Bar("Q", T + timedelta(minutes=i), c, c, c, c, 100)  # noqa: E731
        now = T + timedelta(minutes=9)
        self.assertEqual(f.take(bar(0, 100.0), now), [bar(0, 100.0)])
        self.assertEqual(f.take(bar(1, held), now), [])
        return [b.close for b in f.take(bar(2, then), now)]

    def test_a_close_near_the_extreme_one_confirms_it_though_it_is_no_extreme_itself(self):
        self.assertEqual(self.after(105.5, 104.8), [105.5, 104.8])
        self.assertEqual(self.after(94.5, 95.2), [94.5, 95.2])
        self.assertEqual(self.after(105.5, 103.0), [103.0])

    def test_so_does_a_farther_jump_the_same_way_and_not_the_other_way(self):
        self.assertEqual(self.after(106.0, 112.0), [106.0, 112.0])
        self.assertEqual(self.after(94.0, 88.0), [94.0, 88.0])
        self.assertEqual(self.after(106.0, 94.0), [])

    def test_the_limits_themselves(self):
        self.assertEqual(self.after(200.0, 100.0, confirm=0.5), [200.0, 100.0])                       # exactly as near as allowed
        self.assertEqual(self.after(200.0, 150.0, max_minute_move=0.5), [150.0])                       # exactly the limit is no jump


    def wicks(self, n, size, *bars):
        """``n`` minutes of the same size, then (open, high, low, close) each: what is used of it."""
        f, now, out = BarFilter(), T + timedelta(hours=2), []
        for i in range(n):
            f.take(Bar("Q", T + timedelta(minutes=i), 100, 100 + size / 2, 100 - size / 2, 100, 100), now)
        for i, b in enumerate(bars):
            x, = f.take(Bar("Q", T + timedelta(minutes=n + i), *b, 100), now)
            out.append((round(x.high, 6), round(x.low, 6)))
        return out, [(k, was, round(used, 6)) for _, k, was, used in f.cut]

    def test_a_wick_is_cut_to_what_a_usual_minute_can_be(self):
        far = (100, 104, 96, 100)
        self.assertEqual(self.wicks(10, .2, far), ([(101.6, 98.4)], [("high", 104, 101.6), ("low", 96, 98.4)]))         # eight usual minutes of 0.2 %
        self.assertEqual(self.wicks(9, .2, far, far), ([(104, 96), (101.6, 98.4)], [("high", 104, 101.6), ("low", 96, 98.4)]))      # nine are too few to say
        self.assertEqual(self.wicks(10, .02, far)[0], [(100.5, 99.5)])                                                  # half a percent is always believed
        self.assertEqual(self.wicks(10, .2, (100, 101.5, 98.5, 100)), ([(101.5, 98.5)], []))
        self.assertEqual(self.wicks(10, .2, (100, 104, 100, 101), (101, 102, 96, 100), (101, 101, 101, 101)),
                         ([(102.616, 100), (102, 98.4), (101, 101)], [("high", 104, 102.616), ("low", 96, 98.4)]))                            # from the body, not from the open or the close

    def test_the_usual_minute_is_that_of_the_last_half_hour(self):
        """Sixteen of thirty: the middle one is small with thirty, and with one more it is not."""
        small, big = (100, 100.1, 99.9, 100), (100, 100.5, 99.5, 100)
        self.assertEqual(self.wicks(0, 0, *[big] * 16, *[small] * 15, (100, 104.9, 100, 100))[0][-1], (104.8, 100))
        self.assertEqual(self.wicks(0, 0, *[big] * 16, *[small] * 16, (100, 104, 100, 100))[0][-1], (101.6, 100))


class Closer(unittest.TestCase):
    """The independent closer: the moment at which it acts, and what counts as watching."""

    def reason(self, late, bare=None, alone=None, qty=5, leaving=False, fine=None, new=False, side=1, gone=None, orders=()):
        close, now = T + timedelta(hours=5), T
        r = SimpleNamespace(now=lambda: now, covered=lambda b: bare is None, log=lambda *a, **k: None, cancelled_elsewhere=lambda b: gone and now - gone, prefix="t", orders_seen=list(orders))
        c = closer.Closer(r, lambda: alone is None)
        c.bare_since, c.alone_since = None if new else bare and now - bare, alone and now - alone
        c.fine_at = fine and now - fine
        why = c.reason(SimpleNamespace(qty=qty, pending_exit=leaving, entry_side=side, key="k"), now + late if late else close)
        self.since = c.bare_since and now - c.bare_since
        return why

    def test_a_runner_without_a_heartbeat_counts_as_at_work(self):
        """The position is closed only on proof that nobody looks after it."""
        with mock.patch.object(closer, "at_work", return_value="?") as asked:
            self.assertEqual(closer.runner_at_work("o/r", "t", "http"), "?")
        asked.assert_called_once_with("o/r", "t", "paper-trading.yml", False, "http")

    def test_each_limit_is_the_moment_itself(self):
        us = timedelta(microseconds=1)
        self.assertEqual((self.reason(closer.LEAD), self.reason(closer.LEAD + us)), ("close", None))
        self.assertEqual((self.reason(None, bare=closer.GRACE), self.reason(None, bare=closer.GRACE - us)), ("bare", None))
        us2, x = dict(leaving=True), closer.WAITS                                                 # an exit that works already is left alone for longer
        self.assertEqual((self.reason(None, bare=x, **us2), self.reason(None, bare=x - us, **us2)), ("bare", None))
        # Looks that failed since the last good one count as time without a stop, but never as more than ``GRACE``.
        for fine, since in ((None, 0), (1, 0), (2, 0), (3, 1), (4, 2), (60, 2)):
            why = self.reason(None, bare=us, new=True, fine=fine and timedelta(seconds=fine))
            self.assertEqual((why, self.since), ("bare" if since == 2 else None, timedelta(seconds=since)), fine)
        # A stop that somebody cancelled: the broker's own time counts, whenever we first saw it.
        for gone, since in ((0, 0), (1.5, 1.5), (30, 2)):
            self.reason(None, bare=us, new=True, fine=us, gone=timedelta(seconds=gone))
            self.assertEqual(self.since, timedelta(seconds=since))
        # An entry filled in part: its shares are bare since the broker's own time of that, and half a second for the rest to fill.
        part = lambda ago, **k: {"client_order_id": "t-e-k", "status": "partially_filled", "updated_at": (T - timedelta(seconds=ago)).isoformat(), **k}  # noqa: E731
        for order, gone, since in ((part(1.5), None, 1), (part(30), None, 2), (part(1.5), 1.2, 1.2), (part(1.5), .4, 1), (part(1.5, status="filled"), None, 0), (part(1.5, client_order_id="t-e-old"), None, 0), (part(1.5, updated_at=None), None, 0)):
            self.reason(None, bare=us, new=True, fine=us, gone=gone and timedelta(seconds=gone), orders=[order])
            self.assertEqual(self.since, timedelta(seconds=since), order)
        self.assertEqual((self.reason(None, alone=closer.ALONE), self.reason(None, alone=closer.ALONE - us)), ("alone", None))
        self.assertIsNone(self.reason(closer.LEAD, qty=0))

    def test_a_part_of_a_share_that_has_not_turned(self):
        self.assertEqual([self.reason(None, qty=q, side=s) for q, s in ((.5, 1), (-.5, -1), (.5, -1), (-.5, 1), (5, 0))], [None, None, "flipped", "flipped", None])

    def test_github_not_answering_is_written_down_once_each_time(self):
        said, answers = [], iter([RuntimeError(), RuntimeError(), True, RuntimeError()])

        def alive():
            x = next(answers)
            if isinstance(x, Exception):
                raise x
            return x
        r = SimpleNamespace(now=lambda: T, covered=lambda b: True, log=lambda kind, **k: said.append(kind), cancelled_elsewhere=lambda b: None, prefix="t", orders_seen=[])
        c = closer.Closer(r, alive)
        n = [c.reason(SimpleNamespace(qty=5, pending_exit=False, entry_side=1, key="k"), T + timedelta(hours=1)) or len(said) for _ in range(4)]
        self.assertEqual(n, [1, 1, 1, 2])

    def test_what_counts_as_watching(self):
        a, b = datetime(2026, 1, 20, 15, tzinfo=timezone.utc), datetime(2026, 1, 20, 16, tzinfo=timezone.utc)
        ev = lambda s, kind, **k: {"t": (a + timedelta(seconds=s)).isoformat(), "kind": kind, **k}  # noqa: E731
        full = [ev(0, "closer_watching"), *(ev(s, "closer_seen") for s in range(60, 3600, 60)), ev(3600, "closer_done")]
        self.assertEqual(closer.coverage([full], a, b), {"eligible": True, "gaps": []})
        late = [[ev(60, "closer_watching"), *full[2:]]]                                          # exactly the time allowed
        self.assertEqual([(g["seconds"], closer.coverage(late, a, b)["eligible"]) for g in closer.coverage(late, a, b)["gaps"]], [(60, True)])
        self.assertFalse(closer.coverage([[ev(61, "closer_watching"), *full[3:]]], a, b)["eligible"])
        # a run that says at 30:30 that it has been blind since 29:30 last watched at its mark of 30:00, and one blind since 30:20 until then
        for since, gap in ((1770, 90), (1820, 70)):
            blind = [*full[:31], ev(1850, "closer_blind", since=(a + timedelta(seconds=since)).isoformat()), ev(1890, "closer_sees"), *full[32:]]
            self.assertEqual([g["seconds"] for g in closer.coverage([blind], a, b)["gaps"]], [gap])
        handed = [*full[:31], ev(1850, "closer_handoff", blind=True)]                             # it saw nothing at the end: the mark before counts
        self.assertEqual(closer.coverage([handed], a, b)["gaps"][0]["from"], (a + timedelta(seconds=1800)).isoformat())
        self.assertEqual(closer.coverage([[*full[:31], ev(1850, "closer_handoff", blind=False)]], a, b)["gaps"][0]["from"], (a + timedelta(seconds=1850)).isoformat())


class Limits(unittest.TestCase):
    """The core risk layer at its limits. (The ones that nothing else had asked for.)"""

    def test_a_limit_at_its_own_edge(self):
        for bad in ({"risk_per_trade": 1.5}, {"max_drawdown_frac": 1.0000001}, {"max_position_frac": 0}, {"risk_per_trade": "x"}, {"risk_per_trade": None}, {"max_open_positions": 0}, {"max_open_positions": 4.0}, {"max_open_positions": True},
                    {"entry_start": time(15, 45)}, {"max_signal_age": timedelta(0)}, {"min_stop_bps": float("inf")}, {"min_stop_bps": float("nan")}, {"max_gross_frac": float("nan")}, {"max_gross_frac": float("inf")}):
            with self.subTest(bad), self.assertRaises(ValueError):
                RiskLimits(**bad)
        for good in ({"risk_per_trade": 1}, {"max_position_frac": 40.0}, {"max_open_positions": 1}, {"min_stop_bps": 0}, {"max_signal_age": timedelta(microseconds=1)}):
            RiskLimits(**good)

    def test_numbers_that_are_none(self):
        lim, inf, nan = RiskLimits(), float("inf"), float("nan")

        def size(price=100.0, equity=20_000, stop=99.0, qty=10, mark=100.0, sent=T):
            return RiskManager(lim, 20_000).size(Signal("Q", 1, stop), price, equity, {"S": Position("S", qty, 100.0, 99.0, None, T, 0.0, "")}, {"S": mark}, T, sent)
        self.assertEqual(size()[1], "ok")
        self.assertEqual(size(sent=T + timedelta(microseconds=1)), (0, "future_signal"))
        for k in ({"price": 0}, {"price": inf}, {"equity": 0}, {"equity": inf}, {"stop": 0}, {"stop": inf}):
            self.assertEqual(size(**k), (0, "no_stop"), k)
        for k in ({"mark": 0}, {"mark": -1.0}, {"mark": inf}, {"mark": nan}, {"qty": nan}, {"qty": inf}):
            self.assertEqual(size(**k), (0, "invalid_position"), k)
        self.assertEqual(size(mark=.5)[1], "ok")
        r = RiskManager(lim, 20_000)
        self.assertIs(r.update(nan), True)
        self.assertTrue(r.day_halted and not r.halted)


class Exposure(unittest.TestCase):
    def test_the_worst_of_several_and_none(self):
        self.assertEqual((exposure.report([], "p", T.replace(tzinfo=timezone.utc), (), {})["worst_no_stop_s"], exposure.report([], "p", T.replace(tzinfo=timezone.utc), (), {})["status"]), (0.0, "ok"))
        t = lambda s: (datetime(2026, 1, 20, 15, tzinfo=timezone.utc) + timedelta(seconds=s))  # noqa: E731
        o, ex = [], {}
        for i, (a, b) in enumerate(((0, 2), (100, 103), (200, 201))):
            for j, (tag, side, at) in enumerate((("e", "buy", a), ("x", "sell", b))):
                o.append({"id": f"{i}{j}", "client_order_id": f"p-{tag}-{i}", "side": side, "type": "market", "qty": "0.3", "filled_qty": "0.3", "status": "filled",
                          "created_at": t(at).isoformat(), "submitted_at": t(at).isoformat(), "filled_at": t(at).isoformat(), "legs": []})
                ex[f"{i}{j}"] = [(t(at), .3 if j == 0 else -.3)]
        r = exposure.report(o, "p", t(900), (), ex)
        self.assertEqual((r["worst_no_stop_s"], [x["no_stop_s"] for x in r["positions"]], r["status"]), (3.0, [2.0, 3.0, 1.0], "ok"))
        with self.assertRaises(exposure.Unknown):
            exposure.positions([], "p", t(0), (), {"lost": [(t(0), 1)]})
        (x,) = exposure.positions([], "p", t(9), [(t(0), 1), (t(5), -1)], {})       # shares that no entry of ours brought
        self.assertTrue(x["flipped"])

    def one(self, *orders, now=900):
        """``orders``: (tag, type, side, qty, status, {field: second}, [(second, qty), ...])."""
        t0 = datetime(2026, 1, 20, 15, tzinfo=timezone.utc)
        t, o, ex = (lambda s: t0 + timedelta(seconds=s)), [], {}
        for i, (tag, kind, side, qty, status, at, fills) in enumerate(orders):
            o.append({"id": str(i), "client_order_id": f"p-{tag}-{i}", "side": side, "type": kind, "qty": str(qty), "filled_qty": str(sum(n for _, n in fills)), "status": status, "legs": [],
                      "created_at": t(at["submitted_at"]).isoformat(), **{k: t(v).isoformat() for k, v in at.items()}, **({"filled_at": t(fills[-1][0]).isoformat()} if fills else {})})
            ex[str(i)] = [(t(a), n) for a, n in fills]
        (x,) = exposure.report(o, "p", t(now), (), ex)["positions"]
        return lambda *names: tuple(x.get(n + "_s", x.get(n)) for n in names)

    IN = ("e", "market", "buy", 4, "filled", {"submitted_at": 0}, [(0, 4)])

    def test_what_the_time_of_a_position_consists_of(self):
        parts, where = ("working", "triggered", "unknown", "without", "bare"), ("entry_no_stop", "other_no_stop", "exit_no_stop", "no_stop", "surplus", "bare_now")
        # placed after 2 s, touched at 100 (Alpaca writes that into submitted_at), sold at 103
        x = self.one(self.IN, ("s", "stop", "sell", 4, "filled", {"created_at": 2, "submitted_at": 100}, [(101, 1), (103, 3)]))
        self.assertEqual((x(*parts), x(*where)), ((98, 3, 0, 2, 2), (2, 0, 0, 2, 0, 0)))
        # cancelled at 50 for an exit that works from 52 to 58: no stop for 8 s, nothing at all for 2
        x = self.one(self.IN, ("s", "stop", "sell", 4, "canceled", {"submitted_at": 0, "canceled_at": 50}, []), ("x", "market", "sell", 4, "filled", {"submitted_at": 52}, [(58, 4)]))
        self.assertEqual((x(*parts), x(*where)), ((50, 0, 0, 8, 2), (0, 0, 8, 8, 0, 8)))
        # replaced with a gap of 3 s; the second one is being cancelled since 70 and nobody knows whether it works
        gap = [("s", "stop", "sell", 4, "canceled", {"submitted_at": 0, "canceled_at": 50}, []), ("s", "stop", "sell", 4, "pending_cancel", {"submitted_at": 53, "updated_at": 70}, [])]
        x = self.one(self.IN, *gap, now=80)
        self.assertEqual((x(*parts), x(*where, "still_open")), ((67, 0, 10, 3, 10), (0, 3, 10, 10, 0, 10, True)))
        # an exit that is a limit order of ours works as well as a market one, and somebody's far target does not
        for tag, bare in (("x", 2), ("t", 8)):
            x = self.one(self.IN, gap[0], (tag, "limit", "sell", 4, "filled", {"submitted_at": 52}, [(58, 4)]))
            self.assertEqual(x("bare", "no_stop"), (bare, 8))
        # being moved since 70: it may work or not
        x = self.one(self.IN, ("s", "stop", "sell", 4, "pending_replace", {"submitted_at": 0, "updated_at": 70}, []), now=80)
        self.assertEqual(x(*parts), (70, 0, 10, 0, 0))
        # the exit is our own stop, sent through the price: on its way from its first moment
        x = self.one(self.IN, gap[0], ("x", "stop", "sell", 4, "filled", {"submitted_at": 50}, [(55, 4)]))
        self.assertEqual((x(*parts), x(*where)), ((50, 5, 0, 0, 0), (0, 0, 0, 0, 0, 0)))
        # two stretches of the same kind: the longest counts, not the last and not the sum
        x = self.one(self.IN, gap[0], ("s", "stop", "sell", 4, "canceled", {"submitted_at": 54, "canceled_at": 60}, []), ("s", "stop", "sell", 4, "filled", {"submitted_at": 61}, [(90, 4)]))
        self.assertEqual((x("other_no_stop", "no_stop", "without"), x("bare")), ((4, 4, 5), (4,)))
        # a surplus of exactly five seconds is allowed
        x = self.one(self.IN, ("s", "stop", "sell", 4, "filled", {"submitted_at": 0}, [(90, 4)]), ("s", "stop", "sell", 2, "canceled", {"submitted_at": 20, "canceled_at": 25}, []))
        self.assertEqual(x("surplus", "over"), (5, False))

    def test_a_leg_that_wakes_up_is_not_a_touched_one(self):
        for sent, triggered in ((2, 0), (2.5, 7.5)):
            x = self.one(self.IN, ("s", "stop", "sell", 4, "filled", {"created_at": 0, "submitted_at": sent}, [(10, 4)]))
            self.assertEqual(x("triggered"), (triggered,), sent)


class PaperHelpers(unittest.TestCase):
    """What decides about protection in paper.py, each at its own limit."""

    def test_when_the_broker_is_slow(self):
        def slow(took=(), lame=()):
            return bool(paper.AlpacaPaper.slow(SimpleNamespace(took=took, lame=lame)))
        s, h = paper.SLOW_S, paper.HUNG_S
        self.assertEqual([slow([.1] * 9, lame) for lame in ((), (True, False), (True, True), (True, False, True))], [False, False, True, True])
        self.assertEqual([slow(x) for x in ([s] * 5, [s + .01] * 5, [s + .01] * 4, [h], [h + .01], [h + .01] + [.1] * 5, [h + .01] + [.1] * 4)], [False, True, False, False, True, False, True])
        self.assertIn("2 of the last 3", paper.AlpacaPaper.slow(SimpleNamespace(took=[], lame=(True, True, False))))

    def test_whose_position_it_is(self):
        owns = lambda ours, total, qty: paper.Runner.owns(None, SimpleNamespace(qty=ours, total=total), qty)  # noqa: E731
        self.assertEqual([owns(*x) for x in ((5, 5, 5), (5, 5, 4), (5, 8, 8), (5, 8, 9), (5, 3, 3), (5, -5, -5), (0, 7, 7), (0, 7, 0), (-5, -8, -8), (-5, -5, 5), (.3, .3, .3), (.3, .3, .9), (.3, -.4, -.4))],
                         [True, False, True, False, False, False, True, True, True, False, True, False, False])

    def test_exactly_covered(self):
        def covered(qty, *stops):
            b = paper.Book(qty=qty, open_ours=[{"type": "stop", "side": side, "qty": str(n), "filled_qty": str(f), "status": st} for side, n, f, st in stops])
            return paper.Runner.covered(None, b)
        self.assertTrue(covered(5, ("sell", 5, 0, "new")))
        self.assertTrue(covered(5, ("sell", 7, 2, "new")))
        self.assertTrue(covered(-5, ("buy", 3, 0, "accepted"), ("buy", 2, 0, "new")))
        self.assertTrue(covered(.4, ("sell", .4, 0, "new")))
        for qty, *s in ((5, ("sell", 4, 0, "new")), (5, ("sell", 6, 0, "new")), (5, ("buy", 5, 0, "new")), (5, ("sell", 5, 0, "pending_cancel")), (5,), (0,), (.4, ("buy", .4, 0, "new")), (.4,)):
            self.assertFalse(covered(qty, *s), (qty, s))

    def test_a_stop_at_a_wrong_price(self):
        def wrong(at, plan=None, entry=100.0, qty=5, cid="t-s-k-0"):
            r = SimpleNamespace(planned={"k": plan} if plan else {}, prefix="t")
            return paper.Runner.wrong_price(r, SimpleNamespace(key="k", entry_price=entry, qty=qty), [{"client_order_id": cid, "stop_price": at}])
        self.assertEqual([wrong(x, 99.0) for x in ("99.00", "99.01", "98.99", "99.02", "98.98", None)], [None, None, None, 99.0, 99.0, 99.0])
        self.assertEqual([wrong(x) for x in ("90.01", "89.9", "109.99", "110.1", None)], [None, 99.0, None, 99.0, 99.0])
        self.assertEqual((wrong("50", qty=-5), wrong("50", qty=.5), wrong("50", qty=-.5)), (101.0, 99.0, 101.0))
        self.assertEqual((wrong("50", 99.0, cid="t-x-k-0"), wrong("50", entry=None)), (None, None))

    def order(self, i, cid, side, qty, filled, px="100", at="2026-01-20T15:00:00Z", kind="market", **k):
        return {"id": i, "client_order_id": cid, "symbol": "QQQ", "side": side, "type": kind, "qty": str(qty), "filled_qty": str(filled), "filled_avg_price": px if filled else None,
                "status": "filled" if filled == qty else "new", "filled_at": at if filled == qty else None, "updated_at": at, "submitted_at": at, "legs": [], **k}

    def test_a_moved_order_does_not_count_twice(self):
        old = self.order("a", "l", "sell", 6, 5, "100", kind="stop")
        new = self.order("b", "t-x-k-0", "sell", 6, 6, "101", kind="stop", replaces="a")
        got = lambda n, by: paper.own_fills([old, {**new, **n}], by)[1]  # noqa: E731
        x = got({}, {"b": 1})
        self.assertEqual((x["qty"], x["filled_qty"], float(x["filled_avg_price"])), ("1", "1", 106.0))
        x = got({"filled_qty": "5"}, {})
        self.assertEqual((x["qty"], x["filled_qty"], x["filled_avg_price"], x["filled_at"]), ("1", "0", None, None))
        self.assertEqual(got({}, {"b": 6})["filled_qty"], "6")
        x = paper.own_fills([{**old, "filled_qty": "4"}, new], {"b": 2})[1]                       # 6 x 101 - 4 x 100, over two shares
        self.assertEqual(float(x["filled_avg_price"]), 103.0)
        self.assertEqual(paper.own_fills([{**old, "filled_qty": "0"}, new], {})[1]["filled_qty"], "6")       # nothing to take over
        x = paper.own_fills([{**old, "filled_qty": "0.4", "qty": "0.6"}, {**new, "qty": "0.6", "filled_qty": "0.6"}], {"b": .2})[1]
        self.assertAlmostEqual(float(x["filled_qty"]), .2)
        for by in ({"b": 2}, {"b": .5}, {}):
            with self.assertRaises(paper.BrokerError):
                got({}, by)

    def test_the_book_of_a_day(self):
        T0 = "2026-01-20T1{}:00:00Z"
        leg = self.order("l", "leg", "sell", 5, 0, kind="stop", stop_price="99")
        rows = [self.order("e0", "t-e-old", "buy", 3, 3, at="2026-01-19T15:00:00Z"), self.order("x0", "t-x-old-0", "sell", 3, 3, "101", at="2026-01-19T16:00:00Z"),
                self.order("z", "z", "buy", 2, 2, at=T0.format(4)), self.order("e", "t-e-k", "buy", 5, 5, "100.5", at=T0.format(5), legs=[leg]),
                self.order("s", "t-s-k-0", "sell", 2, 0, kind="stop", stop_price="98.5"), self.order("x3", "t-x-k-3", "sell", 2, 2, "102", at=T0.format(6)), self.order("z1", "z1", "sell", 4, 4, "103", at=T0.format(7))]
        b = paper.build_book(rows, "t", date(2026, 1, 20))
        self.assertEqual((b.qty, b.total, b.trades_today, b.key, b.entry_price, b.entry_side, b.last_stop, b.n_exits, b.n_stops, b.pending_exit), (1, 1, 1, "k", 100.5, 1, 98.5, 4, 1, False))
        self.assertEqual(([q for _, q in b.cuts], b.closed_by_others, b.fills[-1][1:], len(b.open_ours)), ([-2], date(2026, 1, 20), (-2, 103), 2))
        self.assertEqual(paper.build_book(rows[:4], "t", date(2026, 1, 20)).last_stop, 99)
        self.assertEqual(paper.build_book(rows, "t", date(2026, 1, 21)).trades_today, 0)
        sold = {**leg, "client_order_id": "t-x-k-1", "status": "filled", "filled_qty": "5", "filled_avg_price": "99", "filled_at": T0.format(6)}         # listed under its parent and on its own: one sale
        self.assertEqual(paper.build_book([{**rows[3], "legs": [sold]}, sold], "t", date(2026, 1, 20)).qty, 0)
        b = paper.build_book([self.order("e", "t-e-k", "sell", .5, .5, at=T0.format(5)), self.order("z", "z", "buy", .2, .2, at=T0.format(6)), self.order("x", "t-x-k-0", "buy", .3, 0)], "t", date(2026, 1, 20))
        self.assertAlmostEqual(b.qty, -.3)
        self.assertEqual((b.entry_side, b.pending_exit, b.n_exits), (-1, True, 1))
        # shorts, parts of a share, and others who trade the same way or before us
        b = paper.build_book([self.order("e", "t-e-k", "sell", .5, .5, at=T0.format(5)), self.order("z", "z", "buy", .8, .8, at=T0.format(6))], "t", date(2026, 1, 20))
        self.assertEqual((b.qty, [round(q, 6) for _, q in b.cuts]), (0, [.5]))
        b = paper.build_book([self.order("z", "z", "buy", 4, 4, at=T0.format(4)), self.order("e", "t-e-k", "buy", 5, 5, at=T0.format(5)), self.order("z1", "z1", "buy", .5, .5, at=T0.format(6)), self.order("z2", "z2", "sell", .5, .5, at=T0.format(7))], "t", date(2026, 1, 20))
        self.assertEqual((b.qty, b.cuts), (5, []))
        # the other client bought before and sells no more than that: ours stays whole
        b = paper.build_book([self.order("z", "z", "buy", 4, 4, at=T0.format(4)), self.order("e", "t-e-k", "buy", 5, 5, at=T0.format(5)), self.order("z1", "z1", "sell", 4, 4, at=T0.format(6))], "t", date(2026, 1, 20))
        self.assertEqual((b.qty, b.cuts), (5, []))


    def test_the_book_beside_others_and_with_parts_of_a_share(self):
        T0, day = "2026-01-20T1{}:00:00Z", date(2026, 1, 20)
        b = paper.build_book([self.order("z", "z", "sell", 4, 4, at=T0.format(4)), self.order("e", "t-e-k", "buy", 5, 5, at=T0.format(5)), self.order("z1", "z1", "buy", 1, 1, at=T0.format(6))], "t", day)
        self.assertEqual((b.qty, b.total, b.cuts), (5, 2, []))                    # they buy back what they were short: nothing of ours is closed
        b = paper.build_book([self.order("e", "t-e-k", "buy", .5, .5, at=T0.format(5)), self.order("z", "z", "sell", .3, .3, at=T0.format(6))], "t", day)
        self.assertEqual((round(b.qty, 6), [round(q, 6) for _, q in b.cuts]), (.2, [-.3]))
        b = paper.build_book([self.order("e", "t-e-k", "buy", 5, 5, at=T0.format(5), legs=[self.order("l", "leg", "sell", 5, 0, kind="stop", stop_price=None)]), self.order("x", "t-x-k-odd", "sell", 5, 0)], "t", day)
        self.assertEqual((b.last_stop, b.n_exits), (None, 1))

    def test_parts_of_a_share_are_owned_and_priced_like_whole_ones(self):
        r = object.__new__(paper.Runner)
        self.assertTrue(r.owns(paper.Book(qty=.4, total=.5), .5))
        self.assertFalse(r.owns(paper.Book(qty=.4, total=-.5), -.5))
        r.__dict__.update(prefix="t", planned={})
        self.assertEqual(r.wrong_price(paper.Book(qty=5, entry_price=100.33, key="k"), [{"client_order_id": "x", "stop_price": "50"}]), 99.33)

    def test_how_long_an_order_is_waited_for(self):
        r, asked = object.__new__(paper.Runner), []
        r.__dict__.update(cancel=lambda i: None, _wait=lambda i, seconds=None, **k: asked.append(seconds) or {"status": "canceled"})
        self.assertTrue(r.cancel_and_settle([{"id": "a"}]))
        self.assertEqual(asked, [10])


class Protect(unittest.TestCase):
    """``ensure_protection`` and ``cover_part`` beside a broker of a few lines: what is sent, what is claimed."""

    def runner(self, answer=None, **k):
        r = object.__new__(paper.Runner)
        t = T.replace(tzinfo=timezone.utc)
        self.log, self.sent, self.closed = [], [], []

        def stop(sym, qty, side, price, cid):
            self.sent.append((qty, side, round(price, 2), cid))
            got = {"id": "n", "status": "new", "qty": str(qty), "filled_qty": "0", **(answer or {})}
            if isinstance(got["status"], Exception):
                raise got["status"]
            return got
        r.__dict__.update(prefix="t", sym="QQQ", failed=False, exposed=None, unsure=None, extra_since=None, safe_at=None, restoring=None, _flattening=False, planned={}, stop_hint=None, hist=[], confirmed={}, reads=3, blocks={}, cancelled=set(),
                          broker=SimpleNamespace(submit_stop=stop, cancel=lambda i: None, position=lambda s: {"qty": "3"}), now=lambda: t, log=lambda kind, **kw: self.log.append(kind),
                          block=lambda why, **kw: r.blocks.update({why: True}), flatten=lambda why: self.closed.append(why), not_ours_to_protect=lambda b, covered=False: None,
                          _wait=lambda oid, **kw: {"id": oid, "status": "new", "qty": self.sent[-1][0] if self.sent else "0", "filled_qty": "0", **(answer or {})})
        r.__dict__.update(k)
        return r

    def book(self, qty=5, *orders, **k):
        rows = [{"id": str(i), "client_order_id": "leg", "type": "stop", "side": "sell" if qty > 0 else "buy", "qty": "5", "filled_qty": "0", "status": "new", "stop_price": "99" if qty > 0 else "101", **o} for i, o in enumerate(orders)]
        return paper.Book(**{"qty": qty, "open_ours": rows, "key": "k", "entry_price": 100.0, "last_stop": 99.0, **k})

    def test_what_is_there_and_right_is_left_alone(self):
        for b in (self.book(0), self.book(5, {}), self.book(-5, {}), self.book(5, {"qty": "7", "filled_qty": "2"})):
            r = self.runner()
            self.assertIs(r.ensure_protection(b), True)
            self.assertEqual((self.sent, r.failed, r.safe_at), ([], False, r.now()))
        r = self.runner(restoring="c")
        self.assertTrue(r.ensure_protection(self.book(5, {})))
        self.assertEqual((self.log, r.restoring), (["protection_restored"], None))
        r = self.runner()
        self.assertTrue(r.ensure_protection(self.book(5, {})))
        self.assertEqual(self.log, [])
        r = self.runner(restoring="c")                                        # being cancelled: the right size, and no claim
        self.assertIs(r.ensure_protection(self.book(5, {"status": "pending_cancel"})), False)
        self.assertEqual((r.exposed, r.safe_at, self.log, self.sent), (True, None, [], []))

    def test_a_missing_one_is_placed_at_its_price(self):
        for b, k, want in ((self.book(5), {}, (5, -1, 99.0, "t-s-k-0")), (self.book(-5, last_stop=101.0, n_stops=2), {}, (5, 1, 101.0, "t-s-k-2")), (self.book(.5, key=None, last_stop=None), {"stop_hint": 98.0}, (.5, -1, 98.0, "t-s-none-0")),
                           (self.book(5, last_stop=None), {}, (5, -1, 99.0, "t-s-k-0")), (self.book(-.5, last_stop=None), {}, (.5, 1, 101.0, "t-s-k-0")), (self.book(5, last_stop=None, entry_price=None), {"hist": [SimpleNamespace(close=200.0)]}, (5, -1, 198.0, "t-s-k-0"))):
            r = self.runner(**k)
            self.assertIs(r.ensure_protection(b), True)
            self.assertEqual((self.sent, r.exposed, r.failed, self.log), ([want], False, False, ["order_confirmed", "protection_restored"]))
        r = self.runner()
        r.ensure_protection(self.book(5, last_stop=None, entry_price=None), 50.0)
        self.assertEqual(self.sent[0][2], 49.5)

    def test_what_the_broker_does_with_it(self):
        r = self.runner({"status": "pending_new"})
        self.assertIs(r.ensure_protection(self.book(5)), False)
        self.assertEqual((r.exposed, r.restoring, r.failed, self.closed), (True, "t-s-k-0", False, []))
        r = self.runner({"status": RuntimeError("client_order_id must be unique")})
        self.assertIs(r.ensure_protection(self.book(5)), False)
        self.assertEqual((r.exposed, r.failed, self.closed), (True, False, []))
        for bad in ({"status": "rejected"}, {"qty": "4"}, {"filled_qty": "1"}, {"status": RuntimeError("503")}):
            for closing in (False, True):                                       # an exit that is under way already is not begun again
                r = self.runner(bad, _flattening=closing)
                r.safe_book = lambda: self.book(5)                              # read again: still bare
                self.assertIs(r.ensure_protection(self.book(5)), False, bad)
                self.assertEqual((r.exposed, r.failed, r.blocks, self.closed), (True, True, {"protection_failed": True}, [] if closing else ["protection_failed"]))

        for there, gone in ((self.book(5, {}), False), (self.book(0), False), (self.book(3), False), (self.book(5), True), (None, True)):
            r = self.runner({"status": RuntimeError("403: insufficient qty available")})      # the other process was faster, or the shares are gone
            r.safe_book = lambda there=there: there
            self.assertIs(r.ensure_protection(self.book(5)), False)
            self.assertEqual((r.failed, bool(r.blocks), self.closed), (gone, gone, ["protection_failed"] if gone else []))
        r, looks = self.runner({"status": paper.BrokerError("no answer")}), []
        r.safe_book = lambda: looks.append(1)
        r.ensure_protection(self.book(5))
        self.assertEqual((looks, self.closed), ([], ["protection_failed"]))     # it may have arrived: closing cancels it first

    def test_a_wrong_answer_to_our_own_stop_is_not_excused_by_the_list(self):
        r = self.runner({"qty": "48"})
        r.safe_book = lambda: self.book(5, {})
        r.ensure_protection(self.book(5))
        self.assertEqual(self.closed, ["protection_failed"])

    def test_a_turned_position_gets_no_stop(self):
        for q, side, turned in ((5, -1, True), (-5, 1, True), (.5, -1, True), (.5, 1, False), (-.5, -1, False), (5, 0, False)):
            r = self.runner(exposed=False, failed=False)
            got = r.ensure_protection(self.book(q, entry_side=side))
            self.assertEqual((got, bool(self.sent)), (not turned, not turned), (q, side))
            if turned:
                self.assertTrue(r.exposed and r.failed)

    def test_after_ours_is_cancelled_only_an_unchanged_book_gets_a_new_one(self):
        for nb, sends in ((self.book(5), True), (self.book(4), True), (self.book(5, n_stops=1), False), (self.book(5, {}), False), (self.book(-5), False), (self.book(5, pending_exit=True), False), (None, False)):
            r = self.runner(wrong_price=lambda b, s: None, cancel_and_settle=lambda o: True)
            r.safe_book = lambda nb=nb: nb
            r.ensure_protection(self.book(5, {"qty": "7"}))
            self.assertEqual([x[0] for x in self.sent], [nb.qty] if sends else [])

    def test_a_stop_without_a_size_in_the_answer_protects_nothing(self):
        self.assertFalse(self.runner().covered(self.book(1, {"qty": None})))
        for orders in (({"qty": None},), ({"qty": None}, {"qty": None, "client_order_id": "other"})):
            r = self.runner(wrong_price=lambda b, s: None, cancel_and_settle=lambda o: True)
            r.safe_book = lambda: self.book(1)
            r.ensure_protection(self.book(1, *orders))
            self.assertEqual([x[0] for x in self.sent], [1])

    def test_less_than_a_share_and_a_stop_that_sells_at_once(self):
        r, waits = self.runner(wrong_price=lambda b, s: None, cancel_and_settle=lambda o: True), []
        real = r._wait
        r._wait = lambda oid, **k: waits.append(k["seconds"]) or real(oid, **k)
        r.safe_book = lambda: self.book(.5)
        r.ensure_protection(self.book(.5, {"qty": "7"}))
        self.assertEqual(([x[0] for x in self.sent], waits), ([.5], [3]))
        r = self.runner()
        r.ensure_protection(self.book(.5, last_stop=None))
        self.assertEqual(self.sent[0][2], 99.0)
        r = self.runner({"qty": "6", "filled_qty": "1"})                          # five still work, which is what is needed
        self.assertTrue(r.ensure_protection(self.book(5)))

    def test_when_it_must_not_be_placed(self):
        for why, red in (("unknown", False), ("bare_too_long", True)):
            r = self.runner()
            r.not_ours_to_protect = lambda b, covered=False: why  # noqa: B023
            self.assertIs(r.ensure_protection(self.book(5)), False)
            self.assertEqual((self.sent, r.failed, self.closed, r.exposed), ([], red, [why] if red else [], True))
        r = self.runner(_flattening=True)
        r.not_ours_to_protect = lambda b, covered=False: "never asked"
        self.assertTrue(r.ensure_protection(self.book(5)))
        for kind, closed in (("market", []), ("limit", ["unfinished_exit"])):    # an exit of ours works without a stop behind it
            r = self.runner()
            self.assertIs(r.ensure_protection(self.book(5, {"type": kind}, pending_exit=True)), False)
            self.assertEqual((self.sent, r.exposed, self.closed), ([], True, closed))
        r = self.runner(_flattening=True)
        self.assertIs(r.ensure_protection(self.book(5, {"type": "limit"}, pending_exit=True)), False)
        self.assertEqual(self.closed, [])
        self.assertTrue(self.runner().ensure_protection(self.book(5, {}, pending_exit=True)))

    def test_one_of_the_wrong_size_or_price_goes_first(self):
        after = self.book(4)
        for stop, plan in (({"qty": "3"}, {}), ({"stop_price": "95"}, {"k": 99.0})):
            r = self.runner(planned=plan, safe_book=lambda: after)
            seen = []
            r.not_ours_to_protect = lambda b, covered=False: seen.append(covered)  # noqa: B023
            r.cancel_and_settle = lambda rows, **k: True
            self.assertTrue(r.ensure_protection(self.book(5, {"stop_price": "99", **stop})))
            self.assertEqual((self.sent[0][:3], r.failed, seen), ((4, -1, 99.0), bool(plan), [bool(plan)]))
        for settled, then in ((False, after), (True, None), (True, self.book(4, pending_exit=True)), (True, self.book(0)), (True, self.book(-4))):
            r = self.runner(safe_book=lambda: then)  # noqa: B023
            r.cancel_and_settle = lambda rows, **k: settled  # noqa: B023
            self.assertIs(r.ensure_protection(self.book(5, {"qty": "3", "stop_price": "99"})), False)
            self.assertEqual((self.sent, r.exposed), ([], True))

    def exit_(self, books, held, settled=None, answers=None, **k):
        """``_flatten`` in the mode that trades ("cancel"): each look at the book gives the next of ``books``, the last one again and again."""
        books, held, sold, clock = list(books), list(held), [], [0]
        r = self.runner(**k)
        nxt = lambda rows: rows.pop(0) if len(rows) > 1 else rows[0]  # noqa: E731

        def position():
            q = nxt(held)
            if isinstance(q, Exception):
                raise q
            return q, None

        def market(sym, qty, side, cid):
            sold.append((round(qty, 6), side > 0, cid))
            if answers and isinstance(answers[0], Exception):
                raise answers.pop(0)
            return {"id": "m"}

        def settle(rows, **kw):
            r.settled = {o["id"]: {**o, **(settled or {})} for o in rows}
            self.log.append(("settled", [o["id"] for o in rows]))
            return (settled or {}).get("ok", True)
        r.__dict__.update({"exit_mode": "cancel", "until": None, "close_utc": None, "exit_due": "x", "exposed_at": None, "sleep": lambda s: clock.__setitem__(0, clock[0] + s), "safe_book": lambda: nxt(books), "broker_qty": position,
                           "cancel_and_settle": settle, "ensure_protection": lambda b: self.log.append("protect"), "_wait": lambda i, **kw: {"id": i, "status": "filled"}, **k})
        r.broker.submit_market = market
        r.now = lambda: T.replace(tzinfo=timezone.utc) + timedelta(seconds=clock[0])
        return r, r._flatten("why"), sold, clock[0]

    def test_an_exit_sells_what_is_left_and_no_more(self):
        flat = self.book(0)
        for b, held, settled, want in ((self.book(5, {}), 5, None, (5, False)), (self.book(-5, {}), -5, None, (5, True)), (self.book(.5, {}), .5, None, (.5, False)), (self.book(-.5, {}), -.5, None, (.5, True)),
                                       (self.book(5, {}), 5, {"filled_qty": "2"}, (3, False)), (self.book(-5, {}), -5, {"filled_qty": "2"}, (3, True)), (self.book(3, {"filled_qty": "2"}), 3, {"filled_qty": "3"}, (2, False))):
            now = held - (float(settled["filled_qty"]) - (2 if held == 3 else 0)) * (1 if held > 0 else -1) if settled else held
            r, ok, sold, _ = self.exit_([b, flat], [held, now, 0], settled)
            self.assertEqual((ok, sold, r.exposed, r.failed, r.exit_due), (True, [(*want, "t-x-k-0")], False, False, None))
        for whole in ("5", "7"):                                                # the stop sold all of it, or more, while it was cancelled
            r, ok, sold, _ = self.exit_([self.book(5, {}), flat], [5, 0], {"filled_qty": whole})
            self.assertEqual((ok, sold), (True, []))
        r, ok, sold, _ = self.exit_([self.book(5, {}, key=None), flat], [5, 5, 0])
        self.assertEqual(sold, [(5, False, "t-x-none-0")])

    def test_shares_that_somebody_else_sold_meanwhile_are_not_sold_again(self):
        flat, lost = self.book(0), RuntimeError("503")
        for b, held in ((self.book(5, {}), [5, 4]), (self.book(-5, {}), [-5, -4]), (self.book(5, {}), [5, 0])):
            r, ok, sold, _ = self.exit_([b, flat], [*held, 0])
            self.assertEqual((ok, sold, "flatten_recount" in self.log), (True, [], True))
        for b, held in ((self.book(5, {}), [5, 5]), (self.book(5, {}), [5, 6]), (self.book(-5, {}), [-5, -6])):      # as many or more does not stop it
            self.assertEqual(len(self.exit_([b, flat], [*held, 0])[2]), 1)
        # the position cannot be read: the history decides, and when that cannot be read either the exit goes out
        for then, n in ((self.book(5), 1), (self.book(4), 0), (None, 1)):
            self.assertEqual(len(self.exit_([self.book(5, {}), then, flat], [5, lost, 0])[2]), n)

    def test_an_exit_that_cannot_be_done_is_red_and_puts_the_stop_back(self):
        r, ok, sold, took = self.exit_([self.book(5)], [9])
        self.assertEqual((ok, sold, r.failed, r.blocks, took), (False, [], True, {"foreign_position": True}, 2))
        r, ok, sold, took = self.exit_([self.book(5), self.book(5), self.book(0)], [9, 5, 0])                     # a fill in flight: once is no proof
        self.assertEqual((ok, len(sold), r.failed), (True, 1, False))
        for books, held in (([self.book(5)], [RuntimeError("503")]), ([self.book(5, {})], [5])):
            r, ok, sold, took = self.exit_(books, held, {"ok": False})
            self.assertEqual((ok, sold, r.failed, r.blocks, self.log[-1]), (False, [], True, {"exit_failed": True}, "protect"))
        r, ok, sold, took = self.exit_([None], [5])
        self.assertEqual((ok, took, r.failed, self.log), (False, 10, True, ["flatten_failed"]))                   # five looks, two seconds apart
        r, ok, sold, took = self.exit_([self.book(5)], [5], None, [RuntimeError("503")] * 9)
        self.assertEqual((ok, len(sold), took, r.exposed), (False, 5, 2, True))                                  # the stop is gone: 0.4 s apart
        r, ok, sold, took = self.exit_([self.book(5)], [5], None, [RuntimeError("503")] * 9, exposed_at=T.replace(tzinfo=timezone.utc) - timedelta(seconds=15))
        self.assertEqual((ok, len(sold), took), (False, 5, 10))                                                    # for so long already: slower again
        r, ok, sold, took = self.exit_([self.book(5), self.book(0)], [5, 0], None, [RuntimeError("client_order_id must be unique")])
        self.assertEqual((ok, took, self.log[0]), (True, 0, "flatten_dedup"))
        late = T.replace(tzinfo=timezone.utc)
        self.assertEqual(self.exit_([self.book(5)], [5], until=late)[2], [])                                      # no time left: nothing begins
        r, ok, sold, _ = self.exit_([self.book(5), self.book(-2), self.book(0)], [5, -2, 0])
        self.assertEqual((ok, r.failed, r.blocks, [s[:2] for s in sold]), (True, True, {"position_flipped": True}, [(5, False), (2, True)]))

    def test_an_exit_waits_for_what_works_already(self):
        entry = self.book(5, {"client_order_id": "t-e-k", "type": "market"})
        r, ok, sold, _ = self.exit_([entry, self.book(7), self.book(0)], [5, 7, 0])
        self.assertEqual((ok, sold), (True, [(7, False, "t-x-k-0")]))
        ours = self.book(5, {"client_order_id": "t-x-k-0", "type": "market"}, pending_exit=True, n_exits=1)
        r, ok, sold, took = self.exit_([ours, ours, None, self.book(0)], [5, 0])
        self.assertEqual((ok, sold, took), (True, [], 6))
        r, ok, sold, took = self.exit_([ours, ours, self.book(5, n_exits=1), self.book(5, n_exits=1), self.book(0)], [5, 5, 0])
        self.assertEqual((ok, sold), (True, [(5, False, "t-x-k-1")]))
        # flat, and an order left behind filled while it was cancelled: not flat, look again
        r, ok, sold, _ = self.exit_([self.book(0, {}), self.book(-1), self.book(0)], [0, -1, 0], {"filled_qty": "1"})
        self.assertEqual((ok, [s[:2] for s in sold]), (True, [(1, True)]))
        r, ok, sold, _ = self.exit_([self.book(0, {})], [0])                       # flat, and what is left behind ends without a fill
        self.assertEqual((ok, sold, self.log[0]), (True, [], ("settled", ["0"])))
        # at the end our own working exit is cancelled, not the stop
        r, ok, sold, _ = self.exit_([self.book(5, {}, {"client_order_id": "t-x-k-0", "type": "market"}, pending_exit=True)], [5])
        self.assertEqual((ok, self.log[-3][1]), (False, ["1"]))

    def test_whose_business_a_bare_position_is(self):
        t0 = T.replace(tzinfo=paper.NY)

        def ask(orders=(), at=t0, covered=False, open_=True, rep=None, **k):
            r = self.runner(**k)
            del r.__dict__["not_ours_to_protect"]
            r.now, r._local, r.orders_seen, r.own_executions = (lambda: at), (lambda t: t.replace(tzinfo=None)), list(orders), dict
            r.broker.clock = lambda: {"is_open": open_}
            with mock.patch.object(paper.exposure, "report", return_value=rep or {"status": "ok", "positions": []}):
                return r.not_ours_to_protect(self.book(5), covered), r
        stop = {"id": "s", "client_order_id": "t-s-k-0", "type": "stop", "status": "canceled"}
        leg = {"id": "l", "client_order_id": "leg", "type": "stop", "status": "canceled"}
        entry = {"id": "e", "client_order_id": "t-e-k", "type": "market", "status": "filled", "legs": [leg]}
        for o, gone, why in (([stop], (), "stop_cancelled_elsewhere"), ([entry], (), "stop_cancelled_elsewhere"), ([{**stop, "status": "pending_cancel"}], (), "stop_cancelled_elsewhere"), ([stop], ("s",), None), ([entry], ("l",), None),
                             ([entry], ("e",), "stop_cancelled_elsewhere"), ([{**entry, "status": "canceled"}], (), None), ([{**stop, "status": "expired"}], (), None), ([{**stop, "client_order_id": "t-s-old-0"}], (), None), ([{**stop, "type": "market"}], (), None)):
            self.assertEqual(ask(o, cancelled=set(gone))[0], why, (o, gone))
        ago = lambda n, **k: {**stop, **k, "canceled_at": (t0 - timedelta(seconds=n)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}  # noqa: E731
        self.assertEqual([ask([ago(n)])[0] for n in (-5.5, -5, -1, 0, paper.SETTLE_S - .1, paper.SETTLE_S, 60)], ["stop_cancelled_elsewhere"] * 2 + ["unknown"] * 3 + ["stop_cancelled_elsewhere"] * 2)
        self.assertEqual(ask([{**ago(0), "status": "pending_cancel", "canceled_at": None, "updated_at": ago(1)["canceled_at"]}])[0], "unknown")
        self.assertIsNone(ask([stop], open_=False)[0])
        s = lambda x: timedelta(seconds=x)  # noqa: E731
        bare = lambda n, **k: {"status": "ok", "positions": [{"bare_now_s": 99}, {"bare_now_s": n, "still_open": True, **k}, {"bare_now_s": 0, "still_open": True}]}  # noqa: E731
        limit = paper.RESTORE_S
        self.assertEqual([ask(safe_at=t0 - s(x), rep=bare(50))[0] for x in (0, limit, limit + 1)], [None, None, "bare_too_long"])
        self.assertEqual([ask(rep=bare(x))[0] for x in (0, limit, limit + 1)], [None, None, "bare_too_long"])
        self.assertIsNone(ask(rep=bare(50), covered=True)[0])
        why, r = ask(rep={"status": "unknown"})
        self.assertEqual((why, r.unsure), ("unknown", t0))
        self.assertEqual([ask(rep={"status": "unknown"}, unsure=t0 - s(paper.UNSURE_S - x))[0] for x in (.001, 0)], ["unknown", "bare_unknown"])
        self.assertEqual(ask(rep={"status": "unknown"}, unsure=t0 - s(1))[1].unsure, t0 - s(1))                 # since the first doubt, not the last
        self.assertIsNone(ask(unsure=t0)[1].unsure)
        day = lambda h, m, us=0: t0.replace(hour=h, minute=m) - timedelta(microseconds=us)  # noqa: E731
        self.assertEqual([ask([stop], at=x)[0] for x in (day(9, 30, 1), day(9, 30), day(16, 0, 1), day(16, 0))], [None, "stop_cancelled_elsewhere", "stop_cancelled_elsewhere", None])

    def test_the_part_of_an_entry(self):
        sig = SimpleNamespace(side=1, stop=98.0)
        part = {"status": "canceled", "filled_qty": "3", "legs": [{"id": "l", "status": "canceled", "filled_qty": "0"}]}

        def cover(entry, held="3", s=sig, answer=None, ended=True, lost=0):
            r, asked = self.runner(answer), []

            def position(_):
                asked.append(1)
                if len(asked) <= lost:
                    raise RuntimeError("503")
                return {"qty": held}
            r.broker.position, r.cancel = position, lambda i: ended
            r.cover_part({**part, **entry}, s, "t-e-k")
            return self.sent, self.log
        self.assertEqual(cover({}), ([(3, -1, 98.0, "t-s-k-0")], ["order_confirmed", "part_covered"]))
        self.assertEqual(cover({}, "8")[0], [(3, -1, 98.0, "t-s-k-0")])
        self.assertEqual(cover({"filled_qty": ".3"}, ".3")[0], [(.3, -1, 98.0, "t-s-k-0")])
        self.assertEqual(cover({}, "-3", SimpleNamespace(side=-1, stop=102.0))[0], [(3, 1, 102.0, "t-s-k-0")])
        self.assertEqual(cover({}, answer={"status": "pending_new"})[1], ["order_confirmed", "part_stop_sent"])
        self.assertEqual(cover({}, "2"), ([], ["part_gone"]))
        for nothing in ({"status": "filled"}, {"status": "partially_filled"}, {"filled_qty": "0"}, {"legs": [{"id": "l", "status": "filled", "filled_qty": "3"}]}):
            self.assertEqual(cover(nothing), ([], []), nothing)
        live = {"legs": [{"id": "l", "status": "held", "filled_qty": "0"}]}
        self.assertEqual([len(cover(live, ended=x)[0]) for x in (True, False)], [1, 0])
        self.assertEqual(cover({"legs": [{"id": "l", "status": "held", "filled_qty": "1"}]})[0], [])
        self.assertEqual([len(cover({}, lost=x)[0]) for x in (1, 2, 3)], [1, 1, 0])                  # asked three times, and never placed blindly

    def test_one_good_stop_stays_while_the_others_end(self):
        t0, good = T.replace(tzinfo=timezone.utc), {"stop_price": "99", "client_order_id": "good"}

        def ends(*stops, qty=5, **k):
            r, gone = self.runner(**k), []
            r.cancel, r.cancel_and_settle, r.safe_book = gone.append, (lambda rows, **kw: gone.append("all")), None
            b = self.book(qty, *stops, pending_exit=k.get("pending", False))
            return r.ensure_protection(b), gone, r
        ok, gone, r = ends({**good, "qty": "3"}, good)
        self.assertEqual((ok, gone, r.exposed, r.failed, r.safe_at, r.extra_since, self.log, self.sent), (True, ["0"], True, False, t0, t0, ["extra_stop_ending"], []))
        self.assertEqual(ends(good, good)[1], ["0"])                                                   # of two good ones the newest stays
        self.assertEqual(ends(good, {**good, "status": "pending_cancel"})[1], [])                     # asked for already
        for late, want in ((60, ([], False)), (60.001, (["1"], True))):                                # for more than a minute: asked again, and red
            _, gone, r = ends(good, {**good, "status": "pending_cancel"}, extra_since=t0 - timedelta(seconds=late))
            self.assertEqual((gone, r.failed, r.extra_since, self.log), (*want, t0 - timedelta(seconds=late), []))
        self.assertTrue(ends(good, good, failed=True)[2].failed)
        self.assertEqual(ends({**good, "qty": "7", "filled_qty": "2"}, {**good, "qty": "1"})[1], ["1"])
        for bad in ([{**good, "status": "pending_cancel"}, {**good, "qty": "3"}], [{**good, "qty": "3"}, {**good, "qty": "3"}], [{**good, "stop_price": "80"}, {**good, "qty": "3"}]):      # none of them covers it as it should
            self.assertEqual(ends(*bad)[:2], (False, ["all"]))
        self.assertIsNone(ends(good, extra_since=t0)[2].extra_since)

    def wait(self, answers, took=0.0, **k):
        """``_wait`` on a clock of its own. ``answers``: status (or None: no answer) from a second on. (status, how long, cancels)"""
        r, clock, gone = object.__new__(paper.Runner), [100.0], []

        def ask(i):
            clock[0] += took
            st = [s for at, s in answers if at <= clock[0] - 100][-1]
            if st is None:
                raise RuntimeError("503")
            return {"status": st}
        r.__dict__.update(mono=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + s), broker=SimpleNamespace(order=ask), cancel=lambda i: gone.append(round(clock[0] - 100, 2)))
        if "sent" in k:
            k["sent"] = 100.0 - k["sent"]
        return r._wait("o", **k).get("status"), round(clock[0] - 100, 3), gone

    def test_how_long_an_order_is_watched(self):
        self.assertEqual(self.wait([(0, "new"), (1, "filled")]), ("filled", 1.0, []))
        self.assertEqual(self.wait([(0, "new")]), ("new", 20.0, []))
        self.assertEqual(self.wait([(0, "new"), (3.5, "filled")]), ("filled", 4.0, []))                    # every second after the third
        self.assertEqual(self.wait([(0, "new")], seconds=3.125), ("new", 3.125, []))
        self.assertEqual(self.wait([(0, "new")], seconds=2, done=("new",)), ("new", 0, []))
        self.assertEqual(self.wait([(0, "new"), (2.6, "canceled")], seconds=9, again=True), ("canceled", 2.75, [1.0, 2.0]))
        # a part: so much longer and no more; the rest may come meanwhile
        self.assertEqual(self.wait([(0, "partially_filled")], part=1.5, sent=0), ("partially_filled", 1.5, []))
        self.assertEqual(self.wait([(0, "new"), (1, "partially_filled")], part=1.5, sent=0), ("partially_filled", 2.5, []))
        self.assertEqual(self.wait([(0, "partially_filled"), (1, "filled")], part=1.5, sent=0), ("filled", 1.0, []))
        self.assertEqual(self.wait([(0, "new"), (8, "filled")], part=1.5, sent=0), ("filled", 8.0, []))     # nothing filled: no hurry, but no slower looks
        # the budget from the sending on: 4.7 s less one step and seven requests as slow as the slowest seen
        self.assertEqual(self.wait([(0, None)], part=1.5, sent=0), (None, 4.45, []))
        self.assertEqual(self.wait([(0, None)], part=1.5, sent=.2), (None, 2.85, []))
        self.assertGreater(self.wait([(0, None)], took=.1, part=1.5, sent=0)[1], 3.7)                       # the mean of the requests, not their sum
        self.assertEqual(self.wait([(0, "partially_filled")], part=1.5, sent=1), ("partially_filled", 0, []))
        self.assertEqual(self.wait([(0, "partially_filled")], took=.5, part=1.5, sent=0), ("partially_filled", 1.25, []))       # slow answers: sooner

    def test_orders_that_must_end_are_cancelled_again_until_they_have(self):
        r, asked = self.runner(), []
        r.cancel, r._wait = (lambda i: asked.append(i)), lambda i, **k: asked.append((i, k)) or {"status": "canceled" if i == "a" else "new"}
        self.assertIs(r.cancel_and_settle([{"id": "a"}]), True)
        self.assertEqual(asked, ["a", ("a", {"seconds": 10, "again": True})])
        self.assertIs(r.cancel_and_settle([{"id": "a"}, {"id": "b"}], 3), False)
        self.assertEqual((sorted(r.settled), asked[-1]), (["a", "b"], ("b", {"seconds": 3, "again": True})))

    def test_a_cancel_needs_the_brokers_own_word(self):
        def cancel(*answers):
            left, slept = list(answers), []
            b = SimpleNamespace(_request=lambda m, p: left.pop(0), sleep=slept.append)
            try:
                paper.AlpacaPaper.cancel(b, "o")
                return "yes", len(answers) - len(left), slept
            except RuntimeError as e:
                return type(e).__name__, len(answers) - len(left), slept
        for code in (204, 404, 422):
            self.assertEqual(cancel((code, None)), ("yes", 1, []))
        self.assertEqual(cancel((200, None), (200, None), (204, None)), ("yes", 3, [.1, .1]))
        self.assertEqual(cancel(*[(200, None)] * 9), ("BrokerError", 3, [.1] * 3))
        self.assertEqual((cancel((503, {"message": "x"}))[0], cancel((403, "x"))[0]), ("BrokerError", "RuntimeError"))


if __name__ == "__main__":
    unittest.main()
