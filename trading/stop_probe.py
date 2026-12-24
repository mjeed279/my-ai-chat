"""Does Alpaca's paper broker do what ``exit_mode: stop`` relies on? A few shares, PAPER only, never
the bot's symbol, same refusals and same clean-up as ``race_probe.py``.

Rounds, in turn:
  "far"     the stop is moved 0.05% through the last price: accepted? how fast?
  "near"    it is moved one cent before the price;
  "twice"   (two rounds of three, because it needs an order that fills in parts) moved through the price, and moved again as soon as it has filled in part: is that refused, and
            if not, is the successor for the rest or for the whole size? (For the whole it could sell too much.)
  "lost"    the answer to the move is thrown away: how soon is the new stop found by its id? Then the same request is
            sent again, and one with another id: both must be refused, there may be only one successor. (Not run yet.)
  "cancel"  the old exit, for comparison at the same minutes: cancel the stop, then sell.
What did not happen is reported as ``untested``, never as passed. It ends at once when the position turns,
when an order could sell more than is held, or when the account cannot be read or does not add up.
Everything reported is worked out from the broker's own records: orders, the replaced ones asked for by
id, and single executions. ``no_stop_s`` is the acceptance criterion's number.

    python -m trading.stop_probe --symbol SPY --qty 6 --rounds 16 --send-paper-orders --out stop.json
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

from . import exposure
from .bracket_probe import slim
from .paper import EPS, FINAL, AlpacaPaper, _filled, _num, _order_http, iex_quote, own_fills, MAX_QUOTE_AGE_S, MAX_SPREAD
from .race_probe import MAX_USD, Race, result

KINDS = ("twice", "twice", "far", "twice", "twice", "near", "twice", "twice", "cancel")


LOOKUPS, MAX_LOST = 8, 6                            # for a lost answer: this many looks, and this many rounds


class Halt(RuntimeError):
    """Nothing more is sent, except what closes the probe's own shares."""


