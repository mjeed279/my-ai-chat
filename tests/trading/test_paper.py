"""Paper runner against a simulated Alpaca: nested OTO legs, partial fills (no filled_at
until complete), server-side stops, unique client order ids, foreign orders and
positions in the same account, a delayed exit and a hook to interleave two processes."""
import json
import unittest
from bisect import bisect_left, bisect_right
import urllib.error
from datetime import date, datetime, timedelta, timezone

from trading.backtest import Backtester
from trading.guard import LiveTradingBlocked
from trading.models import Bar
from trading.paper import AlpacaPaper, BrokerError, Runner, broker_check, build_book, github_control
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
        o.setdefault("_ex", []).append((self.c.now(), qty, px))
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
        return {"status": "ACTIVE", "equity": "100000", "last_equity": "100000", "trading_blocked": False, "account_blocked": False}

    def position(self, symbol):
        self.tick()
        q = sum((1 if o["side"] == "buy" else -1) * int(float(o.get("filled_qty") or 0)) for o in self._all())
        if not q:
            return None
        return {"qty": str(q), "avg_entry_price": "100", **({"current_price": str(self._last().close)} if self.price else {})}

    def orders(self, symbol, after):
        self.tick()
        return [o for o in self.orders_ if o["submitted_at"] >= after]

    def executions(self, symbol, after):
        out = {}
        for o in self._all():
            side = 1 if o["side"] == "buy" else -1
            n = float(o.get("filled_qty") or 0)
            ex = o.get("_ex") or ([(datetime.fromisoformat(o["filled_at"].replace("Z", "+00:00")), n, float(o["filled_avg_price"]))] if n else [])
            if ex:
                out[o["id"]] = [(t.astimezone(ET).replace(tzinfo=None), side * q, px) for t, q, px in ex]
        return out

    def order(self, oid):
        self.tick()
        return next(o for o in self._all() if o["id"] == oid)

    def by_client_id(self, cid):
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
                          "side": "sell" if side > 0 else "buy", "type": "stop", "qty": str(qty), "filled_qty": "0", "submitted_at": o["submitted_at"],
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
                                    "stop_price": "1", "status": "canceled", "submitted_at": iso(t), "canceled_at": iso(t2)}]})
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

    def test_emergency_stop_does_not_query_the_closer(self):
        r, _, _, _ = make(utc(9, 40), control=lambda: (False, "flatten"))
        actions = []
        r.closer_fn = lambda: actions.append("check_closer")
        r.close_out = lambda reason, deadline: actions.append(reason)

        self.assertFalse(r.control())
        self.assertEqual(actions, ["emergency_stop"])
        self.assertIn("emergency_stop", kinds(r))

    def test_manual_flatten_blocks_until_resume(self):
        def http_for(runs, enabled=True):
            def http(method, url, headers, body):
                if "contents/trading/paper.json" in url:
                    return 200, {"enabled": enabled}
                return 200, {"workflow_runs": [{"status": "completed", "conclusion": "success", **r, "run_number": n} for n, r in enumerate(runs, 1)][::-1]}
            return http
        f = {"display_title": "flatten", "created_at": "2026-01-20T15:00:00Z"}
        res = {"display_title": "resume", "created_at": "2026-01-20T16:00:00Z"}
        sched = {"display_title": "run", "created_at": "2026-01-20T17:00:00Z"}
        self.assertFalse(github_control("o/r", "t", http=http_for([f, sched]))[0])
        self.assertTrue(github_control("o/r", "t", http=http_for([f, res, sched]))[0])
        self.assertFalse(github_control("o/r", "t", http=http_for([res], enabled=False))[0])
        with self.assertRaises(RuntimeError):
            github_control("o/r", "t", http=lambda *a: (403, {}))

    def listing(self, titles, gone=()):
        """GitHub's list: run n has titles[n - 1]; the numbers in ``gone`` were deleted."""
        asked = []

        def http(method, url, headers, body):
            if "contents" in url:
                return 200, {"enabled": True}
            page, size = int(url.split("&page=")[1]), int(url.split("per_page=")[1].split("&")[0])
            asked.append(page)
            rows = [{"display_title": t.split(":")[0], "run_number": n, "created_at": f"run {n}", "status": "in_progress" if t.endswith(":going") else "completed",
                     "conclusion": None if t.endswith(":going") else (t.split(":") + ["success"])[1]} for n, t in enumerate(titles, 1) if n not in gone][::-1]
            return 200, {"workflow_runs": rows[(page - 1) * size:page * size]}
        return http, asked

    def test_an_emergency_stop_is_never_buried_under_later_runs(self):
        """A flatten, then 330 ordinary runs: it still holds, and later looks stay cheap."""
        titles, memory = ["resume", "flatten", *["run"] * 330], {}
        http, asked = self.listing(titles)
        self.assertFalse(github_control("o/r", "t", http=http, memory=memory)[0])
        self.assertFalse(github_control("o/r", "t", http=http, memory=memory)[0])
        self.assertEqual(asked, [1, 2, 3, 4, 1])
        titles.append("resume")
        self.assertTrue(github_control("o/r", "t", http=http, memory=memory)[0])

    def test_a_flatten_between_two_looks_is_seen_however_many_follow(self):
        titles, memory = ["run"], {}
        http, asked = self.listing(titles)
        self.assertTrue(github_control("o/r", "t", http=http, memory=memory)[0])
        titles += ["flatten", *["run"] * 250]
        self.assertFalse(github_control("o/r", "t", http=http, memory=memory)[0])
        self.assertFalse(github_control("o/r", "t", http=http)[0])

    def test_only_a_finished_green_resume_allows_entries_again(self):
        for bad in ("resume:failure", "resume:cancelled", "resume:timed_out", "resume:going"):
            with self.subTest(bad):
                http, _ = self.listing(["run", "flatten", "run", bad, "run"])
                self.assertFalse(github_control("o/r", "t", http=http)[0])
                self.assertFalse(github_control("o/r", "t", http=self.listing(["resume", "flatten", bad])[0])[0])
        for odd in ("flatten:failure", "flatten:cancelled", "flatten:going"):      # the order to stop stands, however it ended
            self.assertFalse(github_control("o/r", "t", http=self.listing(["resume", odd, "run"])[0])[0])
        titles, memory = ["flatten", "resume:going", "run"], {}
        http, _ = self.listing(titles)
        for _ in range(3):
            self.assertFalse(github_control("o/r", "t", http=http, memory=memory)[0])
        titles[1:] = ["resume", "run", "run"]                    # it turned green while others started
        self.assertTrue(github_control("o/r", "t", http=http, memory=memory)[0])
        titles.append("flatten")
        self.assertFalse(github_control("o/r", "t", http=http, memory=memory)[0])

    def test_an_old_flatten_started_again_is_not_a_new_order(self):
        """Known limit, written in the workflow: a second attempt keeps its number."""
        rows = [{"display_title": t, "run_number": n, "created_at": f"run {n}", "status": "completed", "conclusion": "success", "run_attempt": 2 if t == "flatten" else 1}
                for n, t in ((3, "run"), (2, "resume"), (1, "flatten"))]
        self.assertTrue(github_control("o/r", "t", http=lambda m, u, h, b: (200, {"enabled": True}) if "contents" in u else (200, {"workflow_runs": rows}))[0])

    def test_a_deleted_record_is_not_no_stop(self):
        """Any number missing above the newest flatten or resume may have been a flatten."""
        titles = ["run", "flatten", *["run"] * 5]
        for gone in ((2,), (2, 3, 4), (1, 2), tuple(range(1, 8)), (7,)):
            with self.subTest(gone), self.assertRaises(RuntimeError):
                github_control("o/r", "t", http=self.listing(titles, gone)[0], own=7)
        memory = {}
        github_control("o/r", "t", http=self.listing(titles)[0], memory=memory)
        with self.assertRaises(RuntimeError):                    # deleted between two looks: the newest is gone too
            github_control("o/r", "t", http=self.listing(titles, (7,))[0], memory=memory)
        http, _ = self.listing([*titles, "resume", "run"], (2, 3))
        self.assertTrue(github_control("o/r", "t", http=http)[0])       # a new resume ends the doubt
        self.assertFalse(github_control("o/r", "t", http=self.listing(titles, (1,))[0])[0])     # below the flatten nothing matters

    def test_a_run_that_starts_while_the_pages_are_read_hides_nothing(self):
        titles = ["run", "flatten", *["run"] * 150]
        http, asked = self.listing(titles)

        def moving(*a):
            out = http(*a)
            if "contents" not in a[1]:
                titles.append("run")
            return out
        self.assertFalse(github_control("o/r", "t", http=moving)[0])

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


