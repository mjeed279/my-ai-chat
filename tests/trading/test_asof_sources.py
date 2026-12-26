"""What earns whole, ours and measured (trading/asof_sources.py). Made-up answers only: no broker, no bot, no real day."""
import random
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from trading.asof_record import Bad
from trading.asof_sources import Ask, Clocks, Drift, Page, Sent, Terms, grain, measured, ours, whole

T = datetime(2026, 12, 28, 15, 0, 0, tzinfo=timezone.utc)


def t(s):
    return T + timedelta(seconds=s)


def at(s):
    return t(s).isoformat().replace("+00:00", "Z")


NOW = timedelta(0)
END = Terms(empty=True, final=NOW)         # made up, as everything here: by id, an empty page is the end
ASK = Ask("fills", "paper-1", "SPY", t(0), t(1000), 100)


def rows(*seconds):
    return [{"id": f"r{i}", "ts": at(s), "symbol": "SPY"} for i, s in enumerate(seconds)]


def full(n):
    return Terms(full=n, final=NOW)


def server(listed, by, cap, ask=ASK, back=1.0, most=50, short=False):
    """A server with a limit of its own (``cap``; a list: one for each page), and a reader that goes on until nothing new comes, or
    (``short``) until a page is not full."""
    pages, cursor, seen = [], None, set()
    for i in range(most):
        if cursor is None:
            rest = listed
        elif by == "id":
            rest = listed[[r["id"] for r in listed].index(cursor) + 1:]
        else:
            rest = [r for r in listed if r["ts"] > cursor]
        n = cap if isinstance(cap, int) else cap[min(i, len(cap) - 1)]
        got = rest[:n]
        pages.append(Page(ask, cursor, t(1001 + 2 * i), t(1002 + 2 * i), 200, got))
        if not {r["id"] for r in got} - seen or short and len(got) < min(n, ask.limit):
            break
        seen |= {r["id"] for r in got}
        cursor = got[-1]["id"] if by == "id" else at((datetime.fromisoformat(got[-1]["ts"]) - T).total_seconds() - back)
    return pages


class Case(unittest.TestCase):
    def bad(self, why, call, *a, **kw):
        with self.assertRaises(Bad) as e:
            call(*a, **kw)
        self.assertIn(why, str(e.exception))


