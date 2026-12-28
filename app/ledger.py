"""The ledger.

Vocabulary
----------
bin      a (channel, password) mailbox in the mod's saved data, that the allocator has
         handed out to hold items or fluid. It outlives every node, so addresses are
         never reused (a retired address stays retired forever).
node     a ComputerCraft computer with one or more transmitters (ports).
transfer a reservation: "node N may move up to X of item I between bin B and itself".
         The server reserves on grant and settles on /api/done.
snapshot what the node saw in a bin's 9 slots (or 1000 mB tank) after it was done
         moving. When no other transfer is open on that bin, the snapshot is taken as
         the truth: the ledger is corrected rather than trusted.

Every function takes an explicit `now` so tests can move time.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

from .config import CHANNEL_COUNT, MAX_PASSWORD_LENGTH, Settings

ITEM = "item"
FLUID = "fluid"
TAKE = "take"
STORE = "store"

#: Alphabet for allocated passwords: letters and digits minus the shapes that read the
#: same off a Minecraft sign (0/O/o, 1/l/I/L). 55 characters. Anything a player sees is
#: still meant to be reproducible by an admin typing it into the transmitter GUI.
_PASSWORD_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789"

#: Allocated passwords are all this long, so the address alone says nothing about what is
#: in the bin or when it was made. 55^14 is about 2^80.9: unguessable, and uniform, which
#: is the point. A scheme with structure (a prefix, a counter, anything shared between
#: addresses) lets one stolen address be turned into the address of every other bin.
PASSWORD_LENGTH = 14
assert PASSWORD_LENGTH <= MAX_PASSWORD_LENGTH, "the mod caps a transmitter password at 16"

_MAX_ITEM_ID = 128


class LedgerError(Exception):
    """An error the HTTP layer should turn into a 4xx."""

    status_code = 400


class NotFound(LedgerError):
    status_code = 404


class Conflict(LedgerError):
    status_code = 409


def _now(now: float | None) -> float:
    return time.time() if now is None else now


# --------------------------------------------------------------------------- helpers


def _json_contents(contents: Mapping[str, int] | None) -> str:
    return json.dumps(dict(contents or {}), sort_keys=True)


def normalise_contents(contents: Any) -> dict[str, int]:
    """Validate a node's snapshot: [{ "item": id, "amount": n }, ...] -> {id: n}.

    An empty list is a legitimate snapshot: it says the bin is empty.
    """
    if contents is None:
        raise LedgerError("contents is required")
    if not isinstance(contents, Iterable) or isinstance(contents, (str, bytes, Mapping)):
        raise LedgerError("contents must be a list of {item, amount}")
    out: dict[str, int] = {}
    for entry in contents:
        if not isinstance(entry, Mapping):
            raise LedgerError("each contents entry must be an object {item, amount}")
        item = entry.get("item")
        amount = entry.get("amount", 0)
        if not isinstance(item, str) or not item or len(item) > _MAX_ITEM_ID:
            raise LedgerError(f"bad item id in contents: {item!r}")
        if isinstance(amount, bool) or not isinstance(amount, (int, float)):
            raise LedgerError(f"bad amount for {item}: {amount!r}")
        amount = int(amount)
        if amount < 0:
            raise LedgerError(f"negative amount for {item}: {amount}")
        if amount:
            out[item] = out.get(item, 0) + amount
    return out


def expire_reservations(conn: sqlite3.Connection, settings: Settings, now: float | None = None) -> list[str]:
    """Expire stale reservations and flag their bins for an audit.

    A node that dies mid-transfer leaves the ledger unsure; the audit is how it gets
    asked again. The expired transfer stays in the table so the history is intact.
    """
    now = _now(now)
    rows = conn.execute(
        "SELECT id, bin_id, node_id, item FROM transfers WHERE status = 'reserved' AND expires_at < ?",
        (now,),
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE transfers SET status = 'expired', updated_at = ? WHERE id = ?", (now, row["id"])
        )
        conn.execute(
            "UPDATE bins SET audit_requested = 1, updated_at = ? WHERE id = ?", (now, row["bin_id"])
        )
        _record_audit(
            conn,
            row["bin_id"],
            row["node_id"],
            "expired",
            expected=bin_contents(conn, row["bin_id"]),
            actual=None,
            now=now,
        )
    return [row["id"] for row in rows]


def _record_audit(
    conn: sqlite3.Connection,
    bin_id: int,
    node_id: str | None,
    reason: str,
    expected: Mapping[str, int] | None,
    actual: Mapping[str, int] | None,
    now: float,
) -> None:
    conn.execute(
        "INSERT INTO audits(ts, bin_id, node_id, reason, expected, actual) VALUES (?, ?, ?, ?, ?, ?)",
        (
            now,
            bin_id,
            node_id,
            reason,
            _json_contents(expected) if expected is not None else None,
            _json_contents(actual) if actual is not None else None,
        ),
    )


def bin_contents(conn: sqlite3.Connection, bin_id: int) -> dict[str, int]:
    rows = conn.execute(
        "SELECT item, amount FROM bin_items WHERE bin_id = ? AND amount > 0 ORDER BY item", (bin_id,)
    ).fetchall()
    return {row["item"]: row["amount"] for row in rows}


def _bin_row(conn: sqlite3.Connection, bin_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM bins WHERE id = ?", (bin_id,)).fetchone()
    if row is None:
        raise NotFound(f"no such bin: {bin_id}")
    return row


def reserved_take(conn: sqlite3.Connection, bin_id: int, item: str, now: float) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(granted), 0) AS n FROM transfers "
        "WHERE bin_id = ? AND item = ? AND op = 'take' AND status = 'reserved' AND expires_at >= ?",
        (bin_id, item, now),
    ).fetchone()
    return int(row["n"])


def reserved_store(conn: sqlite3.Connection, bin_id: int, now: float) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(granted), 0) AS n FROM transfers "
        "WHERE bin_id = ? AND op = 'store' AND status = 'reserved' AND expires_at >= ?",
        (bin_id, now),
    ).fetchone()
    return int(row["n"])


def open_reservations(conn: sqlite3.Connection, bin_id: int, now: float, exclude: str | None = None) -> int:
    if exclude is None:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM transfers WHERE bin_id = ? AND status = 'reserved' AND expires_at >= ?",
            (bin_id, now),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM transfers "
            "WHERE bin_id = ? AND status = 'reserved' AND expires_at >= ? AND id != ?",
            (bin_id, now, exclude),
        ).fetchone()
    return int(row["n"])


def _capacity(settings: Settings, kind: str) -> int:
    return settings.item_bin_capacity if kind == ITEM else settings.fluid_bin_capacity


# ------------------------------------------------------------------------------ nodes


def touch_node(
    conn: sqlite3.Connection,
    node_id: str,
    label: str | None = None,
    ports: list[dict[str, Any]] | None = None,
    now: float | None = None,
) -> None:
    """Register a node if it is new, and update last_seen (and label/ports when given)."""
    now = _now(now)
    existing = conn.execute("SELECT id FROM nodes WHERE id = ?", (node_id,)).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO nodes(id, label, ports, created_at, last_seen) VALUES (?, ?, ?, ?, ?)",
            (node_id, label, json.dumps(ports or []), now, now),
        )
        return
    conn.execute("UPDATE nodes SET last_seen = ? WHERE id = ?", (now, node_id))
    if label is not None:
        conn.execute("UPDATE nodes SET label = ? WHERE id = ?", (label, node_id))
    if ports is not None:
        conn.execute("UPDATE nodes SET ports = ? WHERE id = ?", (json.dumps(ports), node_id))


def claim_audits(
    conn: sqlite3.Connection,
    settings: Settings,
    kinds: Iterable[str],
    now: float | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Hand out bins that need auditing, to a node that has a port of the right kind.

    The audit is claimed (not re-issued) until `audit_reclaim_after` passes, so a node
    that dies with an audit still in hand cannot swallow it forever.
    """
    now = _now(now)
    usable = [k for k in dict.fromkeys(kinds) if k in (ITEM, FLUID)]
    if not usable or limit <= 0:
        return []
    marks = ",".join("?" for _ in usable)
    rows = conn.execute(
        f"""
        SELECT id, kind, channel, password FROM bins
        WHERE audit_requested = 1
          AND state != 'retired'
          AND kind IN ({marks})
          AND (audit_claimed_at IS NULL OR audit_claimed_at < ?)
        ORDER BY id
        LIMIT ?
        """,
        (*usable, now - settings.audit_reclaim_after, limit),
    ).fetchall()
    out = []
    for row in rows:
        conn.execute("UPDATE bins SET audit_claimed_at = ? WHERE id = ?", (now, row["id"]))
        out.append({"kind": row["kind"], "channel": row["channel"], "password": row["password"]})
    return out


