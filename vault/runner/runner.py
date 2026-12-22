"""Vault runner. For each link: Cobalt first, then yt-dlp, both with FFmpeg. The finished file is
sealed with the vault's public key and uploaded in 1 MiB pieces; this machine cannot reopen it."""
import base64
import concurrent.futures
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

import guard

CHUNK = 1048576
VAULT = os.environ.get("VAULT_URL", "").rstrip("/")
TOKEN = os.environ.get("VAULT_TOKEN", "")
COBALT = os.environ.get("COBALT_URL", "").rstrip("/")
WORK = Path(os.environ.get("WORK_DIR", "/work"))
JOBS = int(os.environ.get("JOBS", "2"))
PROXY_PORT = int(os.environ.get("PROXY_PORT", "3128"))
PROXY = os.environ.get("EGRESS_PROXY", f"http://127.0.0.1:{PROXY_PORT}")
for k in ("NO_PROXY", "no_proxy"):  # an inherited bypass list must not open a way around the guard
    os.environ.pop(k, None)
SCALE = {"best": None, "1080": 1080, "720": 720, "480": 480}


class Stop(Exception):
    """The owner paused or cancelled."""


class Failed(Exception):
    pass


direct = urllib.request.build_opener(urllib.request.ProxyHandler())  # system settings: to the vault
local = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # to Cobalt on the private network
outside = urllib.request.build_opener(urllib.request.ProxyHandler({"http": PROXY, "https": PROXY}))


