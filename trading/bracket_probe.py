"""E2a: does Alpaca's paper broker do what ``exit_mode: replace`` relies on? One share at a time.

It sends real PAPER orders, so it refuses to start unless ``--send-paper-orders`` is given, the
market is open, the account holds nothing in the symbol and has no open order in it, and the
symbol is not the one the bot trades. It ends by closing what it opened: every step of that is
repeated for minutes, and it is over only when a fresh look shows neither an order nor a share of
ours. No process can promise that about its own death, so ``--clean-up`` does the same from a second
one, for whatever an earlier run left behind; the workflow always runs it.

The exit code is 1 when the broker does not behave as ``exit_mode: replace`` needs. On GitHub, whose
logs and artifacts are public, only states, durations and the verdict are shown and saved, and a keyed
seal of the full record (``public.seal``); on your own machine everything is.

Questions, each answered from the broker's own records:
 1. After the entry fills, is the stop leg accepted as working, and after how long?
 2. Does moving the target through the market close the position, how fast, and is the stop
    cancelled by itself? Did the stop stay in place until the fill?
 3. How is the moved order listed: under its parent, on its own, or both? Does it carry our id?
 4. Is the same client id refused a second time?
 5. Does a target moved to a price that rests leave the stop working?
 6. Does cancelling one leg cancel the other?
 7. Does a stop that is listed as "held" really sell when the price touches it, and does the
    target then go? (A status is a word; only a fill is proof.)
 8. When the answer to an entry is lost after the broker took it, is it found by its id, once?

    python -m trading.bracket_probe --symbol SPY --send-paper-orders --out bracket.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

from . import exposure, public
from .alpaca_data import NY
from .paper import EPS, FINAL, AlpacaPaper, _filled, _num, own_fills

PREFIX = "myai-probe"
NEAR, TOUCH_S = 0.0002, 180     # question 7: a stop this close below the price, and how long to wait for it
CLEAN_TRIES = 25               # with waits of 1, 2, 4, 8, then 10 s: about four minutes of a broker that does not answer
SHOWN = frozenset(("target", "stop", "status", "seconds", "stop_after", "states_seen", "under_parent", "on_its_own", "client_id_kept", "listed_before", "target_after", "found",
                   "orders_with_this_id", "broker_said"))
KEEP = ("id", "client_order_id", "type", "side", "status", "qty", "filled_qty", "filled_avg_price", "limit_price", "stop_price", "time_in_force",
        "order_class", "created_at", "submitted_at", "filled_at", "canceled_at", "replaced_at", "replaced_by", "replaces")


class Refused(RuntimeError):
    pass


class Foreign(RuntimeError):
    """A position that our orders do not explain. It is never touched."""


def slim(o: dict) -> dict:
    return {**{k: o.get(k) for k in KEEP}, "legs": [slim(x) for x in o.get("legs") or []]}


class Probe:
    def __init__(self, broker: AlpacaPaper, symbol: str, bot_symbol: str, sleep=time.sleep, now=lambda: datetime.now(timezone.utc)):
        self.b, self.sym, self.sleep, self.now = broker, symbol, sleep, now
        self.start = now()
        self.tag = self.mine = f"{PREFIX}-{self.start:%Y%m%d%H%M%S}"
        self.out: dict = {}
        if symbol == bot_symbol:
            raise Refused("this is the bot's symbol: the probe would look like somebody else's trade to it")
        if not broker.clock()["is_open"]:
            raise Refused("the market is closed")
        if broker.position(symbol):
            raise Refused(f"the account already holds {symbol}")
        if any(o["status"] not in FINAL for o in broker.orders(symbol, (self.start - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"))):
            raise Refused(f"open orders in {symbol}")
        self.n = self.closes = 0

    def until(self, oid: str, states, seconds: float = 20) -> dict:
        waited = 0.0
        while True:
            o = self.b.order(oid)
            if o["status"] in states or waited >= seconds:
                return o
            self.sleep(.25)
            waited += .25

    def enter(self, below: float = .03) -> tuple[dict, dict, dict, float]:
        """A one-share GTC bracket: (entry, target, stop, fill price)."""
        self.n += 1
        ref = self.price()
        o = self.b.submit_entry(self.sym, 1, 1, round(ref * (1 - below), 2), f"{self.tag}-e-{self.n}", round(ref * 1.2, 2))
        o = self.until(o["id"], ("filled",))
        if o["status"] != "filled":
            raise Refused(f"entry {o['status']}")
        legs = {x["type"]: x for x in self.b.order(o["id"]).get("legs") or []}
        return o, legs["limit"], legs["stop"], _num(o["filled_avg_price"], "fill")

    def price(self) -> float:
        return self.quote(self.sym)

    limit_shares = 1
    quote = None                                      # set by main (IEX last bar) or a test

    def close(self) -> None:
        """Whatever happened: no order and no position of ours is left. A request that fails is repeated
        like everything else; the end is one look that shows both."""
        after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        last: Exception | None = None
        for i in range(CLEAN_TRIES):
            try:
                rows = [o for o in self.b.orders(self.sym, after) if str(o.get("client_order_id", "")).startswith(self.mine)]
                working = [x for o in rows for x in (o, *(o.get("legs") or [])) if x["status"] not in FINAL]
                for x in working:
                    self.b.cancel(x["id"])
                if working:
                    self.sleep(1)
                p = self.b.position(self.sym)
                q = _num(p["qty"], "position") if p else 0.0
                if abs(q) < EPS and not working:
                    return
                if abs(q) > self.limit_shares + EPS:
                    raise Foreign(f"{self.sym}: the position is larger than the probe can own; nothing sold")
                if abs(q) >= EPS:
                    self.closes += 1
                    o = self.b.submit_market(self.sym, abs(q), -1 if q > 0 else 1, f"{self.tag}-x-close{self.closes}")
                    self.until(o["id"], ("filled",))
                continue                               # look again at once: only that look may end this
            except Foreign:
                raise
            except (RuntimeError, OSError) as err:     # refused, unreachable or unknown: read everything again
                last = err
            self.sleep(min(10, 2 ** i))
        raise RuntimeError(f"{self.sym}: could not close the probe's position: {type(last).__name__}: {last}")

    @classmethod
    def clean_up(cls, broker: AlpacaPaper, symbol: str, bot_symbol: str, sleep=time.sleep, now=lambda: datetime.now(timezone.utc)) -> bool:
        """For a run that was killed: ends every order of any probe of the last two days, and sells exactly what
        their own executions still hold. True when there was nothing to do.

        Whose something is, is decided by our ids and by who took whose place, never by the account's position. A moved
        stop shows the fills that it took over beside its own; only single executions are counted (``own_fills``), and
        when the two do not fit, nothing is sold yet. Shares of others may lie in the same position: ours are sold only
        when all of it is explained, ours by our executions and the rest by theirs. No order of others is cancelled."""
        if symbol == bot_symbol:
            raise Refused("this is the bot's symbol")
        after, idle, last = (now() - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"), True, None
        for i in range(CLEAN_TRIES):
            try:
                listed = broker.orders(symbol, after)
                ours = broker.chain([o for o in listed if str(o.get("client_order_id", "")).startswith(PREFIX + "-")])
                rows = [x for o in ours for x in (o, *(o.get("legs") or []))]
                working = [x for x in rows if x["status"] not in FINAL]
                if working:                            # first the orders, so that what is held cannot change any more
                    idle = False
                    selling = [x for x in working if str(x.get("client_order_id", "")).startswith(PREFIX + "-clean-")]
                    for x in working:                  # but the sale of a clean-up, this one's or another's, is left to fill
                        if x not in selling:
                            broker.cancel(x["id"])
                    sleep(10 if selling and i > 3 else 1)
                    continue
                ex = broker.executions(symbol, after)
                done = {x["id"]: sum(n for _, n, _ in ex.get(x["id"], [])) for x in rows}
                for o in own_fills(ours, {k: abs(n) for k, n in done.items()}):
                    for x in (o, *(o.get("legs") or [])):
                        if abs(abs(done[x["id"]]) - _filled(x)) > EPS:
                            raise RuntimeError("executions do not add up yet")
                held = sum(done.values())
                if abs(held) < EPS:
                    return idle
                idle = False
                at = broker.position(symbol)
                at, theirs = _num(at["qty"], "position") if at else 0.0, sum(n for k, v in ex.items() if k not in done for _, n, _ in v)
                if abs(at - held - theirs) > EPS or at * held <= 0 or abs(at) < abs(held) - EPS:
                    # Once can be a record that is late. It is never sold on a guess.
                    last = Foreign(f"{symbol}: the position is not what the probe's executions left; nothing sold")
                    if i >= 5:
                        raise last
                else:
                    # The id follows from the orders that there are: two clean-ups at once sell it once, and one whose sale
                    # ended without a fill gets another id.
                    what = hashlib.sha256(json.dumps(sorted(done.items())).encode()).hexdigest()[:16]
                    broker.submit_market(symbol, abs(held), -1 if held > 0 else 1, f"{PREFIX}-clean-{what}")
                    sleep(1)
                    continue                           # only another look may end this
            except Foreign:
                raise
            except (RuntimeError, OSError) as err:     # refused, unreachable or unknown: read everything again
                last = err
            sleep(min(10, 2 ** i))
        raise RuntimeError(f"{symbol}: what the probe left could not be read or ended: {type(last).__name__}")

    def listed(self, parent: str, cid: str) -> dict:
        after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = self.b.orders(self.sym, after)
        return {"under_parent": any(x.get("client_order_id") == cid for o in rows if o["id"] == parent for x in o.get("legs") or []),
                "on_its_own": any(o.get("client_order_id") == cid for o in rows)}

    def run(self) -> dict:
        out = self.out = {"symbol": self.sym, "started": self.start.isoformat(), "answers": {}}       # kept by ``main`` even when this raises
        a = out["answers"]
        try:
            e, target, stop, px = self.enter()
            a["1_legs_after_fill"] = {"target": target["status"], "stop": stop["status"], "entry_filled_at": e["filled_at"], "stop_submitted_at": stop["submitted_at"]}
            cid, moved_at = f"{self.tag}-x-{self.n}", self.now()
            m = self.b.replace(target["id"], round(px * .99, 2), cid)
            seen = []
            for _ in range(80):                       # every quarter second: is the stop there until the fill?
                m, s = self.b.order(m["id"]), self.b.order(stop["id"])
                seen.append((m["status"], s["status"]))
                if m["status"] == "filled":
                    break
                self.sleep(.25)
            s = self.until(stop["id"], FINAL, 10)
            a["2_moved_target"] = {"status": m["status"], "seconds": (exposure.ts(m["filled_at"]) - moved_at).total_seconds() if m.get("filled_at") else None,
                                   "stop_after": s["status"], "stop_ended_at": s.get("canceled_at") or s.get("filled_at"), "exit_filled_at": m.get("filled_at"),
                                   "states_seen": sorted(set(seen)), "position_after": self.b.position(self.sym)}
            a["3_listing"] = {**self.listed(e["id"], cid), "client_id_kept": m.get("client_order_id") == cid}
            self.close()

            e, target, stop, px = self.enter()
            cid = f"{self.tag}-x-{self.n}"
            m = self.b.replace(target["id"], round(px * 1.1, 2), cid)
            self.sleep(3)
            a["5_resting_target"] = {"target": self.b.order(m["id"])["status"], "stop": self.b.order(stop["id"])["status"]}
            try:
                twice = self.b._once("PATCH", f"/v2/orders/{m['id']}", {"limit_price": f"{px * 1.11:.2f}", "client_order_id": cid})
                a["4_same_id_again"] = {"status": twice[0], "message": (twice[1] or {}).get("message")}
            except RuntimeError as err:
                a["4_same_id_again"] = {"error": str(err)[:160]}
            self.b.cancel(stop["id"])
            self.sleep(2)
            a["6_cancel_one_leg"] = {"stop": self.b.order(stop["id"])["status"], "target": self.b.order(m["id"])["status"]}
            self.close()

            e, target, stop, px = self.enter(NEAR)
            s = self.until(stop["id"], ("filled", "canceled", "rejected", "expired"), TOUCH_S)
            a["7_stop_touched"] = {"listed_before": stop["status"], "stop_price": stop.get("stop_price"), "stop": s["status"], "filled_at": s.get("filled_at"), "fill_price": s.get("filled_avg_price"),
                                   "target_after": self.until(target["id"], FINAL, 10)["status"], "position_after": self.b.position(self.sym)}
            self.close()

            real, took = self.b.http, []

            def deaf(method, url, headers, body=None):              # the order goes out, the answer does not come back
                got = real(method, url, headers, body)
                if method == "POST" and not took:
                    took.append(got[0])
                    raise TimeoutError("answer discarded by the experiment")
                return got
            self.b.http = deaf
            try:
                e, *_ = self.enter()
            finally:
                self.b.http = real
            after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            same = [o for o in self.b.orders(self.sym, after) if o.get("client_order_id") == e["client_order_id"]]
            a["8_lost_answer"] = {"broker_said": took, "found": e["status"], "orders_with_this_id": len(same), "position": _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")}
        finally:
            self.close()
            after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
            rows = [o for o in self.b.orders(self.sym, after) if str(o.get("client_order_id", "")).startswith(self.tag)]
            out["orders"] = [slim(o) for o in rows]
            ex = {k: [(t.replace(tzinfo=NY), q, p) for t, q, p in v] for k, v in self.b.executions(self.sym, after).items()}
            out["exposure"] = exposure.report(rows, self.tag, self.now(), (), ex)
        out["verdict"] = verdict(a)
        return out


def verdict(a: dict) -> dict:
    """What E2b needs. Anything unanswered counts as no."""
    g = a.get
    need = {
        "stop works after the entry": g("1_legs_after_fill", {}).get("stop") in ("new", "accepted", "held"),
        "moved target closes the position": g("2_moved_target", {}).get("status") == "filled" and g("2_moved_target", {}).get("position_after") is None,
        "stop stays until the exit fills": bool(g("2_moved_target", {}).get("states_seen"))
        and all(s in ("new", "accepted", "held") or m == "filled" for m, s in g("2_moved_target", {}).get("states_seen", [])),
        "stop ends by itself": g("2_moved_target", {}).get("stop_after") == "canceled",
        "our id can be found": g("3_listing", {}).get("client_id_kept") is True and (g("3_listing", {}).get("under_parent") or g("3_listing", {}).get("on_its_own")) is True,
        "a resting target leaves the stop": g("5_resting_target", {}).get("stop") in ("new", "accepted", "held"),
        "a held stop sells when touched": g("7_stop_touched", {}).get("stop") == "filled" and g("7_stop_touched", {}).get("target_after") == "canceled"
        and g("7_stop_touched", {}).get("position_after") is None,
        "a lost answer leaves one order": g("8_lost_answer", {}).get("orders_with_this_id") == 1 and g("8_lost_answer", {}).get("position") == 1,
        "same id is refused": 400 <= (g("4_same_id_again", {}).get("status") or 0) < 500,
    }
    return {"supported": all(need.values()), "checks": need}


def shown(out: dict) -> dict:
    """The part without orders, sizes and prices: what may stand in a public log."""
    answers = {q: {**{k: v for k, v in a.items() if k in SHOWN}, **({"flat_after": a["position_after"] is None} if "position_after" in a else {})} for q, a in out.get("answers", {}).items()}
    ex = out.get("exposure") or {}
    return {**{k: out[k] for k in ("symbol", "verdict", "failed") if k in out}, "day": str(out.get("started"))[:10], "answers": answers,
            "exposure": {k: ex[k] for k in ("status", "limit_s", "worst_no_stop_s") if k in ex}, "raw_hmac": public.seal({"record": json.loads(json.dumps(out, default=str))})}


def save(path: str, out: dict, view) -> dict:
    """Whole or not at all. On GitHub the public part only."""
    seen = view(out) if public.on_github() else out
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(seen, f, indent=1, default=str)
    os.replace(path + ".tmp", path)
    return seen


def guarded(probe, path: str, view, *args) -> dict | None:
    """Runs the experiment. Whatever happens, its record so far is on disk; None: it did not end properly. A
    cancelled job (SIGTERM) still cleans up, as far as the machine gives it time."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        return probe.run(*args)
    except Exception as e:
        probe.out["failed"] = type(e).__name__
        if not public.on_github():
            raise
        print(f"the experiment failed: {type(e).__name__}")       # the text may name sizes and prices
        return None
    finally:
        save(path, probe.out, view)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--send-paper-orders", action="store_true")
    ap.add_argument("--clean-up", action="store_true", help="no experiment: end the orders and close the shares that an earlier probe left behind")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not a.send_paper_orders:
        raise SystemExit("nothing sent: this experiment needs --send-paper-orders")
    from .paper import live_bars
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    with open(os.path.join(os.path.dirname(__file__), "paper.json"), encoding="utf-8") as f:
        bot = json.load(f)["symbol"]
    if a.clean_up:
        print("nothing was left" if Probe.clean_up(AlpacaPaper(key, secret), a.symbol, bot) else "something was left and is closed now")
        return 0
    p = Probe(AlpacaPaper(key, secret), a.symbol, bot)
    p.quote = lambda s: live_bars(s, p.now() - timedelta(minutes=20), p.now(), key, secret)[-1].close
    out = guarded(p, a.out, shown)
    if out is None:
        return 1
    print(json.dumps(shown(out) if public.on_github() else {k: out[k] for k in ("answers", "exposure", "verdict")}, indent=1, default=str))
    return 0 if out["verdict"]["supported"] else 1


if __name__ == "__main__":
    raise SystemExit(public.guard(main))
