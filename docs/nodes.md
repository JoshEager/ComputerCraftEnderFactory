# Setting up computers

## What a node needs

- CC:Tweaked 1.101 or newer (the library uses `http.post` with headers,
  `textutils.serializeJSON`, `peripheral.hasType` and `empty_json_array`).
- The `http` API enabled on the server (it is by default) and permission to reach
  the factory server's host. CC allows any host by default; if you have added
  `http.rules` to the server config, allow the factory host there.
- At least one Create ender transmitter next to the computer. The energy transmitter
  is ignored; it is a rotational link, not a buffer.
- Something to move items to or from: a chest next to the computer, a barrel, a
  hopper line, a tank for fluid. It does not have to be adjacent to the transmitter;
  the transmitter is dialled by the program and the chest is just another inventory.

A node is a computer plus its transmitters. One computer with two transmitters has two
ports and can do two moves at once; two computers with one transmitter each are two
nodes. Node ids are chosen by you and must be unique.

## What lives on the computer

`/rom` is the read-only CraftOS image: the built-in programs (`edit`, `wget`, `ls`) and
the APIs in `/rom/apis` and `/rom/modules`. Nothing of yours goes there, and a shell
sitting in a `/rom/...` directory cannot write files; `cd /` first. Your files go on
the computer's own disk, rooted at `/`, which is where the shell starts.

```
/                             the computer's disk, writable (1 MB by default)
├── rom/                      read-only CraftOS image; leave it alone
├── startup.lua               = lua/bootstrap.lua, its CONFIG edited
├── factory.lua               written by startup.lua at every boot from GET /lua/factory.lua,
│                             with the server's url and key already baked into it
└── node.lua                  = lua/farm_node.lua, its CONFIG edited
```

| Source in the repo | Served at | Landed on the computer as | Put there by |
| --- | --- | --- | --- |
| `lua/factory.lua` | `GET /lua/factory.lua` | `/factory.lua` | `startup.lua`, on every boot. Do not edit: the server fills its `SERVER_DEFAULTS` line in with the url from `FACTORY_PUBLIC_URL` and the key from `FACTORY_API_KEY` as it serves it. |
| `lua/bootstrap.lua` | `GET /lua/bootstrap.lua` | `/startup.lua` | you, once (step 1) |
| `lua/farm_node.lua` | `GET /lua/farm_node.lua` | `/node.lua` | you, once (step 2) |

Every computer gets the same three files; only the CONFIG values differ. `id` has to be
unique per computer because the server keys nodes by it: two computers sharing an id
are one node as far as the ledger is concerned, the last `hello` overwrites the
other's ports and label, and their transfers show up under the same row. The names
`node.lua` and `factory.lua` are only what `program` and `library` in
`/startup.lua`'s CONFIG say they are.

A correct layout shows up in the boot output: `[bootstrap] library updated: factory.lua`
means `/factory.lua` was fetched, and `[node] node iron-farm online with 1 port(s)`
means `/node.lua` loaded, found the library beside it, and reached the server. (`[node]`
is the prefix `farm_node.lua` gives `factory.new`'s `log`; the library's default prefix
is `[factory]`.)

## 1. Put bootstrap.lua on the computer as startup.lua

The file to install is `lua/bootstrap.lua` from this repo. Easier than typing it out is
to fetch it from the server, in the computer's shell (`Ctrl+T`, or at the prompt
before anything is running):

```lua
local r = http.get("http://192.168.1.50:8000/lua/bootstrap.lua", { ["X-API-Key"] = "YOUR-KEY" })
local f = fs.open("startup.lua", "w") f.write(r.readAll()) f.close() r.close()
```

Every `.lua` file in the server's `FACTORY_LUA_DIR` is served at `/lua/<name>`, so
`bootstrap.lua`, `factory.lua`, `farm_node.lua` and anything you add to that directory
all come down the same way; it is a flat directory, and only `.lua` files directly in it
are served. Check the reply before you write it, or just let the bootstrap do it later:
`bootstrap.lua` fetches `factory.lua` itself on every boot.

`wget` will not do, because it cannot send the `X-API-Key` header, and without the header
the server answers `401`. The 16-character cap on transmitter passwords is the mod's,
and the server's own password cap is the same number for that reason; none of that
applies to the API key, which just goes in a header and has no such limit.

Then edit the CONFIG block at the top of `/startup.lua`:

```lua
local CONFIG = {
    url = "http://192.168.1.50:8000",   -- no trailing slash needed
    token = "YOUR-KEY",                 -- the server's FACTORY_API_KEY
    program = "node.lua",               -- what to run after fetching the library
    library = "factory.lua",
}
```

