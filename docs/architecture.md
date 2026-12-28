# Architecture

## What the mod gives us

Fact from the Create: Ender Transmission source, since the whole design leans on them:

- A transmitter's address is `(channel, password)`. Channel is 1 to 10 in the Lua
  API (0 to 9 in NBT). Password is at most 16 characters; both the GUI and the
  peripheral enforce it.
- The address names a *buffer*, held in the overworld's saved data. All transmitters
  with the same address anywhere in the world share that buffer. It survives
  chunk unloads, server restarts, and the block being broken; it is deleted only if
  the mod is removed.
- An item buffer holds 9 slots. A full stack is 64, so 576 items at most, fewer for
  unstackables (9 swords) or 16-stackables. A fluid buffer holds 1000 mB of one fluid.
- The mod creates the buffer entry the first time a transmitter resolves an address
  and never prunes it. Scanning addresses therefore leaves empty entries behind
  forever, and the whole map is one NBT blob re-saved whenever it is dirtied.
- The peripheral exposes `setChannel`, `setPassword`, `getBuffered` (slot 0 only),
  `isBufferEmpty`, plus the generic `inventory`/`fluid_storage` methods:
  `list()`, `pushItems`, `pullItems`, `tanks`, `pushFluid`, `pullFluid`.
  `pushItems` and `pullItems` return the number of items that actually moved.
- The energy transmitter is a live rotational link, not a buffer, and is ignored.

So a mailbox exists whether or not anyone is listening. There is no "connect" and no
state to tick. That is why this system is a ledger over mailboxes rather than a set
of channels between paired machines.

## Nouns

| Noun | Meaning |
| --- | --- |
| node | One ComputerCraft computer, identified by a name it chooses at boot. |
| port | One ender transmitter attached to a node, of kind `item` or `fluid`. |
| bin | An allocated `(channel, password)` plus what it holds: normally one item type and a count. Bins are the ledger's unit of storage. |
| address | The `(channel, password)` pair. Allocated at random by the server, never reused. |
| transfer | A reservation: node X may move up to N of item I via bin B, until time T. |
| audit | A node's report of what a bin really contains, usually because the server asked. |
| null address | A fixed address that is never allocated. Every idle transmitter sits there. |

## Address allocation

An allocated password is 14 characters drawn from `secrets` (the OS CSPRNG) over a
55-character alphabet: the ASCII letters and digits minus the glyphs that read the same
off a Minecraft sign (`0/O/o`, `1/l/I/L`). That is about 81 bits. The channel is drawn
uniformly from 1 to 10 by the same generator. Nothing in an address echoes the bin's
id, its kind, or the order bins were created, and two addresses share no structure at
all: same length, same alphabet, no prefix, no counter, same space for item and fluid
bins.

The point is that an address is a capability. The mod does not ask who dials it: whoever
puts a transmitter on the right channel and password reaches that buffer. So an address
scheme with structure is a scheme that leaks. `bi00001`, `bi00002`, ... tells a player
who has seen one factory address the prefix, and from there the rest of the factory is
a counter away. Random addresses make an address that leaks worth exactly one bin, and
not even a hint about which kind of contents that bin holds.

The address table is the `bins` table in SQLite. `UNIQUE (channel, password)` plus a
check before insert guarantee a password is never handed out twice, and the allocator
rejects a draw that equals `FACTORY_NULL_PASSWORD`, which is why that setting no longer
needs a special form. Retired addresses stay retired forever. Existing rows are never
rewritten, so a database created under the old counter scheme still holds its
`bi00001`-style addresses and they keep working; only addresses allocated from now on
are random. To change the alphabet or the length, edit `_PASSWORD_ALPHABET` and
`PASSWORD_LENGTH` in `app/ledger.py` (the mod caps a transmitter password at 16
characters, so the length has to stay at or under that).

A password is displayed exactly as the transmitter needs it, case included; the mod
compares the two as plain strings. The limits of the scheme are physical: the address
is on the transmitter block whenever a node is moving something, and anyone standing at
the transmitter can read it off the GUI, so the secrecy is about players who never get
that close to your base.

Retiring a bin (`app.cli retire 7`) stops it being allocated or audited, and keeps its
history. `app.cli activate 7` undoes that. Nothing is ever deleted.

The null address (`FACTORY_NULL_CHANNEL`, `FACTORY_NULL_PASSWORD`, default `1`/`null`)
is a fixed address the allocator never hands out: it refuses a draw equal to that
password. Unlike bin addresses it is public by design, so anything that lands there is
assumed to be findable by anyone; nothing valuable should ever be pushed at an idle
transmitter. Its purpose is the block-level problem that
the address lives on the transmitter, not in the program: when the program is asleep,
restarting, or crashed, the transmitter is still dialled to whatever it was left on,
and a hopper above it is still pushing. Idling on the null address means those items
go into a mailbox the server never allocates, so they are dropped, visibly and
harmlessly, rather than landing in a live bin that the ledger thinks holds something
else. The node library dials null at boot, after every move, and in every failure
path, including when the peripheral itself throws.

## One transfer, start to finish

```
node                                    server
----                                    ------
POST /api/take   {node, kind, item, count}
                                        reserve qty <= count from the bin that has the most
                                        of this item (and has it unreserved)
                     <- {grant: {transfer, kind, item, qty, channel, password}, audits: [...]}

dial(port, channel, password)
moved = pushItems / pullItems ...      (the real modality of the move)
contents = list()  /  tanks()           snapshot of the whole bin, still dialled

dialNull(port)
POST /api/done   {node, transfer, moved, contents, blocked}
                                        settle, maybe learn a cap, maybe record a correction
```

