"""Whole sessions in which many things fail at once: requests, replies, bars, the process itself.

Not a test module: ``python -m tests.trading.storm --seeds 0:500`` for a long search;
``test_storm.py`` runs a fixed part of it. Everything follows from the seed.

Whatever happens until 15:30, when the network heals, this must hold:
  - no entry reaches the broker twice and none is larger than the cap;
  - the position is never on the other side of its entry, and never larger than it;
  - no entry while another position is open;
  - at the end the account holds nothing of ours and no order of ours works;
  - a session with more than five seconds without a stop is never reported as a success.
"""
import argparse
import heapq
import json
import random
import threading
from collections import Counter
from datetime import timedelta

from tests.trading.stop_fake import StopAlpaca, StopWire, moving
from tests.trading.test_closer import beside
from tests.trading.test_network_faults import FAULTS, Killed, boom, ours_working, session
from tests.trading.test_paper import Clock, FakeAlpaca, calls, history, utc
from trading import exposure, run_journal

HEAL = utc(15, 30)


def walk(rng):
    """A day with several breakouts, both ways, some of them through the stop."""
    level, out, m = 100.0, [], 0
    while m < 390:
        n = rng.choice((5, 12, 30, 45, 60))
        out += [level] * n
        m += n
        level = 100.0 + rng.choice((-1.5, -.8, -.7, -.3, 0, .2, .3, .7, .8, 1.5))
    return lambda m: out[m]


class Shared(Clock):
    """One clock for several processes. Each runs in its thread, one at a time: a sleep hands over to
    whoever wakes first. So the order of everything follows from the seed alone."""

    def __init__(self, start):
        super().__init__(start)
        self.cond, self.heap, self.turn, self.count, self.errors = threading.Condition(), [], None, 0, []

    def sleep(self, s):
        me = threading.get_ident()
        with self.cond:
            self.count += 1
            heapq.heappush(self.heap, (self.t + timedelta(seconds=max(0.0, s)), self.count, me))
            self._next()
            self.cond.wait_for(lambda: self.turn == me)

    def _next(self):
        if self.heap:
            t, _, self.turn = heapq.heappop(self.heap)
            self.t = max(self.t, t)
        else:
            self.turn = None
        self.cond.notify_all()

    def together(self, *bodies):
        ready = threading.Barrier(len(bodies) + 1)

        def go(n, body):
            me = threading.get_ident()
            with self.cond:
                heapq.heappush(self.heap, (self.t, n - len(bodies), me))
            ready.wait()
            with self.cond:
                self.cond.wait_for(lambda: self.turn == me)
            try:
                body()
            except BaseException as e:                            # noqa: BLE001 a process that died is a finding
                self.errors.append(e)
            finally:
                with self.cond:
                    self._next()
        threads = [threading.Thread(target=go, args=x, daemon=True) for x in enumerate(bodies)]
        for t in threads:
            t.start()
        ready.wait()
        with self.cond:
            self._next()
        for t in threads:
            t.join()
        if self.errors:
            raise self.errors[0]


