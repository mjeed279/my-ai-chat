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


def day():
    """Two runners with a hand-over of 8 s, two closers with one of 30 s."""
    cut, flat = OPEN + timedelta(hours=4), CLOSE - timedelta(minutes=5)
    run = lambda w, i, e: {"workflow": w, "id": i, "title": "run", "conclusion": "success", "commit": "c" * 40, "events": e, "problem": None}  # noqa: E731
    return [run(S.RUNNER, 1, [*marks(OPEN + timedelta(seconds=7), cut), ev(cut, "handoff")]),
            run(S.RUNNER, 2, [*marks(cut + timedelta(seconds=8), flat), ev(flat + timedelta(seconds=2), "exposure", status="ok", no_stop_s=1.0), ev(flat + timedelta(seconds=7), "session_end")]),
            run(S.CLOSER, 3, [ev(OPEN + timedelta(seconds=6), "closer_watching"), *marks(OPEN + timedelta(minutes=5), cut, "closer_seen", 300), ev(cut, "closer_handoff", blind=False)]),
            run(S.CLOSER, 4, [ev(cut + timedelta(seconds=30), "closer_watching"), *marks(cut + timedelta(minutes=5), CLOSE - timedelta(minutes=1), "closer_seen", 300), ev(CLOSE - timedelta(seconds=9), "closer_done")])]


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
            "closer goes blind": lambda r: r[2]["events"].insert(5, ev(OPEN + h(minutes=22), "closer_blind", since=(OPEN + h(minutes=21)).isoformat())),
            "closer killed": lambda r: r[3].update(events=r[3]["events"][:-3]),
            "closer acted": lambda r: r[2]["events"].insert(3, ev(OPEN + h(minutes=12), "closer_acting", reason="bare")),
            "red job": lambda r: r[0].update(conclusion="failure"),
            "cancelled at work": lambda r: r[0].update(conclusion="cancelled"),
            "lost log": lambda r: r[2].update(problem="worked and left no log", events=None),
            "breach": lambda r: r[1]["events"].append(ev(CLOSE, "exposure", status="breach", no_stop_s=6.57)),
            "unknown exposure": lambda r: r[1]["events"].append(ev(CLOSE, "exposure", status="unknown", error="x")),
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

    def run_(self, i, w=S.RUNNER, title="run", status="completed", conclusion="success"):
        return {"w": w, "id": i, "display_title": title, "status": status, "conclusion": conclusion, "head_sha": "c"}

    def test_each_log_is_read_and_each_missing_one_is_named(self):
        runs = [self.run_(1), self.run_(2), self.run_(3, conclusion="cancelled"), self.run_(4), self.run_(5, title="broker-check"), self.run_(6, S.CLOSER)]
        logs = {"1": self.zip('{"t":"2026-12-28T14:30:00Z","kind":"alive"}\n'), "4": self.zip('{broken}\n{"kind":"x"}\n'), "6": self.zip("")}
        got = {r["id"]: r for r in S.collect("o/r", "t", DAY, self.serve(runs, logs, {"2": [{"steps": [1]}]}))}
        self.assertEqual(sorted(got), [1, 2, 4, 6])             # 3 never started, 5 is no session
        self.assertIsNone(got[1]["problem"])
        self.assertTrue(all(got[i]["problem"] for i in (2, 4, 6)))

    def test_a_running_job_or_a_short_list_stops_it(self):
        with self.assertRaises(RuntimeError):
            S.collect("o/r", "t", DAY, self.serve([self.run_(1, status="in_progress")], {}))
        with self.assertRaises(RuntimeError):
            S.collect("o/r", "t", DAY, lambda u, t: json.dumps({"total_count": 2, "workflow_runs": [self.run_(1)]}).encode())

    def test_a_kept_day_is_never_replaced(self):
        sent = []

        def answer(code, body):
            def f(q, timeout):
                sent.append(json.loads(q.data))
                raise urllib.error.HTTPError("u", code, "", {}, io.BytesIO(body))
            return mock.patch("urllib.request.urlopen", f)
        for code, body, want in ((422, b'"sha" wasn\'t supplied', "already kept, not replaced"), (422, b"other", "refused (422)"), (404, b"", "refused (404)")):
            with answer(code, body):
                self.assertEqual(S.keep("o/r", "t", DAY, {}), want)
        self.assertTrue(all("sha" not in x and x["branch"] == "paper-sessions" for x in sent))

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