The node never chooses an address and never reports a number it did not move: `moved`
is the return value of `pushItems`/`pullItems`. The server reserves on grant and
settles on `done`.

`store` is symmetric, with one wrinkle: the node counts what is actually in its chest
before asking, so the server is never asked to reserve room for items that are not
there. A node with an empty chest makes no request at all.

## How the ledger decides it is right

On `done`:

- If the node sent `contents` (it always does when the move itself succeeded) **and no
  other reservation is open on that bin**, the snapshot replaces the ledger's numbers
  for that bin outright. If the two disagree, an audit row is recorded first with
  reason `snapshot`, so a disagreement is visible rather than silently absorbed.
- Otherwise the ledger applies a delta: `+moved` for a store, `-moved` for a take,
  floored at zero.

Snapshots are preferred because they catch things the delta cannot: a player who
dialled the transmitter by hand, a second transmitter wrongly set to the same address,
a hopper that pushed into a bin through a transmitter that was not supposed to be
there. Deltas are the fallback for the case where the ledger is genuinely moving
under the node's feet (another node has a reservation on the same bin right now).

**Several reservations can be open on one bin at once.** A bin with 576 iron can be
taken from by two nodes at once, each granted 100, and the trade is correct because the
buffers are shared by address, not by node. Each of those does a delta, because the
other is open. When the last one finishes, the snapshot takes over again.

**Two nodes can be dialled to the same bin at the same time** and both will see the
shared buffer. Nothing breaks: the ledger only counts what each reported moving, and
the final snapshot reconciles. What the server will not do is let two reservations
overdraw the same items: `reserved_take` is subtracted from the bin's amount before a
take is granted, and `reserved_store` is subtracted from its room before a store is
granted. Open take reservations are summed per bin and item, open store reservations
per bin, so the guarantee is "the ledger never grants more than it has".

## Capacity other than 576

The 9-slot limit is not always 576 items. Unstackables cap a bin at 9, 16-stackables
at 144. The server cannot see stack sizes, so it starts by assuming the default
capacity (`FACTORY_ITEM_BIN_CAPACITY` for items, `FACTORY_FLUID_BIN_CAPACITY` for
fluids) and learns:

- the node reports `blocked: true` on a store when it had more to move and the bin
  would not take it,
- the server records the bin's current amount for that item as that item's cap for
  that bin (the `cap` column in `bin_items`, kept at the highest value seen so far),
- future store grants to that bin are limited to the cap.

The cost is one wasted reservation per new bin: the first store of swords to a fresh
bin is granted what was asked (the ledger thinks up to 576 fit), at most 9 move, and
the shortfall teaches the cap. A store that asks for exactly what fits
(`node:store("minecraft:iron_sword", 9)`) moves 9, reports no shortfall, and teaches
nothing; the next store to that bin will. A bin that holds a
different item is never mixed, so caps stay a property of one item in one bin.

## Expiry and audits

A reservation is valid for `FACTORY_RESERVATION_TTL` (30 s). Nodes hold it for
milliseconds; the TTL exists for the node that dies between grant and `done`.

Expired reservations are swept lazily, at the start of any state-changing request
(`take`, `store`, `done`, `audit`, `hello`, `heartbeat`). Sweeping marks the transfer
`expired`, records an audit row with reason `expired`, and sets `audit_requested` on
the bin: the ledger no longer knows whether the items moved.

Any node whose registered ports include the right kind is then given that bin on its
next `hello`, `heartbeat`, `take` or `store` reply, in an `audits` list, at most 3 at
a time in bin id order (`claim_audits` has `limit = 3`). The node dials the address,
reads all 9 slots with `list()` (or `tanks()` for fluid), dials null, and POSTs the
snapshot to `/api/audit`. That path replaces the ledger when no reservation is open
on the bin and the bin is not retired; if a reservation is open (or the bin is
retired) the report is filed with reason `audit-unsettled` and the ledger is left
alone. Either way the flag is cleared: the open reservation will have settled by the
next audit, and a retired bin is never offered again.

An audit handed to a node that never answers is re-offered after
`FACTORY_AUDIT_RECLAIM_AFTER` (300 s), so a crashed node cannot swallow the request.
Retired bins are never audited.

A fluid bin whose snapshot (from an audit, or from a `done`) reports two different
fluids is set to `quarantined`: a 1000 mB tank cannot hold two fluids, so the ledger
is no longer describing anything real. `app.cli activate` puts it back once a human
has looked.

## What the ledger cannot see

- **Items that change hands without a node.** A player can set a transmitter's channel
  and password by hand, or break a transmitter mid-transfer. The ledger finds out at
  the next audit or snapshot, not immediately.
- **Where items went.** The ledger knows a bin's contents. It does not know which
  node's chest holds what after a take; that is the node's business.
- **Which physical buffer belongs to which address.** The mod reuses buffers by
  address, so a bin is as real as the block it is written to. Two transmitters on the
  same address, both attached to hoppers, are one mailbox and the ledger treats them
  as one.
- **Time while nobody talks to it.** A dead node with a reservation is noticed on the
  next request, not on a timer, because there is no daemon ticking. The sweep is
  lazy by design: an idle server does nothing.