def storm(seed, closer=False, mode=None, near=False, family=False, speed=0.35, calm_=False, hard=False, bold=False):
    """``closer``: the independent closer runs beside the runner, on its own connection, and the
    runner may die for good. ``mode``: the exit to use, "cancel" or "stop", both on the same broker
    that can move stops, with the same faults at the same moments of the seed. Every request then takes a moment, so the two meet inside each other's.
    ``speed``: 1 = a slow broker, 0.42 s a request; 0.35 = as measured live on 2026-12-24 (0.14 s in the median).
    ``calm_``: the same day without a single fault or death: whatever is late then is our own doing."""
    # ``bold``: enters although the broker is slow or loses answers. The runner refuses that, and with it nearly every entry
    # of a bad day: without ``bold`` the protection is hardly tested.
    rng = random.Random(seed)
    data = history(walk(rng))
    p, names = rng.choice((0.002, .01, .05, .15, .4)), rng.sample(sorted(FAULTS), rng.choice((1, 3, len(FAULTS))))
    calm = [utc(9, 30) + timedelta(minutes=rng.uniform(0, 330)) for _ in range(2)]      # the storm blows between two moments
    lo, hi = (min(calm), max(calm)) if rng.random() < .5 else (utc(9, 0), HEAL)
    kills = sorted(utc(9, 40) + timedelta(minutes=rng.uniform(0, 330)) for _ in range(rng.choice((0, 0, 1, 3))))
    if calm_:
        p, kills = 0.0, []
    n_kills = len(kills)
    kw = dict(partial=rng.choice((None, None, 3)), exit_delay=rng.choice((0, 0, 3, 25)), stop_leg=rng.random() > .1, price=rng.random() > .1)
    if mode:
        kw.update(near=near, family=family)
    if hard:                                                     # everything seen or feared around a move, at once
        h = random.Random(seed + 7)
        dark = sorted(utc(9, 40) + timedelta(minutes=h.uniform(0, 330)) for _ in range(3))
        kw.update(race=h.choice(("full", "part", "part_shown", "rest")), late=h.choice((None, .3, 1, 4, 15)), exec_lag=h.choice((0, 1, 3)), parts=h.random() < .5,
                  quote_age=lambda now: None if any(d <= now < d + timedelta(seconds=90) for d in dark) else 0.5)
    old, clock, fake, runs, sides, overs = [], Shared(utc(9, 31)) if closer else None, None, [], [], []
    state = {"working": False, "watch": None}
    deaths, failed = [], []                                       # when the runner died; when a request failed
    lag = random.Random(seed + 1)

    def plan(i, method, path, at):
        if kills and at >= kills[0]:
            if method != "GET" or rng.random() < .05:            # mostly at the worst moment
                kills.pop(0)
                deaths.append(at)
                return boom(Killed), rng.choice(("before", "after"))
        if lo <= at < min(hi, HEAL) and rng.random() < p:
            failed.append(at)
            return FAULTS[rng.choice(names)], rng.choice(("before", "after"))
        return None
    def slow(wire):
        def send(*a):
            clock.sleep(speed * lag.uniform(.02, .4))
            try:
                return wire(*a)
            finally:
                clock.sleep(speed * lag.uniform(.02, .4))
        return send

    def watcher():
        c, cr, wire = beside(fake, clock, alive, plan2)
        if mode:
            wire = StopWire(fake, plan2)
            cr.exit_mode, cr.quote_fn = mode, fake.quote
        cr.broker.http = slow(wire)
        state["watch"] = c.run(max_minutes=400)
        sides.extend(wire.signs)
        overs.append(wire.over)
        state["closer"] = cr

    def alive():
        if clock.now() < HEAL and lag.random() < p:
            raise RuntimeError("GitHub does not answer")
        return state["working"]

    def plan2(i, method, path, at):
        if lo <= at < min(hi, HEAL) and lag.random() < p:
            failed.append(at)
            return FAULTS[lag.choice(names)], lag.choice(("before", "after"))
        return None

    def runner():
        nonlocal fake
        for n in range(6):
            state["working"] = True
            try:
                if one(n):
                    return
            finally:
                state["working"] = False
            if closer and rng.random() < .3:
                return                                            # nobody starts it again
            clock.sleep(rng.choice((8, 40, 300)))

    def one(n):
        nonlocal fake, clock
        earlier = list(old)
        if mode:
            clock = clock or Clock(utc(9, 31))
            r, fake, wire, clock = moving(plan, data=data, fake=fake or StopAlpaca(clock, data, **kw), clock=clock, mode=mode)
        else:
            r, fake, wire, clock = session(plan, start=utc(9, 31), data=data, fake=fake, clock=clock, **({} if fake else kw))
        if not hasattr(fake, "held_at_entry"):
            fake.held_at_entry, send = [], fake.submit_entry

            def watched(*a):
                fake.held_at_entry.append(fake.position("QQQ"))
                return send(*a)
            fake.submit_entry = watched
        if bold:
            r.broker.slow = lambda: None
        bars = r.bars_fn

        def shaky(*a, bars=bars):
            if clock.now() < HEAL and rng.random() < p:
                raise RuntimeError("no bars")
            return bars(*a)
        r.bars_fn = shaky

        def unknown(day, earlier=earlier):
            lost = run_journal.Unknown()
            sure = set()
            for ev in earlier:
                lost = run_journal.Unknown(run_journal.open_ids(ev, lost))
                sure |= run_journal.confirmed_ids(ev, day)
            lost.confirmed = frozenset(sure)
            return lost
        r.earlier_fn, r.earlier_read = unknown, False
        if closer:
            r.broker.http = slow(wire)
        runs.append(r)
        try:
            r.run(max_minutes=400)
            return True
        except Killed:
            old.append(list(r.events))
            return False
        finally:
            sides.extend(wire.signs)
            overs.append(wire.over)
    if closer:
        fake = (StopAlpaca if mode else FakeAlpaca)(clock, data, **kw)
        clock.together(runner, watcher)
        runs.append(state["closer"])
        state["closer"].failed = state["closer"].failed or not state["watch"]
        sides.sort(key=lambda x: x[0])
    else:
        runner()
    fake.faults = {"rate": p, "kinds": names, "kills": n_kills, "exit_delay": kw["exit_delay"], "partial": kw["partial"]}
    fake.deaths, fake.failed, fake.over = deaths, failed, max(overs)
    return fake, runs, sides


