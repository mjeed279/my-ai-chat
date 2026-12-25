import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, timezone

import numpy as np

from trading.flow import (Client, LiveTradingBlocked, lee_ready, minute_table, ofi, retail_signs,
                          session_open_ns, symbol_day, tick_signs, touch, trade_arrays, _rfc)

try:
    import catboost  # noqa: F401
    import pandas as pd
    HAVE_ML = True
except ImportError:                                    # the plain unit job has no ML libraries
    HAVE_ML = False


def q(bid, ask, bs, as_, t0=0):
    n = len(bid)
    return {"t": np.arange(n, dtype="int64") + t0, "bid": np.array(bid, float), "ask": np.array(ask, float),
            "bs": np.array(bs, float), "as": np.array(as_, float)}


class Measures(unittest.TestCase):
    def test_tick_rule_inherits_on_zero_ticks(self):
        self.assertEqual(tick_signs(np.array([10, 10, 10.01, 10.01, 10.0, 10.0, 10.02])).tolist(),
                         [0, 0, 1, 1, -1, -1, 1])

    def test_retail_sub_penny_on_trf_only(self):
        p = np.array([100.0075, 100.0025, 100.005, 100.01, 100.0075])
        d = np.array([True, True, True, True, False])
        self.assertEqual(retail_signs(p, d).tolist(), [1, -1, 0, 0, 0])

    def test_ofi_bid_up_and_ask_size_drop(self):
        # bid steps up with 300 shares (+300); ask size falls 200 -> 50 at the same price (+150)
        x = q([10.00, 10.01, 10.01], [10.02, 10.02, 10.02], [100, 300, 300], [200, 200, 50])
        depth = np.mean((x["bs"] + x["as"]) / 2)
        self.assertAlmostEqual(ofi(x), (300 + 150) / depth)
        # mirrored book gives the opposite sign
        y = q([10.00, 10.00, 10.00], [10.02, 10.01, 10.01], [200, 200, 50], [100, 300, 300])
        self.assertAlmostEqual(ofi(y), -ofi(x))

    def test_lee_ready_against_prevailing_quote(self):
        quotes = q([10.00, 10.02], [10.02, 10.04], [100, 100], [100, 100], t0=0)
        tt = np.array([0, 0, 1, 1])                    # two trades on quote 0, two on quote 1
        tp = np.array([10.02, 10.00, 10.03, 10.03])     # buy, sell, at mid (tick zero -> inherits sell)
        imb, agree, n = lee_ready(tt, tp, np.array([100, 100, 100, 50.0]), quotes)
        self.assertEqual(n, 4)
        self.assertAlmostEqual(imb, (100 - 100 + 100 + 50) / 350)   # 10.03 > 10.02... is up-tick: buy
        self.assertTrue(0 <= agree <= 1)

    def test_microprice_leans_to_the_thin_side(self):
        t = touch(q([10.00], [10.02], [900], [100]))
        self.assertAlmostEqual(t["mid"], 10.01)
        self.assertGreater(t["micro_dev_bps"], 0)       # big bid, thin ask: next move is up
        self.assertAlmostEqual(t["depth_imb"], 0.8)
        self.assertAlmostEqual(t["spread_bps"], 0.02 / 10.01 * 1e4)

    def test_irregular_prints_are_ignored(self):
        o = session_open_ns(date(2026, 12, 21))
        rows = [{"t": _rfc(o + 10**9), "p": 100.0, "s": 100, "c": ["@"], "x": "P"},
                {"t": _rfc(o + 2 * 10**9), "p": 100.5, "s": 9999, "c": ["@", "W"], "x": "D"},
                {"t": _rfc(o + 3 * 10**9), "p": 100.01, "s": 200, "c": ["@", "F", "I"], "x": "Q"}]
        mt = minute_table(trade_arrays(rows), o)
        self.assertEqual(mt["vol"][0], 300)
        self.assertEqual(mt["signed"][0], 200)          # uptick on the regular prints only
        self.assertEqual(mt["close"][5], 100.01)        # carried forward


