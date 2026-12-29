"""Trade-by-trade matching with the broker. The base is the real trade of 2026-12-22: five executions."""
import ast
import collections
import copy
import json
import os
import random
import unittest
from datetime import datetime, timedelta, timezone

from trading import exposure, matching as M, public
from trading.paper import build_book, to_local

DAY, P = "2026-12-22", "myai-noise"


def order(i, cid, side, status="filled", qty=7, filled=7, avg=None, made="17:30:09.320245", done=None, legs=(), **k):
    return M.slim({"id": i, "client_order_id": cid, "created_at": f"{DAY}T{made}Z", "submitted_at": f"{DAY}T{made}Z", "filled_at": done and f"{DAY}T{done}Z", "symbol": "QQQ", "side": side,
                   "type": "market", "qty": str(qty), "filled_qty": str(filled), "filled_avg_price": avg, "status": status, "legs": list(legs), **k})


def fill(i, o, side, qty, price, at, cum):
    return {"id": i, "order_id": o, "symbol": "QQQ", "side": side, "qty": str(qty), "price": str(price), "transaction_time": f"{DAY}T{at}Z", "cum_qty": str(cum), "type": "fill"}


def base():
    stop = order("leg", "f53e", "buy", "canceled", filled=0, type="stop", stop_price="670.22", canceled_at=f"{DAY}T18:00:11.0198Z")
    orders = [order("in", f"{P}-e-1", "sell", avg="663.395714", done="17:30:12.869482", legs=[stop]), order("out", f"{P}-x-1-0", "buy", avg="665.398571", made="18:00:14.181978", done="18:00:17.589552")]
    fills = [fill("a", "in", "sell_short", 3, 663.39, "17:30:11.745301", 3), fill("b", "in", "sell_short", 4, 663.4, "17:30:12.869482", 7),
             fill("c", "out", "buy", 1, 665.43, "18:00:15.193234", 1), fill("d", "out", "buy", 2, 665.4, "18:00:17.252112", 3), fill("e", "out", "buy", 4, 665.39, "18:00:17.589552", 7)]
    logs = [{"kind": "entry_sending", "order": f"{P}-e-1"}, {"kind": "order_confirmed", "order": f"{P}-e-1"}, {"kind": "entry", "order": f"{P}-e-1", "side": -1, "filled_qty": 7.0, "fill_price": 663.395714},
            {"kind": "order_confirmed", "order": f"{P}-x-1-0"}]
    return orders, fills, logs


def run(change=None, record=True):
    o, f, e = base()
    first = exposure.report(o, P, M.ts(f"{DAY}T21:00:00Z"), (), {i: [(M.ts(x["transaction_time"]), M.way(x["side"]) * float(x["qty"])) for x in f if x["order_id"] == i] for i in ("in", "out")})
    for x in first["positions"] if record else []:
        e.append({"kind": "exposure", "status": "breach" if x["start"] in first["breaches"] else "ok", **{k: x[k] for k in ("start", "end", "no_stop_s")}})
    if change:
        change(o, f, e)
    return M.match(DAY, P, "QQQ", o, f, json.loads(json.dumps(e)))


def quick(o, f, e):
    """The same trade closed 4 s after the stop was cancelled: a session that can count."""
    o[0]["legs"][0]["canceled_at"] = f"{DAY}T18:00:14.0Z"


