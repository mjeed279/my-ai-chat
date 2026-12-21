"""Paper runner against a simulated Alpaca: nested OTO legs, partial fills, server-side
stops, foreign orders and positions in the same account, and a delayed exit for races."""
import json
import unittest
from datetime import date, datetime, timedelta, timezone

from trading.backtest import Backtester
from trading.guard import LiveTradingBlocked
from trading.models import Bar
from trading.paper import AlpacaPaper, Runner, broker_check, build_book, github_control
from trading.risk import RiskLimits
from trading.strategies.noise import NoiseBoundaryMomentum

TODAY = date(2026, 1, 20)            # winter: New York = UTC-5
ET = timezone(timedelta(hours=-5))
CFG = {"enabled": True, "symbol": "QQQ", "strategy": "noise_momentum", "allow_short": True,
       "equity_cap": 20000, "max_notional": 5000, "client_prefix": "t", "max_lateness_s": 45,
       "warmup_days": 35, "start_date": "2026-01-01"}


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


def hold(m):
    return 100.0 if m < 29 else 100.7


def history(today_path=breakout):
    bars = []
    for n in range(15, 0, -1):
        bars += session(TODAY - timedelta(days=n), quiet)
    return bars + session(TODAY, today_path)


def utc(h, m, s=0, d=TODAY):  # New York wall time -> UTC
    return datetime(d.year, d.month, d.day, h, m, s, tzinfo=ET).astimezone(timezone.utc)


def iso(t):
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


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


