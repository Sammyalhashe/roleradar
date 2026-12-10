FROM node:22-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    ROLERADAR_DATA_DIR=/data \
    ROLERADAR_FRONTEND_DIST=/app/frontend/dist \
    PATH=/app/backend/.venv/bin:$PATH

WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/src ./src
RUN uv sync --frozen --no-dev \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY --from=frontend /build/frontend/dist /app/frontend/dist

RUN useradd --system --uid 10001 --home-dir /data roleradar \
    && mkdir -p /data \
    && chown roleradar /data \
    && chmod -R a+rX /opt/playwright
USER roleradar

VOLUME /data
EXPOSE 8420

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request as u; u.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8420'), timeout=4)"

CMD ["sh", "-c", "exec uvicorn roleradar.main:app --host 0.0.0.0 --port ${PORT:-8420}"]
