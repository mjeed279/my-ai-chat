import json
import os
import random
import tempfile
import unittest

from tests.trading.helpers import bars  # noqa: F401  (sets sys.path)
from trading.backtest import LIQUIDITY
from trading.metrics import deflated_sharpe, expected_max_sharpe, probabilistic_sharpe
from trading.research import trials_total, verdict


def series(mu, n=500, seed=0):
    rng = random.Random(seed)
    return [rng.gauss(mu, 0.01) for _ in range(n)]


class Deflated(unittest.TestCase):
    def test_one_trial_equals_psr(self):
        r = series(0.0008)
        self.assertAlmostEqual(deflated_sharpe(r, 1), probabilistic_sharpe(r))

    def test_more_trials_lower_confidence(self):
        r = series(0.0012)
        vals = [deflated_sharpe(r, n) for n in (1, 10, 100, 1000)]
        self.assertEqual(vals, sorted(vals, reverse=True))
        self.assertLess(vals[-1], vals[0])

    def test_expected_max_sharpe_grows_with_trials_and_shrinks_with_data(self):
        self.assertEqual(expected_max_sharpe(1, 500), 0.0)
        self.assertLess(expected_max_sharpe(10, 500), expected_max_sharpe(100, 500))
        self.assertGreater(expected_max_sharpe(100, 250), expected_max_sharpe(100, 2500))
        # sanity: ~2.53 standard errors for 100 trials (Bailey & Lopez de Prado)
        self.assertAlmostEqual(expected_max_sharpe(100, 10001) * 100, 2.53, places=1)

    def test_best_of_many_noise_strategies_is_not_a_candidate(self):
        # pick the best of 200 pure-noise daily series: PSR is fooled, DSR is not
        best = max((series(0.0, 600, seed=s) for s in range(200)), key=lambda r: sum(r))
        self.assertGreater(probabilistic_sharpe(best), 0.95)
        self.assertLess(deflated_sharpe(best, 200), 0.95)

    def test_verdict_uses_dsr(self):
        s = {"trades": 500, "psr": 0.99, "dsr": 0.6, "avg_r": 0.1, "profit_factor": 1.3}
        self.assertEqual(verdict(s), "no_edge_after_costs")
        self.assertEqual(verdict({**s, "dsr": 0.97}, harsh={k: {"total_return": .1, "avg_r": .1} for k in LIQUIDITY}), "candidate_for_paper_trading")


class TrialLedger(unittest.TestCase):
    def test_repo_ledger_counts_configs_times_symbols(self):
        self.assertGreaterEqual(trials_total(), 36)

    def test_ledger_sum(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.json")
            with open(p, "w") as f:
                json.dump({"trials": [{"configs": 12, "symbols": ["A", "B"]}, {"configs": 5, "symbols": ["A"]}]}, f)
            self.assertEqual(trials_total(p), 29)


if __name__ == "__main__":
    unittest.main()
