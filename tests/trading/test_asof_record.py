"""The record that trading/asof.py judges from (trading/asof_record.py). Made-up records only: no broker, no bot, no real day."""
import copy
import json
import unittest
from datetime import datetime, timedelta, timezone

from trading.asof_record import FIELDS, judge_one, review, Book

T = datetime(2026, 12, 28, 15, 0, 0, tzinfo=timezone.utc)
DAY, RECORD = "2026-12-28", "made-up-1"
A, B = "run-1.1", "run-1.2"                # one job and its second attempt


def at(s):
    return (T + timedelta(seconds=s)).isoformat().replace("+00:00", "Z")


def line(kind, **what):
    return {"v": 1, "kind": kind, **what}


def listed(kind, rows, account="paper-1", symbol="SPY", **kw):
    return line(kind, **{"account": account, "symbol": symbol, "began": at(-3600), "ended": at(3700), "source": "made up", "whole": True, "rows": rows, **kw})


def day():
    """Run A buys 5 and asks twice, run B (after a restart) sells them and asks once; every decision was told the truth."""
    def asks(run, n, s, told, filled):
        return [line("decision", run=run, n=n, symbol="SPY", account="paper-1", at=at(s), told=told),
                line("read", decision=f"{run}:{n}", account="paper-1", run=run, symbol="SPY", began=at(s - 3), ended=at(s - 2), filled=filled, fallback=False)]
    rows = []
    for run, s in ((A, -1000), (B, 500)):
        rows += [line("run", run=run, account="paper-1", began=at(s)),
                 line("clock", run=run, bot="made up", broker="made up", began=at(s), ended=at(s + 1400), skew=.5, measured=True)]
    rows += asks(A, 0, 0, 0, {}) + asks(A, 1, 60, 5, {"e": 5}) + asks(B, 0, 700, 0, {"e": 5, "x": -5})
    rows += [line("position", account="paper-1", symbol="SPY", edge=e, at=at(s), qty=0, source="made up") for e, s in (("start", -3600), ("end", 3600))]
    rows += [listed("fills", [{"id": "1", "order": "e", "ts": at(30), "qty": 5, "symbol": "SPY"}, {"id": "2", "order": "x", "ts": at(600), "qty": -5, "symbol": "SPY"}]),
             listed("orders", [{"id": "e", "qty": 5, "symbol": "SPY", "ours": True}, {"id": "x", "qty": -5, "symbol": "SPY", "ours": True}]),
             listed("events", [])]
    return rows


ALL = (f"{A}:0", f"{A}:1", f"{B}:0")


def one(rows, kind, **name):
    found = [r for r in rows if r["kind"] == kind and all(r[k] == v for k, v in name.items())]
    assert len(found) == 1, found
    return found[0]


def ending(raws, **other):
    """The closing line that a faithful writer puts after these lines. Counted here on its own, not by the reader."""
    raws, last, ids = [x for x in raws if x.strip()], {}, set()
    for x in raws:
        try:
            row = json.loads(x)
            kind, run, n = row["kind"], row["run"], row.get("n")
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
        if kind in ("run", "clock") and isinstance(run, str) and run.strip():
            last.setdefault(run, None)
        if kind == "decision" and isinstance(run, str) and run.strip() and type(n) is int and n >= 0:
            ids.add((run, n))
            last[run] = n if last.get(run) is None else max(last[run], n)
    return json.dumps(line("close", **{"record": RECORD, "day": DAY, "lines": len(raws), "decisions": len(ids), "last": last, **other}))


def closed(raws):
    raws = list(raws)
    return review(raws + [ending(raws)], DAY, RECORD)


