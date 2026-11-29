# AirGrabber's server, for a NAS (docs/docker/2026-11-22-server-design.md, 3).
# Built from the repository's root: docker build -f docker/Dockerfile -t airgrabber .
# No window, no tray: the phone connection (the Companion app) is the only way in.

FROM python:3.13-slim-bookworm

# ffmpeg and ffprobe come with the image (Debian's signed packages, with VAAPI for Intel / AMD
# graphics); yt-dlp is fetched into /data at the first start and kept up to date there.
# The graphics drivers for phone-sized copies (with `devices: /dev/dri` in compose.yaml): AMD's
# (Mesa) on both kinds, Intel's media driver on amd64 (Intel makes none for ARM). Whatever makes
# a test picture is used, else the processor (app/services/phone/copies.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates tzdata mesa-va-drivers \
    && if [ "$(dpkg --print-architecture)" = "amd64" ]; then \
        apt-get install -y --no-install-recommends intel-media-va-driver; fi \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    AIRGRABBER_DATA_DIR=/data \
    AIRGRABBER_IN_IMAGE=1

WORKDIR /app
COPY docker/requirements-server.txt ./
RUN pip install --no-cache-dir -r requirements-server.txt

COPY main.py requirements.txt ./
COPY app ./app

# Its own user; a NAS whose folders belong to another one sets `user:` in compose.yaml.
RUN useradd --uid 1000 --user-group --no-create-home airgrabber \
    && mkdir /data && chown airgrabber:airgrabber /data
USER airgrabber
VOLUME /data

# `docker stop` sends SIGTERM: the server closes cleanly (app/server_mode.py).
CMD ["python", "main.py", "--server"]