class StopProbe(Race):
    STEP = 0.8                                        # the bot shares the account's 200 requests a minute

    def until(self, oid: str, states, seconds: float = 20, step: float | None = None) -> dict:
        waited, step = 0.0, step or self.STEP
        while True:
            o = self.b.order(oid)
            if o["status"] in states or waited >= seconds:
                return o
            self.sleep(step)
            waited += step

    quoted_at = None                                  # the exchange's own time of the last quote
    quote2 = None                                     # symbol -> (bid, ask, time): the source the runner's exit uses

    def price(self) -> float:
        """The ask of a quote at most ``MAX_QUOTE_AGE_S`` old, by the same rule as the runner's exit."""
        t0 = self.now()
        while True:
            self.read = [self.now(), None]
            try:
                bid, ask, at = self.quote2(self.sym)
                self.read[1] = self.now()
                age = (self.read[1] - at).total_seconds()
                if 0 < bid <= ask <= bid * (1 + MAX_SPREAD) and -1 <= age <= MAX_QUOTE_AGE_S:
                    self.quoted_at, self.quote_age = at.isoformat(), round(age, 3)
                    return ask
            except (RuntimeError, OSError, ValueError, TypeError, KeyError):
                pass
            if (self.now() - t0).total_seconds() > 10:
                raise Halt("no fresh quote")
            self.sleep(.5)

    def alone(self) -> None:
        """Nobody else in this symbol: no position, no working order, and no order at all that is not ours since the start."""
        after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = self.b.orders(self.sym, after)
        others = [o["id"] for o in rows if not str(o.get("client_order_id", "")).startswith(self.tag)]
        busy = [x["id"] for o in rows for x in (o, *(o.get("legs") or [])) if x["status"] not in FINAL]
        if others or busy or self.b.position(self.sym):
            raise Halt(f"not alone in {self.sym}: {len(others)} orders of others, {len(busy)} working, or a position")

    def window(self, ref: float, sent, old: str, stop: float) -> dict:
        """From the moment the price was asked for until the old stop was seen replaced: all of it, not
        only the request that moves it. Raw times, so that real trades can be laid over them."""
        done, o = self.now(), None
        try:
            o = self.until(old, FINAL, 10, .25)
        except RuntimeError:
            pass
        end = self.now()
        t = lambda x: x.isoformat() if x else None  # noqa: E731
        return {"price": ref, "price_quoted_at": self.quoted_at, "price_age_s": self.quote_age, "read_sent": t(self.read[0]), "read_done": t(self.read[1]), "move_sent": t(sent), "move_done": t(done), "confirmed": t(end),
                "broker_replaced_at": (o or {}).get("replaced_at"), "old_status": (o or {}).get("status"), "old_filled": (o or {}).get("filled_qty"), "old_stop": stop,
                "move_s": round((done - sent).total_seconds(), 3), "whole_s": round((end - self.read[0]).total_seconds(), 3)}

    def history(self):
        rows, ex = super().history()
        self.raw = self.b.chain(rows)                         # as the broker sent them, the replaced ones too
        return own_fills(self.raw, {i: sum(abs(q) for _, q, _ in v) for i, v in ex.items()}), ex

    def move(self, oid: str, price: float, cid: str) -> tuple[dict | None, str | None]:
        try:
            return self.b.replace(oid, round(price, 2), cid, "stop_price"), None
        except RuntimeError as e:
            return None, str(e)[:160]

    def round(self, how: str) -> dict:
        self.alone()
        self.n += 1
        out: dict = {"round": self.n, "how": how}
        ref = self.price()
        if ref * self.qty > MAX_USD:
            raise RuntimeError(f"{self.qty} x {ref} is more than {MAX_USD:g} USD")
        try:
            o = self.b.submit_entry(self.sym, self.qty, 1, round(ref * .995, 2), f"{self.tag}-e-{self.n}")
        except RuntimeError as e:
            return {**out, "refused": str(e)[:160]}
        o = self.until(o["id"], FINAL)
        self.sleep(self.rng.uniform(1, 3))
        stop = next(x for x in self.b.order(o["id"]).get("legs") or [] if x["type"] == "stop")
        ref, t0 = self.price(), self.now()
        if how == "cancel":
            self.b.cancel(stop["id"])
            out["stop"] = self.until(stop["id"], FINAL, 10)["status"]
        else:
            sent = self.now()
            if how == "lost":
                new = self.lose(stop["id"], ref * 1.0005, out)
            else:
                new, out["error"] = self.move(stop["id"], ref - .01 if how == "near" else ref * 1.0005, f"{self.tag}-x-{self.n}")
            out["window"] = self.window(ref, sent, stop["id"], _num(stop["stop_price"], "stop price"))
            if new is not None:
                out["asked"], out["price"] = _num(new.get("stop_price"), "stop price"), ref
                if how == "twice":
                    new = self.again(new, ref, out)
                last = self.until(new["id"], FINAL, 45)
                out["status"], out["filled"] = last["status"], _filled(last)
        self.close()                                          # sells only what the broker says is left
        out["seconds"] = round((self.now() - t0).total_seconds(), 2)
        return out

    def lose(self, old: str, price: float, out: dict) -> dict:
        cid, t0 = f"{self.tag}-x-{self.n}", self.now()
        body = {"stop_price": f"{price:.2f}", "client_order_id": cid}
        try:
            self.b._once("PATCH", f"/v2/orders/{old}", body)  # what it says is not looked at
        except RuntimeError as e:                             # really lost: the same case, only true
            out["really_lost"] = str(e)[:160]
        found, looks = None, 0
        while found is None and looks < LOOKUPS and (self.now() - t0).total_seconds() < 10:
            if looks:
                self.sleep(min(2.0, .25 * 2 ** (looks - 1)))
            looks += 1
            try:
                found = self.b.by_client_id(cid)
            except RuntimeError as e:
                out["lookup_error"] = str(e)[:160]
        out["lookups"] = looks
        out["found_after_s"] = round((self.now() - t0).total_seconds(), 3)
        if found is None:
            raise Halt("the new stop cannot be found by its id")
        out["asked_again"] = []
        for other in (cid, f"{self.tag}-z-{self.n}"):
            status, data = self.b._once("PATCH", f"/v2/orders/{old}", {**body, "client_order_id": other})
            got = data.get("id") if isinstance(data, dict) and status in (200, 201) else None
            # A yes can be the answer about the order we have already (harmless), or a new order (never allowed).
            kind = "refused" if got is None else "same order shown again" if got == found["id"] and data.get("client_order_id") == cid else "NEW ORDER"
            out["asked_again"].append({"same_id": other == cid, "status": status, "message": data.get("message") if isinstance(data, dict) else None, "meaning": kind})
            if kind == "NEW ORDER":
                self.b.cancel(got)
                raise Halt("a stop that was replaced already was replaced once more")
        # The broker's own records decide, not the answers: who names whom, and is there an order under the other id?
        if self.b.by_client_id(f"{self.tag}-z-{self.n}") is not None:
            raise Halt("the second request left an order behind")
        rows, _ = self.history()
        all_ = {x["id"]: x for o in self.raw for x in (o, *(o.get("legs") or []))}
        out["successors"] = sum(x.get("replaces") == old for x in all_.values())
        if out["successors"] != 1 or all_.get(old, {}).get("replaced_by") != found["id"] or found.get("replaces") != old:
            raise Halt(f"{out['successors']} successors of one stop, which names {all_.get(old, {}).get('replaced_by')}")
        return found

    def again(self, new: dict, ref: float, out: dict) -> dict:
        """Moves it once more in the middle of its fill, if there is a middle."""
        cur = self.until(new["id"], ("partially_filled", *FINAL), 8, .25)
        out["at_second_move"] = {"status": cur["status"], "filled": _filled(cur)}
        if cur["status"] != "partially_filled":
            return cur
        nxt, out["second_error"] = self.move(new["id"], ref * 1.001, f"{self.tag}-y-{self.n}")
        old = self.b.order(new["id"])
        if nxt is None:
            return old
        out["answer"], shown = nxt, self.b.order(nxt["id"])   # the first answer and the next look, as they came
        out["shown"] = shown
        out["old_filled"], out["successor_qty"], out["successor_filled"] = _filled(old), _num(shown.get("qty"), "qty"), _filled(shown)
        self.match(new["id"], nxt["id"], out)
        return nxt

    def match(self, old: str, new: str, out: dict) -> None:
        """What the successor can still sell, as its numbers say it (size less fills: Alpaca shows it with the fills
        so far of the one before it), against two things that do not depend on them: the single executions and
        the position. All three must agree while it works; too much, or no agreement in 8 seconds, ends it all."""
        looks = out["matching"] = []
        t0 = self.now()
        while True:
            x = self.b.order(new)
            rows, ex = super().history()
            p = self.b.position(self.sym)
            again = self.b.order(new)
            sold = {i: sum(abs(q) for _, q, _ in ex.get(i, [])) for i in (old, new)}
            held, can = _num((p or {"qty": 0})["qty"], "position"), _num(x.get("qty"), "qty") - _filled(x)
            still = self.qty - sold[old] - sold[new]
            look = {"at": self.now().isoformat(), "status": x["status"], "can_still_sell": can, "sold_by_old": sold[old], "sold_by_new": sold[new], "held": held,
                    "steady": (x["status"], x.get("filled_qty")) == (again["status"], again.get("filled_qty"))}
            looks.append(look)
            if still < -EPS or held < -EPS:
                self.b.cancel(new)
                raise Halt(f"sold too much: {look}")
            if look["steady"] and abs(still - held) < EPS and (x["status"] in FINAL or abs(can - held) < EPS):
                out["matched"] = True
                return
            if (self.now() - t0).total_seconds() > 8:
                self.b.cancel(new)
                if look["steady"] and can > held + EPS and abs(still - held) < EPS:
                    out["TOO_LARGE"] = True
                raise Halt(f"size, executions and position do not agree: {look}")
            self.sleep(.5)

    def verify(self) -> None:
        """After every round: flat, never turned, nothing working, and every share accounted for."""
        for wait in (0, 1, 2, 4):                             # executions may be listed a moment after the order
            self.sleep(wait)
            try:
                rows, ex = self.history()
                res, why = result(rows, ex), None
                break
            except RuntimeError as e:
                why = str(e)[:160]
        if why:
            raise Halt(f"the account cannot be verified: {why}")
        held = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
        busy = [x["id"] for o in rows for x in (o, *(o.get("legs") or [])) if x["status"] not in FINAL and x["status"] != "replaced"]
        if not res["never_reversed"] or abs(res["net"]) > EPS or abs(held) > EPS or busy:
            raise Halt(f"lowest position {res['lowest_position']:g}, net {res['net']:g}, held {held:g}, still working {len(busy)}")

    def run(self, rounds: int = 16, kinds=KINDS) -> dict:
        out: dict = {"symbol": self.sym, "qty": self.qty, "started": self.start.isoformat(), "rounds": []}
        try:
            for i in range(rounds):
                out["rounds"].append({"how": kinds[i % len(kinds)]})
                out["rounds"][-1] = self.round(kinds[i % len(kinds)])
                self.verify()
                out["rounds"][-1]["complete"] = "refused" not in out["rounds"][-1]
                self.sleep(2)
        except (RuntimeError, KeyError, StopIteration) as e:
            out["halted"] = f"{type(e).__name__}: {e}"[:300]
        try:                                                  # the evidence is written whatever happens
            self.close()
        except RuntimeError as e:
            out["halted"] = f"{out.get('halted') or ''} | not closed: {e}"[:400]
        self.sleep(3)
        try:
            rows, ex = self.history()
            out["raw_orders"] = self.raw
            out["rounds_asked"], out["rounds_complete"] = rounds, sum(bool(r.get("complete")) for r in out["rounds"])
            out["orders"], out["executions"] = [slim(o) for o in rows], {k: [(t.isoformat(), q, p) for t, q, p in v] for k, v in ex.items()}
            out["race"] = race(rows, ex)
            for r in out["rounds"]:
                r["parts"] = max((len(ex.get(x["id"], [])) for o in rows for x in (o, *(o.get("legs") or [])) if str(x.get("client_order_id", "")).endswith((f"-x-{r.get('round')}", f"-y-{r.get('round')}"))), default=0)
            out["windows"] = windows(out["rounds"])
            out["exposure"] = rep = exposure.report(rows, self.tag, self.now() + timedelta(seconds=1), (), ex)
            for r, x in zip([r for r in out["rounds"] if "round" in r and "refused" not in r], rep["positions"]):
                r.update({k: x[k] for k in ("no_stop_s", "flipped", "working_s", "triggered_s", "unknown_s", "without_s")})
            out["result"] = result(rows, ex)
            out["result"]["position_left"] = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
        except (RuntimeError, KeyError) as e:
            out["halted"] = f"{out.get('halted') or ''} | records: {e}"[:400]
        return out


