# ComputerCraftEnderFactory

A bookkeeping server and a ComputerCraft program for moving items between Create
ender transmitters without losing track of what is where.

A Create ender transmitter is a mailbox with a name: a channel (1 to 10) and a
password (up to 16 characters). Two transmitters that agree on both see the same
9-slot buffer, wherever they are in the world. That is enough to move items, but
nothing in the game decides *which* mailbox is which, or stops two machines from
using the same one.

So this project splits the job in two:

- **One Python server** (FastAPI + SQLite) owns the ledger. It allocates addresses,
  records how much of each item every mailbox holds, and hands out short-lived
  reservations. It never touches the game.
- **Any number of nodes** (a ComputerCraft computer plus one or more transmitters)
  are dumb executors. A node asks the server for permission to move something,
  dials the mailbox it is given, moves what it can, and reports what actually moved.

The Lua library (`lua/factory.lua`) is served by the server, so computers fetch it
at boot and always speak the current protocol.

## Quick start

On the machine that runs the Minecraft server (or any machine the computers can
reach):

```sh
uv sync
cp .env.example .env
# edit .env: set FACTORY_API_KEY to a long random string, and FACTORY_PUBLIC_URL to the
# address the computers will dial (it is baked into the factory.lua they fetch)
uv run python -m app            # serves on 127.0.0.1:8000 by default
```

The API key is the only secret. Every `/api/` request and the download of `factory.lua`
carries it as `X-API-Key`; only `GET /health` and FastAPI's own docs pages do not.

On each ComputerCraft computer, with an ender transmitter and a chest attached to it:

```sh
# in the computer: fetch /lua/bootstrap.lua as /startup.lua (docs/nodes.md has the
# one-liner) and set CONFIG.token and CONFIG.url there; then fetch /lua/farm_node.lua
# as /node.lua the same way and set just its id, item and storage side, since the
# factory.lua bootstrap fetches already carries the server's url and key
```

`bootstrap.lua` fetches the library, runs the node program, and restarts it if it
crashes. `farm_node.lua` is an example producer: it watches its chest and pushes
whatever appears into the factory.

Then, from the server directory:

```sh
uv run python -m app.cli nodes      # who has checked in
uv run python -m app.cli bins       # every mailbox and what the ledger thinks it holds
uv run python -m app.cli stock minecraft:iron_ingot
uv run python -m app.cli audits     # corrections, including after a node died mid-move
```

## Web UI

The same views in a browser. One command runs the API and the UI together:

```sh
uv run python -m app.ui     # API on 127.0.0.1:8000, UI on 127.0.0.1:8001
```

Open the UI and paste the server's `FACTORY_API_KEY`; the UI has no password of its
own. The key is checked against the server, kept in a signed, httpOnly session cookie
and sent as `X-API-Key` on each page's requests. Pages are a stock lookup plus the
bins, nodes, transfers and audits lists, and the lists refresh themselves every five
seconds without reloading. Every page is a GET: the UI cannot change the ledger.

The launcher starts the API in a background thread and the UI in the foreground; Ctrl-C
stops both. If a factory server already answers `/health` on
`FACTORY_HOST:FACTORY_PORT` it is left alone and used, and `FACTORY_UI_BACKEND_URL`
points the UI at a server on another machine. `FACTORY_UI_HOST`, `FACTORY_UI_PORT` and
`FACTORY_UI_SECRET` are described in `.env.example`.

## What is where

| Path | What it is |
| --- | --- |
| `lua/factory.lua` | The node library. Served at `GET /lua/factory.lua`; do not edit on the computer. |
| `lua/bootstrap.lua` | The per-computer startup file: fetches the library, runs the node program. Served at `GET /lua/bootstrap.lua`. |
| `lua/farm_node.lua` | Example producer node. Served at `GET /lua/farm_node.lua`. |
| `app/server.py` | HTTP routes, auth, request and response shapes. |
| `app/ledger.py` | The ledger: allocation, reservations, settling, audits. |
| `app/db.py` | SQLite schema and connection setup. |
| `app/config.py` | `.env` handling and settings. |
| `app/cli.py` | Admin CLI that reads the database directly. |
| `app/ui/` | Flask admin UI (`python -m app.ui`), its templates and static files. |
| `.env.example` | Every setting, with the two required ones and their defaults. |
| `scripts/factory.service` | A systemd unit to adapt for running the server as a service. |
| `tests/` | pytest suite, including `tests/test_lua.py`, which runs the Lua library against the real server. |
| `docs/architecture.md` | How the ledger, reservations, the null address and audits fit together. |
| `docs/protocol.md` | HTTP API and Lua library reference. |
| `docs/nodes.md` | Setting up a computer: bootstrap, node program, examples, troubleshooting. |
| `docs/operations.md` | Deploying, backups, what to do when something is off. |

## Tests

```sh
uv run pytest
```

The suite covers the ledger with an injected clock, the HTTP layer, and the Lua
library. The Lua tests use `lupa` (a Lua 5.4 runtime in Python) and a fake
ComputerCraft peripheral model in `tests/lua/fakecc.lua`, so `factory.lua` is
executed against the real FastAPI app with no Minecraft and no network.

## Design in one paragraph

`(channel, password)` is a mailbox, not a connection; nothing is paired and nothing
ticks. The server allocates one random address per bin (14 characters from a 55-letter
CSPRNG alphabet, so about 81 bits) and never reuses it, so a stolen address is worth
that one bin and nothing else. A bin holds one item type and a count. Taking reserves
from the fullest bin that has the item; storing reserves room in the fullest bin that
already holds it, or in an empty one, or in a freshly allocated bin. Nodes report
`moved` plus a snapshot of the bin taken while still dialled to it, and the snapshot
replaces the ledger's numbers whenever no other reservation is open on that bin.
Reservations expire after 30 seconds; an expired reservation flags the bin for an
audit, and the next node that talks to the server and has a port of the right kind is
asked to read the bin for real. Every idle transmitter sits on a designated null
address that is never allocated, so a hopper pushing into an idle transmitter cannot
accidentally feed a live bin.
