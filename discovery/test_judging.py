"""The judging path on invented files, from the gate to the learner: what is missing stops it before learning, and nothing tells a result.
Slow (a minute or two).    python -m unittest discovery.test_judging"""
import contextlib
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error

import numpy as np

from discovery import gate, learn3, once
from discovery.calendar_nyse import sessions
from discovery.honest import Incomplete, Ledger, raw_prices
from discovery.signals import Panel

JUDGE = json.load(open(os.path.join(os.path.dirname(__file__), "judge.json")))
SAYS = re.compile(r"correl|sharpe|\bnet\b|bps|drawdown|\"t\"|importance|profit|gain|return", re.I)


def invent(folder, last="2021-03-31", names=1100, drop=None):
    """Prices without any rule in them, for the exchange's sessions; ``drop``: a day left out of every file."""
    r = np.random.default_rng(0)
    days = np.array(sessions("2019-06-03", last))
    T = len(days)
    night, day = r.normal(0, .008, (T, names)), r.normal(0, .012, (T, names))
    c = np.exp(np.cumsum(night + day, 0) + 3.5).astype(np.float32)
    o = (c / np.exp(day)).astype(np.float32)
    v = np.exp(r.normal(17, 1.5, (1, names)) + r.normal(0, .3, (T, names))).astype(np.float32)
    n = np.array(["SPY"] + [f"S{i}" for i in range(1, names)])
    keep = days != drop
    base = {"days": days[keep], "names": n}
    cut = lambda **k: {a: np.asarray(b, np.float32)[keep] for a, b in k.items()}                              # noqa: E731
    early = np.vstack([c[:1], c[:-1]]) * np.exp(.8 * night)
    np.savez(os.path.join(folder, "panel.npz"), **base, etf=n == "SPY", active=np.ones(names, bool), **cut(o=o, h=np.maximum(o, c) * 1.003, l=np.minimum(o, c) * .997, c=c, v=v, n=v / 5000, w=(o + c) / 2, raw=c))
    np.savez(os.path.join(folder, "auctions.npz"), **base, **cut(ao=o, ac=c, vo=v / 50, vc=v / 20))
    np.savez(os.path.join(folder, "pre.npz"), **base, **cut(p912=early, p927=early, w912=early, first=early, v912=v / 1000, v927=v / 1000))
    np.savez(os.path.join(folder, "late.npz"), **base, **cut(price=c, dollars=v / 100))
    return days


