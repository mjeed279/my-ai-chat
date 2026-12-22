FROM denoland/deno:bin AS deno
FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
 && useradd -m runner && mkdir /work && chown runner /work
COPY --from=deno /deno /usr/local/bin/deno
USER runner
RUN pip install --no-cache-dir --user "yt-dlp[default,curl-cffi]" cryptography
COPY guard.py runner.py /app/
VOLUME /work
CMD ["python", "/app/runner.py"]
