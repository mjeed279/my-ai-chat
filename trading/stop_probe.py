"""Does Alpaca's paper broker do what ``exit_mode: stop`` relies on? A few shares, PAPER only, never
the bot's symbol, same refusals and same clean-up as ``race_probe.py``.

Rounds, in turn:
  "far"     the stop is moved 0.05% through the last price: accepted? how fast?
  "near"    it is moved one cent before the price;
  "twice"   (two rounds of three, because it needs an order that fills in parts) moved through the price, and moved again as soon as it has filled in part: is that refused, and
            if not, is the successor for the rest or for the whole size? (For the whole it could sell too much.)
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
from .bracket_probe import Refused, slim
from .paper import EPS, FINAL, AlpacaPaper, _filled, _num, _order_http, iex_quote, own_fills, MAX_QUOTE_AGE_S, MAX_SPREAD
from .race_probe import MAX_USD, Race, result

KINDS = ("twice", "twice", "far", "twice", "twice", "near", "twice", "twice", "cancel")


PER_MIN, REST_AT = 100, 30                          # of 200 a minute for the account. Simulated for runner and closer: 66 in a quiet minute, 83 at a part-filled entry, 119 while an exit hangs


NOT_SHOWN = 3                                       # exit code: the run was clean, but what it was to show did not happen or did not finish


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

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sent: list = []                                  # when each request was sent
        self.peak = 0
        http = self.b.http

        def counted(*x):
            t = self.now()
            self.sent = [u for u in self.sent if (t - u).total_seconds() < 60] + [t]
            self.peak = max(self.peak, len(self.sent))
            return http(*x)
        self.b.http = counted
        if self.foreign():                                    # also the old ones that no day's history shows
            raise Refused(f"open orders in {self.sym}")

    def foreign(self) -> list:
        return [o["id"] for o in self.b.open_orders(self.sym) if not self.is_ours(o)]

    def is_ours(self, o: dict) -> bool:
        """By our id, or as the leg or the successor of an order of ours."""
        return str(o.get("client_order_id", "")).startswith(self.tag) or o["id"] in getattr(self, "known", ())

    def own(self) -> tuple[float, list[dict], dict]:
        """(shares that our own executions left, our orders, executions)."""
        rows, ex = Race.history(self)
        chain = self.b.chain(rows)
        self.known = {x["id"] for o in chain for x in (o, *(o.get("legs") or []))}
        return sum(q for i in self.known for _, q, _ in ex.get(i, [])), chain, ex

    def alone(self, flat: bool = False) -> None:
        """Nobody else in this symbol, now: no order of others since the start, none however old that still works, and
        the position is exactly what our own executions left. Asked before, during and after every round."""
        after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if len(self.sent) > PER_MIN:
            raise Halt("too many requests in a minute: the bot needs them")
        why = None
        for wait in (0, .5, 1, 2):                            # executions are listed a moment late
            self.sleep(wait)
            left, chain, _ = self.own()
            others = [o["id"] for o in self.b.orders(self.sym, after) if not self.is_ours(o)] + self.foreign()
            held = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
            busy = [x["id"] for o in chain for x in (o, *(o.get("legs") or [])) if x["status"] not in FINAL] if flat else []
            why = f"{len(others)} orders of others" if others else f"{held:g} held, {left:g} by our own executions" if abs(held - left) > EPS or flat and abs(held) > EPS else f"{len(busy)} orders still work" if busy else None
            if why is None:
                return
            if others:
                break
        raise Halt(f"not alone in {self.sym}: {why}")

    def rest(self) -> None:
        """Between two rounds: so long that runner and closer always find room in the minute."""
        while len([u for u in self.sent if (self.now() - u).total_seconds() < 60]) > REST_AT:
            self.sleep(2)

    def close(self) -> None:
        """Whatever happened: no order of ours works and none of our shares is left. Never more than our own executions
        left, and nothing at all of anybody else, even when they trade the symbol at the same moment."""
        last = None
        for _ in range(6):
            try:
                left, chain, _ = self.own()
                for o in chain:
                    for x in (o, *(o.get("legs") or [])):
                        if x["status"] not in FINAL:
                            self.b.cancel(x["id"])
                self.sleep(1)
                left, chain, _ = self.own()
                if any(x["status"] not in FINAL for o in chain for x in (o, *(o.get("legs") or []))):
                    continue
                held = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
                if abs(left - held) > EPS:                    # executions can be listed late or not at all: our orders' own counts
                    left = self.by_orders(chain)
                if abs(left) < EPS and (abs(held) < EPS or self.foreign_shares()):
                    return
                n = min(abs(left), abs(held)) if left * held > 0 else 0.0
                if n < EPS or n > self.limit_shares + EPS:
                    last = f"{held:g} held, {left:g} ours"      # late records, or somebody else's shares: not sold
                    continue
                self.closes += 1
                o = self.b.submit_market(self.sym, n, -1 if left > 0 else 1, f"{self.tag}-x-close{self.closes}")
                self.until(o["id"], FINAL)
            except RuntimeError as err:                       # refused or unknown: read everything again
                last = err
        raise RuntimeError(f"{self.sym}: could not close the probe's position: {last}")

    @staticmethod
    def by_orders(chain: list[dict]) -> float:
        """The shares left, from our orders' own counts. A moved stop shows the fills that it took over: once is enough."""
        rows = {x["id"]: x for o in chain for x in (o, *(o.get("legs") or []))}
        n = lambda x: _filled(x) - (_filled(rows[x["replaces"]]) if x.get("replaces") in rows and _filled(x) >= _filled(rows[x["replaces"]]) else 0.0)  # noqa: E731
        return sum((1 if x["side"] == "buy" else -1) * n(x) for x in rows.values())

    def foreign_shares(self) -> bool:
        """We hold nothing and the account does: once more after a moment, then it is theirs and stays."""
        self.sleep(2)
        left, chain, _ = self.own()
        return abs(left) < EPS and abs(self.by_orders(chain)) < EPS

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
        self.rest()
        self.alone(flat=True)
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
        self.alone()
        ref, t0 = self.price(), self.now()
        if how == "cancel":
            self.b.cancel(stop["id"])
            out["stop"] = self.until(stop["id"], FINAL, 10)["status"]
        else:
            sent = self.now()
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
                self.alone(flat=True)
                out["rounds"][-1]["complete"] = "refused" not in out["rounds"][-1]
                self.sleep(2)
        except (KeyboardInterrupt, SystemExit):              # the job is being ended: sell first
            self.close()
            raise
        except Exception as e:                                # whatever it was: the shares are sold and the evidence is written
            out["halted"] = f"{type(e).__name__}: {e}"[:300]
        try:                                                  # the evidence is written whatever happens
            self.close()
        except Exception as e:
            out["halted"] = f"{out.get('halted') or ''} | not closed: {e}"[:400]
        self.sleep(3)
        try:
            rows, ex = self.history()
            out["raw_orders"] = self.raw
            out["rounds_asked"], out["rounds_complete"] = rounds, sum(bool(r.get("complete")) for r in out["rounds"])
            out["orders"], out["executions"] = [slim(o) for o in rows], {k: [(t.isoformat(), q, p) for t, q, p in v] for k, v in ex.items()}
            out["race"] = race(self.raw, ex)
            for r in out["rounds"]:
                r["parts"] = max((len(ex.get(x["id"], [])) for o in rows for x in (o, *(o.get("legs") or [])) if str(x.get("client_order_id", "")).endswith((f"-x-{r.get('round')}", f"-y-{r.get('round')}"))), default=0)
            out["windows"] = windows(out["rounds"])
            out["exposure"] = rep = exposure.report(rows, self.tag, self.now() + timedelta(seconds=1), (), ex)
            out["requests_in_the_busiest_minute"] = self.peak
            out["result"] = result(rows, ex)
            out["result"]["position_left"] = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
            attribute(out["rounds"], rep["positions"], rows, ex, self.tag)
        except Exception as e:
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


