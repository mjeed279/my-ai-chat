"""Operational failure scenarios for the paper runner (round 11, point 10), on the simulated
Alpaca of test_paper. Each scenario names what fails and what must still hold. The full
matrix, including the scenarios covered in test_paper, is in cloudflare/paper-watchdog/SCENARIOS.md."""
import unittest

from tests.trading.test_paper import calls, first, history, hold, kinds, make, utc


class LateAndRepeatedStarts(unittest.TestCase):
    def test_runner_dies_with_a_position_and_the_next_start_comes_late_near_the_close(self):
        """GitHub schedules nothing for hours after a run ends with a position open (2026-12-22
        had no start from 13:07 to 19:07 UTC). The broker's stop protects it meanwhile; a start
        at 15:45, the watchdog's last window, still closes it before the day stop expires."""
        r1, b, clock, data = make(utc(9, 40), today_path=hold)
        r1.run(max_minutes=40)                                    # dies at 10:20, long, stop working
        self.assertTrue(b.position("QQQ"))
        self.assertEqual(len(calls(b, "entry")), 1)
        clock.t = utc(15, 45)
        r2, _, _, _ = make(None, broker=b, data=data)
        r2.run(max_minutes=60)
        self.assertIsNone(b.position("QQQ"))                      # flat before the close
        self.assertEqual(len(calls(b, "entry")), 1)               # no re-entry from the replayed signals
        self.assertFalse(calls(b, "stop"))                        # its stop leg was enough: none added
        self.assertEqual(kinds(r2)[-1], "session_end")
        self.assertFalse([o for o in b.orders_ if o["status"] in ("new", "accepted", "held")
                          and str(o["client_order_id"]).startswith("t-")])   # nothing of ours left working

    def test_start_after_the_flatten_time_flattens_at_once(self):
        r1, b, clock, data = make(utc(9, 40), today_path=hold)
        r1.run(max_minutes=40)
        clock.t = utc(15, 57)
        r2, _, _, _ = make(None, broker=b, data=data)
        r2.run(max_minutes=10)
        self.assertIsNone(b.position("QQQ"))
        self.assertIn("flatten", kinds(r2))

    def test_two_starts_back_to_back_send_each_order_once(self):
        """The watchdog and GitHub's schedule both start a run; GitHub queues the second behind
        the first, which then continues the same session: one entry, one exit, ids unchanged."""
        r1, b, clock, data = make(utc(9, 40))
        r1.run(max_minutes=25)                                    # 10:05, entered at 10:00
        r2, _, _, _ = make(None, broker=b, data=data)
        r2.run(max_minutes=10)                                    # 10:15
        r3, _, _, _ = make(None, broker=b, data=data)
        r3.run(max_minutes=400)
        self.assertEqual([c[-1] for c in calls(b, "entry")], ["t-e-202601200959L"])
        self.assertEqual(len(calls(b, "exit")), 1)
        self.assertEqual(first(r3, "book")["trades_today"], 1)
        self.assertIsNone(b.position("QQQ"))


class DataAndGitHubOutages(unittest.TestCase):
    def test_market_data_down_for_the_whole_session_sends_no_entry(self):
        r, b, _, _ = make(utc(9, 40), data=history(), avail_delay=10_000)
        r.run(max_minutes=400)
        self.assertFalse(calls(b, "entry"))
        self.assertIsNone(b.position("QQQ"))

    def test_github_unreadable_all_day_with_a_position_still_exits_and_ends_flat(self):
        r1, b, clock, data = make(utc(9, 40), today_path=hold)
        r1.run(max_minutes=40)

        def down():
            raise RuntimeError("GET api.github.com -> 503")
        r2, _, _, _ = make(None, broker=b, data=data, control=down)
        r2.run(max_minutes=400)
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(len(calls(b, "entry")), 1)


if __name__ == "__main__":
    unittest.main()
