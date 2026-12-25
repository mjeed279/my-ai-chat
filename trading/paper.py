"""Paper-only executor: run a strategy on live free IEX minute bars and send its orders
to the Alpaca *paper* account. Owner-approved on 2026-12-21 as an execution measurement
(real fills, slippage, data delay), not as proof of an edge: the strategy has none yet.

The paper account is shared with other tools, so the bot only ever counts, cancels or
closes what it owns: orders whose client id starts with ``client_prefix`` and the stop
legs of those orders. Its state is rebuilt every minute, without extra storage:
- position, trades today: from the full (paginated, checked) history of its own orders;
- equity curve: its fills marked at every completed minute bar since ``start_date``,
  replayed through ``RiskManager``. Intraday peaks and latched halts (daily loss,
  drawdown) therefore come back exactly after a restart or on another day.

Safety, all in code:
- ``assert_paper`` refuses any endpoint but paper-api.alpaca.markets and any key not
  starting with PK, before the first request.
- Risk is enforced every minute, not only at entries: a breach blocks entries and
  flattens. Quantity comes from ``RiskManager.size``, then a fixed notional cap
  (``max_notional``) with a buffer; a fill above the cap is flattened.
- Every entry carries a server-side stop (OTO). Missing, short or partial protection is
  replaced; if that fails, entries stop and the position is liquidated.
- A failed connection never ends the process: reads and cancels are retried, an order whose
  answer was lost is looked up by its client id before it is sent again, and anything still
  failing blocks entries while protection and exits keep being retried (every second while the
  position may be without a stop).
- Protection comes first at start-up, before market data; a position left from an earlier day
  is closed when the market is open and reported as a failed job when it is closed.
- An entry whose answer was lost and that cannot be found blocks entries, on later days too, until
  it is found or the owner starts a ``resume`` run: time alone never proves that it did not arrive.
  Every entry is written to the log before it is sent, and a new run reads the earlier logs (``run_journal.py``), so a restart does not forget
  it; an earlier log that cannot be read blocks entries too. An answer without its required fields,
  or about another order, is no answer. An outage of two minutes is logged as ``broker_outage`` and
  turns the job red.
- The time without a working stop is measured from the broker's own timestamps (``exposure.py``),
  every minute and again after a restart. More than 5 seconds, or a time that cannot be proven,
  blocks entries and turns the job red.
- ``exit_mode``: "cancel" (default) cancels the stop, then sends a market exit, so the position is
  bare in between. "replace" enters with a GTC bracket and exits by moving its target to a
  marketable price: the stop keeps working until the exit begins to fill, even if this process dies.
  At the first partial fill Alpaca cancels the whole stop (seen on the paper broker, against its
  documentation), so what is left is sold at market within seconds.
  While the stop covers the position it is cancelled for an exit only in the last minute before the
  close, because a position held overnight is worse, or when the owner's emergency stop could not
  be carried out otherwise (``unsafe_exit``, a red job either way).
  "replace" stays off until the paper experiment (``bracket_probe.py``) proves the broker's side.
- Numbers from the broker and bars from the feed are checked before use (``live_guard.py``).
- An exit is never sent while a stop of ours is unresolved, so both cannot fill.
- Client order ids are deterministic (entry: signal bar and side; exit and stop: the
  position's entry and an attempt number), so two processes acting on the same state
  send the same id and Alpaca accepts only one.
- Trades of others in the same symbol: no entries and the job fails, but the bot still
  protects and closes its own quantity, never more. If others closed part of the bot's
  position, that part leaves its book at their price. A position that the order history does
  not explain is not touched.
- Control every minute: ``enabled`` on main and the latest manual flatten/resume run.
  Unreadable control, order history or price blocks entries; exits are never dropped
  for lateness, and an exit that cannot run yet is retried every minute.

    python -m trading.paper --config trading/paper.json --action run --max-minutes 340
"""

from __future__ import annotations

import argparse
import copy
import http.client
import json
import math
import os
import re
import statistics
import sys
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

from .alpaca_data import NY, _get, fetch_bars, to_session_rows
from . import exposure, public, pulse, run_journal, sealed
from .guard import assert_paper
from .hours import close_time, regular
from .models import Bar, Position, Signal
from .live_guard import BarFilter, LiveRiskManager, finite, price as is_price
from .risk import RiskLimits, RiskManager
from .strategies.noise import NoiseBoundaryMomentum

PAPER_URL = "https://paper-api.alpaca.markets"
STRATEGIES = {"noise_momentum": NoiseBoundaryMomentum}
WORKING = ("new", "accepted", "held", "pending_new", "partially_filled", "accepted_for_bidding",
           "pending_replace", "pending_cancel", "calculated")
FINAL = ("filled", "canceled", "rejected", "expired", "replaced")
STOPPING = ("new", "accepted", "held", "partially_filled")     # a stop that the broker says is working, not only received
EPS = 1e-6


def _http(method: str, url: str, headers: dict, body: dict | None = None, timeout: float = 30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json"})
    t0 = _time.monotonic()

    def read(r) -> bytes:
        raw = b""
        while part := r.read1(1 << 16):              # the timeout is for each wait: a body that drips must end too
            raw += part
            if _time.monotonic() - t0 > timeout:
                raise TimeoutError("the answer did not end in time")
        return raw
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = read(r)
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = read(e)
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"message": raw.decode(errors="replace")[:300]}


def _order_http(method: str, url: str, headers: dict, body: dict | None = None):
    """Trading calls: a hung connection AND its repetition must stay inside the 5 seconds a position may
    be bare. (706 live requests on 2026-12-24: median 0.14 s, longest 1.34 s.)"""
    return _http(method, url, headers, body, timeout=CANCEL_S if method == "DELETE" else CALL_S)


def _bars_http(url: str, headers: dict) -> dict:
    """Minute bars for the loop that also watches the position and the clock: 10 s, not 60."""
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
        return json.load(r)


class BrokerError(RuntimeError):
    """The broker could not be reached or gave no usable answer. For an order this means that
    it may or may not have arrived."""


TRANSIENT = (408, 425, 429, *range(500, 600))    # no usable answer: an order may still have arrived
EMERGENCY = ("emergency_stop", "manual_emergency")
LAST_RESORT = timedelta(seconds=60)       # before the close: an exit now matters more than keeping the stop
OUTAGE = timedelta(minutes=2)
BEAT = timedelta(seconds=20)          # how often a running session marks its log
FAR_TARGET = 0.20                         # a bracket's target, out of reach until we move it
EXIT_PADS = (0.002, 0.01)                 # how far through the last price the moved target goes, first and second try
EXIT_TRIES = 4                            # moves in one go; then again within the minute, the stop still working
STOP_PADS = (0.0005, 0.0, -0.0001)       # exit_mode stop: how far through the last price the stop goes; the next one after a refusal
UNSURE_S = 4.0                            # so long the broker may leave open for how long a position has been bare
EXPOSED_FAST_S = 15.0                     # after so long the looks come every 5 s: Alpaca allows 200 requests a minute, for both programs
EXPOSED_LOOK_S = 1.0                      # while our position may be without a stop, the next look comes this soon
MAX_QUOTE_AGE_S, QUOTE_WAIT_S = 2.0, 5.0  # a stop is moved only on a quote this fresh; for one it waits this long, the stop working
MAX_SPREAD = 0.002                        # a wider quote is no price
NEAR_WAIT_S = 20.0                        # so long a stop next to the price is only watched: it is about to do the exit itself
STOP_GAP = 0.0005                         # a stop this near to the price could be triggered while it is moved: it is watched first
CALL_S, RETRY_S = 2.2, 2.4                 # one wait of a request may take so long; none is repeated once so much time has gone: 4.6 s when it hangs
CANCEL_S = 1.0                            # a cancel can be repeated without harm: the repetition comes sooner than for anything else
SLOW_S, HUNG_S = 0.3, 1.5                 # a broker slower than this in the median of the last requests, or this in one of the last
#                                           five, cannot protect a part of an entry in 5 s: no entry then
RESTORE_S = 20.0                          # a position bare for longer is closed, not protected again: the closer acts from 45 s on, and
#                                           a stop placed while somebody else sells would turn the position round
DOUBT = 0.03                              # the broker's price of the position this far from a fresh bar: one of them is wrong
SETTLE_S = 2.0                            # a stop cancelled by the other process so lately may be on its way to being replaced
PULSE_S = 480.0                           # a heartbeat comes every three minutes; two may be lost
CLOSER_PULSE_S = 75.0                     # the closer's comes every 30 s; no entry once two are missing
LATE_BARS = timedelta(minutes=10)          # so far back the feed is asked again every minute for corrections
JUMP_WAIT = timedelta(minutes=5)           # after a confirmed jump of the price: exits only
RISK_SLACK = 1.1                          # what the real fill may risk, as a multiple of what the size was computed for
PART_WAIT_S = 1.5                         # a part of an order is without a stop until the rest has filled: an exit's (Alpaca cancels
#                                           the whole stop at the target's first partial fill) and an entry's (its stop sleeps until then)
PART_STEPS, PART_BUDGET_S = 7, 4.7        # what follows that wait takes about so many requests; all of it, from the entry on, must fit into this
EXIT_WAIT_S = 10.0                        # then the next step; the stop works all the while
ORDER = (dict, ("id", "status"))


def usable(method: str, path: str, status: int, data) -> bool:
    """Is this an answer to what was asked? A 200 with something else in it is as good as none: it is asked for again
    at once, and it counts when we judge whether the broker is fit for an entry (seed 11: 40 % of such answers)."""
    if status in TRANSIENT:
        return False
    if method == "DELETE":
        return status != 200
    if status not in (200, 201):
        return True                          # a refusal is an answer
    if method == "GET" and path.startswith(("/v2/orders?", "/v2/account/activities")):
        return isinstance(data, list)
    need = {"/v2/clock": ("is_open",), "/v2/account": ("status",)}.get(path) or (("qty",) if path.startswith("/v2/positions/") else ("id", "status") if path.startswith("/v2/orders") else None)
    if need is None:
        return data is not None
    return isinstance(data, dict) and all(data.get(k) is not None for k in need)


def shaped(data, shape, what: str):
    """The answer itself, if it is one: right type, required fields present."""
    if not isinstance(data, shape[0]) or any(data.get(k) is None for k in shape[1]):
        raise BrokerError(f"{what}: incomplete answer")
    return data


def same_order(data: dict, body: dict) -> dict:
    """An answer about another order, side or size is no answer about ours."""
    for k in ("client_order_id", "symbol", "side"):
        if data.get(k) is not None and data[k] != body[k]:
            raise BrokerError(f"the answer is about another order: {k} {data[k]!r}")
    if data.get("qty") is not None and abs(_num(data["qty"], "order qty") - float(body["qty"])) > EPS:
        raise BrokerError(f"the answer is about another order: qty {data['qty']!r}")
    return data


