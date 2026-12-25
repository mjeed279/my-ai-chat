"""R3: the evidence report rebuilds the registered QQQ result exactly, and no gate opens by accident.

``Corruption`` is the main one: a record that meets everything, one field at a time replaced by
what a broken or dishonest writer would leave there. Only the paths in ``WORD`` may survive it."""
import copy
import hashlib
import io
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from collections import defaultdict
from datetime import datetime, timedelta
from unittest import mock

import numpy as np

from trading import evidence as E
from trading import gate as G

QQQ = os.path.join(os.path.dirname(E.__file__), "prereg", "qqq-2016-2023.result.json")
with open(QQQ, encoding="utf-8") as f:
    REAL = json.load(f)


FEES = {"verified": True, "verified_through": "2026-12-31", "sec_usd_per_million": [["2016-01-01", 20.0]], "taf_per_share": [["2016-01-01", .0001]]}
DAYS = E.expected_sessions({"first": "2018-01-02", "last": "2020-05-20"})


READ_TAG, READ_FILE, READ_TREE = G.read_tag, G.read_file, G.read_tree
SAID = {}                    # comment number -> what GitHub would answer


PAPER_DAYS = E.expected_sessions({"first": "2020-06-01", "last": "2021-12-31"})
COMMIT = "c" * 40


def comment(n, body, app="chatgpt-codex-connector", at="2022-01-03T10:00:00Z"):
    SAID[n] = {"user": {"login": "mjeed279"}, "performed_via_github_app": app and {"slug": app}, "created_at": at, "updated_at": at, "body": body}
    return n


