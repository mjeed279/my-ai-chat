"""The journal of earlier runs: what must be true of a log before anybody relies on it. (The older tests
are in test_bundle.EarlierRuns and test_reviewer.Recovery.)"""
import io
import json
import unittest
import zipfile
from datetime import date

from tests.trading.test_paper import make, utc
from trading import run_journal as J

DAY, CID = date(2026, 12, 23), "t-e-202612231000L"


def line(kind, s=0, **k):
    return json.dumps({"t": f"2026-12-23T15:00:{s:02d}Z", "kind": kind, **k}) + "\n"


SENT = line("entry_sending", order=CID)
READ = line("journal_read", 5)


class GitHub:
    """``runs``: {id: [log text, ...]}, the oldest first. Every one of them worked."""

    def __init__(self, runs, total=None, jobs=None, **more):
        self.runs, self.total, self.jobs, self.more = runs, total, jobs or [{"runner_id": 1, "steps": [{"name": "Run the paper session", "conclusion": "success"}]}], more

    def __call__(self, url, token):
        if "/workflows/" in url:
            rows = [{"id": i, "status": "completed", "display_title": "run", "created_at": f"2026-12-23T{i:02d}:00:00Z", "run_attempt": self.more.get("attempts", {}).get(i, 1)} for i in sorted(self.runs, reverse=True)]
            return json.dumps({"total_count": len(rows) if self.total is None else self.total, "workflow_runs": rows}).encode()
        if url.endswith("/zip"):
            i, n = divmod(int(url.split("/")[-2]), 100)
            text, f = self.runs[i][n], io.BytesIO()
            if isinstance(text, bytes) and text.startswith(b"not"):
                return text
            with zipfile.ZipFile(f, "w") as z:
                z.writestr("paper-log.jsonl", text)
            return f.getvalue()
        i = int(url.split("/runs/")[1].split("/")[0])
        if "/jobs" in url:
            return json.dumps({"total_count": len(self.jobs) + self.more.get("jobs_hidden", 0), "jobs": self.jobs}).encode()
        rows = [{"id": i * 100 + n, "name": f"paper-log-{i}", "expired": False, "created_at": f"2026-12-23T{i:02d}:0{n}:00Z"} for n in range(len(self.runs[i]))]
        return json.dumps({"total_count": len(rows) + self.more.get("logs_hidden", 0), "artifacts": rows}).encode()

    def read(self):
        return J.unresolved("o/r", "t", "99", DAY, get=self)


class Marker(unittest.TestCase):
    """213: ``journal_read`` alone ended the search."""

    def test_a_whole_and_consistent_log_ends_the_search(self):
        for text in (READ, READ + line("entry", 9, order=CID), line("order_carried", 1, order=CID) + READ, line("journal_read", 5, carried=0, confirmed=0),
                     line("order_confirmed", 1, order=CID) + line("journal_read", 5, carried=0, confirmed=1), READ + line("alive", 3)):       # two seconds back: the clock was corrected
            self.assertEqual(GitHub({1: ["damaged {\n{}\n"], 2: [text]}).read(), {CID} if "carried\", \"order" in text else set())

    def test_the_marker_in_a_log_that_is_cut_or_contradicts_itself_does_not(self):
        cut = READ + '{"t": "2026-12-23T15:00:09Z", "kind": "entry_sen'
        bad = {"cut": cut, "twice": READ + READ, "carried after it": READ + line("order_carried", 6, order="t-e-202612231030L"), "time runs back": line("alive", 40) + READ,
               "a line without its time": READ + '{"kind": "alive"}\n', "says it carried one": line("journal_read", 5, carried=1), "says it confirmed two": line("order_confirmed", 1, order=CID) + line("journal_read", 5, confirmed=2),
               "not a number": line("journal_read", 5, carried=True)}
        for name, text in bad.items():
            with self.subTest(name):
                self.assertIn(CID, GitHub({1: [SENT], 2: [text]}).read())                          # found behind it
                self.assertEqual(GitHub({1: [READ], 2: [text]}).read() - {"t-e-202612231030L"}, set())       # an older whole one is enough
                with self.assertRaises(J.Broken):
                    GitHub({1: ["damaged {\n{}\n"], 2: [text]}).read()

    def test_the_real_runner_writes_logs_that_count(self):
        r, *_ = make(utc(9, 40))
        r.earlier_fn, r.earlier_read = (lambda day: set()), False
        r.run(max_minutes=200)
        text = "\n".join(json.dumps(e, default=str) for e in r.events) + "\n"
        self.assertTrue(J.accounts(text, J.events(text)))


