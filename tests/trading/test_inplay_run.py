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
    return R.Source(m, broker, first, last, log=lambda *a, **k: None, busy=lambda: False), m


QUIET = dict(busy=lambda: False, log=lambda *a, **k: None)


def unlocked(case):
    """Invented prices: these tests may compute outcomes. The lock itself is tested below."""
    names = {"lock_sha256": "1" * 64, "code_sha256": "2" * 64, "approval": {"comment": 7, "sha256": "3" * 64}}
    for k in ("locked", "claim", "official", "halts_known"):
        p = mock.patch.object(R, k, lambda *a, k=k: {"names": names} if k == "locked" else "5" * 40 if k == "claim" else [])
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


TRIALS = {"trials": [{"id": "stocks-in-play", "configs": 16, "symbols": ["many"]}, {"configs": 9, "symbols": ["QQQ"]}]}


class Data(unittest.TestCase):
    """What is missing at the source is not a zero, and what was read has a fingerprint."""

    def setUp(self):
        unlocked(self)

    def test_fourteen_true_ranges_need_fifteen_bars(self):
        src, _ = source()
        day, back = DAYS[17], DAYS[2:17]
        first = src.daily["AAA"][back[0]]
        self.assertAlmostEqual(src.eligible(day)["AAA"], 2.0)
        src.daily["AAA"][back[0]] = {**first, "c": 80.0}        # only the close of the 15th bar back: it enters the first range
        self.assertAlmostEqual(src.eligible(day)["AAA"], (13 * 2 + 31) / 14)
        src.daily["AAA"][back[0]] = {**first, "v": 1.0, "h": 900.0}      # its own volume and range do not
        self.assertAlmostEqual(src.eligible(day)["AAA"], 2.0)
        del src.daily["AAA"][back[0]]
        self.assertNotIn("AAA", src.eligible(day))

    def market(self, lost, traded):
        """The 5-minute bar of ``lost`` (day, ticker) is absent; the tape shows a trade there or not."""
        src, m = source()
        whole = m.get

        def get(url):
            u = urllib.parse.urlparse(url)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            if q.get("timeframe") == "5Min":
                got = whole(url)
                return {"bars": {s: b for s, b in got["bars"].items() if (q["start"][:10], s) not in lost}}
            if u.path.endswith("/trades") and D.seconds(q["start"][:10], [q["end"]])[0] == I.WINDOW - 1e-3:
                m.requests += 1
                return {"trades": {s: [{"t": q["start"], "p": 50.0, "s": 100, "c": ["@"]}] for s in q["symbols"].split(",") if traded}}
            return whole(url)
        m.get = get
        return src

    def test_a_missing_bar_is_a_zero_only_when_the_tape_agrees(self):
        day = DAYS[17]
        for lost in ({(DAYS[10], "AAA")}, {(day, "AAA")}):
            src = self.market(lost, traded=False)
            _, no, info = R.orders(src, day, "B", None, 1e5)
            self.assertEqual(src.open5[next(iter(lost))[0], "iex"]["AAA"], 0.0)
            self.assertNotIn("opening_volume_unknown", info["no"])
            _, no, info = R.orders(self.market(lost, traded=True), day, "B", None, 1e5)
            self.assertIn({"symbol": "AAA", "reason": "opening_volume_unknown"}, no)
        for lost in ({(DAYS[10], s) for s in NAMES[:3]}, {(DAYS[10], s) for s in NAMES}):      # over 2 %, and a whole day
            with self.assertRaises(I.MissingData):
                R.orders(self.market(lost, traded=len(lost) < 80), day, "B", None, 1e5)

    def test_market_hours_stop_the_next_request(self):
        src, m = source()
        n = m.requests + 30
        with self.assertRaises(SystemExit):
            R.stretch(src, DAYS[16:20], "B", None, None, busy=lambda: m.requests >= n, log=lambda *a, **k: None)
        self.assertLessEqual(m.requests, n + R.WORKERS)

    def test_what_was_done_is_kept_and_can_be_continued(self):
        kept, left = [], [0]

        def save(x):
            kept.append(json.loads(json.dumps(x, default=float, allow_nan=False)))
            left[0] += 1
        with self.assertRaises(SystemExit):
            R.stretch(source()[0], DAYS[16:20], "BC", [900.0], FEES, busy=lambda: left[0] == 2, log=lambda *a, **k: None, save=save)
        self.assertEqual(kept[-1]["days"], DAYS[16:18])
        self.assertEqual(kept[-1]["rows_sha256"], R.rows_sha(kept[-1]))
        rest = R.stretch(source(DAYS[18], DAYS[19])[0], DAYS[18:20], "BC", [900.0], FEES, **QUIET)
        whole = R.stretch(source()[0], DAYS[16:20], "BC", [900.0], FEES, **QUIET)
        for v in "BC":
            self.assertEqual(json.dumps(whole["orders"][v], default=float), json.dumps(kept[-1]["orders"][v] + rest["orders"][v], default=float))

    def test_the_data_has_a_fingerprint(self):
        a, b = (R.stretch(source()[0], DAYS[16:17], "B", None, None, **QUIET) for _ in range(2))
        self.assertEqual(a["data_sha256"], b["data_sha256"])
        src, m = source()
        t, p, n, sz, v = m.day(NAMES[0], DAYS[12])
        m.made[NAMES[0], DAYS[12]] = (t, p, n, sz, v * 1.0001)           # the source corrected one bar
        self.assertNotEqual(R.stretch(src, DAYS[16:17], "B", None, None, **QUIET)["data_sha256"], a["data_sha256"])

    def test_the_next_session_has_its_own_name_halts_and_closing_time(self):
        src, m = source(DAYS[16], DAYS[17])
        day, nxt = DAYS[16], DAYS[17]
        src.close[nxt] = 12600.0                                # an early close
        src.who.before["NEW"] = [(nxt, "AAA")]
        src.who.ended["AAA"] = [nxt]
        k, d, name = src.next_day(day, "AAA")
        self.assertEqual((d, name), (nxt, "NEW"))
        self.assertLess(k.t[-1], 12600.0)
        asked, seen = [], []
        o = I.Order("AAA", 305.0, 50.0, 50.2, 2.0, 10, ())

        def both(o, k, fee, close, nxt=None, halts=(), next_close=None):
            if nxt is None:
                raise I.MissingData("the next session is unknown")
            seen.append(next_close)
            return I.Result("AAA", "not_filled"), I.Result("AAA", "not_filled")
        with mock.patch.object(R, "both", both), mock.patch.object(R, "official", lambda d, s: asked.append((d, s)) or []):
            r = R.play(src, day, [o], None)
        self.assertEqual((seen, r[0][2]), ([12600.0], nxt))
        self.assertIn((nxt, "NEW"), asked)
        self.assertNotIn((nxt, "AAA"), asked)
        src.who.before.clear()                                  # it was bought: the ticker belongs to nobody we know
        self.assertIsNone(src.next_day(day, "AAA"))

    def carried(self, factors, price):
        """Ten shares caught at 50 by a halt to the close; the next session trades at ``price``."""
        src, _ = source(DAYS[16], DAYS[17])
        day, nxt = DAYS[16], DAYS[17]

        def flat(p, end):
            t = np.arange(0.0, end)
            one = np.ones(len(t))
            return I.Tape(t, p * one, 100 * one, t, (p - .01) * one, (p + .01) * one, 5000 * one, 5000 * one)
        src.tape = lambda d, s, a, b, feed="sip", lag=0.0: flat(50.0, 2000.0) if d == day else flat(price, 23000.0)
        src.who.factors = factors
        return R.play(src, day, [I.Order("AAA", 305.0, 50.0, 50.2, 2.0, 10, ())], lambda n, p: 0.0)[0]

    def test_each_order_says_whether_its_tape_was_silent(self):
        r = R.stretch(source()[0], DAYS[16:19], "B", None, FEES, **QUIET)["orders"]["B"]
        self.assertEqual({type(x["silence"]) for x in r}, {bool})
        self.assertTrue(all(R.whole_row(x) for x in r))
        self.assertIs(self.carried({}, 50.0)[3], True)          # its first session ended in silence
        t = np.arange(0.0, 23400.0)
        src, _ = source(DAYS[16], DAYS[17])
        src.tape = lambda *a, **k: I.Tape(t, 0 * t + 49, 0 * t + 1, t, 0 * t + 49, 0 * t + 49.1, 0 * t + 1, 0 * t + 1)
        self.assertIs(R.play(src, DAYS[16], [I.Order("AAA", 305.0, 50.0, 50.2, 2.0, 10, ())], lambda n, p: 0.0)[0][3], False)

    def test_an_overnight_split_is_no_profit(self):
        nxt = DAYS[17]
        for factors, price in (({"AAA": [(nxt, .1)]}, 500.0), ({"AAA": [(nxt, 2.0)]}, 25.0), ({}, 50.0)):
            for r in self.carried(factors, price)[:2]:
                self.assertEqual((r.reason, r.qty, sum(x[1] for x in r.exit)), ("forced_overnight", 10, 10))
                self.assertLess(abs(r.pnl), 2.0)               # the reviewer's case gave +4499
                self.assertAlmostEqual(r.exit[0][2], 50.0, delta=.2)
        for factors, price in (({}, 500.0), ({}, 5.0), ({}, 100.0), ({}, 104.0), ({}, 25.0), ({}, 23.0), ({}, 150.0), ({}, 17.0), ({"AAA": [(nxt, .1)]}, 50.0), ({"AAA": [(nxt, math.nan)]}, 50.0)):
            with self.assertRaises(I.MissingData):              # unknown, or known and not there
                self.carried(factors, price)

    def test_an_empty_period_and_an_existing_file_are_refused_in_words(self):
        for args in (["--first", "2024-01-06", "--last", "2024-01-07"], ["--last", "2024-01-05"], [], ["--first", "2024-01-05", "--last", "2024-01-02"], ["--first", "2024-01-02", "--last", "2027-01-05"],
                     ["--first", "2024-01-02", "--last", "2024-01-05", "--versions", "A"]):
            with self.assertRaisesRegex(SystemExit, "no sessions"):
                R.main(["dry", *args, "--out", os.path.join(tempfile.gettempdir(), "never-written.json")])
        with self.assertRaises(I.MissingData):
            R.stretch(source()[0], [], "B", None, None, **QUIET)
        for cmd in ("dry", "judge", "env"):
            with self.assertRaisesRegex(SystemExit, "exists already"):
                R.main([cmd, "--first", "2024-01-02", "--last", "2024-01-05", "--out", os.path.join(R.PREREG, "fees.json")])

    def test_no_file_of_the_study_is_written_in_place(self):
        for name in ("inplay_run", "inplay_checks", "inplay_data", "inplay_rehearsal", "halts", "evidence"):
            with open(os.path.join(R.ROOT, "trading", f"{name}.py"), encoding="utf-8") as f:
                self.assertNotIn("json.dump(", f.read(), name)

    def test_a_write_that_dies_leaves_the_old_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "x.json")
            G.write_json(p, {"a": 1})
            for bad in ({"a": math.nan}, {"a": object()}):
                with self.assertRaises((TypeError, ValueError)):
                    G.write_json(p, bad)
            with open(p) as f:
                self.assertEqual(json.load(f), {"a": 1})