def on_disk(path):
    with open(os.path.join(E.ROOT, path), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


FILES = {p: on_disk(p) for p in E.DEPENDS}
TREE = {p: E.blob_of(p, h) for p, h in FILES.items()}
APPROVAL = f"APPROVE invented {G.digest_of(FILES)}"
LOCK = json.dumps({"sha256": FILES, "review": {"comment": 1}, "data_sha256": "d" * 64})


def setUpModule():
    folder = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(folder.cleanup)
    path = os.path.join(folder.name, "lock.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write(LOCK)
    period = {"first": DAYS[0], "last": DAYS[-1], "lock": path, "registration": "invented", "equity": 1e5, "strategies": ("a", "b"), "paper_from": PAPER_DAYS[0], "paper_to": PAPER_DAYS[209], "max_weight": .6, "symbol": "XYZ"}
    comment(1, APPROVAL, at="2020-05-25T10:00:00Z")
    trials = os.path.join(folder.name, "trials.json")
    with open(trials, "w", encoding="utf-8") as f:
        json.dump({"trials": [{"id": "invented", "configs": 1, "symbols": ["x"]}]}, f)
    fees = os.path.join(folder.name, "paper-fees.json")
    with open(fees, "w", encoding="utf-8") as f:
        json.dump(FEES, f)
    with open(fees, "rb") as f:
        comment(9, f"FEES paper {hashlib.sha256(f.read()).hexdigest()}")
    seen = {}

    def once(name, f):                                          # the same days give the same draws: compute them once
        def g(daily, *a, **k):
            key = (name, repr((a, k)), np.asarray(daily, float).tobytes())
            if key not in seen:
                seen[key] = f(daily, *a, **k)
            return seen[key]
        return mock.patch.object(E, name, g)
    for p in (once("bootstrap", E.bootstrap), once("drawdown_paths", E.drawdown_paths), mock.patch.dict(E.PERIODS, {k: period for k in ("invented", "other")}), mock.patch.object(E, "fee_table", lambda: FEES), mock.patch.object(G, "read_comment", lambda n: SAID[n]),
              mock.patch.object(G, "read_tag", lambda name: COMMIT), mock.patch.object(E, "TRIALS", trials), mock.patch.object(E, "PAPER_FEES", fees),
              mock.patch.object(G, "read_file", lambda commit, path: LOCK.encode() if (commit, path) == (COMMIT, "trading/prereg/lock.json") else None),
              mock.patch.object(G, "read_tree", lambda commit: dict(TREE))):
        p.start()
        unittest.addModuleCleanup(p.stop)


def headline(r):
    return E.ratios([v for _, v in sorted(r["daily_returns"]["values"].items())], [t[6] for t in r["trades"]])


def seal(r, n=2):
    """The other agent recomputes the record as it stands now, and signs it."""
    r["recomputed_by"] = {"agent": "chatgpt", "comment": n, "numbers": headline(r)}
    if "paper" in r:
        r["paper_signed_by"] = {"agent": "chatgpt", "comment": n + 10}
        r["paper_fees_signed_by"] = {"agent": "chatgpt", "comment": 9}
    return resign(r)


def resign(r):
    n = r["recomputed_by"]["comment"]
    if type(n) is not int or n <= 1:                            # 1 is the approval, and so is True
        return r
    by = r.get("paper_signed_by")
    if isinstance(by, dict) and by.get("comment") == 12:
        try:
            comment(12, E.paper_line(r), at=f"{max(r['paper']['daily'])}T22:00:00Z")       # the evening of its last session
        except (E.Invalid, KeyError, TypeError, AttributeError, ValueError):       # a log with NaN has no fingerprint: nothing can be signed
            SAID.pop(12, None)
    comment(n, f"`RECOMPUTED {r['id']} {E.statement(r)}`")
    return r


def with_records(k):
    """The broker's rows and the quotes from which the executions of ``k`` were made."""
    orders, signals = {o["id"]: o for o in k["orders"]}, {s["id"]: s for s in k["signals"]}
    fills, quotes = [], {}
    for x in k["executions"]:
        o = orders[x["order"]]
        s = signals[o["signal"]]
        fills.append({"id": x["id"], "order_id": x["order"], "symbol": s["symbol"], "side": "buy" if s["side"] * (1 if o["role"] == "entry" else -1) > 0 else "sell",
                      "qty": str(x["shares"]), "price": str(x["price"]), "transaction_time": x["time"]})
        quotes[x["id"]] = {"bid": x["mid"] - x["half_spread"], "ask": x["mid"] + x["half_spread"], "time": x["time"]}
    k["records"] = {"fills": fills, "quotes": quotes}
    return k


def log(days, each=3):
    """An invented paper account: ``each`` round trips a session of two strategies."""
    signals, orders, done, trades, life, by, k = [], [], [], [], {}, defaultdict(float), 0
    for d in days:
        for _ in range(each):
            i, k = f"s{k}", k + 1
            at = lambda m, i=0: (datetime.fromisoformat(f"{d}T15:00:00+00:00") + timedelta(minutes=m, seconds=i)).isoformat()  # noqa: E731, B023
            out = round(100.6 + math.sin(k * k) * .9, 2)
            signals.append({"id": i, "strategy": "ab"[k % 2], "symbol": "XYZ", "side": 1, "time": at(10 * k % 60)})
            t0, t1 = at(10 * k % 60, 1), at(10 * k % 60 + 5)
            orders += [{"id": f"{i}-e", "signal": i, "role": "entry"}, {"id": f"{i}-x", "signal": i, "role": "exit"}]
            done += [{"id": f"{i}-e1", "order": f"{i}-e", "time": t0, "shares": 100, "price": 100.0, "mid": 99.99, "half_spread": .01},
                     {"id": f"{i}-x1", "order": f"{i}-x", "time": t1, "shares": 100, "price": out, "mid": out + .01, "half_spread": .01}]
            pnl = 100 * (out - 100) - E.sale_fee(FEES, d, [(0, 100, out, 0)])
            trades.append({"id": i, "strategy": "ab"[k % 2], "pnl": pnl})
            life[i] = {"start": t0, "end": t1, "no_stop_s": .4}
            by[d] += pnl
    signals.append({"id": "no", "strategy": "a", "symbol": "XYZ", "side": 1, "time": f"{days[0]}T15:00:00+00:00"})
    return ({"equity": 1e5, "equity_basis": "constant", "daily": {d: by[d] / 1e5 for d in days}, "not_counted": [], "trades": trades, "protection": life, "risk_breaches": []},
            with_records({"signals": signals, "refused": {"no": "spread too wide"}, "orders": orders, "executions": done, "cost_gap_ok": True}))


def good(mean=0.0012, sd=0.005, seed=1, name="invented", n=2, half=.005):
    """An invented record that meets every criterion."""
    x = np.random.default_rng(seed).normal(0, sd, len(DAYS))
    x = x - x.mean() + mean
    eq, values, trades, fills, q = 1e5, {}, [], [], 500
    for d, r in zip(DAYS, x):
        a = float(r) * eq
        for k, part in enumerate((a * .5 + 40, a * .5 - 40)):
            out, at = (part + 100.0 * q + q * .0001) / q / (1 - 20 / 1e6), 1801.0 + 3600 * k
            fills.append({"entry": [[at, q, 100.0, half]], "exit": [[at + 400, q, out, half]], "entry_from": at - 1, "exit_from": at + 399})
            trades.append([f"{d}T{10 + k}:00:01", f"{d}T{10 + k}:06:41", 1, q, 100.0, out, part, 0.5, "x"])
        values[d] = float(r)
        eq *= 1 + float(r)
    r = {"id": name, "developer": "claude", "equity_basis": "compounding", "lock_sha256": hashlib.sha256(LOCK.encode()).hexdigest(), "code_sha256": G.digest_of(FILES), "data_sha256": "d" * 64, "commit": COMMIT,
         "approval": {"comment": 1, "sha256": hashlib.sha256(APPROVAL.encode()).hexdigest()}, "daily_returns": {"values": values}, "trades": trades, "fills": fills,
         "portfolio": {"members": [{"weight": 1.0, "record": "self"}]}}
    r["main"] = {k: v for k, v in headline(r).items() if k in E.CLAIMS}
    r["paper"], r["match"] = log(PAPER_DAYS[:210])
    return seal(r, n)


GOOD = good()


def weak():
    """A member that loses about what the good one earns."""
    return {**good(-.0012, seed=2, name="other", n=3), "portfolio": None}


class Reproduction(unittest.TestCase):
    def test_registered_result_is_rebuilt_from_the_raw_trades(self):
        r = E.evaluate(REAL, 1e5)
        m, was = r["profitability"]["measured"], REAL["main"]
        for k, digits in (("sessions", 0), ("trades", 0), ("mean_daily_bps", 4), ("sharpe", 3), ("total_return", 5), ("max_drawdown", 5),
                          ("profit_factor", 3), ("p_one_sided", 4), ("mean_daily_bps_p05", 4), ("mean_daily_bps_p95", 4), ("sharpe_p05", 4), ("sharpe_p95", 4)):
            self.assertAlmostEqual(m[k], was[k], delta=.5 * 10 ** -digits + 1e-9, msg=k)
        g = r["profitability"]["gates"]
        self.assertEqual(g["record_agrees_with_its_trades"], {**g["record_agrees_with_its_trades"], "value": [], "result": "pass"})
        self.assertAlmostEqual(g["without_best_1pct"]["value"]["net_pnl_left"], REAL["without_best_trades"]["1%"]["net_pnl_left"], delta=.1)

    def test_noise_momentum_is_not_accepted(self):
        r = E.evaluate(REAL | {"timing": {"bps_per_side": 2.0, "mean_daily_bps": -0.1451}}, 1e5)
        self.assertEqual((r["profitability"]["verdict"], r["paper"]["verdict"], r["real_money"]["verdict"]), ("not_met", "incomplete", "not_granted"))
        self.assertEqual(r["profitability"]["gates"]["timing_cost"]["result"], "fail")
        self.assertEqual(r["profitability"]["gates"]["deflated_sharpe"]["result"], "fail")


class Gates(unittest.TestCase):
    def result(self, change=None, trials=10, again=True):
        """``again``: the reviewer signs the changed record too, so that only its content can fail it."""
        rec = copy.deepcopy(GOOD)
        SAID.pop(2, None)
        resign(rec)
        if change:
            change(rec)
            if again and (rec.get("recomputed_by") or {}).get("numbers") == GOOD["recomputed_by"]["numbers"]:
                resign(rec)
        return E.evaluate(rec, 1e5, trials)

    def test_everything_met_still_grants_no_real_money(self):
        r = self.result()
        self.assertEqual((r["profitability"]["verdict"], r["paper"]["verdict"]), ("met", "met"), E.report(r))
        self.assertEqual((r["real_money"]["verdict"], r["engineering"]["verdict"]), ("not_granted", "not_judged_here"))

    def test_missing_evidence_never_passes(self):
        for part, keys in (("profitability", ("fills", "recomputed_by", "portfolio", "lock_sha256", "code_sha256", "data_sha256", "approval", "commit")), ("paper", ("paper", "match", "paper_signed_by", "paper_fees_signed_by"))):
            for k in keys:
                with self.subTest(k):
                    self.assertEqual(self.result(lambda r: r.pop(k))[part]["verdict"], "incomplete")
        for k in ("risk_breaches", "protection"):
            with self.subTest(k):
                self.assertEqual(self.result(lambda r: r["paper"].pop(k))["paper"]["verdict"], "incomplete")

    def test_each_gate_closes_alone(self):
        P, Q = "profitability", "paper"
        halves = lambda other: [{"weight": .5, "record": "self"}, {"weight": .5, "record": other}]  # noqa: E731
        fill = lambda r, i, side="exit": r["fills"][i][side][0]  # noqa: E731
        cases = [
            (P, "bound_to_its_lock", lambda r: r.update(lock_sha256="0" * 64)),
            (P, "bound_to_its_lock", lambda r: r.update(code_sha256="0" * 64)),
            (P, "bound_to_its_lock", lambda r: r.update(data_sha256="0" * 64)),
            (P, "bound_to_its_lock", lambda r: r["approval"].update(comment=2)),
            (P, "bound_to_its_lock", lambda r: r["approval"].update(sha256="0" * 64)),
            (P, "judged_once", lambda r: r.update(commit="0" * 40)),
            (P, "every_registered_session", lambda r: r["daily_returns"]["values"].popitem()),
            (P, "record_agrees_with_its_trades", lambda r: r.update(stressed_costs_x2={"mean_daily_bps": 999.0})),
            (P, "record_agrees_with_its_trades", lambda r: fill(r, 7).__setitem__(2, fill(r, 7)[2] + .01)),
            (P, "doubled_costs", lambda r: [x.__setitem__(3, .2) for f in r["fills"] for x in f["entry"] + f["exit"]]),
            (P, "timing_cost", lambda r: (r["fills"][0].update(entry_from=1800.1), r.update(timing={"mean_daily_bps": 0.0}))),
            (P, "timing_cost", lambda r: (r["fills"][0].pop("exit_from"), r.update(timing={"included": True, "mean_daily_bps": -1.0}))),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(agrees=True, numbers={})),
            (P, "independent_recomputation", lambda r: r["recomputed_by"]["numbers"].update(sharpe=r["recomputed_by"]["numbers"]["sharpe"] * 1.01)),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(agent="claude")),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(agent="somebody")),
            (P, "independent_recomputation", lambda r: r.update(developer="chatgpt")),
            (P, "independent_recomputation", lambda r: r["recomputed_by"].update(comment="https://x")),
            (P, "portfolio_sharpe", lambda r: r["portfolio"].update(members=halves(weak()))),
            (P, "portfolio_profit_factor", lambda r: r["portfolio"].update(members=halves(weak()))),
            (P, "portfolio_sharpe", lambda r: r["portfolio"].update(members=[{"weight": 1.01, "record": "self"}])),
            (P, "portfolio_sharpe", lambda r: r["portfolio"].update(members=halves("self"))),
            (P, "portfolio_sharpe", lambda r: r["portfolio"].update(members=[{"weight": 1.0, "record": good(seed=11, name="other", n=3)}])),
            (P, "portfolio_sharpe", lambda r: r.update(portfolio={"daily": [.01, .011], "trades": [5.0, -1.0]})),
            (Q, "sessions", lambda r: r["paper"].update(not_counted=PAPER_DAYS[:121])),
            (Q, "signed", lambda r: r["paper_signed_by"].update(comment=2)),
            (Q, "signed", lambda r: r["paper_signed_by"].update(agent="claude")),
            (Q, "registered", lambda r: r["match"]["signals"][5].update(strategy="some_other_bot")),
            (Q, "registered", lambda r: r["paper"].update(equity=1e6)),
            (Q, "every_session", lambda r: r["paper"]["daily"].pop(PAPER_DAYS[50])),
            (Q, "risk_breaches", lambda r: r["paper"].update(risk_breaches=[{"kind": "daily loss"}])),
            (Q, "unprotected", lambda r: r["paper"]["protection"]["s9"].update(no_stop_s=5.01)),
            (Q, "unprotected", lambda r: r["paper"]["protection"]["s9"].update(no_stop_s=None)),
            (Q, "unprotected", lambda r: r["paper"]["protection"]["s9"].update(no_stop_s=math.nan)),
            (Q, "unprotected", lambda r: r["paper"]["protection"].pop("s9")),
            (Q, "duplicate_orders", lambda r: r["match"]["orders"].append(r["match"]["orders"][0])),
            (Q, "duplicate_orders", lambda r: r["match"]["orders"].append({"id": "again", "signal": "s3", "role": "entry"})),
            (Q, "match", lambda r: r["match"].update(refused={})),
            (Q, "match", lambda r: r["match"]["refused"].update(no=" ")),
            (Q, "match", lambda r: r["match"]["executions"].pop()),
            (Q, "match", lambda r: r["paper"]["trades"].pop()),
            (Q, "match", lambda r: r["match"]["orders"].append({"id": "x", "signal": "never", "role": "entry"})),
            (Q, "cost_gap", lambda r: r["match"].update(cost_gap_ok="yes")),
            (Q, "cost_gap", lambda r: [x.update(mid=x["mid"] - .1) for x in r["match"]["executions"] if x["order"].endswith("-e")]),
        ]
        for i, (part, name, change) in enumerate(cases):
            with self.subTest(name, case=i):
                r = self.result(change)[part]
                self.assertEqual(r["gates"][name]["result"], "fail")
                self.assertEqual(r["verdict"], "not_met")
        self.assertEqual(self.result(trials=10 ** 9)["profitability"]["gates"]["deflated_sharpe"]["result"], "fail")

    def test_counts_come_from_the_rows(self):
        """600 trades that somebody states are the trades that are there."""
        def few(sessions, each):
            return lambda r: r.update(zip(("paper", "match"), log(PAPER_DAYS[:sessions], each)))
        for change, name in ((few(89, 6), "sessions"), (few(100, 4), "trades"), (few(166, 3), "trades"), (few(130, 3), "trades_per_strategy")):
            with self.subTest(name):
                self.assertEqual(self.result(change)["paper"]["gates"][name]["result"], "fail")

        def stated(r):
            r["paper"].update(strategies={"a": 600}, duplicate_orders=0, trades=r["paper"]["trades"][:4])
        self.assertEqual(self.result(stated)["paper"]["verdict"], "not_met")

        def third(r):                                           # a strategy that signalled and never traded has not shown 200 trades
            r["match"]["signals"][-1]["strategy"] = "c"
        self.assertEqual(self.result(third)["paper"]["gates"]["trades_per_strategy"]["result"], "fail")
        out = self.result(lambda r: r["paper"].update(not_counted=PAPER_DAYS[:5]))["paper"]["gates"]
        self.assertEqual((out["sessions"]["value"], out["trades"]["value"], out["sessions"]["result"]), (205, 615, "pass"))

    def test_only_the_reviewers_own_comment_signs(self):
        """A link, a name, an owner's hand or another record's signature is not the reviewer."""
        def forged(**c):
            def f(r):
                comment(2, f"RECOMPUTED invented {E.statement(r)}", **c)
            return f
        gate = lambda c: self.result(c, again=False)["profitability"]["gates"]["independent_recomputation"]  # noqa: E731
        self.assertEqual((gate(forged())["result"], gate(forged())["basis"]), ("pass", "word"))
        for c in (forged(app="claude"), forged(app=None), lambda r: r["fills"][5]["entry"][0].__setitem__(3, 0.0), lambda r: SAID[2].update(updated_at="later")):
            self.assertEqual(gate(c)["result"], "fail")
        self.assertEqual(gate(lambda r: SAID.pop(2))["result"], "missing")       # nobody could read it

    def test_a_member_must_pass_alone(self):
        """The book of a strong and a slightly weaker strategy is good; the weaker one has no recomputation."""
        halves = lambda other: lambda r: r["portfolio"].update(members=[{"weight": .5, "record": "self"}, {"weight": .5, "record": other}])  # noqa: E731
        two = good(seed=11, name="other", n=3)
        self.assertEqual(self.result(halves(two))["profitability"]["verdict"], "met")
        for k in ("recomputed_by", "fills", "lock_sha256"):
            g = self.result(halves({a: b for a, b in two.items() if a != k}))["profitability"]
            self.assertEqual((g["gates"]["portfolio_sharpe"]["result"], g["verdict"]), ("fail", "not_met"))

    def test_a_stock_written_off_must_be_declared(self):
        def lost(reason):
            def f(r):
                t, d = r["trades"][0], DAYS[0]
                x, fee = r["fills"][0], 500 * .0001
                x["exit"][0][2:], t[5], t[8] = [0.0, 0.0], 0.0, reason
                r["trades"][0] = t[:3] + [500, 100.0, 0.0, -100 * 500 - fee, -1.0, reason]
                r["daily_returns"]["values"][d] = (r["trades"][0][6] + r["trades"][1][6]) / 1e5
            return f
        ask = lambda reason: self.result(lost(reason))["profitability"]["gates"]["record_agrees_with_its_trades"]["value"]  # noqa: E731
        self.assertTrue(any("from 100.0 to 0.0" in x or "worthless" in x for x in ask("close")))
        self.assertFalse(any("from 100.0 to 0.0" in x or "nobody declared" in x for x in ask("worthless")))
        self.assertIn("nobody declared", E.fill_faults(["2018-01-02T10:00:01", "2018-01-02T10:01:01", 1, 1, 1.0, 1.0, 0, 0, "worthless"],
                                                       {"entry": [[1801, 1, 0.0, 0.0]], "exit": [[1861, 1, 1.0, 0.0]]}, False))       # nothing is bought for nothing

    def test_impossible_trades_are_refused(self):
        """The proven holes, without fills to give them away."""
        for change in (lambda r: r["trades"][0].__setitem__(2, 7), lambda r: r["trades"][0].__setitem__(1, r["trades"][0][0][:10] + "T09:00:00"), lambda r: r["trades"][0].__setitem__(5, 0.0),
                       lambda r: r["main"].update(sharpe=math.nan), lambda r: r["main"].update(total_return=0), lambda r: r["main"].pop("sharpe"),
                       lambda r: r["daily_returns"]["values"].update({DAYS[-1]: -1.5}), lambda r: r["daily_returns"]["values"].update({DAYS[3]: -1.0})):
            r = self.result(lambda r: (r.pop("fills"), change(r)), again=False)
            self.assertEqual(r["profitability"]["gates"]["record_agrees_with_its_trades"]["result"], "fail")

    def test_losing_everything_is_a_verdict_and_not_a_crash(self):
        def ruin(r):
            d = DAYS[3]
            r["trades"][6][6] = -E.equity_on(r["daily_returns"]["values"], 1e5, True)[d] - r["trades"][7][6]
            r["daily_returns"]["values"][d] = -1.0
        r = self.result(ruin)["profitability"]
        self.assertEqual((r["verdict"], r["measured"]["max_drawdown"]), ("not_met", 1.0))

    def test_two_assumptions_must_both_pass(self):
        with mock.patch.dict(E.PERIODS, {"invented": {**E.PERIODS["invented"], "variants": ("b",), "assumption": "a"}}):
            def both(r, v):
                same = [[f"{t[0][:10]} S{i}", t[0][:10], t[3], 100.0, True] for i, t in enumerate(r["trades"])]
                r.update(assumption="a", orders=same, order_of=list(range(len(same))))
                return {**v, "assumption": "b", "order_of": list(range(len(same)))}

            def attach(v):
                m = E.ratios(list(v["daily_returns"]["values"].values()), [t[6] for t in v["trades"]])
                return lambda r: (r.update(variants={"b": both(r, v)}), r["recomputed_by"].update(variants={"b": m}), resign(r))
            res = lambda c=None: (lambda r: (r["profitability"]["verdict"], r["profitability"]["gates"]["also_b"]["result"]))(self.result(c))  # noqa: E731
            self.assertEqual(res(), ("incomplete", "missing"))
            self.assertEqual(res(attach(good(seed=3))), ("met", "pass"))
            self.assertEqual(res(attach(good(-.0012, seed=3))), ("not_met", "fail"))
            self.assertEqual(res(lambda r: r.update(variants={"b": both(r, good(seed=3))})), ("not_met", "fail"))     # nobody recomputed the second

    def test_a_few_lucky_trades_are_not_an_edge(self):
        def lucky(r):
            for t in r["trades"]:
                t[6] = -10.0
            for t in r["trades"][:12]:
                t[6] = 5000.0
        g = self.result(lucky)["profitability"]["gates"]
        self.assertEqual(g["without_best_1pct"]["result"], "fail")

    def test_a_record_that_disagrees_with_its_trades_fails(self):
        def better_day(r):
            d = sorted(r["daily_returns"]["values"])[100]
            r["daily_returns"]["values"][d] += 1e-4
        for change in (better_day, lambda r: r["trades"].pop(50), lambda r: r["main"].update(sharpe=9.9), lambda r: r["main"].update(trades=5),
                       lambda r: r["trades"].append(["2031-01-01T10:00:00", "2031-01-01T11:00:00", 1, 1, 1., 1., 5., 0., "x"])):
            self.assertEqual(self.result(change)["profitability"]["gates"]["record_agrees_with_its_trades"]["result"], "fail")

    def test_constant_equity_is_declared_not_guessed(self):
        def constant(r):
            for d in r["daily_returns"]["values"]:
                r["daily_returns"]["values"][d] = sum(t[6] for t in r["trades"] if t[0][:10] == d) / 1e5
            r["main"] = {k: v for k, v in headline(r).items() if k in E.CLAIMS}
        gate = lambda c: self.result(c)["profitability"]["gates"]["record_agrees_with_its_trades"]["result"]  # noqa: E731
        self.assertEqual(gate(constant), "fail")
        self.assertEqual(gate(lambda r: (constant(r), r.update(equity_basis="constant"))), "pass")
        for bad in (None, "both"):
            self.assertEqual(gate(lambda r: r.update(equity_basis=bad)), "fail")
        with mock.patch.dict(E.PERIODS, {"invented": {**E.PERIODS["invented"], "equity_basis": "compounding"}}):
            self.assertEqual(gate(lambda r: (constant(r), r.update(equity_basis="constant"))), "fail")

    def test_numbers_that_are_not_numbers_stop_the_report(self):
        with self.assertRaises(ValueError):
            self.result(lambda r: r["trades"][0].__setitem__(6, math.nan), again=False)
        self.assertEqual(self.result(lambda r: r["fills"][0]["entry"][0].__setitem__(2, math.nan), again=False)["profitability"]["verdict"], "not_met")
        with self.assertRaises(ValueError):
            E.ratios([], [])