def _num(x, what: str) -> float:
    """A number from the broker. One that is not a number is an unreadable answer, never a zero."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        v = math.nan
    if not finite(v):
        raise BrokerError(f"{what} is not a number: {x!r}")
    return v


def flag(x, what: str) -> bool:
    """A yes or a no. The text "false" is neither."""
    if x is not True and x is not False:
        raise BrokerError(f"{what} is not true or false: {x!r}")
    return x


def to_local(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(NY).replace(tzinfo=None)


def _qty(x: float) -> str:
    return str(int(round(x))) if abs(x - round(x)) < EPS else f"{x:.9g}"


def is_duplicate(e: Exception) -> bool:
    m = str(e).lower()
    return "unique" in m or "duplicate" in m or "already exists" in m


class AlpacaPaper:
    """The few paper trading calls the runner needs. Nothing here can reach a live account."""

    def __init__(self, key: str, secret: str, base: str = PAPER_URL, http=_order_http, sleep=_time.sleep):
        self.base = assert_paper(base, key).rstrip("/")
        self.h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.http, self.sleep = http, sleep
        self.mono = _time.monotonic            # the runner puts its own clock here
        self.took: deque = deque(maxlen=20)    # seconds of the last requests
        self.lame: deque = deque(maxlen=20)    # which of them had no usable answer
        self.told_off: float | None = None     # when it last said "too many requests"
        self.replaced: dict[str, dict] = {}    # orders that a move took the place of: they do not change any more

    def _once(self, method, path, body=None):
        """One request. Every connection failure becomes BrokerError: urllib raises URLError,
        timeouts, resets and broken answers, and none of them is a RuntimeError."""
        t0, lame = self.mono(), True
        try:
            got = self.http(method, self.base + path, self.h, body)
            lame = not usable(method, path, *got)
            if got[0] == 429:
                self.told_off = self.mono()
            return got
        except PermissionError:              # a read-only wrapper refusing a write
            raise
        except (OSError, http.client.HTTPException, ValueError) as e:
            raise BrokerError(f"{method} {path.split('?')[0]}: {type(e).__name__}: {e}") from e
        finally:
            self.took.append(self.mono() - t0)
            self.lame.append(lame)

    def slow(self) -> str | None:
        """Why the broker answers too slowly, or too seldom, to protect a part of an entry in time; or None."""
        t = list(self.took)
        if sum(self.lame) >= 2:
            return f"{sum(self.lame)} of the last {len(self.lame)} requests without an answer"
        if len(t) >= 5 and statistics.median(t) > SLOW_S:
            return f"median request {statistics.median(t):.2f} s"
        return f"a request of {max(t[-5:]):.1f} s" if t and max(t[-5:]) > HUNG_S else None

    def _request(self, method, path, body=None, tries: int = 3):
        """Reads and cancels can be repeated safely, as long as there is time."""
        t0 = self.mono()
        for i in range(tries):
            last = i == tries - 1
            try:
                status, data = self._once(method, path, body)
            except BrokerError:
                if last or self.mono() - t0 > RETRY_S:
                    raise
            else:
                if usable(method, path, status, data) or last or self.mono() - t0 > RETRY_S:
                    return status, data
                if status == 200:              # it answers fast, only not what was asked: no reason to wait long
                    self.sleep(0.05)
                    continue
            self.sleep(0.25 * 2 ** i)

    def _submit(self, body: dict, resend: bool = True) -> dict:
        """Send an order. When the answer is lost, look the order up by its client id; send it
        again (same id, so Alpaca can accept only one) only when it is not there. Entries are
        not sent again: by then they are late."""
        cid, lost = body["client_order_id"], None
        for i in range(3 if resend else 1):
            try:
                status, data = self._once("POST", "/v2/orders", body)
                if status in (200, 201):
                    return same_order(shaped(data, ORDER, "POST /v2/orders"), body)
                e = f"POST /v2/orders -> {status}: {(data or {}).get('message', data)}"
                if status not in TRANSIENT:
                    if lost and is_duplicate(RuntimeError(e)):
                        found = self.by_client_id(cid)
                        if found:
                            return found
                    raise RuntimeError(e)
                lost = BrokerError(e)
            except BrokerError as e:
                lost = e
            self.sleep(0.25 * 2 ** i)
            try:
                found = self.by_client_id(cid)
            except BrokerError as e:           # not known whether it arrived. The same id again is safe: one is accepted
                lost = e
                continue
            if found:
                return found
        raise lost

    def with_replaced(self, orders: list[dict]) -> list[dict]:
        """``chain``, with every order's fills its own. The executions are asked for only when one that was
        moved had filled in part."""
        rows = self.chain(orders)
        parts = [x for o in rows for x in (o, *(o.get("legs") or [])) if x.get("status") == "replaced" and _filled(x) > EPS]
        if not parts:
            return rows
        # Orders and executions come from two requests. A successor that sells between them shows 24 of 38 (12 of them taken
        # over) beside 24 executions of its own, and looks as if it had taken over nothing (stress seed 163). So it is
        # read once more: only a pair that it did not change in between is used.
        after = f"{min(str(o['submitted_at']) for o in rows)[:10]}T00:00:00Z"
        moved = {x["id"] for x in parts}
        for _ in range(3):
            got = self.executions(parts[0]["symbol"], after)
            now = {x["id"]: self.order(x["id"]) if x.get("status") not in FINAL else x for o in rows for x in (o, *(o.get("legs") or [])) if x.get("replaces") in moved}
            same = all(_filled(now[x["id"]]) == _filled(x) for o in rows for x in (o, *(o.get("legs") or [])) if x["id"] in now)
            put = lambda x: {**x, **{k: v for k, v in now[x["id"]].items() if k != "legs"}} if x["id"] in now else x  # noqa: E731
            rows = [{**put(o), "legs": [put(x) for x in o["legs"]]} if o.get("legs") else put(o) for o in rows]
            if same:
                return own_fills(rows, {i: sum(abs(q) for _, q, _ in v) for i, v in got.items()})
        raise BrokerError("a moved order fills faster than it can be read")

    def chain(self, orders: list[dict]) -> list[dict]:
        """The history with every order that a move took the place of. Both must name each other. Alpaca's list shows only the
        successor; the one before is asked for by its id, because it protected the position until
        then and may have filled in part. One that cannot be read makes the history unreadable."""
        known, out = {x["id"] for o in orders for x in (o, *(o.get("legs") or []))}, []

        def before(x):
            found = []
            while x.get("replaces") and x["replaces"] not in known:
                old = self.replaced.get(x["replaces"]) or shaped(self._call("GET", f"/v2/orders/{x['replaces']}"), ORDER, "GET replaced order")
                if old.get("id") != x["replaces"] or old.get("status") != "replaced" or old.get("replaced_by") != x["id"] \
                        or any(old.get(k) != x.get(k) for k in ("symbol", "side", "type")):
                    raise BrokerError(f"order {x['id']} replaces {x['replaces']}, which says {old.get('status')} by {old.get('replaced_by')}")
                self.replaced[old["id"]] = old
                known.add(old["id"])
                found.append(old)
                x = old
            return found
        for o in orders:                       # a leg's predecessor was a leg too; that of an order on its own was on its own
            legs = [x for leg in o.get("legs") or [] for x in before(leg)]
            out += [*before(o), {**o, "legs": [*(o.get("legs") or []), *legs]} if legs else o]
        return out

    def replace(self, order_id: str, limit: float, client_id: str, field: str = "limit_price") -> dict:
        """Move a working limit order (or with ``field="stop_price"`` a stop) to a new price; the order
        that takes its place carries our id. A lost answer is looked up, never repeated blindly."""
        body = {field: f"{limit:.2f}", "client_order_id": client_id}
        try:
            status, data = self._once("PATCH", f"/v2/orders/{order_id}", body)
            if status in (200, 201):
                return shaped(data, ORDER, "PATCH order")
            e = f"PATCH order -> {status}: {data.get('message', data) if isinstance(data, dict) else data}"
            if status not in TRANSIENT and not is_duplicate(RuntimeError(e)):
                raise RuntimeError(e)
            lost: Exception = BrokerError(e)
        except BrokerError as e:
            lost = e
        for i in range(3):
            self.sleep(0.25 * 2 ** i)
            try:
                found = self.by_client_id(client_id)
            except BrokerError as e:
                lost = e
                continue
            if found:
                return found
        raise lost

    def by_client_id(self, cid: str) -> dict | None:
        q = urllib.parse.urlencode({"client_order_id": cid})
        status, data = self._request("GET", f"/v2/orders:by_client_order_id?{q}")
        if status == 404:
            return None
        if status != 200:
            raise BrokerError(f"GET order by client id -> {status}")
        data = shaped(data, ORDER, "GET order by client id")
        if data.get("client_order_id") != cid:
            raise BrokerError(f"asked for order {cid}, the answer is about {data.get('client_order_id')!r}")
        return data

    def _call(self, method, path, body=None, ok=(200, 204, 207), shape=None):
        status, data = self._request(method, path, body)
        if status not in ok:
            kind = BrokerError if status in TRANSIENT else RuntimeError
            raise kind(f"{method} {path} -> {status}: {data.get('message', data) if isinstance(data, dict) else data}")
        return shaped(data, shape, f"{method} {path}") if shape else data

    def clock(self) -> dict:
        c = self._call("GET", "/v2/clock", shape=(dict, ("is_open", "next_open", "next_close")))
        flag(c["is_open"], "is_open")
        return c

    def account(self) -> dict:
        a = self._call("GET", "/v2/account", shape=(dict, ("status", "trading_blocked", "account_blocked")))
        flag(a["trading_blocked"], "trading_blocked"), flag(a["account_blocked"], "account_blocked")
        return a

    def position(self, symbol: str) -> dict | None:
        status, data = self._request("GET", f"/v2/positions/{symbol}")
        if status == 404:
            return None
        if status != 200:
            raise BrokerError(f"GET position {symbol} -> {status}")
        return shaped(data, (dict, ("qty",)), "GET position")

    def orders(self, symbol: str, after_iso: str, limit: int = 500, max_pages: int = 50) -> list[dict]:
        """Every order for the symbol submitted after ``after_iso``, oldest first, legs nested.
        Pages overlap by one second and are de-duplicated by id; a history that cannot be
        read to its end raises instead of returning a partial list."""
        out, seen, after = [], set(), after_iso
        for _ in range(max_pages):
            q = urllib.parse.urlencode({"status": "all", "symbols": symbol, "after": after, "direction": "asc",
                                        "limit": limit, "nested": "true"})
            page = self._call("GET", f"/v2/orders?{q}")
            if not isinstance(page, list):
                raise BrokerError("order history: unexpected response")
            for o in page:
                shaped(o, (dict, ("id", "status", "submitted_at")), "order history")
            new = [o for o in page if o["id"] not in seen]
            seen.update(o["id"] for o in new)
            out += new
            if len(page) < limit:
                return sorted(out, key=lambda o: o["submitted_at"])
            if not new:
                raise RuntimeError("order history: no progress between pages")
            last = datetime.fromisoformat(page[-1]["submitted_at"].replace("Z", "+00:00"))
            after = (last - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        raise RuntimeError(f"order history truncated after {max_pages} pages")

    def open_orders(self, symbol: str) -> list[dict]:
        """Every working order for the symbol, however old. One that is good till cancelled may be from last month."""
        rows = self._call("GET", f"/v2/orders?{urllib.parse.urlencode({'status': 'open', 'symbols': symbol, 'limit': 500, 'nested': 'false'})}")
        if not isinstance(rows, list) or len(rows) >= 500:
            raise BrokerError("open orders: unexpected answer")
        return [shaped(o, ORDER, "open order") for o in rows]

    def executions(self, symbol: str, after_iso: str, max_pages: int = 100) -> dict[str, list]:
        """{order id: [(time, signed qty, price)]}: every single execution, others' included. An
        order's own record has one time for all its parts, which is too late for the first ones."""
        out: dict[str, list] = {}
        token, seen = None, {}
        for _ in range(max_pages):
            q = urllib.parse.urlencode({"after": after_iso, "direction": "asc", "page_size": 100, **({"page_token": token} if token else {})})
            page = self._call("GET", f"/v2/account/activities/FILL?{q}")
            if not isinstance(page, list):
                raise BrokerError("executions: unexpected answer")
            for x in page:
                x = shaped(x, (dict, ("id", "order_id", "symbol", "side", "qty", "price", "transaction_time")), "execution")
                if x["id"] in seen:                      # listed twice: once is what happened. Two contents: neither is believed
                    if seen[x["id"]] != x:
                        raise BrokerError(f"execution {x['id']} is listed twice and differs")
                    continue
                seen[x["id"]] = x
                if x["symbol"] == symbol:
                    sign = way(x["side"])
                    out.setdefault(x["order_id"], []).append((to_local(x["transaction_time"]), sign * _num(x["qty"], "executed qty"), _num(x["price"], "executed price")))
            if len(page) < 100:
                return out
            if page[-1]["id"] == token:
                raise BrokerError("executions: no progress between pages")
            token = page[-1]["id"]
        raise BrokerError(f"executions truncated after {max_pages} pages")

    def order(self, order_id: str) -> dict:
        return self._call("GET", f"/v2/orders/{order_id}?nested=true", shape=ORDER)

    def cancel(self, order_id: str) -> None:
        """Alpaca says 204. An empty 200 may come from something in between and says nothing about the order."""
        for i in range(3):
            status, data = self._request("DELETE", f"/v2/orders/{order_id}")
            if status in (204, 404, 422):
                return
            if status != 200:
                raise (BrokerError if status in TRANSIENT else RuntimeError)(f"DELETE /v2/orders/{order_id} -> {status}: {data.get('message', data) if isinstance(data, dict) else data}")
            self.sleep(0.1)
        raise BrokerError(f"DELETE /v2/orders/{order_id}: no confirmation")

    def submit_entry(self, symbol: str, qty: float, side: int, stop: float, client_id: str,
                     target: float | None = None) -> dict:
        if target is not None:               # a bracket whose far target is only a handle for the exit
            return self._submit({
                "symbol": symbol, "qty": _qty(qty), "side": "buy" if side > 0 else "sell",
                "type": "market", "time_in_force": "gtc", "order_class": "bracket",
                "take_profit": {"limit_price": f"{target:.2f}"}, "stop_loss": {"stop_price": f"{stop:.2f}"},
                "client_order_id": client_id}, resend=False)
        return self._submit({
            "symbol": symbol, "qty": _qty(qty), "side": "buy" if side > 0 else "sell",
            "type": "market", "time_in_force": "day", "order_class": "oto",
            "stop_loss": {"stop_price": f"{stop:.2f}"}, "client_order_id": client_id}, resend=False)

    def submit_market(self, symbol: str, qty: float, side: int, client_id: str) -> dict:
        return self._submit({
            "symbol": symbol, "qty": _qty(qty), "side": "buy" if side > 0 else "sell",
            "type": "market", "time_in_force": "day", "client_order_id": client_id})

    def submit_stop(self, symbol: str, qty: float, side: int, stop: float, client_id: str) -> dict:
        return self._submit({
            "symbol": symbol, "qty": _qty(qty), "side": "buy" if side > 0 else "sell",
            "type": "stop", "stop_price": f"{stop:.2f}", "time_in_force": "day", "client_order_id": client_id})


def iex_quote(symbol: str, key: str, secret: str, http=_http) -> tuple:
    """(bid, ask, the exchange's time) of IEX's last quote: the free plan has no fresher source with a time."""
    status, d = http("GET", f"https://data.alpaca.markets/v2/stocks/{symbol}/quotes/latest?feed=iex", {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}, None, 2)
    if status != 200 or not isinstance(d, dict) or not isinstance(d.get("quote"), dict):
        raise RuntimeError(f"GET latest quote -> {status}")
    q = d["quote"]
    return _num(q.get("bp"), "bid"), _num(q.get("ap"), "ask"), datetime.fromisoformat(re.sub(r"(\.\d{6})\d*", r"\1", str(q["t"])).replace("Z", "+00:00"))


def live_bars(symbol, start_utc: datetime, end_utc: datetime, key, secret, getter=_get, raw: bool = False) -> list[Bar]:
    """Regular-session bars. ``raw``: prices as they were traded, not adjusted for later splits and dividends."""
    kw = {"getter": (lambda url, h: getter(url.replace("adjustment=all", "adjustment=raw"), h)) if raw else getter}
    rows = fetch_bars([symbol], start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      key, secret, feed="iex", **kw).get(symbol, [])
    return regular([Bar(symbol, datetime.fromisoformat(r["timestamp"]), float(r["open"]), float(r["high"]),
                        float(r["low"]), float(r["close"]), float(r["volume"])) for r in to_session_rows(rows)])


# ---------------------------------------------------------------------------------------
# The bot's own book, rebuilt from its Alpaca orders

def way(side) -> int:
    """+1 or -1. A side that is not one of ours is an unreadable answer, not a sale."""
    if side not in ("buy", "sell", "sell_short"):
        raise BrokerError(f"unknown side {side!r}")
    return 1 if side == "buy" else -1


def _side(o) -> int:
    return way(o.get("side"))


def _filled(o) -> float:
    return _num(o.get("filled_qty") or 0, "filled_qty")


def fill_time(o) -> datetime:
    """filled_at is empty on Alpaca until an order is completely filled, so a partial fill
    (then cancelled) is dated by its last update."""
    for k in ("filled_at", "updated_at", "canceled_at", "expired_at", "submitted_at"):
        if o.get(k):
            return to_local(o[k])
    raise ValueError(f"order {o.get('id')} has no timestamp")


@dataclass
class Book:
    fills: list = field(default_factory=list)          # (local ts, signed qty, price), time order
    qty: float = 0.0
    trades_today: int = 0
    key: str | None = None                             # the position's entry (for exit/stop ids)
    entry_price: float | None = None
    last_stop: float | None = None
    open_ours: list = field(default_factory=list)      # our working orders, stop legs included
    pending_exit: bool = False
    n_exits: int = 0                                   # exit orders already sent for ``key``
    n_stops: int = 0                                   # replacement stops already sent for ``key``
    total: float = 0.0                                 # every fill in the symbol, others' included
    entry_side: int = 0                                # side and day of the position's entry
    entry_day: date | None = None
    closed_by_others: date | None = None               # last day others closed some of our position
    cuts: list = field(default_factory=list)           # (local ts, signed qty): our shares that others closed

    def stops(self) -> list:
        return [o for o in self.open_ours if o.get("type") == "stop"]

    def targets(self) -> list:
        """Working limit orders on the exit side: a bracket's target, or the exit it became."""
        return [o for o in self.open_ours if o.get("type") == "limit" and _side(o) * self.qty < 0]

    def exits(self) -> list:
        return [o for o in self.open_ours if o.get("type") in ("stop", "limit")]

    def working_entries(self, prefix: str) -> list:
        return [o for o in self.open_ours if str(o.get("client_order_id", "")).startswith(prefix + "-e-")]


