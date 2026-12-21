# syntax=docker/dockerfile:1.7
# Build context: repository root  (docker compose build  /  docker build -f backend/Dockerfile .)

# --- 1. dashboard ---------------------------------------------------------------------------------
FROM node:24-bookworm-slim AS web
WORKDIR /web
RUN corepack enable
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
RUN pnpm run build

# --- 2. application -------------------------------------------------------------------------------
FROM python:3.13-slim-bookworm AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DATA_DIR=/data \
    BROWSER_PROFILE_DIR=/data/browser \
    FRONTEND_DIST=/app/frontend/dist \
    ENVIRONMENT=production

WORKDIR /app/backend
COPY backend/pyproject.toml ./
# Install dependencies first (cached layer), then the package itself.
RUN mkdir -p app && touch app/__init__.py \
 && pip install . \
 && python -m playwright install --with-deps chromium \
 && rm -rf app /root/.cache
COPY backend/ ./
RUN pip install --no-deps . \
 && useradd --create-home --uid 10001 atlas \
 && mkdir -p /data && chown atlas:atlas /data
COPY --from=web /web/dist /app/frontend/dist

USER atlas
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
