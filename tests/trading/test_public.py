"""Nothing of the account leaves the job: branch, job log, summary and artifacts of this repository are public."""
import base64
import contextlib
import io
import json
import re
import os
import unittest
from datetime import datetime, timezone
from unittest import mock

from tests.trading import test_matching as TM
from tests.trading.test_paper import make, utc
from trading import fills, matching as M, public, session as S

ENV = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_ACTIONS": "true", "ALPACA_PAPER_KEY_ID": "PK-test", "ALPACA_PAPER_SECRET": "s", "MYAI_LOG_KEY": "a-key-for-tests-only-0123456789abcdef"}
SPAN = (datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc), datetime(2026, 12, 22, 21, tzinfo=timezone.utc))


class Broker:
    """The account of 2026-12-22 as ``test_matching`` has it, beside another client in another symbol."""
    change = None

    def __init__(self, *a, **k):
        self.o, self.f, self.logs = TM.base()
        if self.change:
            type(self).change(self.o, self.f, self.logs)

    def orders(self, symbol, after):
        return self.o

    def _call(self, method, path, shape=None):
        assert "activities/FILL" in path
        return self.f + [{**self.f[0], "id": "SECRET-other", "order_id": "SECRET-order", "symbol": "TSLA", "qty": "987654", "price": "123.4567"}]


def secrets_of(b):
    """Every id, amount and price of the records."""
    out = {"SECRET-other", "SECRET-order", "987654", "123.4567", "TSLA"}
    for x in [*b.o, *(y for o in b.o for y in o["legs"]), *b.f]:
        out |= {str(x[k]) for k in ("client_order_id", "filled_avg_price", "price", "stop_price", "transaction_time", "filled_at") if x.get(k)}
    return out


