"""Does Alpaca's paper broker do what ``exit_mode: stop`` relies on? A few shares, PAPER only, never
the bot's symbol, same refusals and same clean-up as ``race_probe.py``.

Rounds, in turn:
  "far"     the stop is moved 0.05% through the last price: accepted? how fast?
  "near"    it is moved one cent before the price;
  "twice"   moved through the price, and moved again as soon as it has filled in part: is that refused, and
            if not, is the successor for the rest or for the whole size? (For the whole it could sell too much.)
  "cancel"  the old exit, for comparison at the same minutes: cancel the stop, then sell.
Everything reported is worked out from the broker's own records: orders, the replaced ones asked for by
id, and single executions. ``no_stop_s`` is the acceptance criterion's number.

    python -m trading.stop_probe --symbol SPY --qty 6 --rounds 16 --send-paper-orders --out stop.json
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import timedelta

from . import exposure
from .bracket_probe import slim
from .paper import EPS, FINAL, AlpacaPaper, _filled, _http, _num
from .race_probe import MAX_USD, Race, result

KINDS = ("far", "twice", "near", "cancel")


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

    def history(self):
        rows, ex = super().history()
        return self.b.with_replaced(rows), ex

    def move(self, oid: str, price: float, cid: str) -> tuple[dict | None, str | None]:
        try:
            return self.b.replace(oid, round(price, 2), cid, "stop_price"), None
        except RuntimeError as e:
            return None, str(e)[:160]

    def round(self, how: str) -> dict:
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
            new, out["error"] = self.move(stop["id"], ref - .01 if how == "near" else ref * 1.0005, f"{self.tag}-x-{self.n}")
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
        out["old_filled"], out["successor_qty"] = _filled(old), _num(nxt.get("qty"), "qty")
        if out["old_filled"] + out["successor_qty"] > self.qty + EPS:
            out["TOO_LARGE"] = True
            self.b.cancel(nxt["id"])
        return nxt

    def run(self, rounds: int = 16) -> dict:
        out: dict = {"symbol": self.sym, "qty": self.qty, "started": self.start.isoformat(), "rounds": []}
        try:
            for i in range(rounds):
                out["rounds"].append(self.round(KINDS[i % len(KINDS)]))
                self.sleep(2)
        finally:
            self.close()
            self.sleep(3)
            rows, ex = self.history()
            out["orders"], out["executions"] = [slim(o) for o in rows], {k: [(t.isoformat(), q, p) for t, q, p in v] for k, v in ex.items()}
            rep = exposure.report(rows, self.tag, self.now() + timedelta(seconds=1), (), ex)
            out["exposure"] = rep
            for r, x in zip([r for r in out["rounds"] if "refused" not in r], rep["positions"]):
                r["no_stop_s"], r["flipped"] = x["no_stop_s"], x["flipped"]
            out["result"] = result(rows, ex)
            out["result"]["position_left"] = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--qty", type=int, default=6)
    ap.add_argument("--rounds", type=int, default=16)
    ap.add_argument("--send-paper-orders", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not a.send_paper_orders:
        raise SystemExit("nothing sent: this experiment needs --send-paper-orders")
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    with open(os.path.join(os.path.dirname(__file__), "paper.json"), encoding="utf-8") as f:
        bot = json.load(f)["symbol"]
    p = StopProbe(AlpacaPaper(key, secret), a.symbol, bot, qty=a.qty)
    head = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    def last(s):
        status, d = _http("GET", f"https://data.alpaca.markets/v2/stocks/{s}/trades/latest?feed=iex", head)
        if status != 200:
            raise RuntimeError(f"latest trade -> {status}")
        return _num(d["trade"]["p"], "last price")
    p.quote = last
    out = p.run(a.rounds)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=str)
    print(json.dumps({"rounds": out["rounds"], "result": out["result"]}, indent=1, default=str))
    r = out["result"]
    return 0 if r["never_reversed"] and abs(r["net"]) < EPS and not r["position_left"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
