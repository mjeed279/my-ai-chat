"""No feature at half hour k may change when everything after it is replaced by nonsense.
    python -m discovery.check_leaks_intraday --panel P --half H"""
import argparse

import numpy as np

from discovery import intraday as I

ap = argparse.ArgumentParser()
ap.add_argument("--panel", required=True)
ap.add_argument("--half", required=True)
ap.add_argument("--last", default="2019-12-31")
a = ap.parse_args()
bad = []
for k in (0, 3, 11):
    h, w = (I.Half(a.panel, a.half, a.last) for _ in range(2))
    d = len(h.days) - 40
    for x in (w.o, w.c, w.v):
        x[d, k + 1:], x[d + 1:] = x[d, k + 1:] * 7 + 3, 5
    for x in (w.p.o, w.p.h, w.p.l, w.p.c, w.p.v, w.p.n, w.p.w, w.p.raw):
        x[d + 1:] = 9
    for x in (w.p.h, w.p.l, w.p.c, w.p.v, w.p.n, w.p.w, w.p.raw):                      # of today only the open is known
        x[d] = x[d] * 3 + 1
    w.p.ret, w.p.day = w.p.c / I.G.lag(w.p.c, 1) - 1, w.p.c / w.p.o - 1
    with np.errstate(all="ignore"):
        w.bar = w.c / w.o - 1
        w.vol = I.G.lag(I.G.rmean(w.v.reshape(len(w.days), -1), 20), 1).reshape(w.v.shape)
        for f in I.FEATURES:
            if not np.allclose(h.feature(f, k)[d], w.feature(f, k)[d], rtol=1e-3, atol=1e-4, equal_nan=True):
                bad.append(f"{f} at {k}")
print(f"{len(I.FEATURES)} features at 3 half hours: {len(bad)} know the future {bad}")
raise SystemExit(bool(bad))
