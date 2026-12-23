ARG NODE_IMAGE=node:24-bookworm-slim
ARG PYTHON_IMAGE=python:3.12-slim
FROM --platform=$BUILDPLATFORM ${NODE_IMAGE} AS web-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --prefer-offline --no-audit --no-fund --fetch-retries=5
COPY static/fonts/ /build/static/fonts/
COPY docs/contracts/i18n-protocol.json /build/docs/contracts/i18n-protocol.json
COPY frontend/ ./
RUN npm run build

FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app/backend:/app \
    AB_MONITOR_ROOT=/app/data \
    AB_MONITOR_STATE_DB=/app/data/state.db \
    AB_MONITOR_LEGACY_MODULE=/app/ab_bangumi_monitor.py \
    AB_MONITOR_UPLOAD_DIR=/app/data/uploads \
    AB_MONITOR_APP_RELEASES=/app/data/app-releases \
    AB_MONITOR_STATIC=/app/static \
    AB_MONITOR_FRONTEND=/app/frontend-dist
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
 && apt-get -o Acquire::https::Timeout=120 -o Acquire::Retries=4 update \
 && apt-get -o Acquire::Retries=4 install -y --no-install-recommends ffmpeg ca-certificates fontconfig fonts-noto-cjk tzdata \
 && fc-match -f '%{family}' ':lang=zh-cn' | grep -q 'Noto.*CJK' \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY tools/check_subtitle_font_runtime.py /usr/local/bin/aniplayer-check-subtitle-fonts.py
COPY tools/check_quality_ffmpeg.py /usr/local/bin/aniplayer-check-quality-ffmpeg.py
RUN chmod 0755 /usr/local/bin/aniplayer-check-quality-ffmpeg.py \
    && python /usr/local/bin/aniplayer-check-subtitle-fonts.py
# Install only runtime requirements, cached independently from code and UI changes.
ARG EXTRAS=proxy
COPY pyproject.toml ./
RUN --mount=type=cache,target=/root/.cache/pip python - <<'PY'
import os, subprocess, sys, tomllib
from pathlib import Path
project = tomllib.loads(Path("pyproject.toml").read_text())["project"]
deps = project["dependencies"].copy()
for name in os.environ["EXTRAS"].split(","):
    if name not in {"proxy", "ocr"}:
        raise SystemExit("EXTRAS must be proxy, ocr or proxy,ocr")
    deps.extend(project["optional-dependencies"][name])
subprocess.run([sys.executable, "-m", "pip", "install", "--retries", "5", "--timeout", "90", *deps], check=True)
PY
COPY deploy/docker/check_media.py /usr/local/bin/aniplayer-check-media.py
RUN python /usr/local/bin/aniplayer-check-media.py
COPY backend/ab_monitor/ ./backend/ab_monitor/
COPY ab_bangumi_monitor.py deploy/docker/container_health.py ./
COPY static/ ./static/
COPY --from=web-build /build/frontend-dist ./frontend-dist
# Keep import-time initialization out of the runtime image and its data volume.
RUN --mount=type=tmpfs,target=/app/data python -c "from ab_monitor import main, worker" && test -s frontend-dist/index.html
EXPOSE 7894
CMD ["python", "-m", "uvicorn", "ab_monitor.main:app", "--host", "0.0.0.0", "--port", "7894", "--no-access-log"]