class Paths(unittest.TestCase):
    def test_drawdown_grows_with_time_and_with_risk(self):
        d = list(GOOD["daily_returns"]["values"].values())
        a, b = E.drawdown_paths(d, paths=300), E.drawdown_paths([3 * x for x in d], paths=300)
        self.assertLess(a["1y"]["median"], a["5y"]["median"])
        self.assertLess(a["1y"]["p95"], b["1y"]["p95"])


# What may be anything without changing the verdict, and why. Everything else must close it.
WORD = {
    "trades.#.7": "the result in units of risk: described, never judged",
    "trades.#.8": "the reason of the exit: described; only 'worthless' has a meaning, and only with a price of zero",
    "match.cost_gap_ok": "somebody's opinion: it may only fail the gate, so leaving it out changes nothing",
}
# Values another honest record could have had. Before the reviewer signs, nothing distinguishes them;
# afterwards any change breaks the signature. For the paper log the broker's own files must be compared (trading/matching.py).
PLAUSIBLE = {
    ("fills.#.entry_from", "zero"),                                       # decided at the bell
    ("paper.protection.*.no_stop_s", "zero"),                             # a stop that came with the entry
    ("match.executions.#.half_spread", "zero"),                           # makes the cost gap larger, never smaller
    ("match.executions.#.id", "text"), ("match.refused.*", "text"),       # any name that is not taken, any reason that is given
    ("paper.not_counted", "missing"),                                     # nothing was left out, which is what the empty list says
}


