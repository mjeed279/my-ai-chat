"""Every headline with the minute it was published and the companies it names (the broker's free news feed, from 2016).

    python -m discovery.headlines --panel P --out out --first 2016-01-01 --last 2023-12-31        (writes out/headlines.npz)

One row for each (headline, company): second since 1970, column of the panel, how many companies the headline names, kinds as bits,
first number after "EPS" and the estimate when both are told."""
import argparse
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import numpy as np

from trading.flow import Client

URL = "https://data.alpaca.markets/v1beta1/news?"
KINDS = {k: re.compile(v, re.I) for k, v in {
    "results": r"\bEPS\b|earnings|quarterly results|\bQ[1-4]\b.*(sales|revenue|results)|reports (first|second|third|fourth)[- ]quarter",
    "beat": r"\bbeats?\b|tops? (estimate|expect|view|consensus)|better[- ]than[- ]expected|above estimate", "miss": r"\bmiss(es)?\b|falls? short|worse[- ]than[- ]expected|below estimate",
    "raise": r"(raises?|increases?|boosts?|lifts?|ups)\b.*(guidance|outlook|forecast|view)", "lower": r"(lowers?|cuts?|reduces?|slashes?|withdraws?|suspends?)\b.*(guidance|outlook|forecast|view)|warns",
    "upgrade": r"upgrade", "downgrade": r"downgrade", "target_up": r"(raises?|boosts?|lifts?).*(price target|\bPT\b)|(price target|\bPT\b).*(raised|to rise)", "target_down": r"(lowers?|cuts?|reduces?).*(price target|\bPT\b)|(price target|\bPT\b).*(lowered|cut)", "starts": r"initiat|coverage|reiterat|maintain",
    "offering": r"offering|private placement|\bATM\b|convertible (senior )?notes|files? .*(shelf|S-3)|secondary|priced? .* shares", "deal": r"\bacquir|merger|to buy\b|takeover|buyout|takes? (a )?stake|\bbid\b|definitive agreement|go(ing)? private",
    "drug": r"\bFDA\b|phase (1|2|3|i|ii|iii)\b|clinical|trial|\bNDA\b|\bBLA\b|breakthrough|orphan drug", "contract": r"contract|partnership|agreement|collaborat|awarded|selects?\b|launch", "buyback": r"buyback|repurchase|dividend",
    "trouble": r"lawsuit|\bSEC\b|subpoena|investigat|probe|short[- ]seller|short report|fraud|recall|bankrupt|chapter 11|delist|class action|resign|steps? down", "movers": r"movers|moving|stocks? (to watch|that)|biggest|gainers|losers|why .*(shares|stock)|52[- ]week|mid-?day|pre-?market|after-?hours", "options": r"option|unusual|sweep|call activity", "short": r"short interest|squeeze|short sellers"}.items()}
EPS = re.compile(r"EPS\D{0,12}?(\(?-?\$?\(?-?[\d.]+\)?).{0,40}?(?:vs\.?|beats?|miss(?:es)?|tops?|in[- ]?line(?: with)?|estimate(?: of)?|consensus(?: of)?)\D{0,12}?(\(?-?\$?\(?-?[\d.]+\)?)", re.I)


def number(s):
    neg = "(" in s or "-" in s
    try:
        x = float(re.sub(r"[^\d.]", "", s).strip("."))
    except ValueError:
        return np.nan
    return -x if neg else x


def main(argv=None):
    ap = argparse.ArgumentParser()
    for k, d in (("panel", ""), ("out", "out"), ("first", "2016-01-01"), ("last", "2023-12-31")):
        ap.add_argument("--" + k, default=d)
    a = ap.parse_args(argv)
    z = np.load(a.panel)
    days, have, col = z["days"], np.isfinite(z["c"]), {}
    for j, s in enumerate(z["names"]):
        col.setdefault(str(s).split("#")[0], []).append(j)
    client = Client(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"], per_min=175)

    def day(d):
        q, rows, seen = {"start": f"{d}T00:00:00Z", "end": f"{d}T23:59:59Z", "limit": 50, "sort": "asc", "include_content": "false"}, [], 0
        t = int(np.clip(np.searchsorted(days, str(d)), 0, len(days) - 1))
        while True:
            page = client.get(URL + urllib.parse.urlencode(q))
            for x in page.get("news") or []:
                seen += 1
                syms = [s.replace("/", ".") for s in x.get("symbols") or []]
                head = x.get("headline") or ""
                bits = sum(1 << i for i, r in enumerate(KINDS.values()) if r.search(head))
                m = EPS.search(head)
                e, w = (number(m.group(1)), number(m.group(2))) if m else (np.nan, np.nan)
                at = int(datetime.fromisoformat(x["created_at"].replace("Z", "+00:00")).timestamp())
                for s in syms[:40]:
                    j = next((j for j in col.get(s, ()) if have[t, j] or have[max(0, t - 1), j]), None)
                    if j is not None:
                        rows.append((at, j, len(syms), bits, e, w))
            token = page.get("next_page_token")
            if not token:
                return d, seen, rows
            q["page_token"] = token
    first, last = datetime.fromisoformat(a.first).date(), datetime.fromisoformat(a.last).date()
    todo, out, total = [first + timedelta(i) for i in range((last - first).days + 1)], [], 0
    with ThreadPoolExecutor(8) as ex:
        for d, n, rows in ex.map(day, todo):
            out += rows
            total += n
            if d.day == 1 and d.month % 3 == 1:
                print(d, total, "headlines", client.requests, "requests", flush=True)
    x = np.array(out, np.float64)
    os.makedirs(a.out, exist_ok=True)
    np.savez_compressed(os.path.join(a.out, "headlines.npz"), at=x[:, 0].astype(np.int64), col=x[:, 1].astype(np.int32), many=x[:, 2].astype(np.int16), bits=x[:, 3].astype(np.int64), eps=x[:, 4].astype(np.float32), est=x[:, 5].astype(np.float32), kinds=np.array(list(KINDS)))
    share = {k: round(float((x[:, 3].astype(np.int64) >> i & 1).mean()), 3) for i, k in enumerate(KINDS)}
    print(f"headlines: {total}, {len(x)} rows, {client.requests} requests; EPS with estimate {int(np.isfinite(x[:, 5]).sum())}; kinds {share}")


if __name__ == "__main__":
    main()
