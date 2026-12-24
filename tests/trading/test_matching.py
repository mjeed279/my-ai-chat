"""Trade-by-trade matching with the broker. The base is the real trade of 2026-12-22: five executions."""
import copy
import json
import unittest

from trading import matching as M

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
    first = M.exposure.report(o, P, M.ts(f"{DAY}T21:00:00Z"), (), {i: [(M.ts(x["transaction_time"]), M.way(x["side"]) * float(x["qty"])) for x in f if x["order_id"] == i] for i in ("in", "out")})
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
            x = M.exposure.report(o, P, M.ts(f"{DAY}T21:00:00Z"), (), {i: [(M.ts(y["transaction_time"]), M.way(y["side"]) * float(y["qty"])) for y in f if y["order_id"] == i] for i in ("in", "out")})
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


if __name__ == "__main__":
    unittest.main()
