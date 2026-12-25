"""``Runner._flatten`` step by step: its helpers are scripted, and everything it does is written down in order: what it
cancels, sends, waits for, blocks and logs. The other tests judge by what the broker holds in the end; from there most
single steps of the two exits that are not in use (``replace``, ``stop``) and of the ways out of trouble look alike."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from trading import paper

T0 = datetime(2026, 1, 20, 16, 0, tzinfo=timezone.utc)


def stop(i="s", qty=5, filled=0, status="new", cid="t-s-k-0", **k):
    return {"id": i, "client_order_id": cid, "type": "stop", "side": "sell", "qty": str(qty), "filled_qty": str(filled), "status": status, "stop_price": "99", **k}


def target(i="t", cid="leg", **k):
    return {"id": i, "client_order_id": cid, "type": "limit", "side": "sell", "qty": "5", "filled_qty": "0", "status": "new", "limit_price": "130", **k}


def moved(i="x", **k):
    return {"id": i, "client_order_id": "t-x-k-0", "type": "market", "side": "sell", "qty": "5", "filled_qty": "0", "status": "new", **k}


def entry(i="e"):
    return {"id": i, "client_order_id": "t-e-k", "type": "market", "side": "buy", "qty": "5", "filled_qty": "0", "status": "new"}


def book(qty=5, *orders, key="k", n_exits=0, **k):
    return paper.Book(qty=qty, total=qty, key=key, n_exits=n_exits, open_ours=list(orders), **k)


FLAT = book(0)


class Exits(unittest.TestCase):
    def go(self, books, qtys=None, mode="cancel", ends=None, sends=(), why="signal", until=None, quote=(100, 100.1, 0, 0), near=False, settles=(), by_stop=(), by_target=(), last=(), took=0.0, waits=(), close_in=9999):
        """Each of the lists is used up from the left; its last entry stays. An exception in a list is raised."""
        r, did, clock = object.__new__(paper.Runner), [], [0.0]
        lists = {"books": list(books), "qtys": list(qtys if qtys is not None else [b.qty if b else 0 for b in books]), "sends": list(sends), "settles": list(settles), "by_stop": list(by_stop), "by_target": list(by_target), "last": list(last), "waits": list(waits)}

        def nxt(name, default=None):
            x = lists[name]
            v = default if not x else x.pop(0) if len(x) > 1 else x[0]
            if isinstance(v, Exception):
                raise v
            return v

        def settle(orders):
            did.append(("cancel", *[o["id"] for o in orders]))
            r.settled = {o["id"]: {"filled_qty": str((ends or {}).get(o["id"], o["filled_qty"]))} for o in orders}
            return nxt("settles", True)

        def send(sym, qty, side, cid):
            did.append(("send", qty, side, cid))
            return nxt("sends", {"id": "m"})

        def fresh_quote():
            clock[0] += took
            return quote() if callable(quote) else quote
        r.__dict__.update(
            sym="QQQ", prefix="t", exit_mode=mode, until=None if until is None else T0 + timedelta(seconds=until), exposed=False, exposed_at=None, failed=False, exit_due="old", blocks={}, confirmed={}, reads=0,
            close_utc=T0 + timedelta(seconds=close_in), now=lambda: T0 + timedelta(seconds=clock[0]), mono=lambda: clock[0], sleep=lambda s: (did.append(("sleep", s)), clock.__setitem__(0, clock[0] + s))[0],
            log=lambda kind, **k: did.append((kind, *[f"{a}={k[a]}" for a in ("reason", "qty", "left", "expected", "broker_qty", "our_qty", "attempts", "seconds", "order") if a in k])),
            block=lambda name, **k: (did.append(("block", name)), r.blocks.__setitem__(name, k))[0], safe_book=lambda: nxt("books"), broker_qty=lambda: (nxt("qtys"), {"current_price": "100"}), fresh_quote=fresh_quote,
            cancel_and_settle=settle, near=lambda b, q: near() if callable(near) else near, _wait=lambda i, **k: (did.append(("wait", i)), nxt("waits", {"status": "filled", "filled_avg_price": "100"}))[1],
            exit_by_stop=lambda b, q, pad, w: (did.append(("move stop", pad)), nxt("by_stop"))[1], exit_by_replace=lambda b, p, pad, w: (did.append(("move target", pad)), nxt("by_target"))[1],
            ensure_protection=lambda b: did.append(("protect", b.qty)), broker=SimpleNamespace(submit_market=send))
        if last:
            r.last_resort = lambda w, m: nxt("last")
        ok = r._flatten(why)
        self.r = r
        return ok, did

    def check(self, want, *a, ok=True, failed=False, exposed=False, **k):
        got, did = self.go(*a, **k)
        self.assertEqual(did, want)
        self.assertEqual((got, self.r.failed, self.r.exposed), (ok, failed, exposed))
    # --

    def test_the_exit_in_use(self):
        """The exit in use: cancel, count, sell."""
        self.check([('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], [5, 5, 0])
        self.check([('cancel', 's'), ('send', 5.0, 1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=-5', 'attempts=1', 'seconds=0.0')],
                   [book(-5, stop(side="buy")), FLAT], [-5, -5, 0])
        self.check([('cancel', 's'), ('send', 1.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=1', 'attempts=1', 'seconds=0.0')],
                   [book(1, stop(qty=1)), FLAT], [1, 1, 0])
        self.check([('cancel', 's'), ('send', 1.0, 1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=-1', 'attempts=1', 'seconds=0.0')],
                   [book(-1, stop(qty=1, side="buy")), FLAT], [-1, -1, 0])
        self.check([('cancel', 's'), ('flatten_recount', 'reason=signal', 'expected=5.0'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], [5, 4, 0])
        self.check([('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], [5, 9, 0])
        self.check([('cancel', 's'), ('stop_cancel_pending', 'reason=signal'), ('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5, stop()), book(5, stop()), FLAT], [5, 5, 5, 0], settles=[False, True])
        self.check([('cancel', 's'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], ends={"s": 5})
        self.check([('cancel', 's'), *([('send', 1.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm')] * 2), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5, stop()), book(1), FLAT], [5, 1, 1, 0], ends={"s": 4})
        self.check([('cancel', 's'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], ends={"s": 6})
        self.check([('cancel', 's'), ('send', 3.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop(filled=1, qty=6)), FLAT], [5, 3, 0], ends={"s": 3})
        self.check([('cancel', 's'), ('flatten_recount', 'reason=signal', 'expected=5.0'), ('send', 2, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5, stop()), book(2), FLAT], [5, 2, 2, 0])
        self.check([('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), None, FLAT], [5, RuntimeError("x"), 0])
        self.check([('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), book(5), FLAT], [5, RuntimeError("x"), 0])
        self.check([('cancel', 's'), ('flatten_recount', 'reason=signal', 'expected=5.0'), ('send', 2, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('sleep', 2), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=3', 'seconds=2.0')],
                   [book(5, stop()), book(2), book(2), FLAT], [5, RuntimeError("x"), 2, 2, 0])
        self.check([('send', 5, -1, 't-x-none-0'), ('order_confirmed', 'order=t-x-none-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, key=None), FLAT])
        self.check([('send', 5, -1, 't-x-k-2'), ('order_confirmed', 'order=t-x-k-2'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, n_exits=2), FLAT])
        self.check([('cancel', 's'), ('send', 0.5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=0.5', 'attempts=1', 'seconds=0.0')],
                   [book(.5, stop(qty=.5)), FLAT], [.5, .5, 0])
        self.check([('cancel', 's'), ('flatten_recount', 'reason=signal', 'expected=0.5'), ('cancel',), ('flatten', 'reason=signal', 'qty=0.5', 'attempts=1', 'seconds=0.0')],
                   [book(.5, stop(qty=.5)), FLAT], [.5, .3, 0])

    def test_nothing_held(self):
        """Nothing held, or not what we think."""
        self.check([('cancel',)],
                   [FLAT])
        self.check([('cancel', 't'), ('leftover_order', 'reason=signal'), ('cancel',)],
                   [book(0, target()), FLAT], settles=[False, True])
        self.check([('cancel', 't'), ('cancel',)],
                   [book(0, target()), FLAT], ends={"t": 5})
        self.check([('cancel', 't'), ('cancel',)],
                   [book(0, target()), FLAT], ends={"t": 0.5})
        self.check([('cancel', 's')],
                   [book(0, stop(filled=1, qty=6))])
        self.check([*([('sleep', 2.0)] * 2), ('block', 'foreign_position'), ('flatten_refused', 'reason=signal', 'broker_qty=5', 'our_qty=0')],
                   [None, book(5), FLAT], ok=False, failed=True)
        self.check([('flatten_retry', 'reason=signal'), ('sleep', 2.0), ('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=2.0')],
                   [book(5), book(5), FLAT], [RuntimeError("x"), 5, 0])
        self.check([('sleep', 2), ('block', 'foreign_position'), ('flatten_refused', 'reason=signal', 'broker_qty=9', 'our_qty=5')],
                   [book(5)], [9], ok=False, failed=True)
        self.check([('sleep', 2), ('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=2.0')],
                   [book(5), book(5), FLAT], [9, 5, 0])
        self.check([('sleep', 2), ('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('block', 'foreign_position'), ('flatten_refused', 'reason=signal', 'broker_qty=9', 'our_qty=5')],
                   [book(5), book(5), book(5), FLAT], [9, 5, 9, 9], ok=False, failed=True, exposed=True)
        self.check([('entry_cancelled_for_exit', 'reason=signal'), ('cancel', 'e'), ('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5, entry()), book(5), FLAT])
        self.check([('entry_cancelled_for_exit', 'reason=signal'), ('cancel', 'e'), ('sleep', 1), ('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=1.0')],
                   [book(5, entry()), book(5), FLAT], settles=[False, True])
        self.check([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('position_flipped', 'qty=-5'), ('block', 'position_flipped'), ('send', 5, 1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5), book(-5), FLAT], failed=True)
        self.check([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('position_flipped', 'qty=-5'), ('block', 'position_flipped'), *([('send', 5, 1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm')] * 2), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=3', 'seconds=0.0')],
                   [book(5), book(-5), book(-5), FLAT], failed=True)

    def test_an_answer_that_is_a_refusal(self):
        """An answer that is a refusal, a duplicate, or never final."""
        self.check([('send', 5, -1, 't-x-k-0'), ('flatten_dedup', 'reason=signal', 'order=t-x-k-0'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5), FLAT], sends=[RuntimeError("422 client_order_id must be unique")])
        self.check([*([('send', 5, -1, 't-x-k-0'), ('flatten_retry', 'reason=signal', 'order=t-x-k-0'), ('sleep', 0.4)] * 5), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=error'), ('protect', 5)],
                   [book(5)], sends=[RuntimeError("422 no")], ok=False, failed=True, exposed=True)
        self.check([*([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm')] * 5), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=new'), ('protect', 5)],
                   [book(5)], waits=[{"status": "new"}], ok=False, failed=True, exposed=True)
        self.check([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), *([('sleep', 0.4)] * 4), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=None', 'order=new')],
                   [book(5), None], [5, 5], waits=[{"status": "new"}], ok=False, failed=True, exposed=True)
        self.check([('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop())], until=0, ok=False, failed=True)
        self.check([*([('send', 5, -1, 't-x-k-0'), ('flatten_retry', 'reason=signal', 'order=t-x-k-0'), ('sleep', 0.4)] * 5), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=error'), ('protect', 5)],
                   [book(5), book(5)], until=2, sends=[RuntimeError("422 no")], ok=False, failed=True, exposed=True)
        self.check([('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 4), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=8.0')],
                   [book(5, moved(), pending_exit=True), None, book(5, moved(), pending_exit=True), book(5), FLAT], [5]*2 + [0])
        self.check([('flatten_wait', 'reason=signal'), ('sleep', 2), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=2.0')],
                   [book(5, moved(), pending_exit=True), FLAT], [5, 0])
        self.check([('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 2), ('cancel',), ('flatten', 'reason=signal', 'qty=1', 'attempts=1', 'seconds=4.0')],
                   [book(1, moved(), pending_exit=True), book(1, pending_exit=True), book(0, pending_exit=True), FLAT], [1, 0])
        self.check([('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 15), ('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 15), ('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 15), ('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 15), ('flatten_wait', 'reason=signal'), *([('sleep', 2)] * 15), ('cancel', 'x'), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, moved(), pending_exit=True)], ok=False, failed=True)
        self.check([*([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm')] * 5), ('cancel', 'a', 'm'), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=new'), ('protect', 5)],
                   [book(5)] * 5 + [book(5, moved("a"), moved("m", type="stop"), stop())], waits=[{"status": "new"}], ok=False, failed=True, exposed=True)
        self.check([*([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm')] * 5), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=new')],
                   [book(5)] * 5 + [book(5), FLAT], waits=[{"status": "new"}], ok=False, failed=True, exposed=True)
        self.check([*([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm')] * 5), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=new')],
                   [book(5)] * 5 + [book(5), None], waits=[{"status": "new"}], ok=False, failed=True, exposed=True)

    def test_replace(self):
        """Replace: the target is moved, the stop stays."""
        self.check([('move target', 0.002), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop(), target()), FLAT], mode="replace", by_target=[{"filled_avg_price": "101"}])
        self.check([('move target', 0.002), ('move target', 0.01), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5, stop(), target()), book(5, stop(), target()), FLAT], mode="replace", by_target=[{"filled_avg_price": "101"}, None])
        self.check([('move target', 0.002), *([('move target', 0.01)] * 3), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=new'), ('protect', 5)],
                   [book(5, stop(), target())], mode="replace", by_target=[{"status": "new"}], ok=False, failed=True)
        self.check([('move target', 0.002), *([('move target', 0.01)] * 3), *([('block', 'unsafe_exit'), ('unsafe_exit', 'reason=manual_emergency'), ('cancel', 's', 't'), ('stop_cancel_pending', 'reason=manual_emergency')] * 4), ('block', 'exit_failed'), ('flatten_failed', 'reason=manual_emergency', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop(), target())], mode="replace", why="manual_emergency", settles=[False], ok=False, failed=True, exposed=True)
        self.check([('block', 'unsafe_exit'), ('unsafe_exit', 'reason=signal'), ('cancel', 's', 't'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop(), target()), FLAT], [5, 5, 0], mode="replace", close_in=1, failed=True)
        self.check([('exit_fallback', 'reason=signal'), ('cancel', 's', 't'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop(qty=3), target()), FLAT], [5, 5, 0], mode="replace")
        self.check([('exit_fallback', 'reason=signal'), ('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], [5, 5, 0], mode="replace")
        self.check([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5), FLAT], mode="replace")
        self.check([*([('exit_fallback', 'reason=signal'), ('cancel', 's', 't'), ('stop_cancel_pending', 'reason=signal')] * 8), ('cancel', 'a'), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop(qty=3), target(), moved("a"))], mode="replace", settles=[False], ok=False, failed=True, exposed=True)

    def test_stop(self):
        """Stop: the stop itself is moved."""
        self.check([('move stop', 0.0005), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], mode="stop", by_stop=[{"filled_avg_price": "101"}])
        self.check([('move stop', 0.0005), ('move stop', 0.0), *([('move stop', -0.0001)] * 2), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop())], mode="stop", by_stop=[{}], ok=False, failed=True)
        self.check([*([('move stop', 0.0005)] * 4), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop())], mode="stop", by_stop=[None], ok=False, failed=True)
        self.check([*([('move stop', 0.0005)] * 4), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=new'), ('protect', 5)],
                   [book(5, stop())], mode="stop", by_stop=[{"status": "new"}, None], ok=False, failed=True)
        self.check([('sleep', 1), ('move stop', 0.0005), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=1.0')],
                   [book(5, stop(status="pending_replace")), book(5, stop()), FLAT], mode="stop")
        self.check([*([('sleep', 1)] * 10), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop(status="pending_replace"))], mode="stop", settles=[False], ok=False, failed=True, exposed=True)
        self.check([*([('sleep', 1)] * 4), *([('exit_fallback', 'reason=manual_emergency'), ('cancel', 's'), ('stop_cancel_pending', 'reason=manual_emergency')] * 6), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=manual_emergency', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop(status="pending_replace"))], mode="stop", why="manual_emergency", settles=[False], ok=False, failed=True, exposed=True)
        self.check([*([('sleep', 1)] * 2), *([('exit_price_stale', 'reason=signal')] * 10), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop())], mode="stop", near=iter([True, True] + [False] * 9).__next__, quote=iter([(100, 100.1, 0, 0)] * 2 + [None] * 10).__next__, ok=False, failed=True)
        self.check([('exit_fallback', 'reason=signal'), ('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('exit_fallback', 'reason=signal'), ('cancel', 's'), ('flatten_recount', 'reason=signal', 'expected=5.0'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=0.0')],
                   [book(5, stop(status="pending_replace")), book(5, stop(status="pending_replace")), FLAT], [5, 5, 5, 0], mode="stop", close_in=1)
        self.check([*([('exit_price_stale', 'reason=signal')] * 10), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop())], mode="stop", quote=None, ok=False, failed=True)
        self.check([*([('exit_price_stale', 'reason=manual_emergency')] * 4), *([('block', 'unsafe_exit'), ('unsafe_exit', 'reason=manual_emergency'), ('cancel', 's'), ('stop_cancel_pending', 'reason=manual_emergency')] * 6), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=manual_emergency', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop())], mode="stop", quote=None, why="manual_emergency", settles=[False], ok=False, failed=True, exposed=True)
        self.check([('sleep', 1), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=1.0')],
                   [book(5, stop()), FLAT], mode="stop", near=True)
        self.check([*([('sleep', 1)] * 20), *([('exit_near_stop', 'reason=signal'), ('move stop', 0.0005)] * 4), ('cancel',), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=0', 'order=None')],
                   [book(5, stop())] * 25 + [FLAT], mode="stop", near=True, ok=False, failed=True)
        self.check([('move stop', 0.0005), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=1.0')],
                   [book(5, stop()), FLAT], mode="stop", took=1.0)
        self.check([('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=1.5')],
                   [book(5, stop()), FLAT], mode="stop", took=1.5)
        self.check([('move stop', 0.0005), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=2', 'seconds=3.0')],
                   [book(5, stop()), book(4, stop(qty=4)), FLAT], [5, 4, 4, 4, 0], mode="stop", took=1.5)
        self.check([('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=1.5')],
                   [book(5, stop()), FLAT], [5, RuntimeError("x"), 0], mode="stop", took=1.5)
        self.check([('move stop', 0.0005), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop(filled=1, qty=6)), FLAT], mode="stop", quote=None)
        self.check([('block', 'unsafe_exit'), ('unsafe_exit', 'reason=signal'), ('cancel', 's'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop()), FLAT], [5, 5, 0], mode="stop", close_in=1, failed=True)
        self.check([('exit_fallback', 'reason=signal'), ('cancel', 's', 't'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, stop(), target()), FLAT], [5, 5, 0], mode="stop")
        self.check([('exit_fallback', 'reason=signal'), ('cancel', 't'), ('send', 5.0, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5, target()), FLAT], [5, 5, 0], mode="stop")
        self.check([('send', 5, -1, 't-x-k-0'), ('order_confirmed', 'order=t-x-k-0'), ('wait', 'm'), ('cancel',), ('flatten', 'reason=signal', 'qty=5', 'attempts=1', 'seconds=0.0')],
                   [book(5), FLAT], mode="stop")
        self.check([*([('exit_fallback', 'reason=signal'), ('cancel', 's'), ('stop_cancel_pending', 'reason=signal')] * 10), ('cancel', 'a'), ('block', 'exit_failed'), ('flatten_failed', 'reason=signal', 'left=5', 'order=None'), ('protect', 5)],
                   [book(5, stop(qty=3))] * 10 + [book(5, stop(), moved("m", type="stop"), moved("a"))], mode="stop", settles=[False], ok=False, failed=True, exposed=True)


if __name__ == "__main__":
    unittest.main()
