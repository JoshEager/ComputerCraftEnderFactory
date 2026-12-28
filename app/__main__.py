"""`uv run python -m app` starts the server with uvicorn."""

from __future__ import annotations

import os

import uvicorn

from .config import ConfigError, Settings
from .server import create_app


def main() -> None:
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        raise SystemExit(f"configuration error: {exc}") from exc

    host = os.environ.get("FACTORY_HOST", "127.0.0.1")
    raw_port = os.environ.get("FACTORY_PORT", "8000")
    try:
        port = int(raw_port)
    except ValueError as exc:
        raise SystemExit(f"FACTORY_PORT must be an integer, got {raw_port!r}") from exc

    uvicorn.run(create_app(settings), host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