def logged(http, log: list, now):
    """Every request with its times; the whole answer of those that change something."""
    def send(method, url, headers, body=None):
        row = {"sent": now().isoformat(), "method": method, "path": url.split("/v2/", 1)[-1], "body": body}
        log.append(row)
        try:
            status, data = http(method, url, headers, body)
        except Exception as e:
            row.update(done=now().isoformat(), error=f"{type(e).__name__}: {e}"[:160])
            raise
        row.update(done=now().isoformat(), status=status, **({"answer": data} if method != "GET" else {}))
        return status, data
    return send


def windows(rounds: list[dict]) -> dict:
    """Times of the moves. With so few of them p99 is the largest: read it as that."""
    out = {}
    for name, pick in (("all", lambda r: True), ("filled_in_parts", lambda r: r.get("parts", 0) > 1), ("filled_at_once", lambda r: r.get("parts") == 1), ("move_failed_or_unknown", lambda r: r.get("error"))):
        for k in ("move_s", "whole_s"):
            x = sorted(r["window"][k] for r in rounds if r.get("window") and pick(r))
            out[f"{name}_{k}"] = {"n": len(x), **({f"p{q}": x[min(len(x) - 1, int(q / 100 * len(x)))] for q in (50, 95, 99)} | {"max": x[-1]} if x else {})}
    return out


