"""The day book kept like a ledger, order by order, with exits that could really have been made. (v6 of the accounts)

    python -m discovery.honest --panel P --auctions A --pre F --preds DIR --manifest discovery/manifest.json --first 2019-01-02 --last 2023-12-29 --out out

Dates are the days of the trades, not of the decisions. The sessions are those of the exchange's calendar, none left out: each is in the
average, traded or not. A session whose data or predictions are missing, in the judged days or in the ten that settle them, stops the run
before any number: INCOMPLETE is neither PASS nor FAIL. The same check of the prices runs alone, before anything is learned (``discovery.gate``).
All numbers are printed together at the very end: a run that breaks has shown nothing. Predictions end with the last judged day; the later prices are read by the ledger only.
- An order for the opening auction is filled if the auction was printed. If that print is 20 % or more away from the tape, the trade is kept
  and the WORSE of the two prices for us is taken. The closing auction likewise.
- No closing auction: the position is stuck. It is valued at the last price but sold only in the next opening auction there is, at three
  times the usual cost; none in ten sessions, or no data to show one: all of it is lost. Every such night is counted as a breach of "no
  positions overnight". The result is booked on the day of the exit; an exit after the last day that is judged is booked on that last day
  and counted. Prices after the last day serve for nothing else. Every cent of every position must be in the series, or the run stops.
- What is stuck takes up the account: its last value and the new orders together stay within it, because its sale in an opening auction does
  not pay for the purchases of the same auction. New orders are cut in proportion, before the opening, by what is known then.
- Shares are counted from the raw price of 09:12, or the raw close of the evening. No trade if
  the price of 09:12 is over 30 % away from the raw close (a split, or a storm): seen that morning, nothing is taken from later adjustments.
- Fall of the account from its highest value, the starting balance included, in parts of the starting balance.
- t: Newey-West with 10 lags, fixed. Bootstrap: stationary, blocks of 10 days on average, 10,000 draws, seed 20261226."""
import argparse
import hashlib
import json
import os
from datetime import date, timedelta

import numpy as np

from discovery import joint as J
from discovery import score as S
from discovery import signals as G
from discovery.calendar_nyse import SHORT, sessions
from discovery.learn3 import Auctions
from discovery.risk import Neutral

GAMMA, TIMES, RULE, CAP, EQUITY, LAGS, BLOCK, DRAWS, SEED = 100.0, 2.0, "no_ssr", 0.02, 1e5, 10, 10, 10000, 20261226


class Incomplete(SystemExit):
    """The data or the models failed, not the strategy."""

    def __init__(self, why):
        print(json.dumps({"verdict": "INCOMPLETE", "why": why}), flush=True)
        super().__init__(3)


def predictions(folder, manifest, days):
    """The mean of exactly the files of the manifest: every one there, its fingerprint and its days checked, nothing else read.
    ``days`` are those up to the last judged one; a file that goes on after it is refused."""
    want, found = json.load(open(manifest))["files"], {}
    for root, _, names in os.walk(folder):
        for n in names:
            if n in want:
                if n in found:
                    raise Incomplete(f"{n} is there twice")
                found[n] = os.path.join(root, n)
    if set(found) != set(want):
        raise Incomplete(f"missing predictions: {sorted(set(want) - set(found))}")
    out = []
    for n, path in sorted(found.items()):
        z = np.load(path)
        h = hashlib.sha256(z["pred"].tobytes()).hexdigest()
        if want[n] and h != want[n]:
            raise Incomplete(f"{n} is not the file that was frozen: {h}")
        if len(z["days"]) != len(days) or not (z["days"] == days).all():
            raise Incomplete(f"{n}: other days, {z['days'][0]} to {z['days'][-1]}")
        print(n, h, z["days"][0], z["days"][-1])
        out.append(z["pred"].astype(np.float32))
    return np.mean(out, 0)


