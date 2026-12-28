--- fakecc.lua -- the parts of CC:Tweaked that factory.lua touches, faked.
---
--- Driven by tests/test_lua.py: a Lua 5.4 runtime (lupa) with a small world model
--- behind `peripheral`, `textutils` and `http`. No Minecraft, no sockets.
---
--- The buffer rules mirror the mod (see docs/architecture.md):
---   * an item transmitter is a 9-slot buffer, 64 per slot (or the item's stack limit)
---   * a fluid transmitter is a 1000 mB tank that holds one fluid
---   * a buffer is keyed by (channel, password) and lives in world.bins, so it
---     survives a node changing what it is dialled to, exactly like the mod's
---     per-address Inventories map

local fake = {}

-- ---------------------------------------------------------------------- JSON, CC-style

local empty_array = setmetatable({}, { __tostring = function() return "[]" end })
fake.empty_json_array = empty_array

local escapes = {
    ['"'] = '\\"', ["\\"] = "\\\\", ["\b"] = "\\b", ["\f"] = "\\f",
    ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t",
}

local function quote(s)
    return '"' .. (s:gsub('[%c"\\]', function(c)
        return escapes[c] or string.format("\\u%04x", string.byte(c))
    end)) .. '"'
end

local function encode(value)
    local kind = type(value)
    if kind == "boolean" then return tostring(value) end
    if kind == "number" then
        if value == math.floor(value) and math.abs(value) < 1e15 then
            return string.format("%d", value)
        end
        return string.format("%.14g", value)
    end
    if kind == "string" then return quote(value) end
    if kind == "table" then
        if value == empty_array then return "[]" end
        local count, n = 0, #value
        for _ in pairs(value) do count = count + 1 end
        if count == 0 then return "{}" end -- CC: an empty table is an object, not an array
        local parts = {}
        if n == count then
            for i = 1, n do parts[i] = encode(value[i]) end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        for k, v in pairs(value) do
            parts[#parts + 1] = quote(tostring(k)) .. ":" .. encode(v)
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    error("cannot serialise " .. kind)
end

local function decode(text)
    local pos = 1
    local parse
    local function skip()
        pos = text:find("[^ \t\r\n]", pos) or (#text + 1)
    end
    local function parse_string()
        pos = pos + 1
        local out = {}
        local map = { ['"'] = '"', ["\\"] = "\\", ["/"] = "/", b = "\b", f = "\f", n = "\n", r = "\r", t = "\t" }
        while true do
            local c = text:sub(pos, pos)
            if c == "" then error("unterminated string") end
            if c == '"' then
                pos = pos + 1
                break
            elseif c == "\\" then
                local n = text:sub(pos + 1, pos + 1)
                if map[n] then
                    out[#out + 1] = map[n]
                    pos = pos + 2
                elseif n == "u" then
                    out[#out + 1] = utf8.char(tonumber(text:sub(pos + 2, pos + 5), 16))
                    pos = pos + 6
                else
                    error("bad escape")
                end
            else
                out[#out + 1] = c
                pos = pos + 1
            end
        end
        return table.concat(out)
    end
    local function parse_number()
        local _, e = text:find("^-?%d+%.?%d*[eE]?[+-]?%d*", pos)
        local value = tonumber(text:sub(pos, e))
        pos = e + 1
        return value
    end
    parse = function()
        skip()
        local c = text:sub(pos, pos)
        if c == "{" then
            pos = pos + 1
            local obj = {}
            skip()
            if text:sub(pos, pos) == "}" then
                pos = pos + 1
                return obj
            end
            while true do
                skip()
                local key = parse_string()
                skip()
                pos = pos + 1
                obj[key] = parse()
                skip()
                local d = text:sub(pos, pos)
                pos = pos + 1
                if d == "}" then return obj end
                if d ~= "," then error("expected , or }") end
            end
        elseif c == "[" then
            pos = pos + 1
            local arr = {}
            skip()
            if text:sub(pos, pos) == "]" then
                pos = pos + 1
                return arr
            end
            while true do
                arr[#arr + 1] = parse()
                skip()
                local d = text:sub(pos, pos)
                pos = pos + 1
                if d == "]" then return arr end
                if d ~= "," then error("expected , or ]") end
            end
        elseif c == '"' then
            return parse_string()
        elseif text:sub(pos, pos + 3) == "true" then
            pos = pos + 4
            return true
        elseif text:sub(pos, pos + 4) == "false" then
            pos = pos + 5
            return false
        elseif text:sub(pos, pos + 3) == "null" then
            pos = pos + 4
            return nil
        end
        return parse_number()
    end
    local ok, value = pcall(parse)
    if not ok then return nil, tostring(value) end
    return value
end

-- --------------------------------------------------------------- inventories

local function new_items(size)
    return { kind = "item", size = size, slots = {} }
end

local function new_tank(capacity)
    return { kind = "fluid", capacity = capacity or 1000, fluid = nil, amount = 0 }
end

local function limit_of(world, name)
    return world.stack_limits[name] or 64
end

local function insert_items(world, inv, name, count)
    local limit = limit_of(world, name)
    local inserted = 0
    for i = 1, inv.size do
        local slot = inv.slots[i]
        if slot and slot.name == name and slot.count < limit then
            local n = math.min(limit - slot.count, count - inserted)
            slot.count = slot.count + n
            inserted = inserted + n
            if inserted >= count then return inserted end
        end
    end
    for i = 1, inv.size do
        if not inv.slots[i] then
            local n = math.min(limit, count - inserted)
            inv.slots[i] = { name = name, count = n }
            inserted = inserted + n
            if inserted >= count then return inserted end
        end
    end
    return inserted
end

local function remove_items(world, inv, name, count)
    local removed = 0
    for i = 1, inv.size do
        local slot = inv.slots[i]
        if slot and slot.name == name then
            local n = math.min(slot.count, count - removed)
            slot.count = slot.count - n
            removed = removed + n
            if slot.count <= 0 then inv.slots[i] = nil end
            if removed >= count then break end
        end
    end
    return removed
end

local function list_items(inv)
    local out = {}
    for i, slot in pairs(inv.slots) do
        out[i] = { name = slot.name, count = slot.count }
    end
    return out
end

-- ------------------------------------------------------------------- the world

local World = {}
World.__index = World

function fake.new_world()
    return setmetatable({
        peripherals = {},   -- name -> peripheral object
        types = {},         -- name -> "item"|"fluid"|"energy"|"chest"|"tank"
        storage = {},       -- name -> inventory/tank behind a chest or tank peripheral
        bins = {},          -- "channel|password" -> inventory/tank (the mod's saved data)
        stack_limits = {},
        fail_next_request = false,
        explode_on_move = false,
        requests = 0,
    }, World)
end

function World:bin(channel, password, kind)
    local key = tostring(channel) .. "|" .. tostring(password)
    local inv = self.bins[key]
    if inv == nil then
        -- the mod creates an entry the first time a transmitter resolves an address
        inv = kind == "fluid" and new_tank() or new_items(9)
        self.bins[key] = inv
    end
    return inv
end

local function chest_peripheral(world, inv)
    local p = {}
    function p.list() return list_items(inv) end
    function p.size() return inv.size end
    function p.getItemDetail(slot)
        local s = inv.slots[slot]
        if s then return { name = s.name, count = s.count, maxCount = limit_of(world, s.name) } end
    end
    return p
end

local function tank_peripheral(world, tank)
    local p = {}
    function p.tanks()
        if tank.fluid and tank.amount > 0 then
            return { { name = tank.fluid, amount = tank.amount, capacity = tank.capacity } }
        end
        return { { capacity = tank.capacity } }
    end
    function p.getTankCapacity() return tank.capacity end
    return p
end

local function item_transmitter(world)
    local state = { channel = 0, password = "" }
    local p = {}
    local function buffer() return world:bin(state.channel, state.password, "item") end

    function p.setChannel(channel) state.channel = channel end
    function p.setPassword(password) state.password = password end
    function p.getChannel() return state.channel end
    function p.getPassword() return state.password end
    function p.getDistance() return 1 end
    function p.list() return list_items(buffer()) end
    function p.size() return 9 end
    function p.getBuffered() return buffer().slots[1] or nil end
    function p.isBufferEmpty()
        for _ in pairs(buffer().slots) do return false end
        return true
    end
    function p.pushItems(to, fromSlot, limit)
        if world.explode_on_move then error("simulated peripheral failure") end
        local inv = buffer()
        local dest = world.storage[to]
        local slot = inv.slots[fromSlot]
        if not slot or not dest then return 0 end
        local want = math.min(limit or slot.count, slot.count)
        local moved = insert_items(world, dest, slot.name, want)
        slot.count = slot.count - moved
        if slot.count <= 0 then inv.slots[fromSlot] = nil end
        return moved
    end
    function p.pullItems(from, fromSlot, limit)
        if world.explode_on_move then error("simulated peripheral failure") end
        local inv = buffer()
        local src = world.storage[from]
        local slot = src and src.slots[fromSlot]
        if not slot then return 0 end
        local want = math.min(limit or slot.count, slot.count)
        local moved = insert_items(world, inv, slot.name, want)
        slot.count = slot.count - moved
        if slot.count <= 0 then src.slots[fromSlot] = nil end
        return moved
    end
    return p
end

local function fluid_transmitter(world)
    local state = { channel = 0, password = "" }
    local p = {}
    local function buffer() return world:bin(state.channel, state.password, "fluid") end

    function p.setChannel(channel) state.channel = channel end
    function p.setPassword(password) state.password = password end
    function p.getChannel() return state.channel end
    function p.getPassword() return state.password end
    function p.tanks()
        local b = buffer()
        if b.fluid and b.amount > 0 then
            return { { name = b.fluid, amount = b.amount, capacity = b.capacity } }
        end
        return { { capacity = b.capacity } }
    end
    function p.pushFluid(to, _, limit)
        if world.explode_on_move then error("simulated peripheral failure") end
        local b = buffer()
        local dest = world.storage[to]
        if not b.fluid or b.amount <= 0 or not dest then return 0 end
        local room = dest.capacity - dest.amount
        if dest.fluid and dest.fluid ~= b.fluid then room = 0 end
        local moved = math.min(math.min(limit or b.amount, b.amount), room)
        if moved > 0 then
            dest.fluid = b.fluid
            dest.amount = dest.amount + moved
            b.amount = b.amount - moved
        end
        return moved
    end
    function p.pullFluid(from, _, limit)
        if world.explode_on_move then error("simulated peripheral failure") end
        local b = buffer()
        local src = world.storage[from]
        if not src or not src.fluid or src.amount <= 0 then return 0 end
        local room = b.capacity - b.amount
        if b.fluid and b.fluid ~= src.fluid then room = 0 end
        local moved = math.min(math.min(limit or src.amount, src.amount), room)
        if moved > 0 then
            b.fluid = src.fluid
            b.amount = b.amount + moved
            src.amount = src.amount - moved
        end
        return moved
    end
    return p
end

function World:attach_chest(name)
    local inv = new_items(27)
    self.storage[name] = inv
    self.types[name] = "chest"
    self.peripherals[name] = chest_peripheral(self, inv)
    return inv
end

function World:attach_tank(name, capacity)
    local tank = new_tank(capacity)
    self.storage[name] = tank
    self.types[name] = "tank"
    self.peripherals[name] = tank_peripheral(self, tank)
    return tank
end

function World:attach_transmitter(name, kind)
    self.types[name] = kind or "item"
    if self.types[name] == "fluid" then
        self.peripherals[name] = fluid_transmitter(self)
    else
        self.peripherals[name] = item_transmitter(self)
    end
    return self.peripherals[name]
end

--- Put items into a chest by name, as a hopper would.
function World:fill(name, item, count)
    return insert_items(self, self.storage[name], item, count)
end

--- How many of an item a chest holds.
function World:count(name, item)
    local inv = self.storage[name]
    local total = 0
    for i = 1, inv.size do
        local slot = inv.slots[i]
        if slot and slot.name == item then total = total + slot.count end
    end
    return total
end

function World:empty(name)
    local inv = self.storage[name]
    inv.slots = {}
end

--- Empty a buffer by address, behind the ledger's back.
function World:wreck(channel, password)
    self.bins[tostring(channel) .. "|" .. tostring(password)] = new_items(9)
end

-- ----------------------------------------------------------------- interface

--- Install the CC globals into the Lua state.
--- `transport(method, url, body, key)` is a Python function returning (code, text).
function fake.install(world, transport)
    local function request(method, url, body, key)
        world.requests = world.requests + 1
        if world.fail_next_request then
            world.fail_next_request = false
            return nil, "simulated connection failure"
        end
        local code, text = transport(method, url, body, key)
        if not code then return nil, text end
        return {
            getResponseCode = function() return code end,
            readAll = function() return text end,
            close = function() end,
        }
    end

    _G.http = {
        post = function(url, body, headers)
            return request("POST", url, body, headers and headers["X-API-Key"] or "")
        end,
        get = function(url, headers)
            return request("GET", url, nil, headers and headers["X-API-Key"] or "")
        end,
    }

    _G.textutils = {
        serializeJSON = encode,
        unserializeJSON = decode,
        empty_json_array = empty_array,
    }

    _G.peripheral = {
        getNames = function()
            local names = {}
            for name in pairs(world.peripherals) do names[#names + 1] = name end
            table.sort(names)
            return names
        end,
        wrap = function(name) return world.peripherals[name] end,
        isPresent = function(name) return world.peripherals[name] ~= nil end,
        hasType = function(name, kind)
            local actual = world.types[name]
            if actual == nil then return false end
            if kind == "ender_transmitter" then
                return actual == "item" or actual == "fluid" or actual == "energy"
            elseif kind == "inventory" then
                return actual == "item" or actual == "chest"
            elseif kind == "fluid_storage" then
                return actual == "fluid" or actual == "tank"
            end
            return actual == kind
        end,
    }

    os.getComputerID = function() return 42 end
    return world
end

return fake
