# syntax=docker/dockerfile:1
# Front-end build (React 19 + TypeScript): produces the static web UI from the LOCKED
# dependencies (npm ci reads web/package-lock.json; versions are pinned exactly).
# Used as the first stage of deploy/Dockerfile; can also be built alone:
#   docker build -f deploy/web.Dockerfile -t pqp-web-build:0.9.0 .
FROM node:22.23.3-bookworm-slim AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npm run typecheck && npm run build