# from run 51961724887 (``gate --measure``, 1246 sessions of 2019-2023): twice the worst gap; for 09:12 half of the worst share
LIMITS = {"universe": 1.0, "opening auctions": 0.928, "closing auctions": 0.81, "prices by 09:12": 0.126, "prices at 15:33": 0.956}


def coverage(t, i, universe, opened, closed, morning, late=None):
    """What there is for one session: decided at row t, traded at row i. Shares of the universe; no price is looked at, only whether it is there."""
    u = universe[t]
    part = lambda x: float(np.isfinite(x)[u].mean()) if u.any() else 0.0                                 # noqa: E731
    r = {"universe": float(u.sum()) / 1000, "opening auctions": part(opened[i]), "closing auctions": part(closed[i]), "prices by 09:12": part(morning[i])}
    return r if late is None else r | {"prices at 15:33": part(late[t])}


def sample(first, end, settle, days, pred, universe, opened, closed, morning, known=(), late=None):
    """The decisions of every session of the calendar from ``first`` to ``end``, or Incomplete. ``days``: the panel's, to the last that settles.
    A session is whole if its day and the one before it are in the panel and every share of ``coverage`` reaches its limit (``LIMITS``, from the
    years of development); 95 % of the universe needs a prediction (``pred`` None: not asked yet). A few missing auctions are the ledger's matter.
    ``known``: holes of the source in the years of development, named beforehand; the session stays in and the ledger treats what is stuck."""
    if any(d >= S.HOLDOUT for d in known):
        raise SystemExit("no hole of the judged years may be excused")
    plan = sessions(first, end)
    before = sessions((date.fromisoformat(plan[0]) - timedelta(10)).isoformat(), plan[0])[-2]
    after = [d for d in sessions(end, settle) if d > end]
    at, bad, on = {str(d): i for i, d in enumerate(days)}, [], []
    if len(after) < 10:
        bad.append(f"only {len(after)} sessions to settle in")
    extra = [d for d in at if plan[0] <= d <= settle and d not in set(plan) | set(after)]
    bad += [f"{d}: in the panel, not in the calendar" for d in extra]
    for prev, d in zip([before] + plan, plan):
        if d not in at or prev not in at:
            bad.append(f"{d}: not in the panel" if d not in at else f"{d}: the day before it, {prev}, is not in the panel")
            continue
        t, i = at[prev], at[d]
        if i != t + 1:
            bad.append(f"{d}: does not follow {prev} in the panel")
            continue
        have = coverage(t, i, universe, opened, closed, morning, late)
        bad += [f"{d}: missing data, {k} {v:.3f}" for k, v in have.items() if v < LIMITS[k] and not (k == "prices at 15:33" and prev in SHORT) and not (d in known and k == "closing auctions")]
        if pred is not None and not (universe[t].any() and np.isfinite(pred[t])[universe[t]].mean() >= .95):
            bad.append(f"{d}: missing data, predictions")
        on.append(t)
    last = universe[at[plan[-1]]] if plan[-1] in at else None
    for d in after:
        if d not in at:
            bad.append(f"{d}: a day to settle in, not in the panel")
        elif last is not None and not (last.any() and np.isfinite(opened[at[d]])[last].mean() >= LIMITS["opening auctions"]):
            bad.append(f"{d}: a day to settle in, missing data, opening auctions")
    if bad:
        raise Incomplete(bad)
    return np.array(on), np.array(plan)


