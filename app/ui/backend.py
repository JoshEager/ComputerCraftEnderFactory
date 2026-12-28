"""HTTP client the admin UI uses to talk to the factory server.

The UI holds no database and no API key of its own: every page it shows was fetched
from /api/ over HTTP with the key the person at the browser typed in, so it shows
exactly what a node with that key would see and nothing the ledger did not say.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class BackendError(Exception):
    """A failed call to the factory server.

    `status` is the HTTP status the server answered with, or None when it never
    answered at all (down, wrong URL, network).
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class BackendUnreachable(BackendError):
    """The server did not answer."""


def _detail(body: str) -> str:
    """The server's own error text: FastAPI puts it in `detail`, plain text stays as is."""
    try:
        decoded = json.loads(body)
    except ValueError:
        return body.strip() or "(no detail)"
    detail = decoded.get("detail", decoded) if isinstance(decoded, dict) else decoded
    return detail if isinstance(detail, str) else json.dumps(detail)


class Backend:
    """GET-only: the UI displays the ledger, it does not move items."""

    def __init__(self, base_url: str, timeout: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def get(self, path: str, api_key: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        request = urllib.request.Request(
            url, headers={"X-API-Key": api_key, "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raise BackendError(_detail(exc.read().decode("utf-8", "replace")), exc.code) from exc
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise BackendUnreachable(
                f"could not reach the factory server at {self.base_url}: {reason}"
            ) from exc
        try:
            return json.loads(body)
        except ValueError as exc:
            raise BackendError(f"the reply from {url} was not JSON: {body[:120]!r}") from exc
