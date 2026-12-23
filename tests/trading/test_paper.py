"""Paper runner against a simulated Alpaca: nested OTO legs, partial fills (no filled_at
until complete), server-side stops, unique client order ids, foreign orders and
positions in the same account, a delayed exit and a hook to interleave two processes."""
import json
import unittest
from bisect import bisect_left, bisect_right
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


def history(today_path=breakout, days=None):
    bars = []
    for n in range(15, 0, -1):
        bars += session(TODAY - timedelta(days=n), (days or {}).get(n, quiet))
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
                 exit_delay=0, foreign_qty=0, fill_gap=0.0, stop_fail=False, entry_hang=False, price=True):
        self.c, self.bars, self.is_open = clock, bars, is_open
        self.at = [b.ts for b in bars]        # in time order
        self.stop_leg, self.partial, self.exit_fail, self.exit_delay = stop_leg, partial, exit_fail, exit_delay
        self.fill_gap, self.stop_fail, self.entry_hang, self.price = fill_gap, stop_fail, entry_hang, price
        self.before_market = None
        self.orders_, self.n, self.log = [], 0, []
        if foreign_qty:
            self._add(dict(client_order_id="someone-else-1", side="buy", type="market", qty=str(foreign_qty),
                           filled_qty=str(foreign_qty), filled_avg_price="100", status="filled",
                           filled_at=iso(utc(9, 31))))
        self.foreign_open = self._add(dict(client_order_id="someone-else-limit", side="buy", type="limit",
                                           qty="1", filled_qty="0", status="new"))

    # helpers
    def _add(self, o, parent=None):
        if any(x["client_order_id"] == o["client_order_id"] for x in self._all()):
            raise RuntimeError("POST /v2/orders -> 422: client_order_id must be unique")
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
        return self.bars[max(0, bisect_right(self.at, self._local_now() - timedelta(minutes=1)) - 1)]

    def _fill(self, o, qty, px):
        o["filled_qty"] = str(int(float(o.get("filled_qty") or 0)) + qty)
        o["filled_avg_price"] = f"{px:.4f}"
        o["updated_at"] = iso(self.c.now())
        full = int(o["filled_qty"]) == int(o["qty"])
        o["status"] = "filled" if full else "partially_filled"
        if full:                                  # like Alpaca: no filled_at on a partial fill
            o["filled_at"] = iso(self.c.now())

    def tick(self):
        now = self._local_now()
        for o in list(self._all()):
            if o["status"] not in ("new", "accepted", "held"):
                continue
            if o["type"] == "stop" and o.get("_live_from"):
                st = float(o["stop_price"])
                for b in self.bars[bisect_left(self.at, o["_live_from"]):bisect_right(self.at, now - timedelta(minutes=1))]:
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
        if not q:
            return None
        return {"qty": str(q), "avg_entry_price": "100", **({"current_price": str(self._last().close)} if self.price else {})}

    def orders(self, symbol, after):
        self.tick()
        return [o for o in self.orders_ if o["submitted_at"] >= after]

    def order(self, oid):
        self.tick()
        return next(o for o in self._all() if o["id"] == oid)

    def order_by_client(self, cid):
        self.tick()
        return next((o for o in self._all() if o["client_order_id"] == cid), None)

    def cancel(self, oid):
        o = self.order(oid)
        self.log.append(("cancel", o["client_order_id"]))
        if o["status"] in ("new", "accepted", "held", "partially_filled"):
            o["status"] = "canceled"
            o["canceled_at"] = o["updated_at"] = iso(self.c.now())

    def submit_entry(self, symbol, qty, side, stop, cid):
        qty = int(round(qty))
        px = (self._last().close + 0.01 * side) * (1 + self.fill_gap * side)
        o = self._add(dict(client_order_id=cid, side="buy" if side > 0 else "sell", type="market", qty=str(qty),
                           filled_qty="0", status="new", order_class="oto"))
        if not self.entry_hang:
            self._fill(o, self.partial or qty, px)
        if self.stop_leg:
            o["legs"] = [{"id": f"leg{self.n}", "client_order_id": f"uuid-{self.n}", "symbol": "QQQ",
                          "side": "sell" if side > 0 else "buy", "type": "stop", "qty": str(qty), "filled_qty": "0",
                          "stop_price": f"{stop:.2f}", "status": "new", "_live_from": self._last().ts + timedelta(minutes=1)}]
        self.log.append(("entry", self.c.now(), qty, side, round(stop, 2), cid))
        return o

    def submit_market(self, symbol, qty, side, cid):
        if self.before_market:                    # let another process run right here
            hook, self.before_market = self.before_market, None
            hook()
        qty = int(round(qty))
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
        qty = int(round(qty))
        if self.stop_fail:
            raise RuntimeError("POST /v2/orders -> 403: simulated stop failure")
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
    """Our own past round trips: (entry_time_utc, side, qty, entry_px, exit_px[, hold_minutes])."""
    for f in fills:
        t, side, qty, px_in, px_out = f[:5]
        t2 = t + timedelta(minutes=f[5] if len(f) > 5 else 5)
        k = f"pre{len(b.orders_)}"
        b.orders_.append({"id": k, "symbol": "QQQ", "client_order_id": f"t-e-{k}",
                          "side": "buy" if side > 0 else "sell", "type": "market", "qty": str(qty), "filled_qty": str(qty),
                          "filled_avg_price": str(px_in), "filled_at": iso(t), "status": "filled", "submitted_at": iso(t),
                          "legs": [{"id": k + "l", "client_order_id": "u" + k, "symbol": "QQQ", "type": "stop",
                                    "side": "sell" if side > 0 else "buy", "qty": str(qty), "filled_qty": "0",
                                    "stop_price": "1", "status": "canceled"}]})
        b.orders_.append({"id": k + "x", "symbol": "QQQ", "client_order_id": f"t-x-{k}-0",
                          "side": "sell" if side > 0 else "buy", "type": "market", "qty": str(qty), "filled_qty": str(qty),
                          "filled_avg_price": str(px_out), "filled_at": iso(t2), "status": "filled",
                          "submitted_at": iso(t2), "legs": None})


