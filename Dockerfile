# syntax=docker/dockerfile:1.7

# Stage 1: Frontend SPA build (builds empty placeholder when frontend/ is not yet scaffolded)
FROM node:24-slim AS frontend-builder
WORKDIR /build/frontend
COPY . /build/repo
RUN mkdir -p /build/dist && \
    if [ -f /build/repo/frontend/package.json ]; then \
      cp -r /build/repo/frontend/. /build/frontend/ && \
      npm ci && \
      npm run build && \
      cp -r dist/. /build/dist/; \
    fi

# Stage 2: Python dependency install with uv
FROM python:3.12-slim AS python-builder
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-editable

# Stage 3: Minimal unprivileged runtime
FROM python:3.12-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANGGRAPH_STRICT_MSGPACK=true \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --gid 10001 wikiwoowoo && \
    useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin wikiwoowoo

WORKDIR /app
COPY --from=python-builder /opt/venv /opt/venv
COPY --from=frontend-builder /build/dist /app/static
COPY backend/alembic.ini /app/backend/alembic.ini
COPY backend/migrations /app/backend/migrations
COPY config /app/config

RUN chown -R 10001:10001 /app
USER 10001:10001

ENTRYPOINT ["wikiwoowoo"]
CMD ["api", "--host", "0.0.0.0", "--port", "8080"]
