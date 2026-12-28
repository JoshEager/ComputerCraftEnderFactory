"""The Flask admin UI: read-only views of the ledger, behind an API key prompt.

Nothing here touches the database. Each page calls the factory server's GET endpoints
(api/stock, api/bins, api/nodes, api/transfers, api/audits) with the key the visitor
entered at /login, and renders the reply. The key lives in the signed, httpOnly Flask
session cookie, so it never appears in page source or JavaScript; signing out drops it.

The key is the server's own FACTORY_API_KEY. The UI has no password of its own: a
visitor who does not have the key cannot see anything, and a visitor who has it can see
exactly what a node with that key could fetch.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from typing import Any

from flask import Flask, Response, flash, redirect, render_template, request, session, url_for
from markupsafe import Markup

from .backend import Backend, BackendError

#: Limit query values the transfers and audits pages offer; the server caps at 500.
LIMITS = (25, 50, 100, 250)
DEFAULT_LIMIT = 50


def time_tag(seconds: float) -> Markup:
    """An epoch timestamp as a <time> element: server-local text, browser-local after JS."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seconds))
    return Markup('<time data-epoch="{:.0f}">{}</time>').format(seconds, stamp)


def ago(seconds: float) -> str:
    """`seconds` (an epoch) as '3m ago'; computed at render time, so a refresh updates it."""
    delta = max(0.0, time.time() - seconds)
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if delta >= size:
            return f"{int(delta // size)}{unit} ago"
    return f"{int(delta)}s ago"


def contents_text(value: Any) -> str:
    """A contents map as 'minecraft:iron_ingot × 64, ...'; 'empty' for {}.

    The audits endpoint hands expected/actual out as the JSON text stored in its column
    (or None), so the string form is parsed before formatting.
    """
    if value is None:
        return "—"
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return value
    if not isinstance(value, dict):
        return str(value)
    if not value:
        return "empty"
    return ", ".join(f"{item} × {amount}" for item, amount in sorted(value.items()))


def create_ui(backend_url: str, secret_key: str | None = None) -> Flask:
    app = Flask(__name__)
    # Random per process unless configured: restarting the UI signs everyone out, which
    # for a key prompt on a LAN box is the right side of the trade against a fixed secret.
    app.secret_key = secret_key or os.environ.get("FACTORY_UI_SECRET") or secrets.token_hex(32)
    app.config.update(
        BACKEND_URL=backend_url.rstrip("/"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    backend = Backend(app.config["BACKEND_URL"])
    app.extensions["factory_backend"] = backend

    app.jinja_env.globals.update(time_tag=time_tag, ago=ago, now=time.time)
    app.jinja_env.filters["contents"] = contents_text

    class SignedOut(Exception):
        """No usable key: either none was entered or the server refused the stored one."""

    def call(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        key = session.get("api_key")
        if not key:
            raise SignedOut()
        try:
            return backend.get(path, key, params)
        except BackendError as exc:
            if exc.status == 401:
                raise SignedOut() from exc
            raise

    def limit_from_request() -> int:
        try:
            limit = int(request.args.get("limit", DEFAULT_LIMIT))
        except ValueError:
            return DEFAULT_LIMIT
        return limit if limit in LIMITS else DEFAULT_LIMIT

    # ------------------------------------------------------------------ plumbing

    @app.before_request
    def require_sign_in() -> Response | None:
        if request.endpoint in ("login", "login_submit", "static"):
            return None
        if not session.get("api_key"):
            return redirect(url_for("login"))
        return None

    @app.after_request
    def no_store(response: Response) -> Response:
        # Pages are live views of a ledger; a cached one would be a lie after a refresh.
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(SignedOut)
    def signed_out(_exc: SignedOut) -> Response:
        session.pop("api_key", None)
        flash("the factory server refused the stored key; sign in again", "error")
        return redirect(url_for("login"))

    @app.errorhandler(BackendError)
    def backend_failed(exc: BackendError) -> tuple[str, int]:
        return render_template("error.html", page="", message=str(exc)), 502

    # -------------------------------------------------------------------- sign in

    @app.get("/login")
    def login() -> Response | str:
        if session.get("api_key"):
            return redirect(url_for("index"))
        return render_template("login.html", page="login", error=None)

    @app.post("/login")
    def login_submit() -> Response | tuple[str, int]:
        key = (request.form.get("api_key") or "").strip()
        if not key:
            return render_template(
                "login.html", page="login", error="paste the server's API key (FACTORY_API_KEY)"
            ), 400
        try:
            # A throwaway authenticated GET: 200 means the key is the server's, 401 means not.
            backend.get("/api/nodes", key)
        except BackendError as exc:
            if exc.status == 401:
                message = "the server refused that key (HTTP 401: missing or invalid X-API-Key)"
                return render_template("login.html", page="login", error=message), 401
            return render_template("login.html", page="login", error=str(exc)), 502
        session.clear()
        session["api_key"] = key
        return redirect(url_for("index"))

    @app.post("/logout")
    def logout() -> Response:
        session.clear()
        return redirect(url_for("login"))

    # ---------------------------------------------------------------------- pages

    @app.get("/")
    def index() -> str:
        item = (request.args.get("item") or "").strip()
        kind = request.args.get("kind", "item")
        if kind not in ("item", "fluid"):
            kind = "item"

        stock: dict[str, int] | None = None
        stock_error: str | None = None
        if item:
            try:
                reply = call("/api/stock", {"item": item, "kind": kind})
                stock = {"available": reply["available"], "stored": reply["stored"]}
            except BackendError as exc:
                stock_error = (
                    "that is not an item id: they look like minecraft:iron_ingot "
                    "(lowercase namespace:path)"
                    if exc.status == 422
                    else str(exc)
                )

        bins = call("/api/bins")["bins"]
        nodes = call("/api/nodes")["nodes"]
        summary = {
            "nodes": len(nodes),
            "active": sum(1 for b in bins if b["state"] == "active"),
            "quarantined": sum(1 for b in bins if b["state"] == "quarantined"),
            "retired": sum(1 for b in bins if b["state"] == "retired"),
            "audits": sum(1 for b in bins if b["audit_requested"]),
        }
        return render_template(
            "index.html",
            page="index",
            item=item,
            kind=kind,
            stock=stock,
            stock_error=stock_error,
            summary=summary,
        )

    @app.get("/bins")
    def bins() -> str:
        return render_template("bins.html", page="bins", bins=call("/api/bins")["bins"])

    @app.get("/nodes")
    def nodes() -> str:
        return render_template("nodes.html", page="nodes", nodes=call("/api/nodes")["nodes"])

    @app.get("/transfers")
    def transfers() -> str:
        limit = limit_from_request()
        rows = call("/api/transfers", {"limit": limit})["transfers"]
        return render_template("transfers.html", page="transfers", transfers=rows, limit=limit)

    @app.get("/audits")
    def audits() -> str:
        limit = limit_from_request()
        rows = call("/api/audits", {"limit": limit})["audits"]
        return render_template("audits.html", page="audits", audits=rows, limit=limit)

    return app