class Lock(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        for p in R.FROZEN:
            os.makedirs(os.path.dirname(os.path.join(self.t.name, p)), exist_ok=True)
            with open(os.path.join(self.t.name, p), "w") as f:
                f.write(json.dumps(R.environment()) if p.endswith(".env.json") else json.dumps(TRIALS) if p.endswith("trials.json") else p)
        files = {p: R.digest(os.path.join(self.t.name, p)) for p in R.FROZEN}
        self.lock = {"developer": "claude", "review": {"comment": 7}, "sha256": files}
        self.comment = {"user": {"login": "mjeed279"}, "performed_via_github_app": {"slug": "chatgpt-codex-connector"}, "created_at": "2026-12-24T10:00:00Z", "updated_at": "2026-12-24T10:00:00Z",
                        "body": f"APPROVE stocks-in-play {G.digest_of(files)}\n"}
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
                       {"body": "APPROVE stocks-in-play " + "0" * 64}, {"body": other}, {"body": "not yet: " + good["body"]}, {"body": "I refuse this:\n" + good["body"]}, {"body": ""}):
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
        day = lambda i, v: {"day": f"2026-12-{20 + i}", "seconds_after_window": v}  # noqa: E731
        for bad in ([day(i, v) for i, v in enumerate((870, 871, 872, 873, x))] for x in (-1, 0, math.nan, math.inf, None, True, "900", 1e6)):
            with open(p, "w") as f:
                json.dump({"sessions": bad}, f)
            with self.assertRaises(I.MissingData):
                R.delays(p)
        with open(p, "w") as f:                                 # five days, one of them twice
            json.dump({"sessions": [day(i, 900) for i in (0, 1, 2, 3, 4, 4)]}, f)
        with self.assertRaises(I.MissingData):
            R.delays(p)

    def test_no_outcome_of_one_order_without_the_lock(self):
        """Not only the whole stretch: also whoever calls the parts of it by hand."""
        o = I.Order("A", 305.0, 10.1, 10.3, 2.0, 100, ())
        for f in (lambda: R.both(o, None, None, I.CLOSE), lambda: R.play(None, "2024-01-02", [o], None)):
            with self.assertRaises(R.NotLocked):
                f()

    def test_the_trials_of_this_study_are_counted_before_the_lock(self):
        path = os.path.join(self.t.name, "trading", "trials.json")
        for trials in ([], TRIALS["trials"][1:], [{**TRIALS["trials"][0], "configs": 15}]):
            with open(path, "w") as f:
                json.dump({"trials": trials}, f)
            self.lock["sha256"]["trading/trials.json"] = R.digest(path)
            self.comment["body"] = f"APPROVE stocks-in-play {G.digest_of(self.lock['sha256'])}"
            self.write(self.lock)
            with self.assertRaisesRegex(R.NotLocked, "trials"):
                R.locked(self.t.name)
        self.assertIn("trading/trials.json", R.FROZEN)
        self.assertEqual({E.PERIODS[f"stocks-in-play:{v}"]["tests"] for v in "BC"}, {R.TESTS})

    def test_every_module_the_result_uses_is_locked(self):
        """The list is written by hand; this reads the imports."""
        import ast
        todo, seen = ["trading/inplay_run.py"], set()
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.add(path)
            with open(os.path.join(R.ROOT, path), encoding="utf-8") as f:
                tree = ast.parse(f.read())
            nodes = ast.walk(tree) if path == "trading/inplay_run.py" else tree.body
            for n in (n for n in nodes if isinstance(n, ast.ImportFrom) and n.level):
                base = os.path.dirname(path) if n.level == 1 else os.path.dirname(os.path.dirname(path))
                for name in ([n.module] if n.module else [a.name for a in n.names]):
                    at = f"{base}/{name.replace('.', '/')}"
                    todo.append(at + ".py" if os.path.exists(os.path.join(R.ROOT, at + ".py")) else at + "/__init__.py")
        self.assertEqual(seen - set(R.FROZEN), set())
        self.assertEqual(len(R.FROZEN), len(set(R.FROZEN)))

    def test_another_package_version_closes_the_lock(self):
        self.write(self.lock)
        k = R.locked(self.t.name)
        self.assertEqual((k["names"]["code_sha256"], k["names"]["approval"]["comment"]), (G.digest_of(self.lock["sha256"]), 7))
        for change in ({"numpy": "0"}, {"something-new": "1"}, {"python": "2.7"}):
            with mock.patch.object(R, "environment", lambda now=R.environment(): {**now, **change}), self.assertRaisesRegex(R.NotLocked, "packages"):
                R.locked(self.t.name)


