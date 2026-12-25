"""No signal may know tomorrow: every building block and a draw of pairs must be the same when the days after t are gone.
    python -m discovery.check_leaks --panel P [--cut DAY]"""
import argparse

import numpy as np

from discovery import signals as G

ap = argparse.ArgumentParser()
ap.add_argument("--panel", required=True)
ap.add_argument("--cut", default="")
a = ap.parse_args()
days = np.load(a.panel)["days"]
cut = a.cut or str(days[int(len(days) * .7)])
end = str(days[min(len(days) - 1, int(np.searchsorted(days, cut)) + 90)])
whole, part, bad = G.Panel(a.panel, last=end), G.Panel(a.panel, last=cut), []
if not (whole.universe[:len(part.days)] == part.universe).all():
    bad.append("universe")
for name in G.NAMES + G.names(len(G.NAMES) + 60)[len(G.NAMES):]:
    x, y = G.signal(whole, name)[len(part.days) - 5:len(part.days)], G.signal(part, name)[-5:]
    if not np.allclose(x, y, atol=1e-3, equal_nan=True):
        bad.append(name)
print(f"{len(G.NAMES)} building blocks and 60 pairs at {cut}: {len(bad)} know the future {bad[:10]}")
raise SystemExit(bool(bad))
