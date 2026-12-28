# Running it

## First run

```sh
uv sync
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # paste into .env
uv run python -m app
```

`uv run python -m app` reads `.env`, refuses to start if `FACTORY_API_KEY` is missing
or shorter than 16 characters, or if `FACTORY_PUBLIC_URL` is missing, creates the schema
if needed and serves on `127.0.0.1:8000`. `FACTORY_HOST` and `FACTORY_PORT` change that. Run
`uv run python -m app.cli <command>` for the admin views described below.

Test with:

```sh
curl -s http://127.0.0.1:8000/health
curl -s -H "X-API-Key: $FACTORY_API_KEY" http://127.0.0.1:8000/api/bins
```

(The second one needs `FACTORY_API_KEY` in your shell; the server reads `.env`, but a
plain shell does not.)

By default it listens on loopback only. That is deliberate: the key is a single shared
secret and it travels in a plain header. To reach it from the Minecraft server, either
run it on that machine and let the ComputerCraft computers reach it over the LAN (bind
`0.0.0.0` and firewall the port to your LAN), or put it behind a reverse proxy that
terminates TLS. Do not expose it to the internet as plain HTTP.

`scripts/factory.service` is a systemd unit you can adapt: it runs `uv run python -m
app` from the repo directory, reads `.env` from there, and restarts on failure.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `FACTORY_API_KEY` | none, required | Shared secret. `X-API-Key` on every `/api/` request and on the library download. Also baked into the copy of `factory.lua` the server serves, next to `FACTORY_PUBLIC_URL`, as the `SERVER_DEFAULTS` line; see below. |
| `FACTORY_PUBLIC_URL` | none, required | The address nodes dial, e.g. `http://192.168.1.50:8000`, no trailing slash. Must be `http://` or `https://` and has to be reachable from the Minecraft server, so not `127.0.0.1` unless the computers run there. Not the same thing as `FACTORY_HOST`, which is only where this process listens. Baked into the served library. |
| `FACTORY_DB_PATH` | `<repo>/data/factory.sqlite3` | SQLite file. Created on first run, directories included. |
| `FACTORY_LUA_DIR` | `<repo>/lua` | Where `GET /lua/{name}` reads from. Every `.lua` file directly in this directory is downloadable, so a new node program can be added by dropping the file there. Names must be letters, digits, `_` and `-` ending in `.lua`; subdirectories are not served. |
| `FACTORY_NULL_CHANNEL` | `1` | Channel of the null address. |
| `FACTORY_NULL_PASSWORD` | `null` | Password of the null address. At most 16 characters; a longer value stops the server at startup (an empty value is read as unset and falls back to `null`). The allocator will not hand this password out. |
| `FACTORY_RESERVATION_TTL` | `30` | Seconds a reservation is valid. |
| `FACTORY_ITEM_BIN_CAPACITY` | `576` | Assumed item capacity of a fresh bin, before the node has taught it otherwise (9 slots x 64). |
| `FACTORY_FLUID_BIN_CAPACITY` | `1000` | Assumed fluid capacity, in mB. |
| `FACTORY_AUDIT_RECLAIM_AFTER` | `300` | Seconds before an audit handed to a silent node is offered again. |
| `FACTORY_HOST`, `FACTORY_PORT` | `127.0.0.1`, `8000` | Where `python -m app` listens. |

Change `FACTORY_NULL_PASSWORD` only if the address is already in use in your world;
after changing it, reboot the computers so they learn the new one from `hello`. Bins
already allocated keep working: their passwords are fixed rows in the database and the
allocator never reuses one, so nothing can collide with the new null address.

The one file that is not served byte for byte is `factory.lua`. As it goes out on
`GET /lua/factory.lua`, the line `local SERVER_DEFAULTS = nil` in the repo copy is
replaced with `local SERVER_DEFAULTS = { url = ..., token = ... }` carrying
`FACTORY_PUBLIC_URL` and `FACTORY_API_KEY`, and the node library falls back to those in
`factory.new`, so a node program on a computer passes neither. The repository copy keeps
`nil` and needs both passed in. If `factory.lua` in `FACTORY_LUA_DIR` has lost or
duplicated that line, the route answers `500` with an explanation rather than serving a
library that has no address; the computer keeps its cached copy. Change either variable,
restart the server and `reboot` the computers: the next boot's fetch writes the new
values into `/factory.lua` (and the key in each computer's `startup.lua` still has to be
edited by hand, since that is what authenticates the fetch).

## The admin CLI

The CLI opens the SQLite file directly and makes no HTTP requests, so it works while
the server is running (WAL mode lets readers in alongside the writer). It reads
`.env` through the same settings object as the server, though, so `FACTORY_API_KEY`
and `FACTORY_PUBLIC_URL` still have to be present and valid there; the values are not
used.

```sh
uv run python -m app.cli bins                  # every bin, its address, contents, state
uv run python -m app.cli nodes                 # who checked in, with ports and last seen
uv run python -m app.cli transfers --limit 50  # reservations: granted, moved, status
uv run python -m app.cli audits --limit 50     # corrections and expired reservations
uv run python -m app.cli stock minecraft:iron_ingot
uv run python -m app.cli stock minecraft:water --kind fluid
uv run python -m app.cli retire 7              # stop allocating and auditing bin 7
uv run python -m app.cli activate 7            # undo retire / quarantine
uv run python -m app.cli quarantine 7          # stop allocating until a human looks
```

