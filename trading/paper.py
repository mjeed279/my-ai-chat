"""Paper-only executor: run a strategy on live free IEX minute bars and send its orders
to the Alpaca *paper* account. Owner-approved on 2026-12-21 as an execution measurement
(real fills, slippage, data delay), not as proof of an edge: the strategy has none yet.

The paper account is shared with other tools, so the bot only ever counts, cancels or
closes what it owns: orders whose client id starts with ``client_prefix`` and the stop
legs of those orders (same Alpaca ``group_id``). Its state (P&L today, peak, drawdown,
trades today, position) is rebuilt every minute from those orders, so it survives
restarts, hand-offs between runs and days without any extra storage.

Safety, all in code:
- ``assert_paper`` refuses any endpoint but paper-api.alpaca.markets and any key not
  starting with PK, before the first request.
- Quantity comes from ``RiskManager.size`` on the strategy's own equity (cap + its P&L),
  then a fixed notional cap (``max_notional``, 5000 $).
- Every entry carries a server-side stop (OTO). Missing, short or partial protection
  is restored with our own stop order; a failed exit restores the stop.
- A broker position that differs from the bot's own fills is foreign: the bot stops
  entering, touches nothing, and fails the job so it is seen.
- Control (read every minute): ``enabled`` in trading/paper.json on main, and the
  latest manual ``flatten`` / ``resume`` run. A flatten blocks entries until a resume
  or a later enable. If control cannot be read, entries are blocked; exits never are.
- Exit signals are never dropped for lateness; entries later than ``max_lateness_s``
  after their bar closed are, as in the backtester.

    python -m trading.paper --config trading/paper.json --action run --max-minutes 340
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .alpaca_data import NY, fetch_bars, to_session_rows
from .guard import assert_paper
from .models import Bar, Position, Signal
from .risk import RiskLimits, RiskManager
from .strategies.noise import NoiseBoundaryMomentum

PAPER_URL = "https://paper-api.alpaca.markets"
STRATEGIES = {"noise_momentum": NoiseBoundaryMomentum}
WORKING = ("new", "accepted", "held", "pending_new", "partially_filled", "accepted_for_bidding", "pending_replace")


def _http(method: str, url: str, headers: dict, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"message": raw.decode(errors="replace")[:300]}


def to_local(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(NY).replace(tzinfo=None)


class AlpacaPaper:
    """The few paper trading calls the runner needs. Nothing here can reach a live account."""

    def __init__(self, key: str, secret: str, base: str = PAPER_URL, http=_http):
        self.base = assert_paper(base, key).rstrip("/")
        self.h = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self.http = http

    def _call(self, method, path, body=None, ok=(200, 204, 207)):
        status, data = self.http(method, self.base + path, self.h, body)
        if status not in ok:
            raise RuntimeError(f"{method} {path} -> {status}: {(data or {}).get('message', data)}")
        return data

    def clock(self) -> dict:
        return self._call("GET", "/v2/clock")

    def account(self) -> dict:
        return self._call("GET", "/v2/account")

    def position(self, symbol: str) -> dict | None:
        status, data = self.http("GET", f"{self.base}/v2/positions/{symbol}", self.h, None)
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"GET position {symbol} -> {status}")
        return data

    def orders(self, symbol: str, after_iso: str) -> list[dict]:
        """All orders for the symbol submitted after ``after_iso``, oldest first, legs nested."""
        out, after = [], after_iso
        for _ in range(20):
            q = urllib.parse.urlencode({"status": "all", "symbols": symbol, "after": after, "direction": "asc",
                                        "limit": 500, "nested": "true"})
            page = self._call("GET", f"/v2/orders?{q}") or []
            out += page
            if len(page) < 500:
                return out
            after = page[-1]["submitted_at"]
        return out

    def order(self, order_id: str) -> dict:
        return self._call("GET", f"/v2/orders/{order_id}?nested=true")

    def cancel(self, order_id: str) -> None:
        self._call("DELETE", f"/v2/orders/{order_id}", ok=(200, 204, 404, 422))

    def submit_entry(self, symbol: str, qty: int, side: int, stop: float, client_id: str) -> dict:
        return self._call("POST", "/v2/orders", {
            "symbol": symbol, "qty": str(qty), "side": "buy" if side > 0 else "sell",
            "type": "market", "time_in_force": "day", "order_class": "oto",
            "stop_loss": {"stop_price": f"{stop:.2f}"}, "client_order_id": client_id})

    def submit_market(self, symbol: str, qty: int, side: int, client_id: str) -> dict:
        return self._call("POST", "/v2/orders", {
            "symbol": symbol, "qty": str(qty), "side": "buy" if side > 0 else "sell",
            "type": "market", "time_in_force": "day", "client_order_id": client_id})

    def submit_stop(self, symbol: str, qty: int, side: int, stop: float, client_id: str) -> dict:
        return self._call("POST", "/v2/orders", {
            "symbol": symbol, "qty": str(qty), "side": "buy" if side > 0 else "sell",
            "type": "stop", "stop_price": f"{stop:.2f}", "time_in_force": "day", "client_order_id": client_id})


def live_bars(symbol, start_utc: datetime, end_utc: datetime, key, secret, getter=None) -> list[Bar]:
    kw = {"getter": getter} if getter else {}
    rows = fetch_bars([symbol], start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      key, secret, feed="iex", **kw).get(symbol, [])
    return [Bar(symbol, datetime.fromisoformat(r["timestamp"]), float(r["open"]), float(r["high"]),
                float(r["low"]), float(r["close"]), float(r["volume"])) for r in to_session_rows(rows)]


# ---------------------------------------------------------------------------------------
# The bot's own book, rebuilt from Alpaca orders

def _side(o) -> int:
    return 1 if o.get("side") == "buy" else -1


@dataclass
class Book:
    qty: int = 0                       # position implied by our fills
    pnl_now: float = 0.0               # cumulative P&L since start (marked)
    pnl_day_start: float = 0.0         # cumulative P&L at the end of the previous session
    peak: float = 0.0                  # highest end-of-session (or current) cumulative P&L
    trades_today: int = 0
    last_entry_price: float | None = None
    last_stop: float | None = None
    open_ours: list = field(default_factory=list)     # our working orders (incl. stop legs)
    pending_exit: bool = False

    @property
    def pnl_today(self) -> float:
        return self.pnl_now - self.pnl_day_start


def is_entry(cid: str, prefix: str) -> bool:
    return cid.startswith(prefix + "-e-")


def build_book(orders: list[dict], prefix: str, today: date, mark: float | None) -> Book:
    """Our orders are ``prefix-e-`` (entries, OTO), ``prefix-x-`` (exits), ``prefix-s-``
    (replacement stops); stop legs belong to us through their parent. Uses filled_qty, so
    partial fills count exactly."""
    b = Book()
    fills = []
    for o in orders:
        cid = str(o.get("client_order_id", ""))
        if not cid.startswith(prefix + "-"):
            continue
        for x in [o, *(o.get("legs") or [])]:
            q = int(float(x.get("filled_qty") or 0))
            if q > 0 and x.get("filled_avg_price"):
                fills.append((to_local(x["filled_at"]), _side(x) * q, float(x["filled_avg_price"])))
            if x.get("status") in WORKING:
                b.open_ours.append(x)
                if str(x.get("client_order_id", "")).startswith(prefix + "-x-"):
                    b.pending_exit = True
        if is_entry(cid, prefix) and int(float(o.get("filled_qty") or 0)) > 0:
            if to_local(o["filled_at"]).date() == today:
                b.trades_today += 1
            b.last_entry_price = float(o["filled_avg_price"])
            for leg in o.get("legs") or []:
                if leg.get("type") == "stop" and leg.get("stop_price"):
                    b.last_stop = float(leg["stop_price"])
        if cid.startswith(prefix + "-s-") and o.get("stop_price"):
            b.last_stop = float(o["stop_price"])
    fills.sort(key=lambda f: f[0])
    cash, qty, last_px = 0.0, 0, None
    day_end: dict[date, float] = {}          # cumulative P&L after each session's last fill
    for ts, q, px in fills:
        cash -= q * px
        qty += q
        last_px = px
        day_end[ts.date()] = cash + qty * px
    prior = [d for d in day_end if d < today]
    b.pnl_day_start = day_end[max(prior)] if prior else 0.0
    b.qty = qty
    b.pnl_now = cash + qty * (mark if mark is not None else (last_px or 0.0))
    b.peak = max([0.0, b.pnl_now, *(day_end[d] for d in prior)])
    return b


# ---------------------------------------------------------------------------------------
# Control: enabled on main + latest manual flatten/resume run

def github_control(repo: str, token: str, http=_http) -> tuple[bool, str]:
    """(allowed, reason). Raises when it cannot be read (the runner then blocks entries)."""
    h = {"Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28"}
    status, cfg = http("GET", f"https://api.github.com/repos/{repo}/contents/trading/paper.json?ref=main",
                       {**h, "Accept": "application/vnd.github.raw+json"}, None)
    if status != 200 or not isinstance(cfg, dict):
        raise RuntimeError(f"config read -> {status}")
    if not cfg.get("enabled", False):
        return False, "enabled is false on main"
    status, runs = http("GET", f"https://api.github.com/repos/{repo}/actions/workflows/paper-trading.yml/runs"
                               "?event=workflow_dispatch&per_page=50", {**h, "Accept": "application/vnd.github+json"}, None)
    if status != 200 or not isinstance(runs, dict):
        raise RuntimeError(f"runs read -> {status}")
    manual = [r for r in runs.get("workflow_runs", []) if r.get("display_title") in ("flatten", "resume")]
    if manual:
        latest = max(manual, key=lambda r: r["created_at"])
        if latest["display_title"] == "flatten":
            return False, f"manual flatten at {latest['created_at']} (run resume to re-enable)"
    return True, "ok"


class Runner:
    def __init__(self, cfg: dict, broker: AlpacaPaper, bars_fn, now_fn=None, sleep_fn=_time.sleep, log=print,
                 control_fn=None):
        self.cfg, self.broker, self.bars_fn, self.log_fn = cfg, broker, bars_fn, log
        self.control_fn = control_fn or (lambda: (True, "no control source"))
        self.now = now_fn or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep_fn
        self.sym = cfg["symbol"]
        self.prefix = cfg.get("client_prefix", "myai-paper")
        self.cap = float(cfg.get("equity_cap", 20_000))
        self.max_notional = float(cfg.get("max_notional", 5_000))
        self.start_date = cfg.get("start_date", "2026-12-22")
        self.limits = RiskLimits(allow_short=bool(cfg.get("allow_short")))
        self.strategy = STRATEGIES[cfg["strategy"]](allow_short=bool(cfg.get("allow_short")))
        self.max_lateness = timedelta(seconds=cfg.get("max_lateness_s", 45))
        self.events: list[dict] = []
        self.bar_delays: list[float] = []
        self.last_ts: datetime | None = None
        self.last_mark: float | None = None
        self.entries_blocked: str | None = None     # reason, refreshed every minute
        self.foreign_strikes = 0
        self.stop_hint: float | None = None          # the signal's stop, if Alpaca shows no leg
        self.failed = False
        self.seq = 0

    def log(self, kind, **kw):
        e = {"t": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": kind, **kw}
        self.events.append(e)
        self.log_fn(json.dumps(e, default=str))

    def _local(self, utc: datetime) -> datetime:
        return utc.astimezone(NY).replace(tzinfo=None)

    def cid(self, kind: str) -> str:
        self.seq += 1
        return f"{self.prefix}-{kind}-{self._local(self.now()):%Y%m%d%H%M%S}-{self.seq}"

    # state -------------------------------------------------------------------------
    def book(self) -> Book:
        after = f"{self.start_date}T00:00:00Z"
        return build_book(self.broker.orders(self.sym, after), self.prefix, self._local(self.now()).date(),
                          self.last_mark)

    def broker_qty(self) -> tuple[int, dict | None]:
        p = self.broker.position(self.sym)
        return (int(float(p["qty"])) if p and float(p.get("qty", 0)) else 0), p

    def reconcile(self) -> Book:
        """Rebuild our book, check it against the broker, keep the position protected."""
        b = self.book()
        qty, _ = self.broker_qty()
        if qty != b.qty:
            self.foreign_strikes += 1
            if self.foreign_strikes >= 2:      # one mismatch can be a fill in flight
                self.entries_blocked = "foreign_position"
                if not self.failed:
                    self.log("foreign_position", broker_qty=qty, our_qty=b.qty,
                             note="the account holds a position the bot did not make; touching nothing")
                self.failed = True
            return b
        self.foreign_strikes = 0
        if b.qty:
            self.ensure_protection(b)
        return b

    def ensure_protection(self, b: Book) -> bool:
        """One working stop of ours covering exactly the position; replace it if not."""
        if b.pending_exit:
            return True
        need = abs(b.qty)
        stops = [o for o in b.open_ours if o.get("type") == "stop" and _side(o) == -1 * (1 if b.qty > 0 else -1)]
        have = sum(int(float(o.get("qty") or 0)) - int(float(o.get("filled_qty") or 0)) for o in stops)
        if have == need:
            return True
        price = b.last_stop if b.last_stop is not None else self.stop_hint
        if price is None:
            ref = b.last_entry_price or self.last_mark
            price = ref * (0.99 if b.qty > 0 else 1.01)
        for o in stops:
            self.broker.cancel(o["id"])
        try:
            self.broker.submit_stop(self.sym, need, -1 if b.qty > 0 else 1, price, self.cid("s"))
            self.log("protection_restored", qty=need, stop=round(price, 2), had=have)
            return True
        except RuntimeError as e:
            self.failed = True
            self.log("protection_failed", error=str(e)[:160], qty=need)
            return False

    def _wait(self, order_id: str, done=("filled", "canceled", "rejected", "expired"), seconds: int = 20) -> dict:
        cur = {}
        for _ in range(max(1, seconds // 2)):
            try:
                cur = self.broker.order(order_id)
            except RuntimeError:
                pass
            if cur.get("status") in done:
                return cur
            self.sleep(2)
        return cur

    # exits ---------------------------------------------------------------------------
    def flatten(self, why: str) -> bool:
        """Close our position with our own market order and confirm it. Idempotent across
        concurrent callers: an exit of ours already working is waited for, not repeated."""
        b = self.book()
        qty, p = self.broker_qty()
        if qty != b.qty:
            self.failed = True
            self.log("flatten_refused", reason=why, broker_qty=qty, our_qty=b.qty, note="foreign position")
            return False
        if b.qty == 0:
            for o in b.open_ours:
                self.broker.cancel(o["id"])
            return True
        if b.pending_exit:
            self.log("flatten_wait", reason=why, note="an exit of ours is already working")
            for _ in range(15):
                self.sleep(2)
                if self.book().qty == 0:
                    return True
        t0, before = self.now(), b.qty
        stops = [o for o in b.open_ours if o.get("type") == "stop"]
        for o in stops:
            self.broker.cancel(o["id"])
        for o in stops:
            self._wait(o["id"], done=("canceled", "filled", "expired", "rejected"), seconds=10)
        b = self.book()
        qty, _ = self.broker_qty()
        if b.qty == 0 and qty == 0:
            self.log("flatten", reason=why, note="stop filled before the exit", qty=before)
            return True
        if b.pending_exit:                     # another caller's exit appeared meanwhile
            return self.flatten(why)
        try:
            o = self.broker.submit_market(self.sym, abs(b.qty), -1 if b.qty > 0 else 1, self.cid("x"))
            cur = self._wait(o["id"])
        except RuntimeError as e:
            cur = {"status": "error", "error": str(e)[:160]}
        b = self.book()
        qty, _ = self.broker_qty()
        if b.qty == 0 and qty == 0:
            self.log("flatten", reason=why, qty=before, fill_price=cur.get("filled_avg_price"),
                     seconds=round((self.now() - t0).total_seconds(), 1))
            return True
        if b.qty and (b.qty > 0) != (before > 0):          # over-closed: put it back to zero
            self.broker.submit_market(self.sym, abs(b.qty), -1 if b.qty > 0 else 1, self.cid("x"))
            self.log("overclose_corrected", qty=b.qty)
            return True
        self.failed = True
        self.log("flatten_failed", reason=why, left=b.qty, order=cur.get("status"), error=cur.get("error"))
        self.ensure_protection(self.book())
        return False

    # entries -------------------------------------------------------------------------
    def act(self, sig: Signal, bar: Bar, b: Book) -> None:
        closed_at = bar.ts + timedelta(minutes=1)
        late = self._local(self.now()) - closed_at
        if sig.side == 0:                     # exits are never dropped for lateness
            if b.qty:
                self.flatten(sig.reason or "signal_exit")
            return
        if late > self.max_lateness:
            self.log("reject", reason="stale_live", late_s=late.total_seconds(), signal=sig.reason)
            return
        if self.entries_blocked:
            self.log("reject", reason=self.entries_blocked, signal=sig.reason)
            return
        rm = RiskManager(self.limits, self.cap + b.peak)
        rm.on_new_day(bar.ts.date(), self.cap + b.pnl_day_start)
        rm.trades_today = b.trades_today
        equity = self.cap + b.pnl_now
        if rm.update(equity):
            self.entries_blocked = "risk_halt"
            self.log("risk_halt", pnl_today=round(b.pnl_today, 2), pnl_total=round(b.pnl_now, 2),
                     peak=round(b.peak, 2), drawdown_halt=rm.halted, daily_halt=rm.day_halted)
            self.log("reject", reason="risk_halt", signal=sig.reason)
            return
        pos = {self.sym: Position(self.sym, b.qty, b.last_entry_price or bar.close, b.last_stop or bar.close,
                                  None, bar.ts, 0.0, "book")} if b.qty else {}
        qty, why = rm.size(sig, bar.close, equity, pos, {self.sym: bar.close}, closed_at, bar.ts,
                           getattr(self.strategy, "max_signal_age", None))
        qty = min(qty, math.floor(self.max_notional / bar.close)) if qty else 0
        if not qty:
            self.log("reject", reason=why if why != "ok" else "notional_cap", signal=sig.reason)
            return
        t0 = self.now()
        self.stop_hint = sig.stop
        o = self.broker.submit_entry(self.sym, qty, sig.side, sig.stop, self.cid("e"))
        cur = self._wait(o["id"])
        status = cur.get("status")
        if status != "filled":                # partial or still working: stop the remainder
            self.broker.cancel(o["id"])
            cur = self._wait(o["id"], seconds=10) or cur
        px = float(cur["filled_avg_price"]) if cur.get("filled_avg_price") else None
        filled = int(float(cur.get("filled_qty") or 0))
        self.log("entry", side=sig.side, qty=qty, filled_qty=filled, status=status, signal_close=bar.close,
                 stop=round(sig.stop, 2), reason=sig.reason, fill_price=px,
                 slippage_bps_vs_signal_close=None if px is None else round((px - bar.close) / bar.close * 1e4 * sig.side, 2),
                 late_s=round(late.total_seconds(), 1), fill_s=round((self.now() - t0).total_seconds(), 1))
        self.reconcile()                      # exact protection for what actually filled

    # bars and session ----------------------------------------------------------------
    def on_bar(self, bar: Bar, live: bool, b: Book | None = None) -> None:
        self.last_mark = bar.close
        pos = None
        if live and b is not None and b.qty:
            pos = Position(self.sym, b.qty, b.last_entry_price or bar.close, b.last_stop or bar.close,
                           None, bar.ts, 0.0, "book")
        sigs = [s for s in self.strategy.on_bar(bar, pos) or [] if s.symbol == self.sym]
        if not live:
            return                                   # warm-up replay: state only, never orders
        for sig in sigs:
            self.act(sig, bar, b)
            b = self.book()

    def control(self) -> bool:
        """False = emergency stop now. Unreadable control blocks entries, never exits."""
        try:
            allowed, reason = self.control_fn()
        except Exception as e:
            if self.entries_blocked in (None, "control_unreadable"):
                self.entries_blocked = "control_unreadable"
            self.log("control_unreadable", error=str(e)[:160])
            return True
        if self.entries_blocked == "control_unreadable":
            self.entries_blocked = None
        if not allowed:
            self.log("emergency_stop", reason=reason)
            self.flatten("emergency_stop")
            return False
        return True

    def delay_stats(self) -> dict:
        d = sorted(self.bar_delays)
        if not d:
            return {"bars_live": 0}
        q = lambda p: d[min(len(d) - 1, int(p * len(d)))]
        return {"bars_live": len(d), "bar_delay_s_p50": q(.5), "bar_delay_s_p90": q(.9), "bar_delay_s_max": d[-1],
                "bars_over_45s": sum(x > 45 for x in d)}

    def warm_up(self, now_utc: datetime) -> None:
        bars = self.bars_fn(self.sym, now_utc - timedelta(days=int(self.cfg.get("warmup_days", 35))), now_utc)
        cut = self._local(now_utc)
        done = [b for b in bars if b.ts + timedelta(minutes=1) <= cut]
        for b in done:
            self.on_bar(b, live=False)
        self.last_ts = done[-1].ts if done else None
        self.log("warm_up", bars=len(done), sessions=len({b.ts.date() for b in done}),
                 last=str(self.last_ts) if self.last_ts else None)

    def run(self, max_minutes: float = 340) -> list[dict]:
        if not self.cfg.get("enabled"):
            self.log("disabled")
            return self.events
        a = self.broker.account()
        self.log("account", status=a.get("status"), shorting=a.get("shorting_enabled"),
                 trading_blocked=a.get("trading_blocked"))
        if a.get("trading_blocked") or a.get("account_blocked"):
            return self.events
        start = self.now()
        deadline = start + timedelta(minutes=max_minutes)
        clock = self.broker.clock()
        if not clock["is_open"]:
            wait = (datetime.fromisoformat(clock["next_open"]) - start).total_seconds()
            if wait > 70 * 60:
                self.log("closed", next_open=clock["next_open"])
                return self.events
            self.log("wait_open", seconds=round(wait))
            self.sleep(max(0, wait) + 5)
            clock = self.broker.clock()
        close_utc = datetime.fromisoformat(clock["next_close"]).astimezone(timezone.utc)
        flat_at = close_utc - timedelta(minutes=5)
        self.warm_up(self.now())
        b = self.reconcile()
        self.log("book", qty=b.qty, pnl_today=round(b.pnl_today, 2), pnl_total=round(b.pnl_now, 2),
                 peak=round(b.peak, 2), trades_today=b.trades_today)
        today_open = datetime.combine(self._local(self.now()).date(), datetime.min.time()).replace(hour=9, minute=30)
        while True:
            now = self.now()
            if now >= flat_at:
                self.flatten("end_of_day")
                b = self.book()
                self.log("session_end", pnl_today=round(b.pnl_today, 2), trades_today=b.trades_today,
                         **self.delay_stats())
                break
            if now >= deadline:
                self.log("handoff", note="next run continues; server-side stop protects any position",
                         **self.delay_stats())
                break
            if not self.control():
                break
            # From 2 s past the minute, poll every 4 s until the bar that just closed arrives
            # (or 40 s pass: IEX has no bar for a minute without IEX trades).
            boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            self.sleep(max(0.0, (boundary + timedelta(seconds=2) - now).total_seconds()))
            want = self._local(boundary) - timedelta(minutes=1)
            while True:
                now = self.now()
                since = max(today_open, self.last_ts + timedelta(minutes=1) if self.last_ts else today_open)
                try:
                    new = self.bars_fn(self.sym, (since.replace(tzinfo=NY)).astimezone(timezone.utc), now)
                except Exception as e:   # a failed read is retried; the stop order still protects
                    new = []
                    self.log("data_error", error=str(e)[:200])
                cut = self._local(now)
                fresh = [x for x in sorted(new, key=lambda x: x.ts)
                         if (self.last_ts is None or x.ts > self.last_ts) and x.ts + timedelta(minutes=1) <= cut]
                if fresh:
                    b = self.reconcile()
                for x in fresh:
                    self.bar_delays.append(round((cut - (x.ts + timedelta(minutes=1))).total_seconds(), 1))
                    self.on_bar(x, live=True, b=b)
                    self.last_ts = x.ts
                    b = self.book()
                if any(x.ts >= want for x in fresh) or now >= boundary + timedelta(seconds=40):
                    break
                self.sleep(4)
        return self.events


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
    broker.cancel(o["id"])
    status = None
    for _ in range(10):
        sleep(1)
        status = broker.order(o["id"]).get("status")
        if status == "canceled":
            break
    pos = broker.position(symbol)
    ok = ok_leg and status == "canceled" and not pos
    log(json.dumps({"kind": "broker_check", "accepted_status": cur.get("status"), "order_class": cur.get("order_class"),
                    "stop_leg": [{k: l.get(k) for k in ("type", "stop_price", "status")} for l in legs],
                    "after_cancel": status, "position": bool(pos), "ok": ok}))
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "paper.json"))
    ap.add_argument("--max-minutes", type=float, default=340)
    ap.add_argument("--log", default="paper-log.jsonl")
    ap.add_argument("--action", choices=["run", "flatten", "resume", "broker-check"], default="run")
    a = ap.parse_args(argv)
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret)          # refuses anything but paper, before any request
    out = open(a.log, "a", encoding="utf-8")

    def log(line):
        print(line, flush=True)
        out.write(line + "\n")
        out.flush()

    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    control = (lambda: github_control(repo, token)) if repo and token else None
    bars = lambda s, start, end: live_bars(s, start, end, key, secret)
    r = Runner(cfg, broker, bars, log=log, control_fn=control)
    code = 0
    try:
        if a.action == "broker-check":
            now = datetime.now(timezone.utc)
            last = bars(cfg["symbol"], now - timedelta(days=5), now)[-1].close
            code = 0 if broker_check(broker, cfg["symbol"], last, log=log) else 1
            r.last_mark = last
            bk = r.book()                     # real order history -> the bot's own book
            r.log("book_check", qty=bk.qty, pnl_total=round(bk.pnl_now, 2), trades_today=bk.trades_today,
                  open_ours=len(bk.open_ours), broker_qty=r.broker_qty()[0])
            try:
                r.log("control_check", result=list(r.control_fn()))
            except Exception as e:
                r.log("control_check", error=str(e)[:160])
                code = 1
        elif a.action == "flatten":     # this run's title ("flatten") also blocks entries until a resume
            r.log("manual_flatten")
            code = 0 if r.flatten("manual_emergency") else 1
        elif a.action == "resume":
            r.log("resume", note="entries allowed again if enabled is true on main")
        else:
            r.run(a.max_minutes)
            code = 1 if r.failed else 0
    finally:
        out.close()
        step = os.environ.get("GITHUB_STEP_SUMMARY")
        if step:
            with open(step, "a", encoding="utf-8") as f:
                f.write(f"### Paper {cfg['symbol']} ({cfg['strategy']}) — {a.action}\n\n")
                for e in r.events:
                    if e["kind"] not in ("warm_up",):
                        f.write(f"- `{e['t']}` {e['kind']} " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("t", "kind")) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
