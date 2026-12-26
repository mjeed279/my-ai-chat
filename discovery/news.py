"""Short selling reported to FINRA: the share of a day's reported volume that was sold short, published the same evening.

    python -m discovery.news --panel P --out out        (writes out/news.npz, days x companies)

Free files, from August 2018. The insiders' and companies' filings at the SEC would belong here too, but the SEC refuses the machines this
runs on (403), and a refusal is not to be got around: what became public about a company is taken from the headlines instead."""
import argparse
import os
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np


def fetch(url, tries=4):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "MY-AI research (github.com/mjeed279/my-ai-chat)"}), timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code in (403, 404):
                if k == 0 and url.endswith("04.txt"):
                    print(e.code, url, flush=True)
                return None
        except OSError:
            pass
        time.sleep(2 * (k + 1))
    return None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)
    z = np.load(a.panel)
    days, here, col = [str(d) for d in z["days"]], np.isfinite(z["c"]), {}
    for j, s in enumerate(z["names"]):
        col.setdefault(str(s).split("#")[0], []).append(j)
    short, share, files = np.full(here.shape, np.nan, np.float32), np.full(here.shape, np.nan, np.float32), 0
    todo = [t for t, d in enumerate(days) if d >= "2018-08-01"]
    with ThreadPoolExecutor(4) as ex:
        for t, x in zip(todo, ex.map(lambda t: fetch(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{days[t].replace('-', '')}.txt"), todo)):
            files += x is not None
            for line in (x or b"").decode("utf-8", "replace").splitlines()[1:]:
                c = line.split("|")
                j = next((j for j in col.get(c[1].replace("/", "."), ()) if here[t, j]), None) if len(c) >= 5 else None
                if j is not None:
                    n = float(c[4])
                    short[t, j], share[t, j] = float(c[2]) / max(n, 1), n * z_raw(z, t, j)
    if files < len(todo) // 2:
        raise SystemExit(f"only {files} of {len(todo)} files")
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "news.npz"), days=z["days"], names=z["names"], short=short, offexchange=share)
    print(f"short selling: {files} of {len(todo)} days, {np.isfinite(short)[todo][here[todo]].mean():.3f} of the stock days since then")


_raw = {}


def z_raw(z, t, j):
    if "raw" not in _raw:
        _raw["raw"] = z["raw"]
    return _raw["raw"][t, j]


if __name__ == "__main__":
    main()