class Matching(unittest.TestCase):
    def clean(self, change=None):
        def both(o, f, e):
            quick(o, f, e)
            x = exposure.report(o, P, M.ts(f"{DAY}T21:00:00Z"), (), {i: [(M.ts(y["transaction_time"]), M.way(y["side"]) * float(y["qty"])) for y in f if y["order_id"] == i] for i in ("in", "out")})
            e[-1].update(status="ok" if x["status"] == "ok" else "breach", no_stop_s=x["positions"][0]["no_stop_s"])
            if change:
                change(o, f, e)
        return run(both)

    def test_the_real_trade_agrees_and_its_breach_is_named(self):
        r = run()
        self.assertEqual((r["executions"], r["positions"], len(r["reasons"])), (5, 1, 1))
        self.assertIn("6.57 s without a stop", r["reasons"][0].replace("6.569752", "6.57").replace("6.570", "6.57"))

    def test_an_orderly_trade_matches(self):
        r = self.clean()
        self.assertEqual((r["matched"], r["reasons"], r["states"]), (True, [], {"canceled": 1, "filled": 2}))

    def test_the_life_of_an_order_begins_when_it_was_made_not_when_it_was_touched(self):
        """Alpaca moves ``submitted_at`` of a stop to the moment it is touched."""
        r = self.clean(lambda o, f, e: o[1].update(submitted_at=f"{DAY}T18:05:00Z"))
        self.assertFalse([x for x in r["reasons"] if "outside the life" in x], r["reasons"])

    def test_every_difference_alone_is_enough(self):
        def put(i, **k):
            return lambda o, f, e: f[i].update(k)

        def swap(o, f, e):                                      # the counts stay equal: another trade of the same size
            for x in f[2:]:
                x["transaction_time"] = x["transaction_time"].replace("T18:00", "T18:07")
            o[1].update(filled_at=f"{DAY}T18:07:17.589552Z")
        cases = {
            "same execution twice": lambda o, f, e: f.append(dict(f[0])),
            "same id on another execution": put(1, id="a"),
            "no execution id": put(1, id=None),
            "unknown order id": put(1, order_id="x"),
            "wrong side": put(1, side="buy"),
            "other quantity": put(1, qty="3"),
            "a running total that jumps": put(0, cum_qty="4"),
            "other price": put(1, price="663.5"),
            "price that is not a price": put(1, price="0"),
            "missing part": lambda o, f, e: f.pop(3),
            "missing last part": lambda o, f, e: f.pop(),
            "before the order": put(0, transaction_time=f"{DAY}T17:29:00Z"),
            "after the cancellation": lambda o, f, e: o[1].update(canceled_at=f"{DAY}T18:00:15.3Z"),
            "another day": put(4, transaction_time="2026-12-23T18:00:17Z"),
            "rejected with a fill": lambda o, f, e: o[1].update(status="rejected"),
            "filled but not whole": lambda o, f, e: o[1].update(qty="8"),
            "same count, another time": swap,
            "confirmed but not at the broker": lambda o, f, e: e.append({"kind": "order_confirmed", "order": f"{P}-e-2"}),
            "an order of ours no log names": lambda o, f, e: e.pop(3),
            "entry without its line": lambda o, f, e: e.pop(2),
            "entry logged twice": lambda o, f, e: e.append(dict(e[2])),
            "log with another price": lambda o, f, e: e[2].update(fill_price=663.5),
            "log with another quantity": lambda o, f, e: e[2].update(filled_qty=6.0),
            "log with another side": lambda o, f, e: e[2].update(side=1),
            "no exposure record": lambda o, f, e: e.pop(),
            "exposure of another moment": lambda o, f, e: e[-1].update(end=f"{DAY}T18:00:18+00:00"),
            "exposure with other seconds": lambda o, f, e: e[-1].update(no_stop_s=0.5),
            "one exposure record too many": lambda o, f, e: e.append({**e[-1], "start": f"{DAY}T19:00:00+00:00", "end": f"{DAY}T19:10:00+00:00"}),
            "still open": lambda o, f, e: (f.__delitem__(slice(2, None)), o.pop()),
        }
        for name, change in cases.items():
            with self.subTest(name):
                r = self.clean(change)
                self.assertIs(r["matched"], False)
                self.assertTrue(r["reasons"])

    def test_the_same_record_from_two_runs_is_one(self):
        self.assertTrue(self.clean(lambda o, f, e: e.append(dict(e[-1])))["matched"])

    def test_a_cancelled_and_a_rejected_order_without_fills_are_fine(self):
        r = self.clean(lambda o, f, e: (o.append(order("c", f"{P}-e-9", "buy", "canceled", filled=0, canceled_at=f"{DAY}T17:40:00Z")), o.append(order("r", f"{P}-e-8", "buy", "rejected", filled=0)),
                                        e.extend({"kind": "order_confirmed", "order": f"{P}-e-{i}"} for i in (8, 9))))
        self.assertEqual((r["matched"], r["states"]), (True, {"canceled": 2, "filled": 2, "rejected": 1}))

    def test_other_clients_are_kept_apart(self):
        def beside(o, f, e):                                    # before our trade, and flat again
            o += [order("z1", "someone", "buy", avg="660", made="15:00:00", done="15:00:01"), order("z2", "someone-2", "sell", avg="661", made="15:10:00", done="15:10:01")]
            f += [fill("y1", "z1", "buy", 7, 660, "15:00:01", 7), fill("y2", "z2", "sell", 7, 661, "15:10:01", 7)]
        r = self.clean(beside)
        self.assertEqual((r["matched"], r["others"]), (True, ["someone", "someone-2"]), r["reasons"])

        def closes_ours(o, f, e):
            o.append(order("z", "someone", "buy", avg="664", made="17:45:00", done="17:45:01"))
            f.append(fill("y", "z", "buy", 7, 664, "17:45:01", 7))
        self.assertFalse(self.clean(closes_ours)["matched"])

    def test_a_quiet_day_matches(self):
        r = M.match("2026-12-23", P, "QQQ", base()[0], [], [{"kind": "session_end", "trades_today": 0}])
        self.assertEqual((r["matched"], r["executions"]), (True, 0))


