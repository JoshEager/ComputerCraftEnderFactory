--- node_test.lua -- drives factory.lua through a full store/take/error/audit cycle.
---
--- Run by tests/test_lua.py, which supplies FAKECC_SOURCE, FACTORY_SOURCE and
--- TRANSPORT (a Python function that speaks to the real FastAPI app). Every check
--- raises on failure with a message, so a failure names the step it broke in.

local fake = assert(load(FAKECC_SOURCE, "fakecc.lua"))()
local factory = assert(load(FACTORY_SOURCE, "factory.lua"))()

local IRON = "minecraft:iron_ingot"
local SWORD = "minecraft:iron_sword"
local WATER = "minecraft:water"
local TOKEN = "test-key-0123456789abcdef"

local world = fake.new_world()
fake.install(world, function(method, url, body, key) return TRANSPORT(method, url, body, key) end)

local checks = {}
local function check(condition, message)
    if not condition then
        error("CHECK FAILED: " .. message, 0)
    end
    checks[#checks + 1] = message
end

local log = {}
local node = factory.new{
    id = "test-node",
    url = "http://server/",
    token = TOKEN,
    itemStorage = "right",
    log = function(message) log[#log + 1] = message end,
}

local chest = world:attach_chest("right")
local top = world:attach_transmitter("top", "item")

-- ------------------------------------------------------------------------ startup

node:start()
check(top.getPassword() == "null", "start parks the port on the null address")
check(top.getChannel() == NULL_CHANNEL, "the null address uses the server's channel")

-- ------------------------------------------------------------------------- store

world:fill("right", IRON, 200)
local moved = node:store(IRON, 100)
check(moved == 100, "store moves what the ledger granted")
check(world:count("right", IRON) == 100, "the chest keeps the rest")
check(top.getPassword() == "null", "the port is back on null after a store")
check(node:available(IRON) == 100, "the ledger holds the stored iron")

-- -------------------------------------------------------------------------- take

moved = node:take(IRON, 40)
check(moved == 40, "take moves the granted amount back out of the bin")
check(world:count("right", IRON) == 140, "it lands in this node's chest")
check(node:available(IRON) == 60, "the ledger holds 60 iron now")
check(top.getPassword() == "null", "the port is back on null after a take")

moved = node:take(IRON, 100)
check(moved == 60, "a take is capped by what the factory has")
check(node:available(IRON) == 0, "the ledger is empty")

-- Unstackables: a 9-slot bin holds nine swords, not 576. The node reports the
-- shortfall, the server learns the cap, and the next store goes to a fresh bin.
world:empty("right")
world.stack_limits[SWORD] = 1
world:fill("right", SWORD, 27)
local first = node:store(SWORD, 27)
check(first == 9, "a sword bin holds 9")
local second = node:store(SWORD, 18)
check(second == 9, "a second sword store gets its own bin")
local third = node:store(SWORD, 9)
check(third == 9, "a third too")
check(world:count("right", SWORD) == 0, "the chest is empty")
local before = world.requests
check(node:store(SWORD, 9) == 0, "storing what is not in the chest moves nothing")
check(world.requests == before, "and asks the server for nothing")

-- --------------------------------------------------------------- failure handling

world:fill("right", IRON, 10)
world.explode_on_move = true
local ok, err = pcall(node.store, node, IRON, 10)
world.explode_on_move = false
check(not ok, "a peripheral error reaches the caller")
check(tostring(err):find("simulated peripheral failure", 1, true), "with the peripheral's message")
check(top.getPassword() == "null", "the port is on null even though the move failed")

world.fail_next_request = true
ok, err = pcall(node.take, node, IRON, 5)
check(not ok, "an unreachable server reaches the caller")
check(tostring(err):find("request failed", 1, true), "as a request failure")
check(top.getPassword() == "null", "the port is on null after a failed request")

-- -------------------------------------------------------------------- the audit path

-- A reservation nobody reports: the TTL runs out, the server asks for an audit, the
-- node reads the bin for real, and the ledger takes the truth.
world:fill("right", IRON, 60)
node:store(IRON, 60)
check(node:available(IRON) == 60, "60 iron in the bin")

local grant = node:call("/api/take", { node = "ghost", kind = "item", item = IRON, count = 60 })
check(grant.grant ~= nil and grant.grant.qty == 60, "a ghost node reserves the 60 iron")
check(node:available(IRON) == 0, "the reservation is not available to anyone else")

world:wreck(grant.grant.channel, grant.grant.password) -- the items vanish behind the ledger's back
sleep(SLEEP_PAST_TTL)
node:heartbeat()
check(node:available(IRON) == 0, "the audit corrected the ledger to what the bin really holds")

-- ------------------------------------------------------------------------- fluid

local tank = world:attach_tank("left")
world:attach_transmitter("bottom", "fluid")
local fluid_node = factory.new{
    id = "fluid-node",
    url = "http://server",
    token = TOKEN,
    fluidStorage = "left",
    log = function(message) log[#log + 1] = message end,
}
fluid_node:start()
world.storage["left"].fluid = WATER
world.storage["left"].amount = 1000
check(fluid_node:storeFluid(WATER, 1000) == 1000, "a fluid bin holds 1000 mB")
check(world.storage["left"].amount == 0, "the tank is drained")
check(fluid_node:takeFluid(WATER, 400) == 400, "and gives some back")
check(world.storage["left"].amount == 400, "into this node's tank")

_G.CHECKS = checks
_G.LOG = log
return #checks