class Judging(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.d = self.dir.name

    def tearDown(self):
        self.dir.cleanup()

    def files(self):
        return [x for k in ("panel", "auctions", "pre", "late") for x in ("--" + k, os.path.join(self.d, k + ".npz"))]

    def path(self):
        """As the workflow does it: the learner starts only if the gate came back."""
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out):
            try:
                gate.main(self.files() + ["--first", "2020-10-01", "--last", "2021-03-12", "--settle", "2021-03-26"])
                self.learned = True
                learn3.main(self.files() + ["--jobs", "day:3:1", "--part", "0/1", "--alone", "1", "--pit", "2", "--refit", "6", "--first", "1", "--iterations", "3", "--last", "2021-03-12", "--silent", "1", "--out", os.path.join(self.d, "out")])
            except Incomplete as e:
                code = e.code
        return code, out.getvalue()

    learned = False

    def test_whole_files_open_the_gate_and_the_learner_tells_nothing(self):
        invent(self.d)
        code, out = self.path()
        self.assertEqual((code, self.learned), (0, True))
        self.assertIn('"gate": "OPEN"', out)
        self.assertIsNone(SAYS.search(out), out)
        self.assertEqual(os.listdir(os.path.join(self.d, "out")), ["pred-day-3-1.npz"])                   # no table of results beside it

    def test_a_missing_day_stops_before_learning(self):
        invent(self.d, drop="2020-12-10")
        code, out = self.path()
        self.assertEqual((code, self.learned), (3, False))
        self.assertIn("2020-12-10: not in the panel", out)
        self.assertIsNone(SAYS.search(out), out)
        self.assertFalse(os.path.exists(os.path.join(self.d, "out")))

    def test_a_thin_day_stops_before_learning(self):
        for file, key, day, share in (("auctions", "ao", "2020-12-10", .48), ("auctions", "ac", "2020-12-10", .4), ("pre", "p912", "2020-12-10", .95), ("late", "price", "2020-12-10", .1), ("auctions", "ao", "2021-03-22", .5)):
            with self.subTest(file=file, key=key, day=day):
                days = invent(self.d)
                path = os.path.join(self.d, file + ".npz")
                z = dict(np.load(path))
                z[key][list(days).index(day), :int(share * 1100)] = np.nan
                np.savez(path, **z)
                self.learned = False
                code, out = self.path()
                self.assertEqual((code, self.learned), (3, False))
                self.assertIsNone(SAYS.search(out), out)

    def test_raw_prices_missing_under_whole_auctions(self):
        """The auctions are all there, but the ledger could not turn them into money: found by the reviewer in v7."""
        for day in ("2020-12-10", "2021-03-22"):                                                      # a judged day, a day to settle in
            for bad in (np.nan, 0.0):
                with self.subTest(day=day, bad=bad):
                    days = invent(self.d)
                    path = os.path.join(self.d, "panel.npz")
                    z = dict(np.load(path))
                    z["raw"][list(days).index(day)] = bad
                    np.savez(path, **z)
                    self.learned = False
                    code, out = self.path()
                    self.assertEqual((code, self.learned), (3, False))
                    self.assertIn(f"{day}: ", out)

    def test_no_table_can_be_emptied_unseen(self):
        """Every table of every file that the model or the ledger reads, emptied (or zero) for one judged day: the gate must not open."""
        days = invent(self.d)
        read = {"panel": ("o", "h", "l", "c", "v", "n", "w", "raw"), "auctions": ("ao", "ac", "vo", "vc"), "pre": ("p912", "v912", "w912", "first"), "late": ("price", "dollars")}
        for file, keys in read.items():
            path = os.path.join(self.d, file + ".npz")
            whole = dict(np.load(path))
            self.assertEqual({k for k in whole if whole[k].ndim == 2} - set(keys), {"p927", "v927"} if file == "pre" else set())
            for key in keys:
                for bad in (np.nan, 0.0):
                    with self.subTest(file=file, key=key, bad=bad):
                        x = whole[key].copy()
                        x[list(days).index("2020-12-10")] = bad
                        np.savez(path, **(whole | {key: x}))
                        self.learned = False
                        code, out = self.path()
                        self.assertEqual((code, self.learned), (3, False))
                        self.assertIsNone(SAYS.search(out), out)
            np.savez(path, **whole)

    def test_the_judged_years_are_looked_at_once(self):
        step = lambda c, s="completed": {"jobs": [{"steps": [{"name": "Gate", "conclusion": "success", "status": "completed"}, {"name": "Verdict", "conclusion": c, "status": s}]}]}     # noqa: E731

        def hub(*runs):
            def ask(path, raw=False):
                if path.startswith("actions/workflows/"):
                    return {"total_count": len(runs) + 1, "workflow_runs": [{"id": 99, "head_sha": "now", "run_attempt": 1}] + [{"id": i, "head_sha": str(i), "run_attempt": len(r[1])} for i, r in enumerate(runs)]}
                if path.startswith("contents/"):
                    if runs[int(path.split("=")[1])][0] is None:
                        raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
                    return {"plan": runs[int(path.split("=")[1])][0]}
                i, k = int(path.split("/")[2]), int(path.split("/")[4])
                return runs[i][1][k - 1]
            return ask
        self.assertIsNone(once.used("99", "1", hub()))
        self.assertIsNone(once.used("99", "1", hub(("rehearse", [step("success")]), ("judge", [step("skipped")]))))      # stopped at the gate
        for c, s in (("success", "completed"), ("failure", "completed"), (None, "in_progress"), ("cancelled", "completed")):
            self.assertIn("run 1,", once.used("99", "1", hub(("rehearse", [step("success")]), ("judge", [step(c, s)]))))
        self.assertIsNone(once.used("99", "1", hub((None, [step("skipped")]))))                          # the run of a push that took the plan away
        self.assertIn("run 0", once.used("99", "1", hub((None, [step("success")]))))
        self.assertIn("attempt 1", once.used("99", "1", hub(("judge", [step("success"), step("skipped")]))))
        self.assertIn("attempt 2", once.used("99", "2", hub()))
        with self.assertRaises(RuntimeError):
            once.used("99", "1", lambda path, raw=False: {"total_count": 5, "workflow_runs": []})

    def test_the_gate_and_the_ledger_see_the_same(self):
        days = invent(self.d)
        f = {k: dict(np.load(os.path.join(self.d, k + ".npz"))) for k in ("panel", "auctions", "pre", "late")}
        r = np.random.default_rng(1)
        for k, n in (("panel", "raw"), ("panel", "c"), ("auctions", "ao"), ("auctions", "ac"), ("pre", "p912")):
            f[k][n][r.random(f[k][n].shape) < .02] = np.nan
            f[k][n][r.random(f[k][n].shape) < .01] = 0
        np.savez(os.path.join(self.d, "panel.npz"), **f["panel"])
        p = Panel(os.path.join(self.d, "panel.npz"))
        with np.errstate(all="ignore"):
            led, seen = Ledger(p, None, f["auctions"], f["pre"]), raw_prices(p, f["auctions"], f["pre"], f["late"])
        self.assertEqual(set(seen) - set(led.prices), {"prices at 15:33", "evening bar"})                   # what only the model reads
        for k in led.prices:
            if k != "prices by 09:12":                                                                  # the gate also asks for the morning's volume
                self.assertTrue(np.array_equal(led.prices[k], seen[k], equal_nan=True), k)
            self.assertFalse((led.prices[k] <= 0).any())
            self.assertFalse((np.isfinite(seen[k]) & ~np.isfinite(led.prices[k])).any())

    def test_nothing_leaves_the_machine_before_the_verdict(self):
        """The judging workflow: one machine; gate, learning, ledger in this order, and only the ledger's own files are kept, and only at the end."""
        steps = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "discovery-judge.yml")).read()
        self.assertEqual(steps.count("runs-on:"), 1)
        self.assertEqual(steps.count("upload-artifact"), 1)
        self.assertNotIn("cache/save", steps)
        self.assertNotIn("always()", steps)
        fast = open(os.path.join(os.path.dirname(__file__), "..", ".github", "workflows", "discovery-fast.yml")).read()
        self.assertIn('assert "holdout" not in json.dumps(j)', fast)
        at = [steps.index(x) for x in ("sha256sum --check --strict", 'python -m discovery.once "$PLAN"', "run: python -m $GATE", "python -m $LEARN", "run: python -m $AFTER", "upload-artifact")]
        self.assertEqual(at, sorted(at))
        self.assertIn("path: verdict", steps[at[5]:])
        self.assertIn("--out verdict", steps[at[4]:at[5]])
        self.assertIn("--out predictions", steps[at[3]:at[4]])

    def test_the_plan_that_will_be_run(self):
        """The judging file itself: a gate over the same days, the phrase in every step, the learner's last day is the last one judged."""
        word = "--holdout opened-once-after-the-review"
        self.assertEqual(set(JUDGE), {"gate", "learn", "parts", "after", "pre", "late", "data"})
        self.assertTrue(all(word in JUDGE[k] for k in ("gate", "learn", "after")))
        span = "--first 2024-01-02 --last 2026-12-10 --settle 2026-12-24"
        self.assertTrue(span in JUDGE["gate"] and span in JUDGE["after"])
        self.assertIn("--last 2026-12-10", JUDGE["learn"])
        self.assertEqual(JUDGE["parts"], len(JUDGE["learn"].split("--jobs ")[1].split(" ")[0].split(",")))
        self.assertFalse(any("known" in JUDGE[k] for k in ("gate", "after")))
        there = json.load(open(os.path.join(os.path.dirname(__file__), "rehearse.json")))                 # the rehearsal differs in days, the named hole and the word
        self.assertEqual(there["data"], JUDGE["data"])
        self.assertEqual(set(JUDGE["data"]), {"panel", "auctions", "pre", "late"})
        for k in ("gate", "learn", "after"):
            x = there[k].replace(" --known 2019-08-12", "").replace(" --silent 1", "").replace("2019-01-03", "2024-01-02").replace("2023-12-14", "2026-12-10").replace("2023-12-29", "2026-12-24")
            self.assertEqual(x + " " + word, JUDGE[k])

    def test_the_phrase_alone_makes_the_learner_silent(self):
        invent(self.d)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            learn3.main(self.files() + ["--jobs", "day:3:1", "--part", "0/1", "--refit", "6", "--first", "1", "--iterations", "3", "--last", "2021-03-12", "--holdout", "opened-once-after-the-review", "--out", os.path.join(self.d, "out")])
        self.assertIsNone(SAYS.search(out.getvalue()), out.getvalue())


if __name__ == "__main__":
    unittest.main()