def verdict(rows):
    """The conditions written down before the judging years were opened. One that fails is enough to fail."""
    r = {x["test"]: x for x in rows}
    b, no = r["the book"], lambda k, c: r[k][c]["bps"]
    n = b["notes"]
    tests = {"t at real costs 3 or more": b["real"]["t"] >= 3, "t at doubled costs 2.3 or more": b["double"]["t"] >= 2.3, "bootstrap at doubled costs: 95 % range above zero": b["double"]["bootstrap"]["low_95_bps"] > 0,
             "every year positive at doubled costs": min(b["double"]["years"].values()) > 0, "positive at doubled costs without the best 1 % of days": b["double"]["no_best_1pct_days"] > 0,
             "positive at doubled costs without 25 best and 25 worst names": no("without its 25 best and 25 worst names", "double") > 0, "positive at real costs without the 25 best names": no("without its 25 best names", "real") > 0,
             "positive at real costs with calm shorts only": no("only calm shorts", "real") > 0, "positive when illiquid": no("illiquid: 2 bp and three times the push", "real") > 0, "positive when nobody lends the hard names": no("nobody lends what moves over 7 % a day or rose 30 % in a week", "real") > 0,
             "positive at doubled costs with orders refused and half filled": no("1 order in 20 refused, 1 in 5 half filled", "double") > 0, "fall of 10 % at most": b["real"]["drawdown_pct"] <= 10 and b["double"]["drawdown_pct"] <= 10,
             "no profit with the names mixed up": no("names mixed up", "real") <= 0, "stuck at most in 1 trade of 200": n["stuck"] <= n["trades"] / 200, "never more than the account": n["gross_max"] <= 1.05}
    print(json.dumps({"verdict": "PASS" if all(tests.values()) else "FAIL", "tests": {k: bool(v) for k, v in tests.items()}}))


def draws(n, rng):
    """Indices of a stationary bootstrap, DRAWS x n, block by block of memory."""
    for _ in range(DRAWS):
        new = rng.random(n) < 1 / BLOCK
        new[0] = True
        start = np.flatnonzero(new)
        first = rng.integers(0, n, len(start))
        k = np.cumsum(new) - 1
        yield (first[k] + np.arange(n) - start[k]) % n


