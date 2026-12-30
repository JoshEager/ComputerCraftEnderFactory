# syntax=docker/dockerfile:1

# The uv image is Python plus uv, on Debian slim. uv resolves the lockfile at build time,
# so the container gets exactly the versions in uv.lock.
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

# FACTORY_HOST listens on all interfaces: 127.0.0.1 inside a container is only reachable
# from inside the container, so a published port would have nothing behind it.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    FACTORY_HOST=0.0.0.0 \
    FACTORY_PORT=8000 \
    FACTORY_DB_PATH=/data/factory.sqlite3 \
    FACTORY_LUA_DIR=/app/lua

WORKDIR /app

# Dependencies first, so this layer only rebuilds when pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# The application and the .lua files served by GET /lua/{name}. Nothing else is needed:
# tests, docs and .env stay out of the image (see .dockerignore).
COPY app ./app
COPY lua ./lua

# The SQLite database is the only state, in /data. It is owned by an unprivileged user;
# the server never needs root.
RUN useradd --system --uid 10001 --create-home --home-dir /home/factory factory \
 && mkdir -p /data \
 && chown factory:factory /data
USER factory

VOLUME ["/data"]
EXPOSE 8000

# /health is the one route that needs no API key.
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('FACTORY_PORT', '8000'), timeout=3)"

CMD ["python", "-m", "app"]
