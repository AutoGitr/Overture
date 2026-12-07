# syntax=docker/dockerfile:1.29@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# apt packages track the pinned base image and Debian's security updates rather
# than pinned versions.
# hadolint global ignore=DL3008

# Vite emits architecture-independent assets; avoid emulation for arm64 releases.
FROM --platform=$BUILDPLATFORM oven/bun:1.4.5-slim@sha256:b780593f3e10918cbdaec3d5a08d52224b9198069a65eb47812085c2ec007643 AS frontend

WORKDIR /build

COPY frontend/package.json frontend/bun.lock ./
RUN --mount=type=cache,target=/root/.bun/install/cache \
    bun install --frozen-lockfile && \
    mkdir -p /licenses/frontend && \
    find node_modules -type f \( -iname 'license*' -o -iname 'copying*' -o -iname 'notice*' \) \
        -exec cp --parents -t /licenses/frontend/ '{}' +

COPY frontend/ .
RUN bun run build

FROM python:3.15.2-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS python-base

FROM astral/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af AS uv

# The image and the native archive ship the same pinned tools.
FROM denoland/deno:bin-2.9.6@sha256:4cf0029b9aeeeed5efcbb71828737f0d7c8c8a20072df960e51a5679ef0d21ba AS deno
FROM mwader/static-ffmpeg:9.0.2@sha256:7d9bdaaf887f7e6ce6151f67325c344074b5ff1fb75316011c3376503e449a7b AS ffmpeg

FROM python-base AS backend-deps

# Precompile once in the cached dependency layer for repeated yt-dlp subprocesses.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project && \
    mkdir -p /licenses/python && \
    find .venv/lib/python3.15/site-packages -type f \
        \( -path '*dist-info/licenses/*' -o -iname 'license*' -o -iname 'copying*' -o -iname 'notice*' \) \
        -exec cp --parents -t /licenses/python/ '{}' +

FROM backend-deps AS application
COPY src/ ./src
COPY .github/README.md ./.github/README.md
COPY LICENSE ./
COPY licenses/ ./licenses/
COPY --from=frontend /src/overture/frontend ./src/overture/frontend
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable && \
    uv build --wheel --out-dir /dist

# The native archive: python-build-standalone with the same locked packages and tools.
FROM application AS native-build
ENV UV_PYTHON_DOWNLOADS=manual
RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends binutils && \
    rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=deno /deno /build/tools/
COPY --from=ffmpeg /ffmpeg /ffprobe /build/tools/
COPY --from=backend-deps /licenses/python/ /build/licenses/dependencies/python/
COPY --from=frontend /licenses/frontend/ /build/licenses/dependencies/frontend/
COPY LICENSE licenses/ /build/licenses/
COPY packaging/linux/build.py packaging/linux/install.sh packaging/linux/uninstall.sh \
    packaging/linux/overture packaging/linux/python packaging/linux/overture.service /build/
RUN --mount=type=cache,target=/root/.cache/uv \
    .venv/bin/python /build/build.py --project . --output /out

FROM scratch AS native-artifact
COPY --from=native-build /out/ /

# The default build target, so it stays the last stage.
FROM python-base AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    OVERTURE_CONFIG_DIR=/config \
    OVERTURE_HOST=0.0.0.0 \
    DENO_DIR=/config/cache/deno \
    XDG_CACHE_HOME=/config/cache \
    TZ=UTC \
    PATH="/app/.venv/bin:$PATH"

# Keep apt downloads across builds, without putting them in image layers.
# Debian publishes security fixes before the official image is rebuilt with
# them, so each build applies them. apt is then removed through dpkg, so image
# scanners do not report it. A layer cache would otherwise keep an upgrade from
# before a fix was published, so builds pass the day to re-run it daily.
ARG APT_UPGRADE_DAY=unset
RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt/lists,sharing=locked \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        ca-certificates libfribidi0 tzdata && \
    groupadd --gid 1000 overture && \
    useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin overture && \
    install -d -o overture -g overture -m 0750 /config && \
    dpkg --remove --force-remove-protected apt "$(dpkg-query -W -f='${Package}' 'libapt-pkg*')" && \
    rm -rf /etc/apt /usr/bin/dpkg* /usr/local/lib/python*/site-packages/*

COPY --from=deno /deno /usr/local/bin/deno
COPY --from=ffmpeg /ffmpeg /ffprobe /usr/local/bin/

WORKDIR /app

COPY --from=backend-deps /app/.venv ./.venv
# Overture gets its own small layer, so an update that keeps the dependencies
# downloads only that.
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    --mount=from=application,source=/dist,target=/dist \
    uv pip install --python .venv/bin/python --no-deps --no-cache \
        --compile-bytecode --link-mode copy /dist/overture-*.whl
COPY --from=backend-deps /licenses/python/ /usr/share/licenses/overture/dependencies/python/
COPY --from=frontend /licenses/frontend/ /usr/share/licenses/overture/dependencies/frontend/
COPY LICENSE /usr/share/licenses/overture/
COPY licenses/ /usr/share/licenses/overture/

# Release metadata must not invalidate the cached layers above.
ARG APP_VERSION=development
ARG BUILD_DATE=unknown
ARG VCS_REF=unknown

LABEL org.opencontainers.image.title="Overture" \
      org.opencontainers.image.description="Artwork, collections & themes for Plex, Jellyfin and Emby" \
      org.opencontainers.image.source="https://github.com/AutoGitr/Overture" \
      org.opencontainers.image.url="https://github.com/AutoGitr/Overture" \
      org.opencontainers.image.documentation="https://autogitr.github.io/Overture/overture" \
      org.opencontainers.image.created="$BUILD_DATE" \
      org.opencontainers.image.revision="$VCS_REF" \
      org.opencontainers.image.version="$APP_VERSION" \
      org.opencontainers.image.licenses="AGPL-3.0-only"

USER 1000:1000

EXPOSE 5885

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5885/api/ready', timeout=5)"]

ENTRYPOINT ["overture"]
CMD ["serve"]
