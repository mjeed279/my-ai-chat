"""The best book is found, is the same from any start, and leaves nothing of the common bets."""
import unittest

import numpy as np

from discovery.joint import best


def problem(seed, n, bets):
    g = np.random.default_rng(seed)
    v = g.uniform(.008, .08, n)
    A = np.linalg.qr(g.normal(size=(n, bets)))[0]
    return dict(e=g.normal(0, .02, n) * 3 * v, v=v, A=A, fixed=4.6e-4, k=.2 * v * g.uniform(.01, 1, n), risk=100 * v * v, up=np.ones(n, bool), down=g.random(n) > .1, cap=.02)


def gain(w, q):
    s = np.abs(w)
    return (q["e"] * w - q["fixed"] * s - q["k"] * s ** 1.5 - q["risk"] * s * s / 2).sum()


class Book(unittest.TestCase):
    def test_same_from_any_start_even_when_few_names_are_worth_it(self):
        for seed in range(60):
            n, bets = [(1000, 25), (200, 25), (60, 25), (30, 20)][seed % 4]
            q = problem(seed, n, bets)
            w = best(**q)
            g = np.random.default_rng(seed)
            for scale in (.01, .3):
                other = best(**q, price=g.normal(0, scale, bets))
                self.assertLess(np.abs(w - other).sum(), 1e-4 * max(np.abs(w).sum(), 1e-3), (seed, scale))
            self.assertLess(np.abs(q["A"].T @ (w * q["v"])).max(), 1e-8)
            self.assertLessEqual(np.abs(w).max(), .02 + 1e-12)
            self.assertFalse((w[~q["down"]] < 0).any())

    def test_no_neutral_change_is_better(self):
        for seed in range(10):
            q = problem(seed, 200, 10)
            w, g = best(**q), np.random.default_rng(seed)
            B = q["A"] * q["v"][:, None]
            for _ in range(200):
                d = g.normal(size=200) * (np.abs(w) > 1e-5) * (np.abs(w) < .0199)
                on = d != 0
                d[on] -= B[on] @ np.linalg.lstsq(B[on], d[on], rcond=None)[0]
                x = w + 1e-6 * d
                self.assertLessEqual(gain(x, q), gain(w, q) + 1e-12)

    def test_nothing_worth_its_costs(self):
        q = problem(1, 100, 10)
        q["e"] = q["e"] * 0
        self.assertEqual(np.abs(best(**q)).sum(), 0)


if __name__ == "__main__":
    unittest.main()
