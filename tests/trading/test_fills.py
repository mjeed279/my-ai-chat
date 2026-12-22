import unittest
from datetime import datetime, timezone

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
                  order(f"{P}-e-202612221100S", "sell", None, "2026-12-22T16:00:00Z", None, status="canceled")]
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
