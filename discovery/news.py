"""What prices do not say, free and with the hour it became public: filings and insiders' trades (SEC), short selling (FINRA).

    python -m discovery.news --panel P --out out        (writes out/news.npz, days x companies)

Row t holds what was public before 09:00 New York time of the session after t, so it may be used for the opening auction of t+1.
Companies are found by the ticker written in the insiders' own forms of that time (dead companies too), not by today's list."""
import argparse
import bisect
import collections
import csv
import io
import json
import os
import re
import time
import urllib.error
import urllib.request
import zipfile

import numpy as np

AGENT = {"User-Agent": "MY-AI research mjeed279@users.noreply.github.com", "Accept-Encoding": "identity"}
KINDS = ("results", "other8k", "report", "offering", "holder", "late")


def fetch(url, path=None, tries=4):
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=120) as r:
                if path is None:
                    return r.read()
                with open(path, "wb") as f:
                    while x := r.read(1 << 22):
                        f.write(x)
                return path
        except urllib.error.HTTPError as e:
            print(e.code, url, flush=True)
            if e.code in (403, 404) and k > 0:
                return None
        except (OSError, TimeoutError) as e:
            print(e, url, flush=True)
        time.sleep(3 * (k + 1))
    return None


def clean(s):
    s = re.sub(r"[^A-Z.\-/]", "", (s or "").upper().split(",")[0].split(";")[0].split(" ")[0])
    return s.split(":")[-1].replace("-", ".").replace("/", ".")


