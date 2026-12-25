# syntax=docker/dockerfile:1

# The built page is the same for every platform, so it needs no emulation.
FROM --platform=$BUILDPLATFORM oven/bun:1.5.0-alpine AS frontend-build
# The type checker for .vue files doesn't run on Bun.
RUN apk add --no-cache nodejs
WORKDIR /src/frontend
COPY frontend/package.json frontend/bun.lock ./
RUN bun install --frozen-lockfile
COPY frontend/ ./
RUN bun run build

FROM python:3.15-slim-bookworm AS backend-build
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /bin/uv
# Use /app as the venv path so console-script shebangs remain valid in runtime.
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
COPY backend/app ./app

FROM python:3.15-slim-bookworm AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

RUN groupadd --gid 1000 dewcatcher \
    && useradd --uid 1000 --gid 1000 --home-dir /app --shell /usr/sbin/nologin --no-create-home dewcatcher

WORKDIR /app

COPY --from=backend-build --chown=1000:1000 /app/.venv /app/.venv
COPY --from=backend-build --chown=1000:1000 /app/app /app/app
COPY --from=frontend-build --chown=1000:1000 /src/frontend/dist /app/app/static

RUN mkdir -p /app/data /app/logs/runs /app/config \
    && chown -R 1000:1000 /app/data /app/logs /app/config

# Shown in the footer. Empty keeps the version from the code.
ARG VERSION=
ENV VERSION=$VERSION

USER 1000:1000
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=3)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--no-server-header"]