class FakeTape:
    """Deterministic SIP tape: a trade every 2 s and a quote every second around a random walk."""

    def __init__(self, day):
        self.o = session_open_ns(day)
        rng = np.random.default_rng(1)
        n = 390 * 60 + 900
        self.px = 100 + np.cumsum(rng.choice([-0.01, 0, 0.01], n))
        self.calls = 0

    def __call__(self, url, headers):
        self.calls += 1
        u = urllib.parse.urlparse(url)
        qs = dict(urllib.parse.parse_qsl(u.query))
        kind = u.path.rsplit("/", 1)[1]
        a = np.datetime64(qs["start"][:-1], "ns").astype("int64")
        b = np.datetime64(qs["end"][:-1], "ns").astype("int64")
        step = 2 if kind == "trades" else 1
        secs = [s for s in range(-900, 390 * 60, step) if a <= self.o + s * 10**9 <= b]
        off = int(qs.get("page_token", 0))
        chunk = secs[off:off + int(qs["limit"])]
        out = []
        for s in chunk:
            p = float(self.px[s + 900])
            t = _rfc(self.o + s * 10**9 + 500)
            if kind == "trades":
                out.append({"t": t, "p": round(p + 0.0075, 4) if s % 10 == 0 else p, "s": 100,
                            "x": "D" if s % 10 == 0 else "P", "c": ["@"] if s >= 0 else ["@", "T"]})
            else:
                out.append({"t": t, "bp": round(p - 0.01, 2), "ap": round(p + 0.01, 2), "bs": 300, "as": 200})
        nxt = off + len(chunk)
        return {kind: {qs["symbols"]: out}, "next_page_token": str(nxt) if nxt < len(secs) else None}


class Download(unittest.TestCase):
    def test_paper_key_only(self):
        with self.assertRaises(LiveTradingBlocked):
            Client("AK123", "x")

    def test_retries_rate_limit_then_succeeds(self):
        calls = []

        def getter(url, headers):
            calls.append(url)
            if len(calls) < 3:
                raise urllib.error.HTTPError(url, 429, "too many", {}, None)
            return {"ok": 1}

        sleeps = []
        c = Client("PKTEST", "s", getter=getter, sleep=sleeps.append)
        self.assertEqual(c.get("u"), {"ok": 1})
        self.assertEqual(len(calls), 3)
        self.assertIn(1.0, sleeps)                    # back-off after the first 429

    def test_other_http_errors_are_not_retried(self):
        def getter(url, headers):
            raise urllib.error.HTTPError(url, 403, "forbidden", {}, None)
        with self.assertRaises(urllib.error.HTTPError):
            Client("PKTEST", "s", getter=getter, sleep=lambda s: None).get("u")

    def test_symbol_day_end_to_end_with_pagination(self):
        day = date(2026, 12, 21)
        tape = FakeTape(day)
        rows = symbol_day("QQQ", day, Client("PKTEST", "s", getter=tape, sleep=lambda s: None))
        self.assertEqual(len(rows), 75)               # 09:45 .. 15:55 every 5 minutes
        r = rows[10]
        self.assertEqual(r["minute"], 65)
        self.assertAlmostEqual(r["spread_bps"], 0.02 / r["mid"] * 1e4, places=6)
        self.assertGreater(r["micro_dev_bps"], 0)      # 300 bid vs 200 ask
        self.assertEqual(r["quote_rate"], 1.0)
        self.assertEqual(r["lr_trades"], 30)
        self.assertGreater(r["retail_share_30"], 0)    # every 10th print is a sub-penny TRF buy
        self.assertEqual(r["retail_imb_30"], 1.0)
        for k in ("ofi_60", "imb_5", "cvd_day", "vwap_dist", "poc_dist", "ret_30"):
            self.assertTrue(np.isfinite(r[k]), k)
        self.assertEqual(tape.calls, 2 + 75)          # trades in two pages, one quote window per decision


