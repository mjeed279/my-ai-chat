import unittest
from unittest import mock

from trading.backtest import LIQUIDITY
from trading.costs import DYNAMIC
from trading.data import synthetic
from trading.research import effective_trials, verdict, walk_forward
from trading.strategy import OpeningRangeBreakout


ONE_CONFIG = {"minutes": [5], "r_target": [1.0]}


@mock.patch("trading.research.MIN_TRADES", 1)      # three training days cannot hold ten trades, and without them no OOS instance is made any more
class ResearchFactory(unittest.TestCase):
    def test_factory_is_used_in_train_and_oos_with_fresh_instances(self):
        made = []

        def factory(**params):
            strategy = OpeningRangeBreakout(**params)
            made.append(strategy)
            return strategy

        report = walk_forward(
            synthetic(8, seed=2),
            train_days=3,
            test_days=2,
            grid=ONE_CONFIG,
            costs=DYNAMIC,
            strategy_factory=factory,
        )

        # Two folds, with one training candidate and one OOS instance per fold.
        self.assertEqual(len(report["folds"]), 2)
        self.assertEqual(len(made), 8)            # and again for each of the two harsher runs
        self.assertEqual(len({id(strategy) for strategy in made}), 4)

    def test_reused_instance_is_rejected_before_stale_state_can_fill(self):
        shared = OpeningRangeBreakout(minutes=5, r_target=1.0)

        def bad_factory(**_params):
            return shared

        with self.assertRaisesRegex(ValueError, "fresh instance"):
            walk_forward(
                synthetic(6, seed=1),
                train_days=3,
                test_days=2,
                grid=ONE_CONFIG,
                strategy_factory=bad_factory,
            )

    def test_real_data_trial_minimum_cannot_be_overridden_downward(self):
        self.assertEqual(effective_trials(None, 84), 84)
        self.assertEqual(effective_trials(1, 84), 84)
        self.assertEqual(effective_trials(120, 84), 120)
        self.assertEqual(effective_trials(7, None), 7)

    def test_fixed_costs_cannot_promote_a_candidate(self):
        strong = {"trades": 100, "dsr": 0.99, "avg_r": 0.08, "profit_factor": 1.2}
        self.assertEqual(verdict(strong, dynamic_costs=False), "fixed_costs_only")
        fine = {k: {"total_return": .1, "avg_r": .1} for k in LIQUIDITY}
        self.assertEqual(verdict(strong, dynamic_costs=True, harsh=fine), "candidate_for_paper_trading")


if __name__ == "__main__":
    unittest.main()
