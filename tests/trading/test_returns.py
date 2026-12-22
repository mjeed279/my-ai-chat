import json
import os
import tempfile
import unittest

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