class Matching(unittest.TestCase):
    def run_(self, change=None, argv=("--keep",), env=ENV, runs=(1,)):
        sent, out = [], io.StringIO()
        cls = type("B", (Broker,), {"change": staticmethod(change) if change else None})
        verdict = {"day": TM.DAY, "commits": ["c" * 40], "eligible": True, "runs": [{"id": i} for i in runs]}

        def urlopen(q, timeout):
            sent.append(json.loads(base64.b64decode(json.loads(q.data)["content"])))
            r = mock.MagicMock()
            r.__enter__.return_value.status = 201
            return r
        with mock.patch.object(M, "AlpacaPaper", cls), mock.patch.object(S, "kept", lambda r, t, f, *a: {TM.DAY: {"verdict": verdict}} if f == "sessions" else {}), \
                mock.patch.object(S, "hours", lambda b, d: SPAN), mock.patch.object(M, "config_of", lambda *a: {"symbol": "QQQ", "client_prefix": TM.P, "start_date": TM.DAY}), \
                mock.patch.object(S, "collect", lambda *a: [{"id": 1, "problem": None, "events": cls().logs}]), mock.patch("urllib.request.urlopen", urlopen), \
                mock.patch.dict("os.environ", env, clear=True), contextlib.redirect_stdout(out):
            code = M.main(list(argv))
        return code, sent, out.getvalue(), secrets_of(cls())

    def test_only_codes_counts_and_a_fingerprint_are_published(self):
        code, sent, text, secret = self.run_()
        self.assertEqual(code, 1)                              # it does not match (no exposure line): a red job
        self.assertEqual(set(sent[0]), {"result"})
        for x in secret:
            self.assertNotIn(x, text)
            self.assertNotIn(x, json.dumps(sent))
        self.assertEqual(sorted(sent[0]["result"]["raw_hmac"]), ["executions", "logs", "orders"])
        for x in ("+00:00", "s without a stop", "663", "f53e"):             # the forms that the full reasons use
            self.assertNotIn(x, text + json.dumps(sent))

    def test_an_error_does_not_carry_the_account_into_the_log(self):
        def broken(*a):
            raise RuntimeError("SECRET-order 123.4567")
        with mock.patch.object(M, "match", broken):
            code, sent, text, _ = self.run_()
        self.assertEqual((code, sent), (1, []))
        self.assertIn("RuntimeError", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("123.4567", text)

    def test_details_only_on_the_owners_machine(self):
        with self.assertRaises(SystemExit):
            self.run_(argv=("--details",))
        _, sent, text, _ = self.run_(argv=("--details",), env={k: v for k, v in ENV.items() if k != "GITHUB_ACTIONS"})
        self.assertIn("no exposure record of it", text)
        self.assertEqual(sent, [])

    def test_a_day_that_can_never_be_matched_is_kept_as_such_once(self):
        with mock.patch.object(M, "one_day", mock.Mock(side_effect=M.Never("3 logs cannot be read any more"))):
            code, sent, text, _ = self.run_()
        self.assertEqual((code, sent[0]["result"]["matched"], sent[0]["result"]["reasons"]), (1, False, ["logs_lost"]))

    def test_logs_that_github_does_not_show_today_are_asked_for_again(self):
        """Only what the verdict could not read either, or what is too old, is given up."""
        code, sent, text, _ = self.run_(runs=(1, 2))
        self.assertEqual((code, sent), (1, []))
        with mock.patch.object(M, "date", mock.Mock(fromisoformat=lambda s: datetime(2026, 1, 1).date())):
            _, sent, _, _ = self.run_(runs=(1, 2))
        self.assertEqual(sent[0]["result"]["reasons"], ["logs_lost"])

    def test_every_reason_has_a_code_without_a_number(self):
        """All the differences of ``test_matching``, found by running its cases again."""
        seen, real = [], TM.M.match

        def spy(*a):
            r = real(*a)
            seen.append(r)
            return r
        with mock.patch.object(TM.M, "match", spy):
            res = unittest.TestResult()
            unittest.defaultTestLoader.loadTestsFromTestCase(TM.Matching).run(res)
        self.assertTrue(res.wasSuccessful(), res.failures + res.errors)
        self.assertGreater(len(seen), 25)
        for r in seen:
            p = public.result(r)
            self.assertNotIn("other", p["reasons"], r["reasons"])
            self.assertFalse(re.search(r"\d", "".join(p["reasons"])))
            self.assertEqual(bool(p["reasons"]), not r["matched"])
            public.check("matching", {"result": {**p, "raw_hmac": {"logs": "0" * 64}}})

    def test_the_configuration_is_that_of_the_version_that_traded(self):
        cfg = {"c1": {"symbol": "QQQ", "client_prefix": "a", "start_date": "2026-12-22"}, "c2": {"symbol": "SPY", "client_prefix": "a", "start_date": "2026-12-22"}}
        get = lambda url, token: json.dumps({"content": base64.b64encode(json.dumps(cfg[url[-2:]]).encode()).decode()}).encode()  # noqa: E731
        self.assertEqual(M.config_of("o/r", "t", ["c1"], get)["symbol"], "QQQ")
        for bad in ([], ["c1", "c2"]):
            with self.assertRaises(M.Never):
                M.config_of("o/r", "t", bad, get)

    def test_a_repeated_order_record_is_noticed(self):
        o, f, e = TM.base()
        self.assertTrue(any("listed twice" in x for x in M.match(TM.DAY, TM.P, "QQQ", [*o, dict(o[0])], f, e)["reasons"]))


class Lines(unittest.TestCase):
    def test_a_real_session_keeps_no_amount(self):
        r, _, _, _ = make(utc(9, 40))
        r.run(max_minutes=200)
        kinds = {e["kind"] for e in r.events}
        self.assertTrue({"entry", "flatten", "book"} & kinds)
        for e in r.events:
            p = public.event({"t": "2026-01-20T15:00:00Z", **e})
            self.assertFalse(set(p) & {"qty", "filled_qty", "fill_price", "stop", "pnl_total", "pnl_today", "peak", "notional", "order", "error", "note", "signal_close"}, p)
            public.check("sessions", {"verdict": {"day": "2026-01-20", "runs": []}, "logs": {"paper-trading.yml:1": [p]}})

    def test_text_that_is_not_our_own_word_is_not_shown(self):
        e = public.event({"t": "2026-01-20T15:00:00Z", "from": "7 @ 663.5", "kind": "entries_blocked", "reason": "POST -> 403: equity 100234.55", "blocked": ["risk_halt", "7 shares"], "seconds": "12"})
        self.assertEqual(e, {"t": "2026-01-20T15:00:00Z", "from": "not shown", "kind": "entries_blocked", "reason": "not shown", "blocked": ["risk_halt", "not shown"]})

    def test_anything_not_on_the_list_is_refused_before_it_is_sent(self):
        ok = {"day": "2026-12-24", "matched": True, "reasons": [], "executions": 0, "positions": 0, "others": 0, "states": {}}
        for folder, data in (("matching", {"result": ok, "orders": []}), ("matching", {"result": ok, "executions": []}), ("matching", {"result": {**ok, "others": ["someone"]}}),
                             ("matching", {"result": {**ok, "reasons": ["price 663.5"]}}), ("matching", {"result": {**ok, "pnl": 1}}), ("elsewhere", {}),
                             ("sessions", {"verdict": {}, "logs": {"paper-trading.yml:1": [{"kind": "entry", "qty": 3}]}}), ("sessions", {"verdict": {"equity": 1}}),
                             ("matching", {"result": {**ok, "executions": [{"price": 663.5}]}}), ("matching", {"result": {**ok, "positions": {"pnl": -1}}}),
                             ("matching", {"result": {**ok, "states": {"filled": [{"price": 1}]}}}), ("matching", {"result": {**ok, "raw_hmac": {"logs": "7 shares"}}}),
                             ("sessions", {"verdict": {"reasons": ["bought 7 at 663.5"]}}), ("sessions", {"verdict": {"entries_blocked": [{"qty": 7}]}}), ("sessions", {"verdict": {}, "logs_hmac": {"qty": 7}}),
                             ("sessions", {"verdict": {}, "logs": {"paper-trading.yml:1": [{"kind": "x", "from": "7 @ 663.5"}]}}), ("sessions", {"verdict": {"runs": [{"id": "7 shares", "workflow": "a", "title": "run"}]}}),
                             ("sessions", {"verdict": {}, "logs": {"paper-trading.yml:1": [{"kind": "x", "reason": "7 at 663.5"}]}})):
            with self.subTest(folder=folder, data=data), mock.patch("urllib.request.urlopen") as sent:
                with self.assertRaises((public.Private, ValueError)):
                    S.keep("o/r", "t", "2026-12-24", data, folder)
                sent.assert_not_called()


MARKS = ("SECRET", "987654", "123.4567", "1234 equity")


class Whole(unittest.TestCase):
    """The four tools as the workflows start them, with a mark in every raw field: output, errors, artifact, branch."""

    def start(self, module, argv, env=ENV, **patches):
        import os
        import tempfile
        out, sent = io.StringIO(), []

        def urlopen(q, timeout):
            sent.append(base64.b64decode(json.loads(q.data)["content"]).decode())
            r = mock.MagicMock()
            r.__enter__.return_value.status = 201
            return r
        with tempfile.TemporaryDirectory() as d, contextlib.ExitStack() as st:
            path = os.path.join(d, "out.json")
            st.enter_context(mock.patch.dict("os.environ", env, clear=True))
            st.enter_context(mock.patch("urllib.request.urlopen", urlopen))
            for k, v in patches.items():
                st.enter_context(mock.patch.object(module, k, v))
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = public.guard(lambda: module.main([x if x != "OUT" else path for x in argv]))
            saved = ""
            if os.path.exists(path):
                with open(path) as f:
                    saved = f.read()
        return code, out.getvalue() + saved + "".join(sent), sent

    def clean(self, text):
        for m in MARKS:
            self.assertNotIn(m, text)

    def test_session(self):
        from trading import exposure
        bad = exposure.report([{"id": "SECRET-ours", "client_order_id": "p-e-1", "side": "buy", "type": "market", "status": "filled", "qty": "987654", "filled_qty": "987654", "submitted_at": "2026-12-22T15:00:00Z",
                                "filled_at": "2026-12-22T15:00:00Z", "legs": None}], "p", SPAN[1], (), {"SECRET-foreign": [(SPAN[0], 1)]})
        self.assertIn("SECRET", bad["error"])
        rows = [{"t": "2026-12-22T15:00:00Z", "kind": "exposure", "status": "unknown", "error": bad["error"]}, {"t": "2026-12-22T15:00:00Z", "kind": "entry", "order": "SECRET", "qty": 987654, "fill_price": 123.4567, "reason": "x 123.4567"},
                {"t": "2026-12-22T15:00:00Z", "kind": "entries_blocked", "reason": "account 1234 equity"}, {"t": "2026-12-22T15:00:00Z", "kind": "book", "pnl_total": 123.4567, "peak": 987654}]
        runs = [{"workflow": S.RUNNER, "id": 1, "title": "run", "conclusion": "success", "commit": "c" * 40, "events": rows, "problem": None}]
        kw = {"AlpacaPaper": mock.Mock(), "waiting": lambda *a: ["2026-12-22"], "kept": lambda *a: {}, "hours": lambda *a: SPAN, "collect": lambda *a: runs}
        code, text, sent = self.start(S, ["--keep"], **kw)
        self.assertEqual((code, len(sent)), (0, 1), text)
        self.assertIn("exposure unknown", text)
        self.assertNotIn('"entry"', text)                       # not even when it traded
        self.clean(text)
        code, text, sent = self.start(S, ["--keep"], **{**kw, "hours": mock.Mock(side_effect=RuntimeError("account 1234 equity 123.4567"))})
        self.assertEqual((code, sent), (1, []))
        self.clean(text)

    def test_fills(self):
        rows = [{"kind": "entry", "side": "buy", "qty": 987654.0, "price": 123.4567, "submitted_at": "2026-12-22T15:00:00Z", "client_order_id": "SECRET", "vs_mid_bps": 1.23, "vs_bar_open_bps": -1.64}]
        kw = {"fetch_bars": lambda *a, **k: {}, "audit": lambda *a: rows}
        argv = ["--date", "2026-12-22", "--out", "OUT"]
        with mock.patch("trading.paper.AlpacaPaper.orders", lambda *a: []):
            code, text, _ = self.start(fills, argv, **kw)
            self.assertEqual(code, 0)
            self.clean(text)
            self.assertNotIn("bps", text)                       # the average of one fill beside public prices is the fill
            _, text, _ = self.start(fills, argv, env={k: v for k, v in ENV.items() if k != "GITHUB_ACTIONS"}, **kw)
            self.assertIn("123.4567", text)                     # the owner sees all of it
        with mock.patch("trading.paper.AlpacaPaper.orders", mock.Mock(side_effect=RuntimeError("GET -> 403: account 1234 equity 123.4567"))):
            code, text, _ = self.start(fills, argv, **kw)
            self.assertEqual(code, 1)
            self.clean(text)

    def test_shadow(self):
        from trading import shadow
        broker = mock.Mock()
        broker.clock.return_value = {"is_open": False, "timestamp": "2026-12-23T18:00:00-05:00"}
        broker._call.return_value = [{"date": "2026-12-22", "close": "16:00"}]
        broker.orders.return_value = [{"client_order_id": "myai-noise-e-SECRET"}]
        with mock.patch("trading.paper.AlpacaPaper", lambda *a, **k: broker):
            for orders in (broker.orders.return_value, []):
                broker.orders.return_value = orders
                _, text, _ = self.start(shadow, ["--out", "OUT"], fetch_bars=lambda *a, **k: {})
                self.clean(text)
                self.assertNotIn("paper_comparison", text)
                self.assertNotIn("paper runner's orders", text)



class Committed(unittest.TestCase):
    def test_no_result_file_names_an_order_of_the_broker(self):
        import glob
        import re
        for p in glob.glob(os.path.join(os.path.dirname(__file__), "..", "..", "coordination", "results", "*")):
            with self.subTest(os.path.basename(p)), open(p, encoding="utf-8") as f:
                self.assertIsNone(re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", f.read()))


if __name__ == "__main__":
    unittest.main()