class FakeAlpaca:
    def __init__(self, clock, bars, is_open=True, stop_leg=True, partial=None, exit_fail=False,
                 exit_delay=0, foreign_qty=0):
        self.c, self.bars, self.is_open = clock, bars, is_open
        self.stop_leg, self.partial, self.exit_fail, self.exit_delay = stop_leg, partial, exit_fail, exit_delay
        self.orders_, self.n, self.log = [], 0, []
        if foreign_qty:
            self._add(dict(client_order_id="someone-else-1", side="buy", type="market", qty=str(foreign_qty),
                           filled_qty=str(foreign_qty), filled_avg_price="100", status="filled",
                           filled_at=iso(utc(9, 31))))
        self.foreign_open = self._add(dict(client_order_id="someone-else-limit", side="buy", type="limit",
                                           qty="1", filled_qty="0", status="new"))

    # helpers
    def _add(self, o, parent=None):
        self.n += 1
        o = {"id": f"id{self.n}", "symbol": "QQQ", "submitted_at": iso(self.c.now()), "legs": None, **o}
        if parent is None:
            self.orders_.append(o)
        return o

    def _all(self):
        for o in self.orders_:
            yield o
            yield from (o.get("legs") or [])

    def _local_now(self):
        return self.c.now().astimezone(ET).replace(tzinfo=None)

    def _last(self):
        past = [b for b in self.bars if b.ts + timedelta(minutes=1) <= self._local_now()]
        return past[-1] if past else self.bars[0]

    def _fill(self, o, qty, px):
        o["filled_qty"] = str(int(float(o.get("filled_qty") or 0)) + qty)
        o["filled_avg_price"] = f"{px:.4f}"
        o["filled_at"] = iso(self.c.now())
        o["status"] = "filled" if int(o["filled_qty"]) == int(o["qty"]) else "partially_filled"

    def tick(self):
        now = self._local_now()
        for o in list(self._all()):
            if o["status"] not in ("new", "accepted", "held"):
                continue
            if o["type"] == "stop" and o.get("_live_from"):
                st = float(o["stop_price"])
                for b in self.bars:
                    if o["_live_from"] <= b.ts and b.ts + timedelta(minutes=1) <= now:
                        if (o["side"] == "sell" and b.low <= st) or (o["side"] == "buy" and b.high >= st):
                            self._fill(o, int(o["qty"]) - int(o.get("filled_qty") or 0), st)
                            self.log.append(("stop_fill", b.ts))
                            break
            if o["type"] == "market" and o.get("_fill_at") and self.c.now() >= o["_fill_at"]:
                self._fill(o, int(o["qty"]), self._last().close)

    def held_for_stops(self, side):
        return sum(int(o["qty"]) - int(o.get("filled_qty") or 0) for o in self._all()
                   if o["type"] == "stop" and o["side"] == side and o["status"] in ("new", "accepted", "held"))

    # API
    def clock(self):
        return {"is_open": self.is_open, "next_open": "2026-01-21T09:30:00-05:00",
                "next_close": "2026-01-20T16:00:00-05:00"}

    def account(self):
        return {"status": "ACTIVE", "equity": "100000", "last_equity": "100000"}

    def position(self, symbol):
        self.tick()
        q = sum((1 if o["side"] == "buy" else -1) * int(float(o.get("filled_qty") or 0)) for o in self._all())
        return {"qty": str(q), "avg_entry_price": "100", "current_price": str(self._last().close)} if q else None

    def orders(self, symbol, after):
        self.tick()
        return [o for o in self.orders_ if o["submitted_at"] >= after]

    def order(self, oid):
        self.tick()
        return next(o for o in self._all() if o["id"] == oid)

    def cancel(self, oid):
        o = self.order(oid)
        self.log.append(("cancel", o["client_order_id"]))
        if o["status"] in ("new", "accepted", "held", "partially_filled"):
            o["status"] = "canceled"

    def submit_entry(self, symbol, qty, side, stop, cid):
        px = self._last().close + 0.01 * side
        o = self._add(dict(client_order_id=cid, side="buy" if side > 0 else "sell", type="market", qty=str(qty),
                           filled_qty="0", status="new", order_class="oto"))
        self._fill(o, self.partial or qty, px)
        if self.partial:
            o["status"] = "partially_filled"
        if self.stop_leg:
            o["legs"] = [{"id": f"leg{self.n}", "client_order_id": f"uuid-{self.n}", "symbol": "QQQ",
                          "side": "sell" if side > 0 else "buy", "type": "stop", "qty": str(qty), "filled_qty": "0",
                          "stop_price": f"{stop:.2f}", "status": "new", "_live_from": self._last().ts + timedelta(minutes=1)}]
        self.log.append(("entry", self.c.now(), qty, side, round(stop, 2), cid))
        return o

    def submit_market(self, symbol, qty, side, cid):
        s = "buy" if side > 0 else "sell"
        if self.exit_fail:
            raise RuntimeError("POST /v2/orders -> 403: simulated failure")
        pos = int(float((self.position(symbol) or {}).get("qty", 0)))
        if (s == "sell" and pos > 0 and self.held_for_stops("sell") > pos - qty) or \
           (s == "buy" and pos < 0 and self.held_for_stops("buy") > -pos - qty):
            raise RuntimeError("POST /v2/orders -> 403: insufficient qty available")
        o = self._add(dict(client_order_id=cid, side=s, type="market", qty=str(qty), filled_qty="0", status="new"))
        self.log.append(("exit", self.c.now(), qty, side, cid))
        if self.exit_delay:
            o["_fill_at"] = self.c.now() + timedelta(seconds=self.exit_delay)
        else:
            self._fill(o, qty, self._last().close)
        return o

    def submit_stop(self, symbol, qty, side, stop, cid):
        o = self._add(dict(client_order_id=cid, side="buy" if side > 0 else "sell", type="stop", qty=str(qty),
                           filled_qty="0", stop_price=f"{stop:.2f}", status="new",
                           _live_from=self._last().ts + timedelta(minutes=1)))
        self.log.append(("stop", qty, round(stop, 2), cid))
        return o


def make(start, today_path=breakout, cfg=CFG, avail_delay=0, control=None, data=None, broker=None, **kw):
    clock = broker.c if broker else Clock(start)
    data = data or history(today_path)

    def bars_fn(sym, s, e):
        lo = s.astimezone(ET).replace(tzinfo=None)
        hi = e.astimezone(ET).replace(tzinfo=None)
        return [b for b in data if lo <= b.ts and b.ts + timedelta(minutes=1, seconds=avail_delay) <= hi]

    broker = broker or FakeAlpaca(clock, data, **kw)
    r = Runner(cfg, broker, bars_fn, now_fn=clock.now, sleep_fn=clock.sleep, log=lambda line: None, control_fn=control)
    return r, broker, clock, data


