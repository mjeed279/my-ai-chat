"""The stocks-in-play runner on an invented market served through the real client's URLs."""
import copy
import hashlib
import json
import math
import os
import tempfile
import unittest
import urllib.parse
import zlib
from datetime import date, timedelta
from unittest import mock

import numpy as np

from trading import evidence as E
from trading import gate as G
from trading import inplay as I
from trading import inplay_data as D
from trading import inplay_run as R

DAYS = [d.isoformat() for d in (date(2024, 3, 1) + timedelta(days=i) for i in range(45)) if d.weekday() < 5]
FEES = I.Fees([("2000-01-01", 27.8)], [("2000-01-01", .000166)], "2099-12-31")
NAMES = [f"A{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(80)]


class Market:
    """HTTP in, invented rows out. Every request is kept."""

    def __init__(self):
        self.requests, self.urls, self.made = 0, [], {}

    def day(self, s, d):
        if (s, d) not in self.made:
            rng = np.random.default_rng(zlib.crc32(f"{s}{d}".encode()))
            t = np.sort(np.r_[rng.uniform(0, 300, 80), rng.uniform(300, 23400, 600)])
            p = np.round(50 * np.exp(np.cumsum(rng.normal(0, 6e-4, len(t)))), 2)
            self.made[s, d] = (t, p, rng.integers(1, 9, len(t)) * 100, rng.integers(5, 50, (2, len(t))), float(rng.lognormal(0, .8)))
        return self.made[s, d]

    def get(self, url):
        self.requests += 1
        self.urls.append(url)
        u = urllib.parse.urlparse(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if "corporate-actions" in url:
            return {"corporate_actions": {}}
        if u.path.endswith("/bars"):
            out = {}
            for s in q["symbols"].split(","):
                if q["timeframe"] == "1Day":
                    out[s] = [{"t": f"{d}T04:00:00Z", "o": 50, "h": 51, "l": 49, "c": 50, "v": 2e6} for d in DAYS if q["start"] <= d <= q["end"]]
                else:
                    d = q["start"][:10]
                    out[s] = [{"t": q["start"], "o": 50, "h": 51, "l": 49, "c": 50, "v": 1e5 * self.day(s, d)[4]}]
            return {"bars": out}
        kind, s, d = u.path.rsplit("/", 1)[1], q["symbols"], q["start"][:10]
        t, p, n, sz, _ = self.day(s, d)
        a, b = D.seconds(d, [q["start"]])[0], D.seconds(d, [q["end"]])[0]
        i = np.flatnonzero((t >= a) & (t <= b))
        at = lambda j: D.rfc(d, float(t[j]))  # noqa: E731
        if kind == "trades":
            return {"trades": {s: [{"t": at(j), "p": float(p[j]), "s": int(n[j]), "c": ["@"]} for j in i]}}
        return {"quotes": {s: [{"t": at(j), "bp": round(float(p[j]) - .01, 2), "ap": round(float(p[j]) + .01, 2), "bs": int(sz[0][j]), "as": int(sz[1][j])} for j in i]}}


def broker(path):
    if "calendar" in path:
        q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(path).query).items()}
        return [{"date": d, "open": "09:30", "close": "16:00"} for d in DAYS if q["start"] <= d <= q["end"]]
    return [{"symbol": s, "exchange": "NYSE", "name": f"Company {s}", "status": "active"} for s in NAMES]


def source(first=DAYS[16], last=DAYS[18]):
    m = Market()
    return R.Source(m, broker, first, last, log=lambda *a, **k: None), m


QUIET = dict(busy=lambda: False, log=lambda *a, **k: None)


def unlocked(case):
    """Invented prices: these tests may compute outcomes. The lock itself is tested below."""
    for k in ("locked", "claim"):
        p = mock.patch.object(R, k, lambda *a: {})
        p.start()
        case.addCleanup(p.stop)


