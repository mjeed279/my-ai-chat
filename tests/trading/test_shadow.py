import json
import unittest
from datetime import date, time

from trading import shadow as S
from trading.data import synthetic
from trading.risk import RiskLimits

BARS = synthetic(60, symbol="QQQ", seed=11, start=date(2026, 9, 28), daily_vol=0.02)
DAYS = sorted({b.ts.date() for b in BARS})
CAL = {d: time(16) for d in DAYS}
BOOK = {"id": "noise-QQQ", "strategy": "noise_momentum", "symbol": "QQQ", "allow_short": True, "baseline": True,
        "paper_prefix": "myai-noise"}
CFG = {"start_date": DAYS[20].isoformat(), "equity": 20000, "books": [BOOK]}


class Shadow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = S.build(CFG, {"QQQ": BARS}, CAL, orders=[])
        cls.book = cls.r["books"][0]

    def test_book_equals_the_engine(self):
        """Recording must not change a single trade."""
        from trading.backtest import Backtester
        from trading.costs import NBBO
        from trading.strategies.noise import NoiseBoundaryMomentum
        res = Backtester(NoiseBoundaryMomentum(allow_short=True, trade_from=DAYS[20]), RiskLimits(allow_short=True), NBBO, 20000).run(BARS)
        self.assertGreater(len(res.trades), 10)
        got = [r["outcome"]["net_usd"] for r in self.book["ledger"] if r["decision"] == "executed"]
        self.assertEqual(got, [round(t.net_pnl, 2) for t in res.trades])
        self.assertEqual(self.book["trades"], len(res.trades))

    def test_every_signal_has_one_row_and_a_reason(self):
        rows = self.book["ledger"]
        self.assertEqual(len({(r["signal"], r["side"]) for r in rows}), len(rows))
        for r in rows:
            self.assertGreaterEqual(r["signal"][:10], CFG["start_date"])
            self.assertEqual("outcome" in r, r["decision"] == "executed")
            self.assertEqual("hypothetical" in r, r["decision"] == "refused")
            self.assertEqual(r["refused_by"] is None, r["decision"] == "executed")

    def test_refused_signals_get_the_outcome_they_would_have_had_and_no_book_money(self):
        """Refuse everything with a filter: the hypothetical outcomes equal the real ones of an
        unfiltered book, and the book itself stays at zero."""
        free = S.replay(BOOK, BARS, DAYS[20], 20000, DAYS[20:], limits=S.open_limits())
        shut = S.replay(BOOK, BARS, DAYS[20], 20000, DAYS[20:], limits=RiskLimits(allow_short=True, min_stop_bps=1e6))
        self.assertEqual(shut["trades"], 0)
        self.assertEqual(set(shut["daily_returns"].values()), {0.0})
        first = shut["ledger"][0]
        self.assertEqual(first["refused_by"], "stop_too_tight")
        real = {r["signal"]: r for r in free["ledger"]}[first["signal"]]["outcome"]
        self.assertEqual(first["hypothetical"], real)
        f = S.filters(shut["ledger"])["stop_too_tight"]
        self.assertEqual(f["refused"], len(shut["ledger"]))
        self.assertAlmostEqual(f["avoided_loss_usd"] - f["missed_profit_usd"],
                               -sum(r["hypothetical"]["net_usd"] for r in shut["ledger"]), places=2)

    def test_no_data_is_not_zero(self):
        gone = DAYS[30]
        r = S.build(CFG, {"QQQ": [b for b in BARS if b.ts.date() != gone]}, CAL)
        self.assertIsNone(r["books"][0]["daily_returns"][gone.isoformat()])
        self.assertEqual(len(r["books"][0]["daily_returns"]), 40)

    def test_early_close_and_non_sessions_are_dropped(self):
        cal = dict(CAL)
        cal[DAYS[25]] = time(13)
        del cal[DAYS[26]]
        kept = S.in_session(BARS, cal)
        self.assertEqual(max(b.ts.time() for b in kept if b.ts.date() == DAYS[25]), time(12, 59))
        self.assertFalse([b for b in kept if b.ts.date() == DAYS[26]])

    def test_comparison_with_the_paper_runners_ids(self):
        ex = [r for r in self.book["ledger"] if r["decision"] == "executed"]
        ids = lambda r: "myai-noise-e-" + r["signal"][:16].replace("-", "").replace("T", "").replace(":", "") + ("L" if r["side"] > 0 else "S")  # noqa: E731
        orders = [{"client_order_id": ids(ex[0])}, {"client_order_id": "myai-noise-e-202612221029S"},
                  {"client_order_id": "myai-noise-x-1-0"}, {"client_order_id": "other"}]
        c = S.compare_paper(self.book["ledger"], orders, "myai-noise")
        self.assertEqual(len(c["both"]), 1)
        self.assertEqual(c["paper_only"], ["2026-12-22T10:29:00 short"])
        self.assertEqual(len(c["replay_only"]), len(ex) - 1)

    def test_report_and_registry(self):
        self.assertIn("Not a record of what the bot saw live", S.report(self.r))
        json.dumps(self.r)
        with open(S.CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        for b in cfg["books"]:
            self.assertIn(b["strategy"], S.MAKERS)
        self.assertEqual(sum(bool(b.get("baseline")) for b in cfg["books"]), 1)

    def test_baseline_matches_the_paper_configuration(self):
        with open(S.CONFIG.replace("shadow.json", "paper.json"), encoding="utf-8") as f:
            paper = json.load(f)
        with open(S.CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        base = next(b for b in cfg["books"] if b.get("baseline"))
        self.assertEqual((base["symbol"], base["strategy"], base["allow_short"], base["paper_prefix"], cfg["equity"], cfg["start_date"]),
                         (paper["symbol"], paper["strategy"], paper["allow_short"], paper["client_prefix"], paper["equity_cap"], paper["start_date"]))



class PassedOn(unittest.TestCase):
    def test_the_recorder_tells_its_strategy_what_filled(self):
        """Otherwise the opening range enters a second time after it was stopped out in the minute of its entry."""
        from datetime import date

        from trading.shadow import Recorder
        from trading.strategy import OpeningRangeBreakout
        inner = OpeningRangeBreakout()
        inner.on_day(date(2026, 1, 2))
        Recorder(inner, date(2026, 1, 1)).on_fill(type("S", (), {"symbol": "QQQ"})(), 5)
        self.assertIn("QQQ", inner.done)


if __name__ == "__main__":
    unittest.main()