def drift(m):        # long at 10:00, then 100.25 from 10:10: above the stop (100.2), below the boundary
    return 100.0 if m < 29 else (100.7 if m < 40 else 100.25)


def first(r, kind):
    return next(e for e in r.events if e["kind"] == kind)


class Session(unittest.TestCase):
    def test_full_day_entry_exit_flat(self):
        r, b, _, _ = make(utc(9, 40))
        r.run(max_minutes=400)
        (_, at, qty, side, stop, cid), = calls(b, "entry")
        self.assertEqual((at, side, stop, cid), (utc(10, 0, 2), 1, 100.2, "t-e-202601200959L"))
        self.assertEqual(qty, 49)                           # 5000 $ / (100.7 * 1.01)
        (_, xt, _, _, xcid), = calls(b, "exit")
        self.assertEqual((xt, xcid), (utc(11, 0, 2), "t-x-202601200959L-0"))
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
        book = first(r2, "book")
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
        self.assertLess(first(r, "entry")["late_s"], 20)
        self.assertGreaterEqual(first(r, "session_end")["bar_delay_s_p50"], 13)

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
        self.assertFalse(calls(b, "stop"))               # no stop of ours left dangling or added

    def test_missing_stop_leg_is_replaced(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, stop_leg=False)
        r.run(max_minutes=60)
        (_, qty, stop, cid), = calls(b, "stop")
        self.assertEqual((qty, stop, cid), (49, 100.2, "t-s-202601200959L-0"))

    def test_partial_fill_gets_exact_protection(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, partial=20)
        r.run(max_minutes=60)
        e = first(r, "entry")
        self.assertEqual((e["filled_qty"], e["status"]), (20, "partially_filled"))
        entry = next(o for o in b.orders_ if o["client_order_id"].startswith("t-e-"))
        self.assertNotIn("filled_at", entry)             # dated by updated_at, no crash
        self.assertEqual(calls(b, "stop")[0][1:3], (20, 100.2))        # 20 shares, original stop
        self.assertEqual(b.held_for_stops("sell"), 20)

    def test_hung_entry_is_cancelled_and_nothing_is_left(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, entry_hang=True)
        r.run(max_minutes=60)
        e = first(r, "entry")
        self.assertEqual((e["filled_qty"], e["status"]), (0, "new"))
        entry = next(o for o in b.orders_ if o["client_order_id"].startswith("t-e-"))
        self.assertEqual(entry["status"], "canceled")
        self.assertIsNone(b.position("QQQ"))
        self.assertFalse(calls(b, "stop"))

    def test_stale_working_entry_from_an_earlier_run_is_cancelled(self):
        r, b, clock, _ = make(utc(9, 40), today_path=quiet)
        old = b._add(dict(client_order_id="t-e-202601200930L", side="buy", type="market", qty="10",
                          filled_qty="0", status="new"))
        old["submitted_at"] = iso(utc(9, 31))
        r.run(max_minutes=5)
        self.assertEqual(old["status"], "canceled")
        self.assertIn("stale_entry_cancelled", kinds(r))

    def test_failed_exit_restores_protection_and_fails_the_job(self):
        r, b, _, _ = make(utc(9, 40), exit_fail=True)
        r.run(max_minutes=400)
        self.assertIn("flatten_failed", kinds(r))
        self.assertTrue(r.failed)
        self.assertTrue(b.position("QQQ"))
        self.assertEqual(b.held_for_stops("sell"), 49)                  # protected again
        self.assertIn("exit_failed", r.blocks)

    def test_failed_protection_blocks_entries_and_liquidates(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, stop_leg=False, stop_fail=True)
        r.run(max_minutes=400)
        self.assertIn("protection_failed", kinds(r))
        self.assertEqual(first(r, "flatten")["reason"], "protection_failed")
        self.assertLess(first(r, "flatten")["t"], "2026-01-20T15:02")    # within a minute of the entry
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(len(calls(b, "entry")), 1)                      # 10:30 breakout refused
        self.assertIn("protection_failed", [e.get("reason") for e in r.events if e["kind"] == "reject"])

    def test_foreign_position_is_not_touched(self):
        r, b, _, _ = make(utc(9, 40), foreign_qty=10)
        r.run(max_minutes=400)
        self.assertIn("foreign_position", kinds(r))
        self.assertTrue(r.failed)
        self.assertFalse(calls(b, "entry") or calls(b, "exit"))
        self.assertEqual(int(b.position("QQQ")["qty"]), 10)

    def test_fractional_foreign_quantity(self):
        r, b, _, _ = make(utc(9, 40))
        b.position = lambda s: {"qty": "0.5", "current_price": "100"}
        r.run(max_minutes=30)
        self.assertIn("foreign_position", kinds(r))
        self.assertFalse(calls(b, "entry"))

    def test_foreign_orders_are_never_cancelled(self):
        r, b, _, _ = make(utc(9, 40))
        r.run(max_minutes=400)
        self.assertEqual(b.foreign_open["status"], "new")
        self.assertFalse([c for c in calls(b, "cancel") if c[1].startswith("someone")])


