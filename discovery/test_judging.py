"""The judging path on invented files, from the gate to the learner: what is missing stops it before learning, and nothing tells a result.
Slow (a minute or two).    python -m unittest discovery.test_judging"""
import contextlib
import io
import json
import os
import re
import tempfile
import unittest

import numpy as np

from discovery import gate, learn3
from discovery.calendar_nyse import sessions
from discovery.honest import Incomplete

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

    def test_the_plan_that_will_be_run(self):
        """The judging file itself: a gate over the same days, the phrase in every step, the learner's last day is the last one judged."""
        word = "--holdout opened-once-after-the-review"
        self.assertTrue(all(word in x for x in (JUDGE["gate"], JUDGE["after"], *(c["cmd"] for c in JUDGE["run"]))))
        span = "--first 2024-01-02 --last 2026-12-10 --settle 2026-12-24"
        self.assertTrue(span in JUDGE["gate"] and span in JUDGE["after"])
        self.assertTrue(all("--last 2026-12-10" in c["cmd"] and c["pre"] == JUDGE["after_pre"] and c["late"] == JUDGE["gate_late"] for c in JUDGE["run"]))
        self.assertFalse(any("known" in x for x in (JUDGE["gate"], JUDGE["after"])))

    def test_the_phrase_alone_makes_the_learner_silent(self):
        invent(self.d)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            learn3.main(self.files() + ["--jobs", "day:3:1", "--part", "0/1", "--refit", "6", "--first", "1", "--iterations", "3", "--last", "2021-03-12", "--holdout", "opened-once-after-the-review", "--out", os.path.join(self.d, "out")])
        self.assertIsNone(SAYS.search(out.getvalue()), out.getvalue())


if __name__ == "__main__":
    unittest.main()
