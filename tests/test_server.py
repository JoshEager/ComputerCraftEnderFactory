"""End-to-end tests through the HTTP API, in the order a real node would call it."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from .conftest import API_KEY, HEADERS, LUA_DIR

IRON = "minecraft:iron_ingot"
SWORD = "minecraft:iron_sword"
WATER = "minecraft:water"
LAVA = "minecraft:lava"


def snap(contents: dict[str, int]) -> list[dict[str, object]]:
    return [{"item": k, "amount": v} for k, v in contents.items()]


def hello(client: TestClient, node: str = "n1", ports: tuple[str, ...] = ("item",)) -> dict:
    response = client.post(
        "/api/hello",
        json={
            "node": node,
            "protocol": 1,
            "ports": [{"name": f"t{i}", "kind": kind} for i, kind in enumerate(ports)],
        },
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()


def store(client: TestClient, item: str, count: int, node: str = "n1", kind: str = "item") -> dict:
    response = client.post(
        "/api/store", json={"node": node, "kind": kind, "item": item, "count": count}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    return response.json()


def take(client: TestClient, item: str, count: int, node: str = "n1", kind: str = "item") -> dict:
    response = client.post(
        "/api/take", json={"node": node, "kind": kind, "item": item, "count": count}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    return response.json()


def done(
    client: TestClient,
    grant: dict,
    moved: int,
    contents: list | None = None,
    blocked: bool = False,
    node: str = "n1",
):
    payload: dict = {"node": node, "transfer": grant["transfer"], "moved": moved, "blocked": blocked}
    if contents is not None:
        payload["contents"] = contents
    return client.post("/api/done", json=payload, headers=HEADERS)


def bins(client: TestClient) -> list[dict]:
    return client.get("/api/bins", headers=HEADERS).json()["bins"]


# ----------------------------------------------------------------------------- auth


def test_health_is_open_and_api_needs_key(client: TestClient) -> None:
    assert client.get("/health").json()["ok"] is True
    assert client.get("/api/bins").status_code == 401
    assert client.get("/api/bins", headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.get("/api/bins", headers=HEADERS).status_code == 200


def test_lua_library_is_served_behind_the_key(client: TestClient) -> None:
    assert client.get("/lua/factory.lua").status_code == 401
    response = client.get("/lua/factory.lua", headers=HEADERS)
    assert response.status_code == 200
    assert "M.PROTOCOL = 1" in response.text


@pytest.mark.parametrize("name", ["factory.lua", "bootstrap.lua", "farm_node.lua"])
def test_every_program_in_the_lua_dir_is_downloadable(client: TestClient, name: str) -> None:
    """A computer has to be able to fetch bootstrap.lua and the node programs, not just
    the library: that is the whole install path in docs/nodes.md."""
    assert client.get(f"/lua/{name}").status_code == 401
    response = client.get(f"/lua/{name}", headers=HEADERS)
    assert response.status_code == 200
    assert response.text == (LUA_DIR / name).read_text(encoding="utf-8")


def test_the_lua_route_refuses_anything_but_a_flat_lua_name(client: TestClient) -> None:
    """It serves one directory of .lua files and nothing else: no traversal, no other
    extensions, no subdirectories, no dotfiles."""
    for path in (
        "/lua/../app/config.py",
        "/lua/..%2Fapp%2Fconfig.py",
        "/lua/factory.py",
        "/lua/.env",
        "/lua/nope.lua",
        "/lua/sub/nested.lua",
        "/lua/",
    ):
        assert client.get(path, headers=HEADERS).status_code == 404, path


# ---------------------------------------------------------------------------- hello


def test_hello_returns_null_address_and_registers_the_node(client: TestClient) -> None:
    body = hello(client, "gear-farm", ("item", "fluid"))
    assert body["protocol"] == 1
    assert body["null"] == {"channel": 1, "password": "null"}
    assert body["audits"] == []

    nodes = client.get("/api/nodes", headers=HEADERS).json()["nodes"]
    assert [n["id"] for n in nodes] == ["gear-farm"]
    assert {p["kind"] for p in nodes[0]["ports"]} == {"item", "fluid"}


def test_protocol_mismatch_is_refused(client: TestClient) -> None:
    response = client.post("/api/hello", json={"node": "old", "protocol": 99, "ports": []}, headers=HEADERS)
    assert response.status_code == 400
    assert "protocol mismatch" in response.json()["detail"]


# ---------------------------------------------------------------------- store / take


def test_store_allocates_a_bin_and_take_finds_it_again(client: TestClient) -> None:
    hello(client)

    first = store(client, IRON, 200)
    grant = first["grant"]
    assert grant["qty"] == 200
    assert grant["password"] and len(grant["password"]) <= 16
    assert 1 <= grant["channel"] <= 10

    assert done(client, grant, 200, snap({IRON: 200})).status_code == 200
    assert bins(client)[0]["contents"] == {IRON: 200}

    second = take(client, IRON, 100)
    take_grant = second["grant"]
    assert take_grant["qty"] == 100
    assert (take_grant["channel"], take_grant["password"]) == (grant["channel"], grant["password"])
    assert done(client, take_grant, 100, snap({IRON: 100})).status_code == 200

    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 100


def test_take_from_an_empty_factory_returns_a_null_grant(client: TestClient) -> None:
    hello(client)
    assert take(client, IRON, 64)["grant"] is None


def test_store_tops_up_a_bin_that_already_holds_the_item(client: TestClient) -> None:
    hello(client)
    first = store(client, IRON, 100)["grant"]
    done(client, first, 100, snap({IRON: 100}))

    second = store(client, IRON, 100)["grant"]
    assert second["qty"] == 100
    assert second["password"] == first["password"]


def test_store_creates_a_new_bin_when_the_first_is_full(client: TestClient) -> None:
    hello(client)
    first = store(client, IRON, 576)["grant"]
    done(client, first, 576, snap({IRON: 576}))

    second = store(client, IRON, 64)["grant"]
    assert second["password"] != first["password"]
    assert second["qty"] == 64


def test_store_does_not_put_a_second_item_in_an_occupied_bin(client: TestClient) -> None:
    hello(client)
    iron = store(client, IRON, 100)["grant"]
    done(client, iron, 100, snap({IRON: 100}))

    water = store(client, WATER, 100, kind="fluid")["grant"]
    assert water["kind"] == "fluid"
    assert water["password"] != iron["password"]


def test_a_reservation_cannot_be_spent_twice(client: TestClient) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]
    done(client, grant, 100, snap({IRON: 100}))

    first = take(client, IRON, 100)["grant"]
    assert first["qty"] == 100

    # the first take is still reserved, so there is nothing left to hand out
    assert take(client, IRON, 100)["grant"] is None
    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 0

    done(client, first, 100, snap({}))
    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 0


def test_a_partial_take_leaves_the_rest_reserved_and_then_settled(client: TestClient) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]
    done(client, grant, 100, snap({IRON: 100}))

    take_grant = take(client, IRON, 64)["grant"]
    assert take_grant["qty"] == 64
    # the node's chest was full: it only moved 10, and reports what the bin really holds
    done(client, take_grant, 10, snap({IRON: 90}))
    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 90


# ----------------------------------------------------------------------- compliance


def test_a_bin_that_will_not_take_more_learns_its_cap(client: TestClient) -> None:
    hello(client)

    # 64 unstackable swords: the node gets room for 64 but the 9 slots take 9
    first = store(client, SWORD, 64)["grant"]
    assert first["qty"] == 64
    assert done(client, first, 9, snap({SWORD: 9}), blocked=True).status_code == 200

    # the ledger now knows that bin holds 9 swords, so the next store goes elsewhere
    second = store(client, SWORD, 64)["grant"]
    assert second["password"] != first["password"]
    assert second["qty"] == 64



def test_snapshot_replaces_the_ledger_when_nothing_else_is_open(client: TestClient) -> None:
    hello(client)
    grant = store(client, IRON, 576)["grant"]
    done(client, grant, 576, snap({IRON: 576}))

    # someone hoppered items out of the bin behind the ledger's back
    take_grant = take(client, IRON, 100)["grant"]
    done(client, take_grant, 100, snap({IRON: 300}))

    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 300

    entry = client.get("/api/audits", headers=HEADERS).json()["audits"][0]
    assert entry["reason"] == "snapshot"
    assert '"minecraft:iron_ingot": 576' in entry["expected"]
    assert '"minecraft:iron_ingot": 300' in entry["actual"]


def test_a_foreign_item_in_the_snapshot_is_adopted(client: TestClient) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]
    done(client, grant, 100, snap({IRON: 100, "minecraft:coal": 32}))

    assert client.get("/api/stock", params={"item": "minecraft:coal"}, headers=HEADERS).json()["available"] == 32


def test_two_fluid_types_in_one_tank_quarantines_the_bin(client: TestClient) -> None:
    hello(client, ports=("fluid",))
    grant = store(client, WATER, 1000, kind="fluid")["grant"]
    done(client, grant, 1000, snap({WATER: 1000}))

    take_grant = take(client, WATER, 1000, kind="fluid")["grant"]
    done(client, take_grant, 0, snap({WATER: 800, LAVA: 200}))

    entry = bins(client)[0]
    assert entry["state"] == "quarantined"

    # nothing is allocated out of a quarantined bin
    assert take(client, WATER, 1000, kind="fluid")["grant"] is None


def test_a_quiet_bin_is_audited_after_a_lost_transfer(client: TestClient, settings) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]
    done(client, grant, 100, snap({IRON: 100}))

    # a node takes a reservation and dies before reporting
    abandoned = take(client, IRON, 100)["grant"]
    assert abandoned is not None
    time.sleep(settings.reservation_ttl + 0.1)

    # the next heartbeat hands out the audit for the bin the dead node was using
    heartbeat = client.post("/api/heartbeat", json={"node": "n1"}, headers=HEADERS).json()
    assert heartbeat["audits"] == [
        {"kind": "item", "channel": grant["channel"], "password": grant["password"]}
    ]

    # the audit settles the ledger
    audit = client.post(
        "/api/audit",
        json={
            "node": "n1",
            "kind": "item",
            "channel": grant["channel"],
            "password": grant["password"],
            "contents": snap({IRON: 40}),
        },
        headers=HEADERS,
    )
    assert audit.status_code == 200
    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 40
    assert client.post("/api/heartbeat", json={"node": "n1"}, headers=HEADERS).json()["audits"] == []


def test_done_on_an_expired_transfer_is_a_conflict(client: TestClient, settings) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]
    time.sleep(settings.reservation_ttl + 0.1)

    response = done(client, grant, 100, snap({IRON: 100}))
    assert response.status_code == 409
    assert "expired" in response.json()["detail"]


def test_done_is_checked(client: TestClient) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]

    assert done(client, {"transfer": "nope"}, 10).status_code == 404
    assert done(client, grant, 10, node="someone-else").status_code == 409
    assert done(client, grant, 101).status_code == 400

    assert done(client, grant, 100, snap({IRON: 100})).status_code == 200
    assert done(client, grant, 100, snap({IRON: 100})).status_code == 409


def test_audit_of_an_unknown_bin_is_a_404(client: TestClient) -> None:
    hello(client)
    response = client.post(
        "/api/audit",
        json={"node": "n1", "kind": "item", "channel": 4, "password": "bi99999", "contents": []},
        headers=HEADERS,
    )
    assert response.status_code == 404


def test_an_empty_snapshot_empties_the_bin(client: TestClient) -> None:
    hello(client)
    grant = store(client, IRON, 100)["grant"]
    done(client, grant, 100, snap({IRON: 100}))

    take_grant = take(client, IRON, 100)["grant"]
    done(client, take_grant, 0, [])  # the node dialled and found the buffer empty

    assert client.get("/api/stock", params={"item": IRON}, headers=HEADERS).json()["available"] == 0


def test_bad_payloads_are_rejected(client: TestClient) -> None:
    hello(client)
    bad_item = client.post(
        "/api/take", json={"node": "n1", "item": "NotAnId", "count": 1}, headers=HEADERS
    )
    assert bad_item.status_code == 422
    zero = client.post("/api/take", json={"node": "n1", "item": IRON, "count": 0}, headers=HEADERS)
    assert zero.status_code == 422
    bad_kind = client.post(
        "/api/take", json={"node": "n1", "item": IRON, "count": 1, "kind": "gas"}, headers=HEADERS
    )
    assert bad_kind.status_code == 422