OPEN = ("new", "accepted", "held", "partially_filled", "pending_cancel")


class Faults(unittest.TestCase):
    """Round 12: failures injected into the session. The simulated broker used to raise only
    RuntimeError, so a lost connection (URLError, an OSError) was never exercised."""

    def held(self, **kw):
        """Long 49 from 10:00 with its stop, first process gone at about 10:30."""
        r, b, clock, data = make(utc(9, 40), today_path=kw.pop("path", hold), **kw)
        r.run(max_minutes=50)
        self.assertEqual(int(b.position("QQQ")["qty"]), 49)
        return b, clock, data

    def again(self, b, data, **kw):
        return make(None, broker=b, data=data, **kw)[0]

    def drop_stops(self, b, status="canceled"):
        for o in b._all():
            if o["type"] == "stop" and o["status"] in OPEN:
                o["status"] = status
                if status not in OPEN:
                    o["canceled_at"] = o["updated_at"] = iso(b.c.now())

    def stops(self, b):
        return sum(int(o["qty"]) for o in b._all() if o["type"] == "stop" and o["status"] in OPEN)

    def test_lost_connection_after_the_stop_is_cancelled_still_exits(self):
        r, b, clock, _ = make(utc(9, 40))
        real, n = b.submit_market, []

        def flaky(*a):
            n.append(clock.now())
            if len(n) <= 7:                       # longer than one flatten: stop back, then exit
                raise BrokerError("POST /v2/orders: URLError: timed out")
            return real(*a)
        b.submit_market = flaky
        r.run(max_minutes=400)
        self.assertIsNone(b.position("QQQ"))
        self.assertIn("protection_restored", kinds(r))
        self.assertIn("session_end", kinds(r))    # the process lived to the end
        self.assertLess(calls(b, "exit")[0][1], utc(11, 3))

    def test_dead_broker_after_the_cancel_is_retried_within_seconds(self):
        r, b, clock, _ = make(utc(9, 40))
        dead = {}
        for name in ("orders", "order", "position", "submit_market", "submit_stop"):
            def wrap(*a, _f=getattr(b, name)):
                if dead and clock.now() < dead["until"]:
                    raise BrokerError("connection reset")
                return _f(*a)
            setattr(b, name, wrap)
        cancel = b.cancel

        def cancel_then_die(oid):
            if dead:
                return cancel(oid)
            hold_, b.order = b.order, FakeAlpaca.order.__get__(b)
            cancel(oid)
            b.order = hold_
            dead["until"] = clock.now() + timedelta(seconds=100)
        b.cancel = cancel_then_die
        r.run(max_minutes=400)
        self.assertIsNone(b.position("QQQ"))
        self.assertLess(calls(b, "exit")[0][1] - dead["until"], timedelta(seconds=15))
        self.assertIn("session_end", kinds(r))

    def test_failed_position_read_does_not_end_the_session(self):
        r, b, clock, _ = make(utc(9, 40))
        real = b.position

        def pos(s):
            if utc(10, 14) < clock.now() < utc(10, 17):
                raise RuntimeError("GET position QQQ -> 500")
            return real(s)
        b.position = pos
        r.run(max_minutes=400)
        self.assertIn("broker_unreachable", [e.get("reason") for e in r.events if e["kind"] == "entries_blocked"])
        self.assertIn("broker_unreachable", [e.get("reason") for e in r.events if e["kind"] == "entries_unblocked"])
        self.assertIsNone(b.position("QQQ"))
        self.assertIn("session_end", kinds(r))

    def test_programming_error_blocks_entries_but_the_session_still_closes(self):
        b, clock, data = self.held()
        r = self.again(b, data)
        r.enforce = lambda book: {}["bug"]
        r.run(max_minutes=400)
        self.assertIn("internal_error", kinds(r))
        self.assertTrue(r.failed)
        self.assertIsNone(b.position("QQQ"))

    def test_start_up_closes_a_position_that_was_bare_for_long(self):
        """Nobody knows since when somebody else has been closing it: a stop now could turn it round."""
        b, clock, data = self.held()
        self.drop_stops(b, "expired")
        clock.sleep(60)
        r = self.again(b, data)
        r.bars_fn = lambda *a: (_ for _ in ()).throw(urllib.error.URLError("data api down"))
        r.run(max_minutes=5)
        self.assertEqual((first(r, "flatten")["reason"], calls(b, "stop")), ("bare_too_long", []))
        self.assertIsNone(b.position("QQQ"))
        self.assertTrue(r.failed)

    def test_a_stop_that_somebody_else_cancelled_is_not_put_back(self):
        b, clock, data = self.held()
        self.drop_stops(b)
        r = self.again(b, data)
        r.run(max_minutes=5)
        self.assertEqual((first(r, "flatten")["reason"], calls(b, "stop")), ("stop_cancelled_elsewhere", []))
        self.assertIsNone(b.position("QQQ"))

    def test_start_up_protects_before_market_data(self):
        b, clock, data = self.held()
        self.drop_stops(b, "expired")             # a moment ago, by nobody
        t0 = clock.now()
        r = self.again(b, data)
        real, seen = r.bars_fn, []

        def bars(*a):
            seen.append(self.stops(b))
            if clock.now() < t0 + timedelta(minutes=5):
                raise urllib.error.URLError("data api down")
            return real(*a)
        r.bars_fn = bars
        r.run(max_minutes=400)
        self.assertEqual(seen[0], 49)             # the stop was back before the first data request
        self.assertIn("warm_up", kinds(r))        # and the start was retried
        self.assertIsNone(b.position("QQQ"))

    def test_no_market_data_all_day_still_closes_before_the_end(self):
        b, clock, data = self.held()
        r = self.again(b, data)
        r.bars_fn = lambda *a: (_ for _ in ()).throw(urllib.error.URLError("down"))
        r.run(max_minutes=400)
        self.assertIsNone(b.position("QQQ"))
        self.assertEqual(first(r, "flatten")["reason"], "end_of_day")

    def test_position_left_after_the_close_is_reported_and_protected(self):
        b, clock, data = self.held()
        self.drop_stops(b, "expired")             # a DAY stop ends at 16:00
        clock.t, b.is_open = utc(16, 7), False
        r = self.again(b, data)
        r.run()
        self.assertIn("leftover_position", kinds(r))
        self.assertTrue(r.failed)
        self.assertEqual(self.stops(b), 49)

    def test_overnight_position_is_closed_at_the_next_session(self):
        r, b, clock, data = make(utc(9, 40), today_path=quiet)
        y = TODAY - timedelta(days=1)
        o = b._add(dict(client_order_id="t-e-202601191529L", side="buy", type="market", qty="10", filled_qty="10",
                        filled_avg_price="100", status="filled", filled_at=iso(utc(15, 30, d=y))))
        o["submitted_at"] = iso(utc(15, 30, d=y))
        r.run(max_minutes=5)
        self.assertEqual(first(r, "flatten")["reason"], "bare_too_long")      # at the first look, before anything else is read
        self.assertIsNone(b.position("QQQ"))

    def slow_cancel(self, b, clock, seconds, fills=False):
        real, asked = b.cancel, {}

        def order(oid, _f=b.order):
            o = _f(oid)
            if o["status"] == "pending_cancel" and clock.now() >= asked[oid] + timedelta(seconds=seconds):
                if fills:
                    b._fill(o, int(o["qty"]), 100.2)
                else:
                    o["status"] = "canceled"
            return o

        def cancel(oid):
            o = FakeAlpaca.order(b, oid)
            if o["type"] == "stop" and o["status"] in ("new", "pending_cancel"):
                asked.setdefault(oid, clock.now())
                o["status"] = "pending_cancel"
                return
            real(oid)
        b.order, b.cancel = order, cancel
        sent, submit = [], b.submit_market

        def market(*a):
            sent.append([o["status"] for o in b._all() if o["type"] == "stop"])
            return submit(*a)
        b.submit_market = market
        return sent

    def test_exit_waits_for_an_unresolved_stop(self):
        r, b, clock, _ = make(utc(9, 40))
        sent = self.slow_cancel(b, clock, 25)
        r.run(max_minutes=120)
        self.assertEqual(sent, [["canceled"]])
        self.assertIn("stop_cancel_pending", kinds(r))
        self.assertIsNone(b.position("QQQ"))

    def test_stop_that_fills_while_being_cancelled_is_the_exit(self):
        r, b, clock, _ = make(utc(9, 40))
        sent = self.slow_cancel(b, clock, 15, fills=True)
        r.run(max_minutes=120)
        self.assertEqual(sent, [])                # no second sale: flat, not short 49
        self.assertIsNone(b.position("QQQ"))

    def test_reversed_position_is_closed_and_blocks(self):
        b, clock, data = self.held()
        self.drop_stops(b)
        b._add(dict(client_order_id="t-x-202601200959L-0", side="sell", type="market", qty="98", filled_qty="98",
                    filled_avg_price="100.7", status="filled", filled_at=iso(clock.now())))
        self.assertEqual(b.position("QQQ")["qty"], "-49")
        r = self.again(b, data)
        r.run(max_minutes=5)
        self.assertIn("position_flipped", kinds(r))
        self.assertIsNone(b.position("QQQ"))
        self.assertIn("position_flipped", r.blocks)
        self.assertTrue(r.failed)

    def other(self, b, clock, side, qty, px="100.6"):
        b._add(dict(client_order_id=f"other-{side}-{qty}", side=side, type="market", qty=str(qty), filled_qty=str(qty),
                    filled_avg_price=px, status="filled", filled_at=iso(clock.now())))

    def test_others_buying_the_symbol_do_not_stop_our_exit(self):
        b, clock, data = self.held()
        self.other(b, clock, "buy", 5)
        r = self.again(b, data)
        r.run(max_minutes=400)
        self.assertIn("foreign_position", kinds(r))
        self.assertTrue(r.failed)
        self.assertEqual([c[2] for c in calls(b, "exit")], [49])            # ours, not 54
        self.assertEqual(b.position("QQQ")["qty"], "5")                     # theirs is untouched
        self.assertEqual(self.stops(b), 0)

    def test_owner_closing_by_hand_heals_the_book(self):
        b, clock, data = self.held()
        self.other(b, clock, "sell", 49)
        r = self.again(b, data)
        r.run(max_minutes=400)
        self.assertEqual(self.stops(b), 0)        # a stop with nothing behind it would open a short
        self.assertFalse(calls(b, "exit"))
        self.assertIn("closed_by_others", r.blocks)
        self.assertNotIn("foreign_position", r.blocks)
        bk = r.book()
        self.assertEqual((bk.qty, bk.fills[-1][1:]), (0, (-49.0, 100.6)))   # P&L at the owner's price

    def test_owner_closing_a_part_leaves_the_rest_protected(self):
        b, clock, data = self.held()
        self.other(b, clock, "sell", 20)
        r = self.again(b, data)
        r.run(max_minutes=5)
        self.assertEqual((r.book().qty, self.stops(b)), (29, 29))

    def test_replacement_stop_waits_for_the_old_one(self):
        b, clock, data = self.held()
        self.other(b, clock, "sell", 20)
        self.slow_cancel(b, clock, 25)
        seen, real = [], b.submit_stop

        def stop(*a):
            seen.append([o["status"] for o in b._all() if o["type"] == "stop"])
            return real(*a)
        b.submit_stop = stop
        r = self.again(b, data)
        r.run(max_minutes=5)
        self.assertEqual(seen, [["canceled"]])                # never two sell stops against one position
        self.assertEqual((r.book().qty, self.stops(b)), (29, 29))

    def test_others_round_trip_is_not_ours(self):
        b, clock, data = self.held()
        self.other(b, clock, "buy", 5)
        clock.t += timedelta(seconds=5)
        self.other(b, clock, "sell", 5)
        self.assertEqual(self.again(b, data).book().qty, 49)

    def test_unexplained_position_is_not_touched(self):
        b, clock, data = self.held()
        real = b.position
        b.position = lambda s: {**real(s), "qty": "30"}
        r = self.again(b, data)
        r.run(max_minutes=400)
        self.assertIn("flatten_refused", kinds(r))
        self.assertFalse(calls(b, "exit"))

    def test_end_of_day_keeps_trying_until_the_close(self):
        b, clock, data = self.held()
        real = b.submit_market

        def market(*a):
            if clock.now() < utc(15, 58):
                raise RuntimeError("POST /v2/orders -> 403: simulated failure")
            return real(*a)
        b.submit_market = market
        r = self.again(b, data)
        r.run(max_minutes=400)
        self.assertIsNone(b.position("QQQ"))

    def test_bare_seconds_on_a_normal_exit(self):
        """2026-12-22: 3.2 s from cancelling the stop to sending the exit, 2 s of them asleep."""
        r, b, clock, _ = make(utc(9, 40))
        sent = self.slow_cancel(b, clock, 0.3)
        t = {}
        cancel, market = b.cancel, b.submit_market
        b.cancel = lambda oid: (t.setdefault("cancel", clock.now()), cancel(oid))[1]
        b.submit_market = lambda *a: (t.setdefault("exit", clock.now()), market(*a))[1]
        r.run(max_minutes=120)
        self.assertEqual(len(sent), 1)
        self.assertLessEqual((t["exit"] - t["cancel"]).total_seconds(), 0.5)


