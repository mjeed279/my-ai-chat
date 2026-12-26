"""The judged years are looked at once. Leaves with an error if this run may not be the look.

    GITHUB_TOKEN=... python -m discovery.once judge        (in the judging workflow, before anything is learned)

An earlier run of the same workflow whose step "Verdict" began has used the look, whatever came out of it, whatever its ``try`` and whatever its
plan was called: only a plan whose content is proved to be a rehearsal (``discovery.plan``) is passed over. So has any earlier attempt of this
run: a judging run is never run again by the button. Runs that stopped before "Verdict" showed nothing and do not count. If GitHub does not answer, or answers something else, the look is refused."""
import json
import os
import sys
import urllib.error
import urllib.request

from discovery.plan import not_a_rehearsal

WORKFLOW, STEP = "discovery-judge.yml", "Verdict"


def ask(path, raw=False):
    q = urllib.request.Request(f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", headers={"Authorization": "Bearer " + os.environ["GITHUB_TOKEN"], "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json"})
    with urllib.request.urlopen(q, timeout=60) as r:
        return json.load(r)


def harmless(sha, ask):
    """Proved a rehearsal by what the plan said at that commit, not by its name."""
    try:
        return ask(f"contents/discovery/judge-now.json?ref={sha}", True)["plan"] == "rehearse" and not_a_rehearsal(ask(f"contents/discovery/rehearse.json?ref={sha}", True)) is None
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return False                                                                    # the push that took the file away started a run too; its steps tell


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
            if harmless(r["head_sha"], ask):
                continue
            for k in range(1, r["run_attempt"] + 1):
                steps = [x for job in ask(f"actions/runs/{r['id']}/attempts/{k}/jobs?per_page=100")["jobs"] for x in job["steps"]]
                if not steps:
                    return f"run {r['id']}, attempt {k}: nothing is told about its steps"
                for x in steps:
                    if x["name"] == STEP and x["conclusion"] != "skipped" and x["status"] not in ("queued", "pending"):
                        return f"run {r['id']}, attempt {k}: {x['status']}, {x['conclusion']}"
        page += 1
    return None


if __name__ == "__main__":
    before = used(os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"])                  # a rehearsal asks too, so that the asking is rehearsed
    if before and sys.argv[1] != "rehearse":
        raise SystemExit("the look was used: " + before)
    print("earlier look:", before)
