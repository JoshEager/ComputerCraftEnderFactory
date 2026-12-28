# Protocol and library reference

## Conventions

- Base URL is wherever you run the server, e.g. `http://192.168.1.50:8000`.
- Every `/api/` endpoint and the `/lua/` file route require the header `X-API-Key`. A
  missing or wrong key is `401 {"detail": "missing or invalid X-API-Key"}`. `GET
  /health` and FastAPI's own docs routes (`/docs`, `/redoc`, `/openapi.json`) load
  without a key; the docs show only the API shape.
- Bodies and replies are JSON, except the `/lua/` file route, which is plain Lua text.
- Every successful JSON reply except `GET /health` (which carries no `time`) carries
  `ok: true`, `protocol` (currently `1`) and `time` (server epoch seconds), plus the
  fields below. `GET /health` carries `ok`, `protocol` and `version` only. The library
  compares the `protocol` in the `/api/hello` reply with its own and refuses to start
  on a mismatch; it does not check the other replies.
- Errors are `{"detail": "..."}` with a status: `400` for a bad request or a ledger
  rule (`moved` larger than granted, a `kind` that does not match the bin, a `hello`
  with the wrong protocol), `404` for an unknown bin, address or transfer, `409` for
  another node's transfer or a transfer that is no longer reserved (settled twice, or
  expired), `422` for a body that fails validation (bad id pattern, `count` or
  `moved` out of range, missing field).
- `node` is a node id: `[A-Za-z0-9][A-Za-z0-9_.-]*`, at most 64 characters.
- `item` is a namespaced id: `[a-z0-9_.-]+:[a-z0-9_./-]+`, e.g. `minecraft:iron_ingot`.
  Fluids use the same field with the fluid id, e.g. `minecraft:water`.
- `kind` is `"item"` (default) or `"fluid"`.
- `contents` is a snapshot: a JSON list of `{"item": "<id>", "amount": <n>}`, possibly
  empty. Amounts in mB for fluids. Repeats of the same item are summed; zeros are
  dropped.
- A grant is `{"transfer", "kind", "item", "qty", "channel", "password"}`, or `null`
  when there is nothing to take (a store always gets a grant: with no bin holding the
  item and room, the server allocates a fresh bin). `channel` is 1 to 10,
  `password` at most 16 characters, opaque to the node: random today, whatever the
  server says, never parsed or compared by the library.
- An audit handed to a node is `{"kind", "channel", "password"}`.

## Endpoints

| Method | Path | Body / query | Reply adds |
| --- | --- | --- | --- |
| GET | `/health` | | `version`. No key needed. |
| GET | `/lua/{name}` | | plain text of `<FACTORY_LUA_DIR>/<name>`. `name` is one flat `.lua` file name: `factory.lua`, `bootstrap.lua`, `farm_node.lua`, or your own. 404 for anything else, 401 without the key. Not part of the JSON protocol. Every file is served byte for byte except `factory.lua`, whose `SERVER_DEFAULTS` line is rewritten to carry this server's `FACTORY_PUBLIC_URL` and `FACTORY_API_KEY`, so the fetched library knows both and a node program needs neither. |
| POST | `/api/hello` | `{node, protocol, label?, ports: [{name, kind}]}` | `node`, `null: {channel, password}`, `audits` |
| POST | `/api/heartbeat` | `{node}` | `node`, `audits` |
| POST | `/api/take` | `{node, kind?, item, count}` | `grant`, `audits` |
| POST | `/api/store` | `{node, kind?, item, count}` | `grant`, `audits` |
| POST | `/api/done` | `{node, transfer, moved, contents?, blocked?}` | `transfer`, `moved`, `bin: {kind, channel, password}` |
| POST | `/api/audit` | `{node, kind, channel, password, contents}` | `bin: {kind, channel, password}` |
| GET | `/api/stock?item=&kind=` | | `kind`, `item`, `available`, `stored` |
| GET | `/api/bins` | | `bins`: `id`, `kind`, `channel`, `password`, `state`, `audit_requested`, `contents` (non-zero only), `cap` (learned, or null), `created_at`, `updated_at` |
| GET | `/api/nodes` | | `nodes`: `id`, `label`, `ports`, `created_at`, `last_seen` |
| GET | `/api/transfers?limit=` | 1 to 500, default 50 | `transfers`: the `transfers` rows, newest first |
| GET | `/api/audits?limit=` | 1 to 500, default 50 | `audits`: `id`, `ts`, `bin_id`, `node_id`, `reason`, `expected`, `actual`, newest first |

Notes:

- `POST /api/hello` is registration and is idempotent. A wrong `protocol` is `400`
  with a message telling you to re-fetch the library. `ports` are the transmitters the
  node found, with `kind` `"item"` or `"fluid"`; the library skips the energy
  transmitter before `hello`, so it is never reported (the server accepts any `kind`
  up to 16 characters and only ever uses `item` and `fluid`). The reply's `null` is the
  address every idle port should sit on, so the node never needs to be configured with
  it.
- `POST /api/take` picks the bin with the most of the item that is not already
  reserved, and grants `min(count, available)`. `POST /api/store` picks the fullest
  active bin that already holds the item and has room, else an empty active bin, else
  allocates a new bin, and grants `min(count, room)`. Either way `grant` can be `null`.