def told(x, days, boot=False):
    ys, eq = np.array([str(d)[:4] for d in days]), np.r_[0, np.cumsum(x)]
    r = {"bps": round(1e4 * float(x.mean()), 2), "t": round(S.tstat(x, LAGS), 2), "sharpe": round(float(x.mean() / (x.std() + 1e-12) * 252 ** .5), 2), "drawdown_pct": round(float(100 * (np.maximum.accumulate(eq) - eq).max()), 2), "no_best_1pct_days": round(1e4 * float(np.sort(x)[:-max(1, len(x) // 100)].sum() / len(x)), 2),
         "years": {y: round(1e4 * float(x[ys == y].mean()), 2) for y in sorted(set(ys))}, "worst_day_pct": round(100 * float(x.min()), 2)}
    if boot:
        rng = np.random.default_rng(SEED)
        m = np.array([x[i].mean() for i in draws(len(x), rng)])
        r["bootstrap"] = {"low_95_bps": round(1e4 * float(np.quantile(m, .025)), 2), "high_95_bps": round(1e4 * float(np.quantile(m, .975)), 2), "chance_not_positive": round(float((m <= 0).mean()), 4)}
    return r


def raw_prices(p, x, pre, late=None):
    """The prices as the ledger pays them, before any split: the auctions through the day's factor, the morning as it was seen. The gate
    asks this and nothing else, so what it finds whole is what the ledger will find. A price that is not above zero is no price."""
    n, f = len(p.days), p.c / p.raw
    m, k = np.full_like(p.raw, np.nan), min(n, len(pre["days"]))
    m[:k] = pre["p912"][:k]
    out = {"opened": x["ao"][:n] / f, "closed": x["ac"][:n] / f, "morning": m}
    if late is not None:
        out["late"] = late["price"][:n] * f
    with np.errstate(all="ignore"):
        return {a: np.where(np.isfinite(v) & (v > 0), v, np.nan) for a, v in out.items()}


class Ledger:
    def __init__(self, p, z, x, pre):
        """Raw prices only. ``z``: the panel's file, ``x``: the auctions', ``pre``: the morning's."""
        n = len(p.days)
        f = p.c / p.raw
        self.p, self.f, self.n = p, f, n
        r = raw_prices(p, x, pre)
        self.ao, self.ac, self.vo, self.vc = r["opened"], r["closed"], x["vo"][:n], x["vc"][:n]
        self.open, self.close = p.o / f, p.raw
        self.morning = m = r["morning"]
        with np.errstate(all="ignore"):
            self.ex = np.abs(m / G.lag(p.raw, 1) - 1) > .3                             # what the raw prices themselves say at 09:12
        self.sigma = np.nan_to_num(np.clip(G.rstd(p.ret, 63), .005, .3), nan=.05)

    def run(self, wish, on, equity=EQUITY, push=.1, base=1e-4, drop=None, part=None):
        """``wish``: rows of decisions. Returns the day's result, its cost, both in parts of the equity and by day of trade, and the notes."""
        gain, cost, late = np.zeros(self.n), np.zeros(self.n), []
        names = np.zeros((2, wish.shape[1]))
        big, gross, trades, notes, short_gain = 0.0, [], 0, {"stuck": 0, "lost": 0, "far_open": 0, "far_close": 0, "no_trade_gap_over_30pct": 0, "no_opening_auction": 0, "stuck_gain": 0.0, "far_gain": 0.0, "stuck_dollars_max": 0.0, "settled_after_the_end": 0, "settled_after_the_end_gain": 0.0, "days_cut_for_room": 0}, np.zeros(wish.shape[1])
        end, held, items = int(max(on)) + 1, [], 0.0                                           # held: (first day it is free again, dollars at the last price)
        for t in on:
            d, stuck = t + 1, 0.0
            j = np.flatnonzero(wish[t])
            room = sum(v for y, v in held if y >= d) / equity                                  # sold in this very opening: still in the way
            if not len(j):
                gross.append(room)
                continue
            w = wish[t, j].astype(float)
            ref = np.where(np.isfinite(self.morning[d, j]) & (self.morning[d, j] > 0), self.morning[d, j], self.close[t, j]).astype(float)
            planned = np.abs(w).sum()
            if planned + room > 1 and room > 0:
                w = w * max(0.0, 1 - room) / planned
                notes["days_cut_for_room"] += 1
            shares = np.round(w * equity / np.maximum(ref, 1))
            if part is not None:
                shares = np.trunc(shares * part[t, j])
            if drop is not None:
                shares = np.where(drop[t, j], 0, shares)
            ex = self.ex[d, j] & (shares != 0)
            notes["no_trade_gap_over_30pct"] += int(ex.sum())
            miss = ~np.isfinite(self.ao[d, j]) & (shares != 0) & ~ex
            notes["no_opening_auction"] += int(miss.sum())
            shares = np.where(ex | miss, 0, shares)
            k = shares != 0
            j, shares = j[k], shares[k]
            side = np.sign(shares)
            a, tape = self.ao[d, j].astype(float), self.open[d, j].astype(float)
            far = ~(np.abs(a / tape - 1) < .2) & np.isfinite(tape)
            entry = np.where(far, np.where(side > 0, np.fmax(a, tape), np.fmin(a, tape)), a)
            notes["far_open"] += int(far.sum())
            c, last = self.ac[d, j].astype(float), self.close[d, j].astype(float)
            none = ~np.isfinite(c)
            farc = ~none & ~(np.abs(c / last - 1) < .2) & np.isfinite(last)
            notes["far_close"] += int(farc.sum())
            out = np.where(farc, np.where(side > 0, np.fmin(c, last), np.fmax(c, last)), c)
            size = np.abs(shares) * entry
            move = lambda v, s, q: base + push * s * np.sqrt(q / np.maximum(np.nan_to_num(v, nan=1e4), 1e4))          # noqa: E731
            s = self.sigma[t, j].astype(float)
            fee = size * move(self.vo[d, j], s, size) + size * S.SEC / 2 + np.abs(shares) * .000166 / 2
            back = size * move(self.vc[d, j], s, size) + size * S.SEC / 2 + np.abs(shares) * .000166 / 2
            g = shares * (np.where(none, 0, out) - entry)
            for i in np.flatnonzero(none):
                y = next((y for y in range(d + 1, min(d + 11, self.n)) if np.isfinite(self.ao[y, j[i]])), None)
                value = abs(shares[i]) * float(last[i] if np.isfinite(last[i]) else entry[i])
                held.append((y if y is not None else d + 10, value))
                if y is not None and y > end:
                    notes["settled_after_the_end"] += 1
                notes["stuck"] += 1
                stuck += size[i]
                if y is None:
                    notes["lost"] += 1
                    g[i], back[i] = -size[i] * (1 if side[i] > 0 else 2), 0
                    late.append((str(self.p.names[j[i]]), str(self.p.days[d]), "never", round(float(g[i]))))
                    gain[d] += g[i]
                else:
                    split = float(self.f[y, j[i]] / self.f[d, j[i]])                      # one share then may be several now
                    g[i] = shares[i] * (float(self.ao[y, j[i]]) * split - entry[i])
                    back[i] *= 3
                    late.append((str(self.p.names[j[i]]), str(self.p.days[d]), str(self.p.days[y]), round(float(g[i]))))
                    gain[min(y, end)] += g[i]
                    cost[min(y, end)] += back[i]
                    if y > end:
                        notes["settled_after_the_end_gain"] += float(g[i] - back[i])
                notes["stuck_gain"] += float(g[i])
            fine = ~none
            gain[d] += g[fine].sum()
            cost[d] += fee.sum() + back[fine].sum()
            notes["far_gain"] += float(g[far | farc].sum())
            notes["stuck_dollars_max"] = max(notes["stuck_dollars_max"], stuck)
            items += float((g - fee - back).sum())
            np.add.at(names[0], j, g - fee - back)
            np.add.at(short_gain, j[side < 0], (g - fee - back)[side < 0])
            trades += len(j)
            gross.append(size.sum() / equity + room)
            big = max(big, float(size.max() / equity) if len(size) else 0)
        notes |= {"trades": trades, "gross": round(float(np.mean(gross)), 3), "gross_max": round(float(np.max(gross)), 3), "largest_position": round(big, 4), "trades_a_day": round(trades / len(on), 1)}
        d = np.asarray(on) + 1
        if abs(gain[d].sum() - cost[d].sum() - items) > 1e-6 * max(1, abs(items)) + .01:
            raise SystemExit(f"the series has {gain[d].sum() - cost[d].sum():.2f}, the positions {items:.2f}")
        for q in ("stuck_gain", "far_gain", "stuck_dollars_max", "settled_after_the_end_gain"):
            notes[q] = round(notes[q])
        return gain[d] / equity, cost[d] / equity, notes, names[0], short_gain, late


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("auctions", "data/auctions.npz"), ("pre", "data/pre.npz"), ("preds", ""), ("manifest", "discovery/manifest.json"), ("last", "2023-12-29"), ("first", "2019-01-03"), ("out", "out"), ("holdout", ""), ("settle", ""), ("known", "")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    a.settle = a.settle or a.last
    if max(a.last, a.settle) >= S.HOLDOUT and a.holdout != "opened-once-after-the-review":
        raise SystemExit("these years are kept back")
    p, whole = G.Panel(a.panel, last=a.last), G.Panel(a.panel, last=a.settle)            # whole: only for the ledger, which sells what is stuck
    x, pre = dict(np.load(a.auctions)), dict(np.load(a.pre))
    m = min(len(whole.days), len(pre["days"]))
    if not ((x["days"][:len(whole.days)] == whole.days).all() and (x["names"] == p.names).all() and (pre["names"] == p.names).all() and (pre["days"][:m] == whole.days[:m]).all()):
        raise Incomplete("the files have different days or names")
    pred = predictions(a.preds, a.manifest, p.days)
    L = Ledger(whole, None, x, pre)
    on, days = sample(a.first, a.last, a.settle, whole.days, pred, whole.universe, L.ao, L.ac, L.morning, tuple(a.known.split(",")) if a.known else ())
    au, q = Auctions(a.auctions, p), Neutral(p)
    book = J.chosen(pred, q, p, au, "day", GAMMA, TIMES, RULE, CAP)
    quiet = [str(d) for t, d in zip(on, days) if not book[t].any()]
    print(f"trades from {days[0]} to {days[-1]}, {len(days)} sessions of the calendar, all whole; no trade by the rule on {len(quiet)}: {quiet[:20]}")
    ys = np.array([str(d)[:4] for d in days])
    for y in sorted(set(ys)):                                                             # what is missing, by year
        r = on[ys == y]
        u, d = p.universe[r], r + 1
        print(json.dumps({"year": y, "shares_a_day": round(float(u.sum(1).mean())), "with_prediction": round(float(np.isfinite(pred[r])[u].mean()), 4), "opening_auction": round(float(np.isfinite(L.ao[d])[u].mean()), 4), "closing_auction": round(float(np.isfinite(L.ac[d])[u].mean()), 4), "traded_next_day": round(float(np.isfinite(p.c[d])[u].mean()), 4),
                          "price_by_0912": round(float(np.isfinite(L.morning[d])[u].mean()), 4), "gap_over_30pct": round(float(L.ex[d][u].mean()), 4), "companies": int(u.any(0).sum()), "of_them_dead_by_the_end_of_the_data": int((u.any(0) & ~np.load(a.panel)["active"]).sum())}))
    rows, rng, vol = [], np.random.default_rng(SEED), G.rstd(p.ret, 63)

    def tell(name, wish, boot=False, times=2, **kw):
        g, c, notes, by, shorts, late = L.run(wish, on, **kw)
        r = {"test": name, "real": told(g - c, days, boot), "double": told(g - times * c, days, boot), "before": round(1e4 * float(g.mean()), 2), "cost_bps_a_side": round(1e4 * float(c.sum() / (2 * notes["gross"] * len(on) + 1e-9)), 2), "notes": notes}
        rows.append(r)
        return by, shorts, late, g - c
    by, shorts, late, net = tell("the book", book, True)
    only = lambda rule: J.chosen(pred, q, p, au, "day", GAMMA, TIMES, rule, CAP)                                       # noqa: E731
    tell("only calm shorts", only("calm_shorts"))
    tell("illiquid: 2 bp and three times the push", book, True, base=2e-4, push=.3)
    tell("account of 25000", book, equity=25e3)
    tell("account of 1000000", book, equity=1e6)
    best, worst, none = np.argsort(-by), np.argsort(by), np.zeros(p.ret.shape, bool)

    def without(cols, only_shorts=False):
        z = none.copy()
        z[:, cols] = True
        return z & (book < 0) if only_shorts else z
    tell("without its 25 best names", book, drop=without(best[:25]))
    tell("without its 25 best and 25 worst names", book, drop=without(np.r_[best[:25], worst[:25]]))
    tell("nobody lends the 25 names whose shorts earned most", book, drop=without(np.argsort(-shorts)[:25], True))
    hard = (vol > .07) | (G.rsum(p.ret, 5) > .3)
    tell("nobody lends what moves over 7 % a day or rose 30 % in a week", book, drop=hard & (book < 0))
    tell("nobody lends anything over 4.5 % a day", book, drop=(vol > .045) & (book < 0))
    part = np.where(rng.random(book.shape) < .05, 0, np.where(rng.random(book.shape) < .2, .5, 1))
    tell("1 order in 20 refused, 1 in 5 half filled", book, part=part)
    mixed = pred.copy()
    for t in on:
        j = np.flatnonzero(np.isfinite(pred[t]))
        mixed[t, j] = pred[t, rng.permutation(j)]
    tell("names mixed up", J.chosen(mixed, q, p, au, "day", GAMMA, TIMES, RULE, CAP))
    for r in rows:
        print(json.dumps(r))
    print("stuck:", late[:40])
    verdict(rows)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "honest.npz"), days=days, net=net)
    json.dump(rows, open(os.path.join(a.out, "honest.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
