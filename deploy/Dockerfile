# syntax=docker/dockerfile:1
# PersonalQuantPlatform local application image (Phase 10-L): FastAPI + the built web UI,
# one process, same origin. Pinned base images (no `latest`); Python dependencies from uv.lock
# (--frozen). Multi-arch: python / node / uv images exist for linux/arm64 (Apple Silicon) and
# linux/amd64 (Intel). No secret is baked into the image; nothing connects to the production
# database; no migration runs automatically.
ARG PYTHON_IMAGE=python:3.11.9-slim-bookworm
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.12.16

FROM node:22.23.3-bookworm-slim AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npm run typecheck && npm run build

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
COPY --from=uv /uv /usr/local/bin/uv
# curl only (health check). Backups in Docker mode run pg_dump INSIDE the database container
# (same major version as the server, 16), see scripts/pqp-backup.sh; nothing else installed.
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN groupadd --system --gid 10001 pqp && useradd --system --uid 10001 --gid pqp --home /app pqp
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
RUN uv sync --frozen --no-dev --no-editable
# the app_0001 migration PROPOSAL is read by `python -m pqp.ops.appdb init` (explicit, manual)
COPY docs/migrations/app_0001/ docs/migrations/app_0001/
COPY --from=web-build /web/dist /app/web-dist
ENV PATH=/opt/venv/bin:$PATH APP_ENV=prod PQP_WEB_DIST=/app/web-dist PQP_LOG_JSON=1 \
    PQP_MIGRATIONS_DIR=/app/docs/migrations
USER pqp
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/api/v1/health/ready || exit 1
# graceful shutdown on SIGTERM (uvicorn stops accepting, in-flight requests finish within 20 s,
# then the DB pool is released)
STOPSIGNAL SIGTERM
CMD ["uvicorn", "pqp.runtime.server:app", "--host", "0.0.0.0", "--port", "8000", \
     "--no-proxy-headers", "--timeout-graceful-shutdown", "20", "--log-level", "warning"]