def strangers(orders: list[dict], prefix: str) -> bool:
    """Has anybody else traded this symbol in the account?"""
    return any(_filled(x) > EPS for o in orders if not str(o.get("client_order_id", "")).startswith(prefix + "-") for x in (o, *(o.get("legs") or [])))


def parts(x: dict, executions: dict | None, ours: bool) -> list[tuple]:
    """An order's fills as (local time, signed qty, price). With ``executions``, each at its own time;
    others' orders whose parts do not add up are unreadable, because their order in time decides
    what is ours. Our own may lag by a moment: the order's own record is then exact enough."""
    q = _filled(x)
    if q <= EPS:
        return []
    if not x.get("filled_avg_price"):
        raise BrokerError(f"order {x['id']}: {q:g} filled without a price")
    if executions is not None:
        got = executions.get(x["id"], [])
        if abs(sum(n for _, n, _ in got) - _side(x) * q) < EPS:
            return got
        if not ours:
            raise BrokerError(f"others' order {x['id']}: executions do not add up to its filled quantity")
    return [(fill_time(x), _side(x) * q, _num(x["filled_avg_price"], "fill price"))]


def own_fills(orders: list[dict], sold_by: dict) -> list[dict]:
    """Alpaca shows a moved order with the whole size AND the fills of the one before it (seen 2026-12-24: 5 of
    6 sold, then moved: qty 6, filled 5, not one execution of its own). Counted twice they would turn our book
    round. Whether fills were taken over is not guessed from the numbers: ``sold_by`` {order id: shares},
    the single executions, says what each order did itself. When they fit neither reading (one may be listed
    a moment late), the history is not used yet."""
    raw = {x["id"]: x for o in orders for x in (o, *(o.get("legs") or []))}

    def own(x):
        old = raw.get(x.get("replaces"))
        if old is None or _filled(old) < EPS:
            return x
        n, sold, mine = _filled(x), _filled(old), sold_by.get(x["id"], 0.0)
        if abs(mine - n) < EPS:
            return x                                          # all of it its own
        if abs(mine - (n - sold)) > EPS:
            raise BrokerError(f"order {x['id']}: {n:g} filled after {sold:g} by the one before it, but {mine:g} executed")
        y = {**x, "qty": f"{_num(x.get('qty'), 'qty') - sold:g}", "filled_qty": f"{mine:g}"}
        if mine < EPS:
            return {**y, "filled_avg_price": None, "filled_at": None}
        px = (n * _num(x.get("filled_avg_price"), "price") - sold * _num(old.get("filled_avg_price"), "price")) / mine
        return {**y, "filled_avg_price": f"{px:.6f}"}
    return [{**own(o), "legs": [own(x) for x in o["legs"]]} if o.get("legs") else own(o) for o in orders]


def build_book(orders: list[dict], prefix: str, today: date, executions: dict | None = None) -> Book:
    """Our orders are ``prefix-e-`` (entries, OTO), ``prefix-x-`` (exits) and ``prefix-s-``
    (replacement stops); a stop leg belongs to us through its parent. Quantities are
    filled_qty as floats, so partial and fractional fills count exactly."""
    b = Book()
    # An order that replaced a bracket leg may be listed under its parent, on its own, or both.
    legs = {x["id"] for o in orders for x in (o.get("legs") or []) if x.get("id")}
    orders = [o for o in orders if o.get("id") is None or o["id"] not in legs]
    mine = [o for o in orders if str(o.get("client_order_id", "")).startswith(prefix + "-")]
    every = []                                         # (local ts, signed qty, price, ours)
    for o in orders:
        ours = str(o.get("client_order_id", "")).startswith(prefix + "-")
        for x in [o, *(o.get("legs") or [])]:
            opens = 0 if str(x.get("client_order_id", "")).startswith(prefix + "-e-") else 1
            every += [(*f, ours, opens) for f in parts(x, executions, ours)]
    for o in mine:
        cid = o["client_order_id"]
        for x in [o, *(o.get("legs") or [])]:
            if x.get("status") in WORKING:
                b.open_ours.append(x)
                if str(x.get("client_order_id", "")).startswith(prefix + "-x-"):
                    b.pending_exit = True
        if cid.startswith(prefix + "-e-") and _filled(o) > EPS:
            if fill_time(o).date() == today:
                b.trades_today += 1
            b.key = cid[len(prefix) + 3:]
            b.entry_price = _num(o["filled_avg_price"], "entry price")
            b.entry_side, b.entry_day = _side(o), fill_time(o).date()
            b.last_stop = next((_num(l["stop_price"], "stop price") for l in o.get("legs") or []
                                if l.get("type") == "stop" and l.get("stop_price")), None)
    if b.key:
        for o in [x for o in mine for x in (o, *(o.get("legs") or []))]:
            cid = str(o.get("client_order_id", ""))
            if cid.startswith(f"{prefix}-x-{b.key}-"):
                n = cid.rsplit("-", 1)[1]          # by number: a moved order may be missing from the list
                b.n_exits = max(b.n_exits + 1, int(n) + 1 if n.isdigit() else 0)
            if cid.startswith(f"{prefix}-s-{b.key}-"):
                b.n_stops += 1
                if o.get("stop_price"):
                    b.last_stop = _num(o["stop_price"], "stop price")
    # Fills in time order. The bot only enters when the account holds nothing else in the
    # symbol, so what others sell against our position beyond what they bought is ours: it
    # leaves our book as an exit at their price.
    # At the same instant what opens comes before what closes: the other order would show a position that never was.
    for ts, q, px, ours, _ in sorted(every, key=lambda f: (f[0], f[4])):
        b.total += q
        if ours:
            b.fills.append((ts, q, px))
            b.qty += q
        elif abs(b.qty) > EPS and q * b.qty < 0:
            side = 1 if b.qty > 0 else -1
            cut = abs(b.qty) - max(0.0, min(abs(b.qty), b.total * side))
            if cut > EPS:
                b.fills.append((ts, -side * cut, px))
                b.qty -= side * cut
                b.closed_by_others = ts.date()
                b.cuts.append((ts, -side * cut))
    if abs(b.qty) < EPS:
        b.qty = 0.0
    return b


@dataclass
class Replay:
    """Fills marked at every completed bar since start_date, fed to RiskManager in order."""
    rm: RiskManager
    ib: int = 0          # bars consumed
    nf: int = 0          # fills consumed
    applied: list = field(default_factory=list)
    cash: float = 0.0
    qty: float = 0.0
    pnl: float = 0.0
    day: date | None = None
    day_start_pnl: float = 0.0


# ---------------------------------------------------------------------------------------
# Control: enabled on main + latest manual flatten/resume run

