--- factory.lua -- node library for ComputerCraftEnderFactory.
---
--- A ComputerCraft computer with one or more Create ender transmitters is a *node*.
--- The server keeps the ledger and decides which (channel, password) mailbox a node
--- may use for its next move; the node dials the mailbox, moves what it can, and
--- reports what actually moved. Nodes never choose addresses themselves.
---
--- The server serves this file at GET /lua/factory.lua, behind the same API key, with its
--- own url and API key baked in (see SERVER_DEFAULTS below), so node programs do not
--- carry either. Do not edit the copy on the computer: re-fetch it (lua/bootstrap.lua
--- does), so the protocol version stays in step with the server.
---
---   local factory = require("factory")
---   local node = factory.new{
---       id = "gear-farm",
---       itemStorage = "right",    -- the chest this node reads/writes
---   }
---   node:start()
---   local moved = node:take("minecraft:iron_ingot", 64)
---
--- Running the copy in this repository instead of the one bootstrap fetched means passing
--- url and token yourself: the repo copy has no defaults.
---
--- Requires CC:Tweaked 1.101 or later (textutils.serializeJSON, peripheral.hasType,
--- http.post with headers, and empty_json_array).

local M = {}

--: Must match app/config.py PROTOCOL_VERSION. The server refuses a node that differs.
M.PROTOCOL = 1
M.VERSION = "0.1.0"

--- The server's url and API key, baked in by app/server.py as it serves this file.
--- In the repository this is nil, and factory.new needs url and token passed in.
local SERVER_DEFAULTS = nil -- replaced on the way out; see app/server.py with_server_defaults

local Node = {}
Node.__index = Node

local START_ATTEMPTS = 5
local START_DELAY = 3
local PORT_WAIT_ATTEMPTS = 20
local PORT_WAIT_DELAY = 0.25

-- ------------------------------------------------------------------------- helpers

local function default_log(message)
    print("[factory] " .. tostring(message))
end

local function trim(url)
    local trimmed = url:gsub("/+$", "")
    return trimmed
end

--- An empty Lua table serialises to {} (a JSON object), so an empty list has to be
--- sent as CC's sentinel for []. Without it the server would reject the snapshot.
local function empty_array()
    return textutils.empty_json_array or {}
end

local function is_transmitter(name)
    return peripheral.hasType(name, "ender_transmitter")
end

--- item buffer (list/size), fluid buffer (tanks), or something else (the energy
--- transmitter, which is a rotational link, not a buffer).
local function port_kind(p)
    if type(p.list) == "function" then
        return "item"
    elseif type(p.tanks) == "function" then
        return "fluid"
    end
    return "other"
end