class Whole(Case):
    MANY = rows(*range(10, 80, 10))        # 7

    def test_every_row(self):
        for cap in range(1, 9):
            with self.subTest(cap=cap):
                self.assertEqual(whole(ASK, server(self.MANY, "id", cap), "id", END), self.MANY)          # whatever the server's own limit
                self.assertEqual(whole(ASK, server(self.MANY, "id", cap, short=True), "id", full(cap)), self.MANY)
                if cap > 1:
                    self.assertEqual(whole(ASK, server(self.MANY, "time", cap, short=True), "time", full(cap)), self.MANY)
        few = replace(ASK, limit=3)                                                                       # we ask for less than it gives
        self.assertEqual(whole(few, server(self.MANY, "time", 3, few, short=True), "time", full(50)), self.MANY)
        for by, terms in (("id", END), ("id", full(5)), ("time", full(5))):
            self.assertEqual(whole(ASK, server([], by, 5), by, terms), [])

    def test_random_lists(self):
        """Many rows of one instant, any limit of the server, sometimes stopped early: the whole list or none."""
        r, got = random.Random(5), 0
        for _ in range(3000):
            listed, by, cap = rows(*sorted(r.choice([10, 10.5, 11, 12, 20, 30]) for _ in range(r.randint(0, 12)))), r.choice(["id", "time"]), r.randint(1, 9)
            terms = r.choice([full(cap), END])
            pages = server(listed, by, cap, back=r.choice([.4, 1, 5]), short=terms != END)
            try:
                self.assertEqual(whole(ASK, pages[:r.randint(0, len(pages))] if r.random() < .3 else pages, by, terms), listed)
                got += 1
            except Bad:
                pass
        self.assertGreater(got, 1000)

    def test_a_limit_that_shrinks_between_two_pages(self):
        """ChatGPT's case: three of four rows, then a page that the server cut at one. It looks like an end, and is none."""
        four = rows(10, 20, 30, 40)
        pages = [Page(ASK, None, t(1001), t(1002), 200, four[:3]), Page(ASK, at(25), t(1003), t(1004), 200, four[2:3])]
        self.bad("does not say how its list ends", whole, ASK, pages, "time", END)
        self.bad("does not say how its list ends", whole, ASK, pages, "time", Terms(final=NOW))
        self.assertEqual(whole(ASK, server(four, "id", [3, 1]), "id", END), four)                         # an empty page does not depend on it

    def test_what_the_source_does_not_say(self):
        """Nothing is known of any real source, so this is what holds for them all."""
        for by in ("id", "time"):
            pages = server(self.MANY, by, 4)
            self.bad("when its list is final", whole, ASK, pages, by, Terms())
            self.bad("when its list is final", whole, ASK, pages, by, Terms(full=4, empty=True))
            self.bad("how its list ends", whole, ASK, pages, by, Terms(final=NOW))
            self.bad("how its list ends", whole, ASK, pages, by, Terms(empty="yes", final=NOW))
            for wrong in (full(0), full(-1), full(True), full(4.0), Terms(empty=True, final=timedelta(-1))):
                self.assertRaises(ValueError, whole, ASK, pages, by, wrong)

    def test_the_list_has_to_be_final(self):
        late = replace(END, final=timedelta(seconds=1))
        pages = server(self.MANY, "id", 4)                                                                # first asked 1 s after the end
        self.assertEqual(whole(ASK, pages, "id", late), self.MANY)
        self.bad("before the list was final", whole, ASK, pages, "id", replace(late, final=timedelta(seconds=1.1)))

    def test_a_page_that_is_cut_is_not_the_end(self):
        for by, terms in (("id", END), ("id", full(3)), ("time", full(3))):
            pages = server(self.MANY, by, 3, short=terms != END)
            for n in range(1, len(pages)):
                self.bad("the end was not reached", whole, ASK, pages[:n], by, terms)
        self.bad("nothing was asked", whole, ASK, [], "id", END)
        self.bad("more rows", whole, ASK, server(self.MANY, "id", 4), "id", full(3))                      # not what it documents
        self.bad("after the end", whole, ASK, server(self.MANY, "id", 3), "id", full(4))

    def test_rows_of_one_instant(self):
        """As many as the server gives at once: the ones behind them never come."""
        for cap in (1, 3):
            self.bad("may be cut", whole, ASK, server(rows(10, 10, 10, 20), "time", cap, short=True), "time", full(cap))
        self.assertEqual(len(whole(ASK, server(rows(10, 10, 10, 20), "time", 5, short=True), "time", full(5))), 4)
        self.assertEqual(len(whole(ASK, server(rows(5, 10, 10, 10, 20), "time", 4, short=True), "time", full(4))), 5)          # the instant is cut, and comes again

    def test_a_page_without_a_full_answer(self):
        for i in range(3):
            for what in ({"status": 500}, {"status": None}, {"received": None}, {"rows": None}, {"rows": {"message": "no"}}):
                pages = server(self.MANY, "id", 4)
                pages[i] = replace(pages[i], **what)
                self.bad("without a full answer", whole, ASK, pages, "id", END)

    def test_one_question(self):
        for what in ({"account": "paper-2"}, {"symbol": "QQQ"}, {"source": "orders"}, {"began": t(1)}, {"ended": t(999)}, {"limit": 50}):
            pages = server(self.MANY, "id", 4)
            pages[1] = replace(pages[1], ask=replace(ASK, **what))
            self.bad("another question", whole, ASK, pages, "id", END)
        for what in ("account", "symbol", "source"):
            ask = replace(ASK, **{what: " "})
            self.bad("a name that is none", whole, ask, server([], "id", 4, ask), "id", END)
        self.assertRaises(ValueError, whole, ASK, [], "page", END)

    def test_times_of_the_requests(self):
        pages = server(self.MANY, "id", 4)
        self.assertEqual(len(whole(ASK, [replace(pages[0], sent=t(1000), received=t(1000)), replace(pages[1], sent=t(1000)), pages[2]], "id", END)), 7)
        for i, what in ((0, {"sent": t(999.9)}), (1, {"sent": t(1001.9)}), (2, {"received": t(1004)})):
            self.bad("asked before", whole, ASK, [replace(p, **what) if i == j else p for j, p in enumerate(pages)], "id", END)

    def test_the_chain_by_id(self):
        a, b, c = server(self.MANY, "id", 4)
        self.bad("does not start at the beginning", whole, ASK, [b, c], "id", END)
        self.bad("does not go on", whole, ASK, [a, c], "id", END)
        self.bad("does not go on", whole, ASK, [a, replace(b, cursor=None), c], "id", END)
        self.bad("does not go on", whole, ASK, [a, replace(b, cursor="r2", rows=self.MANY[3:]), c], "id", END)
        self.bad("came again", whole, ASK, [a, replace(b, rows=a.rows), c], "id", END)                         # the pointer turns in a circle
        self.bad("after the end", whole, ASK, [a, b, c, replace(c, sent=t(1010), received=t(1011))], "id", END)
        self.bad("after the end", whole, ASK, [Page(ASK, None, t(1001), t(1002), 200, []), Page(ASK, "r0", t(1003), t(1004), 200, self.MANY)], "id", END)
        self.bad("rows out of order", whole, ASK, [a, replace(b, rows=[{"id": "x", "ts": at(39), "symbol": "SPY"}])], "id", END)
        same = rows(10, 10, 10)                                                                           # one instant over two pages is in order
        self.assertEqual(whole(ASK, server(same, "id", 2), "id", END), same)

    def test_the_chain_by_time(self):
        a, b, *_ = pages = server(self.MANY, "time", 4, short=True)
        self.assertEqual([r["id"] for r in b.rows], ["r3", "r4", "r5", "r6"])
        self.bad("does not reach back", whole, ASK, [a, replace(b, cursor=at(40), rows=self.MANY[4:])], "time", full(4))
        self.bad("a time that is none", whole, ASK, [a, replace(b, cursor=None)], "time", full(4))
        self.bad("is gone", whole, ASK, [a, replace(b, rows=self.MANY[4:])], "time", full(4))
        self.bad("changed", whole, ASK, [a, replace(b, rows=[{**self.MANY[3], "qty": 1}, *self.MANY[4:]])], "time", full(4))
        self.bad("outside the time", whole, ASK, [a, replace(b, rows=self.MANY[2:6])], "time", full(4))
        self.assertEqual(whole(ASK, [a, replace(b, cursor=at(30), rows=self.MANY[3:]), *pages[2:]], "time", full(4)), self.MANY)      # behind 30 s, 30 s itself need not come
        self.assertEqual(whole(ASK, server(self.MANY, "time", 4, back=15, short=True), "time", full(4)), self.MANY)          # further back than needed
        self.bad("nothing new", whole, ASK, [a, replace(a, cursor=at(-50), sent=b.sent, received=b.received)], "time", full(4))
        self.bad("outside the time", whole, ASK, [a, replace(b, cursor=at(-50), rows=rows(-1))], "time", full(4))

    def test_rows(self):
        def ask(got, ask=ASK):
            return whole(ask, [Page(ask, None, t(1001), t(1002), 200, got), Page(ask, "z", t(1003), t(1004), 200, [])], "id", END)
        good = {"id": "z", "ts": at(1000), "symbol": "SPY"}
        self.assertEqual(ask([good]), [good])
        self.assertEqual(ask([{**good, "ts": at(0)}]), [{**good, "ts": at(0)}])
        for row, why in (({**good, "symbol": "QQQ"}, "another symbol"), ({"id": "z", "ts": at(5)}, "another symbol"), ("z", "another symbol"),
                         ({**good, "id": None}, "a name that is none"), ({**good, "ts": "2026-12-28T15:00:05"}, "not said to be UTC"),
                         ({**good, "ts": at(-1)}, "outside the time"), ({**good, "ts": at(1001)}, "outside the time")):
            self.bad(why, ask, [row])
        self.bad("out of order", ask, [{**good, "id": "y"}, {**good, "ts": at(999)}])
        self.bad("twice in one page", ask, [good, good])
        self.bad("more rows", ask, [{**good, "id": "y"}, good], replace(ASK, limit=1))