def paths(x, at=()):
    """Every place of the record, containers too."""
    yield at
    for k, v in x.items() if isinstance(x, dict) else enumerate(x) if isinstance(x, list) else ():
        yield from paths(v, (*at, k))


def shape(at):
    """Rows of one table have one shape; the columns of a trade and of a fill are told apart."""
    column = {"trades": 2, "fills": 4}.get(at[0])
    return ".".join("*" if i and at[i - 1] in ("values", "daily", "protection", "refused", "quotes") else str(k) if not isinstance(k, int) or i == column else "#" for i, k in enumerate(at))


BROKEN = {"nan": math.nan, "infinite": math.inf, "none": None, "true": True, "text": "x", "negative": "-", "zero": 0, "missing": "-", "twice": "-"}


class Corruption(unittest.TestCase):
    """One field at a time, random rows of every shape, each way of being wrong."""

    def survivors(self, sign, rows):
        rng, by, out, tried = np.random.default_rng(5), defaultdict(list), set(), 0
        rec = copy.deepcopy(GOOD)
        for at in paths(rec):
            if at:
                by[shape(at)].append(at)
        for name, places in sorted(by.items()):
            for j in sorted(set(rng.integers(0, len(places), rows).tolist())):
                for kind, new in BROKEN.items():
                    at = places[j]
                    rec = {**GOOD, at[0]: copy.deepcopy(GOOD[at[0]])}
                    spot = rec
                    for k in at[:-1]:
                        spot = spot[k]
                    old = spot[at[-1]]
                    if kind == "missing":
                        del spot[at[-1]]
                    elif kind == "twice":                       # a key written twice is refused at load, see below
                        if not isinstance(spot, list):
                            continue
                        spot.insert(at[-1], copy.deepcopy(old))
                    elif kind == "negative":
                        if not isinstance(old, (int, float)) or old == 0:
                            continue
                        spot[at[-1]] = -old
                    elif new == old and type(new) is type(old):
                        continue
                    else:
                        spot[at[-1]] = new
                    tried += 1
                    if sign:
                        try:
                            resign(rec)
                        except Exception:                       # it cannot even be signed
                            continue
                    try:
                        met = E.verdict(E.paper(rec) if at[0] in ("paper", "match", "paper_signed_by", "paper_fees_signed_by") else E.judged(rec, 1e5, 10, True)[0]) == "met"
                    except E.Invalid:
                        met = False
                    if met:
                        out.add((name, kind))
        return out, tried

    def test_no_corrupted_field_keeps_the_verdict(self):
        resign(copy.deepcopy(GOOD))
        self.assertTrue(E.evaluate(GOOD, 1e5, 10)["met"])
        out, tried = self.survivors(sign=False, rows=1)
        self.assertGreater(tried, 500)
        self.assertEqual(out, set())                            # the two signatures cover every field
        out, _ = self.survivors(sign=True, rows=3)
        self.assertEqual({(n, k) for n, k in out if n not in WORD} - PLAUSIBLE, set())
        self.assertEqual({n for n, _ in out} - set(WORD) - {n for n, _ in PLAUSIBLE}, set())
        self.assertNotIn(("match.cost_gap_ok", "none"), out)
        resign(copy.deepcopy(GOOD))


