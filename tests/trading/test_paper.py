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
    def __init__(self, clock, bars, is_open=True):
        self.clock_, self.bars, self.is_open = clock, bars, is_open
        self.pos, self.orders, self.calls = None, [], []

    def clock(self):
        return {"is_open": self.is_open, "next_open": "2026-01-21T09:30:00-05:00",
                "next_close": "2026-01-20T16:00:00-05:00"}

    def account(self):
        return {"equity": "100000", "last_equity": "100000", "status": "ACTIVE"}

    def position(self, symbol):
        return self.pos

    def open_orders(self, symbol):
        return list(self.orders)

    def cancel(self, oid):
        self.calls.append(("cancel", oid))
        self.orders = [o for o in self.orders if o["id"] != oid]

    def submit_entry(self, symbol, qty, side, stop, cid):
        self.calls.append(("entry", self.clock_.now(), qty, side, round(stop, 2), cid))
        self.pos = {"qty": str(qty * side), "avg_entry_price": "100.7"}
        self.orders.append({"id": f"stop-{len(self.calls)}", "type": "stop", "stop_price": f"{stop:.2f}"})
        return {"id": "o" + cid}

    def close(self, symbol):
        if self.orders:
            raise RuntimeError("insufficient qty available")
        self.calls.append(("close", self.clock_.now()))
        self.pos = None


def make(start, today_path=breakout, cfg=CFG, **kw):
    clock = Clock(start)
    data = history(today_path)

    def bars_fn(sym, s, e):
        lo = s.astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None)
        hi = e.astimezone(timezone(timedelta(hours=-5))).replace(tzinfo=None)
        return [b for b in data if lo <= b.ts and b.ts + timedelta(minutes=1) <= hi]

    broker = FakeBroker(clock, data, **kw)
    lines = []
    r = Runner(cfg, broker, bars_fn, now_fn=clock.now, sleep_fn=clock.sleep, log=lines.append)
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
        self.assertEqual(at, utc(10, 0, 3))                 # acted 3 s after the 9:59 bar closed
        self.assertEqual((side, stop), (1, 100.2))           # stop at max(open, previous close)
        self.assertEqual(qty, 49)                            # 25% of the 20k cap / 100.7
        self.assertTrue(cid.startswith("t-20260120-0959"))
        closes = [c for c in b.calls if c[0] == "close"]
        self.assertEqual(closes[0][1], utc(11, 0, 3))        # back inside at the 11:00 check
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
        self.assertEqual(entries[0][1], utc(10, 30, 3))    # first live check, not the replayed one
        self.assertEqual(kinds(r)[:2], ["account", "warm_up"])

    def test_late_signal_is_dropped_as_stale(self):
        r, b, clock, _ = make(utc(9, 40))
        clock.extra[utc(10, 0, 3)] = 60                    # the runner wakes a minute late
        r.run(max_minutes=400)
        rej = [e for e in r.events if e["kind"] == "reject"]
        self.assertEqual(rej[0]["reason"], "stale_live")
        self.assertEqual([c for c in b.calls if c[0] == "entry"][0][1], utc(10, 30, 3))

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


class Broker(unittest.TestCase):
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
