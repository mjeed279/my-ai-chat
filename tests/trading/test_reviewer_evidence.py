"""ChatGPT's research review batch R-REV-01 and 02 (2026-12-23): attachments and missing days
must never improve a verdict. Written before the fix."""
import copy
import json
import os
import unittest

from trading import evidence as E

with open(os.path.join(os.path.dirname(E.__file__), "prereg", "qqq-2016-2023.result.json"), encoding="utf-8") as f:
    REAL = json.load(f)

FORGED = {"stressed_costs_x2": {"mean_daily_bps": 999.0}, "timing": {"included": True}, "portfolio": {"daily": [.01, .012, .011] * 200, "trades": [5.0, 5.0, -1.0]},
          "recomputed_by": {"agent": "chatgpt", "agrees": True, "evidence": "https://x"}}


def gates(rec):
    return {k: g["result"] for k, g in E.evaluate(rec, 1e5, 10)["profitability"]["gates"].items()}


class Reviewer(unittest.TestCase):
    def test_r_rev_01_attached_numbers_open_no_gate(self):
        """The registered QQQ result with invented attachments its raw trades do not support."""
        g = gates(copy.deepcopy(REAL) | FORGED)
        for k in ("doubled_costs", "timing_cost", "portfolio_sharpe", "portfolio_profit_factor", "independent_recomputation"):
            with self.subTest(k):
                self.assertNotEqual(g[k], "pass")

    def test_r_rev_02_a_missing_losing_day_never_helps(self):
        values = REAL["daily_returns"]["values"]
        worst = sorted((d for d in values if values[d] is not None), key=values.get)
        for n in (1, 60):
            for how in ("none", "deleted"):
                with self.subTest(n=n, how=how):
                    r = copy.deepcopy(REAL)
                    r["main"] = {}
                    r["equity_basis"] = "compounding"
                    for d in worst[:n]:
                        if how == "none":
                            r["daily_returns"]["values"][d] = None
                        else:
                            del r["daily_returns"]["values"][d]
                    r["trades"] = [t for t in r["trades"] if t[0][:10] not in worst[:n]]
                    out = E.evaluate(r, 1e5, 10)["profitability"]
                    self.assertEqual(out["gates"].get("every_registered_session", {}).get("result"), "fail")
                    self.assertEqual(out["verdict"], "not_met")

    def test_r_rev_02_the_record_cannot_excuse_its_own_gap_or_period(self):
        r = copy.deepcopy(REAL)
        d = min((d for d, v in r["daily_returns"]["values"].items() if v is not None), key=lambda d: r["daily_returns"]["values"][d])
        r["daily_returns"]["values"][d] = None
        r["missing"]["excluded"][d] = "bad data"
        self.assertEqual(gates(r).get("every_registered_session"), "fail")
        r = copy.deepcopy(REAL)
        r["first_session"] = "2020-01-02"
        r["daily_returns"]["values"] = {d: v for d, v in r["daily_returns"]["values"].items() if d >= "2020"}
        self.assertEqual(gates(r).get("every_registered_session"), "fail")
        self.assertEqual(gates(REAL).get("every_registered_session"), "pass")
        self.assertNotEqual(gates(REAL | {"id": "something-new"}).get("every_registered_session"), "pass")


if __name__ == "__main__":
    unittest.main()
