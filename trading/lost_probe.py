"""What happens on Alpaca paper when the answer to a stop's move is lost? Exactly six rounds of six SPY shares, PAPER
only, never the bot's symbol. The number of rounds is not a parameter.

Three cases, two rounds each. They are different, and one does not stand for another:
  "ignored"  the broker answers and nobody looks at it: the move arrived;
  "cut"      the connection is really cut right after the request was sent: it may have arrived or not;
  "unsent"   the request never left: it did not arrive.
Then, as the runner would do it, from the broker's records alone:
  1. the new stop is looked for by our id, within ``LOST_S`` in all, requests included;
  2. if it is not there, the same request is sent (again) with the same id, and looked for once more;
  3. now that the move is done, the same request comes a second time, and one with another id. A yes that shows the
     order we have already is harmless; a second order is not. Only the broker's records decide;
  4. three seconds later the successors are counted again: a request that was only slow may still arrive.
There must be one successor, always. The round then sells through the moved stop and must end flat.

``shown`` lists the cases that really happened and ended well, ``not_shown`` the others: a "cut" that never arrived
shows nothing about one that did. Exit code 0: clean, and all three shown. 3: clean, but not all shown. 1: not clean.

    python -m trading.lost_probe --send-paper-orders --out lost.json
    python -m trading.lost_probe --send-paper-orders --clean-up          # always afterwards, from another job
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import ssl
import urllib.parse
from datetime import datetime, timezone

from .bracket_probe import Probe
from .paper import CALL_S, EPS, FINAL, AlpacaPaper, BrokerError, _filled, _http, _num, iex_quote
from .race_probe import MAX_USD
from .stop_probe import NOT_SHOWN, Halt, StopProbe, brief, logged, quietly, run_ok

SYMBOL, QTY, CASES = "SPY", 6, ("ignored", "cut", "unsent") * 2
LOST_S = 10.0                                       # for all looks of one search, waiting and requests together


WANTED = ("accepted, its answer not looked at", "accepted, the connection cut", "never sent, then sent with the same id")


def case(r: dict) -> str | None:
    """What a round really was, whatever it was meant to be."""
    if r["how"] == "ignored":
        return WANTED[0] if r["arrived"] and not r.get("really_lost") else None
    if r["how"] == "cut":
        return WANTED[1] if r["arrived"] else "cut and never arrived"
    return None if r["arrived"] else WANTED[2]


def cut(method: str, url: str, headers: dict, body: dict, connection=http.client.HTTPSConnection, **kw) -> None:
    """Sends the whole request and closes the connection without reading a byte: nobody will ever see the answer."""
    u = urllib.parse.urlsplit(url)
    kw = kw or {"context": ssl.create_default_context()}
    c = connection(u.netloc, timeout=CALL_S, **kw)
    try:
        c.request(method, u.path, json.dumps(body).encode(), {**headers, "Content-Type": "application/json"})
    finally:
        c.close()


class LostProbe(StopProbe):
    cutter = None                                     # set by main or a test: sends and never hears
    until_when: datetime | None = None                # the end of the search that is going on

    def left(self) -> float:
        """How long the next request may take."""
        return CALL_S if self.until_when is None else max(0.05, min(CALL_S, (self.until_when - self.now()).total_seconds()))

    def search(self, cid: str, out: dict) -> dict | None:
        """The order with our id, or None when the time is up. No single request is begun after that, and none may
        last longer than what is left."""
        t0 = self.now()
        self.until_when, looks, found = datetime.fromtimestamp(t0.timestamp() + LOST_S, timezone.utc), 0, None
        try:
            while found is None and self.now() < self.until_when:
                looks += 1
                try:
                    status, data = self.b._once("GET", f"/v2/orders:by_client_order_id?{urllib.parse.urlencode({'client_order_id': cid})}")
                    if status == 200 and isinstance(data, dict) and data.get("client_order_id") == cid:
                        found = data
                    elif status != 404:
                        out["searches_failed"] = out.get("searches_failed", 0) + 1
                except BrokerError:
                    out["searches_failed"] = out.get("searches_failed", 0) + 1
                if found is None:
                    self.sleep(max(0.0, min(2.0, .25 * 2 ** (looks - 1), (self.until_when - self.now()).total_seconds())))
        finally:
            self.until_when = None
        out.setdefault("searches", []).append({"looks": looks, "seconds": round((self.now() - t0).total_seconds(), 3), "found": found is not None})
        return found

    def successors(self, old: str) -> tuple[list[dict], dict]:
        _, chain, _ = self.own()
        rows = {x["id"]: x for o in chain for x in (o, *(o.get("legs") or []))}
        for o in self.b.open_orders(self.sym):                # one that no list of ours would show
            rows.setdefault(o["id"], o)
        return [x for x in rows.values() if x.get("replaces") == old], rows.get(old) or self.b.order(old)

    def one(self, old: str, new: str) -> None:
        after, was = self.successors(old)
        if [x["id"] for x in after] != [new] or was.get("replaced_by") != new:
            raise Halt(f"{len(after)} successors of one stop, which names {was.get('replaced_by')}")

    def lose(self, old: str, price: float, how: str, out: dict) -> dict:
        cid, other = f"{self.tag}-x-{self.n}", f"{self.tag}-z-{self.n}"
        body, path = {"stop_price": f"{price:.2f}", "client_order_id": cid}, f"/v2/orders/{old}"
        out["lost_at"] = self.now().isoformat()
        if how == "ignored":
            try:
                self.b._once("PATCH", path, body)             # what it says is not looked at
            except BrokerError:
                out["really_lost"] = True                     # then this round shows no ignored answer
        elif how == "cut":
            try:
                self.cutter("PATCH", self.b.base + path, self.b.h, body)
            except (OSError, http.client.HTTPException) as e:
                out["cut_failed"] = type(e).__name__          # it may have arrived all the same: the search tells
        found = self.search(cid, out)
        out["arrived"] = found is not None
        if found is None:
            try:
                self.b._once("PATCH", path, body)             # the same id: it can be accepted once
            except BrokerError:
                pass
            out["sent_again"], found = True, self.search(cid, out)
            if found is None:
                raise Halt("the new stop cannot be found by its id")
        if found.get("replaces") != old:
            raise Halt("the order with our id does not say that it replaces the stop")
        self.one(old, found["id"])
        out["asked_again"] = []
        for i in (cid, other):
            try:
                status, data = self.b._once("PATCH", path, {**body, "client_order_id": i})
            except BrokerError:
                status, data = None, None
            got = data.get("id") if isinstance(data, dict) and status in (200, 201) else None
            out["asked_again"].append({"same_id": i == cid, "status": status, "meaning": "no answer" if status is None else "refused" if got is None else "same order shown again" if got == found["id"] else "a new order"})
        self.sleep(3)
        if self.b.by_client_id(other) is not None:
            raise Halt("the second request left an order behind")
        self.one(old, found["id"])
        out["one_successor"] = True
        return found

    def round(self, how: str) -> dict:
        self.rest()
        self.alone(flat=True)
        self.n += 1
        out: dict = {"round": self.n, "how": how}
        ref = self.price()
        if ref * self.qty > MAX_USD:
            raise Halt("the shares cost more than the probe may spend")
        o = self.b.submit_entry(self.sym, self.qty, 1, round(ref * .995, 2), f"{self.tag}-e-{self.n}")
        o = self.until(o["id"], FINAL, 15)
        if o["status"] != "filled":
            raise Halt("the entry did not fill")
        stop = next(x for x in self.b.order(o["id"]).get("legs") or [] if x["type"] == "stop")
        self.alone()
        new = self.lose(stop["id"], self.price() * 1.0005, how, out)
        self.alone()
        last = self.until(new["id"], FINAL, 45)
        out["status"], out["filled"] = last["status"], _filled(last)
        self.close()
        return out

    def run(self) -> dict:                                    # noqa: D102 six, whatever anybody asks for
        cash = _num(self.b.account().get("cash"), "cash")
        if cash < 3 * MAX_USD:                                # the bot's position and ours, never on credit
            raise Halt("not enough cash for the bot and the probe")
        out = super().run(len(CASES), CASES)
        good = [r for r in out["rounds"] if r.get("complete") and r.get("one_successor") and r.get("filled") == self.qty and r.get("exit_no_stop_s") == 0 and not r.get("flipped")]
        out["shown"] = {c: sum(case(r) == c for r in good) for c in (*WANTED, "cut and never arrived")}
        out["not_shown"] = [c for c in WANTED if not out["shown"][c]]
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--send-paper-orders", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--clean-up", action="store_true", help="no experiment: a job on another machine ends what a run that died left behind")
    a = ap.parse_args(argv)
    if not a.send_paper_orders:
        raise SystemExit("nothing sent: this experiment needs --send-paper-orders")
    if not a.out and not a.clean_up:
        raise SystemExit("--out is missing")
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    with open(os.path.join(os.path.dirname(__file__), "paper.json"), encoding="utf-8") as f:
        bot = json.load(f)["symbol"]
    if a.clean_up:
        print("nothing was left" if Probe.clean_up(AlpacaPaper(key, secret), SYMBOL, bot) else "something was left and is closed now")
        return 0
    requests, box = [], {}
    send = lambda m, u, h, b=None: _http(m, u, h, b, timeout=box["p"].left() if "p" in box else CALL_S)  # noqa: E731
    p = box["p"] = LostProbe(AlpacaPaper(key, secret, http=logged(send, requests, lambda: datetime.now(timezone.utc))), SYMBOL, bot, qty=QTY)
    p.quote2, p.cutter = (lambda s: iex_quote(s, key, secret)), cut
    out = p.run()
    out["requests"] = requests
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, default=str)
    print(json.dumps(public(out), indent=1))
    return 1 if not run_ok(out) else NOT_SHOWN if out["not_shown"] else 0


def public(out: dict) -> dict:
    """Counts, seconds and our own words. No id, no price, no word of the broker."""
    return {**{k: v for k, v in brief(out).items() if k not in ("rounds", "windows", "verdict", "mid_fill_moves")}, "shown": out["shown"], "not_shown": out["not_shown"],
            "rounds": [{"round": r.get("round"), "how": r.get("how"), "complete": bool(r.get("complete")), "arrived": r.get("arrived"), "searches": r.get("searches"), "one_successor": bool(r.get("one_successor")),
                        "asked_again": [x["meaning"] for x in r.get("asked_again", [])], "entry_no_stop_s": r.get("entry_no_stop_s"), "exit_no_stop_s": r.get("exit_no_stop_s")} for r in out["rounds"]]}


if __name__ == "__main__":
    raise SystemExit(quietly(main))
