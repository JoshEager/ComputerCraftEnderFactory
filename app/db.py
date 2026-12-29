"""SQLite storage.

One connection per request, WAL mode, and every mutation wrapped in BEGIN IMMEDIATE so
that read-modify-write sequences (find a bin with room, reserve it) are serialised even
when FastAPI runs the endpoints on several threads.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row per ComputerCraft computer that has said hello.
CREATE TABLE IF NOT EXISTS nodes (
    id         TEXT PRIMARY KEY,
    label      TEXT,
    ports      TEXT NOT NULL DEFAULT '[]',   -- JSON [{name, kind}, ...]
    created_at REAL NOT NULL,
    last_seen  REAL NOT NULL
);

-- One row per (channel, password) mailbox that the allocator has handed out. The
-- address lives on the transmitter block, so a bin outlives any node or restart;
-- a retired address is never reused.
CREATE TABLE IF NOT EXISTS bins (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    kind              TEXT NOT NULL CHECK (kind IN ('item', 'fluid')),
    channel           INTEGER NOT NULL CHECK (channel BETWEEN 1 AND 10),
    password          TEXT NOT NULL,
    state             TEXT NOT NULL DEFAULT 'active'
                      CHECK (state IN ('active', 'quarantined', 'retired')),
    audit_requested   INTEGER NOT NULL DEFAULT 0,
    audit_claimed_at  REAL,
    created_at        REAL NOT NULL,
    updated_at        REAL NOT NULL,
    UNIQUE (channel, password)
);

-- The ledger proper: how much of each item the server believes a bin holds.
-- cap is the learned ceiling for that item in that bin (NULL = the default capacity).
CREATE TABLE IF NOT EXISTS bin_items (
    bin_id INTEGER NOT NULL REFERENCES bins(id) ON DELETE CASCADE,
    item   TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 0 CHECK (amount >= 0),
    cap    INTEGER,
    PRIMARY KEY (bin_id, item)
);

-- A reservation. Granted -> (node moves items) -> done. If done never arrives the row
-- expires and the bin gets audited.
CREATE TABLE IF NOT EXISTS transfers (
    id         TEXT PRIMARY KEY,
    bin_id     INTEGER NOT NULL REFERENCES bins(id) ON DELETE CASCADE,
    node_id    TEXT NOT NULL,
    op         TEXT NOT NULL CHECK (op IN ('take', 'store')),
    kind       TEXT NOT NULL CHECK (kind IN ('item', 'fluid')),
    item       TEXT NOT NULL,
    granted    INTEGER NOT NULL CHECK (granted > 0),
    moved      INTEGER,
    status     TEXT NOT NULL DEFAULT 'reserved'
               CHECK (status IN ('reserved', 'done', 'expired')),
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS transfers_bin_status ON transfers (bin_id, status);
CREATE INDEX IF NOT EXISTS transfers_node_status ON transfers (node_id, status);

-- Corrections and open questions. expected/actual are JSON {item: amount}.
CREATE TABLE IF NOT EXISTS audits (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       REAL NOT NULL,
    bin_id   INTEGER NOT NULL REFERENCES bins(id) ON DELETE CASCADE,
    node_id  TEXT,
    reason   TEXT NOT NULL,
    expected TEXT,
    actual   TEXT
);
"""


def connect(path: Path) -> sqlite3.Connection:
    """Open a connection. Caller closes it (the server's `get_conn` dependency does)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False: FastAPI runs the get_conn dependency, the endpoint and
    # the dependency's finalizer as three separate threadpool jobs, so sqlite3's
    # default thread affinity rejects the connection on use. Each request owns its
    # connection and only one thread touches it at a time, so this is safe.
    conn = sqlite3.connect(
        str(path), timeout=10.0, isolation_level=None, check_same_thread=False
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(path: Path) -> None:
    """Create the schema if it is missing."""
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        # Addresses are random now; the sequential allocator's counter row is dead weight.
        conn.execute("DELETE FROM meta WHERE key = 'bin_seq'")
        conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')")
    finally:
        conn.close()


@contextmanager
def write_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A serialised write transaction: takes the write lock up front."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


@contextmanager
def read_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN")
    try:
        yield conn
    finally:
        conn.execute("COMMIT")
