import json
import os
import tempfile
import unittest
from unittest import mock

from trading import returns as R


class Returns(unittest.TestCase):
    def test_no_trade_and_no_data_stay_different(self):
        with tempfile.TemporaryDirectory() as tmp:
            R.save("a", "s", {"x": {"2026-01-05": 0.0, "2026-01-06": None, "2026-01-07": 0.01}}, tmp)
            R.save("b", "s", {"y": {"2026-01-05": 0.02, "2026-01-06": 0.0, "2026-01-07": -0.01, "2026-01-08": 0.0}}, tmp)
            names, dates, rows, dropped = R.aligned(R.load(tmp))
            self.assertEqual(names, ["a/x", "b/y"])
            self.assertEqual(dates, ["2026-01-05", "2026-01-07"])
            self.assertEqual(rows, [[0.0, 0.02], [0.01, -0.01]])
            self.assertEqual(dropped, ["2026-01-06"])
            with self.assertRaises(FileExistsError):
                R.save("a", "s", {"x": {"2026-01-05": 0.5}}, tmp)

    def test_bad_values_are_refused(self):
        for days in ({}, {"2026-01-03": 0.0}, {"2026-01-05": float("nan")}, {"2026-01-05": -1.5}, {"2026-01-05": "0"}):
            with self.assertRaises(ValueError):
                R.check("x", days)

    def test_a_trial_id_cannot_leave_the_folder(self):
        ok = {"x": {"2026-01-05": 0.0}}
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, "returns")
            os.mkdir(root)
            for name in ("../evil", "a/b", "a\\b", "", ".hidden", "index", "Index", "a\n", "a" * 101, None, os.path.join(tmp, "abs")):
                with self.assertRaises(ValueError, msg=repr(name)):
                    R.save(name, "s", ok, root)
            with self.assertRaises(ValueError):
                R.save("a", "s", {}, root)
            self.assertEqual((os.listdir(tmp), os.listdir(root)), (["returns"], []))

    def test_a_file_is_whole_or_absent_and_never_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            for step in ("fsync", "link"):
                with mock.patch.object(R.os, step, side_effect=OSError("disk full")), self.assertRaises(OSError):
                    R.save("a", "s", {"x": {"2026-01-05": 0.0}}, tmp)
                self.assertEqual(os.listdir(tmp), [])
            path = R.save("a", "s", {"x": {"2026-01-05": 0.0}}, tmp)
            with open(path) as f:
                before = f.read()
            with mock.patch.object(R.os.path, "exists", return_value=False), self.assertRaises(FileExistsError):     # another writer came in between
                R.save("a", "s", {"x": {"2026-01-05": 0.5}}, tmp)
            with open(path) as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(tmp), ["a.json"])

    def test_true_is_not_a_return_and_a_day_has_one_spelling(self):
        for days in ({"2026-01-05": True}, {"2026-01-05": False}, {"20260105": 0.0}, {"2026-W02-1": 0.0}):
            with self.assertRaises(ValueError):
                R.check("x", days)

    def test_every_real_trial_is_stored_or_listed_as_missing(self):
        with open(os.path.join(os.path.dirname(R.__file__), "trials.json"), encoding="utf-8") as f:
            total = sum(t["configs"] * len(t["symbols"]) for t in json.load(f)["trials"])
        with open(os.path.join(R.DIR, "index.json"), encoding="utf-8") as f:
            ix = json.load(f)
        self.assertEqual(sum(e["raw_trials"] for e in ix["stored"] + ix["not_stored"] + ix["running"]), total)
        have = {k.split("/")[0] for k in R.load()}
        self.assertEqual({e["trial"] for e in ix["stored"]}, have)


if __name__ == "__main__":
    unittest.main()