class Risk(unittest.TestCase):
    def test_risk_is_enforced_every_minute_not_only_at_entries(self):
        r, b, _, _ = make(utc(9, 40), today_path=drift)
        preload(b, [(utc(9, 31), 1, 36, 100.0, 95.0)])              # -180 $ today; the limit is -200 $
        r.run(max_minutes=400)
        self.assertEqual(len(calls(b, "entry")), 1)                  # -180 still allows the 10:00 entry
        f = first(r, "flatten")
        self.assertEqual(f["reason"], "risk_halt")                   # -22.5 $ more at 100.25: breach
        self.assertTrue("2026-01-20T15:10" < f["t"] < "2026-01-20T15:13")   # 10:11, not the 10:30 check
        self.assertIsNone(b.position("QQQ"))

    def test_fresh_broker_price_is_used_when_bars_stall(self):
        full = history(drift)
        stall = datetime(2026, 1, 20, 10, 5)                          # feed stops before the 10:10 drop
        stalled = [x for x in full if not (x.ts.date() == TODAY and x.ts >= stall)]
        r, b, _, _ = make(utc(9, 40), data=full)
        r.bars_fn = lambda sym, s, e: [x for x in stalled if s.astimezone(ET).replace(tzinfo=None) <= x.ts
                                       and x.ts + timedelta(minutes=1) <= e.astimezone(ET).replace(tzinfo=None)]
        preload(b, [(utc(9, 31), 1, 36, 100.0, 95.0)])
        r.run(max_minutes=60)
        self.assertEqual(first(r, "flatten")["reason"], "risk_halt")   # seen through Alpaca's price
        self.assertIsNone(b.position("QQQ"))

    def test_stale_price_blocks_entries(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, price=False)
        r.run(max_minutes=20)                                         # long from 10:00
        r.hist = r.hist[:-10]                                         # last bar 10 minutes old
        r.minute()
        self.assertIn("stale_mark", r.blocks)

    def test_daily_halt_stays_latched_after_a_recovery(self):
        r, b, _, _ = make(utc(9, 40))
        preload(b, [(utc(9, 31), 1, 100, 100.0, 97.9),                # -210 $: daily limit hit
                    (utc(9, 37), 1, 100, 97.0, 100.0, 1)])            # +300 $: net +90 $
        r.run(max_minutes=400)
        h = first(r, "risk_halt")
        self.assertTrue(h["daily_halt"])
        self.assertGreater(h["pnl_today"], 0)
        self.assertFalse(calls(b, "entry"))

    def test_intraday_peak_survives_across_days(self):
        def rally(m):                         # 100 -> 106 by 12:00 -> 100 by 14:00
            if m < 30: return 100.0
            if m <= 150: return 100.0 + 6 * (m - 30) / 120
            if m <= 270: return 106.0 - 6 * (m - 150) / 120
            return 100.0
        y = TODAY - timedelta(days=1)
        r, b, _, _ = make(utc(9, 40), data=history(breakout, days={1: rally}))
        preload(b, [(utc(10, 0, d=y), 1, 300, 100.0, 100.0, 270)])    # +1800 $ intraday, 0 $ at the close
        r.run(max_minutes=400)
        h = first(r, "risk_halt")
        self.assertTrue(h["drawdown_halt"])
        self.assertEqual((round(h["peak"]), round(h["pnl_total"])), (1800, 0))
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

    def test_cap_is_checked_against_the_actual_fill(self):
        r, b, _, _ = make(utc(9, 40), today_path=hold, fill_gap=0.03)    # fills 3% above the signal
        r.run(max_minutes=400)
        breach = first(r, "notional_breach")
        self.assertGreater(breach["notional"], 5000)
        self.assertEqual(first(r, "flatten")["reason"], "notional_breach")
        # 4050 $ at 100.7: 40 shares without the 1% buffer, 39 with it. A fill 0.8% higher
        # stays under the cap only with the buffer.
        small, b2, _, _ = make(utc(9, 40), today_path=hold, fill_gap=0.008, cfg={**CFG, "max_notional": 4050})
        small.run(max_minutes=60)
        self.assertNotIn("notional_breach", kinds(small))
        self.assertEqual(first(small, "entry")["filled_qty"], 39)
        self.assertLessEqual(first(small, "entry")["notional"], 4050)