def blame(b, rep) -> list:
    """Every stretch over the limit: which part of the trade, how long, and what happened in it."""
    out = []
    for x in rep["positions"]:
        s, e = exposure.ts(x["start"]), exposure.ts(x["end"])
        for part, sec in ((k, x[f"{k}_no_stop_s"]) for k in ("entry", "exit", "other")):
            if sec <= exposure.LIMIT_S:
                continue
            a, z = (s, s + timedelta(seconds=sec)) if part == "entry" else (e - timedelta(seconds=sec), e) if part == "exit" else (s, e)
            n = sum(a <= t <= z for t in b.failed)
            sent = [c[1] for c in calls(b, "exit") if part == "exit" and a <= c[1] <= z]
            own = (sent[0] - a).total_seconds() if sent else sec            # until the sale was sent: that is ours. The rest is the broker's
            delay = b.faults["exit_delay"]
            if part == "exit" and sent and own <= exposure.LIMIT_S and delay and sec - delay <= exposure.LIMIT_S:
                why = "slow fill"
            elif any(a - timedelta(seconds=2) <= t <= z for t in b.deaths):
                why = "runner died"
            elif n:
                why = "requests failed"
            else:
                why = "our own time"
            out.append({"part": part, "s": sec, "why": why, "failed_requests": n, **({"until_sent_s": round(own, 3)} if part == "exit" else {})})
    return out