def order(name, client, **kw):
    return {"id": name, "client_order_id": client, "symbol": "SPY", "replaces": None, "replaced_by": None, "legs": None, **kw}


def sent(client, name, s=0, **kw):
    return Sent(**{"client": client, "symbol": "SPY", "saved": t(s), "sent": t(s), "order": name, **kw})


class Ours(Case):
    def day(self):
        """An entry with its stop, the stop moved once by us, and an exit."""
        legs = [order("s1", "broker-1", replaced_by="s2"), order("s2", "c-s2", replaces="s1")]
        return [order("e", "c-e", legs=legs), order("x", "c-x")], [sent("c-e", "e"), sent("c-s2", "s2", 5), sent("c-x", "x", 9)]

    def says(self, orders, journal, *not_ours):
        got = ours(orders, journal)
        self.assertEqual({k for k, v in got.items() if v is not True}, set(not_ours), got)
        return got

    def test_a_day(self):
        self.assertEqual(self.says(*self.day()), dict.fromkeys(("e", "x", "s1", "s2"), True))
        self.assertEqual(ours([], []), {})
        orders, journal = self.day()
        moved = orders[0]["legs"].pop()                                       # listed beside the entry, not under it
        self.says(orders + [moved], journal)

    def test_an_order_of_somebody_else(self):
        orders, journal = self.day()
        self.says(orders + [order("f", "c-e-2", legs=[order("fs", "b")])], journal, "f", "fs")            # looks like ours, was never saved
        self.says(orders + [order("f", None), order("g", None)], journal, "f", "g")

    def test_the_line_has_to_fit(self):
        for what in ({"symbol": "QQQ"}, {"saved": t(9.1)}, {"client": "c-y"}):
            orders, journal = self.day()
            journal[2] = replace(journal[2], **what)
            self.says(orders, journal, "x")

    def test_a_name_twice(self):
        orders, journal = self.day()
        self.says(orders + [order("f", "c-x")], journal, "x", "f")                                        # two orders, one client id
        self.says(orders, journal + [journal[2]], "x")                                                    # two lines, the same
        self.says(orders + [order("f", "c-f")], journal + [sent("c-x", "f")], "x", "f")                   # one client id, two orders
        self.says(orders, journal + [sent("c-z", "x")], "x")                                              # one order, two client ids
        orders[0]["legs"][0]["client_order_id"] = "c-x"
        self.says(orders, journal, "x", "s1", "s2")
        self.bad("listed twice", ours, orders + [order("x", "c-w")], journal)
        self.bad("listed twice", ours, orders + [order("s1", "c-w")], journal)

    def test_an_order_that_took_the_place_of_another(self):
        orders, journal = self.day()
        self.says(orders, [journal[0], journal[2]], "s2")                                                 # somebody else moved our stop
        for name, what in ((0, {"replaced_by": None}), (0, {"replaced_by": "s3"}), (1, {"replaces": "s0"}), (0, {"symbol": "QQQ"})):
            orders, journal = self.day()
            orders[0]["legs"][name].update(what)
            self.says(orders, journal, *(("s1", "s2") if "symbol" in what else ("s2",)))
        orders, journal = self.day()
        self.says([order("f", "b", replaced_by="g"), order("g", "c-g", replaces="f")], [sent("c-g", "g")], "f", "g")        # we moved one that was not ours
        self.says([order("f", "c-f", replaces="g", replaced_by="g"), order("g", "c-g", replaces="f", replaced_by="f")], [sent("c-f", "f"), sent("c-g", "g")], "f", "g")

    def test_a_leg(self):
        orders, journal = self.day()
        self.says(orders, journal[1:], "e", "s1", "s2")                                                   # what hangs on another's order is another's
        self.says(orders, journal + [sent("broker-1", "s1")], "s1", "s2")                                 # the broker makes the legs, not we

    def test_a_list_that_cannot_be_relied_on(self):
        orders, journal = self.day()
        self.bad("not in the list", ours, orders[:1], journal)
        self.bad("fate is not known", ours, orders, journal + [sent("c-y", None)])
        self.says(orders, journal + [sent("c-y", None, refused=True)])
        for line in (sent("c-y", "y", refused=True), sent("c-x", None, refused=True), sent("c-y", None, refused=None)):
            self.bad("both refused and taken", ours, orders, journal[:2] + [line])
        self.bad("an order that is none", ours, [None], [])
        self.bad("a name that is none", ours, [order("", "c")], [])
        self.bad("a name that is none", ours, orders, journal + [sent(" ", None, refused=True)])