class Control(unittest.TestCase):
    def test_unreadable_control_blocks_entries_not_exits(self):
        def boom():
            raise RuntimeError("rate limited")
        r1, b, clock, data = make(utc(9, 40))
        r1.run(max_minutes=40)                                        # long from 10:00
        r2, _, _, _ = make(None, broker=b, data=data, control=boom)
        r2.run(max_minutes=400)
        self.assertIn("control_unreadable", r2.blocks)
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


class Races(unittest.TestCase):
    """Two processes (the session and a manual flatten run) on one account, interleaved
    inside the order call itself."""

    def held(self):
        r1, b, clock, data = make(utc(9, 40), today_path=hold)
        r1.run(max_minutes=40)                                        # long 49 from 10:00
        r2, _, _, _ = make(None, broker=b, data=data)
        return r1, r2, b

    def test_other_process_flattens_between_our_read_and_our_order(self):
        r1, r2, b = self.held()
        b.before_market = lambda: r1.flatten("emergency_stop")        # r1 runs inside r2's submit
        self.assertTrue(r2.flatten("manual_emergency"))
        self.assertIn("flatten_dedup", kinds(r2))                     # Alpaca refused the same id twice
        self.assertEqual(len(calls(b, "exit")), 1)
        self.assertIsNone(b.position("QQQ"))                          # flat, not short 49
        self.assertFalse([o for o in b._all() if o["status"] == "new" and o["client_order_id"].startswith("t-")])

    def test_both_orders_in_flight_then_end_of_day(self):
        r1, r2, b = self.held()
        b.before_market = lambda: r2.flatten("manual_emergency")
        self.assertTrue(r1.flatten("end_of_day"))
        self.assertTrue(r2.flatten("manual_emergency"))               # later call: already flat
        self.assertEqual(len(calls(b, "exit")), 1)
        self.assertIsNone(b.position("QQQ"))

    def test_second_caller_waits_for_a_working_exit(self):
        r1, r2, b = self.held()
        b.orders_[-1]["legs"][0]["status"] = "canceled"
        b.exit_delay = 20
        b.submit_market("QQQ", 49, -1, "t-x-202601200959L-0")         # the other process's exit, still working
        b.exit_delay = 0
        self.assertTrue(r2.flatten("manual_emergency"))
        self.assertIn("flatten_wait", kinds(r2))
        self.assertEqual(len(calls(b, "exit")), 1)
        self.assertIsNone(b.position("QQQ"))

    def test_entry_ids_are_deterministic(self):
        r1, r2, b = self.held()
        ids = [o["client_order_id"] for o in b.orders_ if o["client_order_id"].startswith("t-e-")]
        self.assertEqual(ids, ["t-e-202601200959L"])