class Lines(unittest.TestCase):
    """209: a line had to be an object and nothing else."""

    def test_a_line_that_lacks_what_it_is_about_is_damage(self):
        good = line("alive")
        for bad in ('{"t": "2026-12-23T15:00:00Z"}', '{"kind": ""}', '{"kind": 3}', '{"kind": "entry_sending"}', '{"kind": "order_confirmed", "order": null}', '{"kind": "entry", "order": ["a"]}',
                    '{"kind": "entries_blocked", "reason": "order_unknown"}', '{"kind": "alive", "t": "yesterday"}', '{"kind": "alive", "t": 5}', '{"kind": "alive", "t": "2026-12-23T15:00:00"}',
                    '{"kind": "entry_error", "order": "a", "unknown": "no"}', '{"kind": "alive", "kind": "journal_read"}', "[" * 99999):
            with self.subTest(bad[:60]):
                with self.assertRaises(ValueError):
                    J.events(bad + "\n" + good)
                with self.assertRaises(J.Broken):
                    GitHub({1: [bad + "\n" + good]}).read()
        self.assertEqual(len(J.events('{"kind": "entries_blocked", "reason": "stale"}\n' + good)), 2)

    def test_bytes_that_are_not_text_and_a_broken_archive_are_damage_that_a_resume_can_read_past(self):
        for log in (b'{"kind": "ali\xffve"}\n' + READ.encode(), b"not a zip"):
            with self.assertRaises(J.Broken) as e:
                GitHub({1: [SENT], 2: [log]}).read()
            self.assertEqual(e.exception.known, {CID})


class Lists(unittest.TestCase):
    """212: the lists of GitHub were believed however short they were."""

    def test_a_short_list_is_an_error(self):
        self.assertEqual(GitHub({1: [SENT]}).read(), {CID})
        waited = [{"runner_id": 0, "steps": []}]
        self.assertEqual(GitHub({1: []}, jobs=waited).read(), set())
        for g in (GitHub({1: [SENT]}, total=2), GitHub({1: [SENT]}, logs_hidden=1), GitHub({1: []}, jobs=waited, jobs_hidden=1), GitHub({1: [SENT]}, total="1")):
            with self.assertRaises(RuntimeError):
                g.read()
        self.assertEqual(GitHub({1: [READ]}, total=700).read(), set())            # it ended before the end of the list

    def test_every_attempt_of_a_run_is_read(self):
        """Only the first of two logs with the same name was looked at."""
        both = GitHub({2: [SENT, line("alive", 9)]}, attempts={2: 2})
        self.assertEqual(both.read(), {CID})
        self.assertEqual(GitHub({2: [SENT, line("order_resolved", 9, order=CID, outcome="found")]}, attempts={2: 2}).read(), set())      # in their order
        self.assertEqual(GitHub({1: [SENT], 2: [READ, READ]}, attempts={2: 2}).read(), {CID})
        ran = lambda n: {"run_attempt": n, "runner_id": 1, "steps": [{"name": "Run the paper session", "conclusion": "success"}]}
        idle = {"run_attempt": 2, "runner_id": 0, "steps": []}
        with self.assertRaises(J.Broken):
            GitHub({1: [READ], 2: [READ]}, attempts={2: 2}, jobs=[ran(1), ran(2)]).read()      # the log of the first attempt is hidden
        with self.assertRaises(J.Broken):
            GitHub({1: [READ], 2: []}, attempts={2: 2}, jobs=[ran(1), idle]).read()            # it worked, the second attempt only waited
        self.assertEqual(GitHub({1: [READ], 2: [READ]}, attempts={2: 2}, jobs=[{**idle, "run_attempt": 1}, ran(2)]).read(), set())

    def test_a_run_that_was_started_again_trusts_nothing(self):
        with self.assertRaises(J.Broken):
            J.unresolved("o/r", "t", "9", DAY, GitHub({1: [READ]}), attempt=2)


if __name__ == "__main__":
    unittest.main()
