import contextlib
import io
import unittest
from datetime import datetime, timezone
from unittest import mock

from trading import fills

P = "myai-noise"


def order(cid, side, px, sub, fil, status="filled", typ="market", legs=None, stop=None, qty="7"):
    return {"client_order_id": cid, "symbol": "QQQ", "side": side, "type": typ, "status": status,
            "filled_avg_price": px, "filled_qty": qty, "submitted_at": sub, "filled_at": fil,
            "stop_price": stop, "legs": legs or []}


class Audit(unittest.TestCase):
    def test_entry_exit_and_stop_leg_measured_against_their_references(self):
        stop_leg = order("auto-leg", "sell", "674.50", "2026-12-22T15:00:00.1Z", "2026-12-22T15:20:00.5Z",
                         typ="stop", stop="674.60")
        orders = [order(f"{P}-e-202612221000L", "buy", "675.02", "2026-12-22T15:00:00.123456789Z",
                        "2026-12-22T15:00:00.400Z", legs=[stop_leg]),
                  order(f"{P}-x-k-1", "sell", "675.50", "2026-12-22T15:30:00Z", "2026-12-22T15:30:00.2Z"),
                  order("someone-else", "buy", "1", "2026-12-22T15:00:00Z", "2026-12-22T15:00:01Z"),
                  order(f"{P}-e-202612221100S", "sell", None, "2026-12-22T16:00:00Z", None, status="canceled", qty="0")]
        quotes = {"2026-12-22T15:00": (675.00, 675.02), "2026-12-22T15:30": (675.50, 675.52),
                  "2026-12-22T15:20": (674.52, 674.54)}

        def quote_at(sym, t):
            return quotes[t.strftime("%Y-%m-%dT%H:%M")]

        def bar_open_at(sym, t):
            return {"2026-12-22T15:00": 675.00, "2026-12-22T15:30": 675.55}[t.strftime("%Y-%m-%dT%H:%M")]

        rows = fills.audit(orders, P, quote_at, bar_open_at)
        self.assertEqual([r["kind"] for r in rows], ["entry", "stop", "exit"])
        e, s, x = rows
        self.assertAlmostEqual(e["vs_mid_bps"], (675.02 / 675.01 - 1) * 1e4, places=3)   # paid half the spread
        self.assertAlmostEqual(e["vs_touch_bps"], 0.0, places=3)
        self.assertAlmostEqual(e["vs_bar_open_bps"], (675.02 / 675.00 - 1) * 1e4, places=3)
        self.assertAlmostEqual(e["latency_s"], 0.277, places=3)
        self.assertAlmostEqual(s["vs_stop_bps"], -(674.50 / 674.60 - 1) * 1e4, places=3)      # sold below the stop: worse
        self.assertGreater(s["vs_stop_bps"], 0)
        self.assertIsNone(s["latency_s"])
        self.assertAlmostEqual(x["vs_touch_bps"], 0.0, places=3)                             # sold at the bid
        self.assertGreater(x["vs_bar_open_bps"], 0)                                          # sold below the open: worse than the backtest
        summ = fills.summarize(rows)
        self.assertEqual(summ["orders"], 3)
        self.assertEqual(summ["vs_mid_bps"]["n"], 3)
        self.assertIn("model_check", summ)

    def one(self, **k):
        o = {**order(f"{P}-e-1", "buy", "675.02", "2026-12-22T15:00:00Z", "2026-12-22T15:00:01Z"), "qty": "7", **k}
        return fills.audit([o], P, lambda *a: (675.0, 675.02), lambda *a: 675.0)

    def test_an_unknown_side_is_refused_not_a_sale(self):
        self.assertEqual([self.one(side=s)[0]["vs_touch_bps"] > 0 for s in ("sell", "sell_short")], [False, False])
        for side in ("BUY", "buy_to_cover", "", None):
            with self.assertRaises(ValueError):
                self.one(side=side)

    def test_a_quantity_or_price_that_is_not_one_is_refused(self):
        self.assertEqual([len(self.one(filled_qty=q)) for q in (None, "", 0, 0.0, "0", "0.00", "7", 7)], [0, 0, 0, 0, 0, 0, 1, 1])
        for k in ({"filled_qty": "nan"}, {"filled_qty": "-7"}, {"filled_qty": "x"}, {"filled_qty": True}, {"filled_qty": "8"}, {"qty": "0"}, {"filled_avg_price": "0"},
                  {"filled_avg_price": "-1"}, {"filled_avg_price": "inf"}, {"filled_avg_price": None}, {"type": "stop", "stop_price": "nan"}):
            with self.assertRaises(ValueError, msg=k) as e:
                self.one(**k)
            self.assertNotRegex(str(e.exception), r"\d")                # the log is public
        with self.assertRaises(ValueError):
            fills.audit([order(f"{P}-e-1", "buy", "675.02", "2026-12-22T15:00:00Z", None)], P, lambda *a: (0.0, 675.02), lambda *a: None)

    def test_a_target_is_not_a_stop(self):
        leg = lambda cid, typ, **k: {**order(cid, "sell", "680", "2026-12-22T15:00:00Z", "2026-12-22T15:20:00Z", typ=typ), **k}  # noqa: E731
        legs = [leg("a", "limit"), leg("b", "stop", stop_price="674"), leg("c", "trailing_stop"), leg(f"{P}-x-1-0", "limit"), leg("d", "odd")]
        rows = fills.audit([order(f"{P}-e-1", "buy", "675.02", "2026-12-22T15:00:00Z", "2026-12-22T15:00:01Z", legs=legs)], P, lambda *a: (675.0, 675.02), lambda *a: 675.0)
        self.assertEqual([r["kind"] for r in rows], ["entry", "target", "stop", "stop", "exit", "other"])
        t = rows[1]
        self.assertTrue(t["latency_s"] is None and "bar_open" not in t and "timing_bps" not in t and "vs_stop_bps" not in t)
        self.assertEqual(fills.calibrate(rows)["fills"], 2)

    def test_an_error_on_github_names_only_its_kind_and_place(self):
        def breaks():
            raise RuntimeError("7 shares at 663.5")
        for github in ("true", ""):
            err = io.StringIO()
            with mock.patch.dict("os.environ", {"GITHUB_ACTIONS": github}), contextlib.redirect_stderr(err):
                if github:
                    self.assertEqual(fills.quiet(breaks), 1)
                    self.assertRegex(err.getvalue(), r"^failed: RuntimeError at test_fills.py:\d+\n$")
                else:
                    with self.assertRaises(RuntimeError):
                        fills.quiet(breaks)

    def test_client_refuses_everything_but_get(self):
        calls = []
        http = fills.read_only(lambda m, u, h, b=None: calls.append(m) or (200, {}))
        http("GET", "u", {})
        with self.assertRaises(PermissionError):
            http("POST", "u", {}, {"symbol": "QQQ"})
        with self.assertRaises(PermissionError):
            http("DELETE", "u", {})
        self.assertEqual(calls, ["GET"])

    def test_nanosecond_timestamps(self):
        self.assertEqual(fills._ts("2026-12-22T15:00:00.123456789Z"),
                         datetime(2026, 12, 22, 15, 0, 0, 123456, tzinfo=timezone.utc))