def vault(path, body=None, method="POST", tries=8):
    data = body if isinstance(body, bytes) else json.dumps(body or {}).encode()
    for n in range(tries):
        req = urllib.request.Request(f"{VAULT}/api/runner/{path}", data=data, method=method, headers={
            "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json", "User-Agent": "my-ai-vault-runner/1"})
        try:
            with direct.open(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            text = e.read()
            if e.code < 500 or e.code == 507:
                try:
                    msg = json.loads(text)["error"]
                except (ValueError, KeyError):
                    msg = f"vault answered {e.code}"
                raise (Stop if e.code == 409 else Failed)(msg) from None
        except OSError:
            pass
        if n < tries - 1:
            time.sleep(min(30, 1.5 ** n))
    raise OSError("vault unreachable")


class Progress:
    def __init__(self, job):
        self.job, self.last = job, 0.0

    def __call__(self, force=False, **p):
        if not force and time.time() - self.last < 2:
            return
        self.last = time.time()
        clean = {k: (int(v) if isinstance(v, float) else v) for k, v in p.items() if v is not None}
        if (c := vault(f"{self.job['id']}/progress", clean)["control"]) != "running":
            raise Stop(c)


# ---- engine 1: Cobalt (self-hosted, unmodified) + FFmpeg ----
def fetch(url, dest, prog, opener, base=0):
    """Plain HTTP download with resume when the source supports it."""
    part, stalls, speed_t, speed_b = dest.with_suffix(".part"), 0, time.time(), 0
    while True:
        have = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with opener.open(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0
                length = r.headers.get("Content-Length")
                total = have + int(length) if length else None
                est = total or int(r.headers.get("Estimated-Content-Length") or 0) or None
                got = have
                with open(part, "ab" if have else "wb") as f:
                    while d := r.read(CHUNK):
                        f.write(d)
                        got += len(d)
                        speed_b += len(d)
                        if (dt := time.time() - speed_t) > 2:
                            prog(phase="download", bytes=base + got, total=base + est if est else None, speed=speed_b / dt)
                            speed_t, speed_b = time.time(), 0
                if total and got != total:
                    raise OSError("short read")
                if not got:
                    raise Failed("empty file")
            part.replace(dest)
            return got
        except Stop:
            raise
        except urllib.error.HTTPError as e:
            raise Failed(f"HTTP {e.code}") from None
        except OSError as e:
            stalls += 1
            if stalls > 6:
                raise Failed(str(e)[:120]) from None
            time.sleep(2 ** stalls)


def cobalt(job, folder, prog):
    if not COBALT:
        raise Failed("not configured")
    best = job["quality"] == "best"
    body = {"url": job["url"], "videoQuality": "max" if best else job["quality"], "youtubeVideoCodec": "vp9" if best else "h264",
            "filenameStyle": "basic", "convertGif": False, "allowH265": True, "localProcessing": "preferred"}
    req = urllib.request.Request(COBALT + "/", data=json.dumps(body).encode(), headers={"Accept": "application/json", "Content-Type": "application/json"})
    try:
        with local.open(req, timeout=60) as r:
            a = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            a = json.loads(e.read())
        except ValueError:
            raise Failed(f"HTTP {e.code}") from None
    except OSError as e:
        raise Failed(str(e)[:120]) from None
    status = a.get("status")
    if job.get("item") and status != "picker":
        raise Failed("the post no longer has several videos")
    if status == "error":
        raise Failed(a["error"].get("code", "error").replace("error.api.", ""))
    # Tunnels are served by our own Cobalt; every other address goes out through the guard.
    get = lambda u, d, base=0: fetch(u, d, prog, local if u.startswith(COBALT + "/") else outside, base)
    name, meta = a.get("filename"), {}
    if status in ("redirect", "tunnel"):
        ext = Path(name or "").suffix.lower() or ".mp4"
        out = folder / f"cobalt{ext if re.fullmatch(r'[.][a-z0-9]{2,5}', ext) else '.mp4'}"
        get(a["url"], out)
    elif status == "picker":
        videos = [p for p in a["picker"] if p["type"] != "photo"]
        if len(videos) <= job.get("item", 0):
            raise Failed("no video in this post")
        item, job["items"] = videos[job.get("item", 0)], len(videos)
        out = folder / "cobalt.mp4"
        get(item["url"], out)
    elif status == "local-processing" and a["type"] in ("merge", "remux"):
        o = a["output"]
        name, meta = o.get("filename"), o.get("metadata") or {}
        parts, size = [], 0
        for i, u in enumerate(a["tunnel"][:2]):
            parts.append(folder / f"cobalt{i}.src")
            size += get(u, parts[-1], size)
        prog(True, phase="merge")
        out = folder / ("cobalt.webm" if str(name).endswith(".webm") else "cobalt.mp4")
        maps = ["-map", "0:v:0", "-map", "1:a:0"] if len(parts) == 2 else ["-map", "0"]
        ffmpeg(*[x for p in parts for x in ("-i", p)], *maps, "-c", "copy", *([] if out.suffix == ".webm" else ["-movflags", "+faststart"]), out)
        for p in parts:
            p.unlink()
    else:
        raise Failed(f"unexpected answer {status}")
    return out, {"name": meta.get("title") or Path(name or "").stem, "author": meta.get("artist")}


# ---- engine 2: yt-dlp + FFmpeg ----
def ytdlp_cmd(job):
    cap = SCALE.get(job["quality"])
    sort = f"res:{cap},vcodec:h264,acodec:aac" if cap else "res,fps,vcodec:h264,acodec:aac"
    return [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-cache-dir", "--proxy", PROXY, "--no-playlist", "--playlist-items", str(job.get("item", 0) + 1),
            "--match-filters", "!is_live", "-f", "bv*+ba/b", "-S", sort]


def ytdlp_offers(job):
    """Shorter side, in pixels, that yt-dlp could deliver; 0 if it cannot read the link."""
    try:
        r = subprocess.run([*ytdlp_cmd(job), "--no-warnings", "--print", "%(width)s %(height)s", "--", job["url"]], capture_output=True, text=True, timeout=90)
        return min(int(x) for x in r.stdout.split()[:2])
    except (ValueError, subprocess.TimeoutExpired):
        return 0


def ytdlp(job, folder, prog):
    cmd = [*ytdlp_cmd(job), "--merge-output-format", "mp4/mkv", "--ppa", "Merger:-movflags +faststart",
           "--continue", "--retries", "20", "--fragment-retries", "20", "--retry-sleep", "exp=1:30", "--concurrent-fragments", "4", "--socket-timeout", "30",
           "--write-info-json", "--write-thumbnail", "--newline", "--progress", "--progress-template", "download:@@%(progress)j", "--no-warnings",
           "-o", str(folder / "yt.%(ext)s"), "--", job["url"]]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    errors, done_bytes, seen = [], 0, {}
    try:
        for line in p.stdout:
            if line.startswith("@@"):
                d = json.loads(line[2:])
                f, b = d.get("filename"), d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                seen[f] = b
                done_bytes = sum(seen.values())
                prog(phase="download", bytes=done_bytes, total=done_bytes - b + int(total) if total else None, speed=d.get("speed") or 0)
            elif line.startswith("[Merger]"):
                prog(True, phase="merge", speed=0)
            elif line.startswith("ERROR"):
                errors.append(re.sub(r"\x1b\[[\d;]*m", "", line[6:]).strip())
        p.wait()
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait()
    outs = [f for f in folder.glob("yt.*") if f.suffix not in (".json", ".jpg", ".webp", ".png", ".part", ".ytdl", ".image") and not re.search(r"\.f\w+\.\w+$", f.name)]
    if p.returncode or not outs:
        raise Failed((errors or ["no media found, or the link is a live stream"])[-1][:300])
    info = json.loads((folder / "yt.info.json").read_text()) if (folder / "yt.info.json").exists() else {}
    if platform(job["url"]) in ("X", "Instagram"):  # several videos in one post; never a whole channel
        job["items"] = info.get("playlist_count") or info.get("n_entries") or 1
    return max(outs, key=lambda f: f.stat().st_size), {"name": info.get("title"), "author": info.get("uploader") or info.get("channel")}


# ---- shared ----
def ffmpeg(*args):
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], capture_output=True, text=True)
    if r.returncode:
        raise Failed("FFmpeg: " + r.stderr.strip()[-200:])