This is the only place you type the key. The fetch above is authenticated with it, and
the server answers that fetch with the same key (and its own url) baked into the
`/factory.lua` it sends, so once the first boot has happened the key is on the computer
twice: in `startup.lua` and in the fetched library. Running `edit factory.lua` shows it.
That is the same as anyone being able to run a program that uses it, so treat the
computer like a machine with the key written on it.

A node program needs neither value, which is why `node.lua` below carries no url and no
token. If you change `FACTORY_PUBLIC_URL` or `FACTORY_API_KEY` in the server's `.env`,
restart the server and `reboot` the computers: the next fetch bakes the new values in.
The key in `startup.lua` still has to be updated by hand, since that is what
authenticates the fetch.

## 2. Put a node program on the computer as node.lua

`lua/farm_node.lua` is a producer: it counts one item in a chest and stores whatever
it finds into the factory, in batches, sleeping between passes.

```lua
local CONFIG = {
    id = "iron-farm",                   -- unique per computer
    label = "iron farm, north wall",
    item = "minecraft:iron_ingot",
    itemStorage = "right",              -- which side the chest is on
    batch = 128,
    interval = 2,
    verbose = true,
}
```

There is no `url` and no `token` here on purpose. `factory.new` reads both from the
`SERVER_DEFAULTS` table in `/factory.lua`, which the server filled in on the way out,
so the farm program only says what is specific to that farm. Passing `url` or `token`
explicitly still overrides the defaults, which is how a node can be pointed at a second
server, and how `tests/lua/node_test.lua` drives the repository copy of the library,
which has no defaults.

Fetch it the same way, under the name the bootstrap expects (`program` in its CONFIG):

```lua
local r = http.get("http://192.168.1.50:8000/lua/farm_node.lua", { ["X-API-Key"] = "YOUR-KEY" })
local f = fs.open("node.lua", "w") f.write(r.readAll()) f.close() r.close()
```

It is yours to edit: once it is on the computer, `node.lua` is your program, and editing
it there is the normal way to run a variant. If you would rather keep a fleet on a
server copy, put your variants in `FACTORY_LUA_DIR` and they are downloadable at
`/lua/<name>.lua` with no server restart. Only `factory.lua` is fetched over the
computer's copy on every boot, which is why that is the one file not to edit.

Then `reboot`. On boot you should see:

```
[bootstrap] library updated: factory.lua
[node] node iron-farm online with 1 port(s)
```

From the server, `uv run python -m app.cli nodes` should now list it, and
`uv run python -m app.cli bins` will show a bin appear the first time the farm stores
something.

### What the loop is doing

- `node:store(item, n)` asks the server for room, dials the bin it is given, pulls
  from the chest into the transmitter, dials the null address again, and reports what
  moved. The return value is how many items actually left the chest.
- A store is never refused for lack of space: with no bin holding the item and room,
  the server allocates a fresh one. So `store` returns 0 only when the chest has none
  of `item` (check the item id and `itemStorage`), or when the bin it was given was
  fuller than the ledger thought and took nothing, in which case the loop prints
  `nothing moved for ...` and tries again next pass.
- On every 15th pass, if the chest is empty, it sends a heartbeat, which is also how it
  receives audits. A busy farm talks to the server constantly anyway.
- The whole pass is wrapped in `pcall`: a dead network or a broken transmitter prints
  an error and the loop continues. `bootstrap.lua` restarts the program if it stops for
  any other reason.

Change `batch` to taste. Larger batches mean fewer round trips and longer holds on a
bin; the reserve-TTL is 30 s, so a batch that takes longer than that to move is a
problem, not a bigger batch. A hopper feeding a chest at 2.5 items/s is fine at 128
and `interval = 2`.

## Take: a consumer node

The other half of the library is `node:take(item, count)`, which pulls from the
factory into the node's storage. A crafting machine fed by a chest:

```lua
local factory = require("factory")

local node = factory.new{
    id = "gear-machine",
    itemStorage = "top",   -- the chest the machine pulls from
}
node:start()

while true do
    local moved = node:take("minecraft:iron_ingot", 64)
    if moved == 0 then
        sleep(5)          -- factory is empty; or no iron has been stored yet
    end
end
```

