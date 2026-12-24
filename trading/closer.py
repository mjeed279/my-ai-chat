"""E5: the independent closer. A second process on another machine, for the day the runner dies.

It watches the whole session and can do one thing: close the bot's own position. It never enters,
never moves a stop and never blocks or releases entries. It acts in three cases:

  bare    our position has had no confirmed stop for ``GRACE`` (a normal exit takes seconds);
  alone   our position is open and no runner has been at work for ``ALONE``;
  close   ``LEAD`` before the exchange's close (the broker's calendar, early closes included),
          two minutes after the runner should have been flat.

Both processes may act at once. The exit's client id is the runner's own, derived from the
broker's history, so the broker accepts it once; the loser reads the book again. Only shares that
the history proves to be ours are sold (``Runner.owns``); with an unexplained position it refuses
and says so. Acting at all is a red job: the runner should have done it.

What it cannot do: help when GitHub or the broker is down, or outside market hours. A runner that
hangs while its stop works is only noticed at the close. The stop at the broker covers that.

The log proves when it was watching: ``coverage`` turns the logs of a day into the gaps in which
nobody was. A session with a gap does not count towards approval.
"""

from __future__ import annotations

import argparse
import json
import os
import time as _time
from datetime import datetime, timedelta, timezone

from . import public, pulse
from .paper import AlpacaPaper, Runner, _http, at_work, iex_quote

GRACE = timedelta(seconds=45)       # longer than any exit or entry of a living runner
ALONE = timedelta(minutes=5)        # longer than the hand-over from one job to the next
LEAD = timedelta(minutes=3)
LOOK_S, IDLE_S = 10.0, 20.0         # with a position, without one
BLIND = timedelta(seconds=60)       # unreadable for longer than this is not watching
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


class Closer:
    def __init__(self, runner: Runner, alive_fn):
        self.r, self.alive_fn = runner, alive_fn
        self.bare_since: datetime | None = None
        self.alone_since: datetime | None = None
        self.acted = False

    def reason(self, b, close: datetime) -> str | None:
        """Why our position must be closed now, or None."""
        now = self.r.now()
        if not b.qty:
            self.bare_since = self.alone_since = None
            return None
        self.bare_since = None if self.r.covered(b) else self.bare_since or now
        absent = False
        try:
            absent = not self.alive_fn()
            self.alone_since = (self.alone_since or now) if absent else None
        except Exception as e:                       # an error neither proves an absence nor forgets a proven one
            self.r.log("runner_unknown", error=f"{type(e).__name__}: {e}"[:160], absent_since=self.alone_since)
        if now >= close - LEAD:
            return "close"
        if self.bare_since and now - self.bare_since >= GRACE:
            return "bare"
        if absent and now - self.alone_since >= ALONE:     # and seen absent right now: it may have come back unseen
            return "alone"
        return None

    def run(self, max_minutes: float = 340) -> bool:
        """True when there was nothing to do. Anything else is a red job."""
        r, start = self.r, self.r.now()
        deadline = start + timedelta(minutes=max_minutes)
        clock = r.persist(r.broker.clock, "clock", start + timedelta(minutes=30), protect=False)
        if clock is None:
            r.log("closer_blind", note="the broker's calendar cannot be read")
            return False
        if not clock["is_open"]:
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
        ok, qty, seen, mark, blind = True, None, r.now(), r.now(), False
        while r.now() < close - timedelta(seconds=10):
            if r.now() >= deadline:
                if qty is None:                      # the last look showed nothing: not a watch handed over in order
                    ok = False
                r.log("closer_handoff", qty=qty, blind=qty is None, note="nobody watches from here until another closer does")
                return ok
            b = r.guarded(r.safe_book)
            qty = None if b is None else b.qty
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
                r.log("closer_blind", since=seen.strftime("%Y-%m-%dT%H:%M:%SZ"), note="the broker's history cannot be read")
            why = self.reason(b, close) if b is not None else None
            if why:
                ok = False
                if not self.acted:
                    r.log("closer_acting", reason=why, qty=b.qty)
                self.acted = True
                until = min(close - timedelta(seconds=10), r.now() + timedelta(minutes=2))
                if r.guarded(r.close_out, f"closer_{why}", until):
                    self.acted, self.bare_since, self.alone_since = False, None, None
                continue
            r.sleep(IDLE_S if qty == 0 else LOOK_S)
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
        beat = pulse.Pulse("paper-closer").start()
        try:
            r = Runner(cfg, broker, lambda *x: [], log=log, sleep_fn=beat.sleep, quote_fn=lambda s: iex_quote(s, key, secret))
            return 0 if Closer(r, every(30, lambda: runner_at_work(repo, token))).run(a.max_minutes) else 1
        finally:
            beat.stop()


if __name__ == "__main__":
    raise SystemExit(main())
