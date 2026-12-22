"""Real Cobalt + yt-dlp + FFmpeg against public sample posts. Prints what really happened per engine.

Run inside the runner image (see .github/workflows/vault.yml): each platform with each engine.
It never fails the build for a platform's refusal: datacenter addresses are often blocked, and that is a
result worth reading. It exits 1 only if nothing at all could be downloaded.
"""
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "vault/runner"))
import guard  # noqa: E402
import runner  # noqa: E402

SAMPLES = json.loads((Path(__file__).parent / "samples.json").read_text())


def combined(name, url, quality):
    """The runner's own job function, with the vault calls replaced by a recorder."""
    out = {}
    runner.vault = lambda path, body=None, *a, **k: out.update({path.split("/")[1]: body}) or {"control": "running"}
    runner.upload = lambda job, pub, f, meta, folder, prog: out.update(meta=meta, size=f.stat().st_size)
    runner.run({"id": "x" * 32, "url": url, "quality": quality}, "")
    m = out.get("meta")
    return f"USED | {name} | {m['engine']} | {m['w']}x{m['h']} | {out['size'] / 1e6:.1f} MB | {m['codec']}" if m else f"NONE | {name} | {out.get('fail', {}).get('error', '')[:200]}"


def main():
    threading.Thread(target=guard.serve(port=runner.PROXY_PORT).serve_forever, daemon=True).start()
    print(runner.version(), flush=True)
    rows, good = [], 0
    for name, url, quality in SAMPLES:
        for engine, fn in runner.ENGINES:
            folder = Path(os.environ.get("WORK_DIR", "/tmp/live")) / f"{name}-{engine}".replace(" ", "_")
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(parents=True)
            t = time.time()
            try:
                f, _ = fn({"id": "x", "url": url, "quality": quality}, folder, lambda *a, **k: None)
                m = runner.probe(f)
                runner.ffmpeg("-ss", max(0, m["dur"] - 5), "-i", f, "-f", "null", "-")  # the end decodes too
                rows.append(f"PASS | {name} | {engine} | {m['w']}x{m['h']} | {m['dur']:.0f}s | {f.stat().st_size / 1e6:.1f} MB | {m['codec']} | {time.time() - t:.0f}s")
                good += 1
            except Exception as e:  # noqa: BLE001
                rows.append(f"FAIL | {name} | {engine} | {type(e).__name__}: {str(e)[:220]}")
            print(rows[-1], flush=True)
            shutil.rmtree(folder, ignore_errors=True)
        rows.append(combined(name, url, quality))
        print(rows[-1], flush=True)
    if p := os.environ.get("GITHUB_STEP_SUMMARY"):
        Path(p).write_text("```\n" + "\n".join(rows) + "\n```\n")
    sys.exit(0 if good else 1)


main()