Reading the audits list is the health check that matters. A row with reason
`expired` means a node died or lost the network holding a reservation; the bin is
flagged and an audit is on its way. A row with reason `snapshot` or `audit` whose
`expected` and `actual` differ means the ledger was wrong about a bin and has now been
told what is really in it. Lots of those on the same bin mean something outside the
system is touching that address, usually a player with a transmitter set by hand.
The other two reasons are `audit-unsettled`, a report that arrived while a reservation
was open on the bin (or against a retired bin) and was recorded but not applied, and
`fluid-mix`, a fluid bin found holding two fluids at once, which quarantines it.

## The web UI

`app/ui` is a small Flask front end over the same GET endpoints the CLI reads, for when
a browser is handier than a terminal. One command runs both halves:

```sh
uv run python -m app.ui          # API on 127.0.0.1:8000, UI on 127.0.0.1:8001
```

The launcher starts the FastAPI server in a background thread (unless `GET /health`
already answers on `FACTORY_HOST:FACTORY_PORT`, in which case it leaves the running
server alone) and then serves the UI in the foreground; Ctrl-C stops both. Point it at a
server somewhere else with `FACTORY_UI_BACKEND_URL`.

Open the UI and paste the server's `FACTORY_API_KEY`. The UI has no password of its own:
the key a visitor types is checked with a throwaway authenticated GET, kept in the
signed, httpOnly session cookie, and sent as `X-API-Key` on every page's requests. It
never appears in page source. Every view is a GET (stock lookup plus the bins, nodes,
transfers and audits lists) and the list pages re-fetch themselves every five seconds,
so the UI cannot change the ledger or the database. `FACTORY_UI_SECRET` sets the
cookie-signing key; unset, a random one is generated per process, which signs everyone
out when the UI restarts. `FACTORY_UI_HOST` and `FACTORY_UI_PORT` are where it listens
(loopback by default: it holds a session cookie, so expose it behind TLS or not at all).

## Backups

Everything the server knows is in the one SQLite file (`FACTORY_DB_PATH`, default
`data/factory.sqlite3`), plus `.env` for the key. `.gitignore` excludes both.

```sh
sqlite3 data/factory.sqlite3 ".backup 'backup/factory-$(date +%F).sqlite3'"
```

or stop the server and copy the file (and the `-wal` file beside it, if present). A
backup without the key is still readable; a key without the database is not useful.

## Upgrades

- Changing the API (routes, field names, meanings) means bumping `PROTOCOL_VERSION` in
  `app/config.py` and `M.PROTOCOL` in `lua/factory.lua`, editing `SCHEMA` in
  `app/db.py` if the schema changed, and restarting. There is no migration runner:
  `init_db` only runs `CREATE ... IF NOT EXISTS` and records `schema_version = '1'`
  in `meta`, so a column added to an existing table has to be added to the old
  database by hand (or the file replaced). Old nodes get a 400 at `hello` telling them to
  re-fetch, and `bootstrap.lua` re-fetches on the next boot, so the fleet catches up at
  the next reboot. Nodes that are mid-transfer keep working, because their `done` only
  carries fields that existed before.
- Changing the ledger's logic without changing the wire format needs no node reboot:
  the library is only the protocol.
- Changing `factory.lua` only: the next boot of each computer picks it up; nothing on
  the server changes. If you want it now, `reboot` the computers.

## Losing the database

The ledger is a belief about the world, not the world. If the database is lost, every
bin becomes an unknown until the nodes tell the server again. The recovery is
deliberate rather than automatic:

1. Start with a fresh database. It will allocate fresh random addresses, so it will
   almost certainly never point a node at an old bin again (random addresses, so an
   81-bit collision between a new bin and an old one does not happen), and whatever
   the old bins still hold is stranded until you look.
   Nothing gets overwritten by accident, which is the safe failure. Check what is in
   them with a computer before letting nodes store into them.
2. If you want to keep the old allocation instead, restore the backup.
3. If you want a node to look at an address that is not in the database, it cannot:
   `/api/audit` 404s on an unknown address. Standing at the transmitter and setting
   the address by hand is the way to inspect it first.

Nothing in the mod is deleted by this system, so a lost ledger costs round trips, not
items.

## Security notes

- One shared API key identifies the server to every node and every node to the server.
  It does not identify individual nodes; any holder can call any endpoint, including
  `/api/bins`. Treat it as one credential for the whole fleet.
- The key is compared in constant time and is never logged by the server or the library.
  It is stored in `.env` on the server, and on each computer in `startup.lua` and in
  the `factory.lua` that boot fetched.
- `GET /health` and FastAPI's docs routes (`/docs`, `/redoc`, `/openapi.json`) are
  unauthenticated. They expose the API shape and the version, no data. If you do not
  want them, pass `docs_url=None` (and `redoc_url=None`, `openapi_url=None`) to
  `FastAPI(...)` in `create_app` in `app/server.py`, or block the paths at the proxy.
- Anyone who can reach the API can fill your bins, reserve your stock, or take items
  out through endpoints that hand out addresses. Keep it on the LAN.
- Bin addresses are random (about 81 bits) and carry no structure, so learning one says
  nothing about any other. They are still not secret from the world: the transmitter
  block shows the address in its GUI while a node is working, so the scheme protects
  the factory from players who are not standing at your machines. The null address is
  public and always holds trash.