def github_control(repo: str, token: str, http=_http, memory: dict | None = None, own: int = 0) -> tuple[bool, str]:
    """(allowed, reason). Raises when it cannot be read or is not whole (the runner then blocks
    entries). The latest flatten or resume counts, however many runs came after it. GitHub numbers the
    runs of a workflow without a gap, so the list is walked down by number: to that run, to the newest
    run of the last look (``memory``), or to run 1. A missing number is a deleted record, perhaps the
    flatten itself: not known is not "no stop". A new ``resume`` ends that. A resume counts only
    when it is finished and green: it is red when it found something unexplained. A flatten counts
    from the moment it exists, whatever became of it, and must be a new run: "Re-run" on an old one
    keeps its old number and is not a new order to stop. ``own``: this run's number, which the list must reach."""
    memory = {} if memory is None else memory
    h = {"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}
    status, cfg = http("GET", f"https://api.github.com/repos/{repo}/contents/trading/paper.json?ref=main",
                       {**h, "Accept": "application/vnd.github.raw+json"}, None)
    if status != 200 or not isinstance(cfg, dict):
        raise RuntimeError(f"config read -> {status}")
    if cfg.get("enabled") is not True:           # the text "false" is not a yes
        return False, "enabled is not true on main"
    found, top, want, seen, page = None, None, None, None, 1
    while True:
        status, runs = http("GET", f"https://api.github.com/repos/{repo}/actions/workflows/paper-trading.yml/runs?per_page=100&page={page}",
                            {**h, "Accept": "application/vnd.github+json"}, None)
        if status != 200 or not isinstance(runs, dict) or not isinstance(runs.get("workflow_runs"), list):
            raise RuntimeError(f"runs read -> {status}")
        rows = sorted(runs["workflow_runs"], key=lambda r: -r["run_number"])
        done = False
        for r in rows:
            n = r["run_number"]
            if top is None:
                top = want = n
                if n < max(own, memory.get("top", 0)):
                    raise RuntimeError("the newest runs are missing from the list")
            if n > want:                         # moved to this page by a run that started meanwhile
                continue
            if n == memory.get("top"):           # everything from here down was read before
                found, done = memory.get("latest"), True
                break
            if n != want:
                raise RuntimeError(f"run {want} is missing from the list: a flatten may be gone; run resume once")
            title = r.get("display_title")
            if title == "resume" and r.get("conclusion") != "success":
                if r.get("status") != "completed":
                    seen = n - 1                 # not decided yet: the next look must come back to it
                want -= 1
                continue
            if title in ("flatten", "resume"):
                found, done = (r["created_at"], r["display_title"]), True
                break
            want -= 1
        if done or want == 0:
            break
        if not rows or page >= 50:
            raise RuntimeError(f"the list ends at run {want + 1 if want else '?'}: a flatten may be gone; run resume once")
        page += 1
    memory.update(latest=found, top=top if seen is None else seen)
    if found and found[1] == "flatten":
        return False, f"manual flatten at {found[0]} (run resume to re-enable)"
    return True, "ok"




class Runner:
    def __init__(self, cfg: dict, broker: AlpacaPaper, bars_fn, now_fn=None, sleep_fn=_time.sleep, log=print,
                 control_fn=None, earlier_fn=None, raw_fn=None, closer_fn=None, quote_fn=None):
        self.closer_fn = closer_fn             # is the independent closer at work? None: nobody can be asked (tests)
        self.closer_seen: datetime | None = None
        self.closer_beat: datetime | None = None   # the closer's own time of its last heartbeat that we read
        self.raw_fn = raw_fn                   # like bars_fn, in traded prices: our fills are marked with these
        self.raw: dict[datetime, float] = {}   # bar time -> traded close, for the days before today
        self.quote_fn = quote_fn               # symbol -> (bid, ask, the source's own time); only ``exit_mode: stop`` asks
        self.earlier_fn = earlier_fn           # today's entries that earlier runs sent without learning their fate
        self.earlier_read = earlier_fn is None
        self.cfg, self.broker, self.bars_fn, self.log_fn = cfg, broker, bars_fn, log
        self.control_fn = control_fn or (lambda: (True, "no control source"))
        self.now = now_fn or (lambda: datetime.now(timezone.utc))
        self.mono = (lambda: now_fn().timestamp()) if now_fn else _time.monotonic     # real time spent, network included
        if broker is not None:
            broker.mono = self.mono            # requests are timed with the clock that the runner waits by
        self.sleep = sleep_fn
        self.sym = cfg["symbol"]
        self.prefix = cfg.get("client_prefix", "myai-paper")
        self.cap = float(cfg.get("equity_cap", 20_000))
        self.max_notional = float(cfg.get("max_notional", 5_000))
        self.notional_buffer = float(cfg.get("notional_buffer", 0.01))
        self.start_date = date.fromisoformat(cfg.get("start_date", "2026-12-22"))
        self.max_mark_age = timedelta(seconds=cfg.get("max_mark_age_s", 180))
        self.limits = RiskLimits(allow_short=bool(cfg.get("allow_short")))
        self.new_strategy = lambda: STRATEGIES[cfg["strategy"]](allow_short=bool(cfg.get("allow_short")))
        self.strategy = self.new_strategy()
        self.came: dict[datetime, Bar] = {}    # every completed bar as the feed gave it last, the refused ones too
        self.exit_mode = cfg.get("exit_mode", "cancel")
        if self.exit_mode not in ("cancel", "replace", "stop"):
            raise ValueError(f"exit_mode {self.exit_mode!r}")
        self.max_lateness = timedelta(seconds=cfg.get("max_lateness_s", 45))
        self.events: list[dict] = []
        self.bar_delays: list[float] = []
        self.hist: list[Bar] = []              # completed bars, time order (warm-up + live)
        self.last_ts: datetime | None = None   # newest bar received, used or not
        self.filter = BarFilter()
        self.lost: dict[str, datetime] = {}    # entries sent without a usable answer -> when
        self.down_since: datetime | None = None
        self.down_logged = False
        self.blocks: dict[str, bool] = {}      # reasons entries are blocked right now
        self.exit_due: str | None = None       # an exit signal that could not run yet
        self.foreign_strikes = 0
        self.stop_hint: float | None = None    # the signal's stop, if Alpaca shows no leg
        self.planned: dict[str, float] = {}    # position -> the stop price that its signal asked for
        self.settled: dict[str, dict] = {}     # how the orders of the last ``cancel_and_settle`` ended
        self.cancelled: set[str] = set()       # orders whose end this process asked for
        self.safe_at: datetime | None = None   # the last look that showed the position covered, or nothing held
        self.unsure: datetime | None = None    # since when the looks cannot learn for how long the position has been bare
        self.exposed_at: datetime | None = None   # since when the looks come every second
        self.extra_since: datetime | None = None  # since when a second stop has been ending beside the one that covers us
        self.until: datetime | None = None     # a closing must not begin another attempt after this
        self.failed = False
        self._replay: Replay | None = None
        self._flattening = False
        self.warmed = False                    # risk needs the replayed bars; protection does not
        self.exposed = True                    # our position may be without a stop right now; unknown until the first look
        self.close_utc: datetime | None = None
        self.orders_seen: list[dict] | None = None     # the last order history read
        self._executions: tuple | None = None
        self.reads = 0                         # order histories read so far
        self.confirmed: dict[str, int] = {}    # orders of this run that the broker acknowledged, and after which read:
                                               # every later history must show them
        self.restoring: str | None = None      # a new stop that is not confirmed yet
        self.measured: dict[str, tuple] = {}   # position start -> what was logged about its exposure
        self.alive_at: datetime | None = None  # the last mark that this process was running its loop
        self.last_book: Book | None = None     # what the strategy is told while history is unreadable

    def log(self, kind, **kw):
        e = {"t": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": kind, **kw}
        self.events.append(e)
        self.log_fn(json.dumps(e, default=str))

    def _local(self, utc: datetime) -> datetime:
        return utc.astimezone(NY).replace(tzinfo=None)

    def block(self, reason: str, **kw) -> None:
        if reason not in self.blocks:
            self.log("entries_blocked", reason=reason, **kw)
        self.blocks[reason] = True

    def unblock(self, reason: str) -> None:
        if self.blocks.pop(reason, None):
            self.log("entries_unblocked", reason=reason)

    @property
    def entries_blocked(self) -> str | None:
        return next(iter(self.blocks), None)

    # state -------------------------------------------------------------------------
    def book(self) -> Book:
        since = f"{self.start_date}T00:00:00Z"
        orders = self.broker.orders(self.sym, since)
        if self.exit_mode == "stop":
            orders = self.broker.with_replaced(orders)
        ex = self.broker.executions(self.sym, since) if strangers(orders, self.prefix) else None
        b = build_book(orders, self.prefix, self._local(self.now()).date(), ex)
        self.orders_seen = orders
        self.reads += 1
        return b

    def safe_book(self) -> Book | None:
        try:
            b = self.book()
        except Exception as e:                 # never compute risk from a partial history
            self.block("book_unreadable", error=str(e)[:160])
            self.unreached(e)
            return None
        self.unblock("book_unreadable")
        self.last_book = b
        return b

    def guarded(self, fn, *args, **kw):
        """Run one step; whatever it raises, the session goes on protecting the position. An
        unreachable broker blocks entries until it answers; a programming error until a restart."""
        try:
            return fn(*args, **kw)
        except RuntimeError as e:              # BrokerError included
            self.block("broker_unreachable", error=str(e)[:160])
        except Exception as e:
            self.failed = True
            self.block("internal_error")
            self.log("internal_error", step=getattr(fn, "__name__", "?"), error=f"{type(e).__name__}: {e}"[:200])
        return None

    def unreached(self, e: Exception) -> None:
        if not isinstance(e, BrokerError):
            return
        self.down_since = self.down_since or self.now()
        if not self.down_logged and self.now() - self.down_since >= OUTAGE:
            self.down_logged = self.failed = True
            self.log("broker_outage", seconds=round((self.now() - self.down_since).total_seconds()), error=str(e)[:160])

    def reached(self) -> None:
        if self.down_logged:
            self.log("broker_back", seconds=round((self.now() - self.down_since).total_seconds()))
        self.down_since, self.down_logged = None, False

    def settle_lost(self) -> None:
        """Entries whose answer was lost, in this run or an earlier one, of today or a day before. Only
        finding the order settles it (the book then counts it). Not finding it proves nothing, however
        long it takes: entries stay blocked until it is found or the owner starts a ``resume`` run."""
        if not self.earlier_read:
            try:
                found = self.earlier_fn(self._local(self.now()).date())
                for cid in found:
                    self.lost.setdefault(cid, self.now())
                    self.log("order_carried", order=cid)     # so that the next run finds it in this log
                for cid in sorted(getattr(found, "confirmed", ())):      # today's, by earlier runs: the history must show them too
                    self.confirmed.setdefault(cid, self.reads)
                    self.log("order_confirmed", order=cid)
                self.log(run_journal.READ)                   # everything before this log is accounted for in it
                self.earlier_read = True
                self.unblock("earlier_run_unknown")
            except Exception as e:
                self.block("earlier_run_unknown", error=f"{type(e).__name__}: {e}"[:160])
        for cid in list(self.lost):
            try:
                o = self.broker.by_client_id(cid)
            except RuntimeError:
                o = None
            if o is not None:
                del self.lost[cid]
                self.confirmed[cid] = self.reads
                self.log("order_resolved", order=cid, outcome="found", status=o.get("status"))
            else:
                self.block("order_unknown", order=cid)
        if not self.lost:
            self.unblock("order_unknown")

    def own_executions(self, fresh: bool = False) -> dict:
        """Everybody's single executions with exact times. Read again when something of ours has
        filled, every five minutes, and at the end: one whose order the list does not show counts."""
        key = sorted((x["id"], str(x.get("filled_qty"))) for o in self.orders_seen if str(o.get("client_order_id", "")).startswith(self.prefix + "-")
                     for x in (o, *(o.get("legs") or [])) if _filled(x) > EPS)
        if fresh or self._executions is None or self._executions[0] != key or self.now() - self._executions[2] > timedelta(minutes=5):
            got = self.broker.executions(self.sym, f"{self.start_date}T00:00:00Z")
            rows = {i: [(t.replace(tzinfo=NY), q) for t, q, _ in v] for i, v in got.items()}
            if any(abs(sum(abs(q) for _, q in rows.get(i, [])) - _num(n, "filled qty")) > EPS for i, n in key) or exposure.strays(self.orders_seen, rows):
                return rows                    # not complete yet: say so now, ask again next time
            self._executions = (key, rows, self.now())
        return self._executions[1]

    def measure(self, final: bool = False) -> None:
        """Seconds without a working stop, from the broker's records: also for what happened before
        this process started. A breach today blocks entries and fails the job; so does not knowing."""
        try:
            b = self.last_book if self.orders_seen is not None and self.last_book is not None and "book_unreadable" not in self.blocks else None
            if b is not None:
                shown = {str(x.get("client_order_id")) for o in self.orders_seen for x in (o, *(o.get("legs") or []))}
                gone = {c for c, n in self.confirmed.items() if n < self.reads and c not in shown}
                if gone:
                    raise BrokerError(f"the history lacks orders that the broker had confirmed: {', '.join(sorted(gone))[:100]}")
            cuts = [] if b is None else [(ts.replace(tzinfo=NY), q) for ts, q in b.cuts]
            rep = exposure.report(self.orders_seen, self.prefix, self.now(), cuts, self.own_executions(final)) if b is not None else {"status": "unknown", "error": "order history unreadable", "positions": []}
        except Exception as e:
            rep = {"status": "unknown", "error": f"{type(e).__name__}: {e}"[:160], "positions": []}
        if rep["status"] == "unknown":
            self.block("protection_unknown", error=rep["error"])
            if final:
                self.failed = True
                self.log("exposure", status="unknown", error=rep["error"])
            return
        self.unblock("protection_unknown")
        today = self._local(self.now()).date()
        for x in rep["positions"]:
            bad, open_ = x["start"] in rep["breaches"], bool(x.get("still_open"))
            now_ = (bad, open_)
            if self.measured.get(x["start"]) != now_ and (bad or not open_):
                self.log("exposure", status="breach" if bad else "ok", limit_s=exposure.LIMIT_S, **{k: v for k, v in x.items() if k != "seconds"})
            self.measured[x["start"]] = now_
            if bad and (open_ or self._local(exposure.ts(x["end"])).date() == today):
                self.failed = True
                self.block("unprotected_time", no_stop_s=x["no_stop_s"], start=x["start"])

    def cancel(self, order_id: str) -> bool:
        self.cancelled.add(order_id)
        try:
            self.broker.cancel(order_id)
            return True
        except RuntimeError as e:
            self.log("cancel_failed", order=order_id, error=str(e)[:160])
            return False

    def owns(self, b: Book, qty: float) -> bool:
        """Is our book certain, given the broker's position? Yes when they agree, and when the
        difference is exactly others' fills and our quantity is still inside the position."""
        if abs(qty - b.qty) <= EPS:
            return True
        return abs(qty - b.total) <= EPS and (b.qty == 0 or (qty * b.qty > 0 and abs(qty) >= abs(b.qty) - EPS))

    def broker_qty(self) -> tuple[float, dict | None]:
        p = self.broker.position(self.sym)
        q = _num(p["qty"], "position") if p else 0.0          # an answer without a number is not "nothing held"
        return (0.0 if abs(q) < EPS else q), p

    def mark(self, p: dict | None) -> float | None:
        """Price for risk: Alpaca's current price of the position, else the last completed
        bar while it is fresh. A stale price blocks entries."""
        try:
            px = float(p["current_price"]) if p and p.get("current_price") else None
        except (TypeError, ValueError):
            px = None
        age = self._local(self.now()) - (self.hist[-1].ts + timedelta(minutes=1)) if self.hist else None
        fresh = age is not None and age <= self.max_mark_age
        if is_price(px):
            last = self.hist[-1].close if fresh else None
            if last and abs(px / last - 1) > DOUBT:          # the broker's price carries no time: a fresh bar is the only witness
                self.block("price_doubt", broker=px, bar=last)
                try:
                    long = float(p["qty"]) > 0
                except (KeyError, TypeError, ValueError):
                    return px
                return min(px, last) if long else max(px, last)
            self.unblock("price_doubt")
            if fresh or not self.warmed:
                self.unblock("stale_mark")
            else:
                self.block("stale_mark", note="no fresh bar to check the broker's price with")
            return px
        if not self.hist:
            return None
        if not fresh:
            self.block("stale_mark", age_s=round(age.total_seconds()))
        else:
            self.unblock("stale_mark")
        return self.hist[-1].close

    def risk(self, b: Book, mark: float | None) -> tuple[RiskManager, float, float]:
        """(RiskManager after replaying every bar and the current mark, P&L now, P&L at the
        start of today). Incremental: earlier bars are replayed once per run."""
        st = self._replay
        if st is None or b.fills[:st.nf] != st.applied:
            st = Replay(LiveRiskManager(self.limits, self.cap))
        fills = b.fills
        while st.ib < len(self.hist):
            bar = self.hist[st.ib]
            st.ib += 1
            if bar.ts.date() < self.start_date:
                continue
            if bar.ts.date() != st.day:
                st.rm.on_new_day(bar.ts.date(), self.cap + st.pnl)
                st.day, st.day_start_pnl = bar.ts.date(), st.pnl
            end = bar.ts + timedelta(minutes=1)
            while st.nf < len(fills) and fills[st.nf][0] < end:
                _, q, px = fills[st.nf]
                st.cash -= q * px
                st.qty += q
                st.nf += 1
            st.pnl = st.cash + st.qty * self.raw.get(bar.ts, bar.close)
            st.rm.update(self.cap + st.pnl)
        st.applied = list(fills[:st.nf])
        self._replay = st
        rm = copy.copy(st.rm)
        cash, qty, last_px = st.cash, st.qty, None
        for _, q, px in fills[st.nf:]:
            cash -= q * px
            qty += q
            last_px = px
        today = self._local(self.now()).date()
        day_start = st.day_start_pnl
        if st.day != today:
            rm.on_new_day(today, self.cap + st.pnl)
            day_start = st.pnl
        px = mark if mark is not None else (last_px if last_px is not None else (self.hist[-1].close if self.hist else 0.0))
        pnl_now = cash + qty * px
        rm.update(self.cap + pnl_now)
        rm.trades_today = b.trades_today
        return rm, pnl_now, day_start

    def reconcile(self) -> Book | None:
        """Rebuild our book, check it against the broker, keep the position protected and
        inside the limits."""
        b = self.safe_book()
        if b is None:
            return None
        try:
            qty, p = self.broker_qty()
        except RuntimeError as e:
            self.block("broker_unreachable", error=str(e)[:160])
            self.unreached(e)
            return None
        self.unblock("broker_unreachable")
        self.reached()
        self.settle_lost()
        if abs(qty - b.qty) > EPS:
            self.foreign_strikes += 1
            known = self.owns(b, qty)
            if self.foreign_strikes >= 2:      # one mismatch can be a fill in flight
                if "foreign_position" not in self.blocks:
                    self.log("foreign_position", broker_qty=qty, our_qty=b.qty,
                             note="others trade this symbol in the account; " +
                                  ("only our own quantity is managed" if known else "touching nothing"))
                self.block("foreign_position", broker_qty=qty, our_qty=b.qty)
                self.failed = True
            if not known:
                return b
        else:
            self.foreign_strikes = 0
        if b.closed_by_others == self._local(self.now()).date():
            if "closed_by_others" not in self.blocks:
                self.log("closed_by_others", our_qty=b.qty, note="someone closed our position; no entries today")
            self.block("closed_by_others")
        now = self.now()
        for o in b.working_entries(self.prefix):     # an entry still working after a minute is stale
            sub = datetime.fromisoformat(o["submitted_at"].replace("Z", "+00:00"))
            if now - sub > timedelta(seconds=60):
                if self.cancel(o["id"]):
                    self.log("stale_entry_cancelled", order=o["client_order_id"], status=o.get("status"))
        if b.qty == 0:
            self.exposed, self.safe_at = False, self.now()
            self.unblock("price_doubt")              # nothing is held: no price of ours can be wrong or old
            self.unblock("stale_mark")
            for o in b.exits():                      # a stop or target of ours with nothing to protect
                if self.cancel(o["id"]):
                    self.log("dangling_stop_cancelled", order=o.get("client_order_id"))
            return b
        if b.entry_side and b.qty * b.entry_side < 0:
            self.failed = True                       # a stop and an exit both filled
            self.log("position_flipped", qty=b.qty, entry_side=b.entry_side)
            self.block("position_flipped")
            self.flatten("position_flipped")
            return self.safe_book()
        mark = self.mark(p)
        if self.exit_mode == "stop" and not self._flattening and any(str(o.get("client_order_id", "")).startswith(self.prefix + "-x-") for o in b.stops()):
            self.exit_due = self.exit_due or "unfinished_exit"       # a stop on its way out, maybe of a process that died
        if self.ensure_protection(b, mark):
            if b.entry_price and abs(b.qty) * b.entry_price > self.max_notional + 0.01:
                self.log("notional_breach", qty=b.qty, entry_price=b.entry_price,
                         notional=round(abs(b.qty) * b.entry_price, 2), cap=self.max_notional)
                self.flatten("notional_breach")
        return b

    def enforce(self, b: Book | None) -> None:
        """Risk every minute: a breach (now or latched earlier) blocks entries and flattens."""
        self.measure()
        if b is None:
            return
        try:
            _, p = self.broker_qty()
        except RuntimeError:
            p = None
        rm, pnl_now, day_start = self.risk(b, self.mark(p) if b.qty else None)
        if rm.halted or rm.day_halted:
            if "risk_halt" not in self.blocks:
                self.log("risk_halt", pnl_today=round(pnl_now - day_start, 2), pnl_total=round(pnl_now, 2),
                         peak=round(rm.peak - self.cap, 2), drawdown_halt=rm.halted, daily_halt=rm.day_halted)
            self.block("risk_halt")
            if b.qty:
                self.flatten("risk_halt")

    def ensure_protection(self, b: Book, mark: float | None = None) -> bool:
        """One working stop of ours covering exactly the position; replace it if not. If that
        fails: block entries and liquidate. True only when such a stop has been seen working;
        everything else leaves ``exposed`` set, so the next look comes within a second."""
        if not b.qty:
            self.safe_at = self.now()
            return True
        if b.entry_side and b.qty * b.entry_side < 0:
            self.exposed = self.failed = True        # turned: to be closed, never protected
            return False
        need = abs(b.qty)
        side = -1 if b.qty > 0 else 1
        stops = [o for o in b.stops() if _side(o) == side]
        have = sum(_num(o.get("qty") or 0, "stop qty") - _filled(o) for o in stops)
        if b.pending_exit and abs(have - need) >= EPS:
            # An exit of ours is working without a stop behind it. A market order ends by itself; a moved
            # target that filled in part may rest for ever, and nobody else will finish it.
            self.exposed = True
            if not self._flattening and any(o.get("type") == "limit" for o in b.targets()):
                self.flatten("unfinished_exit")
            return False
        wrong = self.wrong_price(b, stops)
        if wrong:
            self.failed = True
            self.log("stop_price_wrong", found=[o.get("stop_price") for o in stops], planned=wrong)
        if abs(have - need) < EPS and not wrong:
            self.extra_since = None
            self.exposed = any(o.get("status") not in STOPPING for o in stops)
            if not self.exposed:
                self.safe_at, self.unsure = self.now(), None
            if not self.exposed and self.restoring:
                self.log("protection_restored", qty=need, order=self.restoring, note="confirmed later")
                self.restoring = None
            return not self.exposed
        self.exposed = True
        good = [o for o in stops if o.get("status") in STOPPING and abs(_num(o.get("qty") or 0, "stop qty") - _filled(o) - need) < EPS and not self.wrong_price(b, [o])]
        if good and len(stops) > 1 and not b.pending_exit:       # one covers it exactly: only the others go, and it keeps working meanwhile
            if self.extra_since is None:
                self.extra_since = self.now()
                self.log("extra_stop_ending", keeps=good[-1].get("client_order_id"), had=have, qty=need)
            long = (self.now() - self.extra_since).total_seconds() > 60
            self.failed = self.failed or long
            for o in stops:
                if o is not good[-1] and (long or o.get("status") != "pending_cancel"):
                    self.cancel(o["id"])
            self.safe_at, self.unsure = self.now(), None
            return True                      # still ``exposed``: looked at again until the others have ended
        why = None if self._flattening else self.not_ours_to_protect(b, have >= need - EPS)
        if why == "unknown":
            self.log("bare_time_unknown", qty=need, note="no stop yet: the closer may be selling; looked at again in seconds")
            return False
        if why:
            self.failed = True
            self.log("protection_not_restored", reason=why, qty=need, note="closed instead: a stop beside somebody else's sale could turn the position round")
            self.flatten(why)
            return False
        price = wrong or (b.last_stop if b.last_stop is not None else self.stop_hint)
        if price is None:
            ref = b.entry_price or mark or (self.hist[-1].close if self.hist else None)
            price = ref * (0.99 if b.qty > 0 else 1.01)
        if stops:                            # wrong size: gone for certain before the new one
            if not self.cancel_and_settle(b.exits()):
                self.log("stop_cancel_pending", note="replacement waits; checked again in seconds")
                return False
            nb = self.safe_book()
            if nb is None or nb.pending_exit or nb.qty * b.qty <= 0 or nb.n_stops != b.n_stops or self.covered(nb):
                return False                 # changed meanwhile, or the other process has placed its stop: the next number would be a second one
            b, need = nb, abs(nb.qty)
        cid, taken = f"{self.prefix}-s-{b.key or 'none'}-{b.n_stops}", False
        try:
            o = self.broker.submit_stop(self.sym, need, side, price, cid)
            taken = True
            self.confirmed[cid] = self.reads
            self.log("order_confirmed", order=cid)
            got = self._wait(o["id"], done=(*STOPPING, *FINAL, "pending_cancel"), seconds=3)
            st = got.get("status")
            if st in ("pending_new", None):    # received, not working yet: no claim before it is confirmed
                self.restoring = cid
                self.log("protection_unconfirmed", order=cid, status=st)
                return False
            if st not in STOPPING or abs(_num(got.get("qty"), "stop qty") - _filled(got) - need) > EPS:
                raise RuntimeError(f"stop order {st}, qty {got.get('qty')}, filled {got.get('filled_qty')}, needed {need:g}")
            self.log("protection_restored", qty=need, stop=round(price, 2), had=have, order=cid)
            self.exposed = False
            return True
        except RuntimeError as e:
            if is_duplicate(e):              # another process restored it with the same id: looked at in seconds
                return False
            nb = None if taken or self._flattening or isinstance(e, BrokerError) else self.safe_book()      # refused, not unanswered or wrong: "insufficient quantity" may mean that a stop of the other process holds the shares
            if nb is not None and (self.covered(nb) or abs(nb.qty - b.qty) > EPS):
                self.log("protected_by_the_other", qty=nb.qty, error=str(e)[:100])
                return False                 # looked at again within a second
            self.failed = True
            self.log("protection_failed", error=str(e)[:160], qty=need)
            self.block("protection_failed")
            if not self._flattening:
                self.flatten("protection_failed")
            else:
                self.log("unprotected_position", qty=b.qty, note="exit and stop both failed; retried every minute")
            return False

    def wrong_price(self, b: Book, stops: list) -> float | None:
        """The price that a stop of ours should have, when one of them has another. The signal's own price is
        known to the process that entered. Without it: a stop more than 10 % from the entry is not ours to trust."""
        plan = self.planned.get(b.key)
        for o in stops:
            if str(o.get("client_order_id", "")).startswith(self.prefix + "-x-"):
                continue                             # our exit, moved through the price on purpose
            at = _num(o.get("stop_price"), "stop price") if o.get("stop_price") is not None else None
            if plan is not None and (at is None or abs(at - plan) > 0.0101):
                return plan
            if plan is None and b.entry_price and (at is None or abs(at / b.entry_price - 1) > 0.10):
                return round(b.entry_price * (0.99 if b.qty > 0 else 1.01), 2)
        return None

    def cancelled_elsewhere(self, b: Book) -> datetime | None:
        """When somebody else last cancelled a stop of this position: an exit was begun, or a better stop is on its way
        (``SETTLE_S``). None: nobody did. Only our own cancel of that very order counts as ours: a cancel of its parent that
        came too late took nothing along."""
        last = None
        for o in self.orders_seen or [] if b.key else []:
            for x in (o, *(o.get("legs") or [])):
                mine = str(o.get("client_order_id", "")) == f"{self.prefix}-e-{b.key}" or str(x.get("client_order_id", "")).startswith(f"{self.prefix}-s-{b.key}-")
                if x is not o and o.get("status") != "filled":
                    continue                     # the sleeping stop of an entry that ended in part: ended with it, not by a seller
                if mine and x.get("type") == "stop" and x.get("status") in ("canceled", "pending_cancel") and x["id"] not in self.cancelled:
                    at = x.get("canceled_at") or x.get("updated_at")
                    at = datetime.fromisoformat(at.replace("Z", "+00:00")) if at else self.now() - timedelta(seconds=SETTLE_S)
                    last = at if last is None else max(last, at)
        return last

    def not_ours_to_protect(self, b: Book, covered: bool = False) -> str | None:
        """Why a bare position must be closed instead of getting a stop, or None. Nobody can look and place
        in one step, so a stop is placed only while no other process of ours can be selling:
        the closer first cancels the stop, and that is visible; or it acts on a position that has been bare
        for 45 s, and we stop placing long before that. ``covered``: a stop works, only its size or price is
        wrong. "unknown": for how long it has been bare cannot be read; after ``UNSURE_S`` it is closed."""
        unsure, self.unsure = self.unsure, None
        now = self._local(self.now())
        if not time(9, 30) <= now.time() < close_time(now.date()):
            return None                              # nobody sells while the market is shut
        gone = self.cancelled_elsewhere(b)
        if gone is not None and -5 < (self.now() - gone).total_seconds() < SETTLE_S:
            return "unknown"                         # the other process may be putting a better one in its place this moment
        why = "stop_cancelled_elsewhere" if gone else None
        if why is None:
            if covered:
                self.safe_at = self.now()
                return None
            if self.safe_at is not None and (self.now() - self.safe_at).total_seconds() <= RESTORE_S:
                return None
            # Not looked at lately, or never by this process: the time since the last look is not the time without a stop.
            # The broker's records tell that one.
            try:
                rep = exposure.report(self.orders_seen, self.prefix, self.now(), [(t.replace(tzinfo=NY), q) for t, q in b.cuts], self.own_executions())
            except RuntimeError:
                rep = {"status": "unknown"}
            if rep["status"] == "unknown":
                self.unsure = unsure or self.now()
                why = "bare_unknown" if (self.now() - self.unsure).total_seconds() >= UNSURE_S else "unknown"
            elif max((x["bare_now_s"] for x in rep["positions"] if x.get("still_open")), default=0.0) > RESTORE_S:
                why = "bare_too_long"
        if why:
            try:
                if self.broker.clock()["is_open"] is False:
                    return None                      # a holiday: nobody sells, and a market order would only wait
            except (RuntimeError, KeyError):
                pass
        return why

    def _wait(self, order_id: str, done=FINAL, seconds: float = 20, part: float | None = None, sent: float | None = None, again: bool = False) -> dict:
        """Poll an order until it is final: every 0.25 s for 3 s (a cancelled stop leaves the
        position bare until we see it), then every second. ``part``: once it has filled in part, wait
        only this much longer, polling fast; less when the broker answers slowly, because the same slow
        requests must still place the stop. Time spent in requests counts; a request that is already
        under way when the time is up can still overrun it (4 s an attempt, three attempts).
        ``sent``: when the order was sent; from then on the part may be bare, and an answer that never
        comes does not stop that clock. ``again``: the order was cancelled, and is cancelled once more every
        second while it still works: an answer that looks like a yes need not come from the broker."""
        cur, t0, asked, spent = {}, self.mono(), 0, 0.0
        first = 0.0 if sent is None else t0 - sent            # how long the sending took
        asked_at, part_at = t0, None
        while True:
            at = self.mono()
            seen = True
            try:
                cur = self.broker.order(order_id)
            except RuntimeError:
                seen = False
            waited = self.mono() - t0
            asked, spent = asked + 1, spent + self.mono() - at
            if cur.get("status") in done or waited >= seconds:
                return cur
            step = 0.25 if waited < 3 or part is not None else 1.0
            if part is not None and (cur.get("status") == "partially_filled" or not seen):
                late = PART_BUDGET_S - first - step - PART_STEPS * max(first, spent / asked)      # the last moment to act, on this clock
                part_at = waited if part_at is None and seen else part_at
                until = min(max(0.0, late), seconds if part_at is None else part_at + part)
                if waited >= until:
                    return cur
                step = min(step, max(0.05, until - waited))
            if again and self.mono() - asked_at >= 1.0:
                self.cancel(order_id)
                asked_at = self.mono()
            self.sleep(min(step, max(0.05, seconds - waited)))

    def cancel_and_settle(self, orders: list, seconds: float = 10) -> bool:
        """Cancel and see each order reach a final state. False when any is still unresolved. How they
        ended is kept in ``settled``."""
        for o in orders:
            self.cancel(o["id"])
        self.settled = {o["id"]: self._wait(o["id"], seconds=seconds, again=True) for o in orders}
        return all(x.get("status") in FINAL for x in self.settled.values())

    # exits ---------------------------------------------------------------------------
    def flatten(self, why: str) -> bool:
        """Close our position with our own market order and confirm it with the broker."""
        if self._flattening:
            return False
        self._flattening = True
        try:
            ok = bool(self.guarded(self._flatten, why))
        finally:
            self._flattening = False
        if not ok:
            self.exit_due = self.exit_due or why   # retried every minute, or every second while exposed
        return ok

    def close_out(self, why: str, until: datetime, pause: float = 5.0) -> bool:
        """Flatten, and keep trying until it is done or time is up. ``pause`` between two rounds of attempts: the closer
        takes a longer one, because the runner may be asking at the same time and the account has 200 requests a minute."""
        self.until = until
        try:
            while self.now() < until:
                if self.flatten(why):
                    return True
                told = getattr(self.broker, "told_off", None)
                self.sleep(max(pause, 15.0) if told is not None and self.mono() - told < 60 else pause)
            return False
        finally:
            self.until = None

    def breath(self) -> None:
        """Between two tries of an exit that got no answer. With the stop gone every second counts, for a while."""
        fast = self.exposed and (self.exposed_at is None or (self.now() - self.exposed_at).total_seconds() < EXPOSED_FAST_S)
        self.sleep(0.4 if fast else 2.0)

    def _flatten(self, why: str) -> bool:
        t0, before, cur, mismatch, moved, refused, near_looks, attempt = self.now(), None, {}, 0, 0, 0, 0, -1
        while attempt + 1 < {"replace": 8, "stop": 10}.get(self.exit_mode, 5) + near_looks:
            attempt += 1
            if self.until is not None and self.now() >= self.until:
                break
            b = self.safe_book()
            if b is None:
                self.breath()
                continue
            try:
                qty, p = self.broker_qty()
            except RuntimeError as e:
                self.log("flatten_retry", reason=why, error=str(e)[:160])
                self.breath()
                continue
            if not self.owns(b, qty):
                mismatch += 1
                if mismatch >= 2:
                    self.failed = True
                    self.block("foreign_position", broker_qty=qty, our_qty=b.qty)
                    self.log("flatten_refused", reason=why, broker_qty=qty, our_qty=b.qty, note="unexplained position")
                    return False
                self.sleep(2)                      # a fill in flight: read again
                continue
            entries = b.working_entries(self.prefix)
            if entries:                            # it could still fill behind our exit
                self.log("entry_cancelled_for_exit", reason=why, count=len(entries))
                if not self.cancel_and_settle(entries):
                    self.sleep(1)
                continue
            before = b.qty if before is None else before
            if b.qty * before < 0 and "position_flipped" not in self.blocks:
                self.failed = True                 # the stop and the exit both filled while we were closing
                self.log("position_flipped", qty=b.qty, before=before)
                self.block("position_flipped")
            if b.qty == 0:
                had = {o["id"]: _filled(o) for o in b.open_ours}
                if not self.cancel_and_settle(b.open_ours):       # a target left behind could open a new position
                    self.log("leftover_order", reason=why, note="flat, but an order of ours is unresolved")
                    continue
                if any(_filled(self.settled[i]) > n + EPS for i, n in had.items()):
                    continue                       # one of them filled while it was cancelled: not flat, look again
                self.exposed = False
                self.exit_due = None
                if before:
                    self.log("flatten", reason=why, qty=before, fill_price=cur.get("filled_avg_price"),
                             seconds=round((self.now() - t0).total_seconds(), 1), attempts=attempt)
                return True
            keep = self.exit_mode == "replace" and b.targets() and self.covered(b)
            if keep and not self.last_resort(why, moved):
                if moved >= EXIT_TRIES:
                    break                          # the stop still covers it: leave it there and try again later
                cur = self.exit_by_replace(b, p, EXIT_PADS[min(moved, len(EXIT_PADS) - 1)], why) or cur
                moved += 1
                continue
            if self.exit_mode == "stop" and any(o.get("status") not in STOPPING for o in b.stops()) and not self.last_resort(why, moved):
                self.exposed = True                # being changed right now: neither protection nor its absence is known
                self.sleep(1)
                moved += 1
                continue
            quote = None
            if self.exit_mode == "stop" and self.movable(b) and not self.triggered(b) and not self.last_resort(why, moved) and moved < EXIT_TRIES:
                looked = self.mono()
                quote = self.fresh_quote()
                if quote is not None and self.mono() - looked > 1.0:      # waiting took long: are they still ours?
                    try:
                        if abs(self.broker_qty()[0] - qty) > EPS:
                            continue
                    except RuntimeError:
                        continue
                if quote is None:                  # no price: the stop stays and works. Without one it goes only at the last resort
                    self.log("exit_price_stale", reason=why, note="no fresh quote: the stop is neither moved nor taken away")
                    moved += why in EMERGENCY      # the owner's order to close now waits only for so many
                    continue
                if self.near(b, quote):
                    if (self.now() - t0).total_seconds() < NEAR_WAIT_S:
                        self.sleep(1)              # it is triggered in a moment, at this price, or the price leaves it
                        near_looks += 1
                        continue
                    # Taking it away would leave the position bare until a market order fills: for certain, each time. That
                    # the broker sells twice when it fills in the moment of the move has not been seen (13 of 13 on
                    # Alpaca paper, 2026-12-24), and the size is checked right after the move.
                    self.log("exit_near_stop", reason=why, note="moved all the same: the size is checked right after")
            if self.exit_mode == "stop" and self.movable(b) and not self.last_resort(why, moved):
                if moved >= EXIT_TRIES:
                    break                          # the stop works: leave it at the price and try again later
                got = self.exit_by_stop(b, quote, STOP_PADS[min(refused, len(STOP_PADS) - 1)], why)
                refused += got == {}
                cur = got or cur
                moved += 1
                continue
            if self.exit_mode == "stop":
                keep = self.movable(b)
            if self.exit_mode != "cancel" and b.exits():
                if keep:
                    self.failed = True
                    self.block("unsafe_exit", why=why)
                self.log("unsafe_exit" if keep else "exit_fallback", reason=why,
                         note="the moved order did not fill and it cannot wait: cancel and market" if keep
                              else "no bracket covers the position any more: cancel and market")
            elif b.pending_exit:
                self.log("flatten_wait", reason=why, note="an exit of ours is already working")
                for _ in range(15):
                    self.sleep(2)
                    nb = self.safe_book()
                    if nb is not None and (nb.qty == 0 or not nb.pending_exit):
                        break
                continue
            stops = b.exits()
            had = {o["id"]: _filled(o) for o in stops}          # what the book already counts
            self.exposed = True
            if stops and not self.cancel_and_settle(stops):
                # The stop may still fill. Sending the exit now could sell twice and reverse us.
                self.log("stop_cancel_pending", reason=why, note="exit not sent while the stop is unresolved")
                continue
            # What is left is known from how the stops ended: their final records say what they still sold.
            # Reading the whole history once more would leave the position bare for one or two requests longer.
            sold = sum(_side(o) * (_filled(self.settled[o["id"]]) - had[o["id"]]) for o in stops)
            left = b.qty + sold
            if abs(left) < EPS or left * b.qty < 0:
                continue
            if stops:
                # Cancelling took time, and with the stop gone the shares were free: somebody else may have sold them.
                # Fewer than expected means that. As many or more (a position that lags behind the fills) does not stop the exit.
                sign = 1 if left > 0 else -1
                try:
                    gone = self.broker_qty()[0] * sign < (qty + sold) * sign - EPS
                except RuntimeError:             # the history shows others' sales too
                    nb = self.safe_book()
                    gone = nb is not None and abs(nb.qty - left) > EPS
                if gone:
                    self.log("flatten_recount", reason=why, expected=qty + sold)
                    continue
            cid = f"{self.prefix}-x-{b.key or 'none'}-{b.n_exits}"
            try:
                o = self.broker.submit_market(self.sym, abs(left), -1 if left > 0 else 1, cid)
                self.confirmed[cid] = self.reads
                self.log("order_confirmed", order=cid)
                cur = self._wait(o["id"])
            except RuntimeError as e:
                if is_duplicate(e):
                    self.log("flatten_dedup", reason=why, order=cid, note="another process sent this exit")
                else:
                    cur = {"status": "error", "error": str(e)[:160]}
                    self.log("flatten_retry", reason=why, order=cid, error=cur["error"])
                    self.breath()
        # could not close: cancel our working exits, then put the protection back. An exit that shares
        # its bracket with a working stop stays: cancelling it would take the stop away too.
        b = self.safe_book()
        if b is not None and not (self.exit_mode == "replace" and b.targets() and self.covered(b)):
            self.cancel_and_settle([o for o in b.open_ours
                                    if str(o.get("client_order_id", "")).startswith(self.prefix + "-x-") and not (self.exit_mode == "stop" and o.get("type") == "stop")])
        self.failed = True
        self.block("exit_failed")
        self.log("flatten_failed", reason=why, left=None if b is None else b.qty, order=cur.get("status"),
                 error=cur.get("error"))
        b = self.safe_book()
        if b is not None and b.qty:
            self.ensure_protection(b)
        return False

    def last_resort(self, why: str, moved: int) -> bool:
        """May an exit take a working stop away? When the close is near, or when the owner ordered
        the position closed now and moving the target did not do it. Both are logged and red."""
        return (self.close_utc is not None and self.now() >= self.close_utc - LAST_RESORT) or (why in EMERGENCY and moved >= EXIT_TRIES)

    def covered(self, b: Book) -> bool:
        """Working stops of the right side for exactly the position."""
        stops = [o for o in b.stops() if _side(o) * b.qty < 0 and o.get("status") in STOPPING]
        return b.qty != 0 and abs(sum(_num(o.get("qty") or 0, "stop qty") - _filled(o) for o in stops) - abs(b.qty)) < EPS

    def movable(self, b: Book) -> bool:
        """One single working stop for exactly the position, and nothing else of ours on its way out."""
        return self.covered(b) and len(b.stops()) == 1 and not [o for o in b.open_ours if o not in b.stops()]

    def triggered(self, b: Book) -> bool:
        s = b.stops()[0]
        return _filled(s) > EPS or s.get("status") == "partially_filled"

    def fresh_quote(self) -> tuple | None:
        """(bid, ask, age in seconds, when it was read) by the source's own time, or None when there is none fresh enough within
        ``QUOTE_WAIT_S``. The position's own price comes without a time: nobody can tell how old it is
        (IEX's last trade was up to 20.6 s old on 2026-12-24). The stop works all the while."""
        t0 = self.mono()
        while self.quote_fn is not None:
            try:
                bid, ask, at = self.quote_fn(self.sym)
                age = (self.now() - at).total_seconds()
                if is_price(bid) and is_price(ask) and bid <= ask <= bid * (1 + MAX_SPREAD) and -1 <= age <= MAX_QUOTE_AGE_S:
                    return bid, ask, age, self.mono()
            except (RuntimeError, OSError, ValueError, TypeError, KeyError):
                pass
            if self.mono() - t0 >= QUOTE_WAIT_S:
                break
            self.sleep(0.5)
        return None

    def near(self, b: Book, quote: tuple) -> bool:
        """Is the untouched stop so close that it could be triggered in the moment it is moved? Only then could a
        broker that gives the new stop the whole size sell too much. The old exit has no such moment: it
        waits for the final count of the cancelled stop, and sells what is left. It costs bare seconds."""
        s, side = b.stops()[0], (1 if b.qty > 0 else -1)
        ref = quote[0] if side > 0 else quote[1]              # the side of the market that would touch it first
        return 0 < (ref - _num(s.get("stop_price"), "stop price")) * side < STOP_GAP * ref

    def exit_by_stop(self, b: Book, quote: tuple | None, pad: float, why: str) -> dict | None:
        """Close by moving the position's own stop through the last price. There is one order all the
        time: it is the protection until it is triggered and the exit from then on, so a lost
        answer, a refusal, a halt or the end of this process leaves the position under a working stop.
        Returns the order as last seen, ``{}`` after a refusal, None when nothing is known."""
        s, side = b.stops()[0], (1 if b.qty > 0 else -1)
        if self.triggered(b):                                 # only time finishes it
            return self._wait(s["id"], seconds=EXIT_WAIT_S)
        ref = quote[0] if side > 0 else quote[1]
        if (ref - _num(s.get("stop_price"), "stop price")) * side <= 0:    # touched: only time finishes it
            return self._wait(s["id"], seconds=EXIT_WAIT_S)
        age = quote[2] + self.mono() - quote[3]                # not when it was read: now, when it is used
        if age > MAX_QUOTE_AGE_S:
            self.log("exit_price_stale", reason=why, price_age_s=round(age, 3), note="it grew old before it was used: read again")
            return None
        cid = f"{self.prefix}-x-{b.key or 'none'}-{b.n_exits}"
        px = (ref if pad < 0 else quote[1] if side > 0 else quote[0]) * (1 + pad * side)      # through the whole spread
        px = round(math.ceil(px * 100 - 1e-6) / 100 if side > 0 and pad >= 0 or side < 0 and pad < 0 else math.floor(px * 100 + 1e-6) / 100, 2)
        try:
            o = self.broker.replace(s["id"], px, cid, "stop_price")
        except RuntimeError as e:
            unknown = isinstance(e, BrokerError)
            self.log("exit_move_failed", reason=why, order=cid, stop=px, error=str(e)[:160], unknown=unknown)
            return None if unknown else {}
        self.confirmed[cid] = self.reads
        self.log("order_confirmed", order=cid)
        # The old stop may have filled in part while it was moved. A new one for more than what is left
        # would turn the position: it goes at once, and the next look starts from what the broker says.
        self.exposed = True                        # until the next look: this one may still find the wrong size
        old, o = self.broker.order(s["id"]), self.broker.order(o["id"])      # what each could still sell: size less all fills it shows
        rest = lambda x: _num(x.get("qty"), "stop qty") - _filled(x)  # noqa: E731
        if rest(o) > rest(old) + EPS or rest(old) > abs(b.qty) + EPS:
            self.log("exit_move_wrong_size", order=cid, qty=o.get("qty"), filled=o.get("filled_qty"), left=rest(old))
            self.exposed = True
            self.cancel_and_settle([o])
            return None
        cur = self._wait(o["id"], seconds=EXIT_WAIT_S)
        avg = _num(cur["filled_avg_price"], "fill price") if cur.get("filled_avg_price") else None
        self.log("exit_moved", reason=why, order=cid, replaces=s["id"], stop=px, ref=ref, price_age_s=round(age, 3), status=cur.get("status"), filled_qty=cur.get("filled_qty"),
                 slippage_bps=None if avg is None else round((ref - avg) * side / ref * 1e4, 2))
        return cur

    def exit_by_replace(self, b: Book, p: dict | None, pad: float, why: str) -> dict | None:
        """Close by moving the bracket's target through the market. Until it begins to fill the stop is
        not touched, so a lost answer, a refusal or the end of this process leaves the position
        protected. At the first partial fill Alpaca cancels the stop: if this process ends then, the
        rest has only the resting exit until the next run. That is why ``replace`` is not approved."""
        side, ref = (1 if b.qty > 0 else -1), self.mark(p)
        if not is_price(ref):
            return None
        cid = f"{self.prefix}-x-{b.key or 'none'}-{b.n_exits}"
        limit = math.floor(ref * (1 - pad) * 100) / 100 if side > 0 else math.ceil(ref * (1 + pad) * 100) / 100
        # Alpaca refuses a target on the far side of the bracket's own stop. One cent before the stop is
        # still through the market for as long as the stop has not been touched.
        for o in b.stops():
            if o.get("stop_price"):
                sp = _num(o["stop_price"], "stop price")
                limit = round(max(limit, sp + 0.01) if side > 0 else min(limit, sp - 0.01), 2)
        old = b.targets()[0]
        at = _num(old.get("limit_price"), "limit price") if old.get("limit_price") else None
        if at is not None and str(old.get("client_order_id", "")).startswith(self.prefix + "-x-") and at * side <= limit * side:
            return self._wait(old["id"], seconds=EXIT_WAIT_S, part=PART_WAIT_S)      # moved this far already: only time can fill it
        try:
            o = self.broker.replace(old["id"], limit, cid)
        except RuntimeError as e:
            self.log("exit_replace_failed", reason=why, order=cid, error=str(e)[:160], unknown=isinstance(e, BrokerError))
            return None
        cur = self._wait(o["id"], seconds=EXIT_WAIT_S, part=PART_WAIT_S)
        self.log("exit_replaced", reason=why, order=cid, limit=limit, ref=ref, status=cur.get("status"),
                 filled_qty=cur.get("filled_qty"))
        return cur

    # entries -------------------------------------------------------------------------
    def act(self, sig: Signal, bar: Bar) -> None:
        closed_at = bar.ts + timedelta(minutes=1)
        late = self._local(self.now()) - closed_at
        if sig.side == 0:                     # exits are never dropped for lateness
            b = self.safe_book()
            if b is None:
                self.exit_due = sig.reason or "signal_exit"
                self.log("exit_deferred", reason=self.exit_due, note="book unreadable; retried every minute")
            elif b.qty:
                self.flatten(sig.reason or "signal_exit")
            return
        if late > self.max_lateness:
            self.log("reject", reason="stale_live", late_s=late.total_seconds(), signal=sig.reason)
            return
        if self.entries_blocked:
            self.log("reject", reason=self.entries_blocked, signal=sig.reason)
            return
        if self.filter.jumped is not None and bar.ts - self.filter.jumped < JUMP_WAIT:
            self.log("reject", reason="price_jumped", signal=sig.reason, note="two bars confirm a jump; more must follow before it is traded")
            return
        slow = self.broker.slow() if hasattr(self.broker, "slow") else None
        if slow:
            self.log("reject", reason="broker_slow", signal=sig.reason, note=slow)
            return
        b = self.safe_book()
        if b is None:
            self.log("reject", reason="book_unreadable", signal=sig.reason)
            return
        try:
            qty_b, p = self.broker_qty()
        except RuntimeError as e:
            self.block("broker_unreachable", error=str(e)[:160])
            self.log("reject", reason="broker_unreachable", signal=sig.reason)
            return
        if abs(qty_b - b.qty) > EPS:
            self.log("reject", reason="position_mismatch", signal=sig.reason)
            return
        rm, pnl_now, _ = self.risk(b, self.mark(p) if b.qty else None)
        if rm.halted or rm.day_halted:
            self.block("risk_halt")
            self.log("reject", reason="risk_halt", signal=sig.reason)
            return
        pos = {self.sym: Position(self.sym, b.qty, b.entry_price or bar.close, b.last_stop or bar.close,
                                  None, bar.ts, 0.0, "book")} if b.qty else {}
        equity = self.cap + pnl_now
        qty, why = rm.size(sig, bar.close, equity, pos, {self.sym: bar.close}, closed_at, bar.ts,
                           getattr(self.strategy, "max_signal_age", None))
        qty = min(qty, math.floor(self.max_notional / (bar.close * (1 + self.notional_buffer)))) if qty else 0
        if not qty:
            self.log("reject", reason=why if why != "ok" else "notional_cap", signal=sig.reason)
            return
        slow = self.broker.slow() if hasattr(self.broker, "slow") else None       # once more: the looks since then count too
        if slow or not self.closer_ready():
            self.log("reject", reason="broker_slow" if slow else "closer_not_proven", signal=sig.reason, **({"note": slow} if slow else {}))
            return
        late = self._local(self.now()) - closed_at      # the questions since the first look took time as well
        if late > self.max_lateness:
            self.log("reject", reason="stale_live", late_s=late.total_seconds(), signal=sig.reason)
            return
        t0 = self.now()
        self.stop_hint, self.safe_at = sig.stop, t0
        cid = f"{self.prefix}-e-{bar.ts:%Y%m%d%H%M}{'L' if sig.side > 0 else 'S'}"
        self.planned[cid[len(self.prefix) + 3:]] = round(sig.stop, 2)
        self.log("entry_sending", order=cid)  # before the request: a run that dies here leaves a trace
        self.exposed = True                   # until a look at the broker has shown the stop: a failed look is repeated in a second
        self.exposed_at, sent = None, self.mono()
        try:
            if self.exit_mode == "replace":
                far = round(bar.close * (1 + FAR_TARGET * sig.side), 2)
                o = self.broker.submit_entry(self.sym, qty, sig.side, sig.stop, cid, far)
            else:
                o = self.broker.submit_entry(self.sym, qty, sig.side, sig.stop, cid)
        except RuntimeError as e:
            self.log("entry_error", order=cid, error=str(e)[:160], duplicate=is_duplicate(e), unknown=isinstance(e, BrokerError))
            if isinstance(e, BrokerError):     # it may have arrived: no other entry until we know
                self.lost[cid] = self.now()
                self.block("order_unknown", order=cid)
            self.reconcile()
            return
        self.confirmed[cid] = self.reads
        self.log("order_confirmed", order=cid)
        cur = self._wait(o["id"], part=PART_WAIT_S, sent=sent)
        status = cur.get("status")
        if status != "filled":                # partial or still working: stop the remainder
            self.cancel(o["id"])
            cur = self._wait(o["id"], seconds=10, again=True) or cur
            self.cover_part(cur, sig, cid)
        px = float(cur["filled_avg_price"]) if cur.get("filled_avg_price") else None
        filled = _filled(cur)
        self.log("entry", side=sig.side, qty=qty, filled_qty=filled, status=status, signal_close=bar.close,
                 stop=round(sig.stop, 2), reason=sig.reason, fill_price=px, order=cid,
                 notional=None if px is None else round(filled * px, 2),
                 slippage_bps_vs_signal_close=None if px is None else round((px - bar.close) / bar.close * 1e4 * sig.side, 2),
                 late_s=round(late.total_seconds(), 1), fill_s=round((self.now() - t0).total_seconds(), 1))
        self.reconcile()                      # exact protection and the cap, for what actually filled
        # The size was computed for the last close. What the real fill risks to the stop is known only now.
        risk = 0.0 if px is None else (px - sig.stop) * sig.side * filled
        allowed = equity * self.limits.risk_per_trade * RISK_SLACK
        if px is not None and filled > EPS and (risk > allowed or (px - sig.stop) * sig.side <= 0):
            self.log("risk_after_fill", risk=round(risk, 2), allowed=round(allowed, 2), fill_price=px, stop=round(sig.stop, 2))
            self.flatten("risk_after_fill")

    def cover_part(self, entry: dict, sig: Signal, cid: str) -> None:
        """A stop for the part of an entry that filled, with only the position asked in between: the entry
        has ended, so its count is final. Its own stop, for the whole size, must have ended first. The id is
        the one that ``ensure_protection`` would use: whoever comes second is refused. Whatever fails or
        stays unclear here, the look at the broker right after it decides as always."""
        n = _filled(entry)
        if entry.get("status") not in FINAL or entry.get("status") == "filled" or n < EPS:
            return
        try:
            for x in entry.get("legs") or []:
                if _filled(x) > EPS or x.get("status") not in FINAL and not self.cancel(x["id"]):
                    return
            # It sleeps, and with its entry ended it never wakes: nobody waits for its end. If it sold something all
            # the same, the position, asked for after that, is smaller.
            # Somebody may have closed it meanwhile (the closer, the owner): a stop for shares that are gone
            # could open a position the other way.
            for i in range(3):
                try:
                    held = self.broker_qty()[0]
                    break
                except RuntimeError:
                    if i == 2:
                        raise
            if held * sig.side < n - EPS:
                self.log("part_gone", order=cid, qty=n)
                return
            sid = f"{self.prefix}-s-{cid[len(self.prefix) + 3:]}-0"
            o = self.broker.submit_stop(self.sym, n, -sig.side, sig.stop, sid)
            self.confirmed[sid] = self.reads
            self.log("order_confirmed", order=sid)
            working = o.get("status") in STOPPING             # received is not working: the look that follows confirms it
            self.log("part_covered" if working else "part_stop_sent", order=sid, qty=n, stop=round(sig.stop, 2))
        except RuntimeError as e:
            self.log("part_cover_failed", order=cid, error=str(e)[:160], duplicate=is_duplicate(e))

    # bars and session ----------------------------------------------------------------
    def on_bar(self, bar: Bar, live: bool, b: Book | None = None) -> None:
        pos = None
        b = b if b is not None else (self.last_book if live else None)
        if live and b is not None and b.qty:
            pos = Position(self.sym, b.qty, b.entry_price or bar.close, b.last_stop or bar.close,
                           None, bar.ts, 0.0, "book")
        sigs = [s for s in self.strategy.on_bar(bar, pos) or [] if s.symbol == self.sym]
        if not live:
            return                                   # warm-up replay: state only, never orders
        for sig in sigs:
            self.act(sig, bar)

    def control(self) -> bool:
        """False = emergency stop now. Unreadable control blocks entries, never exits."""
        try:
            allowed, reason = self.control_fn()
        except Exception as e:
            self.block("control_unreadable", error=str(e)[:160])
            return True
        self.unblock("control_unreadable")
        self.look_for_the_closer()
        if not allowed:
            self.log("emergency_stop", reason=reason)
            self.close_out("emergency_stop", self.now() + timedelta(minutes=10))
            return False
        return True

    def look_for_the_closer(self) -> None:
        """No entry unless the independent closer is at work: it closes what this process leaves behind when
        it dies. One failed answer of GitHub is forgiven for three minutes, an absence is not."""
        if self.closer_fn is None:
            return
        try:
            here, error = self.closer_fn(), None
        except Exception as e:
            here, error = None, f"{type(e).__name__}: {e}"[:160]
        if here:
            self.closer_seen = self.now()
            self.closer_beat = here if isinstance(here, datetime) else self.closer_seen
            self.unblock("closer_absent")
        elif here is False or self.closer_seen is None or self.now() - self.closer_seen > timedelta(minutes=3):
            self.block("closer_absent", error=error)

    def closer_ready(self) -> bool:
        """Right before an entry, not a minute earlier: the closer itself said within ``CLOSER_PULSE_S`` that its loop turns
        and that it sees the broker. If what we have is older, it is asked for once more; no answer is a no here."""
        if self.closer_fn is None:
            return True
        fresh = lambda: self.closer_beat is not None and -5 <= (self.now() - self.closer_beat).total_seconds() < CLOSER_PULSE_S  # noqa: E731
        if not fresh():
            self.look_for_the_closer()
        return fresh() and "closer_absent" not in self.blocks

    def minute(self) -> Book | None:
        """Every minute, bars or not: book, protection, risk, a deferred exit."""
        b = self.protect()
        self.enforce(b)
        return self.safe_book() if b is not None else None

    def protect(self) -> Book | None:
        """Protection and a deferred exit: everything that needs no market data."""
        b = self.reconcile()
        if self.exit_due and b is not None:
            if b.qty:
                self.flatten(self.exit_due)
                b = self.safe_book()
            else:
                self.exit_due = None
        return b

    def delay_stats(self) -> dict:
        d = sorted(self.bar_delays)
        if not d:
            return {"bars_live": 0}
        q = lambda p: d[min(len(d) - 1, int(p * len(d)))]
        return {"bars_live": len(d), "bar_delay_s_p50": q(.5), "bar_delay_s_p90": q(.9), "bar_delay_s_max": d[-1],
                "bars_over_45s": sum(x > 45 for x in d)}

    def load_raw(self, bars: list[Bar], now_utc: datetime) -> None:
        """Fills are in the prices of their day, but the feed divides older bars by every later split
        and dividend: after a 2:1 split our past positions would look half lost and latch the
        drawdown halt. A bar without its traded price is an incomplete answer."""
        today = self._local(now_utc).date()
        past = [b.ts for b in bars if self.start_date <= b.ts.date() < today]
        if self.raw_fn is None or not past:
            return
        first = datetime.combine(self.start_date, datetime.min.time()).replace(tzinfo=NY).astimezone(timezone.utc)
        raw = {b.ts: b.close for b in self.raw_fn(self.sym, first, now_utc) if b.ts.date() < today}
        gone = [t for t in past if not is_price(raw.get(t))]
        if gone:
            raise RuntimeError(f"{len(gone)} of {len(past)} bars have no traded price, first {gone[0]}")
        self.raw = raw

    def warm_up(self, now_utc: datetime) -> None:
        back = now_utc - timedelta(days=int(self.cfg.get("warmup_days", 35)))
        first = datetime.combine(self.start_date, datetime.min.time()).replace(tzinfo=NY).astimezone(timezone.utc)
        bars = self.bars_fn(self.sym, min(back, first), now_utc)
        cut = self._local(now_utc)
        self.filter, self.strategy = BarFilter(), self.new_strategy()
        done = []
        self.came = {b.ts: b for b in bars if b.ts + timedelta(minutes=1) <= cut}
        for b in sorted(self.came.values(), key=lambda b: b.ts):
            done += self.filter.take(b, cut)
        self.load_raw(done, now_utc)             # before the strategy sees a bar: a failure repeats all of this
        if self.filter.dropped:
            self.log("bars_dropped", count=len(self.filter.dropped),
                     newest=[f"{t} {why}" for t, why in self.filter.dropped[-5:]])
        for b in done:
            self.on_bar(b, live=False)
        self.hist = done
        self._replay = None
        self.warmed = True
        self.last_ts = done[-1].ts if done else None
        self.log("warm_up", bars=len(done), sessions=len({b.ts.date() for b in done}),
                 last=str(self.last_ts) if self.last_ts else None)

    def corrected(self, new: list[Bar], cut: datetime) -> bool:
        """The feed changed a minute that we had already used (a late trade), or sent one that was missing. The state of
        the strategy is computed again from all the bars. What was decided then was decided with what was known then:
        nothing is sent for it now, and the next check sees the right day. What the strategy has not seen yet (a minute that
        was held or refused) is not replayed: it is judged live, or its signal would be used up unseen."""
        late = [b for b in new if self.last_ts is not None and b.ts <= self.last_ts and b != self.came.get(b.ts)]
        if not late:
            return False
        self.log("bar_corrected", count=len(late), bars=[str(b.ts) for b in late[:5]], new=sum(b.ts not in self.came for b in late))
        came, used = {**self.came, **{b.ts: b for b in late}}, self.hist[-1].ts if self.hist else self.last_ts
        flt, strategy, done = BarFilter(), self.new_strategy(), []
        for b in sorted((b for b in came.values() if b.ts <= used), key=lambda b: b.ts):
            good = flt.take(b, cut)
            done += good
            for x in good:
                strategy.on_bar(x, None)
        if not done or done[-1].ts != used:
            self.came = came                     # as corrected, the last minute used is impossible: its check would come twice
            self.log("bar_correction_refused", last_used=str(used))
            return False
        self.came = {t: b for t, b in came.items() if t <= used}
        self.filter, self.strategy, self.hist, self._replay, self.last_ts = flt, strategy, done, None, used
        return True

    def persist(self, fn, what: str, until: datetime, protect: bool = True):
        """Retry a start-up read, keeping the position protected meanwhile. None when time is up."""
        while True:
            try:
                out = fn()
                self.unblock(f"{what}_unreadable")
                return out
            except Exception as e:
                self.block(f"{what}_unreadable", error=f"{type(e).__name__}: {e}"[:160])
            if self.now() >= until:
                return None
            self.sleep(10)
            if protect:
                self.guarded(self.protect)

    def beat(self) -> None:
        """The runner's heartbeat (E4): the log proves that the loop was turning. ``session.py``
        reads the silences. Nothing else depends on it."""
        if self.alive_at is None or self.now() - self.alive_at >= BEAT:
            self.alive_at = self.now()
            self.log("alive")

    def pause(self, seconds: float) -> None:
        """Sleep, but look every second while the position may be without a stop, later every 5 s."""
        end = self.now() + timedelta(seconds=seconds)
        while self.exposed and self.now() < end:
            self.exposed_at = self.exposed_at or self.now()
            fast = (self.now() - self.exposed_at).total_seconds() < EXPOSED_FAST_S
            self.sleep(min(EXPOSED_LOOK_S if fast else 5.0, max(0.1, (end - self.now()).total_seconds())))
            self.guarded(self.minute)
            self.beat()
        if not self.exposed:
            self.exposed_at = None
        while (left := (end - self.now()).total_seconds()) > 0:
            self.sleep(min(left, 5.0))
            self.beat()

    @staticmethod
    def between_checks(at: datetime) -> datetime:
        """The first moment from ``at`` on when the next run may take over: the strategy decides at every full and half
        hour, and a run that starts in between would only read that bar as history (an exit at 11:00 came at 11:30)."""
        past = (at.minute % 30) * 60 + at.second + at.microsecond / 1e6
        late, early = 90, 26 * 60                    # the bar of the check has come and been acted on; time for the next run to start
        return at if late <= past < early else at + timedelta(seconds=(late - past) if past < late else 1800 + late - past)

    def run(self, max_minutes: float = 340, whole: bool = False) -> list[dict]:
        if self.cfg.get("enabled") is not True:
            self.log("disabled")
            b = self.guarded(self.reconcile)       # switched off, but never leaves a position bare
            for _ in range(12):
                if not self.exposed:
                    break
                self.sleep(5)
                b = self.guarded(self.reconcile)
            if b is not None and b.qty:
                self.failed = True
                self.log("leftover_position", qty=b.qty, note="disabled with an open position; run flatten")
            return self.events
        start = self.now()
        deadline = start + timedelta(minutes=max_minutes)
        if whole:                                  # a real session: up to 5.5 minutes longer, inside the job's own limit
            deadline = self.between_checks(deadline)
        b = self.guarded(self.reconcile)           # protection first: needs no market data
        a = self.persist(self.broker.account, "account", deadline)
        if a is None:
            self.failed = True
            return self.events
        self.log("account", status=a.get("status"), shorting=a.get("shorting_enabled"),
                 trading_blocked=a.get("trading_blocked"))
        if a.get("trading_blocked") or a.get("account_blocked"):
            self.failed = True                     # nothing can be sent, not even an exit: the owner must know
            self.log("account_blocked", note="the broker takes no orders from this account")
            if b is None or b.qty:
                self.log("leftover_position", qty=None if b is None else b.qty,
                         note="only a stop that is already at the broker protects it" if b is not None else "book unreadable: position unknown")
            return self.events
        clock = self.persist(self.broker.clock, "clock", deadline)
        if clock is None:
            self.failed = True
            return self.events
        if not clock["is_open"]:
            wait = (datetime.fromisoformat(clock["next_open"]) - self.now()).total_seconds()
            if wait > 70 * 60:
                self.log("closed", next_open=clock["next_open"])
                b = self.guarded(self.reconcile)
                if b is None or b.qty:
                    self.failed = True             # a red job, not a quiet success
                    self.log("leftover_position", qty=None if b is None else b.qty,
                             note="position held while the market is closed; closed at the next session"
                                  if b is not None else "book unreadable: position unknown")
                return self.events
            self.log("wait_open", seconds=round(wait))
            self.sleep(max(0, wait) + 5)
            clock = self.persist(self.broker.clock, "clock", deadline)
            if clock is None:
                self.failed = True
                return self.events
        close_utc = datetime.fromisoformat(clock["next_close"]).astimezone(timezone.utc)
        self.close_utc = close_utc
        flat_at = close_utc - timedelta(minutes=5)
        if not self.control():
            return self.events
        b = self.guarded(self.reconcile)
        if b is not None and b.qty and b.entry_day and b.entry_day < self._local(self.now()).date():
            self.failed = True
            self.log("leftover_position", qty=b.qty, note="held overnight; closing now")
            self.close_out("overnight_leftover", self.now() + timedelta(minutes=10))
        self.persist(lambda: self.warm_up(self.now()) or True, "warm_up", min(flat_at, deadline))
        b = self.guarded(self.minute) if self.warmed else self.guarded(self.reconcile)
        if b is not None and self.warmed:
            rm, pnl_now, day_start = self.risk(b, self.hist[-1].close if self.hist else None)
            self.log("book", qty=b.qty, pnl_today=round(pnl_now - day_start, 2), pnl_total=round(pnl_now, 2),
                     peak=round(rm.peak - self.cap, 2), trades_today=b.trades_today,
                     halted=rm.halted or rm.day_halted)
        today_open = datetime.combine(self._local(self.now()).date(), datetime.min.time()).replace(hour=9, minute=30)
        while True:
            now = self.now()
            self.beat()
            if now >= flat_at:
                self.close_out("end_of_day", close_utc - timedelta(seconds=15))
                b = self.safe_book()
                self.measure(final=True)
                self.log("session_end", trades_today=None if b is None else b.trades_today,
                         blocked=list(self.blocks), **self.delay_stats())
                break
            if now >= deadline:
                self.measure(final=True)
                self.log("handoff", note="next run continues; server-side stop protects any position",
                         **self.delay_stats())
                break
            if not self.control():
                break
            # From 2 s past the minute, poll every 4 s until the bar that just closed arrives
            # (or 40 s pass: IEX has no bar for a minute without IEX trades).
            boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            self.pause(max(0.0, (boundary + timedelta(seconds=2) - now).total_seconds()))
            want = self._local(boundary) - timedelta(minutes=1)
            got_any = False
            while True:
                now = self.now()
                since = max(today_open, self.last_ts - LATE_BARS if self.last_ts else today_open)       # the last minutes again: they may have been corrected
                try:
                    new = self.bars_fn(self.sym, (since.replace(tzinfo=NY)).astimezone(timezone.utc), now)
                except Exception as e:   # a failed read is retried; the stop order still protects
                    new = []
                    self.log("data_error", error=str(e)[:200])
                cut = self._local(now)
                if any((self.last_ts is None or x.ts > self.last_ts) and x.ts + timedelta(minutes=1) <= cut for x in new):
                    self.guarded(self.corrected, new, cut)         # before the new bar is judged; when it fails, the old state stays
                fresh = [x for x in sorted(new, key=lambda x: x.ts)
                         if (self.last_ts is None or x.ts > self.last_ts) and x.ts + timedelta(minutes=1) <= cut]
                if fresh:
                    got_any = True
                    good, seen, cuts = [], len(self.filter.dropped), len(self.filter.cut)
                    for x in fresh:
                        self.came[x.ts] = x
                        self.bar_delays.append(round((cut - (x.ts + timedelta(minutes=1))).total_seconds(), 1))
                        self.last_ts = x.ts
                        good += self.filter.take(x, cut)
                    for ts, why in self.filter.dropped[seen:]:
                        self.log("bar_dropped", bar=str(ts), reason=why)
                    for ts, side, was, used in self.filter.cut[cuts:]:
                        self.log("wick_cut", bar=str(ts), side=side, was=was, used=round(used, 4))
                    if self.filter.held is not None:
                        self.log("bar_held", bar=str(self.filter.held.ts), close=self.filter.held.close,
                                 note="extreme move: used only if the next bar confirms it")
                    self.hist += good
                    b = self.guarded(self.minute)
                    for x in good:
                        self.guarded(self.on_bar, x, live=True, b=b)
                        b = self.safe_book()
                if any(x.ts >= want for x in fresh) or now >= min(boundary + timedelta(seconds=40), flat_at, deadline):
                    break
                self.pause(4)
            if not got_any:
                self.guarded(self.minute)              # no bar this minute: still protect and enforce risk
        return self.events


def at_work(repo: str, token: str, workflow: str, sure: bool, http=_http, now=None) -> datetime | bool:
    """Is a run of that workflow at work? "in progress" says only that GitHub has not ended the job: a hung one
    looks the same. So its heartbeat (``pulse.py``) is asked for too. A run whose loop is reported stuck, or
    whose heartbeat is older than ``CLOSER_PULSE_S`` (three times ``PULSE_S`` without ``sure``), does not work, nor does one that says "blind". One without any heartbeat: with ``sure`` (may we
    rely on it?) it does not count, however new it is; without (is it proved to be absent?) it counts.
    The answer is the time of that heartbeat, or True when there is none to go by. Raises when GitHub does not say."""
    h, now = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}, now or datetime.now(timezone.utc)
    status, data = http("GET", f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?status=in_progress&per_page=20", h, None)
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("workflow_runs"), list):
        raise RuntimeError(f"runs of {workflow} -> {status}")
    for r in data["workflow_runs"]:
        if r.get("display_title") in ("flatten", "resume", "broker-check"):
            continue
        status, rows = http("GET", f"https://api.github.com/repos/{repo}/commits/{r['head_sha']}/statuses?per_page=100", h, None)
        if status != 200 or not isinstance(rows, list):
            raise RuntimeError(f"heartbeat of {workflow} -> {status}")
        words = [(*x["description"].split(" ", 1), x.get("created_at")) for x in rows if x.get("context") == f"pulse/{workflow.removesuffix('.yml')}/{r['id']}" and x["description"].count(" ") == 1]
        # Both the job's own clock and GitHub's (when it received the word): a clock that is ahead keeps nobody alive.
        words = words[::-1]                  # GitHub lists the newest first; of two in one second the later one counts
        beats = sorted(((min(datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (own, got or own)), w) for w, own, got in words), key=lambda x: x[0])
        if beats:                          # an old one may mean only that the heartbeat could not be written: no proof of absence for longer
            if beats[-1][1] == "alive" and (now - beats[-1][0]).total_seconds() < (CLOSER_PULSE_S if sure else 3 * PULSE_S):
                return beats[-1][0]
        elif not sure:
            return True
    return False


def broker_check(broker: AlpacaPaper, symbol: str, price: float, log=print, sleep=_time.sleep) -> bool:
    """While the market is closed: send a 1-share OTO buy with a stop far below, confirm Alpaca
    accepted it with a working stop leg, cancel it, and confirm nothing is left. Nothing fills,
    because a closed market only queues the order."""
    if broker.clock()["is_open"]:
        log(json.dumps({"kind": "broker_check", "skipped": "market open"}))
        return True
    cid = f"myai-check-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    o = broker.submit_entry(symbol, 1, 1, round(price * 0.9, 2), cid)
    cur = broker.order(o["id"])
    legs = cur.get("legs") or []
    ok_leg = any(l.get("type") == "stop" for l in legs)
    dup = None                       # the same client id again must be refused (race-safe exits)
    try:
        extra = broker.submit_entry(symbol, 1, 1, round(price * 0.9, 2), cid)
        broker.cancel(extra["id"])
        dup = "accepted"
    except RuntimeError as e:
        dup = "refused" if is_duplicate(e) else f"other error: {str(e)[:120]}"
    broker.cancel(o["id"])
    status = None
    for _ in range(10):
        sleep(1)
        status = broker.order(o["id"]).get("status")
        if status == "canceled":
            break
    pos = broker.position(symbol)
    ok = ok_leg and status == "canceled" and not pos and dup == "refused"
    log(json.dumps({"kind": "broker_check", "accepted_status": cur.get("status"), "order_class": cur.get("order_class"),
                    "duplicate_client_id": dup,
                    "stop_leg": [{k: l.get(k) for k in ("type", "stop_price", "status")} for l in legs],
                    "after_cancel": status, "position": bool(pos), "ok": ok}))
    return ok


def settle_with_broker(r: Runner) -> bool:
    """The owner's ``resume``: every unknown entry is looked up at the broker before it may be forgotten.
    Found and finished: the book counts it. Not found and its day is over: a day order can no longer
    arrive, so it is closed. Still working, not found today, a position that does not match our book,
    or a broker that cannot be read: nothing is forgotten."""
    today, note = r._local(r.now()).date(), None
    try:
        ids = r.earlier_fn(today) if r.earlier_fn else set()
    except run_journal.Broken as e:                # logs are missing: the broker's own state must be clean
        ids, note = e.known, str(e)
    except Exception as e:
        r.log("journal_unreadable", error=f"{type(e).__name__}: {e}"[:160])
        return False
    try:
        b = r.book()
        qty, _ = r.broker_qty()
        clean = b.qty == 0 and not b.open_ours and qty == 0
        if note and not clean:
            r.log("journal_unreadable", error=note, note="and the broker still shows a position or an order of ours")
            return False
        left, match = set(), abs(qty - b.qty) < EPS
        if ids and not match:
            r.log("resume_refused", broker_qty=qty, our_qty=b.qty, note="the position does not match our book")
        for cid in sorted(ids):
            o = r.broker.by_client_id(cid)
            if not match or (o is not None and o.get("status") not in FINAL):
                left.add(cid)
                r.log("order_carried", order=cid, status=None if o is None else o.get("status"))
            elif o is not None:
                r.log("order_resolved", order=cid, outcome="found", status=o.get("status"))
            elif cid.split("-e-")[-1][:8] < f"{today:%Y%m%d}" and r.exit_mode == "cancel":
                r.log("order_closed", order=cid, note="not at the broker and its day is over; closed by the owner's resume")
            else:
                left.add(cid)
                r.log("order_carried", order=cid)
    except RuntimeError as e:
        r.log("journal_unreadable", error=str(e)[:160])
        return False
    for cid in sorted(getattr(ids, "confirmed", ())):
        r.log("order_confirmed", order=cid)
    if note:
        r.log("journal_reset", note=note)
    r.log(run_journal.READ)
    return not left


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "paper.json"))
    ap.add_argument("--max-minutes", type=float, default=340)
    ap.add_argument("--log", default="paper-log.jsonl")
    ap.add_argument("--action", choices=["run", "flatten", "resume", "broker-check"], default="run")
    ap.add_argument("--without-control", action="store_true", help="outside GitHub: no emergency stop and no closer to ask for")
    a = ap.parse_args(argv)
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    if cfg.get("exit_mode", "cancel") != "cancel":
        raise SystemExit("exit_mode has no approval of its own but for cancel yet (room thread plan-16)")
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret)          # refuses anything but paper, before any request
    out = open(a.log, "a", encoding="utf-8")

    def log(line):
        public.show(line)
        out.write(line + "\n")
        out.flush()

    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if a.action == "run" and not (repo and token) and not a.without_control:
        raise SystemExit("no GITHUB_REPOSITORY and GITHUB_TOKEN: nobody could stop this session. --without-control starts it all the same")
    seen: dict = {}
    control = (lambda: github_control(repo, token, memory=seen, own=int(os.environ.get("GITHUB_RUN_NUMBER") or 0))) if repo and token else None
    bars = lambda s, start, end: live_bars(s, start, end, key, secret, getter=_bars_http)
    closer = (lambda: at_work(repo, token, "paper-closer.yml", True)) if repo and token else None
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    def earlier(day):
        sealed.log_key()                       # no key: this log could not be kept, so nothing may be entered (it blocks, it does not end the session)
        return run_journal.unresolved(repo, token, run_id, day, attempt=int(os.environ.get("GITHUB_RUN_ATTEMPT") or 1))
    earlier = earlier if repo and token else None
    raw = lambda s, start, end: live_bars(s, start, end, key, secret, getter=_bars_http, raw=True)
    beat = pulse.Pulse("paper-trading")            # what the watchdog outside can read of a running job
    if a.action == "run":
        beat.start()
    r = Runner(cfg, broker, bars, sleep_fn=beat.sleep, log=log, control_fn=control, earlier_fn=earlier, raw_fn=raw, closer_fn=closer, quote_fn=lambda s: iex_quote(s, key, secret))
    code = 0
    try:
        if a.action == "broker-check":
            now = datetime.now(timezone.utc)
            last = bars(cfg["symbol"], now - timedelta(days=5), now)[-1].close
            code = 0 if broker_check(broker, cfg["symbol"], last, log=log) else 1
            bk = r.book()                     # real, paginated order history -> the bot's own book
            r.hist = bars(cfg["symbol"], now - timedelta(days=5), now)
            r.load_raw(r.hist, now)
            rm, pnl_now, day_start = r.risk(bk, last)
            r.log("book_check", qty=bk.qty, pnl_total=round(pnl_now, 2), trades_today=bk.trades_today,
                  open_ours=len(bk.open_ours), broker_qty=r.broker_qty()[0], halted=rm.halted or rm.day_halted)
            try:
                r.log("control_check", result=list(r.control_fn()))
            except Exception as e:
                r.log("control_check", error=str(e)[:160])
                code = 1
        elif a.action == "flatten":     # this run's title ("flatten") also blocks entries until a resume
            r.log("manual_flatten")
            code = 0 if r.close_out("manual_emergency", r.now() + timedelta(minutes=5)) else 1
        elif a.action == "resume":
            code = 0 if settle_with_broker(r) else 1
            r.log("resume", note="entries allowed again if enabled is true on main" if not code
                  else "unknown entries remain: they go on blocking")
        else:
            r.run(a.max_minutes, whole=True)
            code = 1 if r.failed else 0
    finally:
        beat.stop()
        out.close()
        step = os.environ.get("GITHUB_STEP_SUMMARY")
        if step:
            with open(step, "a", encoding="utf-8") as f:
                f.write(f"### Paper {cfg['symbol']} ({cfg['strategy']}) — {a.action}\n\n")
                for e in public.lines(r.events) if public.on_github() else r.events:
                    if e["kind"] not in ("warm_up", "alive"):
                        f.write(f"- `{e['t']}` {e['kind']} " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("t", "kind")) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