class Measured(Case):
    def ask(self, *fills, width=2.0, drift=Drift(0, t(-1000), t(1000))):
        """fills: (sent, stamp, seen) in seconds"""
        rows = [{"id": str(i), "order": f"o{i}", "ts": s if isinstance(s, str) else at(s)} for i, (_, s, _) in enumerate(fills)]
        return measured(rows, {f"o{i}": t(a) for i, (a, *_) in enumerate(fills)}, {str(i): t(b) for i, (*_, b) in enumerate(fills)},
                        timedelta(seconds=width), drift)

    def test_the_bound_holds_for_every_clock(self):
        """Whatever the difference is and wherever in between it happened, the bound is not below it."""
        for off in (-3.25, -.5, 0, .5, 3.25):
            for part in (0, .25, .5, 1):
                with self.subTest(off=off, part=part):
                    got = self.ask((0, part + off, 1), width=3)
                    self.assertGreaterEqual(got.skew, abs(off))
                    self.assertLessEqual(got.skew, abs(off) + 2)

    def test_the_numbers(self):
        self.assertEqual(self.ask((0, .5, 1)), Clocks(t(0), t(1), .6))        # written ".500000": known to a tenth
        self.assertEqual(self.ask((0, 5, 1), width=3), Clocks(t(0), t(1), 6))
        self.assertEqual(self.ask((0, -5, 1), width=3), Clocks(t(0), t(1), 7))
        self.assertEqual(self.ask((0, .5, 1), (50, 51.5, 51)), Clocks(t(0), t(51), 1.6))                  # the largest of them, not the mean

    def test_how_coarse_a_stamp_is(self):
        for ts, s in (("15:00:05Z", 1), ("15:00:05.000Z", 1), ("15:00:05.120Z", .01), ("15:00:05.123Z", .001), ("15:00:05.123456Z", 1e-6), ("15:00:05.123456789Z", 1e-6),
                      ("15:00:05.100+00:00", .1)):
            self.assertEqual(grain("2026-12-28T" + ts), timedelta(seconds=s), ts)

    def test_a_fill_that_measures_nothing(self):
        self.bad("no fill", self.ask)
        self.bad("no fill", self.ask, (0, .5, 1.9))                           # 1.9 s and a tenth on either side
        self.assertEqual(self.ask((0, .5, 1.8)).skew, 1.4)
        self.assertEqual(self.ask((0, .5, 1), (0, 500, 900)), Clocks(t(0), t(1), .6))                     # a stop that waited
        rows = [{"id": "1", "order": "o", "ts": at(.5)}]
        self.bad("no fill", measured, rows, {}, {"1": t(1)}, timedelta(9), Drift(0, t(-9), t(9)))
        self.bad("no fill", measured, rows, {"o": t(0)}, {}, timedelta(9), Drift(0, t(-9), t(9)))
        self.bad("not said to be UTC", self.ask, (0, "2026-12-28T15:00:00.5", 1))

    def test_one_that_disagrees(self):
        self.bad("cannot both be true", self.ask, (0, .5, 1), (0, 903, 900))    # waited long, yet stamped 3 s after it was seen
        self.bad("cannot both be true", self.ask, (0, .5, 1), (100, 90, 900))
        self.assertEqual(self.ask((0, .5, 1), (0, 901.5, 900.9)).skew, .6)    # .5 at least: no contradiction
        self.assertEqual(self.ask((0, .5, 1), (0, 901.5, 900.8)).skew, .6)    # .6 at least: still none
        self.bad("went back", self.ask, (0, .5, 1), (10, 9, 9))
        self.assertEqual(self.ask((1, 1.5, 1)).skew, .6)

    def test_between_two_fills(self):
        """Nothing is measured there: only a proven bound of the drift, over a time without a break, covers it."""
        two = (201.5, 201.9, 202), (0, .5, 1)
        self.bad("nothing proves", self.ask, *two, drift=None)
        self.bad("nothing proves", self.ask, two[1], drift=None)
        self.assertEqual(self.ask(*two, drift=Drift(0, t(0), t(202))), Clocks(t(0), t(202), .6))
        got = self.ask(*two, drift=Drift(.01, t(0), t(202)))
        self.assertEqual((got.began, got.ended, round(got.skew, 9)), (t(0), t(202), 2.62))                # .6, and .01 for each of 202 s
        self.assertEqual(self.ask((0, .5, 1.7), (.1, .5, .6)).ended, t(1.7))                              # the later end counts
        for rate in (-.1, float("nan"), float("inf"), None, True, "0"):
            self.assertRaises(ValueError, self.ask, *two, drift=Drift(rate, t(0), t(202)))

    def test_the_bound_holds_for_clocks_that_part(self):
        for rate in (-.01, .01):
            off = lambda s: .5 + rate * s                                     # noqa: E731, B023
            got = self.ask((0, .5 + off(.5), 1), (100, 100.5 + off(100.5), 101), width=3, drift=Drift(.01, t(0), t(101)))
            for s in range(102):
                self.assertGreaterEqual(got.skew, abs(off(s)))

    def test_fills_that_contradict_the_drift(self):
        """ChatGPT's case: no difference, and 10 s later 10 s of it, with a drift of 0. That is no wide margin but a wrong bound."""
        two = (0, .05, .1), (10, 20.05, 10.1)
        for fills in (two, two[::-1], ((0, .05, .1), (10, .05, 10.1))):
            for rate in (0, .5, .95):
                self.bad("cannot both be true", self.ask, *fills, drift=Drift(rate, t(0), t(20)))
            self.assertGreater(self.ask(*fills, drift=Drift(1, t(0), t(20))).skew, 10)
        self.bad("cannot both be true", self.ask, (0, .05, .1), (5, 5.05, 5.1), (10, 11.05, 10.1), drift=Drift(0, t(0), t(20)))
        # .01 wide on either side of .05: 9.88 s at least between the two, over 10.1 s at most
        self.bad("cannot both be true", self.ask, *two, drift=Drift(9.87 / 10.1, t(0), t(20)))
        self.assertGreater(self.ask(*two, drift=Drift(9.89 / 10.1, t(0), t(20))).skew, 10)

    def test_a_break_of_the_clocks(self):
        """What lies outside of the time that the drift is proven for covers nothing and contradicts nothing."""
        two = (0, .5, 1), (100, 105.5, 101)                                   # set by 5 s in between
        self.assertEqual(self.ask(*two, drift=Drift(0, t(0), t(50))), Clocks(t(0), t(1), .6))
        self.bad("no fill", self.ask, *two, drift=Drift(0, t(2), t(50)))
        self.bad("no fill", self.ask, two[0], drift=Drift(0, t(.1), t(50)))
        self.bad("no fill", self.ask, two[0], drift=Drift(0, t(0), t(.9)))