class History(unittest.TestCase):
    def page_http(self, orders, limit):
        def http(method, url, headers, body):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(url).query)
            after = q["after"][0]
            rows = [o for o in orders if o["submitted_at"] > after][:limit]
            return 200, rows
        return http

    def test_pages_are_read_to_the_end_without_duplicates(self):
        orders = [{"id": f"o{i}", "status": "filled", "submitted_at": f"2026-01-20T15:00:{i // 3:02d}.000000Z"} for i in range(11)]
        a = AlpacaPaper("PKX", "s", http=self.page_http(orders, 4))
        got = a.orders("QQQ", "2026-01-01T00:00:00Z", limit=4)
        self.assertEqual(sorted(o["id"] for o in got), sorted(o["id"] for o in orders))

    def test_truncated_history_raises(self):
        orders = [{"id": f"o{i}", "status": "filled", "submitted_at": f"2026-01-20T15:{i // 60:02d}:{i % 60:02d}.000000Z"} for i in range(50)]
        a = AlpacaPaper("PKX", "s", http=self.page_http(orders, 4))
        with self.assertRaises(RuntimeError):
            a.orders("QQQ", "2026-01-01T00:00:00Z", limit=4, max_pages=3)
        same = [{"id": f"o{i}", "status": "filled", "submitted_at": "2026-01-20T15:00:00.000000Z"} for i in range(9)]
        a = AlpacaPaper("PKX", "s", http=lambda *x: (200, same[:4]))
        with self.assertRaises(RuntimeError):
            a.orders("QQQ", "2026-01-01T00:00:00Z", limit=4)

    def test_unreadable_history_blocks_entries_and_defers_exits(self):
        r, b, clock, data = make(utc(9, 40))
        real = b.orders
        down = {"on": False}
        b.orders = lambda s, a: (_ for _ in ()).throw(RuntimeError("order history truncated")) if down["on"] else real(s, a)
        r.run(max_minutes=50)                                         # long from 10:00, handoff 10:30
        r2, _, _, _ = make(None, broker=b, data=data)
        orig_sleep = r2.sleep

        def sleep(s):
            orig_sleep(s)
            down["on"] = utc(10, 59) <= r2.now() < utc(11, 4)        # history down around the 11:00 exit
        r2.sleep = sleep
        r2.run(max_minutes=400)
        self.assertIn("exit_deferred", kinds(r2))
        self.assertTrue(utc(11, 3) < calls(b, "exit")[0][1] < utc(11, 6))   # retried once readable
        self.assertIsNone(b.position("QQQ"))

    def test_book_counts_only_ours_partial_and_fractional(self):
        orders = [
            {"client_order_id": "t-e-1L", "side": "buy", "type": "market", "qty": "30", "filled_qty": "20.5",
             "filled_avg_price": "100", "updated_at": "2026-01-20T15:00:07Z", "submitted_at": "2026-01-20T15:00:00Z",
             "status": "canceled",
             "legs": [{"type": "stop", "side": "sell", "qty": "30", "filled_qty": "0", "stop_price": "99",
                       "status": "new", "client_order_id": "uuid"}]},
            {"client_order_id": "other-1", "side": "buy", "type": "market", "qty": "100", "filled_qty": "100",
             "filled_avg_price": "100", "filled_at": "2026-01-20T15:00:00Z", "submitted_at": "2026-01-20T15:00:00Z",
             "status": "filled", "legs": None}]
        bk = build_book(orders, "t", TODAY)
        self.assertEqual((bk.qty, bk.trades_today, bk.last_stop, bk.key), (20.5, 1, 99.0, "1L"))
        self.assertEqual(bk.fills[0][0], datetime(2026, 1, 20, 10, 0, 7))   # dated by the last update
        self.assertEqual(len(bk.open_ours), 1)