def kind(form, items):
    form = form.replace("/A", "")
    if form == "8-K":
        return "results" if "2.02" in items else "other8k"
    if form in ("10-K", "10-Q", "20-F", "6-K"):
        return "report"
    if form.startswith("424B") or form in ("S-1", "S-3", "S-3ASR", "F-3"):
        return "offering"
    if form.startswith("SC 13D") or form.startswith("SCHEDULE 13D"):
        return "holder"
    return "late" if form.startswith("NT ") else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--panel")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)
    z = np.load(a.panel)
    days, names, here = [str(d) for d in z["days"]], [str(s) for s in z["names"]], np.isfinite(z["c"])
    T, N, col = len(days), len(names), collections.defaultdict(list)
    for j, s in enumerate(names):
        col[s.split("#")[0]].append(j)

    def place(sym, t):
        return next((j for j in col.get(sym, ()) if here[t, j]), None)

    def row(stamp):
        """The last session whose next opening comes after this moment (New York time, 'YYYY-MM-DDTHH:MM')."""
        d, hour = stamp[:10], stamp[11:16]
        k = bisect.bisect_left(days, d)
        return k if k < T and days[k] == d and hour >= "09:00" else k - 1
    F = {k: np.zeros((T, N), np.float32) for k in (*KINDS, "bought", "sold", "buyers", "sellers")}
    F["short"] = np.full((T, N), np.nan, np.float32)

    # insiders: the quarterly tables of forms 3, 4, 5
    owner, seen, used = collections.defaultdict(lambda: collections.Counter()), 0, 0
    for y in range(2015, 2027):
        for q in range(1, 5):
            raw = next((x for u in ("https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/", "https://www.sec.gov/files/structureddata/data/form-345/") if (x := fetch(f"{u}{y}q{q}_form345.zip", tries=2))), None)
            if raw is None:
                print("no table", y, q, flush=True)
                continue
            f = zipfile.ZipFile(io.BytesIO(raw))
            table = lambda n: csv.DictReader(io.TextIOWrapper(f.open(n), "utf-8", errors="replace"), delimiter="\t")                     # noqa: E731
            forms = {}
            for r in table("SUBMISSION.tsv"):
                d = time.strftime("%Y-%m-%d", time.strptime(r["FILING_DATE"], "%d-%b-%Y"))
                s = clean(r["ISSUERTRADINGSYMBOL"])
                if s in col:
                    owner[s][(int(r["ISSUERCIK"]), d[:4])] += 1
                    forms[r["ACCESSION_NUMBER"]] = (s, d, r["DOCUMENT_TYPE"])
            sums = collections.defaultdict(lambda: [0.0, 0.0])
            for r in table("NONDERIV_TRANS.tsv"):
                if r["ACCESSION_NUMBER"] in forms and r["TRANS_CODE"] in ("P", "S"):
                    try:
                        sums[r["ACCESSION_NUMBER"]][r["TRANS_CODE"] == "S"] += float(r["TRANS_SHARES"] or 0) * float(r["TRANS_PRICEPERSHARE"] or 0)
                    except ValueError:
                        pass
            for n, (b, s) in sums.items():
                sym, d, _ = forms[n]
                t = bisect.bisect_right(days, d) - 1                          # filed on day d, up to 22:00: known before the opening of the next session
                j = place(sym, t) if t >= 0 else None
                seen += 1
                if j is None:
                    continue
                used += 1
                if t == T - 1 and d > days[-1]:
                    continue
                F["bought"][t, j] += b
                F["sold"][t, j] += s
                F["buyers"][t, j] += b > 0
                F["sellers"][t, j] += s > 0
    print(f"insiders: {seen} forms with trades, {used} placed, {len(owner)} tickers with a company number", flush=True)

    # filings: every form of those companies with the time it was accepted
    path = fetch("https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip", "/tmp/submissions.zip")
    f = zipfile.ZipFile(path)
    have = collections.defaultdict(list)
    for n in f.namelist():
        if n.startswith("CIK"):
            have[int(n[3:13])].append(n)
    who = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))         # company number -> ticker -> year
    for s, c in owner.items():
        for (cik, y), n in c.items():
            if n >= 1:
                who[cik][s][y] += n
    best = {(s, y): max(((n, cik) for (cik, yy), n in c.items() if yy == y))[1] for s, c in owner.items() for y in {k[1] for k in c}}
    hours, counts = collections.Counter(), collections.Counter()
    for cik, syms in who.items():
        for n in have.get(cik, ()):
            d = json.loads(f.read(n))
            r = d["filings"]["recent"] if "filings" in d else d
            for form, stamp, items in zip(r["form"], r["acceptanceDateTime"], r["items"]):
                if stamp < "2015-12-31" or (k := kind(form, items or "")) is None:
                    continue
                if k == "results":
                    hours[(stamp[:4], int(stamp[11:13]))] += 1
                t = row(stamp)
                if t < 0 or t >= T:
                    continue
                for s in syms:
                    y = stamp[:4]
                    if best.get((s, y), best.get((s, str(int(y) - 1)), best.get((s, str(int(y) + 1))))) != cik:
                        continue
                    if (j := place(s, t)) is not None:
                        F[k][t, j] += 1
                        counts[k] += 1
    print("filings", dict(counts), flush=True)
    for y in ("2016", "2019", "2021", "2023", "2025"):
        print(y, "hour of results, as written:", [hours[(y, h)] for h in range(24)], flush=True)

    # short selling reported to FINRA, published in the evening of the day
    files = 0
    for t, d in enumerate(days):
        x = fetch(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{d.replace('-', '')}.txt", tries=2) if d >= "2018-08-01" else None
        if x is None:
            continue
        files += 1
        for line in x.decode("utf-8", "replace").splitlines()[1:]:
            c = line.split("|")
            if len(c) >= 5 and (j := place(c[1].replace("/", "."), t)) is not None:
                try:
                    F["short"][t, j] = float(c[2]) / max(float(c[4]), 1)
                except ValueError:
                    pass
    print(f"short selling: {files} days, {np.isfinite(F['short'])[here].mean():.3f} of the stock days", flush=True)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "news.npz"), days=z["days"], names=z["names"], **F)


if __name__ == "__main__":
    main()
