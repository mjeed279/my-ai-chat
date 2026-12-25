"""TEMPORARY. Reading only. Prints yes/no and counts: the log is public."""
import io, json, os, sys, zipfile
from datetime import datetime
sys.path.insert(0, ".")
from trading import public, run_journal as J, sealed, session as S
from trading.paper import AlpacaPaper

repo, token, run = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"], os.environ["GITHUB_RUN_ID"]
base, bad = f"{J.API}/repos/{repo}/actions", []


def say(what, ok):
    print(("ok   " if ok else "WRONG ") + what, flush=True)
    bad.extend([] if ok else [what])


def fails(fn):
    try:
        fn()
    except (ValueError, public.Private):
        return True
    return False


def members(a):
    with zipfile.ZipFile(io.BytesIO(J._get(f"{base}/artifacts/{a['id']}/zip", token))) as z:
        return {n: z.read(n) for n in z.namelist()}


def artifacts(path):
    return json.loads(J._get(f"{base}{path}", token))["artifacts"]


real = os.environ["REAL"] == "yes"
print("key: the owner's secret" if real else "key: REHEARSAL ONLY, the secret MYAI_LOG_KEY does not exist yet")
key = sealed.log_key()
new = members(next(a for a in artifacts(f"/runs/{run}/artifacts") if a["name"] == "log-key-check"))
blob, want = next(iter(new.values())), open("expected.jsonl").read()
say("one file, sealed in the new form", list(new) == ["check.jsonl.sealed"] and blob.startswith(sealed.HEAD))
say("no word of the log can be read in it", b"entry" not in blob and b"check" not in blob)
say("another machine gets the log back, byte for byte", sealed.read(new) == want)
say("the runner's own reader accepts it", len(J.events(sealed.read(new))) == len(want.splitlines()))
say("another key does not open it", fails(lambda: sealed.unseal(blob, key + "x")))
say("the broker's secret does not open it", fails(lambda: sealed.unseal(blob, os.environ["ALPACA_PAPER_SECRET"])))
say("one changed byte is noticed", fails(lambda: sealed.unseal(blob[:-1] + bytes([blob[-1] ^ 1]), key)))
os.environ["MYAI_LOG_KEY"] = ""
say("without the key: no reading, no sealing, no fingerprint", fails(lambda: sealed.read(new)) and fails(sealed.log_key) and fails(lambda: public.seal({"a": 1})))
os.environ["MYAI_LOG_KEY"] = os.environ["ALPACA_PAPER_SECRET"]
say("the broker's secret is refused as the key", fails(sealed.log_key))
os.environ["MYAI_LOG_KEY"] = key

old = [a for p in range(1, 7) for a in artifacts(f"/artifacts?per_page=100&page={p}") if a["name"].startswith(("paper-log-", "closer-log-")) and not a["expired"]]
forms = {"sealed before": 0, "plain before": 0}
for a in old:
    m = members(a)
    try:
        n = len(J.events(sealed.read(m)))
    except ValueError as e:
        say(f"{a['name']}: {type(e).__name__}", False)
        continue
    forms["sealed before" if any(b.startswith(sealed.OLD) for b in m.values()) else "plain before"] += n > 0
print("old logs read:", forms, "of", len(old))
say("every old log can still be read", sum(forms.values()) == len(old) and forms["sealed before"] > 0)

broker, kept = AlpacaPaper(os.environ["ALPACA_PAPER_KEY_ID"], os.environ["ALPACA_PAPER_SECRET"]), S.kept(repo, token, "sessions")
for day in sorted(kept):
    runs = S.collect(repo, token, day, S.hours(broker, day))
    seals = kept[day].get("logs_hmac")
    if seals is None:
        print(day, "has no fingerprint (from before)")
        continue
    say(f"{day}: the kept fingerprint is still recognised", public.fits(seals, S._logs(runs)))
    say(f"{day}: and not for other records", not public.fits(seals, {"logs": []}))
    say(f"{day}: a new fingerprint uses the new key", public.seal(S._logs(runs)) != seals and public.fits(public.seal(S._logs(runs)), S._logs(runs)))
print(f"{len(bad)} wrong")
sys.exit(bool(bad))
