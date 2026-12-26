"""The last minute before the opening auction, without a broker: do all orders arrive before 09:28:00?   python -m discovery.dispatch

Model, not a measurement. The free tape is 15 minutes late, so the prices up to 09:12:00 can be asked for from 09:27:00. Then: ``pages`` reads,
the book is computed, orders go out ``lanes`` at a time, largest expected gain first. The broker answers after a random time and refuses more
than ``limit`` calls in any 60 seconds (reads and orders together); a refused call waits and is sent again. An order counts only if its
answer came before 09:28:00. Orders are only sent while the buying power left covers them."""
import json

import numpy as np

CASES = {"as hoped": {}, "answers three times slower": {"answer": .9}, "answers slow with long tails": {"answer": .6, "tail": 1.2}, "prices come 15 s late": {"late": 15}, "prices come 30 s late": {"late": 30}, "prices come 50 s late": {"late": 50}, "the book needs 20 s": {"think": 20},
         "300 orders": {"orders": 300}, "one order at a time": {"lanes": 1}, "one at a time, slow": {"lanes": 1, "answer": .9}, "buying power cut to a third": {"power": .33}, "a third of the prices missing": {"missing": .33}, "60 calls already used in that minute": {"used": 60}}


def morning(rng, orders=150, pages=8, late=1.0, think=4.0, lanes=10, answer=.3, tail=.5, limit=200, power=2.0, missing=0.0, used=0, gross=.42):
    wait = lambda: answer * float(np.exp(rng.normal(0, tail)))                                          # noqa: E731
    calls = [0.0] * used
    now = late

    def send(t):
        """When a call sent at t may really leave, by the rolling minute."""
        while True:
            recent = [x for x in calls if x > t - 60]
            if len(recent) < limit:
                calls.append(t)
                return t
            t = min(recent) + 60.01
    for _ in range(pages):
        now = send(now) + wait()
    now += think
    n = int(round(orders * (1 - missing)))
    size = np.sort(rng.exponential(1, n))[::-1]
    size *= gross * n / orders / size.sum()
    free, done, left, spent = np.full(lanes, now), 0, power, 0.0
    for q in size:
        i = int(np.argmin(free))
        if q > left:
            continue
        t = send(free[i])
        free[i] = t + wait()
        if free[i] < 60:                                                                            # seconds after 09:27:00
            done, spent, left = done + 1, spent + q, left - q
    return done / orders, spent / gross


def main():
    for name, k in CASES.items():
        rng = np.random.default_rng(1)
        x = np.array([morning(rng, **k) for _ in range(400)])
        print(json.dumps({"case": name, "orders_in_time": round(float(x[:, 0].mean()), 3), "worst_5pct_of_mornings": round(float(np.quantile(x[:, 0], .05)), 3), "of_the_money": round(float(x[:, 1].mean()), 3)}))


if __name__ == "__main__":
    main()
