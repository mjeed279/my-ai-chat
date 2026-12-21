import json
import unittest
from datetime import date, datetime, timedelta

from trading.backtest import Backtester
from trading.costs import DYNAMIC
from trading.data import synthetic
from trading.models import Bar, Position
from trading.research import TRIALS
from trading.risk import RiskLimits
from trading.strategies.evaluate import evaluate
from trading.strategies.noise import NoiseBoundaryMomentum

D0 = date(2026, 1, 5)


def day(n, path, symbol="A", start_min=0, volume=100):
    """One session ``n`` days after D0. ``path(m)`` gives the close at minute m (0 = 9:30 bar)."""
    d = datetime.combine(D0 + timedelta(days=n), datetime.min.time()).replace(hour=9, minute=30)
    out, prev = [], path(start_min)
    for m in range(start_min, 390):
        c = path(m)
        out.append(Bar(symbol, d + timedelta(minutes=m), prev, max(prev, c) + .01, min(prev, c) - .01, c, volume))
        prev = c
    return out


def quiet(m):  # 0.2% wiggle around 100: every check moves 0.2% from the open
    return 100.0 if m == 0 else 100.0 + (0.2 if (m // 30) % 2 == 0 else -0.2)


def feed(strategy, bars, position=None):
    return [(b, s) for b in bars for s in strategy.on_bar(b, position)]


def history(strategy, days=12):
    for n in range(days):
        feed(strategy, day(n, quiet))


class Boundaries(unittest.TestCase):
    def test_sigma_from_history_and_breakout_long(self):
        s = NoiseBoundaryMomentum()
        history(s)
        self.assertAlmostEqual(s.sigma("A", 1), 0.002)
        up = day(12, lambda m: 100.0 if m < 29 else 100.5)   # upper = 100.2 x 1.002 = 100.4
        hits = feed(s, up)
        bar, sig = hits[0]
        self.assertEqual((bar.ts.hour, bar.ts.minute), (9, 59))  # the bar that closes at 10:00
        self.assertEqual(sig.side, 1)
        self.assertAlmostEqual(sig.stop, 100.2)                  # max(open 100, previous close 100.2)
        self.assertEqual(len(hits), 1 + 11)   # later checks stay above upper, so entries repeat while flat

    def test_no_trade_without_history_or_inside_noise(self):
        s = NoiseBoundaryMomentum()
        history(s, 9)                         # min_history is 10
        self.assertFalse(feed(s, day(9, lambda m: 100.0 if m < 29 else 101)))
        s2 = NoiseBoundaryMomentum()
        history(s2)
        self.assertFalse(feed(s2, day(12, lambda m: 100.0 if m < 29 else 100.15)))  # inside 0.2%

    def test_gap_up_uses_previous_close_as_the_reference(self):
        s = NoiseBoundaryMomentum()
        history(s)                            # last close 100.2
        gap = day(12, lambda m: 101.0 if m < 29 else 101.3)     # opens 1.2% above, moves 0.3%
        (_, sig), *_ = feed(s, gap)
        self.assertAlmostEqual(sig.stop, 101.0)                 # max(open, prev close) = open
        s2 = NoiseBoundaryMomentum()
        history(s2)
        down_gap = day(12, lambda m: 99.0 if m < 29 else 100.3)  # +1.3% from the open, under 100.2 x 1.002
        self.assertFalse(feed(s2, down_gap))

    def test_short_only_when_allowed(self):
        down = lambda m: 100.0 if m < 29 else 99.4
        for allow, expect in ((False, 0), (True, -1)):
            s = NoiseBoundaryMomentum(allow_short=allow)
            history(s)
            hits = feed(s, day(12, down))
            self.assertEqual(hits[0][1].side if hits else 0, expect)

    def test_checks_only_on_half_hours_and_after_gaps(self):
        s = NoiseBoundaryMomentum()
        history(s)
        bars = [b for b in day(12, lambda m: 100.0 if m < 25 else 100.6) if not 28 <= (b.ts.minute + 60 * (b.ts.hour - 9) - 30) <= 31]
        (bar, _), *_ = feed(s, bars)
        self.assertEqual((bar.ts.hour, bar.ts.minute), (10, 2))  # first bar after the missing 10:00 check

    def test_trailing_exit_and_last_check(self):
        s = NoiseBoundaryMomentum()
        history(s)
        bars = day(12, lambda m: 100.0 if m < 29 else (100.6 if m < 59 else 100.1))
        pos = Position("A", 10, 100.6, 100.0, None, bars[30].ts, 0.0, "t")
        for b in bars[:59]:
            s.on_bar(b, None if b.ts.minute < 59 and b.ts.hour == 9 else pos)
        exit_sig = s.on_bar(bars[59], pos)    # 10:29 bar closes at 10:30 back under the boundary
        self.assertEqual([x.side for x in exit_sig], [0])
        late = NoiseBoundaryMomentum()
        history(late)
        lb = day(12, lambda m: 100.0 if m < 389 else 101)
        self.assertFalse(feed(late, lb))      # 15:59 is after the 15:30 last check

    def test_late_session_is_skipped_and_not_learned(self):
        s = NoiseBoundaryMomentum()
        history(s)
        self.assertFalse(feed(s, day(12, lambda m: 100.0 if m < 59 else 101, start_min=20)))
        n = len(s.history["A"])               # day 11 was stored when the late day began
        feed(s, day(13, quiet))
        self.assertEqual(len(s.history["A"]), n)   # the late day was not added

    def test_trade_from_blocks_warmup_entries(self):
        s = NoiseBoundaryMomentum(trade_from=D0 + timedelta(days=13))
        history(s)
        self.assertFalse(feed(s, day(12, lambda m: 100.0 if m < 29 else 100.6)))

    def test_no_lookahead(self):
        base = synthetic(30, symbol="A", seed=4)
        cut = len(base) * 2 // 3
        changed = base[:cut] + [Bar(b.symbol, b.ts, b.open * 1.05, b.high * 1.05, b.low * 1.05, b.close * 1.05,
                                    b.volume) for b in base[cut:]]
        a = [(b.ts, x) for b, x in feed(NoiseBoundaryMomentum(allow_short=True), base) if b.ts < base[cut].ts]
        c = [(b.ts, x) for b, x in feed(NoiseBoundaryMomentum(allow_short=True), changed) if b.ts < base[cut].ts]
        self.assertTrue(a)
        self.assertEqual(a, c)


class Evaluation(unittest.TestCase):
    def test_no_edge_on_random_walk(self):
        for seed in (0, 1):
            r = evaluate(synthetic(300, symbol="A", seed=seed), allow_short=True, costs=DYNAMIC)
            self.assertNotEqual(r["verdict"], "candidate_for_paper_trading")
            self.assertGreater(r["summary"]["trades"], 50)
            self.assertLess(r["summary"]["avg_r"], 0.05)

    def test_too_short_history(self):
        self.assertEqual(evaluate(synthetic(50, symbol="A"))["verdict"], "insufficient_evidence")

    def test_trial_ledger_records_this_strategy(self):
        with open(TRIALS, encoding="utf-8") as f:
            names = [t["strategy"] for t in json.load(f)["trials"]]
        self.assertTrue(any(n.startswith("noise_momentum") for n in names))

    def test_runs_through_engine_with_risk_limits(self):
        bars = synthetic(60, symbol="A", seed=3)
        res = Backtester(NoiseBoundaryMomentum(allow_short=True), RiskLimits(allow_short=True)).run(bars)
        for t in res.trades:
            self.assertTrue(t.entry_ts.time() <= datetime(1, 1, 1, 15, 45).time())


if __name__ == "__main__":
    unittest.main()
