import json
import unittest
from datetime import date, datetime, timedelta, timezone

from trading.backtest import Backtester
from trading.guard import LiveTradingBlocked
from trading.models import Bar
from trading.paper import AlpacaPaper, Runner
from trading.risk import RiskLimits
from trading.strategies.noise import NoiseBoundaryMomentum

TODAY = date(2026, 1, 20)            # winter: New York = UTC-5
CFG = {"enabled": True, "symbol": "QQQ", "strategy": "noise_momentum", "allow_short": True,
       "equity_cap": 20000, "client_prefix": "t", "max_lateness_s": 45, "warmup_days": 35}


def session(d, path, symbol="QQQ"):
    t0 = datetime.combine(d, datetime.min.time()).replace(hour=9, minute=30)
    out, prev = [], path(0)
    for m in range(390):
        c = path(m)
        out.append(Bar(symbol, t0 + timedelta(minutes=m), prev, max(prev, c) + .01, min(prev, c) - .01, c, 1000))
        prev = c
    return out


def quiet(m):
    return 100.0 if m == 0 else 100.0 + (0.2 if (m // 30) % 2 == 0 else -0.2)


def breakout(m):     # above the boundary at 10:00 and 10:30, back inside at 11:00 without touching the stop
    return 100.0 if m < 29 else (100.7 if m < 89 else 100.3)


def history(today_path=breakout):
    bars = []
    for n in range(15, 0, -1):
        bars += session(TODAY - timedelta(days=n), quiet)
    return bars + session(TODAY, today_path)


def utc(h, m, s=0):  # New York wall time today -> UTC
    return datetime(TODAY.year, TODAY.month, TODAY.day, h + 5, m, s, tzinfo=timezone.utc)


class Clock:
    def __init__(self, start):
        self.t, self.extra = start, {}

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)
        for when, delay in list(self.extra.items()):
            if self.t >= when:
                self.t += timedelta(seconds=delay)
                del self.extra[when]


class FakeBroker:
    """Fills market orders at the last completed bar's close; the stop leg triggers when a
    completed bar trades through it (the broker-side stop, independent of the runner)."""

    def __init__(self, clock, bars, is_open=True, stop_leg=True, closable=True):
        self.clock_, self.bars, self.is_open = clock, bars, is_open
        self.stop_leg, self.closable = stop_leg, closable
        self.pos, self.orders, self.calls, self.n = None, [], [], 0
        self.equity = 100000.0
        self.done = {}

    def _last(self):
        t = self.clock_.now().astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None)
        past = [b for b in self.bars if b.ts + timedelta(minutes=1) <= t]
        return past[-1] if past else self.bars[0]

    def tick(self):          # broker-side stop, checked on every completed bar
        if self.pos and self.orders:
            st, qty = float(self.orders[0]["stop_price"]), int(self.pos["qty"])
            for b in self.bars:
                if self.pos and b.ts > self.pos["since"] and b.ts + timedelta(minutes=1) <= \
                        self.clock_.now().astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None):
                    if (qty > 0 and b.low <= st) or (qty < 0 and b.high >= st):
                        self.calls.append(("stop_fill", b.ts, st))
                        self.pos, self.orders = None, []

    def clock(self):
        return {"is_open": self.is_open, "next_open": "2026-01-21T09:30:00-05:00",
                "next_close": "2026-01-20T16:00:00-05:00"}

    def account(self):
        return {"equity": str(self.equity), "last_equity": "100000", "status": "ACTIVE"}

    def position(self, symbol):
        self.tick()
        return self.pos

    def open_orders(self, symbol):
        return list(self.orders)

    def order(self, oid):
        return self.done[oid]

    def cancel(self, oid):
        self.calls.append(("cancel", oid))
        self.orders = [o for o in self.orders if o["id"] != oid]

    def submit_entry(self, symbol, qty, side, stop, cid):
        self.n += 1
        px = self._last().close
        self.calls.append(("entry", self.clock_.now(), qty, side, round(stop, 2), cid))
        self.pos = {"qty": str(qty * side), "avg_entry_price": str(px), "current_price": str(px), "since": self._last().ts}
        leg = {"id": f"stop-{self.n}", "type": "stop", "stop_price": f"{stop:.2f}", "status": "new"}
        if self.stop_leg:
            self.orders.append(leg)
        oid = f"o{self.n}"
        self.done[oid] = {"id": oid, "status": "filled", "filled_avg_price": str(px + 0.01 * side),
                          "filled_at": "x", "legs": [leg] if self.stop_leg else []}
        return {"id": oid}

    def close(self, symbol):
        if self.orders:
            raise RuntimeError("insufficient qty available")
        self.calls.append(("close", self.clock_.now()))
        if self.closable:
            self.pos = None
        oid = f"c{self.n}"
        self.done[oid] = {"id": oid, "status": "filled", "filled_avg_price": str(self._last().close)}
        return {"id": oid}