class Runner(unittest.TestCase):
    def setUp(self):
        unlocked(self)

    def test_a_dry_run_reads_nothing_after_the_order(self):
        src, m = source()
        r = R.stretch(src, DAYS[16:19], "BC", None, None, **QUIET)
        self.assertTrue(r["dry"] and r["orders"]["B"] and r["orders"]["C"])
        self.assertEqual({k for v in r["orders"].values() for x in v for k in x}, {"day", "symbol", "sent", "ordered"})
        for u in m.urls:
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(u).query).items()}
            if "/trades" in u or "/quotes" in u:
                self.assertLessEqual(D.seconds(q["start"][:10], [q["end"]])[0], I.WINDOW)

    def test_only_the_twenty_cost_a_tape_and_each_opening_is_read_once(self):
        src, m = source()
        R.orders(src, DAYS[17], "B", None, 1e5)
        self.assertEqual(sum("/trades" in u for u in m.urls), I.TOP)
        self.assertTrue(all("feed=iex" in u for u in m.urls if "/trades" in u))
        n = m.requests
        R.orders(src, DAYS[18], "B", None, 1e5)
        opening = [u for u in m.urls[n:] if "5Min" in u]
        self.assertEqual(len(opening), 2)                                  # one new day on each feed

    def test_results_equal_the_engine_on_the_full_tape(self):
        src, m = source()
        r = R.stretch(src, DAYS[16:19], "B", None, FEES, **QUIET)
        rows, filled = r["orders"]["B"], 0
        for x in rows:
            t, p, n, sz, _ = m.day(x["symbol"], x["day"])
            k = I.Tape(np.round(t, 6), p, n.astype(float), np.round(t, 6), np.round(p - .01, 2), np.round(p + .01, 2), sz[0].astype(float) * D.size_unit(x["day"]), sz[1].astype(float) * D.size_unit(x["day"]))
            o = I.Order(x["symbol"], x["sent"], x["trigger"], x["limit"], x["atr"], x["ordered"], ())
            w = I.simulate(o, k, FEES.on(x["day"]))
            self.assertEqual((x["status"], x["qty"], x["reason"]), (w.status, w.qty, w.reason))
            self.assertAlmostEqual(x["pnl"], w.pnl, places=6)
            w = I.simulate(o, k, FEES.on(x["day"]), infer=False)
            self.assertEqual((x["quiet"]["status"], x["quiet"]["qty"], x["quiet"]["entry"]), (w.status, w.qty, [[round(t, 6), n, round(p, 6), round(h, 6)] for t, n, p, h in w.entry]))
            filled += w.qty > 0
        self.assertGreater(filled, 5)

    def test_cutting_the_period_changes_nothing(self):
        whole = R.stretch(source()[0], DAYS[16:20], "BC", [870.0, 900.0, 1100.0], FEES, **QUIET)
        a = R.stretch(source(DAYS[16], DAYS[17])[0], DAYS[16:18], "BC", [870.0, 900.0, 1100.0], FEES, **QUIET)
        b = R.stretch(source(DAYS[18], DAYS[19])[0], DAYS[18:20], "BC", [870.0, 900.0, 1100.0], FEES, **QUIET)
        for v in "BC":
            self.assertEqual(whole["orders"][v], a["orders"][v] + b["orders"][v])

    def test_too_few_earlier_sessions_stop_the_run(self):
        src, _ = source(DAYS[3], DAYS[4])
        with self.assertRaises(I.MissingData):
            R.orders(src, DAYS[3], "B", None, 1e5)

    def test_market_hours_stop_it(self):
        with self.assertRaises(SystemExit):
            R.stretch(source()[0], DAYS[16:17], "B", None, None, busy=lambda: True, log=lambda *a, **k: None)


