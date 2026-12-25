import json
import unittest
from datetime import date, datetime, time, timedelta, timezone

from trading import shadow as S
from trading.alpaca_data import NY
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
        alone = []                                              # it used to add up all of them, overlapping ones too: money of two positions at once
        for h in (r["hypothetical"] for r in shut["ledger"]):
            if not alone or h["entry"] >= alone[-1]["exit"]:
                alone.append(h)
        self.assertEqual(f["overlapping"], len(shut["ledger"]) - len(alone))
        self.assertGreater(f["overlapping"], 0)
        self.assertAlmostEqual(f["avoided_loss_usd"] - f["missed_profit_usd"],
                               -sum(h["net_usd"] for h in alone), places=2)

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

    def paper(self, r, **k):
        """The broker's records of a trade exactly as the replay has it."""
        o, key = r["outcome"], r["signal"][:16].replace("-", "").replace("T", "").replace(":", "") + ("L" if r["side"] > 0 else "S")
        utc = lambda t: datetime.fromisoformat(t).replace(tzinfo=NY).astimezone(timezone.utc).isoformat()  # noqa: E731
        way = ("buy", "sell")[::r["side"]]
        entry = {"id": "e" + key, "client_order_id": "myai-noise-e-" + key, "side": way[0], "filled_qty": str(o["qty"]), "filled_avg_price": str(o["entry_price"]), "filled_at": utc(o["entry"]),
                 "legs": [{"id": "l" + key, "client_order_id": "leg", "side": way[1], "type": "stop", "filled_qty": "0", "filled_avg_price": None}]}
        leave = {"id": "x" + key, "client_order_id": f"myai-noise-x-{key}-0", "side": way[1], "filled_qty": str(o["qty"]), "filled_avg_price": str(o["exit_price"]), "filled_at": utc(o["exit"])}
        leave.update({x[5:]: v for x, v in k.items() if x.startswith("exit_")})
        entry.update({x: v for x, v in k.items() if not x.startswith("exit_")})
        return [entry, leave]

    def test_comparison_with_what_the_broker_filled(self):
        ex = [r for r in self.book["ledger"] if r["decision"] == "executed"]
        other = [{"client_order_id": "myai-noise-e-202612221029S", "side": "sell", "filled_qty": "3", "filled_avg_price": "600"}, {"client_order_id": "other", "filled_qty": "5"}]
        c = S.compare_paper(self.book["ledger"], [*self.paper(ex[0]), *other], "myai-noise")
        self.assertEqual((len(c["both"]), c["differences"], c["not_filled"], c["unreadable"]), (1, [], [], 0))
        self.assertEqual(c["paper_only"], ["2026-12-22T10:29:00 short"])
        self.assertEqual(len(c["replay_only"]), len(ex) - 1)

    def test_an_order_id_is_not_an_execution(self):
        ex = [r for r in self.book["ledger"] if r["decision"] == "executed"]
        for qty in ("0", None):
            c = S.compare_paper(self.book["ledger"], self.paper(ex[0], filled_qty=qty, filled_avg_price=None)[:1], "myai-noise")
            self.assertEqual((c["both"], len(c["not_filled"]), len(c["replay_only"])), ([], 1, len(ex)))
        same_way = "buy" if ex[0]["side"] > 0 else "sell"
        for bad in ({"client_order_id": "myai-noise-e-2026"}, {"side": "x"}, {"exit_side": same_way}, {"exit_side": None}):
            c = S.compare_paper(self.book["ledger"], self.paper(ex[0], **bad), "myai-noise")
            self.assertEqual((c["both"], c["unreadable"]), ([], 1))

    def test_a_different_trade_under_the_same_id_is_named(self):
        r = next(r for r in self.book["ledger"] if r["decision"] == "executed")
        o = r["outcome"]
        late = (datetime.fromisoformat(o["exit"]) + timedelta(minutes=9)).replace(tzinfo=NY).isoformat()
        for k, want in (({"filled_qty": str(o["qty"] - 1), "exit_filled_qty": str(o["qty"] - 1)}, {"qty"}), ({"filled_avg_price": str(o["entry_price"] * 1.002)}, {"entry_price"}),
                        ({"exit_filled_avg_price": str(o["exit_price"] * .998)}, {"exit_price"}), ({"exit_filled_qty": "0"}, {"exit_qty"}), ({"exit_filled_at": late}, {"exit_time"})):
            (d,) = S.compare_paper(self.book["ledger"], self.paper(r, **k), "myai-noise")["differences"]
            self.assertEqual(set(d) - {"trade"}, want)

    def test_hypothetical_trades_that_overlap_are_not_added_up(self):
        def row(signal, a, b, usd, why="cap", book="x"):
            t = {"entry": a, "exit": b, "net_usd": usd}
            return {"book": book, "signal": signal, "decision": "refused" if why else "executed", "refused_by": why, ("hypothetical" if why else "outcome"): t}
        rows = [row("10:00", "10:01", "11:00", 50), row("10:30", "10:31", "11:30", 60), row("11:00", "11:00", "12:00", -20),
                row("13:00", "13:01", "14:00", 500, None), row("13:30", "13:31", "15:00", 70), row("10:30", "10:31", "11:30", 5, "late"), row("10:30", "10:31", "11:30", 7, "cap", "y")]
        f = S.filters(rows)
        self.assertEqual((f["cap"]["refused"], f["cap"]["overlapping"], f["cap"]["missed_profit_usd"], f["cap"]["avoided_loss_usd"]), (5, 2, 57, 20))
        self.assertEqual((f["late"]["overlapping"], f["late"]["missed_profit_usd"]), (0, 5))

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
