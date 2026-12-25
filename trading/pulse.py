"""A heartbeat that somebody outside can read while a job is still running.

GitHub shows a job as "in progress" until it ends, hung or not, and gives nobody its log before
that. So the runner and the closer write one commit status every three minutes, on the commit they
run: free to read, and the watchdog (cloudflare/paper-watchdog/worker.mjs) needs no broker key.

    context      pulse/<workflow file without .yml>/<run id>
    description  <alive|stuck|blind> <UTC time at which the loop last turned>

Nothing else: the repository is public. The thread that sends proves only that the process lives,
so it reports what the loop shows: ``stuck`` when the loop has not turned for ``STUCK`` seconds.
The loop turns whenever it calls ``touch`` or waits through ``sleep``.

It cannot disturb the trading: the thread is a daemon, ``touch`` stores one number, nothing here
raises, and without GitHub's variables it does nothing. The job needs ``statuses: write``, which
can write statuses and nothing else (a file or a git ref would need the right to push code). GitHub
allows 1000 statuses per commit and context; the run id in the context keeps every run far below.

    p = Pulse("paper-trading").start()              # only for the session itself, not flatten or resume
    r = Runner(..., sleep_fn=p.sleep)               # every wait of the loop goes through it
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time as _time
import urllib.request
from datetime import datetime, timezone

EVERY = 180.0        # seconds between two heartbeats
STUCK = 300.0        # longer than any single request with its retries
SLICE = 20.0         # a long wait is cut into these, so that waiting is not mistaken for hanging
TIMEOUT = 10.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """The token must not travel to another address."""

    def redirect_request(self, *a, **kw):
        return None


def _post(url: str, headers: dict, body: bytes) -> int:
    with urllib.request.build_opener(_NoRedirect).open(urllib.request.Request(url, body, headers, method="POST"), timeout=TIMEOUT) as r:
        return r.status


class Pulse:
    def __init__(self, workflow: str, env=None, post=_post, clock=_time.time, sleep_fn=_time.sleep, every: float | None = None, sees: bool = True):
        env = os.environ if env is None else env
        self.post, self.clock, self.sleep_fn = post, clock, sleep_fn
        repo, sha, run, self.token = (env.get(k) or "" for k in ("GITHUB_REPOSITORY", "GITHUB_SHA", "GITHUB_RUN_ID", "GITHUB_TOKEN"))
        whole = re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and re.fullmatch(r"[0-9a-f]{40}", sha) and run.isdigit() and self.token
        self.url = f"https://api.github.com/repos/{repo}/statuses/{sha}" if whole else None
        self.context = f"pulse/{workflow}/{run}"
        self.turned = clock()
        self.failing = False
        self.every, self.sees = every, sees
        self._end, self._now = threading.Event(), threading.Event()

    def fit(self, sees: bool) -> None:
        """Whether the process can do its work (the closer: can it read the broker?). A change is sent at once."""
        if sees != self.sees:
            self.sees = sees
            self.touch()
            self._now.set()

    def touch(self) -> None:
        self.turned = self.clock()

    def sleep(self, seconds: float) -> None:
        """Sleeps as long as asked, and shows on the way that the loop is waiting, not hanging."""
        self.touch()
        while seconds > SLICE:
            self.sleep_fn(SLICE)
            self.touch()
            seconds -= SLICE
        self.sleep_fn(max(0.0, seconds))
        self.touch()

    def status(self) -> dict:
        turned = self.turned
        word = "stuck" if self.clock() - turned > STUCK else "alive" if self.sees else "blind"
        # Always "success": the state would colour the commit on main, and it says nothing about the code.
        return {"state": "success", "context": self.context,
                "description": f"{word} {datetime.fromtimestamp(turned, timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}

    def beat(self) -> bool:
        """Sends one heartbeat. Never raises; says once on stderr when it begins to fail."""
        if not self.url:
            return False
        try:
            code = self.post(self.url, {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                                        "Content-Type": "application/json", "User-Agent": "myai-paper-pulse"}, json.dumps(self.status()).encode())
            ok, why = code == 201, code
        except Exception as e:
            ok, why = False, f"{type(e).__name__} {getattr(e, 'code', '')}".strip()
        if not ok and not self.failing:
            try:
                print(f"pulse: heartbeat not sent ({why}); the session goes on", file=sys.stderr, flush=True)
            except Exception:
                pass
        self.failing = not ok
        return ok

    def _loop(self) -> None:
        while not self._end.is_set():
            self._now.clear()
            self.beat()
            self._now.wait(self.every or EVERY)

    def start(self) -> "Pulse":
        if self.url:
            try:
                threading.Thread(target=self._loop, name="pulse", daemon=True).start()
            except Exception:                    # no thread to be had: the session matters more
                pass
        return self

    def stop(self) -> None:
        """Returns at once: a request on its way ends with the process."""
        self._end.set()
        self._now.set()