def kinds(r):
    return [e["kind"] for e in r.events]


def calls(b, kind):
    return [c for c in b.log if c[0] == kind]


def preload(b, fills):
    """Our own past round trips: (entry_time_utc, side, qty, entry_px, exit_px)."""
    for t, side, qty, px_in, px_out in fills:
        b.orders_.append({"id": f"pre{len(b.orders_)}", "symbol": "QQQ", "client_order_id": f"t-e-pre{len(b.orders_)}",
                          "side": "buy" if side > 0 else "sell", "type": "market", "qty": str(qty), "filled_qty": str(qty),
                          "filled_avg_price": str(px_in), "filled_at": iso(t), "status": "filled", "submitted_at": iso(t),
                          "legs": [{"id": f"pl{len(b.orders_)}", "client_order_id": "u", "symbol": "QQQ", "type": "stop",
                                    "side": "sell" if side > 0 else "buy", "qty": str(qty), "filled_qty": "0",
                                    "stop_price": "1", "status": "canceled"}]})
        t2 = t + timedelta(minutes=30)
        b.orders_.append({"id": f"prx{len(b.orders_)}", "symbol": "QQQ", "client_order_id": f"t-x-pre{len(b.orders_)}",
                          "side": "sell" if side > 0 else "buy", "type": "market", "qty": str(qty), "filled_qty": str(qty),
                          "filled_avg_price": str(px_out), "filled_at": iso(t2), "status": "filled",
                          "submitted_at": iso(t2), "legs": None})


class Session(unittest.TestCase):
    def test_full_day_entry_exit_flat(self):
        r, b, _, _ = make(utc(9, 40))
        r.run(max_minutes=400)
        (_, at, qty, side, stop, cid), = calls(b, "entry")
        self.assertEqual((at, side, stop), (utc(10, 0, 2), 1, 100.2))
        self.assertEqual(qty, 49)                           # 5000 $ / 100.7
        self.assertTrue(cid.startswith("t-e-"))
        self.assertEqual(calls(b, "exit")[0][1], utc(11, 0, 2))
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(kinds(r)[-1], "session_end")
        self.assertFalse(r.failed)

    def test_same_minutes_as_the_backtester(self):
        r, b, _, data = make(utc(9, 40))
        r.run(max_minutes=400)
        bt = Backtester(NoiseBoundaryMomentum(allow_short=True), RiskLimits(allow_short=True)).run(data)
        (t,) = [t for t in bt.trades if t.entry_ts.date() == TODAY]
        local = lambda u: u.astimezone(ET).replace(tzinfo=None, second=0)
        self.assertEqual(local(calls(b, "entry")[0][1]), t.entry_ts)
        self.assertEqual(local(calls(b, "exit")[0][1]), t.exit_ts)

    def test_restart_replays_without_orders(self):
        r, b, _, _ = make(utc(10, 15))
        r.run(max_minutes=400)
        self.assertEqual(calls(b, "entry")[0][1], utc(10, 30, 2))

    def test_handoff_keeps_state_across_runs(self):
        r1, b, clock, data = make(utc(9, 40))
        r1.run(max_minutes=40)                             # ends 10:20 with the position open
        self.assertEqual(kinds(r1)[-1], "handoff")
        self.assertTrue(b.position("QQQ"))
        r2, _, _, _ = make(None, broker=b, data=data)
        r2.run(max_minutes=400)
        book = [e for e in r2.events if e["kind"] == "book"][0]
        self.assertEqual((book["qty"], book["trades_today"]), (49, 1))  # rebuilt from Alpaca, not memory
        self.assertEqual(len(calls(b, "entry")), 1)        # no second entry at 10:30: already long
        self.assertEqual(calls(b, "exit")[0][1], utc(11, 0, 2))


