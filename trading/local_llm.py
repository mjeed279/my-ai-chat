"""Local open-weight model check: speed and usefulness at no cost (research only).

Runs against an Ollama server on this machine (http://127.0.0.1:11434, Ollama is MIT, the
default model Qwen2.5 1.5B is Apache-2.0). Measures generation speed and how well the model
labels market headlines (event type and direction) on invented, labelled examples
(trading/fixtures/headlines.json). Nothing here reaches a broker or decides a trade: a model
could at most add a feature (for example "macro release today") that is then tested out of
sample like any other.

    python -m trading.local_llm --model qwen2.5:1.5b --out llm.json
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request

URL = "http://127.0.0.1:11434"
FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "headlines.json")


def post(path: str, body: dict, url: str = URL, timeout: float = 600) -> dict:
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def prompt(headline: str, labels: list[str]) -> str:
    return ("Classify this market headline. Reply with JSON only: "
            '{"event": one of ' + json.dumps(labels) + ', "direction": one of ["positive", "negative", "neutral"]} '
            "where direction is the likely effect on US stock prices.\nHeadline: " + headline)


def parse(text: str, labels: list[str]) -> tuple[str | None, str | None]:
    try:
        j = json.loads(text)
    except (ValueError, TypeError):
        return None, None
    ev, di = j.get("event"), j.get("direction")
    return (ev if ev in labels else None), (di if di in ("positive", "negative", "neutral") else None)


def evaluate(model: str, call=post, fixture: str = FIXTURE) -> dict:
    fx = json.load(open(fixture, encoding="utf-8"))
    labels = fx["labels"]
    rows, t0 = [], time.monotonic()
    tokens = seconds = 0.0
    for text, ev, di in fx["items"]:
        s = time.monotonic()
        r = call("/api/generate", {"model": model, "prompt": prompt(text, labels), "format": "json",
                                   "stream": False, "options": {"temperature": 0, "seed": 0}})
        got_ev, got_di = parse(r.get("response", ""), labels)
        tokens += r.get("eval_count", 0)
        seconds += r.get("eval_duration", 0) / 1e9
        rows.append({"headline": text, "event": ev, "got_event": got_ev, "direction": di, "got_direction": got_di,
                     "latency_s": round(time.monotonic() - s, 2)})
    n = len(rows)
    return {"model": model, "items": n,
            "event_accuracy": round(sum(r["event"] == r["got_event"] for r in rows) / n, 3),
            "direction_accuracy": round(sum(r["direction"] == r["got_direction"] for r in rows) / n, 3),
            "valid_json": round(sum(r["got_event"] is not None for r in rows) / n, 3),
            "tokens_per_s": round(tokens / seconds, 1) if seconds else None,
            "median_latency_s": sorted(r["latency_s"] for r in rows)[n // 2],
            "total_s": round(time.monotonic() - t0, 1), "rows": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen2.5:1.5b")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    res = evaluate(a.model)
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=1))
    for r in res["rows"]:
        if r["event"] != r["got_event"] or r["direction"] != r["got_direction"]:
            print(f"miss: {r['headline']!r}: {r['got_event']}/{r['got_direction']} (want {r['event']}/{r['direction']})")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