class Decomposition(unittest.TestCase):
    def row(self, kind, side, px, bid, ask, op):
        sgn = 1 if side == "buy" else -1
        r = {"kind": kind, "side": side, "quote_bid": bid, "quote_ask": ask, "bar_open": op,
             "vs_touch_bps": sgn * (px / (ask if sgn > 0 else bid) - 1) * 1e4,
             "vs_bar_open_bps": sgn * (px / op - 1) * 1e4}
        r.update(fills.decompose(r, sgn))
        return r

    def test_parts_add_up_to_the_move_from_the_bar_open(self):
        r = self.row("entry", "buy", 100.03, 100.00, 100.02, 99.95)       # open 99.95, mid 100.01, ask 100.02
        self.assertAlmostEqual(r["timing_bps"], (100.01 / 99.95 - 1) * 1e4, places=3)
        self.assertAlmostEqual(r["half_spread_bps"], 0.01 / 100.01 * 1e4, places=3)
        self.assertAlmostEqual(r["slippage_bps"], (100.03 / 100.02 - 1) * 1e4, places=3)
        self.assertAlmostEqual(r["timing_bps"] + r["half_spread_bps"] + r["slippage_bps"], r["vs_bar_open_bps"], delta=0.01)

    def test_paper_fill_better_than_the_touch_is_not_counted_as_an_advantage(self):
        """Exit on 2026-12-22 bought 1.4 bps under the ask: paper simulation, not the market."""
        r = self.row("exit", "buy", 100.00, 100.00, 100.02, 99.99)
        self.assertTrue(r["paper_improvement"])
        self.assertEqual(r["slippage_bps"], 0.0)
        self.assertGreater(r["half_spread_bps"], 0)                       # timing and spread need no paper fill
        self.assertNotIn("timing_bps", fills.decompose({"kind": "stop", "quote_bid": 1, "quote_ask": 2}, 1))

    def test_calibration_stages_and_splits(self):
        import random
        rnd = random.Random(1)
        rows = []
        for i in range(57):
            side = "buy" if i % 2 else "sell"
            sg = 1 if side == "buy" else -1
            op = 100.0
            mid = op * (1 + sg * rnd.gauss(1.5, 3) / 1e4)
            rows.append(self.row("entry", side, mid + sg * 0.01, mid - 0.01, mid + 0.01, op))
            rows.append(self.row("exit", "sell" if side == "buy" else "buy", op, op - 0.01, op + 0.01, op))
        c = fills.calibrate(rows[:38])
        self.assertEqual((c["round_trips"], c["stage"]), (19, 0))
        self.assertIn("assumption kept", c["status"])
        self.assertNotIn("measured_timing_bps", c)
        c = fills.calibrate(rows[:40])
        self.assertEqual((c["stage"], c["status"]), (20, "preliminary"))
        self.assertIn("measured_timing_ci95", c)
        c = fills.calibrate(rows)
        self.assertEqual((c["round_trips"], c["stage"], c["status"]), (57, 50, "re-evaluated at 50"))
        for g in ("all", "entry", "exit", "buy", "sell"):
            for k in ("mean", "median", "p95", "p99"):
                self.assertIn(k, c["timing_bps"][g])
        self.assertGreater(c["timing_bps"]["entry"]["mean"], c["timing_bps"]["exit"]["mean"])
        self.assertLessEqual(c["timing_bps"]["entry"]["p95"], c["timing_bps"]["entry"]["p99"])

    def test_percentile(self):
        self.assertEqual(fills.pct([1, 2, 3, 4, 5], 0.5), 3)
        self.assertAlmostEqual(fills.pct(list(range(101)), 0.95), 95)
        self.assertEqual(fills.pct([7], 0.99), 7)


class BarsEnd(unittest.TestCase):
    def test_bar_request_stays_outside_the_free_plan_delay(self):
        """Run 51183251870: asking for bars up to 21:00 New York at 22:10 UTC got HTTP 403."""
        from datetime import datetime, timedelta, timezone
        from trading.fills import bars_end
        start = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 22, 22, 10, tzinfo=timezone.utc)
        self.assertEqual(bars_end(start, now), now - timedelta(minutes=16))
        later = datetime(2026, 12, 24, tzinfo=timezone.utc)
        self.assertEqual(bars_end(start, later), start + timedelta(hours=17))


class StandardLibraryOnly(unittest.TestCase):
    def test_audit_imports_without_numpy(self):
        """The workflow installs nothing: run 51182104786 failed on a numpy import."""
        import subprocess, sys
        code = ("import sys; sys.modules['numpy'] = None; sys.modules['pandas'] = None; "
                "import trading.fills")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