SOURCES = {"BC part": "4" * 64}


class Judge(unittest.TestCase):
    def setUp(self):
        unlocked(self)

    def study(self, edge, seed=4):
        """Invented rows over the registered years, one session in four."""
        # One seed proves nothing: seed 3 finds a C in pure noise. How often that happens is tested below, seed 3 included.
        rng, d, cal, table = np.random.default_rng(seed), date(2016, 1, 26), [], E.fee_table()
        while d <= date(2026, 12, 21):
            if E.is_session(d.isoformat()) and E.close_time(d).hour == 16:      # the invented exits are at 15:56
                cal.append(d.isoformat())
            d += timedelta(days=6 if d.weekday() == 0 else 1 if d.weekday() < 4 else 3)
        data = {}
        for v in "BC":
            rows, later = [], dict(zip(cal, cal[1:]))
            for day in (x for x in cal if x >= R.TRAIN[v][0]):
                for i in range(4):
                    x = rng.normal(size=5)
                    bps = float(rng.normal(edge, 60) + (edge and 15 * x[1]))
                    pnl = bps / 1e4 * 5000
                    out = (pnl + 5000 + E.sale_fee(table, day, [(0, 100, 0.0, 0)])) / (100 * (1 - E.sale_fee(table, day, [(0, 1, 1.0, 0)]) + E.sale_fee(table, day, [(0, 1, 0.0, 0)])))
                    stress = 100 * (.02 + (50 + out) * I.SLIP) + E.sale_fee(table, day, [(0, 100, out, 0)])
                    rows.append({"day": day, "after": later.get(day, ""), "silence": True, "ordered": 100, "trigger": 49.9, "limit": 50.2, "symbol": f"S{i}", "sent": 305.0, "x": list(x), "status": "filled", "qty": 100, "bps": bps, "pnl": pnl, "stress": stress, "entry_from": 399.0, "exit_from": 23199.0, "planned_risk": 20.0,
                                 "reason": "close", "carried": 0.0, "unprotected": 0.0, "entry": [[400, 100, 50.0, .01]], "exit": [[23200, 100, out, .01]]})
            for r in rows:
                r["quiet"] = {k: r[k] for k in ("status", "qty", "bps", "pnl", "stress", "entry_from", "exit_from", "planned_risk", "reason", "carried", "unprotected", "entry", "exit")}
            data[v] = rows
        return data, cal

    def test_noise_fails_and_a_planted_edge_is_found(self):
        for edge, found in ((0, False), (12, True)):
            data, cal = self.study(edge)
            r = R.judge(data, cal, SOURCES, draws=400)
            self.assertEqual(len(r["tests"]), 16)
            self.assertEqual((r["tests"]["B"]["reject"], r["tests"]["C"]["reject"]), (found, found))
            self.assertEqual(r["tests"]["B:trade_imbalance"]["reject"], found)
            e = E.evaluate(r["records"]["B"], R.EQUITY, n_trials=10)
            self.assertEqual(e["profitability"]["gates"]["record_agrees_with_its_trades"]["result"], "pass")
            self.assertEqual(e["profitability"]["gates"]["timing_cost"]["value"], "inside the fills")
            self.assertEqual(e["profitability"]["gates"]["every_registered_session"]["result"], "fail")     # one session in four
            self.assertNotEqual(e["profitability"]["verdict"], "met")                                 # no independent recomputation yet

    def test_how_often_noise_passes(self):
        """The registered level is 5 % for the whole family. (70 other seeds, 100 to 169: none.)"""
        passed = 0
        for seed in range(3, 19):
            data, cal = self.study(0, seed)
            r = R.judge(data, cal, SOURCES, draws=400)
            passed += r["tests"]["B"]["reject"] or r["tests"]["C"]["reject"]
        self.assertLessEqual(passed, 2)

    def test_the_worse_reading_of_a_silence_decides(self):
        """An edge that exists only when silences are halts, or only when they are not, is no edge."""
        for worse in ("halt", "quiet"):
            data, cal = self.study(12)
            for r in data["B"]:
                x = r if worse == "halt" else r["quiet"]
                x["pnl"], x["bps"] = -abs(x["pnl"]), -abs(x["bps"])
            r = R.judge(data, cal, SOURCES, draws=400)
            self.assertEqual((r["tests"]["B"]["reject"], r["tests"]["C"]["reject"]), (False, True))
            self.assertEqual(set(r["records"]["B"]["variants"]), {"quiet"})
            self.assertIn("also_quiet", E.evaluate(r["records"]["B"], R.EQUITY, n_trials=10)["profitability"]["gates"])

    def test_a_missing_reading_stops_the_judgement(self):
        data, cal = self.study(12)
        del data["B"][-1]["quiet"]
        with self.assertRaises(KeyError):
            R.judge(data, cal, SOURCES, draws=50)
        data, cal = self.study(12)
        r = R.judge(data, cal, SOURCES, draws=50)["records"]["B"]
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

    def part(self, days, v="BC", dry=False, **sessions):
        p = {"dry": dry, "versions": v, "days": days, "orders": {x: [] for x in v}, "data_sha256": "4" * 64, "sessions": {x: {d: {"eligible": 900, "orders": 0} for d in days} for x in v}}
        return p | {"rows_sha256": R.rows_sha(p)}

    def test_every_session_exactly_once(self):
        cal, part = [d for d in ("2020-08-17", "2023-01-03", "2024-01-02", "2026-12-21")], self.part
        self.assertEqual(R.join([part(cal[:2]), part(cal[2:])], cal), {"B": [], "C": []})
        for parts in ([part(cal[:2])], [part(cal), part(cal[:1])], [part(cal, "B")], [part(cal, dry=True)]):
            with self.assertRaises(I.MissingData):
                R.join(parts, cal)

    def test_a_session_is_more_than_its_date(self):
        """Dates that are all there prove nothing about the orders inside them."""
        cal = ["2020-08-17", "2024-01-02"]
        data, _ = self.study(12)
        r = {**data["B"][0], "day": cal[0]}

        def with_order(change=None, sign=True):
            p = self.part(cal)
            for v in "BC":
                p["orders"][v] = [copy.deepcopy(r)]
                p["sessions"][v][cal[0]]["orders"] = 1
            p["rows_sha256"] = R.rows_sha(p)
            if change:
                change(p)
                if sign:
                    p["rows_sha256"] = R.rows_sha(p)
            return p
        self.assertEqual(len(R.join([with_order()], cal)["B"]), 1)
        with self.assertRaises(I.MissingData):
            R.join([with_order(lambda p: p["orders"]["B"][0].update(pnl=9e9), sign=False)], cal)
        for change in (lambda p: p["orders"]["B"].clear(), lambda p: p["sessions"]["C"].pop(cal[1]), lambda p: p["sessions"]["B"][cal[1]].update(eligible=0), lambda p: p["orders"]["B"].append(p["orders"]["B"][0]),
                       lambda p: p["orders"]["B"][0].pop("quiet"), lambda p: p["orders"]["B"][0].pop("silence"), lambda p: (p["orders"]["B"][0].update(silence=False), p["orders"]["B"][0]["quiet"].update(pnl=1.0)), lambda p: p["orders"]["B"][0]["quiet"].update(pnl=None), lambda p: p["orders"]["B"][0].update(qty=99),
                       lambda p: p["orders"]["B"][0]["exit"].clear(), lambda p: p["orders"]["B"][0].update(day="2021-01-04")):
            with self.assertRaises(I.MissingData):
                R.join([with_order(change)], cal)

    def test_what_is_missing_is_found_before_the_only_permission_is_taken(self):
        def without_judged(data):
            data["C"] = [r for r in data["C"] if r["day"] < R.JUDGE[0]]

        def same_outcome(data):                                 # the logistic model has nothing to learn and never settles
            for r in data["B"]:
                if r["day"] < R.JUDGE[0]:
                    r["bps"] = 1.0
        for change, says in ((without_judged, "nothing to judge"), (same_outcome, "converge"), (lambda data: data["B"][-1]["quiet"].pop("pnl"), "pnl"), (lambda data: data.pop("C"), "both versions")):
            data, cal = self.study(12)
            change(data)
            with mock.patch.object(R, "claim") as taken, self.assertRaisesRegex((I.MissingData, KeyError), says):
                R.judge(data, cal, SOURCES, draws=50)
            taken.assert_not_called()
        data, cal = self.study(12)
        with mock.patch.object(R, "claim") as taken, self.assertRaises(I.MissingData):
            R.judge(data, cal, {}, draws=50)
        taken.assert_not_called()

    def test_the_record_names_its_files_and_its_real_times(self):
        data, cal = self.study(12)
        x = data["B"][-3]                                       # caught overnight: sold in two parts on the next session
        x.update(after="2026-12-22", reason="forced_overnight")
        x["exit"] = [[23200, 60, x["exit"][0][2], .01], [I.NEXT_DAY + 1.5, 40, x["exit"][0][2], .01]]
        x["quiet"].update(reason="forced_overnight", exit=x["exit"])
        r = R.judge(data, cal, SOURCES, draws=50)["records"]["B"]
        self.assertEqual((r["commit"], r["assumption"], r["variants"]["quiet"]["assumption"]), ("5" * 40, "halt", "quiet"))
        for y in (r, r["variants"]["quiet"]):                   # each trade finds its order in the one list
            self.assertTrue(all(r["orders"][i][1] == t[0][:10] for i, t in zip(y["order_of"], y["trades"])))
        self.assertEqual((r["lock_sha256"], r["code_sha256"], r["data_sha256"], r["approval"]["comment"]), ("1" * 64, "2" * 64, G.digest_of(SOURCES), 7))
        self.assertEqual(r["trades"][-1][:2], [x["day"] + "T09:36:40", x["day"] + "T15:56:40"])
        self.assertEqual(r["trades"][-3][:2], [x["day"] + "T09:36:40", "2026-12-22T09:30:01.500000"])
        self.assertEqual(E.evaluate(r, R.EQUITY, n_trials=10)["profitability"]["gates"]["record_agrees_with_its_trades"]["value"], [])

    def test_the_delay_of_a_day_does_not_depend_on_the_stretch(self):
        s = [870.0, 880.0, 890.0]
        self.assertEqual(R.delay_on("2024-05-15", s), R.delay_on("2024-05-15", s))
        self.assertEqual({R.delay_on(d, s) for d in DAYS}, set(s))


if __name__ == "__main__":
    unittest.main()