def probe(f):
    r = subprocess.run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_streams", "-show_format", "-of", "json", str(f)], capture_output=True, text=True)
    try:
        d = json.loads(r.stdout or "{}")
        kinds = {s["codec_type"]: s for s in reversed(d.get("streams", []))}
        v, a = kinds.get("video"), kinds.get("audio")
        dur = float(d["format"].get("duration") or 0)
    except (KeyError, ValueError):
        raise Failed("downloaded file is not media") from None
    if not (v or a) or dur <= 0:
        raise Failed("downloaded file is not playable")
    if v and v["codec_name"] in ("mjpeg", "png", "webp", "gif", "bmp"):  # a cover picture is not the video
        raise Failed("got a picture instead of the video")
    kind = "video" if v else "audio"
    ext = {".webm": "webm", ".mkv": "x-matroska", ".mp3": "mpeg"}.get(f.suffix, "mp4")
    return {"type": f"{kind}/{ext}", "w": v and v.get("width"), "h": v and v.get("height"), "dur": dur,
            "codec": " + ".join(s["codec_name"] for s in (v, a) if s)}


ENGINES = [("Cobalt", cobalt), ("yt-dlp", ytdlp)]
b64 = lambda b: base64.b64encode(b).decode()


def seal(key, data, aad):
    iv = secrets.token_bytes(12)
    return iv + AESGCM(key).encrypt(iv, data, aad.encode())


def wrap_key(pub, raw):  # mirrors wrapFileKey in public/crypto.js
    eph = ec.generate_private_key(ec.SECP256R1())
    point = eph.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = eph.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(pub)))
    kek = HKDF(hashes.SHA256(), 32, point, b"vault-file-key-v1").derive(shared)
    return b64(point + seal(kek, raw, "file-key"))


