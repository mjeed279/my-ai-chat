"""The record of what the bot received (trading/capture.py). Synthetic bars and a simulated broker throughout; the runner is
the real one, unchanged."""
import json
import random
import threading
import unittest
import unittest.mock
from dataclasses import replace
from datetime import timedelta

from tests.trading.test_paper import CFG, ET, breakout, calls, drift, history, make, utc
from trading import capture
from trading.capture import Recorder, attach, compare, link, replay
from trading.models import Signal

CODE = "c" * 64
DAWN = utc(9, 25)


def short(m):
    return 100.0 if m < 29 else 99.3 if m < 89 else 99.8


def day(path=breakout, start=DAWN, feed=None, write=None, tamper=None, record=True, minutes=340):
    """(runner, broker, clock, the record's text, its recorder)"""
    r, broker, clock, data = make(start, path)
    if feed:
        r.bars_fn = feed(r.bars_fn, clock)
    if tamper:
        tamper(r)
    lines, rec = [], None
    if record:
        rec = Recorder(write or lines.append, CFG, CODE)
        attach(r, rec)
    r.run(max_minutes=minutes)
    if rec:
        rec.close(0.2 if write else 5)
    return r, broker, clock, "".join(lines), rec


def again(text, cfg=CFG, code=CODE):
    return replay(text, cfg, code)


def forged(rows):
    """A whole record of these rows, as if they had been written so."""
    out, before = [], ""
    for i, row in enumerate(rows):
        body = json.dumps({**row, "n": i})
        before = link(before, body)
        out.append(f"{before} {body}\n")
    return "".join(out)


def parsed(text):
    return [json.loads(x.partition(" ")[2]) for x in text.splitlines()]