class Timing(unittest.TestCase):
    def test_late_entry_is_stale_but_late_exit_still_exits(self):
        r, b, clock, _ = make(utc(9, 40))
        clock.extra[utc(10, 0, 2)] = 60
        clock.extra[utc(11, 0, 2)] = 60
        r.run(max_minutes=400)
        self.assertIn("stale_live", [e.get("reason") for e in r.events])
        self.assertEqual(calls(b, "entry")[0][1], utc(10, 30, 2))   # the 10:30 check, on time
        self.assertTrue(utc(11, 0, 50) < calls(b, "exit")[0][1] < utc(11, 5))  # the late 11:00 exit, not end of day
        self.assertIsNone(b.position("QQQ"))

    def test_slow_bars_are_polled(self):
        r, b, _, _ = make(utc(9, 40), avail_delay=13)
        r.run(max_minutes=400)
        e = [x for x in r.events if x["kind"] == "entry"][0]
        self.assertLess(e["late_s"], 20)
        end = [x for x in r.events if x["kind"] == "session_end"][0]
        self.assertGreaterEqual(end["bar_delay_s_p50"], 13)

    def test_bars_after_40s_are_stale(self):
        r, b, _, _ = make(utc(9, 40), avail_delay=50)
        r.run(max_minutes=400)
        self.assertFalse(calls(b, "entry"))


class Protection(unittest.TestCase):
    def test_broker_stop_closes_without_the_runner(self):
        drop = lambda m: 100.0 if m < 29 else (100.7 if m < 45 else 99.0)
        r, b, _, _ = make(utc(9, 40), today_path=drop)
        r.run(max_minutes=400)
        self.assertTrue(calls(b, "stop_fill"))
        first_stop = b.log.index(calls(b, "stop_fill")[0])
        self.assertFalse([c for c in b.log[:first_stop] if c[0] == "exit"])

    def test_missing_stop_leg_is_replaced(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, stop_leg=False)
        r.run(max_minutes=60)
        (_, qty, stop, cid), = calls(b, "stop")
        self.assertEqual((qty, stop), (49, 100.2))                    # the signal's own stop
        self.assertTrue(cid.startswith("t-s-"))

    def test_partial_fill_gets_exact_protection(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, partial=20)
        r.run(max_minutes=60)
        e = [x for x in r.events if x["kind"] == "entry"][0]
        self.assertEqual((e["filled_qty"], e["status"]), (20, "partially_filled"))
        self.assertEqual(calls(b, "stop")[0][1:3], (20, 100.2))        # 20 shares, original stop
        self.assertEqual(b.held_for_stops("sell"), 20)

    def test_failed_exit_restores_protection_and_fails_the_job(self):
        r, b, _, _ = make(utc(9, 40), exit_fail=True)
        r.run(max_minutes=400)
        self.assertIn("flatten_failed", kinds(r))
        self.assertTrue(r.failed)
        self.assertTrue(b.position("QQQ"))
        self.assertEqual(b.held_for_stops("sell"), 49)                  # protected again

    def test_foreign_position_is_not_touched(self):
        r, b, _, _ = make(utc(9, 40), foreign_qty=10)
        r.run(max_minutes=400)
        self.assertIn("foreign_position", kinds(r))
        self.assertTrue(r.failed)
        self.assertFalse(calls(b, "entry") or calls(b, "exit"))
        self.assertEqual(int(b.position("QQQ")["qty"]), 10)

    def test_foreign_orders_are_never_cancelled(self):
        r, b, _, _ = make(utc(9, 40))
        r.run(max_minutes=400)
        self.assertEqual(b.foreign_open["status"], "new")
        self.assertFalse([c for c in calls(b, "cancel") if c[1].startswith("someone")])


