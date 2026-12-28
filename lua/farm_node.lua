--- farm_node.lua -- an example producer node: a farm that pushes its output into the factory.
---
--- Copy this to the computer as /node.lua (the name bootstrap.lua runs by default) and
--- edit CONFIG. Needs /factory.lua beside it, which bootstrap.lua fetches.
---
--- The loop is deliberately dumb: look in the chest, hand over up to `batch` of the
--- item, go back to sleep. Two things make that safe:
---
---   * node:store() asks the server how much room there is before touching a
---     transmitter, and returns what it actually moved, so an overfull factory costs
---     this loop nothing but a wasted pass.
---   * between passes every transmitter is parked on the null address, so a hopper
---     still pushing into the block while the program sleeps drops its items into a
---     mailbox nobody reads. Nothing lands in the ledger by accident.

local factory = require("factory")

local CONFIG = {
    -- Unique per computer. Changing it makes the server see a new node.
    id = "iron-farm",
    label = "iron farm, north wall",

    -- The same server URL and API key as bootstrap.lua.
    url = "http://192.168.1.50:8000",
    token = "PASTE_YOUR_FACTORY_API_KEY_HERE",

    item = "minecraft:iron_ingot",
    itemStorage = "right",  -- the chest the farm drops into

    batch = 128,            -- most one pass will send
    interval = 2,           -- seconds between passes
    verbose = true,
}

local node = factory.new{
    id = CONFIG.id,
    label = CONFIG.label,
    url = CONFIG.url,
    token = CONFIG.token,
    itemStorage = CONFIG.itemStorage,
    log = function(message)
        if CONFIG.verbose then
            print("[node] " .. message)
        end
    end,
}

node:start()

local chest = peripheral.wrap(CONFIG.itemStorage)
assert(chest and chest.list, ("%s is not an inventory"):format(CONFIG.itemStorage))

local function count_in_chest(item)
    local total = 0
    for _, info in pairs(chest.list()) do
        if info and info.name == item then
            total = total + (info.count or 0)
        end
    end
    return total
end

local function status(message)
    print(("[%s] %s"):format(os.date("%H:%M:%S"), message))
end

local pass = 0
while true do
    pass = pass + 1
    local ok, err = pcall(function()
        local waiting = count_in_chest(CONFIG.item)
        if waiting > 0 then
            local moved = node:store(CONFIG.item, math.min(waiting, CONFIG.batch))
            if moved > 0 then
                status(("stored %d %s (chest: %d)"):format(moved, CONFIG.item, waiting - moved))
            else
                -- Nothing moved: the factory has no room, or no bin for this item yet.
                status(("no room for %s right now; %d waiting"):format(CONFIG.item, waiting))
            end
        elseif pass % 15 == 0 then
            -- quiet pass: tell the server we are alive and take any audit it has for us
            node:heartbeat()
            status(("idle; factory holds %d %s"):format(node:available(CONFIG.item), CONFIG.item))
        end
    end)
    if not ok then
        -- A network hiccup or a broken transmitter should not stop the farm. The node
        -- library has already put the transmitter back on the null address.
        status("error: " .. tostring(err))
    end
    sleep(CONFIG.interval)
end