local function snapshot_items(p)
    local totals, order = {}, {}
    for _, info in pairs(p.list()) do
        local name = info and info.name
        if name then
            if not totals[name] then
                order[#order + 1] = name
            end
            totals[name] = (totals[name] or 0) + (info.count or 0)
        end
    end
    local out = {}
    for _, name in ipairs(order) do
        if totals[name] > 0 then
            out[#out + 1] = { item = name, amount = totals[name] }
        end
    end
    if #out == 0 then
        return empty_array()
    end
    return out
end

local function snapshot_fluid(p)
    local totals, order = {}, {}
    for _, tank in ipairs(p.tanks()) do
        local name = tank and tank.name
        local amount = tank and tank.amount or 0
        if name and amount > 0 then
            if not totals[name] then
                order[#order + 1] = name
            end
            totals[name] = (totals[name] or 0) + amount
        end
    end
    local out = {}
    for _, name in ipairs(order) do
        out[#out + 1] = { item = name, amount = totals[name] }
    end
    if #out == 0 then
        return empty_array()
    end
    return out
end

--- Push up to `limit` of `item` out of the buffer into the node's own storage.
local function move_items_out(p, storage, item, limit)
    local moved = 0
    for slot, info in pairs(p.list()) do
        if moved >= limit then
            break
        end
        if info and info.name == item then
            local want = math.min(info.count or 0, limit - moved)
            local n = p.pushItems(storage, slot, want)
            moved = moved + (n or 0)
        end
    end
    return moved
end

--- Pull up to `limit` of `item` from the node's own storage into the buffer.
local function move_items_in(p, storage, item, limit)
    local source = peripheral.wrap(storage)
    local moved = 0
    for slot, info in pairs(source.list()) do
        if moved >= limit then
            break
        end
        if info and info.name == item then
            local want = math.min(info.count or 0, limit - moved)
            local n = p.pullItems(storage, slot, want)
            moved = moved + (n or 0)
        end
    end
    return moved
end

local function move_fluid_out(p, storage, fluid, limit)
    local moved = 0
    for index, tank in ipairs(p.tanks()) do
        if moved >= limit then
            break
        end
        if tank and tank.name == fluid and (tank.amount or 0) > 0 then
            local n = p.pushFluid(storage, index, math.min(tank.amount, limit - moved))
            moved = moved + (n or 0)
        end
    end
    return moved
end

local function move_fluid_in(p, storage, fluid, limit)
    local source = peripheral.wrap(storage)
    local moved = 0
    for index, tank in ipairs(source.tanks()) do
        if moved >= limit then
            break
        end
        if tank and tank.name == fluid and (tank.amount or 0) > 0 then
            local n = p.pullFluid(storage, index, math.min(tank.amount, limit - moved))
            moved = moved + (n or 0)
        end
    end
    return moved
end

local function count_in(storage, item, kind)
    local p = peripheral.wrap(storage)
    if not p then
        return 0
    end
    local total = 0
    if kind == "item" then
        for _, info in pairs(p.list()) do
            if info and info.name == item then
                total = total + (info.count or 0)
            end
        end
    else
        for _, tank in ipairs(p.tanks()) do
            if tank and tank.name == item then
                total = total + (tank.amount or 0)
            end
        end
    end
    return total
end

local function decode(text)
    local ok, value, err = pcall(textutils.unserializeJSON, text)
    if not ok then
        return nil, tostring(value)
    end
    if value == nil then
        return nil, tostring(err or "invalid JSON")
    end
    return value
end

-- ----------------------------------------------------------------------- construct

--- Create a node. Nothing touches the world or the network until node:start().
---
--- @tparam table config
---   id            unique name for this computer (required)
---   url           server base URL, e.g. "http://192.168.1.50:8000". Optional: the copy
---                 the server serves already carries it. Required only when running the
---                 repository copy of this file.
---   token         the server's FACTORY_API_KEY. Optional, same as url.
---   itemStorage   peripheral name of the chest this node uses (optional: inferred
---                 when exactly one non-transmitter inventory is attached)
---   fluidStorage  likewise for a tank
---   label         free-form description shown in the admin CLI (optional)
---   log           function(message); defaults to print("[factory] " .. message)
function M.new(config)
    assert(type(config) == "table", "factory.new expects a table")
    assert(type(config.id) == "string" and #config.id > 0, "factory.new: id is required")

    local defaults = type(SERVER_DEFAULTS) == "table" and SERVER_DEFAULTS or {}
    local url = config.url
    if type(url) ~= "string" or #url == 0 then
        url = defaults.url
    end
    local token = config.token
    if type(token) ~= "string" or #token == 0 then
        token = defaults.token
    end
    assert(type(url) == "string" and #url > 0,
        "factory.new: url is required (the served factory.lua carries it; the repo copy does not)")
    assert(type(token) == "string" and #token > 0,
        "factory.new: token is required (the served factory.lua carries it; the repo copy does not)")

    return setmetatable({
        id = config.id,
        url = trim(url),
        token = token,
        label = config.label,
        itemStorage = config.itemStorage,
        fluidStorage = config.fluidStorage,
        log = config.log or default_log,
        ports = {},
        null = nil,
        started = false,
    }, Node)
end

-- ------------------------------------------------------------------------- network

--- POST JSON to the server. Returns the decoded body, or nil, message, status.
function Node:post(path, payload)
    local headers = { ["X-API-Key"] = self.token, ["Content-Type"] = "application/json" }
    local ok, response, err = pcall(http.post, self.url .. path, textutils.serializeJSON(payload), headers)
    if not ok then
        return nil, "http.post failed: " .. tostring(response)
    end
    if not response then
        return nil, "request failed: " .. tostring(err)
    end
    local code = response.getResponseCode()
    local body = response.readAll()
    response.close()

    local decoded, decode_err = decode(body)
    if code ~= 200 then
        local detail = body
        if type(decoded) == "table" and decoded.detail ~= nil then
            detail = tostring(decoded.detail)
        end
        return nil, ("server returned %d: %s"):format(code, detail), code
    end
    if decoded == nil then
        return nil, "could not decode response: " .. tostring(decode_err), code
    end
    return decoded
end

--- GET a path. Returns the decoded body, or nil, message, status.
function Node:get(path)
    local headers = { ["X-API-Key"] = self.token }
    local ok, response, err = pcall(http.get, self.url .. path, headers)
    if not ok then
        return nil, "http.get failed: " .. tostring(response)
    end
    if not response then
        return nil, "request failed: " .. tostring(err)
    end
    local code = response.getResponseCode()
    local body = response.readAll()
    response.close()
    local decoded, decode_err = decode(body)
    if code ~= 200 then
        local detail = body
        if type(decoded) == "table" and decoded.detail ~= nil then
            detail = tostring(decoded.detail)
        end
        return nil, ("server returned %d: %s"):format(code, detail), code
    end
    if decoded == nil then
        return nil, "could not decode response: " .. tostring(decode_err), code
    end
    return decoded
end

--- Like Node:post, but raises on failure.
function Node:call(path, payload)
    local response, err = self:post(path, payload)
    if not response then
        error(err, 0)
    end
    return response
end

-- --------------------------------------------------------------------------- ports

--- Find the transmitters attached to this computer. Energy transmitters are skipped:
--- they are a live rotational link, not a buffer.
function Node:discover()
    local ports = {}
    for _, name in ipairs(peripheral.getNames()) do
        if is_transmitter(name) then
            local p = peripheral.wrap(name)
            local kind = port_kind(p)
            if kind == "other" then
                self.log(("ignoring %s: not an item or fluid buffer"):format(name))
            else
                ports[#ports + 1] = { name = name, kind = kind, p = p, busy = false }
            end
        end
    end
    if #ports == 0 then
        error(("no ender transmitter attached to computer %d"):format(os.getComputerID()), 0)
    end
    self.ports = ports
    return ports
end

--- Name of the chest (or tank) this node moves items to and from.
function Node:storage(kind)
    local configured = kind == "item" and self.itemStorage or self.fluidStorage
    if configured then
        if is_transmitter(configured) then
            error(("%sStorage = %q is an ender transmitter, not a chest or tank"):format(kind, configured), 0)
        end
        return configured
    end

    local wanted = kind == "item" and "inventory" or "fluid_storage"
    local found = {}
    for _, name in ipairs(peripheral.getNames()) do
        -- transmitters also report as inventory/fluid_storage; they are not storage
        if peripheral.hasType(name, wanted) and not is_transmitter(name) then
            found[#found + 1] = name
        end
    end
    if #found == 1 then
        return found[1]
    end
    if #found == 0 then
        error(("no %s peripheral; set %sStorage in factory.new{...}"):format(kind, kind), 0)
    end
    error(
        ("%d %s peripherals (%s); set %sStorage in factory.new{...}"):format(
            #found, kind, table.concat(found, ", "), kind
        ),
        0
    )
end

function Node:dial(port, channel, password)
    port.p.setChannel(channel)
    port.p.setPassword(password)
end

--- Put a port back on the null address. Every idle transmitter should sit there: a
--- null buffer is never allocated, so a hopper pushing into an idle transmitter drops
--- its items into a mailbox nobody reads, which is the visible "this is not wired up"
--- state rather than a surprise deposit into a live bin.
function Node:dialNull(port)
    if self.null then
        self:dial(port, self.null.channel, self.null.password)
    end
end

--- Park every port on the null address.
function Node:idle()
    for _, port in ipairs(self.ports) do
        self:dialNull(port)
    end
end

function Node:tryAcquire(kind)
    for _, port in ipairs(self.ports) do
        if port.kind == kind and not port.busy then
            port.busy = true
            return port
        end
    end
    return nil
end

function Node:acquire(kind)
    local port = self:tryAcquire(kind)
    if port then
        return port
    end
    local any = false
    for _, p in ipairs(self.ports) do
        if p.kind == kind then
            any = true
        end
    end
    if not any then
        error(("this node has no %s port (transmitter)"):format(kind), 0)
    end
    for _ = 1, PORT_WAIT_ATTEMPTS do
        sleep(PORT_WAIT_DELAY)
        port = self:tryAcquire(kind)
        if port then
            return port
        end
    end
    error(("timed out waiting for a free %s port"):format(kind), 0)
end

function Node:release(port)
    port.busy = false
end

-- ------------------------------------------------------------------------- lifecycle

--- Attach to the server: find the ports, register, park them on the null address and
--- run any audits the server has queued. Retries briefly if the server is down.
function Node:start()
    assert(http, "the http API is disabled on this computer")
    self:discover()

    local payload = {
        node = self.id,
        label = self.label,
        protocol = M.PROTOCOL,
        ports = {},
    }
    for _, port in ipairs(self.ports) do
        payload.ports[#payload.ports + 1] = { name = port.name, kind = port.kind }
    end

    local response, err, code
    for attempt = 1, START_ATTEMPTS do
        response, err, code = self:post("/api/hello", payload)
        if response then
            break
        end
        if code and code >= 400 and code < 500 then
            error(err, 0) -- a 4xx will not fix itself by retrying
        end
        if attempt < START_ATTEMPTS then
            self.log(("server unreachable (%s), retrying"):format(tostring(err)))
            sleep(START_DELAY)
        end
    end
    if not response then
        error("could not reach the factory server: " .. tostring(err), 0)
    end
    if response.protocol ~= M.PROTOCOL then
        error(
            ("protocol mismatch: this library speaks %d, the server speaks %s; re-fetch factory.lua")
                :format(M.PROTOCOL, tostring(response.protocol)),
            0
        )
    end

    self.null = response.null
    assert(self.null and self.null.channel and self.null.password, "server did not return a null address")
    self.started = true

    self:idle()
    self:runAudits(response.audits)
    self.log(("node %s online with %d port(s)"):format(self.id, #self.ports))
    return self
end

--- Tell the server this node is alive and pick up any audits. Cheap; call it from an
--- idle loop so a quiet node still shows up as connected.
function Node:heartbeat()
    assert(self.started, "call node:start() first")
    local response = self:call("/api/heartbeat", { node = self.id })
    self:runAudits(response.audits)
    return true
end

--- Read the bin at channel/password while dialled to it; wraps an audit.
function Node:runAudits(audits)
    if audits == nil or #audits == 0 then
        return
    end
    for _, audit in ipairs(audits) do
        local port = self:tryAcquire(audit.kind)
        if not port then
            -- no free port of that kind right now; the server re-issues the audit later
            self.log(("deferring audit of channel %s: no free %s port"):format(tostring(audit.channel), tostring(audit.kind)))
        else
            local ok, contents = pcall(function()
                self:dial(port, audit.channel, audit.password)
                if audit.kind == "item" then
                    return snapshot_items(port.p)
                end
                return snapshot_fluid(port.p)
            end)
            self:dialNull(port)
            self:release(port)
            if ok then
                local sent, err = self:post("/api/audit", {
                    node = self.id,
                    kind = audit.kind,
                    channel = audit.channel,
                    password = audit.password,
                    contents = contents,
                })
                if not sent then
                    self.log(("audit of channel %s not accepted: %s"):format(tostring(audit.channel), tostring(err)))
                end
            else
                self.log(("audit of channel %s failed: %s"):format(tostring(audit.channel), tostring(contents)))
            end
        end
    end
end

-- -------------------------------------------------------------------------- moving

--- One reservation, start to finish: ask, dial, move, report.
function Node:exchange(op, kind, item, count)
    assert(self.started, "call node:start() before taking or storing")
    assert(type(item) == "string" and #item > 0, "item must be a non-empty string")
    count = math.floor(tonumber(count) or 0)
    if count <= 0 then
        return 0
    end

    local storage = self:storage(kind)
    if op == "store" then
        -- only ask for what is actually in the chest, so the server never reserves
        -- room for items that are not there
        count = math.min(count, count_in(storage, item, kind))
        if count <= 0 then
            return 0
        end
    end

    local move
    if op == "take" then
        move = kind == "item" and move_items_out or move_fluid_out
    else
        move = kind == "item" and move_items_in or move_fluid_in
    end
    local snapshot = kind == "item" and snapshot_items or snapshot_fluid

    local total = 0
    local remaining = count
    while remaining > 0 do
        local response = self:call("/api/" .. op, {
            node = self.id,
            kind = kind,
            item = item,
            count = remaining,
        })
        self:runAudits(response.audits)

        local grant = response.grant
        if grant == nil then
            break -- nothing to take, or nowhere to put it
        end

        local port = self:acquire(kind)
        local moved, contents = 0, nil
        local ok, err = pcall(function()
            self:dial(port, grant.channel, grant.password)
            moved = move(port.p, storage, item, grant.qty)
            contents = snapshot(port.p)
        end)
        -- whatever happened, the transmitter must not stay dialled to a live bin
        self:dialNull(port)
        self:release(port)

        if not ok then
            -- close the reservation so the ledger does not wait out the TTL
            pcall(self.call, self, "/api/done", {
                node = self.id,
                transfer = grant.transfer,
                moved = moved,
                contents = nil,
                blocked = false,
            })
            error(err, 0)
        end

        -- "blocked" means the bin would not take (or give) any more of this item
        local blocked = moved < grant.qty
        self:call("/api/done", {
            node = self.id,
            transfer = grant.transfer,
            moved = moved,
            contents = contents,
            blocked = blocked and op == "store",
        })

        total = total + moved
        remaining = remaining - moved
        if blocked then
            break
        end
    end

    return total
end

--- Take up to `count` of `item` out of the factory into this node's storage.
--- Returns the number actually moved, which may be less than asked (or zero).
function Node:take(item, count)
    return self:exchange("take", "item", item, count)
end

--- Store up to `count` of `item` from this node's storage into the factory.
--- Returns the number actually moved.
function Node:store(item, count)
    return self:exchange("store", "item", item, count)
end

--- Fluid versions: amounts are in mB (a bottle is 1000 mB).
function Node:takeFluid(fluid, amount)
    return self:exchange("take", "fluid", fluid, amount)
end

function Node:storeFluid(fluid, amount)
    return self:exchange("store", "fluid", fluid, amount)
end

--- How much of `item` the factory could hand out right now (a read, no reservation).
function Node:available(item, kind)
    local response, err = self:get(("/api/stock?kind=%s&item=%s"):format(kind or "item", item))
    if not response then
        error(err, 0)
    end
    return response.available or 0
end

return M