class Risk(unittest.TestCase):
    def test_daily_loss_from_our_own_fills(self):
        r, b, _, _ = make(utc(9, 40))
        preload(b, [(utc(9, 31), 1, 50, 100.0, 95.0)])              # -250 $ today, 1.25% of 20k
        r.run(max_minutes=400)
        self.assertIn("risk_halt", kinds(r))
        self.assertFalse(calls(b, "entry"))

    def test_drawdown_persists_across_days(self):
        r, b, _, _ = make(utc(9, 40))
        preload(b, [(utc(10, 0, d=TODAY - timedelta(days=2)), 1, 300, 100.0, 105.0),   # +1500 peak
                    (utc(10, 0, d=TODAY - timedelta(days=1)), 1, 300, 100.0, 96.0)])   # -1200
        bk = r.book()
        self.assertEqual((round(bk.peak), round(bk.pnl_day_start)), (1500, 300))
        r.run(max_minutes=400)
        h = [e for e in r.events if e["kind"] == "risk_halt"][0]
        self.assertTrue(h["drawdown_halt"])
        self.assertFalse(calls(b, "entry"))

    def test_trade_count_survives_restarts(self):
        r, b, _, _ = make(utc(9, 40))
        preload(b, [(utc(9, 31) + timedelta(seconds=i), 1, 1, 100.0, 100.0) for i in range(20)])
        r.run(max_minutes=400)
        self.assertIn("max_trades", [e.get("reason") for e in r.events])
        self.assertFalse(calls(b, "entry"))

    def test_fixed_notional_cap(self):
        r, b, _, _ = make(utc(9, 40))
        preload(b, [(utc(10, 0, d=TODAY - timedelta(days=1)), 1, 1000, 100.0, 108.0)])  # +8000 $
        r.run(max_minutes=400)
        self.assertEqual(calls(b, "entry")[0][2], 49)                # still 5000 $, not 25% of 28k


class Control(unittest.TestCase):
    def test_unreadable_control_blocks_entries_not_exits(self):
        def boom():
            raise RuntimeError("rate limited")
        r1, b, clock, data = make(utc(9, 40))
        r1.run(max_minutes=40)                                        # long from 10:00
        r2, _, _, _ = make(None, broker=b, data=data, control=boom)
        r2.run(max_minutes=400)
        self.assertIn("control_unreadable", kinds(r2))
        self.assertEqual(len(calls(b, "entry")), 1)
        self.assertEqual(calls(b, "exit")[0][1], utc(11, 0, 2))      # exit still happened

    def test_unreadable_control_from_the_start_means_no_entry(self):
        def boom():
            raise RuntimeError("rate limited")
        r, b, _, _ = make(utc(9, 40), control=boom)
        r.run(max_minutes=400)
        self.assertFalse(calls(b, "entry"))
        self.assertIn("control_unreadable", [e.get("reason") for e in r.events])
        self.assertIn("session_end", kinds(r))

    def test_emergency_stop_flattens_and_ends_the_run(self):
        box = {}
        r, b, clock, _ = make(utc(9, 40), today_path=hold,
                              control=lambda: (box["c"].now() < utc(10, 45), "enabled is false on main"))
        box["c"] = clock
        r.run(max_minutes=400)
        self.assertIn("emergency_stop", kinds(r))
        self.assertIsNone(b.position("QQQ"))
        self.assertNotIn("session_end", kinds(r))

    def test_manual_flatten_blocks_until_resume(self):
        def http_for(runs, enabled=True):
            def http(method, url, headers, body):
                if "contents/trading/paper.json" in url:
                    return 200, {"enabled": enabled}
                return 200, {"workflow_runs": runs}
            return http
        f = {"display_title": "flatten", "created_at": "2026-01-20T15:00:00Z"}
        res = {"display_title": "resume", "created_at": "2026-01-20T16:00:00Z"}
        sched = {"display_title": "run", "created_at": "2026-01-20T17:00:00Z"}
        self.assertFalse(github_control("o/r", "t", http=http_for([f, sched]))[0])
        self.assertTrue(github_control("o/r", "t", http=http_for([f, res, sched]))[0])
        self.assertFalse(github_control("o/r", "t", http=http_for([res], enabled=False))[0])
        with self.assertRaises(RuntimeError):
            github_control("o/r", "t", http=lambda *a: (403, {}))

    def test_concurrent_flattens_never_double_sell(self):
        r1, b, clock, data = make(utc(9, 40), today_path=hold, exit_delay=6)
        r1.run(max_minutes=40)
        r2, _, _, _ = make(None, broker=b, data=data)                 # the manual flatten run
        self.assertTrue(r2.flatten("manual_emergency"))
        self.assertTrue(r1.flatten("emergency_stop"))                 # main runner, right after
        self.assertEqual(len(calls(b, "exit")), 1)
        self.assertIsNone(b.position("QQQ"))

    def test_second_caller_waits_for_a_working_exit(self):
        r1, b, clock, data = make(utc(9, 40), today_path=hold, exit_delay=6)
        r1.run(max_minutes=40)
        b.exit_delay = 600                                            # exit stays working for a while
        b.orders_[-1]["legs"][0]["status"] = "canceled"
        b.submit_market("QQQ", 49, -1, "t-x-other-1")                 # another caller's exit, working
        b.exit_delay = 0
        r2, _, _, _ = make(None, broker=b, data=data)
        r2.flatten("manual_emergency")
        self.assertIn("flatten_wait", kinds(r2))
        self.assertEqual(len(calls(b, "exit")), 1)


