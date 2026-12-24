"""E4: the runner's heartbeat and the rule that says whether a session counts."""
import copy
import io
import json
import unittest
import urllib.error
import zipfile
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests.trading.test_paper import calls, make, utc
from trading import session as S

DAY, OPEN, CLOSE = "2026-12-28", datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc), datetime(2026, 12, 28, 21, tzinfo=timezone.utc)


def ev(t, kind, **k):
    return {"t": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": kind, **k}


def marks(a, b, kind="alive", step=20):
    out = []
    while a <= b:
        out.append(ev(a, kind))
        a += timedelta(seconds=step)
    return out


RECORD = ev(CLOSE - timedelta(minutes=4, seconds=58), "exposure", status="ok", no_stop_s=1.0, start=(OPEN + timedelta(hours=4, minutes=9)).isoformat(), end=(CLOSE - timedelta(minutes=5)).isoformat())
OLD = ev(CLOSE - timedelta(minutes=4, seconds=58), "exposure", status="breach", no_stop_s=6.57, start="2026-12-22T15:01:00+00:00", end="2026-12-22T16:00:00+00:00")     # reported again by every run


def day():
    """Two runners with a hand-over of 8 s, two closers with one of 30 s."""
    cut, flat = OPEN + timedelta(hours=4), CLOSE - timedelta(minutes=5)
    run = lambda w, i, e: {"workflow": w, "id": i, "title": "run", "conclusion": "success", "commit": "c" * 40, "events": e, "problem": None}  # noqa: E731
    return [run(S.RUNNER, 1, [*marks(OPEN + timedelta(seconds=7), cut), ev(cut, "handoff")]),
            run(S.RUNNER, 2, [*marks(cut + timedelta(seconds=8), flat), ev(cut + timedelta(minutes=9), "entry", order="p-e-1", filled_qty=5), OLD, RECORD, ev(flat + timedelta(seconds=7), "session_end", trades_today=1)]),
            run(S.CLOSER, 3, [ev(OPEN + timedelta(seconds=6), "closer_watching"), *marks(OPEN + timedelta(seconds=26), cut, "closer_seen"), ev(cut, "closer_handoff", blind=False)]),
            run(S.CLOSER, 4, [ev(cut + timedelta(seconds=30), "closer_watching"), *marks(cut + timedelta(seconds=50), CLOSE - timedelta(seconds=20), "closer_seen"), ev(CLOSE - timedelta(seconds=9), "closer_done")])]


class Verdict(unittest.TestCase):
    def test_an_orderly_day_counts(self):
        self.assertEqual(S.judge(DAY, (OPEN, CLOSE), day())["reasons"], [])
        self.assertIs(S.judge(DAY, (OPEN, CLOSE), day())["eligible"], True)

    def test_every_flaw_alone_is_enough(self):
        def drop(i, a, b):
            return lambda r: r[i].update(events=[e for e in r[i]["events"] if not a <= S.at(e["t"]) - OPEN <= b])
        h = lambda **k: timedelta(**k)  # noqa: E731
        cases = {
            "runner hangs for 80 s": drop(0, h(hours=1), h(hours=1, seconds=60)),
            "runner starts late": drop(0, h(seconds=0), h(minutes=2)),
            "second runner missing": lambda r: r.pop(1),
            "no end of session": lambda r: r[1].update(events=[e for e in r[1]["events"] if e["kind"] != "session_end"]),
            "no closer": lambda r: (r.pop(), r.pop()),
            "closer goes blind": lambda r: r[2]["events"].insert(5, ev(OPEN + h(minutes=2), "closer_blind", since=(OPEN + h(minutes=1)).isoformat())),
            "closer killed": lambda r: r[3].update(events=r[3]["events"][:-3]),
            "closer acted": lambda r: r[2]["events"].insert(3, ev(OPEN + h(minutes=12), "closer_acting", reason="bare")),
            "red job": lambda r: r[0].update(conclusion="failure"),
            "cancelled at work": lambda r: r[0].update(conclusion="cancelled"),
            "lost log": lambda r: r[2].update(problem="worked and left no log", events=None),
            "breach": lambda r: r[1]["events"].append(ev(CLOSE, "exposure", status="breach", no_stop_s=6.57, start=OPEN.isoformat(), end=CLOSE.isoformat())),
            "unknown exposure": lambda r: r[1]["events"].append(ev(CLOSE, "exposure", status="unknown", error="x")),
            "R1 no exposure record for the trade": lambda r: r[1]["events"].remove(RECORD),
            "R1 the broker counts one more": lambda r: r[1]["events"][-1].update(trades_today=2),
            "R1 the logs name one more": lambda r: r[0]["events"].insert(9, ev(OPEN + h(minutes=3), "entry", order="p-e-0", filled_qty=1)),
            "R1 the number of trades is unknown": lambda r: r[1]["events"][-1].update(trades_today=None),
            "R1 a position still open": lambda r: r[1]["events"].append({**RECORD, "still_open": True}),
            "R1 only the old record": lambda r: (r[1]["events"].remove(RECORD), r[1]["events"].append({**OLD, "status": "ok"})),
            "R2 closer frozen ten minutes": drop(2, h(hours=1), h(hours=1, minutes=10)),
            "R2 closer frozen 80 s": drop(2, h(hours=1), h(hours=1, seconds=60)),
            "R2 frozen, then blind": lambda r: (drop(2, h(hours=1), h(hours=1, minutes=10))(r), r[2]["events"].insert(182, ev(OPEN + h(hours=1, minutes=10, seconds=10), "closer_blind"))),
            "emergency stop": lambda r: r.append({**r[0], "id": 9, "title": "flatten", "events": []}),
        }
        for name, change in cases.items():
            with self.subTest(name):
                r = copy.deepcopy(day())
                change(r)
                v = S.judge(DAY, (OPEN, CLOSE), r)
                self.assertIs(v["eligible"], False)
                self.assertTrue(v["reasons"])
        self.assertIs(S.judge(DAY, (OPEN, CLOSE), [])["eligible"], False)
        self.assertEqual({k: S.judge(DAY, None, [])[k] for k in ("eligible", "no_session")}, {"eligible": False, "no_session": True})

    def test_two_versions_in_one_session_do_not_count_and_one_that_only_waited_does_not_matter(self):
        rows = day()
        late = {**rows[0], "id": 9, "commit": "d" * 40, "events": [ev(CLOSE + timedelta(minutes=2), "alive"), ev(CLOSE + timedelta(minutes=2), "session_end", trades_today=1)]}
        self.assertTrue(S.judge(DAY, (OPEN, CLOSE), [*rows, late])["eligible"])
        rows[1]["commit"] = "d" * 40
        r = S.judge(DAY, (OPEN, CLOSE), rows)
        self.assertEqual((r["eligible"], r["reasons"]), (False, ["2 versions of the code ran in one session"]))
        self.assertTrue(S.judge(DAY, (OPEN, CLOSE), [{**x, "code": "same"} for x in rows])["eligible"])      # only the website changed

    def test_the_version_is_the_bots_own_files(self):
        def tree(*rows):
            return lambda u, t: json.dumps({"tree": [{"path": p, "sha": s, "type": "blob"} for p, s in rows]}).encode()
        bot = [("trading/paper.py", "1"), (".github/workflows/paper-trading.yml", "2")]
        a = S.code_of("o/r", "t", "c", tree(*bot, ("app.js", "3")))
        self.assertEqual(a, S.code_of("o/r", "t", "c", tree(*bot, ("app.js", "4"))))
        self.assertNotEqual(a, S.code_of("o/r", "t", "c", tree(("trading/paper.py", "9"), bot[1])))
        self.assertEqual(a, S.code_of("o/r", "t", "c", tree(*bot, ("trading/research.py", "5"))))         # research is not the bot
        mine = S.bot_files()
        self.assertTrue({f"trading/{x}" for x in ("paper.py", "closer.py", "exposure.py", "risk.py", "strategies/noise.py", "strategy.py", "models.py", "run_journal.py", "live_guard.py", "paper.json")} <= mine, mine)
        self.assertFalse({"trading/ml.py", "trading/research.py", "trading/shadow.py"} & mine)
        for bad in (tree(("app.js", "3")), lambda u, t: b'{"truncated": true, "tree": []}'):
            with self.assertRaises(RuntimeError):
                S.code_of("o/r", "t", "c", bad)

    def test_every_reason_of_a_verdict_is_a_sentence_that_may_be_published(self):
        """All the flaws of the test below, judged again: none is "not shown"."""
        real, seen = S.judge, []
        with mock.patch.object(S, "judge", lambda *a: (seen.append(real(*a)), seen[-1])[1]):
            res = unittest.TestResult()
            for c in (Verdict("test_every_flaw_alone_is_enough"), Verdict("test_sixty_seconds_is_the_limit"), *unittest.defaultTestLoader.loadTestsFromTestCase(Collect)):
                c.run(res)
        self.assertTrue(res.wasSuccessful(), res.errors + res.failures)
        self.assertGreater(len(seen), 15)
        for v in seen:
            self.assertEqual(S.public.verdict(v)["reasons"], v["reasons"])

    def test_sixty_seconds_is_the_limit(self):
        log = lambda s: [[ev(OPEN, "alive"), ev(OPEN + timedelta(seconds=s), "alive")]]  # noqa: E731
        self.assertEqual(S.silences(log(60), OPEN, OPEN + timedelta(seconds=60)), [])
        self.assertEqual(S.silences(log(61), OPEN, OPEN + timedelta(seconds=61))[0]["seconds"], 61)


class Beat(unittest.TestCase):
    def test_a_whole_session_leaves_no_silence_and_the_same_orders(self):
        """The 40 s wait for a bar that never comes, the entry and the exit are all inside."""
        for late in (0, 35):
            r, b, _, _ = make(utc(9, 30, 5), avail_delay=late)
            r.run(max_minutes=400)
            self.assertEqual(S.silences([r.events], utc(9, 30), utc(15, 55)), [])
            t = [S.at(e["t"]) for e in r.events if e["kind"] == "alive"]
            self.assertLessEqual(max(y - x for x, y in zip(t, t[1:])), timedelta(seconds=30))      # room for a slow answer
            self.assertEqual((len(calls(b, "entry")), r.failed), (1, False))

    def test_a_hang_shows(self):
        r, b, c, _ = make(utc(9, 30, 5))
        c.extra[utc(11, 0)] = 90
        r.run(max_minutes=400)
        (g,) = S.silences([r.events], utc(9, 30), utc(15, 55))
        self.assertGreaterEqual(g["seconds"], 90)


class Collect(unittest.TestCase):
    def serve(self, runs, logs, jobs=None):
        def get(url, token):
            if "/workflows/" in url:
                rows = [r for r in runs if r["w"] in url]
                return json.dumps({"total_count": len(rows), "workflow_runs": rows}).encode()
            if url.endswith("/zip"):
                return logs[url.split("/")[-2]]
            i = url.split("/")[-2]
            if url.endswith("/jobs"):
                return json.dumps({"jobs": (jobs or {}).get(i, [])}).encode()
            return json.dumps({"artifacts": [{"id": int(i), "name": f"{p}-{i}", "expired": False} for p in ("paper-log", "closer-log") if i in logs]}).encode()
        return get

    def zip(self, text):
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("x.jsonl", text)
        return f.getvalue()

    def run_(self, i, w=S.RUNNER, title="run", status="completed", conclusion="success", **k):
        return {"w": w, "id": i, "display_title": title, "status": status, "conclusion": conclusion, "head_sha": "c", "head_branch": "main", "run_attempt": 1,
                "created_at": "2026-12-28T13:07:00Z", "updated_at": "2026-12-28T19:00:00Z", **k}

    def get(self, runs, logs=None, jobs=None):
        return {r["id"]: r for r in S.collect("o/r", "t", DAY, (OPEN, CLOSE), self.serve(runs, logs or {}, jobs))}

    def test_each_log_is_read_and_each_missing_one_is_named(self):
        ok = self.zip('{"t":"2026-12-28T14:30:00Z","kind":"alive"}\n')
        runs = [self.run_(1), self.run_(2), self.run_(3, conclusion="cancelled"), self.run_(4), self.run_(5, title="a new title"), self.run_(6, S.CLOSER)]
        logs = {"1": ok, "4": self.zip('{broken}\n{"kind":"x"}\n'), "6": self.zip("")}
        got = self.get(runs, logs, {"2": [{"steps": [1]}], "5": [{"steps": [1]}]})
        self.assertEqual(sorted(got), [1, 2, 4, 5, 6])          # only 3 never started; no title is left out
        self.assertIsNone(got[1]["problem"])
        self.assertTrue(all(got[i]["problem"] for i in (2, 4, 5, 6)))

    def test_r3_a_second_attempt_or_another_branch_is_named(self):
        """A run of two weeks ago started again today keeps its first date."""
        ok = self.zip('{"t":"2026-12-28T14:30:00Z","kind":"alive"}\n')
        runs = [self.run_(1, run_attempt=2, created_at="2026-12-14T13:07:00Z"), self.run_(2, head_branch="claude/x"), self.run_(3, run_attempt=None)]
        got = self.get(runs, {str(i): ok for i in (1, 2, 3)})
        self.assertTrue(all(got[i]["problem"] for i in (1, 2, 3)))
        asked = []
        S.collect("o/r", "t", DAY, (OPEN, CLOSE), lambda u, t: (asked.append(u), b'{"total_count": 0, "workflow_runs": []}')[1])
        self.assertTrue(all("created=2026-11-27..2026-12-28" in u for u in asked) and len(asked) == 2)
        for r in got.values():
            self.assertIs(S.judge(DAY, (OPEN, CLOSE), [*day(), r])["eligible"], False)

    def test_runs_that_did_not_touch_the_session_are_left_out(self):
        self.assertEqual(self.get([self.run_(1, updated_at="2026-12-28T14:29:59Z"), self.run_(2, created_at="2026-12-28T22:00:01Z", updated_at="2026-12-28T22:01:00Z")]), {})

    def test_a_running_job_or_a_short_list_stops_it(self):
        with self.assertRaises(RuntimeError):
            self.get([self.run_(1, status="in_progress", updated_at="2026-12-27T00:00:00Z")])
        with self.assertRaises(RuntimeError):
            S.collect("o/r", "t", DAY, (OPEN, CLOSE), lambda u, t: json.dumps({"total_count": 2, "workflow_runs": [self.run_(1)]}).encode())

    def test_a_kept_day_is_never_replaced(self):
        sent = []

        def answer(code, body):
            def f(q, timeout):
                sent.append(json.loads(q.data))
                raise urllib.error.HTTPError("u", code, "", {}, io.BytesIO(body))
            return mock.patch("urllib.request.urlopen", f)
        for code, body, want in ((422, b'"sha" wasn\'t supplied', "already kept, not replaced"), (422, b"other", "refused (422)"), (404, b"", "refused (404)")):
            with answer(code, body):
                self.assertEqual(S.keep("o/r", "t", DAY, {"verdict": {}}), want)
        self.assertTrue(all("sha" not in x and x["branch"] == "paper-sessions" for x in sent))

    def test_a_job_that_starts_after_midnight_loses_no_day(self):
        b = mock.Mock()
        b._call.return_value = [{"date": d, "open": "09:30", "close": c} for d, c in (("2026-12-22", "16:00"), ("2026-12-23", "16:00"), ("2026-12-24", "13:00"), ("2026-12-28", "16:00"))]
        at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=timezone.utc)  # noqa: E731
        self.assertEqual(S.waiting(b, at(25, 6, 0), {"2026-12-23"}), ["2026-12-24"])          # 01:00 in New York, the day after
        self.assertEqual(S.waiting(b, at(28, 21, 6), {"2026-12-23"}), ["2026-12-24", "2026-12-28"])
        self.assertEqual(S.waiting(b, at(28, 21, 4), {"2026-12-23", "2026-12-24"}), [])       # not over yet

    def test_one_day_that_cannot_be_judged_does_not_hold_up_the_next(self):
        kept, days = [], ["2026-12-24", "2026-12-28"]

        def collect(repo, token, day, h):
            if day == days[0]:
                raise RuntimeError("still in_progress")
            return []
        with mock.patch.object(S, "waiting", lambda *a: days), mock.patch.object(S, "kept", lambda *a: {}), mock.patch.object(S, "hours", lambda b, d: (OPEN - timedelta(days=9), CLOSE - timedelta(days=9))), \
                mock.patch.object(S, "collect", collect), mock.patch.object(S, "keep", lambda r, t, d, x: (kept.append(d), "kept")[1]), mock.patch("builtins.print"), \
                mock.patch.dict("os.environ", {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "ALPACA_PAPER_KEY_ID": "PK-test", "ALPACA_PAPER_SECRET": "s"}):
            self.assertEqual(S.main(["--keep"]), 1)
        self.assertEqual(kept, ["2026-12-28"])

    def test_kept_days_are_read_back(self):
        import base64
        blob = base64.b64encode(b'{"verdict": 1}').decode()

        def get(url, token):
            if "/git/blobs/" in url:
                return json.dumps({"content": blob}).encode()
            return json.dumps([{"name": "2026-12-24.json", "sha": "s"}] if "/sessions?" in url else [{"name": "sessions"}, {"name": "README.md"}]).encode()
        self.assertEqual(S.kept("o/r", "t", "sessions", get), {"2026-12-24": {"verdict": 1}})
        self.assertEqual(S.kept("o/r", "t", "matching", get), {})
        with self.assertRaises(RuntimeError):
            S.kept("o/r", "t", "sessions", lambda u, t: json.dumps([{"name": "sessions"}] if u.endswith("contents?ref=paper-sessions") else [{"name": "x", "sha": "s"}] * 1000).encode())

    def test_the_calendar_gives_the_early_close(self):
        b = mock.Mock()
        b._call.return_value = [{"date": "2026-12-24", "open": "09:30", "close": "13:00"}]
        self.assertEqual([t.hour for t in S.hours(b, "2026-12-24")], [14, 18])
        b._call.return_value = []
        self.assertIsNone(S.hours(b, "2026-12-25"))
        b._call.return_value = [{"date": "2026-12-28", "open": "09:30", "close": "16:00"}]
        with self.assertRaises(RuntimeError):
            S.hours(b, "2026-12-25")


if __name__ == "__main__":
    unittest.main()