def history(seed, others=True):
    """One random day of raw orders and executions, sensible or not: parts, cancelled remainders, stops too large,
    too small or too late, stops that sell in parts, exits that sell too much, other clients in between."""
    r, orders, fills, n = random.Random(seed), [], [], [0]
    start = datetime(2026, 12, 22, 14, 30, tzinfo=timezone.utc)
    iso, sec = (lambda t: t.isoformat().replace("+00:00", "Z")), (lambda a, b: timedelta(seconds=round(r.uniform(a, b), 6)))

    def order(cid, side, typ, qty, made):
        n[0] += 1
        return {"id": f"o{n[0]}", "client_order_id": cid, "symbol": "QQQ", "side": side, "type": typ, "qty": str(qty), "filled_qty": "0", "filled_avg_price": None, "status": "new",
                "created_at": iso(made), "submitted_at": iso(made), "updated_at": iso(made), "legs": []}

    def fill(o, parts, t):
        done = 0
        for q in parts:
            done, last, n[0] = done + q, t, n[0] + 1
            fills.append({"id": f"f{n[0]}", "order_id": o["id"], "symbol": "QQQ", "side": o["side"], "qty": str(q), "price": "600", "transaction_time": iso(t), "cum_qty": str(done)})
            t += sec(.001, 4)
        if not done:
            return t
        o.update(filled_qty=str(done), filled_avg_price="600", updated_at=iso(last), status="partially_filled")
        if done == int(o["qty"]):
            o.update(status="filled", filled_at=iso(last))
        return last

    def end(o, t, how=None):
        how = how or r.choice(("canceled", "canceled", "expired", "rejected", "replaced"))
        o.update({"status": how, {"rejected": "failed_at"}.get(how, how + "_at"): iso(t), "updated_at": iso(t)})

    def split(q):
        out = []
        while q > 0:
            out.append(r.randint(1, q))
            q -= out[-1]
        return out
    t = start + sec(-30, 600)
    for k in range(r.randint(1, 4)):
        side, q = r.choice(("buy", "sell")), r.randint(1, 9)
        away = {"buy": "sell", "sell": "buy"}[side]
        entry, leg = order(f"{P}-e-{k}", side, "market", q, t), order(f"leg{k}", away, "stop", q, t)
        entry["legs"] = [leg]
        orders.append(entry)
        held = got = q if r.random() < .75 else r.randint(0, q)
        t, stops = fill(entry, split(got), t + sec(0, 3)), [leg]
        if got < q:
            end(entry, t + sec(0, 3), "canceled")
            end(leg, t + sec(0, 3), "canceled")
            stops = []
        for j in range(r.choice((0, 0, 1, 2))):
            stops.append(order(f"{P}-s-{k}-{j}", away, "stop", r.choice((got or 1, got or 1, r.randint(1, 9))), t + sec(0, 20)))
            orders.append(stops[-1])
        leave = t + sec(5, 900)
        if others and r.random() < .3:
            orders.append(order(f"z{k}", r.choice(("buy", "sell")), "market", r.randint(1, 9), t + sec(1, 300)))
            fill(orders[-1], split(int(orders[-1]["qty"])), M.ts(orders[-1]["created_at"]) + sec(0, 2))
        for s in stops:
            x = r.random()
            if x < .25 and held > 0:
                sells = r.randint(1, min(int(s["qty"]), held) if r.random() < .8 else int(s["qty"]))
                held, last = held - sells, fill(s, split(sells), max(leave, M.ts(s["created_at"])) + sec(.001, 2))
                leave = last + sec(.001, 3)
                if s["status"] != "filled" and r.random() < .8:
                    end(s, leave)
            elif x < .9:
                end(s, max(M.ts(s["created_at"]), leave + sec(-3, 6)))
        if held > 0 or r.random() < .1:
            sells = max(1, held) + (r.random() < .05)
            orders.append(order(f"{P}-x-{k}-0", away, "market", sells, leave + sec(0, 6)))
            t = fill(orders[-1], split(sells), M.ts(orders[-1]["created_at"]) + sec(.001, 3))
        t = max(t, leave) + sec(1, 1200)
    r.shuffle(fills)
    return orders, fills, max([t, *(M.ts(f["transaction_time"]) for f in fills)]) + timedelta(seconds=30)