def moved(r, seconds, days=0):
    """Every trade ``seconds`` later in its day, stamps and fills alike; the exit ``days`` calendar days later."""
    for t, f in zip(r["trades"], r["fills"]):
        for j in (0, 1):
            t[j] = (datetime.fromisoformat(t[j]) + timedelta(seconds=seconds, days=days * j)).isoformat()
        for side in ("entry", "exit"):
            for x in f[side]:
                x[0] += seconds + E.DAY_S * (side == "exit" and days > 0)
            f[f"{side}_from"] += seconds + E.DAY_S * (side == "exit" and days > 0)


class Coordinated(unittest.TestCase):
    """A forger who keeps every total consistent, and even obtains both signatures. Each case met everything
    in the review of 2026-12-25."""

    def forged(self, change):
        r = copy.deepcopy(GOOD)
        change(r)
        r["main"] = {k: v for k, v in headline(r).items() if k in E.CLAIMS}
        out = E.evaluate(seal(r), 1e5, 10)
        self.addCleanup(resign, GOOD)
        return out

    def closes(self, change, part, gate, result="fail"):
        out = self.forged(change)
        self.assertEqual((out["met"], out[part]["gates"][gate]["result"]), (False, result), (gate, out[part]["gates"][gate]["value"]))

    def test_the_forger_starts_from_what_passes(self):
        self.assertTrue(self.forged(lambda r: None)["met"])

    def test_the_paper_log(self):
        def other(r):
            for x in (*r["match"]["signals"], *r["paper"]["trades"]):
                x["strategy"] = "some_other_bot"

        def paper(days, change=lambda text: text):
            return lambda r: r.update(zip(("paper", "match"), json.loads(change(json.dumps(log(days))))))

        def rich(r):
            r["paper"].update(equity=1e12, daily={d: 1e-6 + 1e-7 * math.sin(i) for i, d in enumerate(r["paper"]["daily"])})

        def slipped(r):                                         # 50 bps against the middle, explained by a stated half spread of 60
            for x in r["match"]["executions"]:
                x.update(mid=x["mid"] - .5 * (1 if x["order"].endswith("-e") else -1), half_spread=.6)

        def dear(r):                                            # 5 bps, just inside the width that may be stated
            for x in r["match"]["executions"]:
                x.update(mid=x["price"] - .05 * (1 if x["order"].endswith("-e") else -1), half_spread=.05)
        for change, gate in ((other, "registered"), (rich, "registered"), (slipped, "cost_gap"), (dear, "cost_gap"), (paper(DAYS[:210]), "every_session"), (paper(PAPER_DAYS[40:210]), "every_session"),
                             (paper(PAPER_DAYS[:210], lambda t: t.replace("T15:", "T07:")), "match"), (paper(PAPER_DAYS[:210], lambda t: t.replace("T15:", "T21:")), "match")):
            with self.subTest(gate):
                self.closes(change, "paper", gate)

    def test_the_day_the_paper_log_may_begin_and_end(self):
        now = lambda s: mock.patch.object(E, "clock", lambda: datetime.fromisoformat(s))  # noqa: E731
        with now("2021-01-04T12:00:00+00:00"):                  # most of the log has not happened yet
            self.closes(lambda r: None, "paper", "registered")
        last = PAPER_DAYS[209]
        with now(f"{last}T18:00:00+00:00"):                     # its last session is still on
            self.closes(lambda r: None, "paper", "registered")
        for period, result in (({"paper_from": None}, "missing"), ({"paper_to": None}, "missing"), ({"paper_from": DAYS[-1]}, "fail"), ({"paper_from": "2020-05-25"}, "fail"), ({"strategies": ("a", "b", "c")}, "fail")):
            with mock.patch.dict(E.PERIODS, {"invented": {**E.PERIODS["invented"], **period}}):
                self.closes(lambda r: None, "paper", "trades_per_strategy" if "strategies" in period else "registered", result)
        self.assertEqual({p[x] for x in ("paper_from", "paper_to") for k, p in E.PERIODS.items() if k not in ("invented", "other")}, {None})      # nothing is registered yet

    def test_the_paper_log_needs_its_own_signature(self):
        r = resign(copy.deepcopy(GOOD))
        r["paper"], r["match"] = log(PAPER_DAYS[:200])          # as good, and not what was signed
        self.assertEqual((E.paper(r)["signed"]["result"], E.judged(r, 1e5, 10, True)[0]["independent_recomputation"]["result"]), ("fail", "pass"))
        r = resign(copy.deepcopy(GOOD))
        for change, result in ((dict(at=f"{PAPER_DAYS[209]}T15:30:00Z"), "fail"), (dict(app="claude"), "fail"), (dict(app=None), "fail")):
            comment(12, E.paper_line(r), **({"at": f"{PAPER_DAYS[209]}T22:00:00Z"} | change))
            self.assertEqual(E.paper(r)["signed"]["result"], result)
        SAID.pop(12)
        self.assertEqual(E.paper(r)["signed"]["result"], "missing")
        del r["paper_signed_by"]
        self.assertEqual(E.verdict(E.paper(r)), "incomplete")
        resign(GOOD)

    def test_the_judged_record(self):
        P, agrees = "profitability", "record_agrees_with_its_trades"

        def geared(r):
            for t, f in zip(r["trades"], r["fills"]):
                n = t[3] = t[3] * 50
                t[5] = (t[6] + 100.0 * n + n * .0001) / n / (1 - 20 / 1e6)
                f["entry"][0][1:3], f["exit"][0][1:3] = [n, 100.0], [n, t[5]]

        def free(r):
            for f in r["fills"]:
                f["entry"][0][3] = f["exit"][0][3] = 0.0
        for change in (lambda r: moved(r, 36000), lambda r: moved(r, 19800), lambda r: moved(r, 0, 60), lambda r: moved(r, 0, 4), geared, free):
            with self.subTest():
                self.closes(change, P, agrees)
        for tag, result in ((lambda name: None, "fail"), (lambda name: "0" * 40, "fail"), (mock.Mock(side_effect=G.Unread("503")), "missing")):
            with mock.patch.object(G, "read_tag", tag):
                self.closes(lambda r: None, P, "judged_once", result)
        with mock.patch.dict(E.PERIODS, {"invented": {**E.PERIODS["invented"], "tests": 2}}):
            self.closes(lambda r: None, P, "trial_registered")

    def test_an_early_close_and_a_carried_position(self):
        """2018-07-03 closed at 13:00 and the 4th was a holiday."""
        ask = lambda a, b: E.impossible_stay(datetime.fromisoformat(a), datetime.fromisoformat(b))  # noqa: E731
        self.assertEqual((ask("2018-07-03T12:00:00", "2018-07-03T13:00:00"), ask("2018-07-03T12:00:00", "2018-07-05T09:30:01")), ("", ""))
        for a, b in (("2018-07-03T12:00:00", "2018-07-03T13:00:01"), ("2018-07-03T12:00:00", "2018-07-04T10:00:00"), ("2018-07-03T12:00:00", "2018-07-06T10:00:00"), ("2018-07-07T10:00:00", "2018-07-07T11:00:00"),
                     ("2018-07-05T09:29:59", "2018-07-05T10:00:00"), ("2018-07-05T11:00:00", "2018-07-05T10:00:00")):
            self.assertTrue(ask(a, b), (a, b))

    def test_a_thin_spread_does_not_make_doubled_costs_free(self):
        t, f = ["2018-01-02T10:00:01", "2018-01-02T10:06:41", 1, 10, 100.0, 100.0, -.001, 0.0, "x"], lambda h: {"entry": [[1801, 10, 100.0, h]], "exit": [[2201, 10, 100.0, h]]}
        costs = [E.from_fills({"trades": [t], "fills": [f(h)]}, {**FEES, "sec_usd_per_million": [["2016-01-01", 0.0]]})[0][0] for h in (1e-9, E.LEAST_HALF, .01)]
        self.assertAlmostEqual(costs[0], costs[1])
        self.assertAlmostEqual(costs[0], 20 * (E.LEAST_HALF + 100 * E.SLIP) + .001)
        self.assertGreater(costs[2], costs[1])

    def test_the_equity_is_the_registered_one_and_days_are_compared_in_dollars(self):
        for eq in (1e12, 100000.01):
            with self.assertRaises(E.Invalid):
                E.evaluate(GOOD, eq, 10)
        row = [["2018-01-02T10:00:00", "", 1, 1, 1.0, 1.0, 1000.0]]
        self.assertEqual(E.consistent({"2018-01-02": 1e-9}, row, 1e12), [])
        self.assertTrue(E.consistent({"2018-01-02": 1e-6}, row, 1e12))        # a million dollars, once inside the tolerance

    def test_two_readings_are_of_the_same_orders_and_no_copy(self):
        period = {**E.PERIODS["invented"], "assumption": "halt", "variants": ("quiet",)}

        def record(change=lambda r, v: None):
            """The second reading met one order two cents of spread wider, after a silence."""
            r = copy.deepcopy(GOOD)
            r.update(assumption="halt", order_of=list(range(len(r["trades"]))), orders=[[f"{t[0][:10]} S{i}", t[0][:10], t[3], 100.0, True] for i, t in enumerate(r["trades"])])
            v = {k: copy.deepcopy(r[k]) for k in ("trades", "fills", "main", "daily_returns", "equity_basis", "order_of")} | {"assumption": "quiet"}
            v["fills"][0]["exit"][0][3] = .025
            r["variants"] = {"quiet": v}
            change(r, v)
            seal(r)["recomputed_by"]["variants"] = {"quiet": headline(v)}
            return E.evaluate(resign(r), 1e5, 10)["profitability"]
        with mock.patch.dict(E.PERIODS, {"invented": period}):
            self.assertEqual(record()["verdict"], "met")
            copied = record(lambda r, v: v.update(fills=copy.deepcopy(r["fills"])))
            self.assertEqual((copied["verdict"], copied["gates"]["also_quiet"]["value"]), ("incomplete", {"readings": "missing"}))
            def reworded(change):                               # N3: a copy with something changed that moves no money
                def f(r, v):
                    v.update(fills=copy.deepcopy(r["fills"]))
                    change(v)
                return f

            def later(v):                                       # a millisecond, stamps and all
                v["fills"][0]["entry_from"] -= .001
                v["fills"][0]["exit"][0][0] += .001
            for change in (lambda v: v["trades"][0].__setitem__(8, "x "), lambda v: v["trades"][0].__setitem__(7, .51), later, lambda v: v["fills"][0]["entry"][0].__setitem__(3, .0051)):
                self.assertEqual(record(reworded(change))["gates"]["also_quiet"]["value"], {"readings": "missing"})
            for change in (lambda r, v: v.update(assumption="halt"), lambda r, v: r.pop("assumption"), lambda r, v: r.pop("orders"), lambda r, v: v["order_of"].reverse(), lambda r, v: v["order_of"].__setitem__(1, 0),
                           lambda r, v: v.update(orders=[]), lambda r, v: r["orders"][0].__setitem__(2, 1), lambda r, v: r["orders"][0].__setitem__(3, 90.0), lambda r, v: r["orders"][1].__setitem__(0, r["orders"][0][0]), lambda r, v: r["orders"][0].__setitem__(0, "o0"),
                           lambda r, v: r["orders"][0].__setitem__(4, False), lambda r, v: r["orders"][0].__setitem__(4, 1), lambda r, v: v.pop("fills")):
                self.assertEqual(record(change)["gates"]["also_quiet"]["value"]["readings"], "fail")


    def test_n1_the_end_of_the_log_was_registered(self):
        """A good log cut off before a bad day, or signed on the first good evening."""
        for n in (168, 170, 175, 190, 209, 210, 211):
            r = copy.deepcopy(GOOD)
            r["paper"], r["match"] = log(PAPER_DAYS[:n])
            resign(r)
            g = E.paper(r)
            self.assertEqual((g["registered"]["result"], E.verdict(g) == "met"), ("pass", True) if n == 210 else ("fail", False), n)
        resign(GOOD)

    def test_n5_rows_of_one_symbol_are_one_position(self):
        rows = [["2018-01-02T10:00:00", "2018-01-02T11:00:00", 1, 50, 100.0, 100.0, 0.0]] * 10
        ask = lambda names: len(E.borrowed({"2018-01-02": 0.0}, rows[:len(names)], 1e5, False, .05, names))  # noqa: E731
        self.assertEqual((ask(["A"]), ask(["A"] * 2), ask(["A"] * 10), ask(list("ABCDEFGHIJ")), ask(["A", "a"]), ask(["A", None])), (0, 1, 1, 0, 1, 1))
        self.assertEqual({p.get("symbol") for p in E.PERIODS.values()}, {"QQQ", "XYZ", None})
        many = {k: v for k, v in E.PERIODS["invented"].items() if k != "symbol"} | {"max_weight": .1}

        def split(names):                                       # each position as ten signals of a tenth
            def f(r):
                k, p = r["match"], r["paper"]
                for rows, key in ((k["signals"], ()), (k["orders"], ("signal",)), (k["executions"], ("order",)), (p["trades"], ())):
                    old = [x for x in rows if x["id"] != "no"]
                    rows[:] = [x for x in rows if x["id"] == "no"] + [{**x, "id": f"{x['id']}~{n}", **{q: f"{x[q]}~{n}" for q in key}} for x in old for n in range(10)]
                for x in k["executions"]:
                    x["shares"] = x["shares"] / 10
                for x in p["trades"]:
                    x["pnl"] = x["pnl"] / 10
                for x in k["signals"]:
                    x["symbol"] = names(x["id"])
                p["protection"] = {f"{i}~{n}": v for i, v in p["protection"].items() for n in range(10)}
            return f
        for limit, names, ok in ((.1, lambda i: "AAA", True), (.05, lambda i: "AAA", False), (.05, lambda i: "ABCDEFGHIJ"[int(i[-1])] if "~" in i else "A", True), (.05, lambda i: "a", False), (.05, lambda i: None, False)):
            r = copy.deepcopy(GOOD)
            split(names)(r)
            with mock.patch.dict(E.PERIODS, {"invented": {**many, "max_weight": limit}}), mock.patch.object(E, "sale_fee", lambda *a: 0.0):
                p = r["paper"]
                ex = {x["id"]: x for x in r["match"]["executions"]}
                by = defaultdict(float)
                for t in p["trades"]:
                    i, n = t["id"].split("~")
                    a, b = ex[f"{i}-e1~{n}"], ex[f"{i}-x1~{n}"]
                    t["pnl"] = b["shares"] * (b["price"] - a["price"])
                    by[p["protection"][t["id"]]["end"][:10]] += t["pnl"]
                p["daily"] = {d: by[d] / 1e5 for d in p["daily"]}
                resign(r)
                self.assertEqual(E.paper(r)["record_agrees_with_its_executions"]["result"] == "pass", ok, (limit, names("s0~3")))
        self.closes(lambda r: r["match"]["signals"][0].update(symbol="ABC"), "paper", "record_agrees_with_its_executions")
        resign(GOOD)

    def test_n2_no_position_larger_than_registered_and_none_on_credit(self):
        def larger(n):
            def f(r):
                p, k, by = r["paper"], r["match"], defaultdict(float)
                ex = {x["id"]: x for x in k["executions"]}
                for t in p["trades"]:
                    a, b = ex[t["id"] + "-e1"], ex[t["id"] + "-x1"]
                    a["shares"] = b["shares"] = n
                    b["price"] = round(100 + (b["price"] - 100) * 100 / n, 4)
                    b["mid"], d = b["price"] + .01, p["protection"][t["id"]]["end"][:10]
                    t["pnl"] = n * (b["price"] - 100) - E.sale_fee(FEES, d, [(0, n, b["price"], 0)])
                    by[d] += t["pnl"]
                p["daily"] = {d: v / 1e5 for d, v in by.items()}
            return f
        for n in (5000, 700):                                   # 500 % of the capital, and 70 % where 60 % is registered
            self.closes(larger(n), "paper", "record_agrees_with_its_executions")
        row = lambda a, b, n: [a, b, 1, n, 100.0, 100.0, 0.0]  # noqa: E731
        ask = lambda *rows, most=.6: E.borrowed({"2018-01-02": 0.0, "2018-01-03": 0.0}, list(rows), 1e5, False, most, [chr(65 + i) for i in range(len(rows))])  # noqa: E731
        one, two, night = row("2018-01-02T10:00:00", "2018-01-02T11:00:00", 550), row("2018-01-02T10:30:00", "2018-01-02T12:00:00", 550), row("2018-01-02T15:00:00", "2018-01-03T11:00:00", 550)
        self.assertEqual((ask(one, night), len(ask(one, two)), len(ask(night, row("2018-01-03T10:00:00", "2018-01-03T12:00:00", 550)))), ([], 1, 1))
        self.assertTrue(ask(one, most=.5) and ask(one, most=None))
        with mock.patch.dict(E.PERIODS, {"invented": {**E.PERIODS["invented"], "max_weight": .4}}):
            self.closes(lambda r: None, "profitability", "record_agrees_with_its_trades")
        self.assertEqual({k: p["max_weight"] for k, p in E.PERIODS.items() if k not in ("invented", "other")}, {"qqq-2016-2023": .25, "stocks-in-play:B": .05, "stocks-in-play:C": .05})

    def test_n4_the_tagged_commit_holds_the_lock(self):
        for tag, file, result in ((lambda n: "0" * 40, None, "fail"), (lambda n: COMMIT, lambda c, p: b"{}", "fail"), (lambda n: COMMIT, mock.Mock(side_effect=G.Unread("503")), "missing")):
            with mock.patch.object(G, "read_tag", tag), mock.patch.object(G, "read_file", file or G.read_file):
                self.closes(lambda r: r.update(commit=tag("")), "profitability", "judged_once", result)
        for tree, result in (({**TREE, "trading/backtest.py": "0" * 40}, "fail"), ({k: v for k, v in TREE.items() if k != "trading/costs.py"}, "fail"), (G.Unread("503"), "missing")):
            with mock.patch.object(G, "read_tree", mock.Mock(side_effect=[tree] * 9)):
                self.closes(lambda r: None, "profitability", "judged_once", result)

    def test_n5_a_locked_file_edited_afterwards(self):
        """The report, its limits, the register, the fees, the calendars: all of them, on the disk."""
        r = resign(copy.deepcopy(GOOD))
        with tempfile.TemporaryDirectory() as t:
            for p in E.DEPENDS:
                os.makedirs(os.path.dirname(os.path.join(t, p)), exist_ok=True)
                shutil.copy(os.path.join(E.ROOT, p), os.path.join(t, p))
            with mock.patch.object(E, "ROOT", t):
                self.assertEqual(E.bound(r)[0]["result"], "pass")
                for p in E.DEPENDS:
                    path = os.path.join(t, p)
                    with open(path, "rb") as f:
                        was = f.read()
                    for now in (was + b" ", None):
                        os.remove(path)
                        if now is not None:
                            with open(path, "wb") as f:
                                f.write(now)
                            self.assertIn(f"{p} changed after the lock", E.bound(r)[0]["value"])
                    self.assertEqual(E.bound(r)[0]["result"], "fail")
                    with open(path, "wb") as f:
                        f.write(was)
        short = json.dumps({**json.loads(LOCK), "sha256": {k: v for k, v in FILES.items() if k != "trading/trials.json"}})
        with tempfile.TemporaryDirectory() as t:                # a lock that forgot one of them
            path = os.path.join(t, "lock.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write(short)
            with mock.patch.dict(E.PERIODS, {"invented": {**E.PERIODS["invented"], "lock": path}}):
                self.assertIn("code_sha256", E.bound({**r, "lock_sha256": hashlib.sha256(short.encode()).hexdigest()})[0]["value"])

    def test_every_module_of_the_report_is_among_them(self):
        import ast
        todo, seen = ["trading/evidence.py"], set()
        while todo:
            path = todo.pop()
            if path in seen:
                continue
            seen.add(path)
            with open(os.path.join(E.ROOT, path), encoding="utf-8") as f:
                for n in (n for n in ast.parse(f.read()).body if isinstance(n, ast.ImportFrom) and n.level):
                    base = os.path.dirname(path) if n.level == 1 else os.path.dirname(os.path.dirname(path))
                    todo += [f"{base}/{x.replace('.', '/')}.py" for x in ([n.module] if n.module else [a.name for a in n.names])]
        self.assertEqual(seen - set(E.DEPENDS), set())

    def test_a_refusal_that_quotes_the_line_is_no_signature(self):
        r = resign(copy.deepcopy(GOOD))
        for line, n, ask in ((E.paper_line(r), 12, lambda: E.paper(r)["signed"]["result"]), (E.result_line(r), 2, lambda: E.judged(r, 1e5, 10, True)[0]["independent_recomputation"]["result"]),
                             (APPROVAL, 1, lambda: E.bound(r)[0]["result"])):
            was = copy.deepcopy(SAID[n])
            self.assertEqual(ask(), "pass")
            SAID[n]["body"] = f"I do NOT confirm this. The line I refused:\n`{line}`"
            self.assertEqual(ask(), "fail")
            SAID[n] = was

    def test_the_fees_of_the_paper_sessions_are_signed_or_missing(self):
        r, name = resign(copy.deepcopy(GOOD)), "record_agrees_with_its_executions"
        self.assertEqual(E.paper(r)[name]["result"], "pass")
        with mock.patch.object(E, "PAPER_FEES", os.path.join(E.PREREG, "not-written-yet.json")):
            g = E.paper(r)
            self.assertEqual((g[name]["result"], E.verdict(g)), ("missing", "incomplete"))
        self.assertFalse(os.path.exists(os.path.join(E.PREREG, "paper-fees.json")))      # nobody has verified any yet
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "f.json")
            for change, sign in (({"note": "other bytes"}, False), ({"verified": False}, True), ({"verified_through": PAPER_DAYS[208]}, True), ({"taf_per_share": [["2020-07-01", .0001]]}, True)):
                G.write_json(p, {**FEES, **change})
                if sign:
                    with open(p, "rb") as f:
                        comment(8, f"FEES paper {hashlib.sha256(f.read()).hexdigest()}")
                with mock.patch.object(E, "PAPER_FEES", p):
                    self.assertNotEqual(E.paper({**r, "paper_fees_signed_by": {"agent": "chatgpt", "comment": 8 if sign else 9}})[name]["result"], "pass")