def make(start, today_path=breakout, cfg=CFG, avail_delay=0, kill_fn=None, **kw):
    clock = Clock(start)
    data = history(today_path)

    def bars_fn(sym, s, e):
        lo = s.astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None)
        hi = e.astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None)
        return [b for b in data if lo <= b.ts and b.ts + timedelta(minutes=1, seconds=avail_delay) <= hi]

    broker = FakeBroker(clock, data, **kw)
    lines = []
    r = Runner(cfg, broker, bars_fn, now_fn=clock.now, sleep_fn=clock.sleep, log=lines.append, kill_fn=kill_fn)
    return r, broker, clock, data


def kinds(r):
    return [e["kind"] for e in r.events]


class Session(unittest.TestCase):
    def test_full_day_entry_exit_and_flatten(self):
        r, b, clock, _ = make(utc(9, 40))
        r.run(max_minutes=400)
        entries = [c for c in b.calls if c[0] == "entry"]
        self.assertEqual(len(entries), 1)
        _, at, qty, side, stop, cid = entries[0]
        self.assertEqual(at, utc(10, 0, 2))                 # acted 2 s after the 9:59 bar closed
        self.assertEqual((side, stop), (1, 100.2))           # stop at max(open, previous close)
        self.assertEqual(qty, 49)                            # 25% of the 20k cap / 100.7
        self.assertTrue(cid.startswith("t-20260120-0959"))
        closes = [c for c in b.calls if c[0] == "close"]
        self.assertEqual(closes[0][1], utc(11, 0, 2))        # back inside at the 11:00 check
        self.assertIn(("cancel", "stop-1"), b.calls)         # stop leg cancelled before closing
        self.assertEqual(kinds(r)[-1], "session_end")
        self.assertIsNone(b.pos)

    def test_same_decisions_as_the_backtester(self):
        r, b, _, data = make(utc(9, 40))
        r.run(max_minutes=400)
        bt = Backtester(NoiseBoundaryMomentum(allow_short=True), RiskLimits(allow_short=True)).run(data)
        today = [t for t in bt.trades if t.entry_ts.date() == TODAY]
        self.assertEqual(len(today), 1)
        live_entry = [c for c in b.calls if c[0] == "entry"][0][1]
        live_exit = [c for c in b.calls if c[0] == "close"][0][1]
        local = lambda u: u.astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None, second=0)
        self.assertEqual(local(live_entry), today[0].entry_ts)   # fill bar = signal bar + 1 minute
        self.assertEqual(local(live_exit), today[0].exit_ts)

    def test_restart_replays_without_orders(self):
        r, b, _, _ = make(utc(10, 15))                     # the 10:00 breakout is already past
        r.run(max_minutes=400)
        entries = [c for c in b.calls if c[0] == "entry"]
        self.assertEqual(entries[0][1], utc(10, 30, 2))    # first live check, not the replayed one
        self.assertEqual(kinds(r)[:2], ["account", "warm_up"])

    def test_late_signal_is_dropped_as_stale(self):
        r, b, clock, _ = make(utc(9, 40))
        clock.extra[utc(10, 0, 2)] = 60                    # the runner wakes a minute late
        r.run(max_minutes=400)
        rej = [e for e in r.events if e["kind"] == "reject"]
        self.assertEqual(rej[0]["reason"], "stale_live")
        self.assertEqual([c for c in b.calls if c[0] == "entry"][0][1], utc(10, 30, 2))

    def test_flatten_before_close_with_open_position(self):
        r, b, _, _ = make(utc(9, 40), today_path=lambda m: 100.0 if m < 29 else 100.7)
        r.run(max_minutes=400)
        last_close = [c for c in b.calls if c[0] == "close"][-1][1]
        self.assertEqual(last_close.astimezone(timezone(timedelta(hours=-5))).strftime("%H:%M"), "15:55")
        self.assertIsNone(b.pos)

    def test_handoff_leaves_the_server_stop_in_place(self):
        r, b, _, _ = make(utc(9, 40), today_path=lambda m: 100.0 if m < 29 else 100.7)
        r.run(max_minutes=60)
        self.assertEqual(kinds(r)[-1], "handoff")
        self.assertIsNotNone(b.pos)
        self.assertEqual(len(b.orders), 1)                 # stop still working on the server

    def test_disabled_and_closed_market(self):
        r, b, _, _ = make(utc(9, 40), cfg={**CFG, "enabled": False})
        r.run()
        self.assertEqual(kinds(r), ["disabled"])
        r, b, _, _ = make(utc(5, 0), is_open=False)
        r.run()
        self.assertEqual(kinds(r), ["account", "closed"])
        self.assertEqual(b.calls, [])