class Lock(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        for p in R.FROZEN:
            os.makedirs(os.path.dirname(os.path.join(self.t.name, p)), exist_ok=True)
            with open(os.path.join(self.t.name, p), "w") as f:
                f.write(p)
        files = {p: R.digest(os.path.join(self.t.name, p)) for p in R.FROZEN}
        self.lock = {"developer": "claude", "review": {"comment": 7}, "sha256": files}
        self.comment = {"user": {"login": "mjeed279"}, "performed_via_github_app": {"slug": "chatgpt-codex-connector"}, "created_at": "2026-12-24T10:00:00Z", "updated_at": "2026-12-24T10:00:00Z",
                        "body": f"I checked the files.\nAPPROVE stocks-in-play {G.digest_of(files)}\n"}
        p = mock.patch.object(G, "read_comment", lambda n: copy.deepcopy(self.comment))
        p.start()
        self.addCleanup(p.stop)

    def write(self, k):
        with open(os.path.join(self.t.name, "trading", "prereg", "stocks-in-play.lock.json"), "w") as f:
            json.dump(k, f)

    def test_today_nothing_can_be_judged(self):
        with self.assertRaises(R.NotLocked):
            R.locked()
        for cmd in (["collect", "--first", "2024-01-02", "--last", "2024-01-05"], ["judge", "--parts", "x"]):
            with self.assertRaises(R.NotLocked):
                R.main([*cmd, "--out", os.devnull])

    def test_a_complete_lock_opens_and_any_flaw_closes_it(self):
        self.write(self.lock)
        self.assertEqual(R.locked(self.t.name)["developer"], "claude")
        for change in (lambda k: k.pop("review"), lambda k: k["review"].pop("comment"), lambda k: k["review"].update(comment="7"),
                       lambda k: k["sha256"].pop(R.FROZEN[0]), lambda k: k["sha256"].update({R.FROZEN[1]: "0" * 64})):
            k = copy.deepcopy(self.lock)
            change(k)
            self.write(k)
            with self.assertRaises(R.NotLocked):
                R.locked(self.t.name)
        self.write(self.lock)
        with open(os.path.join(self.t.name, R.FROZEN[2]), "a") as f:
            f.write(" ")
        with self.assertRaises(R.NotLocked):
            R.locked(self.t.name)

    def test_only_the_reviewer_or_the_owner_can_write_the_approval(self):
        self.write(self.lock)
        good = copy.deepcopy(self.comment)
        self.comment["performed_via_github_app"] = None          # the owner, by hand
        R.locked(self.t.name)
        other = good["body"].replace(" stocks-in-play ", " vwap-reclaim ")
        for change in ({"performed_via_github_app": {"slug": "claude"}}, {"performed_via_github_app": {}}, {"user": {"login": "somebody"}}, {"updated_at": "2026-12-24T10:00:01Z"},
                       {"body": "APPROVE stocks-in-play " + "0" * 64}, {"body": other}, {"body": "not yet: " + good["body"].split("\n")[1]}, {"body": ""}):
            self.comment = {**good, **change}
            with self.subTest(change), self.assertRaises(R.NotLocked):
                R.locked(self.t.name)
        for k in good:
            self.comment = {a: b for a, b in good.items() if a != k}
            with self.subTest(missing=k), self.assertRaises(R.NotLocked):
                R.locked(self.t.name)
        with mock.patch.object(G, "read_comment", side_effect=TimeoutError), self.assertRaises(R.NotLocked):
            R.locked(self.t.name)

    def test_fees_and_delays_must_be_proven_first(self):
        with open(os.path.join(R.PREREG, "fees.json"), encoding="utf-8") as f:
            table = json.load(f)
        p = os.path.join(self.t.name, "fees.json")
        for v in (False, None, "yes", 1):
            with open(p, "w") as f:
                json.dump({**table, "verified": v}, f)
            with self.assertRaises(I.MissingData):
                R.fees(p)
        for k in ("sec_usd_per_million", "taf_per_share"):
            days = [x[0] for x in table[k]]
            self.assertEqual(days, sorted(set(days)))
        self.assertIsInstance(R.fees(), I.Fees)
        p = os.path.join(self.t.name, "d.json")
        for n, ok in ((4, False), (5, True)):
            with open(p, "w") as f:
                json.dump({"sessions": [{"day": f"2026-12-{20 + i}", "seconds_after_window": 870 + i} for i in range(n)]}, f)
            if ok:
                self.assertEqual(R.delays(p), [870, 871, 872, 873, 874])
            else:
                with self.assertRaises(I.MissingData):
                    R.delays(p)


class Judge(unittest.TestCase):
    def setUp(self):
        unlocked(self)

    def study(self, edge):
        """Invented rows over the registered years, one session in four."""
        rng, d, cal, table = np.random.default_rng(3), date(2016, 1, 26), [], E.fee_table()
        while d <= date(2026, 12, 21):
            cal.append(d.isoformat())
            d += timedelta(days=6 if d.weekday() == 0 else 1 if d.weekday() < 4 else 3)
        data = {}
        for v in "BC":
            rows = []
            for day in (x for x in cal if x >= R.TRAIN[v][0]):
                for i in range(4):
                    x = rng.normal(size=5)
                    bps = float(rng.normal(edge, 60) + (edge and 15 * x[1]))
                    pnl = bps / 1e4 * 5000
                    out = (pnl + 5000 + E.sale_fee(table, day, [(0, 100, 0.0, 0)])) / (100 * (1 - E.sale_fee(table, day, [(0, 1, 1.0, 0)]) + E.sale_fee(table, day, [(0, 1, 0.0, 0)])))
                    stress = 100 * (.02 + (50 + out) * I.SLIP) + E.sale_fee(table, day, [(0, 100, out, 0)])
                    rows.append({"day": day, "symbol": f"S{i}", "sent": 305.0, "x": list(x), "status": "filled", "qty": 100, "bps": bps, "pnl": pnl, "stress": stress, "entry_from": 399.0, "exit_from": 23199.0, "planned_risk": 20.0,
                                 "reason": "close", "carried": 0.0, "entry": [[400, 100, 50.0, .01]], "exit": [[23200, 100, out, .01]]})
            for r in rows:
                r["quiet"] = {k: r[k] for k in ("status", "qty", "bps", "pnl", "stress", "entry_from", "exit_from", "planned_risk", "reason", "carried", "entry", "exit")}
            data[v] = rows
        return data, cal

    def test_noise_fails_and_a_planted_edge_is_found(self):
        for edge, found in ((0, False), (12, True)):
            data, cal = self.study(edge)
            r = R.judge(data, cal, draws=400)
            self.assertEqual(len(r["tests"]), 16)
            self.assertEqual((r["tests"]["B"]["reject"], r["tests"]["C"]["reject"]), (found, found))
            self.assertEqual(r["tests"]["B:trade_imbalance"]["reject"], found)
            e = E.evaluate(r["records"]["B"], R.EQUITY, n_trials=10)
            self.assertEqual(e["profitability"]["gates"]["record_agrees_with_its_trades"]["result"], "pass")
            self.assertEqual(e["profitability"]["gates"]["timing_cost"]["value"], "inside the fills")
            self.assertEqual(e["profitability"]["gates"]["every_registered_session"]["result"], "fail")     # one session in four
            self.assertNotEqual(e["profitability"]["verdict"], "met")                                 # no independent recomputation yet

    def test_the_worse_reading_of_a_silence_decides(self):
        """An edge that exists only when silences are halts, or only when they are not, is no edge."""
        for worse in ("halt", "quiet"):
            data, cal = self.study(12)
            for r in data["B"]:
                x = r if worse == "halt" else r["quiet"]
                x["pnl"], x["bps"] = -abs(x["pnl"]), -abs(x["bps"])
            r = R.judge(data, cal, draws=400)
            self.assertEqual((r["tests"]["B"]["reject"], r["tests"]["C"]["reject"]), (False, True))
            self.assertEqual(set(r["records"]["B"]["variants"]), {"quiet"})
            self.assertIn("also_quiet", E.evaluate(r["records"]["B"], R.EQUITY, n_trials=10)["profitability"]["gates"])

    def test_a_missing_reading_stops_the_judgement(self):
        data, cal = self.study(12)
        del data["B"][-1]["quiet"]
        with self.assertRaises(KeyError):
            R.judge(data, cal, draws=50)
        data, cal = self.study(12)
        r = R.judge(data, cal, draws=50)["records"]["B"]
        r.pop("variants")
        e = E.evaluate(r, R.EQUITY, n_trials=10)["profitability"]
        self.assertEqual(e["gates"]["also_quiet"]["result"], "missing")
        self.assertNotEqual(e["verdict"], "met")

    def test_an_official_halt_holds_under_both_readings(self):
        """The tape trades on every second; only the list knows of the halt."""
        t = np.arange(0.0, 23400.0, 1.0)
        n = len(t)
        k = I.Tape(t, np.where(t < 400, 10.0, 10.2), np.full(n, 100.0), t, np.where(t < 400, 9.99, 10.19), np.where(t < 400, 10.0, 10.2), np.full(n, 1e5), np.full(n, 1e5))
        o = I.Order("A", 305.0, 10.1, 10.3, 2.0, 100, ())
        fee = FEES.on("2024-03-25")
        for halts, first in (((), 401.0), ([(380.0, 900.0)], 900.0)):
            for r in R.both(o, k, fee, I.CLOSE, None, halts):
                self.assertGreaterEqual(r.entry[0][0], first)
                self.assertLess(r.entry[0][0], first + 3)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.json")
            with open(p, "w") as f:
                json.dump({"halts": {"2024-03-25": {"A": [[380, 900]]}}}, f)
            self.assertEqual((R.official("2024-03-25", "A", p), R.official("2024-03-26", "A", p)), ([(380.0, 900.0)], []))
        self.assertEqual(R.official("2024-03-25", "A"), [])

    def test_every_session_exactly_once(self):
        cal = [d for d in ("2020-08-17", "2023-01-03", "2024-01-02", "2026-12-21")]
        part = lambda days, v="BC", dry=False: {"dry": dry, "versions": v, "days": days, "orders": {x: [] for x in v}}  # noqa: E731
        self.assertEqual(R.join([part(cal[:2]), part(cal[2:])], cal), {"B": [], "C": []})
        for parts in ([part(cal[:2])], [part(cal), part(cal[:1])], [part(cal, "B")], [part(cal, dry=True)]):
            with self.assertRaises(I.MissingData):
                R.join(parts, cal)

    def test_the_delay_of_a_day_does_not_depend_on_the_stretch(self):
        s = [870.0, 880.0, 890.0]
        self.assertEqual(R.delay_on("2024-05-15", s), R.delay_on("2024-05-15", s))
        self.assertEqual({R.delay_on(d, s) for d in DAYS}, set(s))


if __name__ == "__main__":
    unittest.main()