class Calendar(unittest.TestCase):
    def test_2027_and_2028_are_those_of_the_exchange(self):
        """Three sources that were written apart: the published list, the rules, and the half days of trading/hours.py."""
        from trading.data import _nyse
        with open(os.path.join(E.PREREG, "nyse-2027-2028.json"), encoding="utf-8") as f:
            c = json.load(f)
        self.assertEqual(c["holidays"], sorted(d.isoformat() for y in (2027, 2028) for d in _nyse(y)))
        self.assertEqual(c["early_close_13_00"], [d for d in E.sessions() if d >= "2027" and E.close_time(E.day(d)).hour == 13])
        self.assertEqual((E.calendar_end(), E.after("2026-12-31"), E.after("2028-12-29")), ("2028-12-31", "2027-01-04", ""))
        self.assertGreater(len(E.expected_sessions({"first": "2026-12-22", "last": E.calendar_end()})), E.LIMITS["sessions"])


class Tag(unittest.TestCase):
    def test_what_github_answers(self):
        good = {"ref": "refs/tags/judged-x", "object": {"type": "commit", "sha": COMMIT}}

        def web(answer):
            if isinstance(answer, Exception):
                return mock.patch("urllib.request.urlopen", side_effect=answer)
            return mock.patch("urllib.request.urlopen", lambda q, timeout: io.BytesIO(json.dumps(answer).encode()))
        error = lambda code: urllib.error.HTTPError("u", code, "", {}, None)  # noqa: E731
        with web(good):
            self.assertEqual(READ_TAG("x"), COMMIT)
        with web(error(404)):
            self.assertIsNone(READ_TAG("x"))
        with mock.patch("urllib.request.urlopen", lambda q, timeout: io.BytesIO(q.full_url.encode())):
            self.assertTrue(READ_FILE(COMMIT, "trading/x.json").endswith(f"/contents/trading/x.json?ref={COMMIT}".encode()))
        with web(error(404)):
            self.assertIsNone(READ_FILE(COMMIT, "trading/x.json"))
        tree = {"truncated": False, "tree": [{"path": "a", "type": "blob", "sha": "1"}, {"path": "d", "type": "tree", "sha": "2"}]}
        with web(tree):
            self.assertEqual(READ_TREE(COMMIT), {"a": "1"})
        for bad in ({**tree, "truncated": True}, {}, [], error(404), error(500), TimeoutError()):
            with web(bad), self.assertRaises(G.Unread):
                READ_TREE(COMMIT)
        for bad in (error(403), TimeoutError()):
            with web(bad), self.assertRaises(G.Unread):
                READ_FILE(COMMIT, "trading/x.json")
        for bad in (error(403), error(500), TimeoutError(), {}, [], {**good, "ref": "refs/tags/judged-y"}, {**good, "object": {"type": "tag", "sha": COMMIT}}):
            with web(bad), self.assertRaises(G.Unread):
                READ_TAG("x")