class Safety(unittest.TestCase):
    def test_slow_bars_are_polled_not_dropped(self):
        r, b, _, _ = make(utc(9, 40), avail_delay=13)      # IEX bar appears 13 s after its close
        r.run(max_minutes=400)
        e = [x for x in r.events if x["kind"] == "entry"][0]
        self.assertLess(e["late_s"], 20)
        self.assertNotIn("stale_live", [x.get("reason") for x in r.events])
        end = [x for x in r.events if x["kind"] == "session_end"][0]
        self.assertGreaterEqual(end["bar_delay_s_p50"], 13)
        self.assertLessEqual(end["bars_over_45s"], 1)     # only the bar that closed during start-up

    def test_bars_later_than_40s_are_stale(self):
        r, b, _, _ = make(utc(9, 40), avail_delay=50)
        r.run(max_minutes=400)
        self.assertFalse([c for c in b.calls if c[0] == "entry"])
        self.assertIn("stale_live", [x.get("reason") for x in r.events])

    def test_entry_logs_fill_slippage_and_timing(self):
        r, b, _, _ = make(utc(9, 40))
        r.run(max_minutes=400)
        e = [x for x in r.events if x["kind"] == "entry"][0]
        self.assertAlmostEqual(e["fill_price"], 100.71)
        self.assertAlmostEqual(e["slippage_bps_vs_signal_close"], 0.99, places=2)
        self.assertIn("fill_s", e)
        f = [x for x in r.events if x["kind"] == "flatten"][0]
        self.assertIsNotNone(f["fill_price"])

    def test_broker_side_stop_closes_without_the_runner(self):
        drop = lambda m: 100.0 if m < 29 else (100.7 if m < 45 else 99.0)   # through the 100.2 stop at 10:15
        r, b, _, _ = make(utc(9, 40), today_path=drop)
        r.run(max_minutes=400)
        seq = [c[0] for c in b.calls if c[0] != "cancel"]
        self.assertEqual(seq[:2], ["entry", "stop_fill"])                # the broker closed it, not the runner
        self.assertNotIn("close", seq[:seq.index("stop_fill")])
        self.assertIsNone(b.pos)

    def test_missing_stop_leg_is_closed_at_once(self):
        r, b, _, _ = make(utc(9, 40), stop_leg=False)
        r.run(max_minutes=400)
        self.assertIn("unprotected", kinds(r))
        self.assertEqual([c[0] for c in b.calls][:2], ["entry", "close"])

    def test_failed_flatten_is_loud(self):
        r, b, _, _ = make(utc(9, 40), closable=False)
        r.run(max_minutes=400)
        self.assertIn("flatten_failed", kinds(r))
        self.assertTrue(r.failed)

    def test_daily_loss_limit_on_risk_equity(self):
        r, b, clock, _ = make(utc(9, 40))
        b.equity = 100000 - 250          # $250 down = 1.25% of the 20k cap: over the 1% limit
        r.run(max_minutes=400)
        self.assertIn("risk_halt", kinds(r))
        self.assertFalse([c for c in b.calls if c[0] == "entry"])
        self.assertEqual(r.risk.day_start, 20000)

    def test_small_loss_on_a_large_account_still_counts(self):
        r, b, _, _ = make(utc(9, 40))
        b.equity = 99900
        self.assertEqual(r._equity(), 19900)            # not min(99900, 20000) = 20000

    def test_emergency_stop_within_a_minute(self):
        clock_box = {}
        r, b, clock, _ = make(utc(9, 40), today_path=lambda m: 100.0 if m < 29 else 100.7,
                              kill_fn=lambda: clock_box["c"].now() >= utc(10, 45))
        clock_box["c"] = clock
        r.run(max_minutes=400)
        self.assertIn("emergency_stop", kinds(r))
        stop_at = [x for x in r.events if x["kind"] == "emergency_stop"][0]["t"]
        self.assertTrue(stop_at.startswith("2026-01-20T15:45") or stop_at.startswith("2026-01-20T15:46"))
        self.assertIsNone(b.pos)
        self.assertNotIn("session_end", kinds(r))

    def test_unreadable_kill_switch_does_not_stop(self):
        def boom():
            raise RuntimeError("rate limited")
        r, b, _, _ = make(utc(9, 40), kill_fn=boom)
        r.run(max_minutes=400)
        self.assertIn("kill_check_error", kinds(r))
        self.assertIn("session_end", kinds(r))


