"""`uv run python -m app.ui` -- the admin UI, with the API server started beside it.

One command runs both halves:

  * the FastAPI server on FACTORY_HOST:FACTORY_PORT (default 127.0.0.1:8000), unless a
    factory server is already answering /health there or FACTORY_UI_BACKEND_URL names a
    server somewhere else;
  * the Flask UI on FACTORY_UI_HOST:FACTORY_UI_PORT (default 127.0.0.1:8001), proxying
    GET /api/... to that server.

The UI is given no key at startup: whoever opens it types the server's FACTORY_API_KEY
into the sign-in form.
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

import uvicorn
from dotenv import load_dotenv

from ..config import ConfigError, Settings
from ..server import create_app
from .web import create_ui

#: Loopback stand-in for a server bound to every interface: the UI runs on the same box.
_WILDCARDS = ("0.0.0.0", "::", "")


def _probe(url: str, timeout: float = 1.0) -> bool:
    """True if `url` answers /health the way the factory server does."""
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=timeout) as response:
            body = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return isinstance(body, dict) and body.get("ok") is True


def _env_port(name: str, default: int) -> int:
    raw = os.environ.get(name, str(default))
    try:
        return int(raw)
    except ValueError as exc:
        raise SystemExit(f"{name} must be an integer, got {raw!r}") from exc


def start_api(settings: Settings, host: str, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    """Run the FastAPI app in a daemon thread and wait until /health answers."""
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host=host, port=port, log_level="info")
    )
    thread = threading.Thread(target=server.run, name="factory-api", daemon=True)
    thread.start()
    return server, thread


def wait_for_api(url: str, thread: threading.Thread, timeout: float = 15.0) -> None:
    """Block until `url` answers /health, or fail loudly (port taken, config bad, ...)."""
    deadline = time.monotonic() + timeout
    while not _probe(url):
        if not thread.is_alive():
            raise SystemExit(f"the API server exited before it came up at {url} (is the port taken?)")
        if time.monotonic() > deadline:
            raise SystemExit(f"the API server did not answer /health at {url} within {timeout:.0f} s")
        time.sleep(0.1)


def main() -> None:
    # `.env` also carries FACTORY_UI_HOST/PORT/SECRET, and the Settings.from_env() call
    # below is skipped when FACTORY_UI_BACKEND_URL is set, so load it here for both.
    load_dotenv(override=False)
    api = None
    override = os.environ.get("FACTORY_UI_BACKEND_URL", "").strip()
    if override:
        backend_url = override.rstrip("/")
        print(f"api: using {backend_url} (FACTORY_UI_BACKEND_URL); not starting a local server")
    else:
        try:
            settings = Settings.from_env()
        except ConfigError as exc:
            raise SystemExit(f"configuration error: {exc}") from exc
        api_host = os.environ.get("FACTORY_HOST", "127.0.0.1")
        api_port = _env_port("FACTORY_PORT", 8000)
        dial_host = "127.0.0.1" if api_host in _WILDCARDS else api_host
        backend_url = f"http://{dial_host}:{api_port}"
        if _probe(backend_url):
            print(f"api: using the factory server already running at {backend_url}")
        else:
            api, thread = start_api(settings, api_host, api_port)
            wait_for_api(backend_url, thread)
            print(f"api: started on {backend_url} (FACTORY_HOST and FACTORY_PORT)")

    ui_host = os.environ.get("FACTORY_UI_HOST", "127.0.0.1")
    ui_port = _env_port("FACTORY_UI_PORT", 8001)
    ui = create_ui(backend_url)
    print(
        f"ui:  http://{ui_host}:{ui_port} -- sign in with FACTORY_API_KEY; "
        f"every page is read from {backend_url}"
    )
    try:
        ui.run(host=ui_host, port=ui_port, debug=False, use_reloader=False, threaded=True)
    finally:
        if api is not None:
            api.should_exit = True


if __name__ == "__main__":
    main()