def upload(job, pub, f, meta, folder, prog):
    i, size, key = job["id"], f.stat().st_size, secrets.token_bytes(32)
    if (c := vault(f"{i}/begin", {"size": size})["control"]) != "running":
        raise Stop(c)
    lock, sent, t0 = threading.Lock(), 0, time.time()

    def put(n):
        nonlocal sent
        with open(f, "rb") as h:
            h.seek(n * CHUNK)
            d = h.read(CHUNK)
        vault(f"{i}/{n}", seal(key, d, f"{i}:{n}"), "PUT")
        with lock:
            sent += len(d)
            prog(phase="upload", bytes=sent, total=size, speed=sent / (time.time() - t0))

    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(put, n) for n in range((size + CHUNK - 1) // CHUNK)]
        try:
            for x in concurrent.futures.as_completed(futures):
                x.result()
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    thumb = None
    if meta["type"].startswith("video"):
        try:
            ffmpeg("-ss", min(3, meta["dur"] / 3), "-i", f, "-frames:v", 1, "-vf", "scale=480:-2", "-q:v", 5, folder / "thumb.jpg")
            pic = (folder / "thumb.jpg").read_bytes()
            thumb = b64(seal(key, pic, i + ":thumb")) if len(pic) < 250000 else None
        except (Failed, OSError):
            pass
    meta = {k: v for k, v in {**meta, "size": size, "url": job["url"], "added": int(time.time() * 1000)}.items() if v is not None}
    vault(f"{i}/complete", {"size": size, "items": job.get("items", 1), "key": wrap_key(pub, key), "thumb": thumb, "meta": b64(seal(key, json.dumps(meta).encode(), i + ":meta"))})


def explain(errors):
    text = " ".join(e for _, e in errors).lower()
    hints = [("drm", "المقطع محمي بنظام DRM ولا يمكن تحميله"), ("not a bot|sign in to confirm|account authentication is required", "المنصة طلبت تسجيل الدخول من عنوان هذا الخادم. جرّب تشغيل المحرك على جهاز منزلي"),
             ("private|login|log in|logged.in|cookies|registered users", "المقطع خاص أو يتطلب تسجيل دخول"), ("geo|your country|your location", "المقطع غير متاح في بلد الخادم"),
             ("age", "المقطع مقيّد بالعمر"), ("404|not found|unavailable|removed|deleted|does not exist", "المقطع محذوف أو غير موجود"), ("unsupported url", "الموقع غير مدعوم")]
    why = next((h for pat, h in hints if re.search(rf"\b(?:{pat})", text)), "تعذر التحميل بكل المحركات")
    return why + " — " + " | ".join(f"{n}: {e}" for n, e in errors)


def run(job, pub):
    folder, prog, errors = WORK / job["id"], Progress(job), []
    folder.mkdir(parents=True, exist_ok=True)
    keep = False
    try:
        # A paused yt-dlp download resumes in yt-dlp; everything else starts with Cobalt.
        spare = None
        for name, engine in (ENGINES[::-1] if any(folder.glob("yt.*.part")) else ENGINES):
            try:
                prog(True, phase="resolve", speed=0, title=None)
                f, meta = engine(job, folder, prog)
                meta = {**meta, **probe(f), "engine": name, "platform": platform(job["url"])}
                meta["name"] = (meta.get("name") or "مقطع من " + meta["platform"])[:150] + (f" ({job['item'] + 1})" if job.get("item") else "")
                if engine is cobalt and meta["h"] and (more := ytdlp_offers(job)) > min(meta["w"], meta["h"]) * 1.05:
                    spare = (f, meta)
                    raise Failed(f"yt-dlp has a better copy ({more}p)")
                break
            except Failed as e:
                errors.append((name, str(e)))
                print(f"job {job['id'][:6]}: {name} failed", flush=True)  # the reason can name the video, so it goes only to the vault
        else:
            if not spare:
                raise Failed(explain(errors))
            f, meta = spare
        prog(True, phase="upload", title=meta["name"], bytes=0, speed=0)
        upload(job, pub, f, meta, folder, prog)
        print(f"job {job['id'][:6]}: done with {meta['engine']}, {f.stat().st_size} bytes", flush=True)
    except Stop as e:
        keep = str(e) == "paused"
    except Failed as e:
        vault(f"{job['id']}/fail", {"error": str(e)})
    except OSError as e:
        keep = True  # vault unreachable: the lease expires and the job is offered again
        print(f"job {job['id'][:6]}: {e}", flush=True)
    except Exception as e:  # noqa: BLE001 - one bad job must not stop the runner
        print(f"job {job['id'][:6]}: internal {type(e).__name__}", flush=True)
        vault(f"{job['id']}/fail", {"error": "خطأ داخلي في المحرك: " + type(e).__name__})
    finally:
        if not keep:
            shutil.rmtree(folder, ignore_errors=True)


def platform(url):
    host = (urllib.request.urlparse(url).hostname or "").lower().removeprefix("www.").removeprefix("m.")
    known = {"youtu.be": "YouTube", "youtube.com": "YouTube", "tiktok.com": "TikTok", "instagram.com": "Instagram", "facebook.com": "Facebook", "fb.watch": "Facebook",
             "reddit.com": "Reddit", "redd.it": "Reddit", "dailymotion.com": "Dailymotion", "dai.ly": "Dailymotion", "x.com": "X", "twitter.com": "X", "vimeo.com": "Vimeo"}
    return next((v for k, v in known.items() if host == k or host.endswith("." + k)), host)


def version():
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "--version"], capture_output=True, text=True)
    return f"yt-dlp {r.stdout.strip()}" + (" + Cobalt" if COBALT else "")


def update():
    while True:  # platforms change often: refresh yt-dlp daily; each job starts a new process
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--user", "-U", "yt-dlp[default,curl-cffi]"], check=False, timeout=600)
        time.sleep(86400)


def worker():
    wait = 5
    while True:
        try:
            r = vault("claim", {"info": version()}, tries=1)
            if r.get("job"):
                run(r["job"], r["pub"])
                wait = 5
                continue
            wait = min(15, wait + 1)
        except Failed as e:
            print("vault refused this runner:", e, flush=True)
            wait = 60
        except (OSError, Stop):
            wait = 30
        time.sleep(wait)


def main():
    if not (VAULT and TOKEN):
        sys.exit("VAULT_URL and VAULT_TOKEN are required")
    WORK.mkdir(parents=True, exist_ok=True)
    if "EGRESS_PROXY" not in os.environ:
        threading.Thread(target=guard.serve(port=PROXY_PORT).serve_forever, daemon=True).start()
    if os.environ.get("AUTO_UPDATE", "1") == "1":
        threading.Thread(target=update, daemon=True).start()
    print("runner ready:", version(), flush=True)
    for _ in range(JOBS):
        threading.Thread(target=worker, daemon=True).start()
    threading.Event().wait()


if __name__ == "__main__":
    main()