class Broker(unittest.TestCase):
    def test_github_kill_switch(self):
        from trading.paper import github_kill_switch
        seen = []
        http = lambda m, u, h, b: (seen.append((u, h)) or (200, {"enabled": False}))
        self.assertTrue(github_kill_switch("o/r", "tok", http=http))
        self.assertIn("contents/trading/paper.json?ref=main", seen[0][0])
        self.assertFalse(github_kill_switch("o/r", "tok", http=lambda *a: (200, {"enabled": True})))
        with self.assertRaises(RuntimeError):
            github_kill_switch("o/r", "tok", http=lambda *a: (403, {}))

    def test_broker_check_confirms_stop_leg_and_cancel(self):
        from trading.paper import broker_check
        state = {}

        class B:
            def clock(self): return {"is_open": False}
            def submit_entry(self, *a): state["o"] = {"id": "1", "status": "accepted", "order_class": "oto",
                                                       "legs": [{"type": "stop", "stop_price": "450", "status": "held"}]}; return state["o"]
            def order(self, oid): return state["o"]
            def cancel(self, oid): state["o"] = {**state["o"], "status": "canceled"}
            def open_orders(self, s): return []
            def position(self, s): return None

        lines = []
        self.assertTrue(broker_check(B(), "QQQ", 500.0, log=lines.append, sleep=lambda s: None))
        self.assertTrue(json.loads(lines[0])["ok"])


    def test_refuses_live_endpoint_and_live_keys(self):
        with self.assertRaises(LiveTradingBlocked):
            AlpacaPaper("PKX", "s", base="https://api.alpaca.markets")
        with self.assertRaises(LiveTradingBlocked):
            AlpacaPaper("AKLIVE", "s")

    def test_entry_is_an_oto_market_order_with_a_stop(self):
        sent = []

        def http(method, url, headers, body):
            sent.append((method, url, body))
            return 200, {"id": "1"}

        AlpacaPaper("PKX", "s", http=http).submit_entry("QQQ", 7, -1, 512.345, "t-1")
        method, url, body = sent[0]
        self.assertEqual((method, url), ("POST", "https://paper-api.alpaca.markets/v2/orders"))
        self.assertEqual(body["order_class"], "oto")
        self.assertEqual((body["side"], body["qty"], body["type"]), ("sell", "7", "market"))
        self.assertEqual(body["stop_loss"], {"stop_price": "512.35"})

    def test_missing_position_is_none(self):
        AlpacaPaper("PKX", "s", http=lambda *a: (404, {"message": "position does not exist"})).position("QQQ")

    def test_config_is_paper_measurement(self):
        with open("trading/paper.json", encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual(cfg["symbol"], "QQQ")
        self.assertLessEqual(cfg["equity_cap"], 20000)


if __name__ == "__main__":
    unittest.main()
