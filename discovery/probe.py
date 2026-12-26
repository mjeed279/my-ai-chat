"""Can the public sources be read from here, and what do they answer?"""
import argparse
import urllib.error
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--panel")
ap.add_argument("--out")
ap.parse_args()
AGENT = {"User-Agent": "Abdulmajeed research mjeed279@users.noreply.github.com", "Accept-Encoding": "gzip, deflate"}
for u in ("https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/2019q1_form345.zip", "https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip", "https://data.sec.gov/submissions/CIK0000320193.json",
          "https://www.sec.gov/Archives/edgar/full-index/2019/QTR1/form.idx", "https://cdn.finra.org/equity/regsho/daily/CNMSshvol20190104.txt", "https://cdn.finra.org/equity/regsho/daily/CNMSshvol20210104.txt",
          "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX3M_History.csv", "https://www.sec.gov/files/data/fails-deliver-data/cnsfails201901a.zip"):
    try:
        with urllib.request.urlopen(urllib.request.Request(u, headers=AGENT), timeout=60) as r:
            print(r.status, r.headers.get("Content-Length"), u, r.read(80))
    except urllib.error.HTTPError as e:
        print(e.code, u, e.read(600))
    except OSError as e:
        print(e, u)
