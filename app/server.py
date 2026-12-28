"""The HTTP side: routes, auth, and the request/response shapes the Lua library speaks.

Everything here is a thin wrapper over app.ledger. Endpoints are plain `def` so FastAPI
runs them on its threadpool; each request opens its own SQLite connection.
"""

from __future__ import annotations

import hmac
import json
import re
import time
from collections.abc import Iterator
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from . import __version__, ledger
from .config import PROTOCOL_VERSION, Settings
from .db import connect, init_db, write_tx

NODE_ID = r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"
ITEM_ID = r"^[a-z0-9_.-]+:[a-z0-9_./-]+$"
#: A downloadable program in FACTORY_LUA_DIR. One path segment, no leading dot, .lua only.
LUA_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\.lua$")

#: The node library. Unlike every other .lua file, it is served with the server's url and
#: API key baked in, so a node program on the computer passes neither to factory.new.
LIBRARY_NAME = "factory.lua"

#: The line in lua/factory.lua that the baked defaults replace. Exactly one, or the
#: library is not served: a node with no url is worse than a loud server error.
DEFAULTS_LINE = re.compile(r"^local SERVER_DEFAULTS = nil\b.*$", re.MULTILINE)
Kind = Literal["item", "fluid"]


class UnbakeableLibrary(RuntimeError):
    """Raised when lua/factory.lua has lost the line the baked defaults go on."""


def lua_string(value: str) -> str:
    """`value` as a Lua string literal, for source the server generates.

    Only what could end the literal or the line is escaped. Control characters go out as
    three-digit decimal escapes, which Lua reads back verbatim and which cannot swallow
    the character after them (a \\ddd escape stops at three digits).
    """
    out = ['"']
    for char in value:
        if char == "\\":
            out.append("\\\\")
        elif char == '"':
            out.append('\\"')
        elif ord(char) < 32 or ord(char) == 127:
            out.append("\\%03d" % ord(char))
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def with_server_defaults(body: str, settings: Settings) -> str:
    """Put the server's url and API key into the library on the way out.

    The fetched copy of factory.lua then knows both, so a node program written for it
    passes only its own id and storages. The repo copy keeps `SERVER_DEFAULTS = nil`,
    which is what makes it runnable and testable without a server's secrets.
    """
    baked = "local SERVER_DEFAULTS = { url = %s, token = %s }" % (
        lua_string(settings.public_url),
        lua_string(settings.api_key),
    )
    patched, count = DEFAULTS_LINE.subn(lambda _match: baked, body)
    if count != 1:
        raise UnbakeableLibrary(
            f"{LIBRARY_NAME} must contain exactly one 'local SERVER_DEFAULTS = nil' line, found {count}"
        )
    return patched


class PortInfo(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="unknown", max_length=16)


class HelloBody(BaseModel):
    node: str = Field(pattern=NODE_ID, max_length=64)
    label: str | None = Field(default=None, max_length=128)
    protocol: int
    ports: list[PortInfo] = Field(default_factory=list)


class HeartbeatBody(BaseModel):
    node: str = Field(pattern=NODE_ID, max_length=64)


class MoveBody(BaseModel):
    node: str = Field(pattern=NODE_ID, max_length=64)
    kind: Kind = "item"
    item: str = Field(pattern=ITEM_ID, max_length=128)
    count: int = Field(ge=1, le=1_000_000)


class DoneBody(BaseModel):
    node: str = Field(pattern=NODE_ID, max_length=64)
    transfer: str = Field(min_length=1, max_length=64)
    moved: int = Field(ge=0, le=1_000_000)
    contents: list[dict[str, Any]] | None = None
    blocked: bool = False


class AuditBody(BaseModel):
    node: str = Field(pattern=NODE_ID, max_length=64)
    kind: Kind
    channel: int = Field(ge=1, le=10)
    password: str = Field(max_length=16)
    contents: list[dict[str, Any]]