def judged(orders, prefix, fills, now):
    """What the runner itself would have measured: its book for the shares that others closed, and exposure.py."""
    parts = {}
    for f in sorted(fills, key=lambda f: M.ts(f["transaction_time"])):
        parts.setdefault(f["order_id"], []).append((to_local(f["transaction_time"]), M.way(f["side"]) * float(f["qty"]), float(f["price"])))
    ny = lambda t: t.replace(tzinfo=M.NY)  # noqa: E731
    cuts = [(ny(t), q) for t, q in build_book(orders, prefix, now.date(), parts).cuts]
    return cuts, exposure.report(orders, prefix, now, cuts, {i: [(ny(t), q) for t, q, _ in v] for i, v in parts.items()})


class Independent(unittest.TestCase):
    """``recount`` against exposure.py and the runner's book: two programs that share no code."""

    def same(self, orders, prefix, fills, now):
        cuts, a = judged(orders, prefix, fills, now)
        b = M.recount(orders, prefix, fills, now)
        self.assertAlmostEqual(sum(abs(q) for _, q in cuts), b["taken"])
        self.assertEqual(len(a["positions"]), len(b["positions"]))
        for x, y in zip(a["positions"], b["positions"]):
            self.assertEqual((exposure.ts(x["start"]), exposure.ts(x["end"]), bool(x.get("still_open")), x["flipped"], x["outside_session_s"] > 0), (y["start"], y["end"], y["open"], y["flipped"], y["outside"]))
            if "surplus_s" in x:                                  # since exposure.py measures it too, both must judge alike
                self.assertAlmostEqual(x["surplus_s"], y["surplus_s"], delta=M.AGREE_S)
                self.assertAlmostEqual(x["stray_s"], y["stray_s"], delta=M.AGREE_S)
                self.assertEqual(x["start"] in a["breaches"], y["bad"])
            else:
                self.assertEqual(x["start"] in a["breaches"], y["no_stop_s"] > M.BARE_S or y["outside"] or y["flipped"])
            self.assertAlmostEqual(x["no_stop_s"], y["no_stop_s"], delta=M.AGREE_S)
        return b

    def test_many_random_histories_give_the_same_numbers(self):
        seen = collections.Counter()
        for seed in range(1500):
            with self.subTest(seed=seed):
                orders, fills, now = history(seed)
                b = self.same(orders, P, fills, now)
                seen.update({"positions": len(b["positions"]), "taken": b["taken"] > 0, "loose": b["loose_s"] > M.BARE_S, "open": bool(b["held"]), "bad": any(x["bad"] for x in b["positions"]),
                             "good": bool(b["positions"]) and not any(x["bad"] for x in b["positions"]), "flipped": any(x["flipped"] for x in b["positions"])})
        self.assertTrue(all(seen[k] > 50 for k in ("positions", "taken", "loose", "open", "bad", "good", "flipped")), seen)       # they were not all of one kind

    def test_the_fourteen_real_positions_of_the_race_experiment(self):
        """Alpaca's own records of 2026-12-23, with stops cancelled at a target's first part."""
        with open(os.path.join(os.path.dirname(M.__file__), "..", "coordination", "results", "e2a-stop-move-20261223.json"), encoding="utf-8") as f:
            d = json.load(f)["data"]
        fills = [{"order_id": i, "side": "buy" if q > 0 else "sell", "qty": abs(q), "price": p, "transaction_time": t} for i, v in d["executions"].items() for t, q, p in v]
        b = M.recount(d["orders"], d["orders"][0]["client_order_id"].split("-e-")[0], fills, M.ts("2026-12-23T21:00:00Z"))
        self.assertEqual([x["no_stop_s"] for x in b["positions"]], [x["no_stop_s"] for x in d["exposure"]["positions"]])
        self.assertEqual((len(b["positions"]), b["loose_s"], b["held"], b["taken"]), (14, 0, 0, 0))

    def test_the_known_difference_a_stop_for_more_than_is_held(self):
        """exposure.py asked only whether the stops cover the position: 5 shares held and a stop for 9 was "ok" there."""
        o = [{**order("in", f"{P}-e-1", "buy", qty=5, filled=5, avg="600", done="17:30:10"), "legs": []},
             {**order("s", f"{P}-s-1-0", "sell", "canceled", qty=9, filled=0, made="17:30:11", type="stop", stop_price="590", canceled_at=f"{DAY}T17:59:59Z"), "legs": []},
             {**order("out", f"{P}-x-1-0", "sell", qty=5, filled=5, avg="601", made="18:00:00", done="18:00:01"), "legs": []}]
        f = [fill("a", "in", "buy", 5, 600, "17:30:10", 5), fill("b", "out", "sell", 5, 601, "18:00:01", 5)]
        _, a = judged(o, P, f, M.ts(f"{DAY}T21:00:00Z"))
        self.assertEqual(self.same(o, P, f, M.ts(f"{DAY}T21:00:00Z"))["loose_s"], 1788.0)
        logs = [{"kind": "order_confirmed", "order": x["client_order_id"]} for x in o] + [{"kind": "entry", "order": f"{P}-e-1", "side": 1, "filled_qty": 5, "fill_price": 600}] \
            + [{"kind": "exposure", "status": "ok", **{k: x[k] for k in ("start", "end", "no_stop_s")}} for x in a["positions"]]
        r = M.match(DAY, P, "QQQ", o, f, logs)
        self.assertIs(r["matched"], False)
        self.assertEqual(public.result(r)["reasons"], ["exposure_differs"])
        o[1]["qty"] = "5"
        self.assertEqual(M.match(DAY, P, "QQQ", o, f, logs)["reasons"], [])

    def test_the_log_and_the_records_must_agree_on_shares_that_others_closed(self):
        r = Matching.clean(self, lambda o, f, e: e.append({"kind": "closed_by_others", "our_qty": 0}))
        self.assertEqual((r["matched"], public.result(r)["reasons"]), (False, ["closed_by_another_client"]))

    def test_it_uses_neither_exposure_nor_the_book(self):
        with open(M.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names} | {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        self.assertFalse(names & {"exposure", "build_book", "Book", "to_local", "parts"})


class Edges(unittest.TestCase):
    """The limits themselves, asked of exposure.py and of ``recount`` alike."""

    def trade(self, held="17:30:10", covered="17:30:10", bare="18:00:00", out="18:00:00", qty=5, stop=None, stop_side="sell", day=DAY, sleep=None):
        """Bought at ``held``, a stop from ``covered`` to ``bare``, sold at ``out``."""
        t = lambda s: f"{day}T{s}Z"  # noqa: E731
        o = [{"id": "in", "client_order_id": f"{P}-e-1", "symbol": "QQQ", "side": "buy", "type": "market", "qty": str(qty), "filled_qty": str(qty), "filled_avg_price": "0.5", "status": "filled",
              "created_at": t(held), "submitted_at": t(held), "filled_at": t(held), "legs": []},
             {"id": "s", "client_order_id": f"{P}-s-1-0", "symbol": "QQQ", "side": stop_side, "type": "stop", "stop_price": "0.4", "qty": str(stop or qty), "filled_qty": "0", "filled_avg_price": None, "status": "canceled",
              "created_at": t(covered), "submitted_at": t(covered), "canceled_at": t(bare), "legs": []},
             {"id": "out", "client_order_id": f"{P}-x-1-0", "symbol": "QQQ", "side": "sell", "type": "market", "qty": str(qty), "filled_qty": str(qty), "filled_avg_price": "0.5", "status": "filled",
              "created_at": t(out), "submitted_at": t(out), "filled_at": t(out), "legs": []}]
        f = [{**fill("a", "in", "buy", qty, .5, "x", qty), "transaction_time": t(held)}, {**fill("b", "out", "sell", qty, .5, "x", qty), "transaction_time": t(out)}]
        now = M.ts(f"{day}T21:30:00Z")
        _, a = judged(o, P, f, now)
        (y,) = M.recount(o, P, f, now)["positions"]
        said = [{"kind": "order_confirmed", "order": x["client_order_id"]} for x in o] + [{"kind": "entry", "order": f"{P}-e-1", "side": 1, "filled_qty": qty, "fill_price": .5}] \
            + [{"kind": "exposure", "status": "breach" if x["start"] in a["breaches"] else "ok", **{k: x[k] for k in ("start", "end", "no_stop_s")}} for x in a["positions"]]
        self.assertEqual(a["status"] == "breach", y["bad"])
        self.assertAlmostEqual(a["positions"][0]["no_stop_s"], y["no_stop_s"], delta=M.AGREE_S)
        self.assertEqual(M.match(day, P, "QQQ", o, f, said)["matched"], not y["bad"])
        return a["status"], y

    def test_exactly_five_seconds_is_allowed_and_a_moment_more_is_not(self):
        for k, ok, bad in (("covered", "17:30:15", "17:30:15.001"), ("bare", "17:59:55", "17:59:54.999")):
            self.assertEqual(self.trade(**{k: ok})[0], "ok")
            self.assertEqual(self.trade(**{k: bad})[0], "breach")

    def test_a_stop_may_outlive_the_position_by_five_seconds(self):
        _, y = self.trade(bare="18:00:05")
        self.assertEqual((y["stray_s"], y["bad"]), (5.0, False))

    def test_the_first_and_the_last_moment_of_the_session_belong_to_it(self):
        self.assertEqual(self.trade(held="14:30:00", covered="14:30:00", bare="21:00:00", out="21:00:00")[0], "ok")
        self.assertEqual(self.trade(held="14:29:59", covered="14:29:59", bare="21:00:00", out="21:00:00")[0], "breach")
        self.assertEqual(self.trade(held="14:30:00", covered="14:30:00", bare="21:00:00", out="21:00:00.5")[0], "breach")

    def test_a_part_of_a_share_needs_its_stop_too_and_on_the_right_side(self):
        self.assertEqual(self.trade(qty=.4)[0], "ok")
        self.assertEqual(self.trade(qty=.4, stop=.3)[0], "breach")
        self.assertEqual(self.trade(qty=.4, stop_side="buy")[0], "breach")
        t = lambda s: M.ts(f"{DAY}T17:30:{s:02d}Z")  # noqa: E731
        rows = [{"id": i, "client_order_id": c, "symbol": "QQQ", "side": "buy", "type": k, "qty": "5", "filled_qty": q, "status": s, "created_at": t(0).isoformat(), "submitted_at": t(0).isoformat(), "legs": [], **x}
                for i, c, k, q, s, x in (("in", f"{P}-e-1", "market", "5", "filled", {"filled_at": t(0).isoformat()}), ("s", f"{P}-s-1-0", "stop", "0", "canceled", {"canceled_at": t(30).isoformat()}))]
        got = M.recount(rows, P, [{**fill("a", "in", "buy", 5, 600, "x", 5), "transaction_time": t(0).isoformat()}], t(40))
        self.assertEqual(got["loose_s"], 30.0)                                                     # it would have made the position larger

    def test_the_stop_of_an_entry_wakes_with_its_last_part(self):
        t = lambda s: f"{DAY}T17:30:{s:02d}Z"  # noqa: E731
        leg = {"id": "s", "client_order_id": "leg", "symbol": "QQQ", "side": "sell", "type": "stop", "qty": "0.8", "filled_qty": "0", "status": "new", "created_at": t(10), "submitted_at": t(10), "legs": []}
        o = [{"id": "in", "client_order_id": f"{P}-e-1", "symbol": "QQQ", "side": "buy", "type": "market", "qty": "0.8", "filled_qty": "0.8", "filled_avg_price": "600", "status": "filled", "created_at": t(10), "submitted_at": t(10),
              "filled_at": t(13), "legs": [leg]}]
        f = [{**fill(i, "in", "buy", .4, 600, "x", 0), "transaction_time": t(s)} for i, s in (("a", 10), ("b", 13))]
        _, a = judged(o, P, f, M.ts(t(50)))
        (y,) = M.recount(o, P, f, M.ts(t(50)))["positions"]
        self.assertEqual((a["positions"][0]["no_stop_s"], y["no_stop_s"], y["open"]), (3.0, 3.0, True))

    def test_an_exit_in_two_orders_the_first_cancelled_after_a_part(self):
        def two(o, f, e):
            o[1].update(status="canceled", filled_qty="3", filled_avg_price="665.41", filled_at=None, canceled_at=f"{DAY}T18:00:17.3Z")
            o.append(order("out2", f"{P}-x-1-1", "buy", qty=4, filled=4, avg="665.39", made="18:00:17.4", done="18:00:17.589552"))
            f[4].update(order_id="out2", cum_qty="4")
            e.append({"kind": "order_confirmed", "order": f"{P}-x-1-1"})
            o.append({**order("none", f"{P}-e-7", "buy", "rejected", filled=0), "filled_qty": None})
            e += [{"kind": "order_confirmed", "order": f"{P}-e-7"}, {"kind": "entry", "order": f"{P}-e-7", "side": 1, "filled_qty": None, "fill_price": None}]
        self.assertEqual(Matching.clean(self, two)["reasons"], [])

    def test_a_stop_that_works_without_any_position(self):
        """Neither before the first entry nor on a day without one does exposure.py look."""
        lone = {**order("s", f"{P}-s-1-0", "sell", "canceled", qty=5, filled=0, made="15:00:00", type="stop", canceled_at=f"{DAY}T15:00:10Z"), "legs": []}
        for old in ({}, {"created_at": "2026-12-21T15:00:00Z", "submitted_at": "2026-12-21T15:00:00Z"}, {"created_at": "2026-12-21T15:00:00Z", "submitted_at": "2026-12-21T15:00:00Z", "status": "new", "canceled_at": None}):
            r = M.match(DAY, P, "QQQ", [{**lone, **old}], [], [{"kind": "order_confirmed", "order": lone["client_order_id"]}])
            self.assertEqual((r["matched"], public.result(r)["reasons"]), (False, ["exposure_differs"]))
        self.assertEqual(M.recount([lone], P, [{**fill("y", "z", "buy", 3, 660, "15:00:04", 3)}], M.ts(f"{DAY}T21:00:00Z"))["loose_s"], 10.0)       # over somebody else's trade
        lone["canceled_at"] = f"{DAY}T15:00:05Z"
        self.assertTrue(M.match(DAY, P, "QQQ", [lone], [], [{"kind": "order_confirmed", "order": lone["client_order_id"]}])["matched"])

    def test_the_records_themselves_at_their_limits(self):
        def reasons(change):
            return Matching.clean(self, change)["reasons"]
        for put, bad in ((lambda o, f, e: f[1].update(qty="0"), "does not fit"), (lambda o, f, e: o[1].update(filled_qty="0", filled_avg_price=None), "executions give"),
                         (lambda o, f, e: f[0].update(transaction_time=f"{DAY}T17:30:08.320244Z"), "outside the life"), (lambda o, f, e: o[1].update(canceled_at=f"{DAY}T18:00:16.589551Z"), "outside the life")):
            self.assertTrue(any(bad in x for x in reasons(put)), bad)
        for put in (lambda o, f, e: f[0].update(transaction_time=f"{DAY}T17:30:08.320245Z"), lambda o, f, e: o[1].update(canceled_at=f"{DAY}T18:00:16.589552Z")):
            self.assertFalse(any("outside the life" in x for x in reasons(put)))
        nothing = [{"kind": "order_confirmed", "order": f"{P}-e-9"}, {"kind": "entry", "order": f"{P}-e-9", "side": 1, "filled_qty": 0.0, "fill_price": None}]
        self.assertEqual(reasons(lambda o, f, e: (o.append(order("c", f"{P}-e-9", "buy", "canceled", filled=0, canceled_at=f"{DAY}T17:40:00Z")), e.extend(nothing))), [])


class Counted(unittest.TestCase):
    def test_only_an_eligible_and_matched_day_counts_and_a_late_failure_takes_it_back(self):
        s = {d: {"day": d, "eligible": ok} for d, ok in (("a", True), ("b", True), ("c", False), ("d", True), ("e", "yes"))}
        m = {"a": {"day": "a", "matched": True}, "b": {"day": "b", "matched": False, "reasons": ["x"]}, "c": {"day": "c", "matched": True}, "e": {"day": "e", "matched": True}}
        before = copy.deepcopy(s)
        self.assertEqual(M.counted(s, {})["counted"], [])
        r = M.counted(s, m)
        self.assertEqual((r["counted"], sorted(r["not_counted"])), (["a"], ["b", "c", "d", "e"]))
        self.assertEqual(s, before)                             # the first verdict stays as it was
        self.assertEqual(M.counted({"a": {**s["a"], "day": "z"}}, m)["counted"], [])

    def test_a_day_without_runs_is_shown_as_not_measured_and_decides_nothing(self):
        bad = {"eligible": False, "reasons": ["runner silent for 60 s", "second"]}
        s = {"empty": {**bad, "runs": []}, "ran": {**bad, "runs": [{"id": 1}]}, "missing": bad, "null": {**bad, "runs": None}, "bare": {"eligible": False, "runs": [{"id": 1}]},
             "shut": {**bad, "runs": [], "no_session": True}, "unmatched": {"eligible": True, "runs": []}, "good": {"eligible": True, "runs": [{"id": 1}]}}
        s = {d: {"day": d, **v} for d, v in s.items()} | {"other": {**bad, "day": "z", "runs": []}}
        c = M.counted(s, {"good": {"day": "good", "matched": True}})
        before = copy.deepcopy((c, s))
        r, first = M.shown(c, s), "not eligible; runner silent for 60 s"
        self.assertEqual(r, {"counted": ["good"], "not_counted": {
            "empty": "not measured: no runs", "ran": first, "missing": first, "null": first, "bare": "not eligible", "shut": "not eligible",
            "unmatched": "not matched with the broker yet", "other": "a file about another day"}})
        self.assertEqual((c, s), before)                        # the data stay as they were
        self.assertEqual(c["not_counted"]["empty"], "not eligible")


if __name__ == "__main__":
    unittest.main()
