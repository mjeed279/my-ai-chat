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
import random
from collections import Counter
from datetime import timedelta

from tests.trading.test_network_faults import FAULTS, Killed, boom, ours_working, session
from tests.trading.test_paper import calls, history, utc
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


def storm(seed):
    rng = random.Random(seed)
    data = history(walk(rng))
    p, names = rng.choice((0.002, .01, .05, .15, .4)), rng.sample(sorted(FAULTS), rng.choice((1, 3, len(FAULTS))))
    calm = [utc(9, 30) + timedelta(minutes=rng.uniform(0, 330)) for _ in range(2)]      # the storm blows between two moments
    lo, hi = (min(calm), max(calm)) if rng.random() < .5 else (utc(9, 0), HEAL)
    kills = sorted(utc(9, 40) + timedelta(minutes=rng.uniform(0, 330)) for _ in range(rng.choice((0, 0, 1, 3))))
    kw = dict(partial=rng.choice((None, None, 3)), exit_delay=rng.choice((0, 0, 3, 25)), stop_leg=rng.random() > .1, price=rng.random() > .1)
    old, clock, fake, runs, sides = [], None, None, [], []

    def plan(i, method, path, at):
        if kills and at >= kills[0]:
            if method != "GET" or rng.random() < .05:            # mostly at the worst moment
                kills.pop(0)
                return boom(Killed), rng.choice(("before", "after"))
        if lo <= at < min(hi, HEAL) and rng.random() < p:
            return FAULTS[rng.choice(names)], rng.choice(("before", "after"))
        return None
    for _ in range(6):
        earlier = list(old)
        r, fake, wire, clock = session(plan, start=utc(9, 31), data=data, fake=fake, clock=clock, **({} if fake else kw))
        if not hasattr(fake, "held_at_entry"):
            fake.held_at_entry, send = [], fake.submit_entry

            def watched(*a):
                fake.held_at_entry.append(fake.position("QQQ"))
                return send(*a)
            fake.submit_entry = watched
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
        runs.append(r)
        try:
            r.run(max_minutes=400)
            sides += wire.signs
            break
        except Killed:
            sides += wire.signs
            old.append(list(r.events))
            clock.sleep(rng.choice((8, 40, 300)))
    return fake, runs, sides


def flaws(seed):
    b, runs, signs = storm(seed)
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
    if any(b.held_at_entry):
        out.append("an entry on top of a position")
    if b.position("QQQ") is not None:
        out.append(f"not flat: {b.position('QQQ')}")
    if ours_working(b):
        out.append(f"still working: {ours_working(b)}")
    ex = {i: [(t.replace(tzinfo=exposure.NY), q) for t, q, _ in v] for i, v in b.executions("QQQ", "").items()}
    rep = exposure.report(b.orders_, "t", b.c.now(), (), ex)
    if rep["status"] != "ok" and not any(r.failed for r in runs):
        out.append(f"{rep['status']} and no red job: {rep.get('worst_no_stop_s', rep.get('error'))}")
    return out, runs, b, rep["status"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", default="0:200")
    a, z = map(int, ap.parse_args().seeds.split(":"))
    bad, n, seen = 0, 0, Counter()
    for s in range(a, z):
        try:
            f, runs, b, st = flaws(s)
        except Exception as e:                                    # the run itself died: the worst flaw
            f, b, st = [f"died: {type(e).__name__}: {e}"], None, "died"
        n += len(calls(b, "entry")) if b else 0
        seen[st] += 1
        if f:
            bad += 1
            print(s, f, flush=True)
    print(f"{z - a} sessions, {n} entries, {bad} with a flaw; exposure {dict(seen)}")