def create_app(settings: Settings) -> FastAPI:
    """Build the app around a fixed Settings object (tests pass their own)."""
    init_db(settings.database_path)

    app = FastAPI(
        title="ComputerCraft Ender Factory",
        version=__version__,
        summary="Ledger for Create ender transmitter mailboxes driven by ComputerCraft nodes",
    )

    # ------------------------------------------------------------------ plumbing

    def get_conn(request: Request) -> Iterator[Any]:
        conn = connect(settings.database_path)
        try:
            yield conn
        finally:
            conn.close()

    def auth(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
        if x_api_key is None or not hmac.compare_digest(x_api_key, settings.api_key):
            raise HTTPException(status_code=401, detail="missing or invalid X-API-Key")

    def fail(exc: ledger.LedgerError) -> HTTPException:
        return HTTPException(status_code=exc.status_code, detail=str(exc))

    def kinds_of(ports: list[PortInfo]) -> list[str]:
        return [p.kind for p in ports if p.kind in (ledger.ITEM, ledger.FLUID)]

    def envelope(**payload: Any) -> dict[str, Any]:
        return {"ok": True, "protocol": PROTOCOL_VERSION, "time": time.time(), **payload}

    # -------------------------------------------------------------------- routes

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "protocol": PROTOCOL_VERSION, "version": __version__}

    @app.get("/lua/{name}", dependencies=[Depends(auth)], response_class=PlainTextResponse)
    def lua_file(name: str) -> PlainTextResponse:
        """Any .lua file in FACTORY_LUA_DIR: factory.lua, bootstrap.lua, farm_node.lua, yours.

        One flat directory, flat names, no path separators: the name is checked against
        LUA_NAME and the resolved path has to sit directly in the directory, so nothing
        outside it can be read through this route even by a crafted URL.

        factory.lua is the one file not sent byte for byte: its SERVER_DEFAULTS line
        goes out carrying this server's url and API key (with_server_defaults).
        """
        if not LUA_NAME.fullmatch(name):
            raise HTTPException(status_code=404, detail=f"no lua file named {name!r}")
        path = settings.lua_dir / name
        if path.resolve().parent != settings.lua_dir.resolve() or not path.is_file():
            raise HTTPException(status_code=404, detail=f"no lua file named {name!r}")
        body = path.read_text(encoding="utf-8")
        if name == LIBRARY_NAME:
            try:
                body = with_server_defaults(body, settings)
            except UnbakeableLibrary as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        return PlainTextResponse(body, media_type="text/plain; charset=utf-8")

    @app.post("/api/hello")
    def hello(body: HelloBody, conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        if body.protocol != PROTOCOL_VERSION:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"protocol mismatch: server speaks {PROTOCOL_VERSION}, node speaks {body.protocol}. "
                    "Re-fetch factory.lua on this computer."
                ),
            )
        kinds = kinds_of(body.ports)
        with write_tx(conn):
            ledger.expire_reservations(conn, settings)
            ledger.touch_node(
                conn,
                body.node,
                label=body.label,
                ports=[p.model_dump() for p in body.ports],
            )
            audits = ledger.claim_audits(conn, settings, kinds)
        return envelope(
            node=body.node,
            null={"channel": settings.null_channel, "password": settings.null_password},
            audits=audits,
        )

    @app.post("/api/heartbeat")
    def heartbeat(body: HeartbeatBody, conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        with write_tx(conn):
            row = conn.execute("SELECT ports FROM nodes WHERE id = ?", (body.node,)).fetchone()
            ports = [] if row is None else json.loads(row["ports"])
            kinds = [p.get("kind") for p in ports if p.get("kind") in (ledger.ITEM, ledger.FLUID)]
            ledger.expire_reservations(conn, settings)
            ledger.touch_node(conn, body.node)
            audits = ledger.claim_audits(conn, settings, kinds)
        return envelope(node=body.node, audits=audits)

    @app.post("/api/take")
    def take(body: MoveBody, conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        try:
            with write_tx(conn):
                ledger.touch_node(conn, body.node)
                grant = ledger.allocate_take(conn, settings, body.node, body.kind, body.item, body.count)
                audits = ledger.claim_audits(conn, settings, [body.kind])
        except ledger.LedgerError as exc:
            raise fail(exc) from exc
        return envelope(grant=grant, audits=audits)

    @app.post("/api/store")
    def store(body: MoveBody, conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        try:
            with write_tx(conn):
                ledger.touch_node(conn, body.node)
                grant = ledger.allocate_store(conn, settings, body.node, body.kind, body.item, body.count)
                audits = ledger.claim_audits(conn, settings, [body.kind])
        except ledger.LedgerError as exc:
            raise fail(exc) from exc
        return envelope(grant=grant, audits=audits)

    @app.post("/api/done")
    def done(body: DoneBody, conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        try:
            with write_tx(conn):
                result = ledger.complete_transfer(
                    conn,
                    settings,
                    node_id=body.node,
                    transfer_id=body.transfer,
                    moved=body.moved,
                    contents=body.contents,
                    blocked=body.blocked,
                )
        except ledger.LedgerError as exc:
            raise fail(exc) from exc
        return envelope(**result)

    @app.post("/api/audit")
    def audit(body: AuditBody, conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        try:
            with write_tx(conn):
                result = ledger.record_audit(
                    conn,
                    settings,
                    node_id=body.node,
                    kind=body.kind,
                    channel=body.channel,
                    password=body.password,
                    contents=body.contents,
                )
        except ledger.LedgerError as exc:
            raise fail(exc) from exc
        return envelope(**result)

    @app.get("/api/stock")
    def get_stock(
        conn=Depends(get_conn),
        _: None = Depends(auth),
        item: str = Query(pattern=ITEM_ID, max_length=128),
        kind: Kind = "item",
    ) -> dict[str, Any]:
        return envelope(kind=kind, item=item, **ledger.stock(conn, kind, item))

    @app.get("/api/bins")
    def get_bins(conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        return envelope(bins=ledger.list_bins(conn))

    @app.get("/api/nodes")
    def get_nodes(conn=Depends(get_conn), _: None = Depends(auth)) -> dict[str, Any]:
        return envelope(nodes=ledger.list_nodes(conn))

    @app.get("/api/transfers")
    def get_transfers(
        conn=Depends(get_conn), _: None = Depends(auth), limit: int = Query(default=50, ge=1, le=500)
    ) -> dict[str, Any]:
        return envelope(transfers=ledger.list_transfers(conn, limit))

    @app.get("/api/audits")
    def get_audits(
        conn=Depends(get_conn), _: None = Depends(auth), limit: int = Query(default=50, ge=1, le=500)
    ) -> dict[str, Any]:
        return envelope(audits=ledger.list_audits(conn, limit))

    return app
