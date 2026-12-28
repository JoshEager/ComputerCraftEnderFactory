"""Ledger behaviour pinned down with an explicit clock, below the HTTP layer."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from app import ledger
from app.config import Settings
from app.db import connect, init_db, write_tx

IRON = "minecraft:iron_ingot"


@pytest.fixture
def env(tmp_path: Path) -> Iterator[tuple[Settings, object]]:
    settings = Settings(
        api_key="x" * 32,
        database_path=tmp_path / "db.sqlite3",
        lua_dir=tmp_path,
        public_url="http://ledger.test:8000",
        reservation_ttl=30.0,
    )
    init_db(settings.database_path)
    conn = connect(settings.database_path)
    try:
        yield settings, conn
    finally:
        conn.close()


def _stock_in(conn, settings, *, now: float, item: str = IRON) -> None:
    """Put 100 iron in a bin, settled."""
    with write_tx(conn):
        grant = ledger.allocate_store(conn, settings, "producer", "item", item, 100, now=now)
    with write_tx(conn):
        ledger.complete_transfer(
            conn,
            settings,
            "producer",
            grant["transfer"],
            100,
            [{"item": item, "amount": 100}],
            now=now + 1,
        )


def test_a_dead_nodes_reservation_is_released_and_audited(env) -> None:
    settings, conn = env
    _stock_in(conn, settings, now=1000.0)

    with write_tx(conn):
        taken = ledger.allocate_take(conn, settings, "consumer", "item", IRON, 100, now=1010.0)
        assert taken is not None and taken["qty"] == 100
        # reserved, so a second node gets nothing
        assert ledger.allocate_take(conn, settings, "other", "item", IRON, 100, now=1011.0) is None

    late = 1010.0 + settings.reservation_ttl + 1
    with write_tx(conn):
        again = ledger.allocate_take(conn, settings, "other", "item", IRON, 100, now=late)
    assert again is not None and again["qty"] == 100
    assert again["password"] == taken["password"]

    entry = ledger.list_bins(conn)[0]
    assert entry["audit_requested"] is True

    # the audit is claimed once, then handed out again only after the reclaim delay
    with write_tx(conn):
        claimed = ledger.claim_audits(conn, settings, ["item"], now=late)
        assert claimed == [{"kind": "item", "channel": entry["channel"], "password": entry["password"]}]
        assert ledger.claim_audits(conn, settings, ["item"], now=late + 1) == []
        later = late + settings.audit_reclaim_after + 1
        assert len(ledger.claim_audits(conn, settings, ["item"], now=later)) == 1

    # the second reservation has to be gone before an audit is taken as the truth
    settled = late + settings.reservation_ttl + 1
    with write_tx(conn):
        ledger.record_audit(
            conn,
            settings,
            "other",
            "item",
            entry["channel"],
            entry["password"],
            [{"item": IRON, "amount": 40}],
            now=settled,
        )
    assert ledger.stock(conn, "item", IRON, now=settled)["available"] == 40

    reasons = [a["reason"] for a in ledger.list_audits(conn, 10)]
    assert "expired" in reasons


def test_a_node_without_the_right_port_is_not_offered_the_audit(env) -> None:
    settings, conn = env
    _stock_in(conn, settings, now=1000.0)
    with write_tx(conn):
        conn.execute("UPDATE bins SET audit_requested = 1")
        assert ledger.claim_audits(conn, settings, ["fluid"], now=2000.0) == []
        assert len(ledger.claim_audits(conn, settings, ["item"], now=2000.0)) == 1


def test_addresses_are_never_reused(env) -> None:
    settings, conn = env
    before = set()
    for i in range(5):
        item = f"minecraft:item_{i}"
        with write_tx(conn):
            grant = ledger.allocate_store(conn, settings, "n1", "item", item, 10, now=1000.0)
            ledger.complete_transfer(
                conn, settings, "n1", grant["transfer"], 10, [{"item": item, "amount": 10}], now=1001.0
            )
        before.add(grant["password"])

    with write_tx(conn):
        for entry in ledger.list_bins(conn):
            ledger.set_bin_state(conn, entry["id"], "retired")
        after = ledger.allocate_store(conn, settings, "n1", "item", "minecraft:item_0", 10, now=1000.0)
    assert len(before) == 5
    assert after["password"] not in before


def test_addresses_are_random_not_sequential(env) -> None:
    """An address must not be guessable from another address, nor show its place in a
    sequence. That rules out prefixes, counters and shared structure of any kind."""
    settings, conn = env
    grants = []
    for i in range(20):
        # a distinct item each time, settled, so every store has to allocate a fresh bin
        kind = "fluid" if i % 3 == 0 else "item"
        item = f"minecraft:test_{kind}_{i}"
        with write_tx(conn):
            grant = ledger.allocate_store(conn, settings, "n1", kind, item, 10, now=1000.0)
            ledger.complete_transfer(
                conn, settings, "n1", grant["transfer"], 10, [{"item": item, "amount": 10}], now=1001.0
            )
        grants.append(grant)

    passwords = [g["password"] for g in grants]
    assert len(set(passwords)) == len(passwords), "every address is fresh"
    assert len(set((g["channel"], g["password"]) for g in grants)) == len(grants)

    alphabet = set(ledger._PASSWORD_ALPHABET)
    assert not alphabet & set("0Oo1lIL"), "no glyphs that look alike in the game font"
    assert len(alphabet) ** ledger.PASSWORD_LENGTH >= 2**80, "at least 80 bits of address"
    assert ledger.PASSWORD_LENGTH <= 16, "the mod caps a transmitter password at 16"

    for password in passwords:
        assert len(password) == ledger.PASSWORD_LENGTH
        assert set(password) <= alphabet

    # a prefix scheme shares a head, a counter shares a tail: neither survives this
    assert len({p[:4] for p in passwords}) == len(passwords)
    assert len({p[-4:] for p in passwords}) == len(passwords)
    # channels are drawn too, not walked 1,2,3,...
    assert [g["channel"] for g in grants] != [(i % 10) + 1 for i in range(len(grants))]


def test_the_allocator_rejects_a_null_or_reused_password(env, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, conn = env
    with write_tx(conn):
        first = ledger.allocate_store(conn, settings, "n1", "item", IRON, 10, now=1000.0)
        ledger.complete_transfer(
            conn, settings, "n1", first["transfer"], 10, [{"item": IRON, "amount": 10}], now=1001.0
        )
    fresh = "F" * ledger.PASSWORD_LENGTH
    draws = iter([settings.null_password, first["password"], fresh])
    monkeypatch.setattr(ledger, "_random_password", lambda *a, **k: next(draws))

    with write_tx(conn):
        second = ledger.allocate_store(conn, settings, "n1", "item", "minecraft:dirt", 10, now=1002.0)
    assert second["password"] == fresh, "the null address and the taken password were both skipped"


def test_take_picks_the_bin_holding_the_most(env) -> None:
    settings, conn = env
    with write_tx(conn):
        full = ledger.allocate_store(conn, settings, "producer", "item", IRON, 576, now=1000.0)
        ledger.complete_transfer(conn, settings, "producer", full["transfer"], 576, [{"item": IRON, "amount": 576}], now=1001.0)
        small = ledger.allocate_store(conn, settings, "producer", "item", IRON, 100, now=1002.0)
        ledger.complete_transfer(conn, settings, "producer", small["transfer"], 100, [{"item": IRON, "amount": 100}], now=1003.0)
        assert small["password"] != full["password"]

        picked = ledger.allocate_take(conn, settings, "consumer", "item", IRON, 50, now=1004.0)
    assert picked is not None
    assert picked["password"] == full["password"]
    assert picked["qty"] == 50


def test_an_item_that_never_fills_a_bin_gets_a_cap(env) -> None:
    settings, conn = env
    swords = "minecraft:iron_sword"
    with write_tx(conn):
        first = ledger.allocate_store(conn, settings, "producer", "item", swords, 64, now=1000.0)
        ledger.complete_transfer(
            conn, settings, "producer", first["transfer"], 9, [{"item": swords, "amount": 9}], blocked=True, now=1001.0
        )
        second = ledger.allocate_store(conn, settings, "producer", "item", swords, 64, now=1002.0)
    assert second["password"] != first["password"]
