"""R3: the evidence report rebuilds the registered QQQ result exactly, and no gate opens by accident."""
import copy
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest

import numpy as np

from trading import evidence as E

QQQ = os.path.join(os.path.dirname(E.__file__), "prereg", "qqq-2016-2023.result.json")
with open(QQQ, encoding="utf-8") as f:
    REAL = json.load(f)


def good(mean=0.0012, sd=0.005, n=600, seed=1):
    """An invented record that meets every criterion."""
    x = np.random.default_rng(seed).normal(0, sd, n)
    x = x - x.mean() + mean
    eq, values, trades = 1e5, {}, []
    for i, r in enumerate(x):
        d = f"{2018 + i // 250}-{1 + (i % 250) // 25:02d}-{1 + (i % 250) % 25:02d}"
        a = float(r) * eq
        for part in (a * .5 + 40, a * .5 - 40):
            trades.append([f"{d}T10:00:00", f"{d}T11:00:00", 1, 1, 1.0, 1.0, part, 0.0, "x"])
        values[d] = float(r)
        eq *= 1 + float(r)
    pnl, daily = [t[6] for t in trades], list(values.values())
    paper = {"daily": daily[:100], "trades": pnl[:200] * 3, "strategies": {"a": 300, "b": 300}, "duplicate_orders": 0, "risk_breaches": 0,
             "unprotected_s": [0.01, 4.9]}
    return {"id": "invented", "daily_returns": {"values": values}, "trades": trades, "main": {}, "stressed_costs_x2": {"mean_daily_bps": 3.0},
            "timing": {"bps_per_side": 2.0, "mean_daily_bps": 2.0}, "recomputed_by": {"agent": "chatgpt", "agrees": True, "evidence": "url"},
            "portfolio": {"daily": daily, "trades": [30.0, 30.0, -20.0]}, "paper": paper, "match": {"signals": 600, "unexplained": 0, "cost_gap_ok": True}}


GOOD = good()


class Reproduction(unittest.TestCase):
    def test_registered_result_is_rebuilt_from_the_raw_trades(self):
        r = E.evaluate(REAL, 1e5)
        m, was = r["profitability"]["measured"], REAL["main"]
        for k, digits in (("sessions", 0), ("trades", 0), ("mean_daily_bps", 4), ("sharpe", 3), ("total_return", 5), ("max_drawdown", 5),
                          ("profit_factor", 3), ("p_one_sided", 4), ("mean_daily_bps_p05", 4), ("mean_daily_bps_p95", 4), ("sharpe_p05", 4), ("sharpe_p95", 4)):
            self.assertAlmostEqual(m[k], was[k], delta=.5 * 10 ** -digits + 1e-9, msg=k)
        g = r["profitability"]["gates"]
        self.assertEqual(g["record_agrees_with_its_trades"], {**g["record_agrees_with_its_trades"], "value": [], "result": "pass"})
        self.assertAlmostEqual(g["without_best_1pct"]["value"]["net_pnl_left"], REAL["without_best_trades"]["1%"]["net_pnl_left"], delta=.1)

    def test_noise_momentum_is_not_accepted(self):
        r = E.evaluate(REAL | {"timing": {"bps_per_side": 2.0, "mean_daily_bps": -0.1451}}, 1e5)
        self.assertEqual((r["profitability"]["verdict"], r["paper"]["verdict"], r["real_money"]["verdict"]), ("not_met", "incomplete", "not_granted"))
        self.assertEqual(r["profitability"]["gates"]["timing_cost"]["result"], "fail")
        self.assertEqual(r["profitability"]["gates"]["deflated_sharpe"]["result"], "fail")