class Connection(unittest.TestCase):
    def adapter(self, answers):
        log, answers = [], list(answers)

        def http(method, url, headers, body):
            log.append((method, url.split("/v2/")[1].split("?")[0], (body or {}).get("client_order_id")))
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
        return AlpacaPaper("PKX", "s", http=http, sleep=lambda s: None), log

    def test_reads_and_cancels_are_retried(self):
        for e in (urllib.error.URLError("reset"), TimeoutError(), ConnectionResetError(), ValueError("bad json"),
                  (503, None), (429, None)):
            a, log = self.adapter([e, (200, {"is_open": True, "next_open": "x", "next_close": "y"})])
            self.assertTrue(a.clock()["is_open"])
            a, log = self.adapter([e, (204, None)])
            a.cancel("x")
            self.assertEqual(len(log), 2)

    def test_lasting_failure_is_a_broker_error(self):
        a, log = self.adapter([urllib.error.URLError("down")] * 3)
        with self.assertRaises(BrokerError):
            a.position("QQQ")
        self.assertEqual(len(log), 3)

    def test_lost_answer_is_looked_up_before_sending_again(self):
        a, log = self.adapter([TimeoutError(), (200, {"id": "7", "status": "new", "client_order_id": "t-x-1"})])          # it had arrived
        self.assertEqual(a.submit_market("QQQ", 7, 1, "t-x-1")["id"], "7")
        self.assertEqual([m for m, *_ in log], ["POST", "GET"])
        a, log = self.adapter([TimeoutError(), (404, None), (200, {"id": "8", "status": "new"})])
        self.assertEqual(a.submit_market("QQQ", 7, 1, "t-x-1")["id"], "8")
        self.assertEqual([c for m, _, c in log if m == "POST"], ["t-x-1"] * 2)   # same id
        a, log = self.adapter([TimeoutError(), (404, None), (422, {"message": "client_order_id must be unique"}),
                               (200, {"id": "9", "status": "new", "client_order_id": "t-s-1"})])                          # it arrived in between
        self.assertEqual(a.submit_stop("QQQ", 7, 1, 520, "t-s-1")["id"], "9")
        for code in (408, 500, 502, 520, 599):                              # an answer that decides nothing
            a, log = self.adapter([(code, None), (200, {"id": "7", "status": "new", "client_order_id": "t-x-1"})])
            self.assertEqual(a.submit_market("QQQ", 7, 1, "t-x-1")["id"], "7")
            self.assertEqual([m for m, *_ in log], ["POST", "GET"])

    def test_entry_is_not_sent_twice(self):
        a, log = self.adapter([TimeoutError(), (404, None)])
        with self.assertRaises(BrokerError):
            a.submit_entry("QQQ", 7, 1, 500, "t-e-1")
        self.assertEqual([m for m, *_ in log], ["POST", "GET"])

    def test_refusals_are_not_repeated(self):
        for msg in ("client_order_id must be unique", "insufficient qty available"):
            a, log = self.adapter([(422, {"message": msg})])
            with self.assertRaises(RuntimeError):
                a.submit_market("QQQ", 7, 1, "t-x-1")
            self.assertEqual(len(log), 1)


if __name__ == "__main__":
    unittest.main()