def attribute(rounds: list[dict], positions: list[dict], rows: list[dict], ex: dict, tag: str) -> None:
    """Gives each round the time without a stop of ITS position: the one that began with the first execution of its own
    entry. A round without one, or with two, gets none and says so; a position of no round is an error."""
    first = {}
    for o in rows:
        cid = str(o.get("client_order_id", ""))
        if cid.startswith(f"{tag}-e-") and ex.get(o["id"]):
            first[int(cid.rsplit("-", 1)[1])] = min(t for t, *_ in ex[o["id"]])
    used = set()
    for r in rounds:
        at = first.get(r.get("round"))
        hit = [i for i, x in enumerate(positions) if at is not None and abs((exposure.ts(x["start"]) - at).total_seconds()) < 0.001]
        if len(hit) != 1 or hit[0] in used:
            r["exposure"] = "no position of its own" if not hit else "not clear which position"
            continue
        used.add(hit[0])
        r.update({k: positions[hit[0]][k] for k in ("start", "no_stop_s", "entry_no_stop_s", "exit_no_stop_s", "other_no_stop_s", "flipped", "working_s", "triggered_s", "unknown_s", "without_s")})
    if len(used) != len(positions):
        raise RuntimeError(f"{len(positions) - len(used)} positions belong to no round")