- `POST /api/done` settles a reservation. `moved` must be what actually moved, not
  what was granted; it is capped at the granted amount (`400` otherwise). `contents`
  is optional but the library always sends it on a successful move; send it while
  still dialled to the bin. `blocked: true` means "I could have moved more but the bin
  would not take it" and is only meaningful for stores: it teaches the ledger the real
  capacity of that item in that bin. Sending `done` for a transfer twice, or for
  another node's transfer, or after the reservation expired, is `409`.
- `POST /api/audit` applies a snapshot the server did not specifically ask for as
  well, as long as the address exists and the bin is not retired. It 404s on an
  unknown address and 400s if `kind` does not match the bin's kind. A report against a
  retired bin is not applied: it is filed in `audits` as `audit-unsettled` and the
  bin's contents are left alone. The same happens when another reservation is open on
  the bin. Either way the report clears `audit_requested` on the bin.
- `GET /api/stock` counts only bins in state `active`: `available` subtracts open take
  reservations, `stored` does not.

## Response examples

```json
POST /api/store  {"node": "iron-farm", "item": "minecraft:iron_ingot", "count": 128}
{
  "ok": true, "protocol": 1, "time": 1767000123.5,
  "grant": {"transfer": "9f3c1a2b", "kind": "item", "item": "minecraft:iron_ingot",
            "qty": 128, "channel": 3, "password": "k7Qm2XrT9dWpzA"},
  "audits": []
}

POST /api/done  {"node": "iron-farm", "transfer": "9f3c1a2b", "moved": 128,
                 "contents": [{"item": "minecraft:iron_ingot", "amount": 128}],
                 "blocked": false}
{
  "ok": true, "protocol": 1, "time": 1767000123.6,
  "transfer": "9f3c1a2b", "moved": 128,
  "bin": {"kind": "item", "channel": 3, "password": "k7Qm2XrT9dWpzA"}
}
```

## The Lua library

`lua/factory.lua` returns a module with `M.PROTOCOL` and `M.VERSION` and one factory
function. It needs CC:Tweaked 1.101 or later (`http.post` with headers,
`textutils.serializeJSON`, `peripheral.hasType`).

```lua
local factory = require("factory")

local node = factory.new{
    id = "iron-farm",              -- required, unique
    -- url and token: optional. The copy of factory.lua your server serves already
    -- carries both, as `local SERVER_DEFAULTS = { url = ..., token = ... }`.
    itemStorage = "right",         -- optional, inferred if exactly one chest is attached
    fluidStorage = nil,            -- optional, likewise for a tank
    label = "iron farm, north wall", -- optional, shown by `app.cli nodes`
    log = print,                   -- optional, function(message)
}
node:start()
```

`url` and `token` are read from `SERVER_DEFAULTS` when they are not passed, which is how
a computer's `node.lua` stays free of both. Pass them to override the defaults; they are
required only against a library without defaults, such as the copy in this repository
(which has `SERVER_DEFAULTS = nil`).

`factory.new` only stores configuration. Everything else is a method:

| Call | What it does |
| --- | --- |
| `node:start()` | Finds transmitters (skips the energy one), sends `hello` (retrying for a while if the server is down), checks the protocol, parks every port on the null address, runs any audits the reply carried. |
| `node:heartbeat()` | `POST /api/heartbeat`, runs any audits in the reply. Safe in an idle loop. |
| `node:store(item, count)` | Moves up to `count` of `item` from this node's storage into the factory. Returns the number moved. |
| `node:take(item, count)` | Moves up to `count` of `item` from the factory into this node's storage. Returns the number moved. |
| `node:storeFluid(fluid, mB)` / `node:takeFluid(fluid, mB)` | Same, for fluid, in mB. |
| `node:available(item [, kind])` | `GET /api/stock`; how much the factory could hand out now. A read, no reservation. |
| `node:post(path, payload)` / `node:get(path)` | Raw request. Returns the decoded body, or `nil, message, status`. |
| `node:call(path, payload)` | `post` but raises on failure. |

Semantics worth knowing:

- `store` and `take` never return more than they asked for, may return fewer (or 0),
  and may raise if the server is unreachable or the peripheral throws. Wrap them in
  `pcall` in a long-running loop.
- `store` counts what is in local storage first and asks only for that many, so an
  empty chest means no request at all.
- Each call loops until it has moved what it asked for, has nothing left to move, or
  hits a shortfall. A shortfall stops the loop and is reported as `blocked` on a store.
- Ports are dialled to the bin, used, and dialled back to the null address before the
  reservation is settled, including when the peripheral throws. The null address
  comes from the `hello` reply.
- Ports are marked busy while in use, so two coroutines calling `store` at once use
  different transmitters instead of colliding. A call waits up to 5 s
  (`20 x 0.25 s`) for a free port of the right kind and then errors.
- An audit that arrives while every port of that kind is busy is skipped with a log
  line; the server re-offers it after `FACTORY_AUDIT_RECLAIM_AFTER` seconds (300 by
  default).
- `node:start()` raises if the computer has no transmitter at all, or if the server's
  `protocol` differs from `factory.PROTOCOL`.
- The storage peripheral is found by name (`itemStorage = "right"`), or inferred when
  exactly one non-transmitter inventory (or fluid container) is attached. Pointing it
  at a transmitter is an error.
