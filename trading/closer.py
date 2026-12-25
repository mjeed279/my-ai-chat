"""E5: the independent closer. A second process on another machine, for the day the runner dies.

It watches the broker's own records the whole session, every second or two, and does what a runner that died
left undone. It never enters and never moves a stop. It acts in three cases:

  bare    our position has had no working stop of the right side, size and price for ``GRACE``:
          - it never had one (the runner died in an entry): what is left of the entry is cancelled and the
            stop is placed;
          - the stop was cancelled (the runner died in an exit): the exit is finished, never a new stop beside it;
  alone   our position is open and no runner has been at work for ``ALONE``;
  close   ``LEAD`` before the exchange's close (the broker's calendar, early closes included),
          two minutes after the runner should have been flat.

It does not ask first whether the runner lives: GitHub needs minutes to know. Both processes may act at once,
and the broker decides between them: every stop and every exit carries the id that the other process would
give it too, derived from the broker's history, so it is accepted once; the loser reads the book again.
What no two processes can exclude: one looks, the other acts, then the first one acts on what it saw (a stop
for shares just sold). It is cancelled at the next look, and if it sells before that, it is a critical
breach. Only shares that
the history proves to be ours are sold (``Runner.owns``); with an unexplained position it refuses
and says so. Acting at all is a red job: the runner should have done it.

What it cannot do: help while the broker does not answer (``cause`` in the log tells that from a runner that is
gone; the time without a stop is then a breach like any other), or when GitHub's machines are down. A runner that
hangs while its stop works is only noticed at the close. The stop at the broker covers that.

The log proves when it was watching: ``coverage`` turns the logs of a day into the gaps in which
nobody was. A session with a gap does not count towards approval.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time as _time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from . import public, pulse
from .paper import EPS, FINAL, SETTLE_S, STOPPING, AlpacaPaper, Runner, _http, at_work, iex_quote, is_duplicate

PART = timedelta(seconds=0.5)        # so long after a part has filled the rest mostly has too
GRACE = timedelta(seconds=2)        # a living runner is mostly faster; when it is not, the broker takes only one of the two
WAITS = timedelta(seconds=45)       # an exit of ours that works already is left alone for so long
ALONE = timedelta(minutes=5)        # longer than the hand-over from one job to the next
LEAD = timedelta(minutes=3)
LOOK_S, IDLE_S, BARE_S = 2.0, 1.5, 0.5      # with a covered position (two requests), without one (one request), while it looks bare
FULL = timedelta(seconds=10)        # the whole history is read at least so often while a position is held
STALE = 120.0                       # what GitHub said about the runner counts for so many seconds
BLIND = timedelta(seconds=60)       # unreadable for longer than this is not watching
UNFIT = timedelta(seconds=15)       # blind for so long: its heartbeat says so, and the runner enters nothing
MARK = timedelta(seconds=20)        # how often the log proves that it still sees: a freeze shows between two marks


def runner_at_work(repo: str, token: str, http=_http) -> bool:
    """Is a paper session at work now? Raises when GitHub does not say. A run without any heartbeat counts:
    its position is closed only on proof that nobody looks after it."""
    return at_work(repo, token, "paper-trading.yml", False, http)


def every(seconds: float, fn, clock=_time.monotonic):
    """``fn`` asked at most so often (GitHub allows a repository's jobs 1000 requests an hour together). An
    error too is kept so long: asking a failing GitHub every ten seconds would use up what it allows."""
    last: list = []

    def ask():
        if not last or clock() - last[0] >= seconds:
            try:
                last[:] = [clock(), fn(), None]
            except Exception as e:
                last[:] = [clock(), None, e]
        if last[2] is not None:
            raise last[2]
        return last[1]
    return ask


class Aside:
    """``fn`` asked by a thread of its own, so that a GitHub that hangs never delays a stop. Calling it gives the last
    answer or raises the last error; an answer older than ``STALE`` is none."""

    def __init__(self, seconds: float, fn, clock=_time.monotonic):
        self.fn, self.clock, self.seconds = fn, clock, seconds
        self.last: tuple | None = None
        self.end = threading.Event()

    def ask(self) -> None:
        try:
            self.last = (self.clock(), self.fn(), None)
        except Exception as e:
            self.last = (self.clock(), None, e)

    def loop(self) -> None:
        while not self.end.is_set():
            self.ask()
            self.end.wait(self.seconds)

    def start(self) -> "Aside":
        threading.Thread(target=self.loop, name="runner-watch", daemon=True).start()
        return self

    def __call__(self):
        if self.last is None or self.clock() - self.last[0] > STALE:
            raise RuntimeError("GitHub has not said lately")
        if self.last[2] is not None:
            raise self.last[2]
        return self.last[1]


class Closer:
    def __init__(self, runner: Runner, alive_fn, fit_fn=lambda fit: None):
        self.r, self.alive_fn, self.fit_fn = runner, alive_fn, fit_fn
        self.full_at: datetime | None = None
        self.bare_since: datetime | None = None
        self.alone_since: datetime | None = None
        self.fine_at: datetime | None = None         # the last look that showed nothing held, or all of it covered
        self.acted = False
        self.unknown = False
        self.ended: dict = {}                        # leftovers whose end was asked for, and when

    def reason(self, b, close: datetime) -> str | None:
        """Why our position must be closed now, or None."""
        now = self.r.now()
        if not b.qty:
            self.bare_since = self.alone_since = None
            self.fine_at = now
            return None
        if b.entry_side and b.qty * b.entry_side < 0:
            return "flipped"                         # two sales met: never protected, closed at once
        if self.r.covered(b):
            self.bare_since, self.fine_at = None, now
        elif self.bare_since is None:                # looks that failed since the last good one count as well, up to ``GRACE``
            since = now if self.fine_at is None else min(now, self.fine_at + LOOK_S * timedelta(seconds=1))
            gone = self.r.cancelled_elsewhere(b)      # an exit was begun: the broker says since when the stop is gone
            for o in self.r.orders_seen or []:        # an entry filled in part: the broker says since when its shares are bare
                if b.key and str(o.get("client_order_id", "")) == f"{self.r.prefix}-e-{b.key}" and o.get("status") == "partially_filled" and o.get("updated_at"):
                    gone = min(gone or now, datetime.fromisoformat(o["updated_at"].replace("Z", "+00:00")) + PART)
            self.bare_since = max(min(since, gone or now), now - GRACE)
        absent = False
        try:
            absent = not self.alive_fn()
            self.alone_since = (self.alone_since or now) if absent else None
        except Exception as e:                       # an error neither proves an absence nor forgets a proven one
            if not self.unknown:
                self.r.log("runner_unknown", error=f"{type(e).__name__}: {e}"[:160], absent_since=self.alone_since)
            self.unknown = True
        else:
            self.unknown = False
        if now >= close - LEAD:
            return "close"
        if self.bare_since and now - self.bare_since >= (WAITS if b.pending_exit else GRACE):
            return "bare"
        if absent and now - self.alone_since >= ALONE:     # and seen absent right now: it may have come back unseen
            return "alone"
        return None

    def glance(self, last) -> str:
        """"flat", "covered" or "look", from the position and today's orders alone. It decides nothing but
        whether the whole history has to be read now."""
        r = self.r
        qty = r.broker_qty()[0]
        if not qty:
            return "flat" if last is not None and not last.qty and not last.open_ours else "look"
        if last is None or not last.qty or self.full_at is None or r.now() - self.full_at >= FULL:
            return "look"
        rows, out = r.broker.orders(r.sym, f"{r._local(r.now()).date()}T00:00:00Z"), 0.0
        for o in rows:
            cid = str(o.get("client_order_id", ""))
            if not cid.startswith(r.prefix + "-") or cid.startswith(r.prefix + "-e-") and o.get("status") not in FINAL and o.get("status") != "filled":
                if cid.startswith(r.prefix + "-"):
                    return "look"                    # an entry still works: its size changes and its stop sleeps
                continue
            stops = (o.get("legs") or []) if cid.startswith(r.prefix + "-e-") else [o]
            if cid.startswith(r.prefix + "-e-") and o.get("status") != "filled":
                continue                             # it ended in part: its own stop never wakes
            out += sum(float(x["qty"]) - float(x.get("filled_qty") or 0) for x in stops if x.get("type") == "stop" and x.get("status") in STOPPING and (x.get("side") == "buy") == (qty < 0))
        return "covered" if abs(out - abs(qty)) < EPS and abs(qty - last.qty) < EPS else "look"

    def tidy(self, b) -> bool:
        """Nothing is held, and a stop or an exit of ours still works: with the runner dead nobody else ends it, and when
        it sells, the position turns. An entry that is on its way is left alone, with its sleeping stop. True when it acted."""
        if b.qty or b.working_entries(self.r.prefix):
            return False
        did = False
        for o in b.open_ours:
            last = self.ended.get(o["id"])
            if last is not None and self.r.now() - last < timedelta(seconds=5):
                continue                             # asked already: the broker takes its time
            self.ended[o["id"]] = self.r.now()
            did = True
            if self.r.cancel(o["id"]) and last is None:
                self.r.log("closer_cancelled_leftover", order=o.get("client_order_id"))
        return did

    def help(self, b) -> None:
        """A bare position, for ``GRACE``: the stop that is missing, or the exit that was begun."""
        r = self.r
        for o in r.orders_seen or []:                # the price that the signal asked for is in the entry's own stop
            if str(o.get("client_order_id", "")) == f"{r.prefix}-e-{b.key}":
                first = [x for x in o.get("legs") or [] if x.get("type") == "stop" and not x.get("replaces")]
                if first and first[0].get("stop_price") is not None:
                    r.planned[b.key] = round(float(first[0]["stop_price"]), 2)
        entries = b.working_entries(r.prefix)
        if entries:                                  # nobody finishes it: it must not grow behind the stop
            r.log("entry_cancelled_by_closer", count=len(entries))
            cid = str(entries[0].get("client_order_id"))
            if len(entries) == 1 and cid == f"{r.prefix}-e-{b.key}" and b.key in r.planned:      # as the runner does it, with the fewest requests
                r.cancel(entries[0]["id"])
                cur = r._wait(entries[0]["id"], seconds=5, again=True)
                r.cover_part(cur, SimpleNamespace(side=1 if b.qty > 0 else -1, stop=r.planned[b.key]), cid)
            else:
                r.cancel_and_settle(entries)
            return                                   # the look that follows at once confirms it or goes on
        qty = r.broker_qty()[0]
        if not r.owns(b, qty) or b.pending_exit:
            return                                   # a fill in flight, others' shares, or an exit at work: looked at again at once
        gone = r.cancelled_elsewhere(b)
        if gone and r.now() - gone >= timedelta(seconds=SETTLE_S) and not b.stops() and b.key:
            # Whoever cancelled the stop did not send the exit. Its own id, so the broker takes one of the two; only the
            # position was asked for in between. (The long way round took four requests more: stress seed 266.)
            cid = f"{r.prefix}-x-{b.key}-{b.n_exits}"
            r.log("exit_finished_by_closer", qty=b.qty, order=cid)
            try:
                r.broker.submit_market(r.sym, abs(b.qty), -1 if b.qty > 0 else 1, cid)
                r.confirmed[cid] = r.reads
                r.log("order_confirmed", order=cid)
            except RuntimeError as err:
                if not is_duplicate(err):
                    raise
            return
        r.ensure_protection(b)                       # places the stop, or finishes the exit when a stop had been cancelled

    def pace(self) -> float:
        """How soon to look again at a bare position: at once in the seconds that count, then slower. Runner and closer
        together may ask 200 times a minute, and a broker that has said "too many" gets a pause."""
        if self.r.now() - self.bare_since < 3 * GRACE + timedelta(seconds=9):
            return BARE_S                            # whatever the broker says of the number of requests: these are the ones that matter
        return 5.0 if self.r.broker.told_off is not None and self.r.mono() - self.r.broker.told_off < 20 else LOOK_S

    def cause(self) -> str:
        """Whose fault: told apart, because one is ours and the other is not."""
        if sum(self.r.broker.lame) >= 3:
            return "broker"
        try:
            return "runner_at_work_but_late" if self.alive_fn() else "runner_gone"
        except Exception:
            return "runner_unknown"

    def run(self, max_minutes: float = 340) -> bool:
        """True when there was nothing to do. Anything else is a red job."""
        r, start = self.r, self.r.now()
        deadline = start + timedelta(minutes=max_minutes)
        clock = r.persist(r.broker.clock, "clock", start + timedelta(minutes=30), protect=False)
        if clock is None:
            r.log("closer_blind", note="the broker's calendar cannot be read")
            return False
        if not clock["is_open"]:
            self.fit_fn(True)                        # the broker answers; until the open there is nothing to watch
            wait = (datetime.fromisoformat(clock["next_open"]) - r.now()).total_seconds()
            if wait > 70 * 60:
                b = r.safe_book()
                r.log("closer_shut", next_open=clock["next_open"], qty=None if b is None else b.qty)
                return b is not None and not b.qty
            r.sleep(max(0.0, wait) + 5)
            clock = r.persist(r.broker.clock, "clock", deadline, protect=False)
            if clock is None or not clock["is_open"]:
                r.log("closer_blind", note="the market did not open as announced")
                return False
        close = datetime.fromisoformat(clock["next_close"]).astimezone(timezone.utc)
        r.close_utc = close
        r.log("closer_watching", close=close.isoformat())
        ok, qty, seen, mark, blind, last, once = True, None, r.now(), r.now(), False, None, False
        while r.now() < close - timedelta(seconds=10):
            if r.now() >= deadline:
                if qty is None:                      # the last look showed nothing: not a watch handed over in order
                    ok = False
                r.log("closer_handoff", qty=qty, blind=qty is None, note="nobody watches from here until another closer does")
                return ok
            sight = None if blind or self.bare_since else r.guarded(self.glance, last)       # bare: no request that decides nothing
            if sight in ("flat", "covered"):
                b = last
            else:
                b = r.guarded(r.safe_book)
                if b is not None:
                    self.full_at = r.now()
            last = b
            qty = None if b is None else b.qty
            once = once or b is not None
            self.fit_fn(b is not None or once and r.now() - seen <= UNFIT)        # nothing is promised before the first look
            if b is not None:
                if blind:
                    r.log("closer_sees", qty=qty)
                elif r.now() - mark >= MARK:
                    r.log("closer_seen", qty=qty)
                if blind or r.now() - mark >= MARK:
                    mark = r.now()
                seen, blind = r.now(), False
            elif not blind and r.now() - seen > BLIND:
                ok, blind = False, True
                r.log("closer_blind", since=seen.strftime("%Y-%m-%dT%H:%M:%SZ"), cause="broker", note="the broker's history cannot be read")
            if b is not None and not b.qty and b.open_ours:
                ok = not r.guarded(self.tidy, b) and ok
            why = self.reason(b, close) if b is not None else None
            if why == "bare" and not b.pending_exit and r.now() - self.bare_since < WAITS:       # later it is closed, or refused aloud
                sent = len(r.confirmed)
                if not self.acted:
                    r.log("closer_acting", reason=why, qty=b.qty, cause=self.cause())
                self.acted = True
                r.guarded(self.help, b)
                if len(r.confirmed) > sent or r.failed:      # an order of its own was taken: the runner should have done it
                    ok = False
                self.full_at = None
                r.sleep(self.pace())
                continue
            if why:
                ok = False
                if not self.acted:
                    r.log("closer_acting", reason=why, qty=b.qty, cause=self.cause())
                self.acted = True
                until = min(close - timedelta(seconds=10), r.now() + timedelta(minutes=2))
                if r.guarded(r.close_out, f"closer_{why}", until, 15.0):
                    self.acted, self.bare_since, self.alone_since = False, None, None
                continue
            if b is not None and not self.bare_since:
                self.acted = False
            if b is None or self.bare_since:
                self.full_at = None                          # nothing or something bare was seen: the next look is a whole one
            r.sleep(IDLE_S if qty == 0 else self.pace() if self.bare_since else LOOK_S if qty is not None else 2.0)
        b = r.guarded(r.safe_book)
        if b is None or b.qty:
            r.log("leftover_position", qty=None if b is None else b.qty, note="the independent closer could not close it")
            return False
        r.log("closer_done")
        return ok


def coverage(logs: list[list[dict]], opened: datetime, close: datetime, allowed: timedelta = BLIND) -> dict:
    """The gaps between open and close in which no closer proved that it was watching. ``logs``: the
    events of every closer run of the day. No log at all is one gap. ``eligible``: no gap is longer
    than ``allowed``; every gap is listed. Two marks prove nothing about a longer time between them."""
    at = lambda s: datetime.fromisoformat(str(s).replace("Z", "+00:00"))           # noqa: E731
    spans = []
    for events in logs:
        begin = last = None
        for e in events:
            k, t = e.get("kind"), at(e["t"])
            if k in ("closer_seen", "closer_done", "closer_handoff", "closer_blind") and begin is not None and t - last > allowed:
                spans.append((begin, max(last, at(e["since"])) if k == "closer_blind" and e.get("since") else last))
                begin = t if k in ("closer_seen", "closer_done") else None
            if k in ("closer_watching", "closer_sees") and begin is None:
                begin = last = t
            elif k == "closer_blind" and begin is not None:
                spans.append((begin, max(last, at(e["since"])) if e.get("since") else last))
                begin = None
            elif k in ("closer_seen", "closer_done") or (k == "closer_handoff" and not e.get("blind")):
                last = t if begin is not None else last
        if begin is not None:
            spans.append((begin, last))
    gaps, reached = [], opened
    for a, b in sorted(spans):
        if a > reached:
            gaps.append((reached, min(a, close)))
        reached = max(reached, b)
        if reached >= close:
            break
    if reached < close:
        gaps.append((reached, close))
    out = [{"from": a.isoformat(), "to": b.isoformat(), "seconds": (b - a).total_seconds()} for a, b in gaps if b > a]
    return {"eligible": all(g["seconds"] <= allowed.total_seconds() for g in out), "gaps": out}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(__file__), "paper.json"))
    ap.add_argument("--max-minutes", type=float, default=340)
    ap.add_argument("--log", default="closer-log.jsonl")
    a = ap.parse_args(argv)
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    if cfg.get("exit_mode", "cancel") != "cancel":
        raise SystemExit("exit_mode has no approval of its own but for cancel yet (room thread plan-16)")
    key, secret = os.environ.get("ALPACA_PAPER_KEY_ID", ""), os.environ.get("ALPACA_PAPER_SECRET", "")
    broker = AlpacaPaper(key, secret)
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        raise SystemExit("the closer needs GITHUB_REPOSITORY and GITHUB_TOKEN to see the runner")
    with open(a.log, "a", encoding="utf-8") as out:
        def log(line):
            public.show(line)
            out.write(line + "\n")
            out.flush()
        beat = pulse.Pulse("paper-closer", every=30.0, sees=False).start()        # "alive" only after the first look
        try:
            r = Runner(cfg, broker, lambda *x: [], log=log, sleep_fn=beat.sleep, quote_fn=lambda s: iex_quote(s, key, secret))
            seen = Aside(30, lambda: runner_at_work(repo, token)).start()
            return 0 if Closer(r, seen, beat.fit).run(a.max_minutes) else 1
        finally:
            beat.stop()


if __name__ == "__main__":
    raise SystemExit(main())
