"""The judged years are looked at once. Leaves with an error if this run may not be the look.

    GITHUB_TOKEN=... python -m discovery.once judge        (in the judging workflow, before anything is learned)

An earlier run of the same workflow that was asked to judge and whose step "Verdict" began has used the look, whatever came out of it and
whatever its ``try``. So has any earlier attempt of this run: a judging run is never run again by the button. Runs that stopped at the gate, or
broke while learning in silence, showed nothing and do not count. If GitHub does not answer, or answers something else, the look is refused."""
import json
import os
import sys
import urllib.error
import urllib.request

WORKFLOW, STEP = "discovery-judge.yml", "Verdict"


def ask(path, raw=False):
    q = urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json"})
    with urllib.request.urlopen(q, timeout=60) as r:
        return json.load(r)


def used(run_id, attempt, ask=ask):
    """The earlier look, or None. Every doubt is an error."""
    if int(attempt) != 1:
        return f"attempt {attempt} of this run"
    page, seen, total = 1, 0, None
    while total is None or seen < total:
        x = ask(f"actions/workflows/{WORKFLOW}/runs?per_page=100&page={page}")
        total = x["total_count"]
        if not x["workflow_runs"]:
            if seen < total:
                raise RuntimeError(f"{seen} of {total} runs listed")
            break
        for r in x["workflow_runs"]:
            seen += 1
            if r["id"] == int(run_id):
                continue
            try:
                plan = ask(f"contents/discovery/judge-now.json?ref={r['head_sha']}", True)["plan"]
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                plan = "unknown"                                                        # the push that took the file away started a run too; its steps tell
            if plan == "rehearse":
                continue
            for k in range(1, r["run_attempt"] + 1):
                for job in ask(f"actions/runs/{r['id']}/attempts/{k}/jobs?per_page=100")["jobs"]:
                    for step in job["steps"]:
                        if step["name"] == STEP and step["conclusion"] != "skipped" and step["status"] not in ("queued", "pending"):
                            return f"run {r['id']}, attempt {k}: {step['status']}, {step['conclusion']}"
        page += 1
    return None


if __name__ == "__main__":
    before = used(os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])                  # a rehearsal asks too, so that the asking is rehearsed
    if before and sys.argv[1] != "rehearse":
        raise SystemExit("the look was used: " + before)
    print("earlier look:", before)