class Record(unittest.TestCase):
    def ask(self, rows, extra=()):
        return closed([json.dumps(r) for r in rows] + list(extra))

    def says(self, rows, extra=(), why="", **bad):
        """``bad``: which decisions are not proven any more (a0, a1, b0), and their verdict; the others have to stay proven."""
        got = self.ask(rows, extra)
        want = [bad.get(k, "proven") for k in ("a0", "a1", "b0")]
        self.assertEqual([got["verdicts"][d][0] for d in ALL], want, got["verdicts"])
        for d, w in zip(ALL, want):
            if w != "proven":
                self.assertIn(why, got["verdicts"][d][1])
        return got

    every = {"a0": "unproven", "a1": "unproven", "b0": "unproven"}

    def test_a_whole_day(self):
        got = self.says(day())
        self.assertEqual({k: got[k] for k in ("counts", "unread", "skipped", "reads_without_decision")},
                         {"counts": {"proven": 3}, "unread": 0, "skipped": 0, "reads_without_decision": 0})
        self.assertEqual(self.ask(reversed(day())), {**got, "verdicts": got["verdicts"]})                 # the order of the lines says nothing
        self.assertEqual((got["flaws"], got["certified"]), ([], list(ALL)))
        self.assertEqual(closed([]), {"verdicts": {}, "counts": {}, "unread": 0, "skipped": 0, "reads_without_decision": 0, "flaws": [], "certified": []})
        self.says(day(), ["", "  \n", b"\n"])

    def test_a_quantity_that_was_not_so(self):
        rows = day()
        one(rows, "decision", run=A, n=1)["told"] = 0
        self.says(rows, a1="differs", why="another quantity")

    def test_a_restart_that_took_the_same_name(self):
        """The second process called itself like the first: which of them asked is not known. Nothing else is touched."""
        rows = day() + [line("run", run=A, account="paper-1", began=at(100))]
        self.says(rows, a0="unproven", a1="unproven", why="run: recorded twice")
        rows = day() + [{**one(day(), "decision", run=A, n=0), "at": at(200)}]                          # it counted from 0 again
        self.says(rows, a0="unproven", why="decision: recorded twice")

    def test_a_process_after_the_read(self):
        rows = day()
        one(rows, "run", run=A)["began"] = at(0)
        self.says(rows, a0="unproven", why="began after the read")
        one(rows, "run", run=A)["began"] = at(-3)
        self.says(rows)
        one(rows, "run", run=A)["account"] = "paper-2"
        self.says(rows, a0="unproven", a1="unproven", why="run: another account")

    def test_a_damaged_line_between_two_whole_ones(self):
        rows = [json.dumps(r) for r in day()]
        for bad in ('{"v": 1, "kind": "read", "decis', b"\xff\xfe{", "[]", "7", "null", "{}", '{"kind": []}', '{"kind": "?"}', '{"kind": "run"}', "[" * 100_000,
                    '{"v": 1, "kind": "decision", "run": "run-1.1"}', '{"v": 1, "kind": "decision", "run": "run-1.1", "n": true}',
                    '{"v": 1, "kind": "decision", "run": "run-1.1", "n": -1}', '{"v": 1, "kind": "read", "decision": " "}'):
            with self.subTest(bad[:40]):
                got = closed(rows[:5] + [bad] + rows[5:])
                self.assertEqual((got["counts"], got["unread"]), ({"proven": 3}, 1))
                self.assertEqual((got["flaws"], got["certified"]), (["lines unread: 1"], []))

    def test_a_contradiction_that_lost_its_last_brace(self):
        """Found by the reviewer: whole, the line takes the proof away; cut, it cannot be read and the decision looks proven. The day is not evidence."""
        rows = day()
        other = json.dumps({**one(rows, "read", decision=f"{A}:0"), "fallback": True})
        self.assertEqual(self.says(rows, [other], a0="unproven", why="recorded twice")["certified"], [])
        got = self.says(rows, [other[:-1]])
        self.assertEqual((got["flaws"], got["certified"]), (["lines unread: 1"], []))

    def test_only_a_file_without_a_flaw_certifies(self):
        def certified(rows, flaw):
            got = self.ask(rows)
            self.assertEqual(got["certified"], [])
            self.assertEqual([flaw in f for f in got["flaws"]], [True], got["flaws"])
            self.assertGreater(got["counts"]["proven"], 0)
        rows = day()
        certified(rows + [{**one(rows, "read", decision=f"{A}:1"), "fallback": True}], f"read: recorded twice, not the same ({A}:1)")
        certified(rows + [line("position", account="paper-1", symbol="QQQ", edge="end")], "position: fields missing or unknown (paper-1, QQQ, end)")      # no decision asks for it
        certified(rows + [{**one(rows, "run", run=A), "run": "run-9", "v": 2}], "run: another version of the record (run-9)")
        certified([r for r in rows if not (r["kind"] == "read" and r["decision"] == f"{A}:0") and not (r["kind"] == "decision" and r["n"] == 0 and r["run"] == A)], "decisions skipped: 1")
        certified(rows + [{**one(rows, "read", decision=f"{A}:0"), "decision": f"{A}:7"}], "reads without a decision: 1")
        one(rows, "decision", run=A, n=1)["told"] = 0                                                   # a whole file: what differs in it is no flaw of the file
        got = self.ask(rows)
        self.assertEqual((got["flaws"], got["certified"]), ([], [ALL[0], ALL[2]]))

    def test_times_at_the_edge_of_the_calendar(self):
        """Found by the reviewer: adding the clocks' difference to the last moment there is stopped the whole day."""
        last, first = "9999-12-31T23:59:59.999999Z", "0001-01-01T00:00:00Z"
        qqq = [line("decision", run=B, n=1, symbol="QQQ", account="paper-1", at=at(700), told=0),
               line("read", decision=f"{B}:1", account="paper-1", run=B, symbol="QQQ", began=at(697), ended=at(698), filled={}, fallback=False)]
        qqq += [line("position", account="paper-1", symbol="QQQ", edge=e, at=at(s), qty=0, source="made up") for e, s in (("start", -3600), ("end", 3600))]
        qqq += [listed(k, [], symbol="QQQ") for k in ("fills", "orders", "events")]
        rows = day() + qqq
        spy = [r for r in rows if r.get("symbol") == "SPY"]
        one(spy, "position", edge="end")["at"] = last
        for kind in ("fills", "orders", "events"):
            one(spy, kind)["ended"] = last
        got = self.says(rows, **self.every, why="cannot be reckoned with")
        self.assertEqual(got["verdicts"][f"{B}:1"][0], "proven")
        for i, row in enumerate(day()):                                                                 # any time of any line, at either edge: never a crash
            for path in [(k,) for k in ("at", "began", "ended") if k in row] + [("rows", j, "ts") for j, x in enumerate(row.get("rows", [])) if "ts" in x]:
                for edge in (first, last):
                    rows = day() + qqq
                    spot = rows[i]
                    for k in path[:-1]:
                        spot = spot[k]
                    spot[path[-1]] = edge
                    with self.subTest(kind=row["kind"], path=path, edge=edge):
                        got = self.ask(rows)["verdicts"]
                        self.assertEqual(len(got), 4)
                        if row["kind"] not in ("run", "clock") or row["run"] != B:
                            self.assertEqual(got[f"{B}:1"][0], "proven")

    def test_a_damaged_line_that_still_names_its_decision(self):
        rows = [r for r in day() if not (r["kind"] == "read" and r["decision"] == f"{A}:1")]
        self.assertEqual(self.says(rows, a1="unproven", why="read: not recorded")["unread"], 0)
        self.says(rows, [json.dumps({"kind": "read", "decision": f"{A}:1"})], a1="unproven", why="another version")
        self.says(rows, [json.dumps({"v": 1, "kind": "read", "decision": f"{A}:1"})], a1="unproven", why="missing or unknown")
        self.says(day(), [json.dumps({"v": 1, "kind": "read", "decision": f"{A}:1"})], a1="unproven", why="recorded twice")

    def test_every_field_is_needed(self):
        """Each field of each line, and of each row in a list, taken away, emptied or of another kind: what it belongs to is
        unproven, and every other decision stays as it was."""
        touched = {"run": lambda r: r["run"], "clock": lambda r: r["run"], "decision": lambda r: f"{r['run']}:{r['n']}", "read": lambda r: r["decision"]}
        count = 0
        for i, row in enumerate(day()):
            hits = [d for d in ALL if row["kind"] not in touched or d.startswith(touched[row["kind"]](row))]
            places = [(k,) for k in row] + [("rows", j, k) for j, x in enumerate(row.get("rows", [])) for k in x]
            for path in places:
                for new in ("gone", None, [1], {"x": 1}, True, "", "more"):
                    if (path[-1], new) in (("measured", True), ("whole", True), ("ours", True)):
                        continue
                    rows = day()
                    spot = rows[i]
                    for k in path[:-1]:
                        spot = spot[k]
                    if new == "gone":
                        del spot[path[-1]]
                    elif new == "more":
                        spot["another field"] = 1
                    else:
                        spot[path[-1]] = new
                    got = self.ask(rows)["verdicts"]
                    named = path[-1] in ("kind", "run", "n") and row["kind"] == "decision"                    # that decision is not named any more
                    for d in ALL:
                        with self.subTest(kind=row["kind"], path=path, new=new, decision=d):
                            if d in hits and named and new != "more":
                                self.assertNotIn(d, got)
                            else:
                                self.assertEqual(got[d][0], "unproven" if d in hits else "proven", got[d])
                            count += 1
        self.assertGreater(count, 1500)

    def test_the_same_line_again_and_another_one_of_that_name(self):
        for r in day():
            with self.subTest(r["kind"]):
                again = json.dumps(dict(reversed(r.items())))                                           # the same fields in another order
                self.assertEqual(self.ask(day(), [again, again]), self.ask(day()))
        rows = day()
        self.says(rows, [json.dumps({**one(rows, "read", decision=f"{A}:1"), "filled": {"e": 0}})], a1="unproven", why="read: recorded twice")
        self.says(rows, [json.dumps({**one(rows, "position", edge="end"), "qty": 1})], **self.every, why="position: recorded twice")
        self.says(rows, [json.dumps({**one(rows, "orders"), "rows": []})], **self.every, why="orders: recorded twice")

    def test_a_field_given_twice(self):
        rows = [json.dumps(r) for r in day()]
        i = next(i for i, r in enumerate(rows) if '"told": 5' in r)
        self.assertEqual(closed(rows[:i] + [rows[i].replace('"told": 5', '"told": 0, "told": 5')] + rows[i + 1:])["verdicts"][f"{A}:1"][0], "unproven")
        i = next(i for i, r in enumerate(rows) if '"filled": {"e": 5}' in r)
        self.assertEqual(closed(rows[:i] + [rows[i].replace('{"e": 5}', '{"e": 0, "e": 5}')] + rows[i + 1:])["verdicts"][f"{A}:1"][0], "unproven")

    def test_a_listing_that_does_not_reach(self):
        for kind in ("fills", "orders", "events"):
            for kw in ({"began": at(-3599)}, {"ended": at(3599)}):
                rows = day()
                one(rows, kind).update(kw)
                self.says(rows, **self.every, why=f"{kind}: does not reach")
            rows = day()
            one(rows, kind).update(began=at(-3600), ended=at(3600))
            self.says(rows)
            one(rows, kind)["whole"] = False
            self.says(rows, **self.every, why=f"{kind}: not known to be whole")

    def test_a_listing_of_another_account_or_symbol(self):
        """The evidence keeps its own labels: the decision's are never put in their place."""
        for kind, kw in (("fills", {}), ("orders", {}), ("events", {}), ("position", {"edge": "start"}), ("position", {"edge": "end"})):
            for change in ({"account": "paper-2"}, {"symbol": "QQQ"}):
                rows = day()
                one(rows, kind, **kw).update(change)
                self.says(rows, **self.every, why=f"{kind}: not recorded")
        for kind, why in (("fills", "another symbol"), ("orders", "an order in another symbol")):
            rows = day()
            one(rows, kind)["rows"][0]["symbol"] = "QQQ"
            self.says(rows, **self.every, why=why)
        for change, why in (({"account": "paper-2"}, "another account"), ({"symbol": "QQQ"}, "another symbol"), ({"run": B}, "another process")):
            rows = day()
            one(rows, "read", decision=f"{A}:1").update(change)
            self.says(rows, a1="unproven", why=why)

    def test_a_decision_on_a_symbol_without_evidence(self):
        rows = day() + [line("decision", run=A, n=2, symbol="QQQ", account="paper-1", at=at(90), told=0),
                        line("read", decision=f"{A}:2", account="paper-1", run=A, symbol="QQQ", began=at(80), ended=at(81), filled={}, fallback=False)]
        self.assertEqual(self.says(rows)["verdicts"][f"{A}:2"], ("unproven", "position: not recorded"))
        rows += [line("position", account="paper-1", symbol="QQQ", edge=e, at=at(s), qty=0, source="made up") for e, s in (("start", -3600), ("end", 3600))]
        rows += [listed(k, [], symbol="QQQ") for k in ("fills", "orders", "events")]
        self.assertEqual(self.says(rows)["verdicts"][f"{A}:2"][0], "proven")

    def test_orders_and_events_that_are_not_ours(self):
        rows = day()
        one(rows, "orders")["rows"].append({"id": "y", "qty": 0, "symbol": "SPY", "ours": False})
        self.says(rows, **self.every, why="not ours")
        rows = day()
        one(rows, "orders")["rows"].append({"id": "x", "qty": -5, "symbol": "SPY", "ours": True})
        self.says(rows, **self.every, why="listed twice")
        rows = day()
        one(rows, "events")["rows"].append({"type": "split"})
        self.says(rows, **self.every, why="without an order")

    def test_the_clocks(self):
        rows = day()
        one(rows, "clock", run=A)["measured"] = False
        self.says(rows, a0="unproven", a1="unproven", why="not measured")
        for bad in (-.1, 86_401, 1e300):
            one(rows, "clock", run=A).update(measured=True, skew=bad)
            self.says(rows, a0="unproven", a1="unproven", why="cannot be")
        one(rows, "clock", run=A)["skew"] = 86_400                                                      # the largest that is taken; no decision of a day survives it
        self.says(rows, a0="unproven", a1="unproven", why="outside the scope")
        one(rows, "clock", run=A)["skew"] = 0
        self.says(rows)
        one(rows, "clock", run=A)["skew"] = 29                                                          # bought at 30, told at 0 and 60, read at 57
        self.says(rows)
        one(rows, "clock", run=A)["skew"] = 31
        self.says(rows, a0="unproven", why="between the answer")
        for kw in ({"began": at(-2.9)}, {"ended": at(-.1)}):
            rows = day()
            one(rows, "clock", run=A).update(kw)
            got = self.ask(rows)["verdicts"]
            self.assertEqual(got[f"{A}:0"], ("unproven", "clock: measured at another time"))
            self.assertEqual(got[f"{B}:0"][0], "proven")
        rows = day()
        one(rows, "clock", run=A).update(began=at(-3), ended=at(60))
        self.says(rows)

    def test_times_that_are_not_utc(self):
        for bad in ("2026-12-28T15:01:00", "2026-12-28T10:01:00-05:00", "2026-12-28", "15:01", 1798470060):
            rows = day()
            one(rows, "decision", run=A, n=1)["at"] = bad
            self.says(rows, a1="unproven", why="a time that is")
        rows = day()
        one(rows, "decision", run=A, n=1)["at"] = "2026-12-28T15:01:00+00:00"
        one(rows, "fills")["rows"][0]["ts"] = "2026-12-28T15:00:30.123456789Z"                          # as Alpaca writes them
        self.says(rows)

    def test_quantities_that_are_none(self):
        for bad in ("NaN", "Infinity", "-Infinity", "1e999", '"5"', "true", "9" * 400, "9" * 5000):
            with self.subTest(bad[:10]):
                rows = [json.dumps(r).replace('"told": 5', f'"told": {bad}') for r in day()]
                got = closed(rows)
                self.assertEqual(got["verdicts"].get(f"{A}:1", ("unproven",))[0], "unproven")
                self.assertEqual(got["counts"]["proven"], 2)

    def test_what_is_missing_is_counted(self):
        rows = [r for r in day() if not (r["kind"] == "decision" and r["run"] == A and r["n"] == 0)]
        got = self.ask(rows)
        self.assertEqual((got["counts"], got["skipped"], got["reads_without_decision"]), ({"proven": 2}, 1, 1))
        got = self.ask(day() + [line("decision", run=B, n=10**12)])                                       # damaged: a number far away
        self.assertEqual((got["counts"], got["skipped"]), ({"proven": 3, "unproven": 1}, 10**12 - 1))

    def kept(self, lines, *flaws, day=DAY, record=RECORD):
        """The verdicts stay for diagnosis; with a flaw nothing is certified."""
        got = review(lines, day, record)
        self.assertEqual(got["flaws"], list(flaws))
        self.assertEqual(got["certified"], [] if flaws else [d for d, (v, _) in got["verdicts"].items() if v == "proven"])
        return got

    def test_a_file_cut_off_after_a_whole_line(self):
        """Found by the reviewer: without its last decision and read the file showed no flaw, and the two before were certified."""
        rows = [json.dumps(r) for r in day()]
        self.assertEqual(self.kept(rows + [ending(rows)])["certified"], list(ALL))
        gone = [r for r in rows if not (f'"{B}:0"' in r or '"kind": "decision"' in r and B in r)]
        self.assertEqual(len(gone), len(rows) - 2)
        self.assertEqual(self.kept(gone, "close: not recorded")["counts"], {"proven": 2})
        self.assertEqual(self.kept(gone + [ending(rows)], "close: another lines", "close: another decisions", "close: another last")["counts"], {"proven": 2})
        whole = rows + [ending(rows)]
        for n in range(len(whole)):                                                                     # cut anywhere, or one line lost anywhere
            self.assertEqual(review(whole[:n], DAY, RECORD)["certified"], [], n)
            self.assertIn("close: not recorded", review(whole[:n], DAY, RECORD)["flaws"])
            self.assertEqual(review(whole[:n] + whole[n + 1:], DAY, RECORD)["certified"], [], n)
        self.kept(rows + [ending(rows)[:-1]], "lines unread: 1", "close: not recorded")

    def test_the_closing_line_is_one_and_the_last(self):
        rows = [json.dumps(r) for r in day()]
        end = ending(rows)
        self.kept(rows + [end, end], "close: recorded more than once")                                  # unlike the other lines, the same twice is a flaw too
        self.kept(rows + [end, ending(rows + [end])], "close: recorded more than once")
        self.kept(rows + [end, ending(rows, day="2026-12-29")], "close: recorded more than once")
        self.kept([end] + rows, "close: not the last line")
        self.kept(rows + [end, rows[0]], "close: not the last line")
        self.kept(rows + [end, "{"], "lines unread: 1", "close: not the last line")
        self.kept(["", rows[0], b"\n"] + rows[1:] + ["  \n", end, "", "\n"])                           # empty lines are none
        self.kept([(r + "\n").encode() for r in rows + [end]])

    def test_the_closing_line_says_what_is_there(self):
        rows = [json.dumps(r) for r in day()]
        n, last = len(rows), {A: 1, B: 0}
        self.kept(rows + [ending(rows, lines=n, decisions=3, last=last)])
        for field, bads in {"lines": (n - 1, n + 1, float(n), str(n), None, True), "decisions": (2, 4, 3.0, "3", None),
                            "last": ({A: 1}, {A: 1, B: None}, {A: 1, B: False}, {A: 1.0, B: 0}, {**last, "run-9": None}, {A: 0, B: 0}, [], None),
                            "day": ("2026-12-29", "20261228", None), "record": ("made-up-2", "", None), "v": (2, "1", 1.0, True, None)}.items():
            for bad in bads:
                with self.subTest(field=field, bad=bad):
                    self.kept(rows + [ending(rows, **{field: bad})], f"close: another {field}")
        for field in ("v", *FIELDS["close"]):
            end = json.loads(ending(rows))
            del end[field]
            self.kept(rows + [json.dumps(end)], "close: fields missing or unknown")
        self.kept(rows + [ending(rows, more=1)], "close: fields missing or unknown")
        self.kept(rows + [ending(rows).replace('"decisions": 3', '"decisions": 2, "decisions": 3')], "close: fields missing or unknown")
        self.kept(rows + [ending(rows).replace(f'"{A}": 1', f'"{A}": 0, "{A}": 1')], "close: another last")

    def test_the_caller_says_which_record(self):
        rows = [json.dumps(r) for r in day()]
        whole = rows + [ending(rows)]
        self.kept(whole, "close: another record", record="made-up-2")
        self.kept(whole, "decisions of another day: 3", "close: another day", day="2026-12-29")
        for day_, record in (("28.12.2026", RECORD), ("20261228", RECORD), ("2026-12-28", " "), ("2026-12-28", None)):
            with self.assertRaises(ValueError):
                review(whole, day_, record)

    def test_a_decision_of_another_day(self):
        """The day is New York's: 04:30 UTC of the 29th is still the evening of the 28th there, 05:00 is not."""
        for when, flaws in (("2026-12-29T04:59:59Z", ()), ("2026-12-29T05:00:00Z", ("decisions of another day: 1",)), ("2026-12-28T05:00:00Z", ()),
                            ("2026-12-28T04:59:59Z", ("decisions of another day: 1",)), ("0001-01-01T00:00:00Z", ("decisions of another day: 1",)), ("no time", ())):
            with self.subTest(when):
                rows = day()
                one(rows, "decision", run=B)["at"] = when
                rows = [json.dumps(r) for r in rows]
                self.assertEqual(self.kept(rows + [ending(rows)], *flaws)["verdicts"][f"{B}:0"][0], "unproven")

    def test_runs_that_decided_nothing_and_lines_that_are_there_twice(self):
        C = "run-1.3"
        rows = [json.dumps(r) for r in day() + [line("run", run=C, account="paper-1", began=at(1500))]]
        self.kept(rows + [ending(rows, last={A: 1, B: 0, C: None})])
        self.kept(rows + [ending(rows, last={A: 1, B: 0})], "close: another last")
        self.kept(rows + [ending(rows, last={A: 1, B: 0, C: 0})], "close: another last")
        lost = [r for r in rows if C not in r]
        self.kept(lost + [ending(lost, last={A: 1, B: 0, C: None})], "close: another last")              # the attempt itself is not in the file
        clock = [json.dumps({**one(day(), "clock", run=A), "run": C})]                                  # known by its clock alone
        self.kept(lost + clock + [ending(lost, lines=len(lost) + 1)], "close: another last")
        again = rows + [r for r in rows if '"kind": "decision"' in r]
        self.kept(again + [ending(again, lines=len(rows) + 3, decisions=3)])
        self.kept(again + [ending(again, lines=len(rows))], "close: another lines")
        self.kept(again + [ending(again, decisions=6)], "close: another decisions")

    def test_a_whole_file_is_not_enough_evidence(self):
        """What the file kept and what its source was worth are two questions: no flaw here, and still not proven."""
        for kind, field in (("fills", "whole"), ("orders", "whole"), ("events", "whole"), ("clock", "measured")):
            rows = day()
            for r in rows:
                if r["kind"] == kind:
                    r[field] = False
            rows = [json.dumps(r) for r in rows]
            got = self.kept(rows + [ending(rows)])
            self.assertEqual((got["counts"], got["certified"]), ({"unproven": 3}, []))

    def test_the_contract_is_the_one_of_the_text(self):
        for r in day():
            self.assertEqual(r.keys(), FIELDS[r["kind"]] | {"v", "kind"})
        self.assertEqual({r["kind"] for r in day()} | {"close"}, set(FIELDS))
        self.assertEqual(json.loads(ending([])).keys(), FIELDS["close"] | {"v", "kind"})
        rows = day()
        for v in (2, 0, "1", 1.0, True, None):
            one(rows, "read", decision=f"{A}:0")["v"] = v
            self.says(copy.deepcopy(rows), a0="unproven", why="another version")
        self.assertEqual(judge_one(Book([]), A, 0), ("unproven", "decision: not recorded"))


if __name__ == "__main__":
    unittest.main()
