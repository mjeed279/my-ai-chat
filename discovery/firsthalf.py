"""A strong first half hour in the direction of the long trend: does the fund go on until the next opening? Sector funds, told in full.

    python -m discovery.firsthalf --panel P --half H --first 2017-01-03 --last 2021-12-31 --out out

At 10:00: the move from the opening in units of the usual day (20 days, by root of time). Over ``big`` and with the sign of the last 200
days: held from the opening of the 10:00 bar to the next opening. One percent of risk a fund, shared by all 19 funds. The three sizes of
``big`` that were best together in round 27 are averaged, not chosen. Costs: half a cent or 0.5 bp a side, the dearer; then doubled."""
import argparse
import json
import os

import numpy as np

from discovery import score as S
from discovery import signals as G
from discovery.etfs import GROUPS
from discovery.honest import told
from discovery.intraday import Half


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("half", "data/half.npz"), ("part", ""), ("first", "2017-01-03"), ("last", "2021-12-31"), ("out", "out")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    if a.last >= S.HOLDOUT:
        raise SystemExit("these years are kept back")
    h = Half(a.panel, a.half, a.last)
    names, p = np.array([str(x) for x in np.load(a.half)["names"]]), h.p
    day = {k: getattr(p, k)[:, h.cols] for k in ("ret", "raw")}
    vol = G.lag(G.rstd(day["ret"], 20), 1)
    cents, spy = G.lag(np.maximum(0.005 / day["raw"], 0.5e-4), 1), int(np.flatnonzero(names == "SPY")[0])
    keep = (h.days >= a.first) & np.isfinite(h.o[:, 1, spy]) & (np.arange(len(h.days)) < len(h.days) - 2)
    days = h.days[keep]

    def book(group, trend=200, bigs=(.5, 1., 1.5), exit_="next", k=0, only=0):
        g = np.flatnonzero(np.isin(names, GROUPS[group]))
        with np.errstate(all="ignore"):
            s = h.feature("sofar", k)[:, g] / (vol[:, g] * ((k + 1) / 13) ** .5)
            way = G.lag(np.sign(G.rsum(day["ret"], trend)), 1)[:, g] if trend else np.sign(s)
            side = np.mean([np.where((np.abs(s) >= b) & (np.sign(s) == way), np.sign(s), 0) for b in bigs], 0)
            if only:
                side = np.where(np.sign(side) == only, side, 0)
            entry = h.o[:, k + 1][:, g]
            move = np.nan_to_num((h.c[:, 12] * (h.next_open if exit_ == "next" else 1))[:, g] / entry - 1)
            night = np.nan_to_num(h.next_open[:, g] - 1)
            market = np.nan_to_num(h.c[:, 12, spy] * (h.next_open[:, spy] if exit_ == "next" else 1) / h.o[:, k + 1, spy] - 1)
            w = np.where(np.isfinite(entry), np.clip(np.nan_to_num(side * .01 / vol[:, g]), -2, 2), 0) / len(g)
        w = w / np.maximum(np.abs(w).sum(1, keepdims=True), 1)                                 # never more than the account
        fee = (2 * np.abs(w) * np.nan_to_num(cents[:, g])).sum(1) + np.maximum(-w, 0).sum(1) * S.BORROW * (exit_ == "next")
        return w[keep], (w * move)[keep], fee[keep], market[keep], (w * night)[keep]

    def tell(name, **k):
        w, one, fee, market, night = book(**k)
        gross = one.sum(1)
        beta = np.polyfit(market, gross, 1)[0]
        net = w.sum(1)
        same = net.mean() * market                                                              # what the same average holding of the market would have earned
        r = {"test": name, "real": told(gross - fee, days), "double": told(gross - 2 * fee, days), "above_market": told(gross - fee - beta * market, days), "beta": round(float(beta), 3), "above_constant_holding": told(gross - fee - same, days), "days_in": round(float((w != 0).any(1).mean()), 3), "gross_in": round(float(np.abs(w).sum(1).mean()), 3), "net_in": round(float(net.mean()), 3),
             "bps_of_traded": round(float(1e4 * (gross - fee).sum() / (np.abs(w).sum() + 1e-9)), 1), "night_part_bps": round(float(1e4 * night.sum(1).mean()), 2), "largest_gross": round(float(np.abs(w).sum(1).max()), 2)}
        print(json.dumps(r), flush=True)
        return r
    rows = [tell("the rule", group="sector"), tell("longs", group="sector", only=1), tell("shorts", group="sector", only=-1), tell("out at the close", group="sector", exit_="close"), tell("no trend asked", group="sector", trend=0), tell("20-day trend", group="sector", trend=20),
            tell("at 10:30", group="sector", k=1), tell("index funds", group="index"), tell("world funds", group="world"), tell("bonds and gold", group="bond_gold")]
    print("days", days[0], days[-1], len(days))
    os.makedirs(a.out, exist_ok=True)
    json.dump(rows, open(os.path.join(a.out, "firsthalf.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