def race(rows: list[dict], ex: dict) -> dict:
    """Every stop that was replaced after it had filled in part, judged by single executions alone. ``rows`` as the
    broker sent them: there the new order shows the whole size and the fills it took over, so sizes and fills
    of the two must not be added up. What the old one left is its size less its own executions. The new one
    may execute that and no more; only one that ran to its end shows that it does."""
    all_ = {x["id"]: x for o in rows for x in (o, *(o.get("legs") or []))}
    did = lambda i: sum(abs(q) for _, q, _ in ex.get(i, []))  # noqa: E731
    seen = []
    for x in all_.values():
        old = all_.get(x.get("replaces"))
        if old and did(old["id"]) > EPS:
            left = _num(old["qty"], "qty") - _filled(old)     # an old one may itself have taken fills over
            seen.append({"old": old["id"], "new": x["id"], "old_executed": did(old["id"]), "left_for_the_new": left, "new_executed": did(x["id"]), "new_status": x["status"],
                         "shown_qty": _num(x["qty"], "qty"), "shown_filled": _filled(x)})
    bad = [s for s in seen if s["new_executed"] > s["left_for_the_new"] + EPS]
    done = [s for s in seen if s["new_status"] == "filled" and abs(s["new_executed"] - s["left_for_the_new"]) < EPS]
    return {"replaced": sum(bool(x.get("replaces")) for x in all_.values()), "after_a_partial_fill": seen, "verdict": "failed" if bad else "seen_correct" if done else "seen_not_finished" if seen else "untested"}


def run_ok(out: dict) -> bool:
    """Did the experiment itself go as it should? It says nothing about what it was to show."""
    r = out.get("result")
    return bool(r and not out.get("halted") and out["rounds_complete"] == out["rounds_asked"] and out["race"]["verdict"] != "failed" and r["never_reversed"] and abs(r["net"]) < EPS and not r["position_left"])


def exit_code(out: dict) -> int:
    """0: clean, and the race was seen to end well. 3: clean, but it did not happen or did not finish. 1: not clean."""
    return 1 if not run_ok(out) else 0 if out["race"]["verdict"] == "seen_correct" else NOT_SHOWN


def quietly(body) -> int:
    """For a public log: whatever is raised, only its kind is printed. A traceback can carry an answer of the broker."""
    try:
        return body()
    except SystemExit:
        raise
    except BaseException as e:                                # noqa: BLE001
        print(json.dumps({"failed": type(e).__name__}))
        return 1


def brief(out: dict) -> dict:
    """What a public log may show: counts, seconds and verdicts. No order, no price, no sentence of the broker."""
    r = out.get("result") or {}
    return {"rounds_asked": out.get("rounds_asked"), "rounds_complete": out.get("rounds_complete"), "halted": bool(out.get("halted")), "run_ok": run_ok(out), "busiest_minute": out.get("requests_in_the_busiest_minute"), "verdict": (out.get("race") or {}).get("verdict"),
            "mid_fill_moves": len((out.get("race") or {}).get("after_a_partial_fill") or []), "never_reversed": r.get("never_reversed"), "flat": r.get("position_left") == 0,
            "rounds": [{"round": x.get("round"), "how": x.get("how"), "complete": bool(x.get("complete")), "no_stop_s": x.get("no_stop_s")} for x in out.get("rounds", [])],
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
    return exit_code(out)


if __name__ == "__main__":
    raise SystemExit(quietly(main))
