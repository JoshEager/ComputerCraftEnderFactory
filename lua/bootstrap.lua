--- bootstrap.lua -- the one file you configure by hand on a ComputerCraft computer.
---
--- Install it as /startup.lua and edit CONFIG. On every boot it
---
---   1. fetches the current node library from the server into /factory.lua (so a
---      protocol change is a redeploy plus a `reboot`, never an edit on the computer),
---   2. runs the node program, and
---   3. restarts the node program if it crashes, after a pause.
---
--- The API key lives in CONFIG below. It is the same value as the server's
--- FACTORY_API_KEY in .env, and this file is the only place on the computer you type it:
--- the library it fetches comes back with the server's url and key already baked into
--- its SERVER_DEFAULTS, so node programs need neither.

local CONFIG = {
    -- Where the factory server listens, no trailing slash needed.
    url = "http://192.168.1.50:8000",

    -- The server's FACTORY_API_KEY. Anyone who can read this computer can read it, here
    -- and in the /factory.lua this fetches, which the server fills in with the same key.
    token = "PASTE_YOUR_FACTORY_API_KEY_HERE",

    -- The node program to run. This file is yours to edit; bootstrap only fetches
    -- the library.
    program = "node.lua",

    -- Where the fetched library is written. require("factory") finds it in the
    -- current directory, which is "/" for a startup program.
    library = "factory.lua",
}

local LIBRARY_URL = "/lua/factory.lua"
local RESTART_DELAY = 5

local function log(message)
    print("[bootstrap] " .. message)
end

local function fetch(path)
    local response, err = http.get(CONFIG.url:gsub("/+$", "") .. path, { ["X-API-Key"] = CONFIG.token })
    if not response then
        return nil, tostring(err)
    end
    local code = response.getResponseCode()
    local body = response.readAll()
    response.close()
    if code == 401 then
        return nil, "the API key was refused (HTTP 401); check CONFIG.token"
    elseif code ~= 200 then
        return nil, ("HTTP %d: %s"):format(code, tostring(body):sub(1, 200))
    end
    return body
end

--- Fetch the library and write it over the local copy if it changed.
--- Returns true if the file on disk is usable (fresh or cached), errors if not.
local function refresh_library()
    if not http then
        error("the http API is disabled on this computer", 0)
    end
    local body, err = fetch(LIBRARY_URL)
    if not body then
        if fs.exists(CONFIG.library) then
            log("could not fetch the library (" .. err .. "); using the cached copy")
            return
        end
        error("could not fetch the library and there is no cached copy: " .. err, 0)
    end

    -- Compile before writing: a captive portal or an error page must not be allowed
    -- to clobber the library that works.
    local chunk, compile_err = load(body, CONFIG.library)
    if not chunk then
        error(("the server sent something that is not Lua: %s"):format(tostring(compile_err)), 0)
    end

    if fs.exists(CONFIG.library) then
        local handle = fs.open(CONFIG.library, "r")
        local current = handle.readAll()
        handle.close()
        if current == body then
            log("library unchanged: " .. CONFIG.library)
            return
        end
    end

    local handle, open_err = fs.open(CONFIG.library, "w")
    if not handle then
        error(("cannot write %s: %s"):format(CONFIG.library, tostring(open_err)), 0)
    end
    handle.write(body)
    handle.close()
    log("library updated: " .. CONFIG.library)
end

-- ------------------------------------------------------------------------ main

if type(CONFIG.token) ~= "string" or #CONFIG.token < 16 or CONFIG.token:find("PASTE", 1, true) then
    error("bootstrap: set CONFIG.token to the server's FACTORY_API_KEY", 0)
end

local ok, err = pcall(refresh_library)
if not ok then
    log(tostring(err))
    if not fs.exists(CONFIG.library) then
        error(tostring(err), 0)
    end
end

if not fs.exists(CONFIG.program) then
    error(("bootstrap: %s is not on this computer"):format(CONFIG.program), 0)
end

while true do
    -- shell.run returns false when the program errored or was killed; Ctrl+T stops
    -- the whole bootstrap and leaves you at a prompt.
    if shell.run(CONFIG.program) then
        break -- the program chose to exit
    end
    log(("node program stopped; restarting in %ds (Ctrl+T for a shell)"):format(RESTART_DELAY))
    sleep(RESTART_DELAY)
    pcall(refresh_library)
end