class CommandLine(unittest.TestCase):
    def run_it(self, more, record=QQQ, text=None):
        with tempfile.TemporaryDirectory() as t:
            p, out = os.path.join(t, "m.json"), os.path.join(t, "o.json")
            with open(p, "w") as f:
                f.write(json.dumps(more) if text is None else text)
            r = subprocess.run([sys.executable, "-m", "trading.evidence", "--record", record, "--equity", "100000", "--add", p, "--out", out], capture_output=True, text=True)
            if not os.path.exists(out):
                return r.returncode, r.stdout
            with open(out) as f:
                return r.returncode, json.load(f)

    def test_later_evidence_cannot_replace_the_registered_result(self):
        self.assertEqual(self.run_it({"trades": []})[0], 2)
        self.assertEqual(self.run_it({"main": {}})[0], 2)
        code, out = self.run_it({"timing": {"bps_per_side": 2, "mean_daily_bps": -.1}})
        self.assertEqual((code, out["profitability"]["verdict"]), (1, "not_met"))

    def test_the_exit_code_says_what_the_verdict_says(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "r.json")
            G.write_json(p, resign(copy.deepcopy(GOOD)))
            args = ["--record", p, "--equity", "100000", "--out", os.path.join(t, "o.json")]
            with mock.patch("builtins.print"), mock.patch.object(E, "trials_total", lambda: 10):
                self.assertEqual(E.main(args), 0)
                for k in ("paper", "fills", "recomputed_by"):
                    G.write_json(p, {a: b for a, b in GOOD.items() if a != k})
                    self.assertEqual(E.main(args), 1)
                G.write_json(p, {**GOOD, "trades": 5})
                self.assertEqual(E.main(args), 2)
                for bad in ("0", "-5", "nan", "inf"):
                    self.assertEqual(E.main(["--record", QQQ, "--equity", bad]), 2)

    def test_the_line_to_sign(self):
        with tempfile.TemporaryDirectory() as t:
            p = os.path.join(t, "r.json")
            G.write_json(p, resign(copy.deepcopy(GOOD)))
            with mock.patch("builtins.print") as said:
                self.assertEqual(E.main(["--record", p, "--equity", "1", "--statement"]), 0)
                self.assertEqual([c[0][0] for c in said.call_args_list], [SAID[2]["body"].strip("`"), SAID[12]["body"]])
                self.assertEqual(E.main(["--record", QQQ, "--equity", "1", "--statement"]), 2)

    def test_a_file_that_cannot_be_read_is_refused_and_not_judged(self):
        with tempfile.TemporaryDirectory() as t, mock.patch("builtins.print") as said:
            p = os.path.join(t, "r.json")
            for raw in (None, b"\xff\xfe", b"", b"[" * 200_000, b'{"id": "x"', b'{"id": "x", "daily_returns": {"values": {"2024-01-02": 1e999}}, "trades": [[1]]}', b'{"id": ["x"]}', b"{}"):
                if raw is not None:
                    with open(p, "wb") as f:
                        f.write(raw)
                self.assertEqual(E.main(["--record", p, "--equity", "100000"]), 2, raw and raw[:40])
                self.assertIn("REFUSED", said.call_args[0][0])
            G.write_json(p, {**resign(copy.deepcopy(GOOD)), "variants": {"quiet": 5}, "approval": [1]})
            self.assertEqual(E.main(["--record", p, "--equity", "100000"]), 1)      # readable, and wrong

    def test_json_that_hides_something_is_refused(self):
        for text in ('{"timing": {"mean_daily_bps": NaN}}', '{"timing": {"mean_daily_bps": Infinity}}', '{"timing": {"mean_daily_bps": -1}, "timing": {"mean_daily_bps": 1}}', "[]", "{"):
            code, out = self.run_it(None, text=text)
            self.assertEqual((code, out[:7]), (2, "REFUSED"), text)
        code, out = self.run_it(None, text='{"timing": {"mean_daily_bps": 1e999}}')
        self.assertEqual((code, out["profitability"]["gates"]["timing_cost"]["result"]), (1, "fail"))


if __name__ == "__main__":
    unittest.main()