# ------------------------------------------------------------------------- allocation


def _random_password(length: int = PASSWORD_LENGTH) -> str:
    """A fresh password from the OS CSPRNG, uniform over the alphabet."""
    return "".join(secrets.choice(_PASSWORD_ALPHABET) for _ in range(length))


def _next_address(
    conn: sqlite3.Connection, settings: Settings, kind: str, now: float
) -> tuple[int, int, str]:
    """Allocate a fresh (channel, password). Never reuses a password.

    Both halves are random: the channel uniformly from 1..10 and the password from
    `_PASSWORD_ALPHABET` at length `PASSWORD_LENGTH`. Nothing is derived from the bin's
    id, its kind, or the order bins were made, so two addresses have nothing in common
    and a player who learns one learns nothing about any other. Item and fluid bins share
    the space on purpose: the address does not say what a bin holds either.

    Collisions and the null address are rejected by a check, not left to probability.
    """
    for _ in range(100):
        channel = secrets.randbelow(CHANNEL_COUNT) + 1
        password = _random_password()
        if password == settings.null_password:
            continue
        clash = conn.execute("SELECT 1 FROM bins WHERE password = ?", (password,)).fetchone()
        if clash is None:
            break
    else:  # pragma: no cover - 100 draws at 80 bits will not collide
        raise LedgerError("could not allocate a unique address")

    cur = conn.execute(
        "INSERT INTO bins(kind, channel, password, state, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
        (kind, channel, password, now, now),
    )
    return int(cur.lastrowid), channel, password