class Gates(unittest.TestCase):
    def result(self, change=None, trials=10):
        rec = copy.deepcopy(GOOD)
        if change:
            change(rec)
        return E.evaluate(rec, 1e5, trials)

    def test_everything_met_still_grants_no_real_money(self):
        r = self.result()
        self.assertEqual((r["profitability"]["verdict"], r["paper"]["verdict"]), ("met", "met"), E.report(r))
        self.assertEqual((r["real_money"]["verdict"], r["engineering"]["verdict"]), ("not_granted", "not_judged_here"))

    def test_missing_evidence_never_passes(self):
        for part, keys in (("profitability", ("stressed_costs_x2", "timing", "recomputed_by", "portfolio")), ("paper", ("paper", "match"))):
            for k in keys:
                with self.subTest(k):
                    self.assertEqual(self.result(lambda r: r.pop(k))[part]["verdict"], "incomplete")
        for k in ("duplicate_orders", "risk_breaches", "unprotected_s"):
            with self.subTest(k):
                self.assertEqual(self.result(lambda r: r["paper"].pop(k))["paper"]["verdict"], "incomplete")
        self.assertEqual(self.result(lambda r: r["paper"].update(unprotected_s=[]))["paper"]["gates"]["unprotected"]["result"], "missing")

    def test_each_gate_closes_alone(self):
        P, Q = "profitability", "paper"
        cases = [
            (P, "doubled_costs", lambda r: r["stressed_costs_x2"].update(mean_daily_bps=0.0)),
            (P, "timing_cost", lambda r: r["timing"].update(mean_daily_bps=0.0)),
            (P, "timing_cost", lambda r: r["timing"].update(bps_per_side=1.9)),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(agrees=False)),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(agent="claude")),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(evidence="")),
            (P, "portfolio_profit_factor", lambda r: r["portfolio"].update(trades=[29.0, -20.0])),
            (P, "portfolio_sharpe", lambda r: r["portfolio"].update(daily=[.01, -.0095] * 300)),
            (Q, "sessions", lambda r: r["paper"].update(daily=r["paper"]["daily"][:89])),
            (Q, "trades", lambda r: r["paper"].update(trades=r["paper"]["trades"][:499])),
            (Q, "trades_per_strategy", lambda r: r["paper"].update(strategies={"a": 401, "b": 199})),
            (Q, "duplicate_orders", lambda r: r["paper"].update(duplicate_orders=1)),
            (Q, "risk_breaches", lambda r: r["paper"].update(risk_breaches=1)),
            (Q, "unprotected", lambda r: r["paper"].update(unprotected_s=[.1, 5.01])),
            (Q, "unprotected", lambda r: r["paper"].update(unprotected_s=[.1, None])),
            (Q, "unprotected", lambda r: r["paper"].update(unprotected_s=[.1, math.nan])),
            (Q, "drawdown", lambda r: r["paper"].update(daily=[-.06, *r["paper"]["daily"]])),
            (Q, "match", lambda r: r["match"].update(unexplained=1)),
            (Q, "match", lambda r: r["match"].update(cost_gap_ok="yes")),
        ]
        for part, name, change in cases:
            with self.subTest(name):
                r = self.result(change)[part]
                self.assertEqual(r["gates"][name]["result"], "fail")
                self.assertEqual(r["verdict"], "not_met")
        self.assertEqual(self.result(trials=10 ** 9)["profitability"]["gates"]["deflated_sharpe"]["result"], "fail")

    def test_a_few_lucky_trades_are_not_an_edge(self):
        def lucky(r):
            for t in r["trades"]:
                t[6] = -10.0
            for t in r["trades"][:12]:
                t[6] = 5000.0
        g = self.result(lucky)["profitability"]["gates"]
        self.assertEqual(g["without_best_1pct"]["result"], "fail")

    def test_a_record_that_disagrees_with_its_trades_fails(self):
        def better_day(r):
            d = sorted(r["daily_returns"]["values"])[100]
            r["daily_returns"]["values"][d] += 1e-4
        for change in (better_day, lambda r: r["trades"].pop(50), lambda r: r["main"].update(sharpe=9.9), lambda r: r["main"].update(trades=5),
                       lambda r: r["trades"].append(["2031-01-01T10:00:00", "", 1, 1, 1., 1., 5., 0., "x"])):
            self.assertEqual(self.result(change)["profitability"]["gates"]["record_agrees_with_its_trades"]["result"], "fail")

    def test_constant_equity_is_declared_not_guessed(self):
        def constant(r):
            for d, v in r["daily_returns"]["values"].items():
                r["daily_returns"]["values"][d] = sum(t[6] for t in r["trades"] if t[0][:10] == d) / 1e5
        gate = lambda c: self.result(c)["profitability"]["gates"]["record_agrees_with_its_trades"]["result"]  # noqa: E731
        self.assertEqual(gate(constant), "fail")
        self.assertEqual(gate(lambda r: (constant(r), r.update(equity_basis="constant"))), "pass")

    def test_numbers_that_are_not_numbers_stop_the_report(self):
        with self.assertRaises(ValueError):
            self.result(lambda r: r["portfolio"].update(daily=[math.nan]))
        with self.assertRaises(ValueError):
            self.result(lambda r: r["portfolio"].update(trades=[math.inf]))
        with self.assertRaises(ValueError):
            E.ratios([], [])


class Paths(unittest.TestCase):
    def test_drawdown_grows_with_time_and_with_risk(self):
        d = list(GOOD["daily_returns"]["values"].values())
        a, b = E.drawdown_paths(d, paths=300), E.drawdown_paths([3 * x for x in d], paths=300)
        self.assertLess(a["1y"]["median"], a["5y"]["median"])
        self.assertLess(a["1y"]["p95"], b["1y"]["p95"])


class CommandLine(unittest.TestCase):
    def run_it(self, more):
        with tempfile.TemporaryDirectory() as t:
            p, out = os.path.join(t, "m.json"), os.path.join(t, "o.json")
            with open(p, "w") as f:
                json.dump(more, f)
            r = subprocess.run([sys.executable, "-m", "trading.evidence", "--record", QQQ, "--equity", "100000", "--add", p, "--out", out],
                               capture_output=True, text=True)
            if r.returncode:
                return r.returncode, None
            with open(out) as f:
                return 0, json.load(f)

    def test_later_evidence_cannot_replace_the_registered_result(self):
        self.assertNotEqual(self.run_it({"trades": []})[0], 0)
        code, out = self.run_it({"timing": {"bps_per_side": 2, "mean_daily_bps": -.1}})
        self.assertEqual((code, out["profitability"]["verdict"]), (0, "not_met"))


if __name__ == "__main__":
    unittest.main()
