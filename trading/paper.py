"""Paper-only executor: run a strategy on live free IEX minute bars and send its orders
to the Alpaca *paper* account. Owner-approved on 2026-12-21 as an execution measurement
(real fills, slippage, data delay), not as proof of an edge: the strategy has none yet.

Safety, all in code:
- ``assert_paper`` refuses any endpoint but paper-api.alpaca.markets and any key not
  starting with PK, before the first request.
- Quantity comes only from ``RiskManager.size`` on min(account equity, equity_cap).
- Every entry carries a server-side stop (OTO order), so a dead runner leaves no
  unprotected position. The runner flattens five minutes before the close.
- Only the configured symbol is touched (its open orders include the stop legs, whose
  ids Alpaca generates). ``enabled: false`` in trading/paper.json stops everything.

Timing mirrors the backtester: a signal made at the close of bar t is filled at the
open of bar t+1. Live, that means acting within ``max_lateness`` seconds of the bar's
close; a later signal is dropped as stale, as the backtester would.

    python -m trading.paper --config trading/paper.json --max-minutes 340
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
from datetime import datetime, timedelta, timezone

from .alpaca_data import NY, fetch_bars, to_session_rows
from .guard import assert_paper
from .models import Bar, Position, Signal
from .risk import RiskLimits, RiskManager
from .strategies.noise import NoiseBoundaryMomentum

PAPER_URL = "https://paper-api.alpaca.markets"
STRATEGIES = {"noise_momentum": NoiseBoundaryMomentum}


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

    def open_orders(self, symbol: str) -> list[dict]:
        q = urllib.parse.urlencode({"status": "open", "symbols": symbol, "nested": "false"})
        return self._call("GET", f"/v2/orders?{q}") or []

    def order(self, order_id: str) -> dict:
        return self._call("GET", f"/v2/orders/{order_id}?nested=true")

    def cancel(self, order_id: str) -> None:
        self._call("DELETE", f"/v2/orders/{order_id}", ok=(200, 204, 404, 422))

    def submit_entry(self, symbol: str, qty: int, side: int, stop: float, client_id: str) -> dict:
        return self._call("POST", "/v2/orders", {
            "symbol": symbol, "qty": str(qty), "side": "buy" if side > 0 else "sell",
            "type": "market", "time_in_force": "day", "order_class": "oto",
            "stop_loss": {"stop_price": f"{stop:.2f}"}, "client_order_id": client_id})

    def close(self, symbol: str) -> dict | None:
        return self._call("DELETE", f"/v2/positions/{symbol}", ok=(200, 204, 207, 404))


def live_bars(symbol, start_utc: datetime, end_utc: datetime, key, secret, getter=None) -> list[Bar]:
    kw = {"getter": getter} if getter else {}
    rows = fetch_bars([symbol], start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
                      key, secret, feed="iex", **kw).get(symbol, [])
    return [Bar(symbol, datetime.fromisoformat(r["timestamp"]), float(r["open"]), float(r["high"]),
                float(r["low"]), float(r["close"]), float(r["volume"])) for r in to_session_rows(rows)]


class Runner:
    def __init__(self, cfg: dict, broker: AlpacaPaper, bars_fn, now_fn=None, sleep_fn=_time.sleep, log=print,
                 kill_fn=None):
        self.cfg, self.broker, self.bars_fn, self.log_fn = cfg, broker, bars_fn, log
        self.kill_fn = kill_fn or (lambda: False)   # True = emergency stop (enabled: false on main)
        self.halted = False
        self.base_equity: float | None = None
        self.failed = False
        self.now = now_fn or (lambda: datetime.now(timezone.utc))
        self.sleep = sleep_fn
        self.sym = cfg["symbol"]
        self.prefix = cfg.get("client_prefix", "myai-paper")
        self.limits = RiskLimits(allow_short=bool(cfg.get("allow_short")))
        self.strategy = STRATEGIES[cfg["strategy"]](allow_short=bool(cfg.get("allow_short")))
        self.max_lateness = timedelta(seconds=cfg.get("max_lateness_s", 45))
        self.events: list[dict] = []
        self.bar_delays: list[float] = []   # seconds from bar close to our receipt
        self.last_ts: datetime | None = None
        self.risk: RiskManager | None = None

    def log(self, kind, **kw):
        e = {"t": self.now().strftime("%Y-%m-%dT%H:%M:%SZ"), "kind": kind, **kw}
        self.events.append(e)
        self.log_fn(json.dumps(e, default=str))

    # broker state -> engine Position --------------------------------------------
    def _position(self) -> Position | None:
        p = self.broker.position(self.sym)
        if not p or not float(p.get("qty", 0)):
            return None
        qty = int(float(p["qty"]))
        stop = None
        for o in self.broker.open_orders(self.sym):
            for leg in [o, *(o.get("legs") or [])]:
                if leg.get("type") == "stop" and leg.get("stop_price"):
                    stop = float(leg["stop_price"])
        entry = float(p["avg_entry_price"])
        return Position(self.sym, qty, entry, stop if stop is not None else entry, None,
                        self._local(self.now()), 0.0, "broker")

    def _local(self, utc: datetime) -> datetime:
        return utc.astimezone(NY).replace(tzinfo=None)

    def _equity(self) -> float:
        """Risk equity = cap + change in account equity since the session's start.
        (min(equity, cap) would hide any loss smaller than equity - cap.)"""
        a = self.broker.account()
        eq = float(a["equity"])
        if self.base_equity is None:
            self.base_equity = float(a.get("last_equity") or eq)
        return float(self.cfg.get("equity_cap", 20_000)) + eq - self.base_equity

    def flatten(self, why: str) -> bool:
        """Cancel the symbol's orders, close the position, and confirm it is gone."""
        for o in self.broker.open_orders(self.sym):
            self.broker.cancel(o["id"])        # the stop leg holds the shares until cancelled
        before = self.broker.position(self.sym)
        if not before:
            return True
        t0 = self.now()
        for attempt in range(6):
            try:
                o = self.broker.close(self.sym)
            except RuntimeError as e:       # cancellation not settled yet
                self.log("flatten_retry", attempt=attempt, error=str(e)[:160])
                self.sleep(2)
                continue
            for _ in range(15):
                if not self.broker.position(self.sym):
                    fill = self._fill(o)
                    self.log("flatten", reason=why, qty=before.get("qty"), fill_price=fill.get("price"),
                             mark=before.get("current_price"), seconds=round((self.now() - t0).total_seconds(), 1))
                    return True
                self.sleep(2)
        self.failed = True
        self.log("flatten_failed", reason=why, position=before.get("qty"))
        return False

    def _fill(self, o: dict | None, wait_s: int = 20) -> dict:
        """Poll an order until filled; returns price, time and the order's legs."""
        if not o or not o.get("id"):
            return {}
        for _ in range(max(1, wait_s // 2)):
            try:
                cur = self.broker.order(o["id"])
            except RuntimeError:
                cur = o
            if cur.get("status") == "filled":
                return {"price": float(cur["filled_avg_price"]), "at": cur.get("filled_at"), "legs": cur.get("legs") or []}
            if cur.get("status") in ("canceled", "rejected", "expired"):
                return {"status": cur.get("status"), "legs": cur.get("legs") or []}
            self.sleep(2)
        return {"status": "not_filled"}

    def halt(self, equity: float) -> None:
        self.halted = True
        self.log("risk_halt", equity=round(equity, 2), day_start=round(self.risk.day_start, 2),
                 daily_limit=self.limits.max_daily_loss_frac, drawdown_limit=self.limits.max_drawdown_frac)
        self.flatten("risk_halt")

    def check_kill(self) -> bool:
        try:
            killed = bool(self.kill_fn())
        except Exception as e:     # an unreadable switch is logged, not treated as a stop
            self.log("kill_check_error", error=str(e)[:160])
            return False
        if killed:
            self.log("emergency_stop", note="enabled is false on main")
            self.flatten("emergency_stop")
        return killed

    # one completed bar ------------------------------------------------------------
    def on_bar(self, bar: Bar, live: bool) -> None:
        pos = self._position() if live else None
        sigs = [s for s in self.strategy.on_bar(bar, pos) or [] if s.symbol == self.sym]
        if not live:
            return                                   # warm-up replay: state only, never orders
        for sig in sigs:
            self.act(sig, bar, pos)

    def act(self, sig: Signal, bar: Bar, pos: Position | None) -> None:
        closed_at = bar.ts + timedelta(minutes=1)
        late = self._local(self.now()) - closed_at
        if late > self.max_lateness:
            self.log("reject", reason="stale_live", late_s=late.total_seconds(), signal=sig.reason)
            return
        if sig.side == 0:
            if pos:
                self.flatten(sig.reason or "signal_exit")
            return
        if self.halted:
            self.log("reject", reason="risk_halt", signal=sig.reason)
            return
        equity = self._equity()
        if self.risk.update(equity):
            self.halt(equity)
            self.log("reject", reason="risk_halt", signal=sig.reason)
            return
        qty, why = self.risk.size(sig, bar.close, equity, {self.sym: pos} if pos else {}, {self.sym: bar.close},
                                  closed_at, bar.ts, getattr(self.strategy, "max_signal_age", None))
        if not qty:
            self.log("reject", reason=why, signal=sig.reason)
            return
        cid = f"{self.prefix}-{bar.ts:%Y%m%d-%H%M}-{'L' if sig.side > 0 else 'S'}"
        t0 = self.now()
        o = self.broker.submit_entry(self.sym, qty, sig.side, sig.stop, cid)
        fill = self._fill(o)
        slip = ((fill["price"] - bar.close) / bar.close * 1e4 * sig.side) if fill.get("price") else None
        self.log("entry", side=sig.side, qty=qty, signal_close=bar.close, stop=round(sig.stop, 2),
                 reason=sig.reason, client_id=cid, fill_price=fill.get("price"), fill_status=fill.get("status", "filled"),
                 slippage_bps_vs_signal_close=None if slip is None else round(slip, 2),
                 late_s=round(late.total_seconds(), 1), fill_s=round((self.now() - t0).total_seconds(), 1))
        if fill.get("price") and not any(l.get("type") == "stop" and l.get("status") not in ("canceled", "rejected", "expired")
                                         for l in fill.get("legs", [])):
            self.log("unprotected", note="no working stop leg after the fill; closing")
            self.flatten("unprotected")

    def delay_stats(self) -> dict:
        d = sorted(self.bar_delays)
        if not d:
            return {"bars_live": 0}
        q = lambda p: d[min(len(d) - 1, int(p * len(d)))]
        return {"bars_live": len(d), "bar_delay_s_p50": q(.5), "bar_delay_s_p90": q(.9), "bar_delay_s_max": d[-1],
                "bars_over_45s": sum(x > 45 for x in d)}

    # session --------------------------------------------------------------------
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
        self.log("account", status=a.get("status"), equity=a.get("equity"), shorting=a.get("shorting_enabled"),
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
        cap = float(self.cfg.get("equity_cap", 20_000))
        self.risk = RiskManager(self.limits, cap)
        self.risk.on_new_day(self._local(self.now()).date(), cap)
        equity = self._equity()        # sets the base from last_equity: today's P&L counts from the open
        if self.risk.update(equity):
            self.halt(equity)
        self.warm_up(self.now())
        today_open = datetime.combine(self._local(self.now()).date(), datetime.min.time()).replace(hour=9, minute=30)
        while True:
            now = self.now()
            if now >= flat_at:
                self.flatten("end_of_day")
                self.log("session_end", **self.delay_stats())
                break
            if now >= deadline:
                self.log("handoff", note="next run continues; server-side stop protects any position",
                         **self.delay_stats())
                break
            if self.check_kill():
                break
            if not self.halted:
                equity = self._equity()
                if self.risk.update(equity):     # every minute, not only when a signal arrives
                    self.halt(equity)
            # From 2 s past the minute, poll every 4 s until the bar that just closed arrives
            # (or 40 s pass: IEX has no bar for a minute without IEX trades).
            boundary = now.replace(second=0, microsecond=0) + timedelta(minutes=1)
            self.sleep(max(0.0, (boundary + timedelta(seconds=2) - now).total_seconds()))
            want = self._local(boundary) - timedelta(minutes=1)        # open time of the bar that closed
            while True:
                now = self.now()
                since = max(today_open, self.last_ts + timedelta(minutes=1) if self.last_ts else today_open)
                try:
                    new = self.bars_fn(self.sym, (since.replace(tzinfo=NY)).astimezone(timezone.utc), now)
                except Exception as e:   # a failed read is retried; the stop order still protects
                    new = []
                    self.log("data_error", error=str(e)[:200])
                cut = self._local(now)
                got = False
                for b in sorted(new, key=lambda b: b.ts):
                    if (self.last_ts is None or b.ts > self.last_ts) and b.ts + timedelta(minutes=1) <= cut:
                        self.bar_delays.append(round((cut - (b.ts + timedelta(minutes=1))).total_seconds(), 1))
                        self.on_bar(b, live=True)
                        self.last_ts = b.ts
                        got = got or b.ts >= want
                if got or now >= boundary + timedelta(seconds=40):
                    break
                self.sleep(4)
        return self.events


def github_kill_switch(repo: str, token: str, http=_http):
    """True when trading/paper.json on main says enabled: false. Read every minute, so an
    emergency stop merged to main reaches a running session within about a minute."""
    url = f"https://api.github.com/repos/{repo}/contents/trading/paper.json?ref=main"
    status, data = http("GET", url, {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json",
                                     "X-GitHub-Api-Version": "2022-11-28"}, None)
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"kill switch read -> {status}")
    return not data.get("enabled", False)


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
    left = broker.open_orders(symbol)
    pos = broker.position(symbol)
    ok = ok_leg and status == "canceled" and not left and not pos
    log(json.dumps({"kind": "broker_check", "accepted_status": cur.get("status"), "order_class": cur.get("order_class"),
                    "stop_leg": [{k: l.get(k) for k in ("type", "stop_price", "status")} for l in legs],
                    "after_cancel": status, "open_orders_left": len(left), "position": bool(pos), "ok": ok}))
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "paper.json"))
    ap.add_argument("--max-minutes", type=float, default=340)
    ap.add_argument("--log", default="paper-log.jsonl")
    ap.add_argument("--action", choices=["run", "flatten", "broker-check"], default="run")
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
    kill = (lambda: github_kill_switch(repo, token)) if repo and token else None
    bars = lambda s, start, end: live_bars(s, start, end, key, secret)
    r = Runner(cfg, broker, bars, log=log, kill_fn=kill)
    if a.action == "broker-check":
        now = datetime.now(timezone.utc)
        last = bars(cfg["symbol"], now - timedelta(days=5), now)[-1].close
        ok = broker_check(broker, cfg["symbol"], last, log=log)
        out.close()
        return 0 if ok else 1
    if a.action == "flatten":
        ok = r.flatten("manual_emergency")
        out.close()
        return 0 if ok else 1
    try:
        r.run(a.max_minutes)
    finally:
        out.close()
        step = os.environ.get("GITHUB_STEP_SUMMARY")
        if step:
            with open(step, "a", encoding="utf-8") as f:
                f.write(f"### Paper {cfg['symbol']} ({cfg['strategy']})\n\n")
                for e in r.events:
                    if e["kind"] not in ("warm_up", "flatten_retry"):
                        f.write(f"- `{e['t']}` {e['kind']} " + ", ".join(f"{k}={v}" for k, v in e.items() if k not in ("t", "kind")) + "\n")
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(main())