def race(rows: list[dict], ex: dict) -> dict:
    """Every stop that was replaced after it had filled in part, and the size of the one that followed."""
    all_ = {x["id"]: x for o in rows for x in (o, *(o.get("legs") or []))}
    seen = []
    for x in all_.values():
        old = all_.get(x.get("replaces"))
        if old and _filled(old) > EPS:
            seen.append({"old": old["id"], "new": x["id"], "size": _num(old["qty"], "qty"), "old_filled": _filled(old), "new_qty": _num(x["qty"], "qty"), "new_filled": _filled(x), "new_status": x["status"],
                         "sold": sum(abs(q) for i in (old["id"], x["id"]) for _, q, _ in ex.get(i, []))})
    bad = [s for s in seen if s["old_filled"] + s["new_qty"] > s["size"] + EPS or s["sold"] > s["size"] + EPS]
    done = [s for s in seen if s["new_status"] == "filled"]           # only one that ran to its end shows how much it sells
    return {"replaced": sum(bool(x.get("replaces")) for x in all_.values()), "after_a_partial_fill": seen, "verdict": "failed" if bad else "seen_correct" if done else "seen_not_finished" if seen else "untested"}


def brief(out: dict) -> dict:
    """What a public log may show: counts, seconds and verdicts. No order, no price, no sentence of the broker."""
    r = out.get("result") or {}
    return {"rounds_asked": out.get("rounds_asked"), "rounds_complete": out.get("rounds_complete"), "halted": bool(out.get("halted")), "verdict": (out.get("race") or {}).get("verdict"),
            "mid_fill_moves": len((out.get("race") or {}).get("after_a_partial_fill") or []), "never_reversed": r.get("never_reversed"), "flat": r.get("position_left") == 0,
            "rounds": [{"round": x.get("round"), "how": x.get("how"), "complete": bool(x.get("complete")), "no_stop_s": x.get("no_stop_s"), "found_after_s": x.get("found_after_s"), "lookups": x.get("lookups"),
                        "successors": x.get("successors"), "asked_again": [a["meaning"] for a in x.get("asked_again", [])]} for x in out.get("rounds", [])],
            "windows": out.get("windows")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--qty", type=int, default=6)
    ap.add_argument("--rounds", type=int, default=16)
    ap.add_argument("--kinds", default=",".join(KINDS))
    ap.add_argument("--send-paper-orders", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not a.send_paper_orders:
        raise SystemExit("nothing sent: this experiment needs --send-paper-orders")
    if "lost" in a.kinds and a.rounds > MAX_LOST:
        raise SystemExit(f"a lost answer: at most {MAX_LOST} rounds")
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    with open(os.path.join(os.path.dirname(__file__), "paper.json"), encoding="utf-8") as f:
        bot = json.load(f)["symbol"]
    requests: list = []
    clock = lambda: datetime.now(timezone.utc)  # noqa: E731
    p = StopProbe(AlpacaPaper(key, secret, http=logged(_order_http, requests, clock)), a.symbol, bot, qty=a.qty)

    p.quote2 = lambda s: iex_quote(s, key, secret)
    out = p.run(a.rounds, a.kinds.split(","))
    out["requests"] = requests
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=str)
    print(json.dumps(brief(out), indent=1, default=str))
    r = out.get("result")
    return 0 if r and not out.get("halted") and out["rounds_complete"] == out["rounds_asked"] and out["race"]["verdict"] != "failed" and r["never_reversed"] and abs(r["net"]) < EPS and not r["position_left"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
