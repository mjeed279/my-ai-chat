"""Weights without the bets that only make noise: market, volatility, size, momentum, illiquidity and the ten strongest
common movements of the last year (principal components, refitted every 21 sessions from past returns alone)."""
import numpy as np

from discovery import signals as G


class Neutral:
    def __init__(self, p, k=10, start=260):
        T, N = p.ret.shape
        self.p, self.start = p, start
        vol = np.clip(G.rstd(p.ret, 63), 0.008, 0.15)
        expo = [G.crank(x, p.universe) for x in (p.beta(126), vol, p.adv, G.rsum(p.ret, 126), p.prim("illiq21"), G.rsum(p.ret, 21))]
        beta = np.nan_to_num(np.clip(p.beta(126), -1, 4), nan=1)
        M = int(p.universe[start:].sum(1).max())
        self.idx, self.vol = np.zeros((T, M), np.int32), np.ones((T, M), np.float32)
        self.ok, self.Q = np.zeros((T, M), bool), np.zeros((T, M, 8 + k), np.float32)
        load = None
        for t in range(start, T):
            j = np.flatnonzero(p.universe[t])
            if load is None or (t - start) % 21 == 0:
                r = np.nan_to_num(p.ret[t - 250:t + 1])
                r = np.clip(r / np.maximum(r.std(0), 0.004), -5, 5)
                r = r[:, p.universe[t - 21:t + 1].any(0)]
                u, s, v = np.linalg.svd(r - r.mean(0), full_matrices=False)
                load = np.zeros((N, k), np.float32)
                load[p.universe[t - 21:t + 1].any(0)] = v[:k].T * 30
            n = len(j)
            B = np.column_stack([np.ones(n), beta[t, j], *(np.nan_to_num(e[t, j]) for e in expo), load[j] * vol_of(vol, t, j)[:, None]])
            v = vol_of(vol, t, j)
            q, _ = np.linalg.qr(B / v[:, None] * 0.02)
            self.idx[t, :n], self.vol[t, :n], self.ok[t, :n], self.Q[t, :n] = j, v, True, q

    def weights(self, sig, tail=0.0):
        """T x N weights, gross 1, nothing left of the common bets."""
        s = np.take_along_axis(sig, self.idx, 1)
        s = np.where(self.ok & np.isfinite(s) & (np.abs(s) >= tail), s, 0).astype(np.float32)
        for _ in range(2):
            s = s - np.einsum("tnk,tk->tn", self.Q, np.einsum("tnk,tn->tk", self.Q, s))
        w = np.where(self.ok, s / self.vol, 0)
        cap = 5 * np.abs(w).sum(1, keepdims=True) / np.maximum((w != 0).sum(1, keepdims=True), 1)
        w = np.clip(w, -cap, cap)
        w /= np.maximum(np.abs(w).sum(1, keepdims=True), 1e-9)
        out = np.zeros(sig.shape, np.float32)
        t = np.arange(self.start, len(sig))[:, None]
        out[t, self.idx[self.start:]] = np.where(self.ok[self.start:], w[self.start:], 0)
        for r in np.flatnonzero(~self.ok[self.start:].all(1)) + self.start:            # an empty place points at share 0
            j = self.idx[r, self.ok[r]]
            out[r] = 0
            out[r, j] = w[r, self.ok[r]]
        return out


def vol_of(vol, t, j):
    return np.nan_to_num(vol[t, j], nan=0.03)
