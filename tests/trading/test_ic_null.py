import unittest

try:
    import numpy as np
    import pandas as pd
    HAVE = True
except ImportError:
    HAVE = False


@unittest.skipUnless(HAVE, "needs numpy and pandas")
class ICNull(unittest.TestCase):
    def test_a_level_scores_negative_on_a_random_walk(self):
        from trading.ic_null import interval, random_walk
        for plain in (True, False):
            sim = random_walk(250, seed=3, plain=plain)
            for k in ("ret_open", "vwap_dist", "poc_dist"):
                mu, lo, hi = interval(sim[k], 39)
                self.assertLess(mu, -0.05, (plain, k))
                self.assertLess(hi, 0, (plain, k))

    def rows(self, pull, days=60, seed=5):
        """5-minute rows for 2 symbols; ``pull`` moves the price back towards the open."""
        rng = np.random.default_rng(seed)
        out = []
        for d in range(days):
            for s in ("A", "B"):
                lvl = rng.normal() * 5
                for m in range(15, 385, 5):
                    mv = rng.normal() * 5 - pull * lvl
                    out.append((d, s, m, lvl, mv))
                    lvl += mv
        return pd.DataFrame(out, columns=["date", "symbol", "minute", "ret_open", "move_5"])

    def test_sign_flip_null_covers_a_random_walk_and_exposes_real_reversion(self):
        from trading.ic_null import sign_flip
        r = sign_flip(self.rows(0.0), draws=60)
        self.assertLess(r["observed"], -0.05)                  # looks like reversion, is not
        self.assertGreater(r["p_at_or_below"], 0.02)
        r = sign_flip(self.rows(0.15), draws=60)
        self.assertLess(r["observed"], r["null_p05"])
        self.assertEqual(r["p_at_or_below"], 0.0)


if __name__ == "__main__":
    unittest.main()