class Book(unittest.TestCase):
    def test_book_counts_only_ours_and_partial_fills(self):
        orders = [
            {"client_order_id": "t-e-1", "side": "buy", "type": "market", "qty": "10", "filled_qty": "6",
             "filled_avg_price": "100", "filled_at": "2026-01-20T15:00:00Z", "status": "canceled",
             "legs": [{"type": "stop", "side": "sell", "qty": "10", "filled_qty": "0", "stop_price": "99",
                       "status": "new", "client_order_id": "uuid"}]},
            {"client_order_id": "other-1", "side": "buy", "type": "market", "qty": "100", "filled_qty": "100",
             "filled_avg_price": "100", "filled_at": "2026-01-20T15:00:00Z", "status": "filled", "legs": None}]
        bk = build_book(orders, "t", TODAY, 101.0)
        self.assertEqual((bk.qty, bk.trades_today, bk.last_stop), (6, 1, 99.0))
        self.assertAlmostEqual(bk.pnl_now, 6.0)
        self.assertEqual(len(bk.open_ours), 1)


class Adapter(unittest.TestCase):
    def test_refuses_live_endpoint_and_live_keys(self):
        with self.assertRaises(LiveTradingBlocked):
            AlpacaPaper("PKX", "s", base="https://api.alpaca.markets")
        with self.assertRaises(LiveTradingBlocked):
            AlpacaPaper("AKLIVE", "s")

    def test_order_bodies(self):
        sent = []
        a = AlpacaPaper("PKX", "s", http=lambda m, u, h, b: (sent.append((m, u, b)) or (200, {"id": "1"})))
        a.submit_entry("QQQ", 7, -1, 512.345, "t-e-1")
        a.submit_stop("QQQ", 7, 1, 520.0, "t-s-1")
        a.submit_market("QQQ", 7, 1, "t-x-1")
        (m, u, e), (_, _, s), (_, _, x) = sent
        self.assertEqual((m, u), ("POST", "https://paper-api.alpaca.markets/v2/orders"))
        self.assertEqual((e["order_class"], e["side"], e["stop_loss"]), ("oto", "sell", {"stop_price": "512.35"}))
        self.assertEqual((s["type"], s["side"], s["stop_price"]), ("stop", "buy", "520.00"))
        self.assertEqual((x["type"], x["side"], x["client_order_id"]), ("market", "buy", "t-x-1"))

    def test_broker_check(self):
        state = {}

        class B:
            def clock(self): return {"is_open": False}
            def submit_entry(self, *a): state["o"] = {"id": "1", "status": "accepted", "order_class": "oto",
                                                       "legs": [{"type": "stop", "stop_price": "450", "status": "held"}]}; return state["o"]
            def order(self, oid): return state["o"]
            def cancel(self, oid): state["o"] = {**state["o"], "status": "canceled"}
            def position(self, s): return None

        lines = []
        self.assertTrue(broker_check(B(), "QQQ", 500.0, log=lines.append, sleep=lambda s: None))
        self.assertTrue(json.loads(lines[0])["ok"])

    def test_config(self):
        with open("trading/paper.json", encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual((cfg["symbol"], cfg["max_notional"]), ("QQQ", 5000))
        self.assertTrue(cfg["start_date"])

    def test_disabled_and_closed(self):
        r, b, _, _ = make(utc(9, 40), cfg={**CFG, "enabled": False})
        r.run()
        self.assertEqual(kinds(r), ["disabled"])
        r, b, _, _ = make(utc(5, 0), is_open=False)
        r.run()
        self.assertEqual(kinds(r), ["account", "closed"])


if __name__ == "__main__":
    unittest.main()