`take` returns as soon as it has moved what it asked for or the factory ran out, so a
consumer that wants to stay busy can loop on it. An empty result means either no bin
holds the item or all of it is reserved by another consumer right now; `node:available`
returns the unreserved figure, which is 0 in both cases, so to tell them apart run
`uv run python -m app.cli stock <item>` (or `GET /api/stock`), where `stored` is the
total and `available` is what is left after reservations.

## Several transmitters on one computer

The library discovers every attached transmitter at `node:start()` and classifies it:
`list()` makes it an item port, `tanks()` a fluid port, anything else (the energy
transmitter) is logged and ignored. With two item transmitters, the calls pick a free
one automatically and a second call running in another coroutine waits rather than
dialling over the first. A call that cannot get a port within 5 seconds errors.

`itemStorage` and `fluidStorage` name the chest or tank the node reads from. If you
leave them out, the library infers one when exactly one non-transmitter inventory (or
fluid container) is attached, and errors otherwise. Pointing them at a transmitter is
an error.

## Boot and recovery

- `bootstrap.lua` fetches `/lua/factory.lua` on every boot and writes it only if it
  changed. If the server is down it logs that and uses the cached copy; if there is no
  cached copy it stops with an error.
- Fetched text is compiled with `load()` before it is written over the cache, so an
  error page or captive portal cannot replace a working library.
- `shell.run` is used for the node program; if the program errors, the bootstrap
  waits 5 s, retries the library fetch and starts it again. Press `Ctrl+T` to stop
  everything and get a shell.
- The library refuses to run against a server whose `protocol` differs from its own,
  so a stale copy on a computer shows up as a clear error at `node:start()` rather
  than as wrong numbers in the ledger.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `bootstrap: set CONFIG.token to the server's FACTORY_API_KEY` | CONFIG.token is not a string, is shorter than 16 characters, or still contains `PASTE`. |
| `the API key was refused (HTTP 401); check CONFIG.token` | The bootstrap's fetch of `/lua/factory.lua` was refused: `CONFIG.token` is not the server's `FACTORY_API_KEY`, most likely because the key in `.env` was changed and `startup.lua` still has the old one. |
| `server returned 401: missing or invalid X-API-Key` | The node's own calls were refused. Usually the same key change, with `/factory.lua` still carrying the old key the server baked in on an earlier boot: update `CONFIG.token` in `startup.lua` and `reboot`. |
| `Domain not permitted` | The Minecraft server's `http.rules` does not allow the factory host. |
| `could not reach the factory server: ...` | Wrong URL, server not running, or the machine cannot reach the port. Check `FACTORY_PUBLIC_URL` in the server's `.env` first: that, not `FACTORY_HOST`, is what gets baked into the library the computers fetch. `node:start()` tries 5 times, 3 s apart, then errors and bootstrap restarts it. |
| `factory.new: url is required (the served factory.lua carries it; ...)` | You are running the repository copy of `factory.lua`, which has `SERVER_DEFAULTS = nil`. Boot through `bootstrap.lua`, or pass `url` and `token` to `factory.new`. |
| `raw.githubusercontent.com`-style fetch of `factory.lua` | A library fetched from anywhere but your own server has no baked defaults. Fetch it from `/lua/factory.lua`. |
| `no ender transmitter attached to computer N` | The transmitter is not adjacent to the computer, or Create: Ender Transmission is not installed. `peripherals` in the shell lists what the computer sees. |
| `no item peripheral; set itemStorage in factory.new{...}`, or `2 item peripherals (left, right); set itemStorage ...`, or `itemStorage = "right" is an ender transmitter, not a chest or tank` | `itemStorage` is missing while there is not exactly one chest, or it names a transmitter. Give it the side of a chest or tank. |
| `ignoring left: not an item or fluid buffer` | Normal for an energy transmitter. Logged, not used. |
| `this node has no item port (transmitter)` | You asked for an item move but the only transmitter is a fluid or energy one. |
| `timed out waiting for a free item port` | Another coroutine held the only port for more than 5 s. |
| `protocol mismatch: this library speaks 1, the server speaks ...` | The server was upgraded; `reboot` the computer to re-fetch. |
| `that transfer belongs to another node` | A `done` arrived for a transfer the server granted to a different node id: the node's `id` changed between the grant and the settle, or a hand-written program reused a transfer id. It is not what a duplicate id produces; two computers with the same id are silently treated as one node. |
| Store returns 0 forever | The node's chest holds none of `CONFIG.item`, so `store` never asks the server: check the item id spelling in CONFIG and that `itemStorage` is the side the farm feeds. `app.cli bins` shows what the ledger holds; `app.cli stock <item>` what is available and stored. |