class FetchLoop(unittest.TestCase):
    def test_writes_each_symbol_day_once_and_skips_existing(self):
        from trading import flow
        day = date(2026, 12, 21)
        tape = FakeTape(day)
        with tempfile.TemporaryDirectory() as tmp:
            c = Client("PKTEST", "s", getter=tape, sleep=lambda s: None)
            n = flow.fetch(["QQQ", "SPY"], [day], tmp, c, log=lambda *a, **k: None, busy=lambda: False)
            self.assertEqual(n, 2)
            self.assertEqual(sorted(os.listdir(tmp)), ["QQQ_2026-12-21.csv", "SPY_2026-12-21.csv", "origin.json"])
            self.assertEqual((flow.origin(tmp)["origin"], flow.origin(tmp)["missing"]), ("fetched", []))
            calls = tape.calls
            self.assertEqual(flow.fetch(["QQQ", "SPY"], [day], tmp, c, log=lambda *a, **k: None,
                                        busy=lambda: False), 0)
            self.assertEqual(tape.calls, calls)

    def test_stands_aside_during_market_hours(self):
        from trading import flow
        day = date(2026, 12, 21)
        tape = FakeTape(day)
        with tempfile.TemporaryDirectory() as tmp:
            c = Client("PKTEST", "s", getter=tape, sleep=lambda s: None)
            self.assertEqual(flow.fetch(["QQQ"], [day], tmp, c, log=lambda *a, **k: None, busy=lambda: True), 0)
            self.assertEqual(tape.calls, 0)
        self.assertTrue(flow.market_busy(datetime(2026, 12, 22, 14, 0, tzinfo=timezone.utc)))    # 09:00 NY
        self.assertFalse(flow.market_busy(datetime(2026, 12, 22, 21, 20, tzinfo=timezone.utc)))  # 16:20 NY
        self.assertFalse(flow.market_busy(datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc)))  # Saturday
        self.assertFalse(flow.market_busy(datetime(2026, 12, 25, 18, 0, tzinfo=timezone.utc)))  # Christmas: no session, no reason to wait

    def test_rate_limit_is_shared_across_threads(self):
        import threading as th
        slots, lock = [], th.Lock()

        def getter(url, headers):
            return {}
        c = Client("PKTEST", "s", per_min=600, getter=getter)
        ts = [th.Thread(target=lambda: [c.get("u") for _ in range(5)]) for _ in range(3)]
        import time
        t0 = time.monotonic()
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertGreaterEqual(time.monotonic() - t0, 14 * 0.1 - 0.05)   # 15 calls, 0.1 s apart
        self.assertEqual(c.requests, 15)


@unittest.skipUnless(HAVE_ML, "needs numpy, pandas and catboost (trading/requirements-ml.txt)")
class Study(unittest.TestCase):
    def make(self, tmp, days=34, planted=True):
        from trading import flow
        rng = np.random.default_rng(7)
        cols = flow.FLOW + [c for c in flow.BARS if c != "minute"]
        for i in range(days):
            day = date(2026, 1, 1).toordinal() + i
            for sym in ("SPY", "QQQ"):
                n = 75
                f = {c: rng.normal(size=n) for c in cols}
                f["spread_bps"] = np.full(n, 0.3)
                mid = [100.0]
                for k in range(1, n):            # the next 5-minute move follows ofi_60 now
                    mid.append(mid[-1] * (1 + ((3.0 * f["ofi_60"][k - 1]) if planted else 0) / 1e4
                                          + rng.normal() * 2e-4))
                df = pd.DataFrame({"symbol": sym, "date": date.fromordinal(day).isoformat(),
                                   "minute": np.arange(15, 390, 5), "mid": mid, "touch_size": 5.0,
                                   "lr_tick_agree": 0.8, **f})
                df.to_csv(os.path.join(tmp, f"{sym}_{i}.csv"), index=False)

    def test_planted_flow_signal_is_found_out_of_sample_and_bars_alone_miss_it(self):
        from trading import flow
        with tempfile.TemporaryDirectory() as tmp:
            self.make(tmp)
            res = flow.study(tmp, n_trials=10, horizons=(5,))
            r = res["h5"]
            self.assertEqual(r["test_days"], 14)
            self.assertGreater(r["catboost_flow"]["ic_mean"], 0.5)
            self.assertLess(abs(r["catboost_bars"]["ic_mean"]), 0.15)
            self.assertGreater(r["rule_ofi"]["slip_0.25"]["net_bps"], 0)
            self.assertGreater(r["catboost_flow"]["slip_0.0"]["net_bps"], r["catboost_flow"]["slip_1.0"]["net_bps"])
            self.assertEqual(res["information_coefficient_5m"] and next(iter(res["information_coefficient_5m"])), "ofi_60")
            self.assertIn("SPY.ret_1 -> QQQ.move_5", res["lead_lag"])
            self.assertIn("h = 5 min", flow.report(res))

    def test_no_signal_no_edge(self):
        from trading import flow
        with tempfile.TemporaryDirectory() as tmp:
            self.make(tmp, planted=False)
            r = flow.study(tmp, n_trials=10, horizons=(5,))["h5"]
            for name in flow.MODELS:
                self.assertNotEqual(r[name]["verdict"], "candidate_for_paper_trading", name)


if __name__ == "__main__":
    unittest.main()
