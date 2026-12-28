"""Run lua/factory.lua for real.

lupa gives us Lua 5.4, tests/lua/fakecc.lua fakes the ComputerCraft peripherals, and
the fake's `http` funnels every request through the FastAPI TestClient of the app
under test. So these tests exercise the shipped library against the shipped server,
with no Minecraft and no sockets: bootstrap, dial-null, store, take, unstackable
caps, peripheral and network failures, the audit path, and fluid.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.conftest import HEADERS

lupa = pytest.importorskip("lupa")

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "lua"
IRON = "minecraft:iron_ingot"
SWORD = "minecraft:iron_sword"
WATER = "minecraft:water"


def _path(url: str) -> str:
    parts = urlsplit(url)
    return parts.path + (f"?{parts.query}" if parts.query else "")


@pytest.fixture
def lua(client, settings) -> Any:  # noqa: ARG001 - client starts the app
    runtime = lupa.lua54.LuaRuntime(unpack_returned_tuples=True)
    g = runtime.globals()

    def transport(method: str, url: str, body: str | None, key: str) -> tuple[int, str]:
        headers = {"X-API-Key": key or ""}
        if body is None:
            response = client.request(method, _path(url), headers=headers)
        else:
            response = client.request(
                method, _path(url), content=body, headers={**headers, "Content-Type": "application/json"}
            )
        return response.status_code, response.text

    g.FAKECC_SOURCE = (FAKE / "fakecc.lua").read_text(encoding="utf-8")
    g.FACTORY_SOURCE = (ROOT / "lua" / "factory.lua").read_text(encoding="utf-8")
    g.TRANSPORT = transport
    g.SLEEP_PAST_TTL = settings.reservation_ttl + 0.15
    g.NULL_CHANNEL = settings.null_channel
    g.sleep = time.sleep
    return runtime


def test_node_library_against_the_server(lua: Any, client) -> None:
    passed = lua.execute((FAKE / "node_test.lua").read_text(encoding="utf-8"))
    checks = lua.globals().CHECKS
    assert passed == len(checks) and passed >= 25

    bins = client.get("/api/bins", headers=HEADERS).json()["bins"]
    swords = [b for b in bins if SWORD in b["contents"]]
    assert len(swords) == 3, "three sword stores, three bins"
    assert all(b["contents"][SWORD] == 9 for b in swords), "each holds exactly 9 swords"
    assert len({(b["channel"], b["password"]) for b in swords}) == 3
    # A cap is learned from a shortfall: the first two stores asked for more than fit.
    # The third asked for exactly 9 and moved 9, so its bin is still believed to hold 576.
    assert sorted(b["cap"] or 0 for b in swords) == [0, 9, 9]

    assert all(not b["audit_requested"] for b in bins), "the expired audit was settled"

    # the audit that was triggered by the abandoned reservation corrected the ledger
    audits = client.get("/api/audits", headers=HEADERS).json()["audits"]
    assert any(a["reason"] == "expired" and a["node_id"] == "ghost" for a in audits)
    corrected = [a for a in audits if a["reason"] == "audit" and a["node_id"] == "test-node" and a["actual"] == "{}"]
    assert corrected and json.loads(corrected[0]["expected"]) == {IRON: 60}

    stock = client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()
    assert stock["available"] == 0 and stock["stored"] == 0

    water = client.get("/api/stock", params={"kind": "fluid", "item": WATER}, headers=HEADERS).json()
    assert water["available"] == 600 and water["stored"] == 600

    nodes = {n["id"] for n in client.get("/api/nodes", headers=HEADERS).json()["nodes"]}
    assert {"test-node", "fluid-node"} <= nodes


@pytest.mark.parametrize("name", ["factory.lua", "bootstrap.lua", "farm_node.lua"])
def test_every_lua_file_is_behind_the_key(client, name: str) -> None:
    assert client.get(f"/lua/{name}", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get(f"/lua/{name}").status_code == 401, "the lua files are behind the API key too"


@pytest.mark.parametrize("name", ["bootstrap.lua", "farm_node.lua"])
def test_every_lua_file_served_over_http_is_the_file_on_disk(client, name: str) -> None:
    """factory.lua is the one exception: the server bakes its url and key into it."""
    response = client.get(f"/lua/{name}", headers=HEADERS)
    assert response.status_code == 200
    assert response.text == (ROOT / "lua" / name).read_text(encoding="utf-8")


def test_a_node_reads_the_url_and_key_from_the_served_library(lua: Any, client, settings: Any) -> None:
    """The whole point of baking: node.lua passes an id and nothing else, and the node
    still knows where the server is and what the key is. The copy the server hands out
    is what gets loaded here, not the repo copy."""
    lua.globals().SERVED_SOURCE = client.get("/lua/factory.lua", headers=HEADERS).text
    node = lua.execute(
        'local factory = assert(load(SERVED_SOURCE, "factory.lua"))()\n'
        'return factory.new{ id = "baked-node", log = function() end }'
    )
    assert node.url == settings.public_url
    assert node.token == settings.api_key


def test_the_repo_copy_still_wants_a_url_passed_in(lua: Any) -> None:
    """The file in the repository has SERVER_DEFAULTS = nil, so it cannot silently dial
    nowhere: factory.new says what is missing."""
    message = lua.execute(
        'local factory = assert(load(FACTORY_SOURCE, "factory.lua"))()\n'
        'local ok, err = pcall(factory.new, { id = "no-url" })\n'
        'if ok then return "NO ERROR" end\n'
        'return tostring(err)'
    )
    assert "url is required" in message


@pytest.mark.parametrize("name", ["factory.lua", "bootstrap.lua", "farm_node.lua"])
def test_every_lua_file_compiles(lua: Any, name: str) -> None:
    """bootstrap.lua and farm_node.lua are not executed here, but they must at least
    be valid Lua, and in CC's dialect (no Lua 5.4-only syntax)."""
    compile_lua = lua.eval(
        "function(src, name) local f, err = load(src, name) "
        "if f then return 'OK' else return 'ERROR: ' .. tostring(err) end end"
    )
    assert compile_lua((ROOT / "lua" / name).read_text(encoding="utf-8"), name) == "OK"
