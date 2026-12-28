"""Admin CLI for the ledger.

    uv run python -m app.cli bins
    uv run python -m app.cli nodes
    uv run python -m app.cli transfers [--limit 20]
    uv run python -m app.cli audits [--limit 20]
    uv run python -m app.cli stock minecraft:iron_ingot
    uv run python -m app.cli retire 7        # stop allocating bin 7, keep the history
    uv run python -m app.cli activate 7      # undo retire / quarantine

Reads FACTORY_DB_PATH (and .env) the same way the server does, including its checks:
FACTORY_API_KEY and FACTORY_PUBLIC_URL have to be present and valid in .env or the
environment, because Settings.from_env validates the whole configuration. No HTTP
request is made and the key is never used; this talks to the database directly.
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import ledger
from .config import ConfigError, Settings
from .db import connect, init_db, write_tx


def _ago(ts: float) -> str:
    delta = time.time() - ts
    if delta < 90:
        return f"{delta:.0f}s ago"
    if delta < 5400:
        return f"{delta / 60:.0f}m ago"
    if delta < 172800:
        return f"{delta / 3600:.0f}h ago"
    return f"{delta / 86400:.0f}d ago"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers)).rstrip()]
    lines.append("  ".join("-" * w for w in widths))
    for row in rows:
        lines.append("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    return "\n".join(lines)


def cmd_bins(args: argparse.Namespace, conn) -> int:
    rows = []
    for b in ledger.list_bins(conn):
        contents = ", ".join(f"{item} x{n}" for item, n in b["contents"].items()) or "(empty)"
        rows.append(
            [
                str(b["id"]),
                b["kind"],
                str(b["channel"]),
                b["password"],
                b["state"] + (" *audit" if b["audit_requested"] else ""),
                contents,
                _ago(b["updated_at"]),
            ]
        )
    print(_table(["id", "kind", "ch", "password", "state", "contents", "touched"], rows))
    return 0


def cmd_nodes(args: argparse.Namespace, conn) -> int:
    rows = []
    for n in ledger.list_nodes(conn):
        ports = ", ".join(f"{p.get('name')}:{p.get('kind')}" for p in n["ports"]) or "-"
        rows.append([n["id"], n["label"] or "-", ports, _ago(n["last_seen"])])
    print(_table(["node", "label", "ports", "last seen"], rows))
    return 0


def cmd_transfers(args: argparse.Namespace, conn) -> int:
    rows = []
    for t in ledger.list_transfers(conn, args.limit):
        rows.append(
            [
                t["id"],
                t["op"],
                t["node_id"],
                f"bin {t['bin_id']}",
                t["item"],
                str(t["granted"]),
                "-" if t["moved"] is None else str(t["moved"]),
                t["status"],
                _ago(t["created_at"]),
            ]
        )
    print(_table(["id", "op", "node", "bin", "item", "granted", "moved", "status", "when"], rows))
    return 0


def cmd_audits(args: argparse.Namespace, conn) -> int:
    rows = []
    for a in ledger.list_audits(conn, args.limit):
        rows.append(
            [
                str(a["id"]),
                _ago(a["ts"]),
                f"bin {a['bin_id']}",
                a["node_id"] or "-",
                a["reason"],
                a["expected"] or "-",
                a["actual"] or "-",
            ]
        )
    print(_table(["id", "when", "bin", "node", "reason", "expected", "actual"], rows))
    return 0


def cmd_stock(args: argparse.Namespace, conn) -> int:
    result = ledger.stock(conn, args.kind, args.item)
    print(json.dumps({"item": args.item, "kind": args.kind, **result}, indent=2))
    return 0


def cmd_state(args: argparse.Namespace, conn) -> int:
    with write_tx(conn):
        ledger.set_bin_state(conn, args.bin, args.state)
    print(f"bin {args.bin} -> {args.state}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app.cli", description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("bins", help="list bins and what the ledger thinks they hold").set_defaults(func=cmd_bins)
    sub.add_parser("nodes", help="list nodes that have said hello").set_defaults(func=cmd_nodes)

    for name, func, help_text in (
        ("transfers", cmd_transfers, "recent transfers"),
        ("audits", cmd_audits, "recent audits and corrections"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--limit", type=int, default=20)
        p.set_defaults(func=func)

    p = sub.add_parser("stock", help="how much of an item the factory can hand out")
    p.add_argument("item")
    p.add_argument("--kind", choices=["item", "fluid"], default="item")
    p.set_defaults(func=cmd_stock)

    for name, state in (("retire", "retired"), ("activate", "active"), ("quarantine", "quarantined")):
        p = sub.add_parser(name, help=f"mark a bin {state}")
        p.add_argument("bin", type=int)
        p.set_defaults(func=cmd_state, state=state)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    init_db(settings.database_path)
    conn = connect(settings.database_path)
    try:
        return args.func(args, conn)
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