class Adapter(unittest.TestCase):
    def test_refuses_live_endpoint_and_live_keys(self):
        with self.assertRaises(LiveTradingBlocked):
            AlpacaPaper("PKX", "s", base="https://api.alpaca.markets")
        with self.assertRaises(LiveTradingBlocked):
            AlpacaPaper("AKLIVE", "s")

    def test_order_bodies(self):
        sent = []
        a = AlpacaPaper("PKX", "s", http=lambda m, u, h, b: (sent.append((m, u, b)) or (200, {"id": "1", "status": "new"})))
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
            def submit_entry(self, *a):
                if state.get("o"):
                    raise RuntimeError("POST /v2/orders -> 422: client_order_id must be unique")
                state["o"] = {"id": "1", "status": "accepted", "order_class": "oto",
                              "legs": [{"type": "stop", "stop_price": "450", "status": "held"}]}
                return state["o"]
            def order(self, oid): return state["o"]
            def cancel(self, oid): state["o"] = {**state["o"], "status": "canceled"}
            def position(self, s): return None

        lines = []
        self.assertTrue(broker_check(B(), "QQQ", 500.0, log=lines.append, sleep=lambda s: None))
        self.assertTrue(json.loads(lines[0])["ok"])
        self.assertEqual(json.loads(lines[0])["duplicate_client_id"], "refused")

    def test_config(self):
        with open("trading/paper.json", encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertEqual((cfg["symbol"], cfg["max_notional"], cfg["notional_buffer"]), ("QQQ", 5000, 0.01))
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
