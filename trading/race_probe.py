"""E2a, second part (asked for by the reviewer): partial fills, and the stop hit while the target moves.

A few shares of a symbol the bot does not trade, on Alpaca PAPER only, same refusals, same clean-up
(``bracket_probe --clean-up`` works for both) and same public part as ``bracket_probe.py``. Every round enters with a bracket whose stop sits a few cents
below the price, waits a random moment, and then
  "move"    moves the target through the market (the normal exit of ``exit_mode: replace``), or
  "cancel"  cancels the bracket and sells what is left (the emergency path, ``unsafe_exit``).
Whether the stop is hit at that very moment, or an order fills in parts, is up to the market: what
did not happen is reported as not shown. The questions for every round: were exactly the bought
shares sold, was the position ever reversed, and is nothing left?

    python -m trading.race_probe --symbol SPY --qty 5 --rounds 12 --send-paper-orders --out race.json
"""

from __future__ import annotations

import argparse
import json
import os
import random
from datetime import timedelta

from . import exposure, public
from .alpaca_data import NY
from .bracket_probe import Probe, guarded, slim
from .paper import EPS, FINAL, AlpacaPaper, _http, _num

MAX_USD = 5000.0


class Race(Probe):
    def __init__(self, *a, qty: int, gap: float = 0.05, rng=None, **kw):
        super().__init__(*a, **kw)
        self.qty, self.gap, self.rng = qty, gap, rng or random.Random()

    limit_shares = property(lambda self: self.qty)

    def history(self) -> tuple[list[dict], dict]:
        after = (self.start - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [o for o in self.b.orders(self.sym, after) if str(o.get("client_order_id", "")).startswith(self.tag)]
        ex = {k: [(t.replace(tzinfo=NY), q, p) for t, q, p in v] for k, v in self.b.executions(self.sym, after).items()}
        return rows, ex

    def round(self, how: str) -> dict:
        self.n += 1
        out: dict = {"round": self.n, "how": how}
        ref = self.price()
        if ref * self.qty > MAX_USD:
            raise RuntimeError(f"{self.qty} x {ref} is more than {MAX_USD:g} USD")
        cid = f"{self.tag}-e-{self.n}"
        try:
            o = self.b.submit_entry(self.sym, self.qty, 1, round(ref - self.gap, 2), cid, round(ref * 1.2, 2))
        except RuntimeError as e:
            return {**out, "refused": str(e)[:160]}
        o = self.until(o["id"], FINAL)
        out["wait"] = round(self.rng.uniform(0, 3), 2)
        self.sleep(out["wait"])
        legs = {x["type"]: x for x in self.b.order(o["id"]).get("legs") or []}
        out["stop_when_acting"] = legs["stop"]["status"]
        if how == "move":
            try:
                m = self.b.replace(legs["limit"]["id"], round(max(ref * .995, _num(legs["stop"]["stop_price"], "stop price") + .01), 2), f"{self.tag}-x-{self.n}")
                out["moved"] = self.until(m["id"], FINAL, 10)["status"]
            except RuntimeError as e:
                out["move_refused"] = str(e)[:160]            # the stop was faster
        else:
            for x in legs.values():
                self.b.cancel(x["id"])
            out["settled"] = [self.until(x["id"], FINAL, 10)["status"] for x in legs.values()]
        out["stop"] = self.until(legs["stop"]["id"], FINAL, 10)["status"]
        self.close()                                          # sells only what the broker says is left
        return out

    def run(self, rounds: int = 12) -> dict:
        out = self.out = {"symbol": self.sym, "qty": self.qty, "started": self.start.isoformat(), "rounds": []}
        try:
            for i in range(rounds):
                out["rounds"].append(self.round("move" if i % 3 != 2 else "cancel"))
                self.sleep(2)
        finally:
            self.close()
            self.sleep(3)
            rows, ex = self.history()
            out["orders"], out["executions"] = [slim(o) for o in rows], {k: [(t.isoformat(), q, p) for t, q, p in v] for k, v in ex.items()}
            out["exposure"] = exposure.report(rows, self.tag, self.now(), (), ex)
            out["result"] = result(rows, ex)
            out["result"]["position_left"] = _num((self.b.position(self.sym) or {"qty": 0})["qty"], "position")
        return out


def result(rows: list[dict], ex: dict) -> dict:
    """Counted from single executions, in time order over the whole experiment."""
    kind, seen = {}, set()
    for o in rows:
        for x in (o, *(o.get("legs") or [])):
            if x["id"] not in seen:
                seen.add(x["id"])
                if abs(sum(abs(n) for _, n, _ in ex.get(x["id"], [])) - _num(x.get("filled_qty") or 0, "filled qty")) > EPS:
                    raise RuntimeError(f"executions of {x['id']} do not add up: nothing can be concluded")
                kind[x["id"]] = "entry" if "-e-" in str(x.get("client_order_id")) else x["type"]
    q = low = 0.0
    for _, n, i in sorted((t, n, i) for i in kind for t, n, _ in ex.get(i, [])):
        q += n
        low = min(low, q)
    both = 0
    for o in rows:
        sold = {x["type"] for x in o.get("legs") or [] if ex.get(x["id"])}
        both += len(sold) > 1
    parts = {k: sum(len(ex.get(i, [])) > 1 for i, kk in kind.items() if kk == k) for k in ("entry", "stop", "limit", "market")}
    return {"net": q, "lowest_position": low, "never_reversed": low >= -EPS, "stops_filled": sum(k == "stop" and bool(ex.get(i)) for i, k in kind.items()),
            "targets_filled": sum(k == "limit" and bool(ex.get(i)) for i, k in kind.items()), "orders_filled_in_parts": parts,
            "brackets_where_stop_and_target_both_sold": both}


def shown(out: dict) -> dict:
    """The part without orders, sizes and prices: what may stand in a public log."""
    r, ex = out.get("result") or {}, out.get("exposure") or {}
    return {**{k: out[k] for k in ("symbol", "failed") if k in out}, "day": str(out.get("started"))[:10],
            "rounds": [{**{k: x[k] for k in ("round", "how", "wait", "stop_when_acting", "moved", "settled", "stop") if k in x}, "refused": "refused" in x or "move_refused" in x} for x in out.get("rounds", [])],
            "result": {**{k: r[k] for k in ("never_reversed", "stops_filled", "targets_filled", "orders_filled_in_parts", "brackets_where_stop_and_target_both_sold") if k in r},
                       "flat": bool(r) and abs(r["net"]) < EPS and not r.get("position_left")},
            "exposure": {k: ex[k] for k in ("status", "limit_s", "worst_no_stop_s") if k in ex}, "raw_hmac": public.seal({"record": json.loads(json.dumps(out, default=str))})}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbol", default="SPY")
    ap.add_argument("--qty", type=int, default=5)
    ap.add_argument("--rounds", type=int, default=12)
    ap.add_argument("--send-paper-orders", action="store_true")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not a.send_paper_orders:
        raise SystemExit("nothing sent: this experiment needs --send-paper-orders")
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    with open(os.path.join(os.path.dirname(__file__), "paper.json"), encoding="utf-8") as f:
        bot = json.load(f)["symbol"]
    p = Race(AlpacaPaper(key, secret), a.symbol, bot, qty=a.qty)
    head = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    def last(s):
        status, d = _http("GET", f"https://data.alpaca.markets/v2/stocks/{s}/trades/latest?feed=iex", head)
        if status != 200:
            raise RuntimeError(f"latest trade -> {status}")
        return _num(d["trade"]["p"], "last price")
    p.quote = last
    out = guarded(p, a.out, shown, a.rounds)
    if out is None:
        return 1
    print(json.dumps(shown(out) if public.on_github() else {"rounds": out["rounds"], "result": out["result"], "exposure": {k: v for k, v in out["exposure"].items() if k != "positions"}}, indent=1, default=str))
    r = out["result"]
    return 0 if r["never_reversed"] and abs(r["net"]) < EPS and not r["position_left"] else 1


if __name__ == "__main__":
    raise SystemExit(public.guard(main))