class Match(unittest.TestCase):
    def matches(self, *a, **k):
        r, broker, _, text, rec = day(*a, **k)
        self.assertIsNone(rec.broken)
        got = again(text)
        self.assertEqual((got["inputs"], got["decisions"], got["outside"]), ("complete", "match", "not compared"), got)
        return got["counts"], broker, text

    def test_whole_days_with_entries_and_exits_both_ways(self):
        for path in (breakout, short, drift):
            with self.subTest(path.__name__):
                n, broker, text = self.matches(path)
                self.assertTrue(calls(broker, "entry"))
                self.assertGreater(n["decisions"], 300)
                self.assertTrue(any(x["said"] and x["told"] is None for x in parsed(text) if x["kind"] == "decision"))
                self.assertTrue(any(x["told"] for x in parsed(text) if x["kind"] == "decision"))

    def test_a_start_in_the_middle_of_the_day(self):
        self.matches(start=utc(10, 47))

    def test_missing_minutes_reads_that_fail_jumps_and_wicks(self):
        def feed(real, clock):
            rng = random.Random(3)
            gone = {m for m in range(390) if rng.random() < .1} | {29, 59}

            def f(sym, s, e):
                if clock.now() > utc(9, 40) and rng.random() < .1:
                    raise RuntimeError("feed")
                out = []
                for b in real(sym, s, e):
                    m = (b.ts.hour - 9) * 60 + b.ts.minute - 30
                    if b.ts.date() == utc(12, 0).date():
                        if m in gone:
                            continue
                        if m in (50, 120, 121):              # alone: dropped; confirmed by the next: both are used
                            b = replace(b, close=b.close * 1.06, high=b.high * 1.06)
                        if m == 200:
                            b = replace(b, high=b.high * 1.02)
                    out.append(b)
                return out
            return f
        n, *_ = self.matches(feed=feed)
        self.assertGreater(n["unread"], 5)

    def corrected(self, change):
        def feed(real, clock):
            def f(sym, s, e):
                out = []
                for b in real(sym, s, e):
                    if b.ts.date() == utc(12, 0).date() and (b.ts.hour, b.ts.minute) == (9, 57):
                        b = change(b, clock.now())
                    out += [b] if b else []
                return out
            return f
        return feed

    def test_a_late_correction_and_a_minute_that_comes_late(self):
        late = utc(10, 0, 30)                                # after the decision of 10:00
        n, _, text = self.matches(feed=self.corrected(lambda b, now: b if now < late else replace(b, high=b.close + .3, volume=9e5)))
        self.assertEqual(n["corrected"], 1)
        n, _, _ = self.matches(feed=self.corrected(lambda b, now: None if now < late else b))
        self.assertEqual(n["corrected"], 1)
        # Taken in before the decision of 10:00 it changes nothing that was said later, but the order is what is replayed:
        rows = parsed(text)
        polls = [i for i, x in enumerate(rows) if x["kind"] == "bars" and any("T09:57" in b[1] and b[6] == 9e5 for b in x["bars"])]
        self.assertGreater(len(polls), 1)

    def test_the_same_bar_again_is_neither_a_correction_nor_a_second_decision(self):
        def feed(real, clock):
            return lambda sym, s, e: [b for b in real(sym, s, e) for _ in range(2)]
        n, _, text = self.matches(feed=feed)
        self.assertEqual(n["corrected"], 0)
        bars = [x["bar"][1] for x in parsed(text) if x["kind"] == "decision"]
        self.assertEqual(len(bars), len(set(bars)))

    def test_a_minute_that_is_not_finished_is_recorded_and_not_used(self):
        def feed(real, clock):
            data = [b for b in history(breakout) if b.ts.day == 20]

            def f(sym, s, e):
                now = e.astimezone(ET).replace(tzinfo=None)
                return real(sym, s, e) + [replace(b, close=b.close + .05, high=b.high + .05) for b in data if b.ts <= now < b.ts + timedelta(minutes=1)]
            return f
        n, _, text = self.matches(feed=feed)
        self.assertEqual(n["corrected"], 0)
        with unittest.mock.patch.object(capture, "code_id", lambda: CODE):
            got = compare(text, CFG, [b for b in history(breakout) if b.ts.day == 20])
            self.assertEqual({k for k, v in got["last"].items() if v} | {k for k, v in got["decided"].items() if v}, {"same", "volume_same"})
            self.assertEqual(got["revised"], 0)

    def test_the_counts(self):
        def feed(real, clock):
            fails = {40, 41, 42}
            n = [0]

            def f(*a):
                n[0] += 1
                if n[0] in fails:
                    raise RuntimeError("feed")
                return real(*a)
            return f
        n, _, text = self.matches(feed=feed)
        rows = parsed(text)
        self.assertEqual(n, {"decisions": sum(x["kind"] == "decision" for x in rows), "differ": 0, "corrected": 0, "unread": 3})

    def test_a_warm_up_that_failed_first(self):
        def feed(real, clock):
            fails = [RuntimeError("feed")] * 2

            def f(*a):
                if fails:
                    raise fails.pop()
                return real(*a)
            return f
        self.matches(feed=feed)


class Differs(unittest.TestCase):
    def differs(self, tamper):
        *_, text, rec = day(tamper=tamper)
        self.assertIsNone(rec.broken)
        got = again(text)
        self.assertEqual((got["inputs"], got["decisions"]), ("complete", "differ"))
        return got["counts"]["differ"]

    def test_a_strategy_that_says_something_else(self):
        def tamper(r):
            new = r.new_strategy

            def odd():
                s = new()
                real = s.on_bar
                s.on_bar = lambda b, p: [Signal("QQQ", 1, stop=99.0, reason="x")] if (b.ts.hour, b.ts.minute) == (12, 7) and b.ts.day == 20 else real(b, p)
                return s
            r.new_strategy = odd
        self.assertEqual(self.differs(tamper), 1)

    def test_a_strategy_that_raises(self):
        def tamper(r):
            new = r.new_strategy

            def odd():
                s = new()
                real = s.on_bar
                s.on_bar = lambda b, p: 1 / 0 if (b.ts.hour, b.ts.minute) == (12, 7) and b.ts.day == 20 else real(b, p)
                return s
            r.new_strategy = odd
        self.assertEqual(self.differs(tamper), 1)

    def test_a_bar_that_never_reached_the_strategy_or_came_twice_or_changed(self):
        *_, text, _ = day()
        rows = parsed(text)
        i = next(i for i, x in enumerate(rows) if x["kind"] == "decision" and x["said"])
        changed = {**rows[i], "bar": [*rows[i]["bar"][:5], rows[i]["bar"][5] + .01, rows[i]["bar"][6]]}
        for name, x in {"never": rows[:i] + rows[i + 1:], "twice": rows[:i + 1] + rows[i:], "changed": rows[:i] + [changed] + rows[i + 1:],
                        "silent": rows[:i] + [{**rows[i], "said": []}] + rows[i + 1:]}.items():
            with self.subTest(name):
                self.assertEqual(again(forged(x))["decisions"], "differ")
        self.assertEqual(again(forged(rows))["decisions"], "match")

    def test_a_last_bar_that_was_never_asked_about(self):
        rows = parsed(day()[3])
        i = max(i for i, x in enumerate(rows) if x["kind"] == "decision")
        self.assertEqual(again(forged(rows[:i] + [rows[-1]]))["counts"]["differ"], 1)