def _new_transfer(
    conn: sqlite3.Connection,
    settings: Settings,
    bin_id: int,
    node_id: str,
    op: str,
    kind: str,
    item: str,
    qty: int,
    now: float,
) -> str:
    transfer_id = secrets.token_hex(4)
    conn.execute(
        "INSERT INTO transfers(id, bin_id, node_id, op, kind, item, granted, status, created_at, updated_at, expires_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, 'reserved', ?, ?, ?)",
        (transfer_id, bin_id, node_id, op, kind, item, qty, now, now, now + settings.reservation_ttl),
    )
    return transfer_id


def _grant(transfer_id: str, bin_row: sqlite3.Row | Mapping[str, Any], kind: str, item: str, qty: int) -> dict[str, Any]:
    return {
        "transfer": transfer_id,
        "kind": kind,
        "item": item,
        "qty": qty,
        "channel": bin_row["channel"],
        "password": bin_row["password"],
    }


def allocate_take(
    conn: sqlite3.Connection,
    settings: Settings,
    node_id: str,
    kind: str,
    item: str,
    count: int,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Reserve up to `count` of `item` from the fullest bin that has it, or None."""
    now = _now(now)
    expire_reservations(conn, settings, now)

    rows = conn.execute(
        """
        SELECT b.id, b.channel, b.password, COALESCE(bi.amount, 0) AS amount
        FROM bins b
        JOIN bin_items bi ON bi.bin_id = b.id AND bi.item = ?
        WHERE b.kind = ? AND b.state = 'active' AND bi.amount > 0
        ORDER BY b.id
        """,
        (item, kind),
    ).fetchall()

    best: tuple[sqlite3.Row, int] | None = None
    for row in rows:
        available = row["amount"] - reserved_take(conn, row["id"], item, now)
        if available <= 0:
            continue
        if best is None or available > best[1]:
            best = (row, available)

    if best is None:
        return None

    row, available = best
    qty = min(count, available)
    transfer_id = _new_transfer(conn, settings, row["id"], node_id, TAKE, kind, item, qty, now)
    return _grant(transfer_id, row, kind, item, qty)


def allocate_store(
    conn: sqlite3.Connection,
    settings: Settings,
    node_id: str,
    kind: str,
    item: str,
    count: int,
    now: float | None = None,
) -> dict[str, Any]:
    """Reserve room for up to `count` of `item`. Creates a bin when nothing has room."""
    now = _now(now)
    expire_reservations(conn, settings, now)
    capacity = _capacity(settings, kind)

    rows = conn.execute(
        """
        SELECT b.id, b.channel, b.password,
               COALESCE((SELECT SUM(amount) FROM bin_items WHERE bin_id = b.id), 0) AS total,
               COALESCE((SELECT amount FROM bin_items WHERE bin_id = b.id AND item = ?), 0) AS mine,
               (SELECT cap FROM bin_items WHERE bin_id = b.id AND item = ?) AS cap
        FROM bins b
        WHERE b.kind = ? AND b.state = 'active'
        ORDER BY b.id
        """,
        (item, item, kind),
    ).fetchall()

    with_room: list[tuple[sqlite3.Row, int]] = []
    for row in rows:
        reserved = reserved_store(conn, row["id"], now)
        cap = row["cap"] if row["cap"] is not None else capacity
        room_total = capacity - row["total"] - reserved
        room_item = cap - row["mine"]
        room = min(room_total, room_item)
        if room <= 0:
            continue
        if row["mine"] > 0:
            with_room.append((row, room))  # top up a bin that already holds this item
        elif row["total"] == 0:
            with_room.append((row, room))  # an empty bin is fine too
        # a bin holding a different item is left alone: mixing makes audits harder to read

    chosen: tuple[sqlite3.Row | None, int]
    if with_room:
        # fullest first, so small amounts get packed together instead of scattered
        with_room.sort(key=lambda pair: (-pair[0]["mine"], pair[0]["id"]))
        chosen = with_room[0]
    else:
        bin_id, channel, password = _next_address(conn, settings, kind, now)
        row = conn.execute("SELECT id, channel, password FROM bins WHERE id = ?", (bin_id,)).fetchone()
        chosen = (row, capacity)

    bin_row, room = chosen
    assert bin_row is not None
    qty = min(count, room)
    transfer_id = _new_transfer(conn, settings, bin_row["id"], node_id, STORE, kind, item, qty, now)
    return _grant(transfer_id, bin_row, kind, item, qty)


# --------------------------------------------------------------------------- settle


def _apply_delta(conn: sqlite3.Connection, bin_id: int, item: str, delta: int, now: float) -> None:
    current = conn.execute(
        "SELECT amount FROM bin_items WHERE bin_id = ? AND item = ?", (bin_id, item)
    ).fetchone()
    amount = max(0, (current["amount"] if current else 0) + delta)
    conn.execute(
        "INSERT INTO bin_items(bin_id, item, amount) VALUES (?, ?, ?) "
        "ON CONFLICT(bin_id, item) DO UPDATE SET amount = excluded.amount",
        (bin_id, item, amount),
    )
    conn.execute("UPDATE bins SET updated_at = ? WHERE id = ?", (now, bin_id))


def apply_snapshot(
    conn: sqlite3.Connection,
    settings: Settings,
    bin_row: sqlite3.Row,
    snapshot: Mapping[str, int],
    node_id: str | None,
    reason: str,
    now: float,
) -> None:
    """Take a node's view of a bin as the truth, recording any correction."""
    bin_id = bin_row["id"]
    current = bin_contents(conn, bin_id)
    if dict(snapshot) != current:
        _record_audit(conn, bin_id, node_id, reason, expected=current, actual=snapshot, now=now)

    for item, amount in snapshot.items():
        conn.execute(
            "INSERT INTO bin_items(bin_id, item, amount) VALUES (?, ?, ?) "
            "ON CONFLICT(bin_id, item) DO UPDATE SET amount = excluded.amount",
            (bin_id, item, amount),
        )
    for item in current:
        if item not in snapshot:
            # keep the row so a learned cap survives; just zero the amount
            conn.execute(
                "UPDATE bin_items SET amount = 0 WHERE bin_id = ? AND item = ?", (bin_id, item)
            )

    if bin_row["kind"] == FLUID and len(snapshot) > 1:
        # physically impossible for a 1000 mB tank; stop allocating until a human looks
        conn.execute(
            "UPDATE bins SET state = 'quarantined', updated_at = ? WHERE id = ?", (now, bin_id)
        )
        _record_audit(conn, bin_id, node_id, "fluid-mix", expected=current, actual=snapshot, now=now)
    conn.execute("UPDATE bins SET updated_at = ? WHERE id = ?", (now, bin_id))


def complete_transfer(
    conn: sqlite3.Connection,
    settings: Settings,
    node_id: str,
    transfer_id: str,
    moved: int,
    contents: Any | None = None,
    blocked: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Settle a reservation with what the node actually did.

    `contents` is the node's snapshot of the bin taken while still dialled to it. If no
    other transfer is open on that bin the snapshot replaces the ledger rather than
    adjusting it. `blocked` means "I had more to move and the bin would not take it",
    which is how the ledger learns the real ceiling for an item that is not 64-stackable.
    """
    now = _now(now)
    if isinstance(moved, bool) or not isinstance(moved, int):
        raise LedgerError("moved must be an integer")
    if moved < 0:
        raise LedgerError("moved must be >= 0")

    expire_reservations(conn, settings, now)

    row = conn.execute("SELECT * FROM transfers WHERE id = ?", (transfer_id,)).fetchone()
    if row is None:
        raise NotFound(f"unknown transfer: {transfer_id}")
    if row["node_id"] != node_id:
        raise Conflict("that transfer belongs to another node")
    if row["status"] != "reserved":
        raise Conflict(f"transfer {transfer_id} is already {row['status']}")
    if moved > row["granted"]:
        raise LedgerError(f"moved ({moved}) exceeds the {row['granted']} that was granted")

    bin_row = _bin_row(conn, row["bin_id"])
    snapshot = normalise_contents(contents) if contents is not None else None
    others_open = open_reservations(conn, bin_row["id"], now, exclude=transfer_id)

    if snapshot is not None and others_open == 0:
        apply_snapshot(conn, settings, bin_row, snapshot, node_id, "snapshot", now)
    else:
        delta = moved if row["op"] == STORE else -moved
        _apply_delta(conn, bin_row["id"], row["item"], delta, now)

    conn.execute(
        "UPDATE transfers SET status = 'done', moved = ?, updated_at = ? WHERE id = ?",
        (moved, now, transfer_id),
    )

    if row["op"] == STORE and blocked:
        _learn_cap(conn, bin_row["id"], row["item"])

    return {
        "ok": True,
        "transfer": transfer_id,
        "moved": moved,
        "bin": {"kind": bin_row["kind"], "channel": bin_row["channel"], "password": bin_row["password"]},
    }


def _learn_cap(conn: sqlite3.Connection, bin_id: int, item: str) -> None:
    """The node hit a wall: remember how much of this item the bin held at that moment."""
    row = conn.execute(
        "SELECT amount, cap FROM bin_items WHERE bin_id = ? AND item = ?", (bin_id, item)
    ).fetchone()
    if row is None or row["amount"] <= 0:
        return
    cap = max(row["cap"] or 0, row["amount"])
    conn.execute(
        "UPDATE bin_items SET cap = ? WHERE bin_id = ? AND item = ?", (cap, bin_id, item)
    )


# ----------------------------------------------------------------------------- audit


def record_audit(
    conn: sqlite3.Connection,
    settings: Settings,
    node_id: str,
    kind: str,
    channel: int,
    password: str,
    contents: Any,
    now: float | None = None,
) -> dict[str, Any]:
    """Apply an audit a node was asked for (or volunteered)."""
    now = _now(now)
    expire_reservations(conn, settings, now)
    row = conn.execute(
        "SELECT * FROM bins WHERE channel = ? AND password = ?", (channel, password)
    ).fetchone()
    if row is None:
        raise NotFound(f"no bin at channel {channel} password {password!r}")
    if row["kind"] != kind:
        raise LedgerError(f"bin at channel {channel} is a {row['kind']} bin, not {kind}")
    snapshot = normalise_contents(contents)

    open_ = open_reservations(conn, row["id"], now)
    if open_ == 0 and row["state"] != "retired":
        apply_snapshot(conn, settings, row, snapshot, node_id, "audit", now)
    else:
        _record_audit(conn, row["id"], node_id, "audit-unsettled", expected=bin_contents(conn, row["id"]), actual=snapshot, now=now)

    conn.execute(
        "UPDATE bins SET audit_requested = 0, audit_claimed_at = NULL, updated_at = ? WHERE id = ?",
        (now, row["id"]),
    )
    return {"ok": True, "bin": {"kind": row["kind"], "channel": row["channel"], "password": row["password"]}}


# ----------------------------------------------------------------------------- reads


def stock(conn: sqlite3.Connection, kind: str, item: str, now: float | None = None) -> dict[str, int]:
    """How much of an item the factory can currently hand out."""
    now = _now(now)
    rows = conn.execute(
        """
        SELECT bi.bin_id, bi.amount FROM bin_items bi
        JOIN bins b ON b.id = bi.bin_id
        WHERE b.kind = ? AND b.state = 'active' AND bi.item = ? AND bi.amount > 0
        """,
        (kind, item),
    ).fetchall()
    available = 0
    for row in rows:
        available += row["amount"] - reserved_take(conn, row["bin_id"], item, now)
    return {
        "available": max(0, available),
        "stored": sum(row["amount"] for row in rows),
    }


def bin_cap(conn: sqlite3.Connection, bin_id: int) -> int | None:
    """Learned capacity of a bin: the ceiling of the caps recorded for its items, or
    None if the bin has never had to be capped (it holds its default capacity)."""
    row = conn.execute("SELECT MAX(cap) AS cap FROM bin_items WHERE bin_id = ?", (bin_id,)).fetchone()
    return row["cap"]


def list_bins(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM bins ORDER BY id").fetchall()
    out = []
    for row in rows:
        out.append(
            {
                "id": row["id"],
                "kind": row["kind"],
                "channel": row["channel"],
                "password": row["password"],
                "state": row["state"],
                "audit_requested": bool(row["audit_requested"]),
                "contents": bin_contents(conn, row["id"]),
                "cap": bin_cap(conn, row["id"]),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
        )
    return out


def list_nodes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM nodes ORDER BY id").fetchall()
    return [
        {
            "id": row["id"],
            "label": row["label"],
            "ports": json.loads(row["ports"]),
            "created_at": row["created_at"],
            "last_seen": row["last_seen"],
        }
        for row in rows
    ]


def list_transfers(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM transfers ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [dict(row) for row in rows]


def list_audits(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM audits ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def set_bin_state(conn: sqlite3.Connection, bin_id: int, state: str) -> None:
    if state not in ("active", "quarantined", "retired"):
        raise LedgerError(f"unknown bin state: {state}")
    _bin_row(conn, bin_id)
    conn.execute(
        "UPDATE bins SET state = ?, audit_requested = CASE WHEN ? = 'retired' THEN 0 ELSE audit_requested END,"
        " updated_at = ? WHERE id = ?",
        (state, state, time.time(), bin_id),
    )