class Shapes(Case):
    WRONG = (None, 7, 0, 1.5, True, False, "", " ", "x", [], ["x"], [None], {}, {"id": "x"}, [[]], "0001-01-01T00:00:00Z", "9999-12-31T23:59:59.999999Z")

    def test_whatever_the_broker_answers(self):
        """Evidence or Bad, never another error: whoever writes the record waits for Bad alone."""
        def order_day(**what):
            return [order("e", "c-e", legs=[{**order("s", "b"), **what}]), {**order("x", "c-x"), **what}]
        journal, refused = [sent("c-e", "e"), sent("c-x", "x")], 0
        fill, when = {"id": "1", "order": "o", "ts": at(.5)}, ({"o": t(0)}, {"1": t(1)}, timedelta(9), Drift(0, t(-9), t(9)))
        page = Page(ASK, None, t(1001), t(1002), 200, [])
        calls = [(ours, x, journal) for x in self.WRONG] + [(ours, [x], []) for x in self.WRONG]
        calls += [(ours, order_day(**{k: x}), journal) for k in order("x", "c") for x in self.WRONG]
        calls += [(measured, x, *when) for x in self.WRONG] + [(measured, [x], *when) for x in self.WRONG]
        calls += [(measured, [{**fill, k: x}], *when) for k in fill for x in self.WRONG]
        for by, terms in (("id", END), ("id", full(1)), ("time", full(1))):
            calls += [(whole, ASK, [replace(page, rows=x)], by, terms) for x in self.WRONG] + [(whole, ASK, [replace(page, rows=[x])], by, terms) for x in self.WRONG]
            calls += [(whole, ASK, [replace(page, rows=[{**rows(5)[0], k: x}])], by, terms) for k in ("id", "ts", "symbol") for x in self.WRONG]
            calls += [(whole, ASK, [replace(page, rows=rows(5)), replace(page, cursor=x, sent=t(1003), received=t(1004))], by, terms) for x in self.WRONG]
            calls += [(whole, ASK, [replace(page, status=x)], by, terms) for x in self.WRONG]
        for call, *a in calls:
            with self.subTest(call=call.__name__, given=a[:2]):
                try:
                    call(*a)
                except Bad:
                    refused += 1
        self.assertGreater(refused, 300)

    def test_an_answer_that_is_no_list_of_orders(self):
        for x in (7, 0, False, "", {}):
            self.bad("legs: no list", ours, [order("1", "c", legs=x)], [])
            self.bad("orders: no list", ours, x, [])
            self.bad("fills: no list", measured, x, {}, {}, timedelta(9), Drift(0, t(-9), t(9)))
        for k in ("client_order_id", "replaces", "replaced_by", "symbol"):
            for x in (["c"], {}, 7, 0, ""):
                self.bad("a name that is none", ours, [order("1", "c", **{}) | {k: x}], [])
        self.bad("a name that is none", ours, [order("1", "c", symbol=None)], [])
        self.bad("a fill that is none", measured, ["x"], {}, {}, timedelta(9), Drift(0, t(-9), t(9)))
        for k in ("id", "order"):
            self.bad("a name that is none", measured, [{"id": "1", "order": "o", "ts": at(0), k: []}], {}, {}, timedelta(9), Drift(0, t(-9), t(9)))


if __name__ == "__main__":
    unittest.main()