class Incomplete(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = day(minutes=70)[3]
        assert again(cls.text)["decisions"] == "match"

    def refused(self, text, why="", **k):
        got = again(text, **k)
        self.assertEqual((got["inputs"], got["decisions"]), ("incomplete", "unknown"), got)
        self.assertNotIn("counts", got)
        self.assertIn(why, got["why"])

    def test_every_single_line_lost_or_moved(self):
        lines = self.text.splitlines(keepends=True)
        for i in range(len(lines)):
            self.refused("".join(lines[:i] + lines[i + 1:]), f"line {i + 1} is" if i < len(lines) - 1 else "no end")
            if i:
                self.refused("".join(lines[:i - 1] + [lines[i], lines[i - 1]] + lines[i + 1:]), "not the one")

    def test_cut_anywhere(self):
        rng = random.Random(1)
        for n in [0, 1, len(self.text) - 1, *(rng.randrange(len(self.text)) for _ in range(200))]:
            self.refused(self.text[:n])

    def test_one_character_changed(self):
        rng = random.Random(2)
        for i in [len(self.text) - 3, *(rng.randrange(len(self.text)) for _ in range(200))]:
            self.refused(self.text[:i] + ("7" if self.text[i] != "7" else "8") + self.text[i + 1:])

    def test_lines_after_the_end_and_a_second_record(self):
        self.refused(self.text + self.text)
        rows = parsed(self.text)
        self.refused(forged(rows + rows[-1:]), "order")

    def test_other_code_or_configuration(self):
        self.refused(self.text, "other code", code="d" * 64)
        self.refused(self.text, "other code", code=None)
        self.assertEqual(again(self.text, cfg=dict(reversed(CFG.items())))["decisions"], "match")      # the order of the keys says nothing
        for change in ({"allow_short": False}, {"max_lateness_s": 46}, {"new": 1}):
            self.refused(self.text, "configuration", cfg={**CFG, **change})

    def test_a_clock_that_ran_backwards(self):
        rows = parsed(self.text)
        i = [i for i, x in enumerate(rows) if x["kind"] == "bars"][5]
        back = lambda s: {**rows[i], "came": (capture.datetime.fromisoformat(rows[i]["asked"]) - timedelta(seconds=s)).isoformat()}  # noqa: E731
        self.assertEqual(again(forged(rows[:i] + [back(5)] + rows[i + 1:]))["inputs"], "complete")
        self.refused(forged(rows[:i] + [back(6)] + rows[i + 1:]), "backwards")

    def test_no_warm_up_or_no_live_bars(self):
        rows = parsed(self.text)
        self.refused(forged([x for x in rows if x["kind"] != "warmed"]), "ValueError")
        self.refused(forged([x for x in rows if x["kind"] != "warm"]), "ValueError")
        self.refused(forged([rows[0], rows[-1]]), "no live bars")

    def test_a_process_that_died(self):
        r, *_ = make(DAWN)
        lines, n = [], [0]
        real = r.bars_fn

        def feed(*a):
            n[0] += 1
            if n[0] == 40:
                raise KeyboardInterrupt
            return real(*a)
        r.bars_fn = feed
        rec = Recorder(lines.append, CFG, CODE)
        attach(r, rec)
        with self.assertRaises(KeyboardInterrupt):
            r.run()
        rec.waiting.put({"kind": "end"})                     # only to end the thread of this test, outside the count
        rec.thread.join(5)
        self.refused("".join(lines[:-1]), "no end")


class NoInfluence(unittest.TestCase):
    """The same day with and without the record: the same words, orders and moments."""

    def same(self, write=None, most=None):
        plain = day(drift, record=False)
        old = capture.MOST_WAITING
        capture.MOST_WAITING = most or old
        try:
            heard = day(drift, write=write)
        finally:
            capture.MOST_WAITING = old
        self.assertEqual(plain[0].events, heard[0].events)
        self.assertEqual(plain[1].log, heard[1].log)
        self.assertEqual(plain[1].orders_, heard[1].orders_)
        self.assertEqual(plain[2].now(), heard[2].now())
        self.assertTrue(calls(plain[1], "entry"))
        return heard

    def test_a_disk_that_works(self):
        self.assertIsNone(self.same()[4].broken)

    def test_a_disk_that_fails_at_once_or_later(self):
        for good in (0, 1, 200):
            lines = []

            def write(line):
                if len(lines) == good:
                    raise OSError("full")
                lines.append(line)
            rec = self.same(write)[4]
            self.assertIn("not written", rec.broken)
            self.assertEqual(again("".join(lines))["decisions"], "unknown")

    def test_a_disk_that_hangs(self):
        free, lines = threading.Event(), []

        def write(line):
            lines.append(line)
            free.wait()
        for most in (None, 50):
            rec = self.same(write, most)[4]
            self.assertTrue(rec.broken)
            self.assertEqual(again("".join(lines))["decisions"], "unknown")
        free.set()

    def test_something_that_cannot_be_written_down(self):
        lines = []
        rec = Recorder(lines.append, CFG, CODE)
        rec.put("odd", x=object())
        self.assertFalse(rec.close())
        self.assertEqual(again("".join(lines))["inputs"], "incomplete")


def nothing(real, clock):
    return lambda *a: []


class Scope(unittest.TestCase):
    """A whole file is not a whole day, and no decision is no agreement (ChatGPT, 20261226T075640Z)."""

    def covers(self, *a, **k):
        *_, text, rec = day(*a, **k)
        self.assertIsNone(rec.broken)
        got = again(text)
        self.assertEqual(got["inputs"], "complete")
        return got["scope"], got["decisions"], text

    def test_a_whole_day(self):
        sc, says, text = self.covers(minutes=400)
        self.assertEqual((sc, says), ({"is": "whole", "ended": "session_end", "minutes": 385, "read": 385, "ever_came": 385, "in_time": 385}, "match"))
        rows = parsed(text)
        polls = [i for i, x in enumerate(rows) if x["kind"] == "bars"]
        for name, x in {"one minute not asked about": [x for i, x in enumerate(rows) if i != polls[100] and not (x["kind"] == "decision" and i == polls[100] + 1)],
                        "how it ended is not said": [x for x in rows if x["kind"] != "ran"],
                        "handed over": [{**x, "ended": "handoff"} if x["kind"] == "ran" else x for x in rows]}.items():
            with self.subTest(name):
                self.assertEqual(again(forged(x))["scope"]["is"], "part")

    def test_a_feed_without_a_bar(self):
        sc, says, _ = self.covers(feed=nothing, minutes=400)
        self.assertEqual((sc["is"], sc["read"], sc["ever_came"], sc["in_time"], says), ("whole", 385, 0, 0, "no_decisions"))
        sc, says, _ = self.covers(feed=nothing, minutes=10)
        self.assertEqual((sc["is"], sc["ended"], sc["read"], says), ("part", "handoff", 5, "unknown"))
        history_only = lambda real, clock: lambda *a: [b for b in real(*a) if b.ts.day != 20]  # noqa: E731
        self.assertEqual(self.covers(feed=history_only, minutes=400)[1], "no_decisions")

    def test_every_bar_at_once_at_the_end_is_a_whole_day_and_not_a_feed_in_time(self):
        """ChatGPT, 20261226T095438Z: 384 empty answers, then the whole day in the last one."""
        def feed(real, clock):
            return lambda *a: [b for b in real(*a) if b.ts.day != 20 or clock.now() >= utc(15, 55)]
        sc, _, text = self.covers(feed=feed, minutes=400)
        self.assertEqual((sc["is"], sc["read"], sc["ever_came"], sc["in_time"]), ("whole", 385, 385, 1))
        self.assertGreater(sum(x["kind"] == "bars" and not x["bars"] for x in parsed(text)), 383)

    def test_in_time_is_the_arrival_and_not_the_question(self):
        """The answer for 10:14 is asked for 2 s after its close. It counts until 45 s after it, as for an entry."""
        rows = parsed(self.covers(minutes=400)[2])
        i = next(i for i, x in enumerate(rows) if x["kind"] == "bars" and x["bars"] and x["bars"][-1][1].endswith("T10:14:00"))
        asked = capture.datetime.fromisoformat(rows[i]["asked"])
        self.assertEqual(asked, utc(10, 15, 2))
        for late, n in ((43, 385), (44, 384)):
            with self.subTest(late):
                x = {**rows[i], "came": (asked + timedelta(seconds=late)).isoformat()}
                sc = again(forged(rows[:i] + [x] + rows[i + 1:]))["scope"]
                self.assertEqual((sc["is"], sc["read"], sc["ever_came"], sc["in_time"]), ("whole", 385, 385, n))

    def test_a_minute_that_comes_with_the_next_one_is_late(self):
        def feed(real, clock):
            def f(sym, s, e):
                got = real(sym, s, e)
                if not utc(10, 15) <= clock.now() < utc(10, 16):
                    return got
                return [b for b in got if b.ts != utc(10, 14).astimezone(ET).replace(tzinfo=None)]
            return f
        sc, _, _ = self.covers(feed=feed, minutes=400)       # 10:14 comes with the answer of 10:16
        self.assertEqual((sc["is"], sc["ever_came"], sc["in_time"]), ("whole", 385, 384))

    def test_an_unfinished_minute_has_not_come(self):
        """10:14 is shown only while it runs, by an answer of 10:14:02, and never again."""
        gap = utc(10, 14).astimezone(ET).replace(tzinfo=None)

        def feed(real, clock):
            def f(sym, s, e):
                got = [b for b in real(sym, s, e) if b.ts != gap]
                return got + [replace(got[-1], ts=gap)] if utc(10, 14) <= clock.now() < utc(10, 15) else got
            return f
        sc, _, text = self.covers(feed=feed, minutes=400)
        self.assertTrue(any(b[1] == gap.isoformat() for x in parsed(text) if x["kind"] == "bars" for b in x["bars"]))
        self.assertEqual((sc["is"], sc["ever_came"], sc["in_time"]), ("whole", 384, 384))

    def test_an_early_end_a_late_start_and_a_stop_are_part_of_a_day(self):
        sc, says, _ = self.covers(minutes=10)
        self.assertEqual((sc["is"], sc["ended"], sc["read"], says), ("part", "handoff", 5, "match"))
        sc, _, _ = self.covers(start=utc(10, 47), minutes=400)
        self.assertEqual((sc["is"], sc["ended"], sc["read"]), ("part", "session_end", 308))
        self.assertEqual((sc["ever_came"], sc["in_time"]), (308, 308))                               # the minutes before it came too, unasked

        def stop(r):
            asked = [0]

            def control():
                asked[0] += 1
                return asked[0] < 9, "test"
            r.control_fn = control
        sc, _, _ = self.covers(tamper=stop, minutes=400)
        self.assertEqual((sc["is"], sc["ended"]), ("part", "emergency_stop"))

    def test_minutes_that_could_not_be_read(self):
        def feed(real, clock):
            def f(*a):
                if utc(11, 0) < clock.now() < utc(11, 4):
                    raise RuntimeError("feed")
                return real(*a)
            return f
        sc, says, _ = self.covers(feed=feed, minutes=400)
        self.assertEqual((sc["is"], sc["ended"], sc["read"], says), ("part", "session_end", 381, "match"))

    def test_an_incomplete_record_has_no_scope(self):
        self.assertEqual(again("")["scope"], {"is": "unknown"})

    def test_a_run_that_raised_and_was_closed(self):
        r, *_ = make(DAWN)
        lines, n, real = [], [0], r.bars_fn

        def feed(*a):
            n[0] += 1
            if n[0] == 40:
                raise KeyboardInterrupt
            return real(*a)
        r.bars_fn = feed
        rec = Recorder(lines.append, CFG, CODE)
        attach(r, rec)
        with self.assertRaises(KeyboardInterrupt):
            r.run()
        self.assertTrue(rec.close())
        got = again("".join(lines))
        self.assertEqual((got["inputs"], got["scope"]["is"], got["scope"]["ended"]), ("complete", "part", "raised"))


class Outside(unittest.TestCase):
    def setUp(self):
        same_code = unittest.mock.patch.object(capture, "code_id", lambda: CODE)
        same_code.start()
        self.addCleanup(same_code.stop)

    @classmethod
    def setUpClass(cls):
        cls.text = day(minutes=70)[3]
        cls.today = [b for b in history(breakout) if b.ts.day == 20]
        ended = max(b[1] for x in parsed(cls.text) if x["kind"] == "bars" for b in x["bars"])
        cls.here = [b for b in cls.today if b.ts.isoformat() <= ended]

    def last(self, other, text=None):
        return {k: v for k, v in compare(text or self.text, CFG, other)["last"].items() if v}

    def test_prices_and_no_verdict(self):
        here, n = self.here, len(self.here)
        whole = compare(self.text, CFG, self.today)
        self.assertEqual(self.last(self.today), {"same": n, "volume_same": n})
        self.assertEqual({k: v for k, v in whole["decided"].items() if v}, {"same": n, "volume_same": n})
        self.assertEqual(whole["revised"], 0)
        other = [replace(here[0], close=here[0].close * 1.0001), replace(here[1], close=here[1].close * 1.001), *here[3:]]
        self.assertEqual(self.last(other), {"same": n - 3, "near": 1, "far": 1, "only_bot": 1, "volume_same": n - 1})
        for by, kind in ((1.00019, "near"), (1.00021, "far"), (.99981, "near"), (.99979, "far")):
            far = [replace(b, open=b.open / by, high=b.high / by, low=b.low / by, close=b.close / by) for b in here[:1]]
            self.assertEqual(self.last(far + here[1:])[kind], 1, by)
        day_before = [b for b in history(breakout) if b.ts.day == 19]
        self.assertEqual(compare(self.text, CFG, day_before + self.today), whole)                      # that day alone
        missing = [x if x["kind"] != "bars" else {**x, "bars": [b for b in x["bars"] if "T09:41" not in b[1]]} for x in parsed(self.text)]
        missing = [x for x in missing if not (x["kind"] == "decision" and "T09:41" in x["bar"][1])]
        self.assertEqual(self.last(self.today, forged(missing))["only_other"], 1)
        with self.assertRaises(ValueError):
            compare(self.text[:-1], CFG, self.today)

    def test_the_volume_is_counted_apart(self):
        here, n = self.here, len(self.here)
        for volume, kind in ((here[0].volume + 1, "volume_other"), (0.0, "volume_other"), (float("nan"), "volume_unknown"),
                             (float("inf"), "volume_unknown"), (-1.0, "volume_unknown"), (None, "volume_unknown")):
            with self.subTest(volume):
                self.assertEqual(self.last([replace(here[0], volume=volume), *here[1:]]), {"same": n, "volume_same": n - 1, kind: 1})

    def test_a_price_that_is_none(self):
        here, n = self.here, len(self.here)
        for bad in (0.0, -1.0, float("nan"), float("inf"), None):
            for field in ("open", "high", "low", "close"):
                with self.subTest(field, bad=bad):
                    self.assertEqual(self.last([replace(here[0], **{field: bad}), *here[1:]]), {"same": n - 1, "unusable": 1, "volume_same": n})

    def test_what_came_is_compared_and_not_what_the_filter_made_of_it(self):
        """A wick that the filter cuts, and a bar that it refuses: both came so, and the history has them so."""
        for change, kind in ((lambda b: replace(b, high=b.high * 1.02), "same"), (lambda b: replace(b, low=0.0), "unusable")):
            with self.subTest(kind):
                fix = lambda b: change(b) if (b.ts.hour, b.ts.minute) == (10, 20) else b  # noqa: B023, E731
                r, _, _, text, _ = day(feed=lambda real, clock: lambda *a: [fix(b) for b in real(*a)], minutes=70)      # noqa: B023
                self.assertIn("wick_cut" if kind == "same" else "bar_dropped", [e["kind"] for e in r.events])
                got, n = compare(text, CFG, [fix(b) for b in self.today]), len(self.here)
                self.assertEqual(got["last"]["same"], n if kind == "same" else n - 1)
                self.assertEqual((got["decided"]["same"], got["decided"]["far"], got["revised"]), (got["last"]["same"], 0, 0))
                self.assertEqual(got["last"]["unusable"], kind == "unusable")
                if kind == "unusable":                       # broken on the bot's side alone
                    self.assertEqual(compare(text, CFG, self.today)["last"]["unusable"], 1)

    def test_another_symbol_or_a_minute_twice_is_refused(self):
        with self.assertRaisesRegex(ValueError, "symbol"):
            compare(self.text, CFG, [replace(self.here[0], symbol="SPY"), *self.here[1:]])
        with self.assertRaisesRegex(ValueError, "twice"):
            compare(self.text, CFG, self.here + self.here[:1])
        rows = [{**x, "bars": [["SPY", *b[1:]] for b in x["bars"]]} if x["kind"] == "bars" else x for x in parsed(self.text)]
        rows = [{**x, "bar": ["SPY", *x["bar"][1:]]} if x["kind"] == "decision" else x for x in rows]
        with self.assertRaisesRegex(ValueError, "symbol"):
            compare(forged(rows), CFG, self.here)

    def test_the_version_decided_on_and_the_last_one(self):
        """The volume of 09:57 is corrected after its decision: the history agrees with the last version, not with that one."""
        def fix(b):
            return replace(b, volume=9e5) if (b.ts.hour, b.ts.minute) == (9, 57) else b

        def feed(real, clock):
            return lambda *a: [fix(b) if clock.now() >= utc(10, 0, 30) else b for b in real(*a)]
        text = day(feed=feed, minutes=70)[3]
        self.assertEqual(again(text)["counts"]["corrected"], 1)
        got, n = compare(text, CFG, [fix(b) for b in self.today]), len(self.here)
        self.assertEqual({k: v for k, v in got["decided"].items() if v}, {"same": n, "volume_same": n - 1, "volume_other": 1})
        self.assertEqual({k: v for k, v in got["last"].items() if v}, {"same": n, "volume_same": n})
        self.assertEqual(got["revised"], 1)


class Code(unittest.TestCase):
    def test_the_code_is_every_source_file(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "strategies").mkdir()
            (root / "a.py").write_text("1")
            seen = [capture.code_id(root)]
            for f, text in (("a.py", "2"), ("strategies/b.py", ""), ("c.py", "")):
                (root / f).write_text(text)
                seen.append(capture.code_id(root))
            (root / "c.py").rename(root / "d.py")
            seen.append(capture.code_id(root))
            self.assertEqual(len(set(seen)), 5)
            (root / "note.txt").write_text("x")
            self.assertEqual(capture.code_id(root), seen[-1])


if __name__ == "__main__":
    unittest.main()