def flaws(seed, closer=False, mode=None, **more):
    b, runs, signs = storm(seed, closer, mode, **more)
    out, ids = [], [c[-1] for c in calls(b, "entry")]
    if len(ids) != len(set(ids)):
        out.append("an entry twice")
    entries = sorted((c[1], c[2] * c[3]) for c in calls(b, "entry"))
    if any(abs(q) * 101.6 > 5100 for _, q in entries):
        out.append("an entry above the cap")
    for t, q in signs:
        last = next((n for at, n in reversed(entries) if at <= t), 0)
        if q * last < 0 or abs(q) > abs(last):
            out.append(f"position {q} after an entry of {last} at {t}")
            break
    if b.over > 0:                                                # two sales for the same shares worked at once, filled or not
        out.append(f"{b.over} shares more on sale than were held")
    if any(b.held_at_entry):
        out.append("an entry on top of a position")
    if b.position("QQQ") is not None:
        out.append(f"not flat: {b.position('QQQ')}")
    if ours_working(b):
        out.append(f"still working: {ours_working(b)}")
    if mode:
        b.exec_lag = 0                                            # by now everything is listed
        if any(len(v) > 1 for v in b.asked.values()):
            out.append("one stop asked to be moved under two ids")
    ex = {i: [(t.replace(tzinfo=exposure.NY), q) for t, q, _ in v] for i, v in b.executions("QQQ", "").items()}
    rows = b.orders_ if not mode else moving(fake=b, clock=b.c, data=b.bars)[0].broker.with_replaced(b.orders_)
    rep = exposure.report(rows, "t", b.c.now(), (), ex)
    if rep["status"] != "ok" and not any(r.failed for r in runs):
        out.append(f"{rep['status']} and no red job: {rep.get('worst_no_stop_s', rep.get('error'))}")
    if more.get("calm_"):                                         # nothing failed: no part of an entry may be bare for long
        late = [x["entry_no_stop_s"] for x in rep["positions"] if x["entry_no_stop_s"] > exposure.LIMIT_S]
        if late or rep["status"] == "unknown":
            out.append(f"no fault, and an entry was bare for {late}, {rep.get('error')}")
    longest = lambda k: max((x[f"{k}_no_stop_s"] for x in rep["positions"]), default=0.0)  # noqa: E731
    b.facts = {"over": blame(b, rep), **{k: longest(k) for k in ("entry", "exit", "other")}, "entries": len(ids), "exposure": rep["status"], "worst_no_stop_s": rep.get("worst_no_stop_s"), "red": any(r.failed for r in runs), "runs": len(runs),
               **({"n_moves": sum(c[0] == "move" for c in b.log), "kinds": dict(Counter(e["kind"] for r in runs for e in r.events if e["kind"].startswith(("exit_", "unsafe", "flatten_", "position_flipped", "book_")))), "n_near": sum(e["kind"] == "exit_near_stop" for r in runs for e in r.events)} if mode else {})}
    return out, runs, b, rep["status"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="0:200")
    ap.add_argument("--closer", action="store_true")
    ap.add_argument("--mode", choices=["cancel", "stop"])
    ap.add_argument("--near", action="store_true", help="every exit meets the price 0.03%% from the stop")
    ap.add_argument("--hard", action="store_true", help="also: fills during the move, a move carried out late, executions listed late, no quotes for a while")
    ap.add_argument("--family", action="store_true", help="the kinder broker: a cancelled entry takes its waiting stop along")
    ap.add_argument("--bold", action="store_true", help="enter also with a broker that is slow or loses answers")
    ap.add_argument("--speed", type=float, default=0.35, help="1 = a slow broker, 0.42 s a request; 0.35 = as measured live")
    ap.add_argument("--out", help="one JSON line a session")
    args = ap.parse_args()
    a, z = map(int, args.seeds.split(":"))
    bad, n, seen = 0, 0, Counter()
    for s in range(a, z):
        try:
            f, runs, b, st = flaws(s, args.closer, args.mode, speed=args.speed, bold=args.bold, **({"near": args.near, "family": args.family, "hard": args.hard} if args.mode else {}))
        except Exception as e:                                    # the run itself died: the worst flaw
            f, b, st = [f"died: {type(e).__name__}: {e}"], None, "died"
        n += len(calls(b, "entry")) if b else 0
        seen[st] += 1
        if args.out:
            with open(args.out, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seed": s, "closer": args.closer, "mode": args.mode, "near": args.near, "family": args.family, "hard": args.hard, "speed": args.speed, "bold": args.bold, "flaws": f, "faults": getattr(b, "faults", None), **(getattr(b, "facts", None) or {})}) + "\n")
        if f:
            bad += 1
            print(s, f, flush=True)
    print(f"{z - a} sessions, {n} entries, {bad} with a flaw; exposure {dict(seen)}")
