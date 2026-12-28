-- Kaffeins Patches native Hello Neighbor title menu (UE4SS).
-- Uses Hello Neighbor's own installed UMG assets (Back1, BackButton_1, BackSlider_1, BackText_1,
-- TB_Modding font, USlider, UEditableTextBox) with instant attachment, translucent backdrop,
-- expanded title trapezoid, and full Mouse + Arrow Keys + Controller support.

local title_class = "BPW_StartGame_C"
local title_path = "/Game/UMG/Start/BPW_StartGame.BPW_StartGame_C"
local menu_title = "KAFFEINS PATCHES"
local stock_shape = "/Game/UMG/Images/BackButton_1.BackButton_1"
local stock_backdrop = "/Game/UMG/Images/Back1.Back1"
local stock_panel_bg = "/Game/UMG/Images/BackText_1.BackText_1"
local stock_check = "/Game/UMG/Images/tick.tick"
local MAX_MENU_ROWS = 10
local SLIDER_INTERVALS = { capacity = 4, neighbor_speed = 3, detection_range = 2 }

local function resolve_bridge_paths()
    local info = (type(debug) == "table" and type(debug.getinfo) == "function") and debug.getinfo(1, "S") or nil
    local src = info and info.source or ""
    if src:sub(1, 1) == "@" then src = src:sub(2) end
    src = src:gsub("/", "\\")
    local scripts_dir = src:match("^(.*)\\[^\\]+$") or ""
    local mod_dir = scripts_dir:match("^(.*)\\[^\\]+$") or scripts_dir

    local function exists(p)
        if type(io) ~= "table" or type(io.open) ~= "function" then return false end
        local f = io.open(p, "r")
        if f then f:close(); return true end
        return false
    end

    local candidates = {}
    if mod_dir ~= "" then
        -- 1. Self-contained installed layout: <UE4SS>\Mods\KaffeinsTitleMenu\bridge\native_menu_bridge.py
        candidates[#candidates + 1] = {
            script = mod_dir .. [[\bridge\native_menu_bridge.py]],
            runtime = mod_dir .. [[\bridge\runtime]],
        }
        -- 2. Repo dev layout: native-menu\loader\KaffeinsTitleMenu -> native-menu\bridge\native_menu_bridge.py
        local loader_dir = mod_dir:match("^(.*)\\[^\\]+$")
        local native_menu_dir = loader_dir and loader_dir:match("^(.*)\\[^\\]+$")
        if native_menu_dir then
            candidates[#candidates + 1] = {
                script = native_menu_dir .. [[\bridge\native_menu_bridge.py]],
                runtime = native_menu_dir .. [[\bridge\runtime]],
            }
        end
    end
    for _, c in ipairs(candidates) do
        if exists(c.script) then return c.script, c.runtime, mod_dir end
    end
    local fallback_dir = (mod_dir ~= "" and (mod_dir .. [[\bridge]])) or [[native-menu\bridge]]
    return fallback_dir .. [[\native_menu_bridge.py]], fallback_dir .. [[\runtime]], mod_dir
end

local BRIDGE_SCRIPT, BRIDGE_RUNTIME, MOD_DIR = resolve_bridge_paths()
local BRIDGE_STATE_LUA = BRIDGE_RUNTIME .. [[\state.lua]]
local BRIDGE_STATE_BAK = BRIDGE_STATE_LUA .. ".bak"
local BRIDGE_CMD_JSON = BRIDGE_RUNTIME .. [[\command.json]]
local BRIDGE_CMD_TMP = BRIDGE_RUNTIME .. [[\command.tmp]]
local BRIDGE_CMD_BAK = BRIDGE_CMD_JSON .. ".bak"
local ENABLE_EXPERIMENTAL_LAN = false
local STATE_MAX_BYTES = 524288
local STATE_STALE_SECONDS = 6

local function resolve_log_path()
    if type(os) == "table" and type(os.getenv) == "function" then
        local env_path = os.getenv("KAFFEINS_LOG_PATH")
        if type(env_path) == "string" and env_path ~= "" then
            return env_path
        end
    end
    if type(MOD_DIR) == "string" and MOD_DIR ~= "" then
        return MOD_DIR .. [[\kaffeins-patches.log]]
    end
    return "kaffeins-patches.log"
end

local LOG_FILE = resolve_log_path()
local LOG_FALLBACK_FILE = nil
if type(os) == "table" and type(os.getenv) == "function" then
    local local_app = os.getenv("LOCALAPPDATA")
    if type(local_app) == "string" and local_app ~= "" then
        LOG_FALLBACK_FILE = local_app .. [[\KaffeinsPatches\kaffeins-patches.log]]
    end
end

-- BPW_StartGame routes its stock actions through CurScreen (a byte).
-- Reserve an unmatched value only while our own page is visible.
local PATCH_SCREEN = 255

local current, emotes
local pending = false
local command_seq = 0
local last_launch_seq = 0
local last_teleport_seq = 0
local last_spawn = 0
local outbox = {}
local sent_seq = 0
local bridge_state = nil
local ipc_state_drops = 0
local ipc_state_bak_hits = 0
local ipc_state_stale = 0
local ipc_cmd_drops = 0
local last_disconnect_seq = 0
local disconnect_notice = nil
local disconnect_notice_until = 0
local disconnect_return_pending = false

-- In-game multiplayer gather/auto-teleport UI & zone state
local GATHER_RADIUS = 450.0
local gather_ui = nil
local gather_active_zone = nil
local gather_loop_started = false
local gather_hook_registered = false
local GATHER_SCENE_META = {
    Act1_Main = { label = "Act 1", boundary_id = "A1-INTRO", map = "Act1_Main" },
    Act1_Basement_Main = { label = "Act 1 Basement", boundary_id = "A1-BASE", map = "Act1_Basement_Main" },
    Act1_Basement = { label = "Act 1 Basement", boundary_id = "A1-BASE", map = "Act1_Basement_Main" },
    Act2_Main = { label = "Act 2", boundary_id = "A2-INTRO", map = "Act2_Main" },
    Act3_Intro = { label = "Act 3 Intro", boundary_id = "A3-INTRO", map = "Act3_Intro" },
    Apartments = { label = "Apartments", boundary_id = "A3-APT", map = "Apartments" },
    Main_Level = { label = "Act 3 House", boundary_id = "A3-HOUSE", map = "Main_Level" },
    Act3_Basement = { label = "Act 3 Basement", boundary_id = "A3-BASE", map = "Act3_Basement" },
    Fear_Supermarket = { label = "Fear Supermarket", boundary_id = "F-MARKET", map = "Fear_Supermarket" },
    Fear_School = { label = "Fear School", boundary_id = "F-SCHOOL", map = "Fear_School" },
    Fear_Darkness = { label = "Fear Darkness", boundary_id = "F-DARK", map = "Fear_Darkness" },
    Fear_Factory = { label = "Fear Factory", boundary_id = "F-FACTORY", map = "Fear_Factory" },
    FinaleMain = { label = "Finale Main", boundary_id = "FINALE-MAIN", map = "FinaleMain" },
    Final = { label = "Finale Part 1", boundary_id = "FINALE-1", map = "Final" },
    FinalBattle_Scene = { label = "Final Battle", boundary_id = "FINALE-BATTLE", map = "FinalBattle_Scene" },
    Final_Thing = { label = "Finale Part 2", boundary_id = "FINALE-2", map = "Final_Thing" },
}
local GATHER_CLASS_NAMES = {
    "BP_TeleportScene_C",
    "BP_TeleportAct1_C",
    "BP_TeleportOvercomeSupermarket_C",
    "BP_TeleportOvercomeSchool_C",
    "BP_TeleportOvercomeDarkness_C",
    "BP_ExitAct3Basement_C",
    "BP_TeleportEndingScene_C",
}

-- Native UButton OnClicked hook registry
local click_hook_registered = false
local click_callbacks = {}
local click_target_fn = "InvalidateLayoutAndVolatility"
local click_native_path = "/Script/UMG.Widget:" .. click_target_fn

local function scrub_secrets(text)
    local s = tostring(text or "")
    s = s:gsub("([Pp]assword%s*[=:]%s*)[^%s,;}\"']+", "%1[REDACTED]")
    s = s:gsub("([Tt]oken%s*[=:]%s*)[^%s,;}\"']+", "%1[REDACTED]")
    s = s:gsub("([Ss]ecret%s*[=:]%s*)[^%s,;}\"']+", "%1[REDACTED]")
    s = s:gsub('("password"%s*:%s*")[^"]*(")', "%1[REDACTED]%2")
    s = s:gsub('("token"%s*:%s*")[^"]*(")', "%1[REDACTED]%2")
    s = s:gsub('("secret"%s*:%s*")[^"]*(")', "%1[REDACTED]%2")
    return s
end

local function iso_timestamp()
    if type(os) == "table" and type(os.date) == "function" then
        local ok, stamp = pcall(os.date, "!%Y-%m-%dT%H:%M:%SZ")
        if ok and type(stamp) == "string" then return (stamp:gsub("^!", "")) end
    end
    return "0000-00-00T00:00:00Z"
end

local function append_log_file(line)
    if type(io) ~= "table" or type(io.open) ~= "function" then return false end
    local function try_write(path)
        if type(path) ~= "string" or path == "" then return false end
        local ok, f = pcall(io.open, path, "a")
        if not ok or not f then return false end
        pcall(function()
            f:write(line)
            f:flush()
            f:close()
        end)
        return true
    end
    if try_write(LOG_FILE) then return true end
    if LOG_FALLBACK_FILE and LOG_FALLBACK_FILE ~= LOG_FILE then
        if try_write(LOG_FALLBACK_FILE) then
            LOG_FILE = LOG_FALLBACK_FILE
            return true
        end
    end
    return false
end

local function log_event(severity, component, message)
    local sev = tostring(severity or "INFO"):upper()
    local comp = tostring(component or "main")
    local clean = scrub_secrets(message)
    local line = iso_timestamp() .. " [LUA] [" .. sev .. "] [" .. comp .. "] " .. clean .. "\n"
    pcall(print, "[KaffeinsTitleMenu] [" .. sev .. "] [" .. comp .. "] " .. clean .. "\n")
    append_log_file(line)
end

local function log(message)
    log_event("INFO", "main", message)
end

local function safe_traceback(err)
    local msg = tostring(err)
    if type(debug) == "table" and type(debug.traceback) == "function" then
        local ok, tb = pcall(debug.traceback, msg, 2)
        if ok and type(tb) == "string" then return tb end
    end
    return msg
end

local function safe_call(component, fn, ...)
    local args = table.pack(...)
    if type(xpcall) == "function" then
        local ok, res = xpcall(function()
            return fn(table.unpack(args, 1, args.n))
        end, safe_traceback)
        if not ok then
            log_event("CRASH", component, tostring(res))
            return false, res
        end
        return true, res
    end
    local ok, res = pcall(fn, table.unpack(args, 1, args.n))
    if not ok then
        log_event("CRASH", component, tostring(res))
        return false, res
    end
    return true, res
end

local failure_counts = {}

local function report_failure(operation, err)
    local count = (failure_counts[operation] or 0) + 1
    failure_counts[operation] = count
    if count > 5 and count % 50 ~= 0 then return end
    local reason = scrub_secrets(tostring(err or "operation returned no result"))
    reason = reason:gsub("[%c]", " ")
    log_event("WARN", operation, "failures=" .. count .. " detail=" .. reason:sub(1, 500))
end

local function method(object, name, ...)
    if object == nil then return false end
    local arguments = table.pack(...)
    local result = table.pack(pcall(function()
        return object[name](object, table.unpack(arguments, 1, arguments.n))
    end))
    if not result[1] then report_failure("UMG." .. name, result[2]) end
    return table.unpack(result, 1, result.n)
end

local function valid(object)
    if object == nil then return false end
    local ok, result = pcall(function() return object:IsValid() end)
    return ok and result == true
end

local function class_object(path)
    if type(StaticFindObject) ~= "function" then return nil end
    local ok, object = pcall(StaticFindObject, path)
    if ok and valid(object) then return object end
end

local function property(object, name)
    if object == nil then return nil end
    local ok, value = pcall(function() return object[name] end)
    if ok then return value end
end

local function json_escape(str)
    str = tostring(str or "")
    str = str:gsub("\\", "\\\\"):gsub('"', '\\"'):gsub("\n", "\\n"):gsub("\r", "")
    str = str:gsub("%c", function(c) return string.format("\\u%04x", string.byte(c)) end)
    return '"' .. str .. '"'
end

local function json_encode(val)
    local t = type(val)
    if val == nil then return "null" end
    if t == "boolean" then return val and "true" or "false" end
    if t == "number" then return tostring(val) end
    if t == "string" then return json_escape(val) end
    if t == "table" then
        local parts = {}
        -- The bridge distinguishes arrays of interaction requests from objects.
        if val[1] ~= nil then
            local count = 0
            for key in pairs(val) do
                if type(key) ~= "number" or key < 1 or key > #val or key % 1 ~= 0 then
                    count = -1
                    break
                end
                count = count + 1
            end
            if count == #val then
                for i = 1, count do parts[i] = json_encode(val[i]) end
                return "[" .. table.concat(parts, ",") .. "]"
            end
        end
        for k, v in pairs(val) do
            parts[#parts + 1] = json_escape(k) .. ":" .. json_encode(v)
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    return "null"
end

-- Bridge IPC (non-blocking atomic file exchange + async launch so UI loads in <10ms!)
local function default_bridge_state()
    return {
        bridge_alive = false,
        status_message = "Starting Kaffeins Patches service...",
        lan_ip = "127.0.0.1",
        server_address = "127.0.0.1:8765",
        player_name = "Player",
        features = {
            multiplayer = true,
            stability_fixes = true,
            emote_wheel = false,
            force_death = true,
        },
        modifiers = {
            neighbor_speed = "Default (1.0x)",
            neighbor_speed_id = "normal",
            second_neighbor = false,
            detection_range = "Default (1.0x)",
            detection_range_id = "normal",
        },
        host = {
            act = "Act 1",
            capacity = 4,
            access_mode = "open",
            lobby_name = "Kaffeins Co-op",
            password = "hello",
        },
        ue4ss_mods = {},
        startup_patch = {
            state = "available",
            message = "Inspecting Steam startup patch...",
            env_active = false,
            vdf_found = false,
        },
        diagnostics_summary = "Select Run Diagnostics to scan build and crash logs.",
        lobbies = {},
        session = { active = false },
        coop_active = false,
        coop_state = { active = false, is_host = false, peers = {} },
        coop_disconnect = nil,
        ipc_stats = { read_drops = 0, bak_fallbacks = 0, stale_reads = 0 },
        launch_command = nil,
    }
end

local function load_sandboxed_lua_table(path, chunk_name)
    if type(io) ~= "table" or type(io.open) ~= "function" then return nil, "io_unavailable" end
    if type(load) ~= "function" then return nil, "load_unavailable" end
    local ok_open, f = pcall(io.open, path, "rb")
    if not ok_open or not f then return nil, "missing" end
    local ok_read, src = pcall(function() return f:read("*a") end)
    pcall(function() f:close() end)
    if not ok_read or type(src) ~= "string" then return nil, "read_error" end
    if #src == 0 then return nil, "empty" end
    if #src > STATE_MAX_BYTES then return nil, "oversize" end
    local chunk, load_err = load(src, chunk_name, "t", {})
    if type(chunk) ~= "function" then return nil, "parse_error:" .. tostring(load_err) end
    local ok_exec, loaded = pcall(chunk)
    if not ok_exec then return nil, "exec_error:" .. tostring(loaded) end
    if type(loaded) ~= "table" then return nil, "not_table" end
    return loaded, nil
end

local function safe_atomic_replace(tmp_path, target_path, bak_path, op_name)
    if os.rename(tmp_path, target_path) then
        return true
    end
    -- Windows os.rename fails if the target exists; rotate via .bak instead of deleting first.
    pcall(os.remove, bak_path)
    local backed_up = os.rename(target_path, bak_path)
    if os.rename(tmp_path, target_path) then
        if backed_up then pcall(os.remove, bak_path) end
        return true
    end
    if backed_up then
        if not os.rename(bak_path, target_path) then
            report_failure(op_name, "rename failed and could not restore .bak")
        end
    end
    return false
end

local function handle_coop_disconnect(loaded)
    if type(loaded) ~= "table" then return false end
    local d = loaded.coop_disconnect
    if type(d) ~= "table" or type(d.seq) ~= "number" or d.seq <= last_disconnect_seq then
        return false
    end
    local reason = tostring(d.reason or "")
    if reason == "" then return false end
    last_disconnect_seq = d.seq
    if type(d.message) == "string" and d.message ~= "" then
        disconnect_notice = d.message
    elseif reason == "host_left" then
        disconnect_notice = "Host left the game. Returned to menu."
    elseif reason == "kicked" then
        disconnect_notice = "You were kicked by the host."
    else
        disconnect_notice = "Co-op session ended (" .. reason .. ")."
    end
    disconnect_notice_until = os.clock() + 12.0
    disconnect_return_pending = true
    log_event("INFO", "coop.disconnect", "reason=" .. reason .. " seq=" .. tostring(d.seq) .. " msg=" .. tostring(disconnect_notice))
    return true, reason, disconnect_notice
end

local function read_bridge_state()
    if type(io) ~= "table" or type(io.open) ~= "function" then return bridge_state end
    local loaded, err = load_sandboxed_lua_table(BRIDGE_STATE_LUA, "state.lua")
    local used_bak = false
    if not loaded then
        local bak_loaded, bak_err = load_sandboxed_lua_table(BRIDGE_STATE_BAK, "state.lua.bak")
        if bak_loaded then
            loaded, err, used_bak = bak_loaded, nil, true
            ipc_state_bak_hits = ipc_state_bak_hits + 1
            if ipc_state_bak_hits <= 5 or ipc_state_bak_hits % 50 == 0 then
                log_event("WARN", "bridge.state_read", "Fell back to state.lua.bak hits=" .. ipc_state_bak_hits)
            end
        elseif err ~= "missing" or (bak_err and bak_err ~= "missing") then
            ipc_state_drops = ipc_state_drops + 1
            report_failure("bridge.state_read", "drops=" .. ipc_state_drops .. " err=" .. tostring(err))
        end
    end
    if loaded then
        local now = type(os) == "table" and type(os.time) == "function" and os.time() or 0
        if type(loaded.ts) == "number" and now > 0 and (now - loaded.ts) > STATE_STALE_SECONDS then
            ipc_state_stale = ipc_state_stale + 1
            if ipc_state_stale <= 3 or ipc_state_stale % 50 == 0 then
                log_event("WARN", "bridge.state_stale", "age_s=" .. tostring(now - loaded.ts)
                    .. " stale=" .. ipc_state_stale .. " bak=" .. tostring(used_bak))
            end
        end
        if bridge_state and loaded.pid ~= bridge_state.pid then
            log_event("INFO", "bridge.state", "Bridge PID changed old=" .. tostring(bridge_state.pid) .. " new=" .. tostring(loaded.pid))
            sent_seq, last_launch_seq, last_disconnect_seq = 0, 0, 0
        end
        bridge_state = loaded
        if type(loaded.last_command_id) == "number" and loaded.last_command_id > command_seq then
            command_seq = loaded.last_command_id
        end
        handle_coop_disconnect(loaded)
        return loaded
    end
    return bridge_state
end

local function ensure_bridge_running_async()
    if _G.KAFFEINS_DISABLE_BRIDGE_SPAWN then return end
    if type(os) ~= "table" or type(os.execute) ~= "function" then return end
    local existing = read_bridge_state()
    local now = type(os.time) == "function" and os.time() or 0
    if existing and type(existing.ts) == "number" and now > 0 and (now - existing.ts) <= 5 then
        return
    end
    if last_spawn > 0 and now - last_spawn < 10 then return end
    last_spawn = now
    local python = "pythonw"
    local bundled = BRIDGE_SCRIPT:gsub("native_menu_bridge%.py$", [[python\pythonw.exe]])
    local exe = io.open(bundled, "rb")
    if exe then exe:close(); python = '"' .. bundled .. '"' end
    local cmd = 'start "" /B ' .. python .. ' "' .. BRIDGE_SCRIPT
        .. '" --runtime-dir "' .. BRIDGE_RUNTIME
        .. '" --watch-process HelloNeighbor-Win64-Shipping.exe'
    -- CRITICAL: Run os.execute off the game thread via ExecuteAsync so UI never stalls!
    local function launch()
        log("Bridge spawn requested.")
        local ok, started, reason, exit_code = pcall(os.execute, cmd)
        if ok and (started == true or started == 0) then
            log("Bridge spawn returned success; waiting for its heartbeat.")
        else
            report_failure("bridge.spawn", "shell status=" .. tostring(ok and reason or "error")
                .. " exit=" .. tostring(exit_code or "unavailable"))
        end
    end
    if type(ExecuteAsync) == "function" then
        ExecuteAsync(launch)
    else
        launch()
    end
end

local function flush_commands()
    if #outbox == 0 then return end
    local st = bridge_state
    if not st or not st.pid or os.time() - (st.ts or 0) > 6 then
        ensure_bridge_running_async()
        return
    end
    while outbox[1] and outbox[1].id <= (st.last_command_id or 0) do
        table.remove(outbox, 1)
    end
    if #outbox == 0 or sent_seq == command_seq then return end
    local items = {}
    for i, cmd in ipairs(outbox) do items[i] = json_encode(cmd) end
    local f = io.open(BRIDGE_CMD_TMP, "w")
    if not f then
        report_failure("bridge.command_file", "could not open temporary command file")
        return
    end
    local written = f:write('{"pid":' .. st.pid .. ',"commands":[' .. table.concat(items, ",") .. ']}')
    if type(f.flush) == "function" then pcall(function() f:flush() end) end
    local closed = f:close()
    if written and closed then
        if safe_atomic_replace(BRIDGE_CMD_TMP, BRIDGE_CMD_JSON, BRIDGE_CMD_BAK, "bridge.command_file") then
            sent_seq = command_seq
        else
            ipc_cmd_drops = ipc_cmd_drops + 1
            report_failure("bridge.command_file", "drops=" .. ipc_cmd_drops .. " could not publish pending commands")
        end
    else
        ipc_cmd_drops = ipc_cmd_drops + 1
        report_failure("bridge.command_file", "drops=" .. ipc_cmd_drops .. " could not write pending commands")
    end
end

local function send_bridge_command(action, payload)
    command_seq = command_seq + 1
    local last = outbox[#outbox]
    if action == "set_slider" and last and last.action == action and last.payload.id == payload.id then
        table.remove(outbox)
    end
    outbox[#outbox + 1] = { id = command_seq, action = action, payload = payload or {} }
    if action ~= "set_slider" then
        log("Bridge command queued id=" .. command_seq .. " action=" .. action .. " pending=" .. #outbox)
    end
    flush_commands()
    return command_seq
end

local function state_or_default()
    return bridge_state or default_bridge_state()
end

-- Native UButton OnClicked hook setup
local function ensure_click_hook()
    if click_hook_registered then return true end
    if type(RegisterHook) ~= "function" or type(StaticFindObject) ~= "function" then
        return false
    end
    local fn = class_object(click_native_path)
    if not fn then return false end
    local ok, before, after = pcall(RegisterHook, click_native_path, function(context)
        safe_call("ui.onclick_hook", function()
            local got, target = pcall(function() return context:get() end)
            if not got or target == nil then return end
            for btn, cb in pairs(click_callbacks) do
                if btn == target then
                    cb("native OnClicked")
                    return
                end
            end
        end)
    end)
    if ok and type(before) == "number" and type(after) == "number" then
        click_hook_registered = true
        log_event("INFO", "ui.onclick_hook", "Registered hook on " .. click_native_path)
        return true
    end
    report_failure("ui.onclick_hook.register", before or "RegisterHook did not return hook ids")
    return false
end

local function bind_button_click(button, callback)
    if not valid(button) then return false end
    if not ensure_click_hook() then return false end
    local delegate = property(button, "OnClicked")
    if delegate == nil then return false end
    if type(property(delegate, "Add")) ~= "function" then return false end
    local bound = pcall(function() delegate:Add(button, click_target_fn) end)
    if bound then
        click_callbacks[button] = callback
        return true
    end
    return false
end

local function unbind_button_click(button)
    if button == nil then return end
    click_callbacks[button] = nil
    if valid(button) then
        local delegate = property(button, "OnClicked")
        if delegate ~= nil then
            pcall(function() delegate:Remove(button, click_target_fn) end)
        end
    end
end

-- UMG Helpers
local function find_target()
    local box_class = class_object("/Script/UMG.VerticalBox")
    if not box_class then return nil, "VerticalBox class is unavailable" end

    local ok, widgets = pcall(FindAllOf, title_class)
    if ok and type(widgets) == "table" then
        for _, widget in ipairs(widgets) do
            if valid(widget) then
                local viewport_ok, in_viewport = method(widget, "IsInViewport")
                local visible_ok, visible = method(widget, "IsVisible")
                if viewport_ok and in_viewport and (not visible_ok or visible) then
                    local stock = property(widget, "BT_Modding")
                    local parent_ok, parent = method(stock, "GetParent")
                    if parent_ok and valid(parent) then
                        local checked, is_box = method(parent, "IsA", box_class)
                        if checked and is_box then
                            return {
                                title = widget,
                                panel = parent,
                                stock_button = stock,
                                exit_button = property(widget, "BT_Exit"),
                                continue_button = property(widget, "BT_Continue"),
                            }
                        end
                    end
                end
            end
        end
    end
    return nil, "the active title's stock VerticalBox was not found"
end

local function at_title(pc)
    return valid(pc) and (pc:GetFullName() or ""):find("/Game/Maps/Start.Start:", 1, true) ~= nil
end
local cached_controller
local function get_player_controller()
    local function live(pc, fresh)
        if not valid(pc) then return false end
        local world = pc:GetWorld()
        if not pc:IsLocalPlayerController() then return false end
        if world and world:GetAddress() ~= 0 then return true end
        return fresh and (at_title(pc) or valid(pc:K2_GetPawn()))
    end
    if live(cached_controller) then return cached_controller end
    cached_controller = nil
    local ok, pcs = pcall(FindAllOf, "PlayerController")
    if ok and type(pcs) == "table" then
        for _, pc in ipairs(pcs) do
            if live(pc, true) then cached_controller = pc; return pc end
        end
    end
    return nil
end

local function is_key_down(pc, key_name)
    if not valid(pc) or FName == nil then return false end
    local ok, down = pcall(function()
        return pc:IsInputKeyDown({ KeyName = FName(key_name) })
    end)
    return ok and down == true
end

local function set_text(label, value)
    if not valid(label) or FText == nil then return false end
    local converted, text = pcall(function() return FText(tostring(value)) end)
    if not converted then return false end
    return method(label, "SetText", text)
end

local function get_text_string(widget)
    if not valid(widget) then return "" end
    local ok, ftext = method(widget, "GetText")
    if not ok or ftext == nil then return "" end
    local s_ok, str = method(ftext, "ToString")
    if s_ok and type(str) == "string" then return str end
    if type(ftext) == "string" then return ftext end
    return ""
end

local function copy_padding(slot)
    local pad = property(slot, "Padding")
    if pad == nil then return nil end
    local l, t, r, b = property(pad, "Left"), property(pad, "Top"), property(pad, "Right"), property(pad, "Bottom")
    if type(l) == "number" and type(t) == "number" and type(r) == "number" and type(b) == "number" then
        return { Left = l, Top = t, Right = r, Bottom = b }
    end
    return nil
end

local function sample_stock_vbox_slot(stock_button)
    local slot = property(stock_button, "Slot")
    local pad = copy_padding(slot)
    local h_align = property(slot, "HorizontalAlignment")
    local v_align = property(slot, "VerticalAlignment")
    log("Stock VBoxSlot pad=" .. (pad and (pad.Left .. "," .. pad.Top .. "," .. pad.Right .. "," .. pad.Bottom) or "nil")
        .. " h=" .. tostring(h_align) .. " v=" .. tostring(v_align))
    return pad or { Left = 0, Top = 0, Right = 0, Bottom = 0 },
        type(h_align) == "number" and h_align or 0,
        type(v_align) == "number" and v_align or 0
end

local function sample_stock_label_slot(title)
    local stock_label = property(title, "TB_Modding") or property(title, "TB_Exit") or property(title, "TB_Continue")
    local slot = property(stock_label, "Slot")
    local pad = copy_padding(slot)
    local h_align = property(slot, "HorizontalAlignment")
    local v_align = property(slot, "VerticalAlignment")
    log("Stock LabelSlot pad=" .. (pad and (pad.Left .. "," .. pad.Top .. "," .. pad.Right .. "," .. pad.Bottom) or "nil")
        .. " h=" .. tostring(h_align) .. " v=" .. tostring(v_align))
    return pad or { Left = 0, Top = 0, Right = 0, Bottom = 0 },
        type(h_align) == "number" and h_align or 1,
        type(v_align) == "number" and v_align or 2
end

-- Exact Hello Neighbor font copy: sets typed fields (proven on UE4SS 4.20) AND pushes to Slate via SetFont!
local function apply_stock_font(label, title, size_override)
    local font = property(label, "Font")
    local stock = property(title, "TB_Control") or property(title, "TB_Modding") or property(title, "TB_Continue") or property(title, "TB_Exit")
    local stock_font = property(stock, "Font")
    local stock_size = property(stock_font, "Size")
    local size = size_override or (type(stock_size) == "number" and math.floor(stock_size) or 50)
    if not size_override and (size < 28 or size > 68) then size = 50 end

    if font ~= nil then
        pcall(function() font.Size = size end)
        local stock_font_asset = property(stock_font, "FontObject") or class_object("/Game/Fonts/NormalFont.NormalFont")
        if valid(stock_font_asset) then
            pcall(function() font.FontObject = stock_font_asset end)
        end
        local typeface_ok, typeface = method(property(stock_font, "TypefaceFontName"), "ToString")
        if FName ~= nil and typeface_ok and type(typeface) == "string" and typeface ~= "" and typeface ~= "None" then
            pcall(function() font.TypefaceFontName = FName(typeface) end)
        end
        method(label, "SetFont", font)
    elseif stock_font ~= nil then
        method(label, "SetFont", stock_font)
    end

    if valid(stock) then
        local col = property(stock, "ColorAndOpacity")
        if col ~= nil then method(label, "SetColorAndOpacity", col) end
        local sh_off = property(stock, "ShadowOffset")
        if sh_off ~= nil then method(label, "SetShadowOffset", sh_off) end
        local sh_col = property(stock, "ShadowColorAndOpacity")
        if sh_col ~= nil then method(label, "SetShadowColorAndOpacity", sh_col) end
    end
    method(label, "SetVisibility", 3)
end

-- Locate and expand Hello Neighbor's stock trapezoid backdrop AND the menu VerticalBox's
-- CanvasPanelSlot so KAFFEINS PATCHES sits cleanly INSIDE the backdrop and hit-test bounds!
local function expand_title_backdrop(panel, extra)
    local img_class = class_object("/Script/UMG.Image")
    local canvas_slot_class = class_object("/Script/UMG.CanvasPanelSlot")
    local result = { expanded = {} }

    -- Back1 slopes upward at the right edge. Leave room below the highlight.
    local slope_clearance = 88
    local function expand_canvas_slot(widget, label_name, delta_y)
        if not valid(widget) or not canvas_slot_class then return false end
        local slot = property(widget, "Slot")
        if not valid(slot) then return false end
        local is_canvas_ok, is_canvas = method(slot, "IsA", canvas_slot_class)
        if not (is_canvas_ok and is_canvas) then return false end
        local sz_ok, sz = method(slot, "GetSize")
        if sz_ok and sz ~= nil and type(property(sz, "Y")) == "number" then
            local orig_x, orig_y = property(sz, "X"), property(sz, "Y")
            method(slot, "SetSize", { X = orig_x, Y = orig_y + delta_y })
            log("Expanded " .. label_name .. " CanvasPanelSlot (" .. tostring(orig_x) .. "x" .. tostring(orig_y) .. " -> +" .. tostring(delta_y) .. ").")
            result.expanded[#result.expanded + 1] = { widget = widget, mode = "canvas", slot = slot, orig_x = orig_x, orig_y = orig_y }
            return true
        end
        return false
    end

    -- Expand the VerticalBox's own CanvasPanelSlot (or its wrapper) so mouse hit-testing never clips the 7th button!
    expand_canvas_slot(panel, "MenuVerticalBox", extra)

    if not img_class then return result end
    local ancestor = panel
    for _ = 1, 3 do
        local ok, parent = method(ancestor, "GetParent")
        if not ok or not valid(parent) then break end
        local cnt_ok, count = method(parent, "GetChildrenCount")
        if cnt_ok and type(count) == "number" then
            for i = 0, count - 1 do
                local c_ok, child = method(parent, "GetChildAt", i)
                if c_ok and valid(child) and child ~= ancestor then
                    local is_img_ok, is_img = method(child, "IsA", img_class)
                    if is_img_ok and is_img then
                        local brush = property(child, "Brush")
                        local res = property(brush, "ResourceObject")
                        local res_ok, res_name = method(res, "GetFullName")
                        local is_back = (res_ok and type(res_name) == "string"
                            and (res_name:find("Back1", 1, true) or res_name:find("Back2", 1, true)
                                or res_name:find("Back3", 1, true) or res_name:find("Back4", 1, true)))
                        if is_back then
                            if not expand_canvas_slot(child, tostring(res_name), extra + slope_clearance) then
                                method(child, "SetRenderScale", { X = 1.0, Y = 1.18 })
                                method(child, "SetRenderTranslation", { X = 0.0, Y = 36.0 })
                                log("Expanded stock title trapezoid backdrop " .. tostring(res_name) .. " via RenderTransform.")
                                result.expanded[#result.expanded + 1] = { widget = child, mode = "transform" }
                            end
                            return result
                        end
                    end
                end
            end
        end
        ancestor = parent
    end
    return result
end

local function restore_title_backdrop(info)
    if not info or type(info.expanded) ~= "table" then return end
    for _, item in ipairs(info.expanded) do
        if valid(item.widget) then
            if item.mode == "canvas" and valid(item.slot) then
                method(item.slot, "SetSize", { X = item.orig_x, Y = item.orig_y })
            elseif item.mode == "transform" then
                method(item.widget, "SetRenderScale", { X = 1.0, Y = 1.0 })
                method(item.widget, "SetRenderTranslation", { X = 0.0, Y = 0.0 })
            end
        end
    end
end

-- Read Hello Neighbor's stock SelectorMenuPause state (uses UE4SS TArray:GetArrayNum()!)
-- The retail title uses a zero-based integer and a separate UButton array.
-- Its order depends on save availability, including whether Continue exists.
local function add_selector_entry(record)
    local title = record.title
    local buttons = title.ButtonsMenuPause
    if not buttons or type(title.SelectorMenuPause) ~= "number" then return false end
    local list = {}
    for i = 1, #buttons do list[i] = buttons[i] end
    record.entry_index = #list
    list[#list + 1] = record.button
    title.ButtonsMenuPause = list
    return #title.ButtonsMenuPause == #list
end

local function remove_selector_entry(record)
    local title = record.title
    if not valid(title) then return end
    local buttons = title.ButtonsMenuPause
    if not buttons or type(title.SelectorMenuPause) ~= "number" then return false end
    local list = {}
    for i = 1, #buttons do
        if buttons[i] ~= record.button then list[#list + 1] = buttons[i] end
    end
    if #list < #buttons then
        title.SelectorMenuPause = math.max(0, math.min(title.SelectorMenuPause, #list - 1))
        title.ButtonsMenuPause = list
    end
end

local function select_title_entry(record)
    local t = record.title
    if t.CurScreen ~= record.screen then return end
    local previous = t.SelectorMenuPause
    if previous ~= record.entry_index then
        -- Let the Blueprint update both button styles, including the previous row.
        for _ = 1, #t.ButtonsMenuPause do
            if t.SelectorMenuPause == record.entry_index then break end
            if not method(t, "OnPressDown") then break end
        end
    end
end

local function construct(path, outer)
    local class = class_object(path)
    if not class then
        log_event("WARN", "ui.construct", "Class not found: " .. tostring(path))
        return nil
    end
    local ok, widget = pcall(function() return StaticConstructObject(class, outer) end)
    if ok and valid(widget) then return widget end
    log_event("WARN", "ui.construct", "StaticConstructObject failed for " .. tostring(path)
        .. " ok=" .. tostring(ok) .. " err=" .. tostring(widget)
        .. " outer_valid=" .. tostring(valid(outer)))
    return nil
end

local function add_to_vbox(panel, widget, padding_or_top, h_align, v_align)
    local added, slot = method(panel, "AddChildToVerticalBox", widget)
    if not added or not valid(slot) then return false end
    if type(padding_or_top) == "table" then
        method(slot, "SetPadding", padding_or_top)
    elseif type(padding_or_top) == "number" then
        method(slot, "SetPadding", { Left = 0, Top = padding_or_top, Right = 0, Bottom = 0 })
    end
    if type(h_align) == "number" then method(slot, "SetHorizontalAlignment", h_align) end
    if type(v_align) == "number" then method(slot, "SetVerticalAlignment", v_align) end
    return true
end

local function add_to_hbox(panel, widget, padding, fill)
    local added, slot = method(panel, "AddChildToHorizontalBox", widget)
    if not added or not valid(slot) then return false end
    if padding then method(slot, "SetPadding", padding) end
    method(slot, "SetVerticalAlignment", 2)
    if fill then
        pcall(function() slot:SetSize({ SizeRule = 1, Value = 1.0 }) end)
    end
    return true
end

local function add_to_overlay(overlay, widget, h_align, v_align, padding)
    local added, slot = method(overlay, "AddChildToOverlay", widget)
    if not added or not valid(slot) then return false end
    method(slot, "SetHorizontalAlignment", h_align or 0)
    method(slot, "SetVerticalAlignment", v_align or 0)
    if padding then
        method(slot, "SetPadding", padding)
    end
    return true
end

local function add_patch_icon(outer, hbox, strokes, texture_path)
    local box = construct("/Script/UMG.SizeBox", outer)
    local layers = construct("/Script/UMG.Overlay", outer)
    if not box or not layers then return nil end
    method(box, "SetWidthOverride", 36)
    method(box, "SetHeightOverride", 36)
    method(box, "AddChild", layers)
    local textured = false
    local texture = texture_path and class_object(texture_path)
    if texture_path and not valid(texture) and type(LoadAsset) == "function" then
        local loaded, asset = pcall(LoadAsset, texture_path)
        if loaded then texture = asset end
    end
    if valid(texture) then
        local image = construct("/Script/UMG.Image", outer)
        if image and method(image, "SetBrushFromTexture", texture, false) then
            method(image, "SetVisibility", 3)
            textured = add_to_overlay(layers, image, 0, 0)
        end
    end
    if not textured then
        -- Draw the fallback glyph in a 36px box.
        for _, rect in ipairs(strokes) do
            local x, y, w, h = table.unpack(rect)
            local line = construct("/Script/UMG.Image", outer)
            if not line then return nil end
            method(line, "SetVisibility", 3)
            add_to_overlay(layers, line, 0, 0, {Left=x, Top=y, Right=36-x-w, Bottom=36-y-h})
        end
    end
    method(box, "SetVisibility", 1)
    if add_to_hbox(hbox, box, {Left=8, Top=0, Right=60, Bottom=0}, false) then return box end
end

local function build_hn_button_row(outer, title, text_value, font_size, left_pad, with_controls)
    local label = construct("/Script/UMG.TextBlock", outer)
    if not label then
        log_event("WARN", "ui.row", "Failed to construct TextBlock for '" .. tostring(text_value) .. "'.")
        return nil
    end
    if not set_text(label, text_value) then
        log_event("WARN", "ui.row", "set_text failed for '" .. tostring(text_value)
            .. "' FText=" .. type(FText) .. " label_valid=" .. tostring(valid(label)) .. ".")
        return nil
    end
    apply_stock_font(label, title, font_size)

    local button = construct("/Script/UMG.Button", outer)
    if not button then
        log_event("WARN", "ui.row", "Failed to construct Button for '" .. tostring(text_value) .. "'.")
        method(label, "RemoveFromParent")
        return nil
    end
    method(button, "SetBackgroundColor", { R = 0, G = 0, B = 0, A = 0 })
    method(button, "SetVisibility", 0)
    method(button, "SetIsEnabled", true)
    pcall(function() button.IsFocusable = false end)

    local slider = nil
    local textbox = nil
    local textbox_box = nil
    local controls_hbox = nil

    -- Submenu rows host native USlider / UEditableTextBox ABOVE the button in the Overlay
    -- so UButton never swallows clicks or steals Slate keyboard focus from UEditableTextBox!
    if with_controls then
        local hbox = construct("/Script/UMG.HorizontalBox", outer)
        if hbox then
            method(hbox, "SetVisibility", 4) -- SelfHitTestInvisible: passes clicks through to button except on slider/textbox
            add_to_hbox(hbox, label, { Left = 0, Top = 0, Right = 16, Bottom = 0 }, true)
            slider = construct("/Script/UMG.Slider", outer)
            if slider then
                local stock_slider = property(title, "Slider_SensivityMouse") or property(title, "Slider_Effects")
                if valid(stock_slider) then
                    local st_style = property(stock_slider, "WidgetStyle")
                    if st_style ~= nil then pcall(function() slider.WidgetStyle = st_style end) end
                end
                pcall(function() slider.IsFocusable = false end)
                method(slider, "SetVisibility", 1)
                add_to_hbox(hbox, slider, { Left = 8, Top = 0, Right = 8, Bottom = 0 }, true)
            end
            textbox = construct("/Script/UMG.EditableTextBox", outer)
            if textbox then
                pcall(function() textbox.IsReadOnly = false end)
                pcall(function() textbox.bIsFocusable = true end)
                pcall(function() textbox.IsFocusable = true end)
                method(textbox, "SetIsReadOnly", false)
                method(textbox, "SetIsEnabled", true)
                pcall(function() textbox.MinimumDesiredWidth = 480 end)
                pcall(function() textbox.SelectAllTextWhenFocused = false end)
                pcall(function() textbox.ClearKeyboardFocusOnCommit = false end)
                pcall(function() textbox.RevertTextOnEscape = true end)
                -- Scale up the EditableTextBox font, contrast, and padding to match Hello Neighbor's menu scale
                local tb_style = property(textbox, "WidgetStyle")
                local tb_font = property(tb_style, "Font")
                if tb_font ~= nil then
                    pcall(function() tb_font.Size = 28 end)
                    local stock_lbl = property(title, "TB_Modding") or property(title, "TB_Continue")
                    local stock_asset = property(property(stock_lbl, "Font"), "FontObject")
                        or class_object("/Game/Fonts/NormalFont.NormalFont")
                    if valid(stock_asset) then
                        pcall(function() tb_font.FontObject = stock_asset end)
                    end
                end
                local tb_pad = property(tb_style, "Padding")
                if tb_pad ~= nil then
                    pcall(function()
                        tb_pad.Left = 14
                        tb_pad.Top = 8
                        tb_pad.Right = 14
                        tb_pad.Bottom = 8
                    end)
                end
                for _, bg_key in ipairs({ "BackgroundImageNormal", "BackgroundImageHovered", "BackgroundImageFocused" }) do
                    local brush = property(tb_style, bg_key)
                    if brush ~= nil then
                        local tint = property(brush, "TintColor")
                        if tint ~= nil then
                            local col = property(tint, "SpecifiedColor")
                            if col ~= nil then
                                pcall(function()
                                    col.R = bg_key == "BackgroundImageFocused" and 0.16 or 0.08
                                    col.G = bg_key == "BackgroundImageFocused" and 0.22 or 0.09
                                    col.B = bg_key == "BackgroundImageFocused" and 0.30 or 0.12
                                    col.A = 0.95
                                end)
                            end
                        end
                    end
                end
                local fg = property(tb_style, "ForegroundColor")
                local fg_col = property(fg, "SpecifiedColor")
                if fg_col ~= nil then
                    pcall(function() fg_col.R = 1; fg_col.G = 1; fg_col.B = 1; fg_col.A = 1 end)
                end
                method(textbox, "SetVisibility", 0)

                textbox_box = construct("/Script/UMG.SizeBox", outer)
                if textbox_box then
                    method(textbox_box, "SetWidthOverride", 500)
                    method(textbox_box, "SetHeightOverride", 58)
                    method(textbox_box, "SetVisibility", 1)
                    local ok_add, slot = method(textbox_box, "AddChild", textbox)
                    if ok_add and valid(slot) then
                        method(slot, "SetHorizontalAlignment", 0)
                        method(slot, "SetVerticalAlignment", 0)
                    end
                    add_to_hbox(hbox, textbox_box, { Left = 8, Top = 0, Right = 12, Bottom = 0 }, false)
                else
                    method(textbox, "SetVisibility", 1)
                    add_to_hbox(hbox, textbox, { Left = 8, Top = 0, Right = 12, Bottom = 0 }, true)
                end
            end
            controls_hbox = hbox
        end
    end

    if not with_controls or not controls_hbox then
        local added, content_slot = method(button, "AddChild", label)
        if not added or not valid(content_slot) then
            log_event("WARN", "ui.row", "Button AddChild(label) failed for '" .. tostring(text_value)
                .. "' added=" .. tostring(added) .. ".")
            method(button, "RemoveFromParent")
            method(label, "RemoveFromParent")
            return nil
        end
        local lbl_pad, lbl_h, lbl_v = sample_stock_label_slot(title)
        method(content_slot, "SetHorizontalAlignment", lbl_h)
        method(content_slot, "SetVerticalAlignment", lbl_v)
        method(content_slot, "SetPadding", lbl_pad)
    end

    local overlay = construct("/Script/UMG.Overlay", outer)
    local image = construct("/Script/UMG.Image", outer)
    local texture = class_object(stock_shape)
    local root = button
    if overlay and image and texture then
        local textured = method(image, "SetBrushFromTexture", texture, false)
        local passes_input = method(image, "SetVisibility", 3)
        method(image, "SetRenderOpacity", 0)
        if textured and passes_input and add_to_overlay(overlay, image, 0, 0) and add_to_overlay(overlay, button, 0, 0) then
            if controls_hbox then
                add_to_overlay(overlay, controls_hbox, 0, 2, { Left = left_pad or 36, Top = 2, Right = 16, Bottom = 2 })
            end
            root = overlay
        end
    elseif controls_hbox then
        method(button, "AddChild", controls_hbox)
    end

    return {
        root = root,
        controls = with_controls and controls_hbox or nil,
        overlay = overlay,
        image = image,
        button = button,
        label = label,
        slider = slider,
        textbox = textbox,
        textbox_box = textbox_box,
        last_slider_val = nil,
        last_text_val = nil,
        hovered = false,
        pressed = false,
    }
end

-- Execute Unreal level travel when a multiplayer match starts
-- Reuse the module so a rejoin retires the previous session's tick loop.
local coop_runtime
local function launch_steam_coop(cmd)
    if (cmd.expires or 0) <= os.time() or type(cmd.token) ~= "string"
        or type(cmd.map) ~= "string" or not cmd.map:match("^/Game/Maps/[%w_/]+$") then
        log_event("ERROR", "coop.launch", "Rejected coop launch: expired=" .. tostring((cmd.expires or 0) <= os.time())
            .. " map=" .. tostring(cmd.map))
        return
    end
    local info = type(debug) == "table" and type(debug.getinfo) == "function" and debug.getinfo(1, "S")
    local folder = info and info.source:match("^@(.+[/\\])")
    local loaded, coop = coop_runtime ~= nil, coop_runtime
    if not loaded then loaded, coop = pcall(dofile, (folder or "") .. "coop.lua") end
    if not loaded then
        log_event("WARN", "coop.launch", "dofile coop.lua failed: " .. tostring(coop))
        loaded, coop = pcall(require, "coop")
    end
    local pc = get_player_controller()
    local statics = class_object("/Script/Engine.Default__GameplayStatics")
    if not loaded or type(coop) ~= "table" or type(coop.start) ~= "function" or not valid(pc)
        or not valid(statics) or FName == nil then
        log_event("ERROR", "coop.launch", "Cannot start coop: loaded=" .. tostring(loaded)
            .. " pc_valid=" .. tostring(valid(pc)) .. " statics_valid=" .. tostring(valid(statics)))
        send_bridge_command("steam_failed")
        return
    end
    disconnect_return_pending, disconnect_notice = false, nil
    cached_controller = nil
    coop_runtime = coop
    log_event("INFO", "coop.launch", "Starting Steam co-op map=" .. tostring(cmd.map) .. " runtime=" .. BRIDGE_RUNTIME)
    local started, start_err = safe_call("coop.start", coop.start, BRIDGE_RUNTIME, cmd.token, json_encode, log, function(reason)
        if reason == "host_left" or reason == "kicked" then
            if not disconnect_notice then
                disconnect_notice = (reason == "host_left")
                    and "Host left the game. Returned to menu."
                    or "You were kicked by the host."
                disconnect_notice_until = os.clock() + 12.0
                disconnect_return_pending = true
            end
            log_event("INFO", "coop.stop_cb", "Bridge already closing for reason=" .. tostring(reason) .. "; skipping coop_stop.")
            return
        end
        if reason == "replica_timeout" then
            disconnect_notice = "Multiplayer stopped responding. Returned to menu."
            disconnect_notice_until = os.clock() + 12
            disconnect_return_pending = true
        end
        send_bridge_command("coop_stop")
    end, log_event, emotes)
    -- The companion admits Steam peers. Open only a local Unreal world so a
    -- direct listen-server connection cannot bypass the lobby admission.
    if not started then
        log_event("ERROR", "coop.launch", "coop.start crashed: " .. tostring(start_err))
        send_bridge_command("steam_failed")
    elseif not method(statics, "OpenLevel", pc, FName(cmd.map), true, "") then
        log_event("ERROR", "coop.launch", "OpenLevel failed for coop map=" .. tostring(cmd.map))
        send_bridge_command("steam_failed")
    end
end
local function execute_launch_command(cmd)
    if type(cmd) ~= "table" or type(cmd.seq) ~= "number" or cmd.seq <= last_launch_seq then
        return
    end
    last_launch_seq = cmd.seq
    if cmd.transport == "coop" then
        launch_steam_coop(cmd)
        return true
    end
    local steam = cmd.transport == "steam"
    if steam and (cmd.expires or 0) <= os.time() then return end
    local map_name = tostring(cmd.map or "Act1_Main")
    log("Multiplayer match launch requested: role=" .. tostring(cmd.role) .. " map=" .. map_name)

    local pc = get_player_controller()
    if cmd.role == "guest" then
        local target = cmd.host_ip
        if steam then
            target = cmd.url
            local id = type(target) == "string" and target:match("^steam%.(%d+):7777$")
            if not id or #id ~= 17 then send_bridge_command("steam_failed"); return end
        end
        if valid(pc) and type(target) == "string" and target ~= ""
            and method(pc, "ClientTravel", target, 0, false, {A=0,B=0,C=0,D=0}) then
            log(steam and "Steam ClientTravel dispatched." or "LAN ClientTravel dispatched.")
        elseif steam then
            send_bridge_command("steam_failed")
        end
        return -- A failed join must never start a local game.
    end

    local statics = class_object("/Script/Engine.Default__GameplayStatics")
    if valid(statics) and FName ~= nil then
        local world_ctx = pc or (current and current.title)
        if valid(world_ctx) then
            local opts = cmd.role == "host" and (steam and "listen" or "listen?bIsLanMatch=1") or ""
            local ok = method(statics, "OpenLevel", world_ctx, FName(map_name), true, opts)
            if ok then
                log("OpenLevel dispatched for " .. map_name .. (opts ~= "" and ("?" .. opts) or ""))
                return
            end
        end
    end
    log("Could not dispatch OpenLevel/ClientTravel in current runtime.")
    if steam then send_bridge_command("steam_failed") end
end

local function on_off(flag)
    return flag and "ON" or "OFF"
end

local function speed_to_slider(id)
    if id == "slow" then return 0.0 end
    if id == "fast" then return 0.67 end
    if id == "very_fast" then return 1.0 end
    return 0.33
end

local function detect_to_slider(id)
    if id == "relaxed" then return 0.0 end
    if id == "sharp" then return 1.0 end
    return 0.5
end

local function cap_to_slider(cap)
    local map = { [2] = 0.0, [3] = 0.25, [4] = 0.5, [6] = 0.75, [8] = 1.0 }
    return map[tonumber(cap) or 4] or 0.5
end

local function build_page_spec(page_id, record)
    local st = state_or_default()
    local features = st.features or {}
    local mods = st.modifiers or {}
    local host = st.host or {}
    local patch = st.startup_patch or {}
    local session = st.session or {}

    if page_id == "root" then
        local mp_label = "MULTIPLAYER"
        if st.coop_active then
            mp_label = "MULTIPLAYER  [CO-OP ACTIVE]"
        elseif ENABLE_EXPERIMENTAL_LAN and session.active then
            mp_label = "MULTIPLAYER  [IN LOBBY: " .. tostring(session.act or "Act 1") .. "]"
        end
        return "KAFFEINS PATCHES", {
            {
                id = "multiplayer",
                label = mp_label,
                desc = "Host a co-op game or join a friend via Steam.",
                action = function(rec) rec.page = "multiplayer"; rec.focus_index = 1 end,
            },
            {
                id = "mods",
                label = "MODS & TOGGLES",
                desc = "Enable or disable Kaffeins Patches modules and installed UE4SS mods.",
                action = function(rec) rec.page = "mods"; rec.focus_index = 1 end,
            },
            {
                id = "modifiers",
                label = "NEIGHBOR MODIFIERS",
                desc = "Tune Neighbor speed, Second Neighbor, and detection range with native sliders.",
                action = function(rec) rec.page = "modifiers"; rec.focus_index = 1 end,
            },
            {
                id = "patches",
                label = "PATCHES & STABILITY",
                desc = "Install or remove the Steam startup patch (OPENSSL_ia32cap) and run diagnostics.",
                action = function(rec) rec.page = "patches"; rec.focus_index = 1 end,
            },
            {
                id = "back",
                label = "BACK",
                desc = "Return to the Hello Neighbor title menu.",
                action = function(rec) rec.close_menu("back button") end,
            },
        }
    end

    if page_id == "multiplayer" then
        local rows = {}
        if ENABLE_EXPERIMENTAL_LAN and session.active then
            rows[#rows + 1] = {
                id = "open_lobby",
                label = "ACTIVE LOBBY  (" .. tostring(session.lobby_id or "") .. ")",
                desc = "Return to your active multiplayer lobby (" .. tostring(session.act or "Act 1") .. ").",
                action = function(rec) rec.page = "lobby"; rec.focus_index = 1 end,
            }
        end
        if ENABLE_EXPERIMENTAL_LAN then
            rows[#rows + 1] = {
                id = "host_setup",
                label = "HOST ON LAN",
                desc = "Experimental native listen-server host (2-8 players).",
                action = function(rec) rec.page = "host"; rec.focus_index = 1 end,
            }
            rows[#rows + 1] = {
                id = "find_game",
                label = "JOIN ON LAN",
                desc = "Browse active lobbies at " .. tostring(st.server_address or "127.0.0.1:8765") .. " and join directly.",
                action = function(rec)
                    send_bridge_command("refresh_lobbies")
                    rec.page = "browse"
                    rec.focus_index = 1
                end,
            }
            rows[#rows + 1] = {
                id = "server_addr",
                label = "SERVER IP",
                text_field = "server_address",
                text_value = tostring(st.server_address or "127.0.0.1:8765"),
                desc = "Type a host IP:port (or click/press Enter to cycle localhost & LAN IP " .. tostring(st.lan_ip or "127.0.0.1") .. ":8765).",
                action = function() send_bridge_command("cycle_host_option", { option = "server_address" }) end,
            }
        end
        rows[#rows + 1] = {
            id = "toggle_mp",
            label = "MULTIPLAYER MODULE: [" .. on_off(features.multiplayer) .. "]",
            desc = "Toggle the Kaffeins Patches multiplayer module on or off.",
            action = function() send_bridge_command("toggle_feature", { id = "multiplayer" }) end,
        }
        rows[#rows + 1] = {
            id = "back",
            label = "BACK",
            desc = "Return to Kaffeins Patches.",
            action = function(rec) rec.page = "root"; rec.focus_index = 1 end,
        }
        table.insert(rows, 1, {
            id = "steam", label = "PLAY ONLINE VIA STEAM",
            desc = "Host or join co-op via Steam P2P using a Steam ID or Steam matchmaking.",
            action = function(rec) rec.page = "steam"; rec.focus_index = 1 end,
        })
        return "MULTIPLAYER", rows
    end

    if page_id == "steam" then
        local id = st.steam_id or ""
        local target = st.steam_target or ""
        return "STEAM DIRECT", {
            { id = "my_id", label = id ~= "" and ("YOUR ID  " .. id) or "STEAM ID UNAVAILABLE",
              desc = "Host: click or press Enter to copy this ID and send it to your friends.",
              action = function() send_bridge_command("copy_steam_id") end },
            { id = "copy_id", label = "COPY STEAM ID",
              desc = "Copy your 17-digit Steam ID to the Windows clipboard.",
              action = function() send_bridge_command("copy_steam_id") end },
            { id = "steam_act", label = "<  " .. string.upper(host.act or "Act 1") .. "  >",
              desc = "Choose the starting act for your Steam game.",
              action = function() send_bridge_command("cycle_host_option", { option = "act" }) end,
              step = function(delta) send_bridge_command("cycle_host_option", { option = "act", delta = delta }) end },
            { id = "steam_host", label = "HOST OPEN CO-OP",
              desc = "Anyone with your Steam ID can attempt to join. No password or friends check.",
              action = function() send_bridge_command("coop_host") end },
            { id = "steam_target", label = "HOST ID", text_field = "steam_target",
              text_value = target,
              desc = target ~= ""
                  and ("Current Host ID: " .. target .. " (Enter to edit, type digits or Ctrl+V, Enter to save).")
                  or "Guest: press Enter (or click the box), type digits or press Ctrl+V, then press Enter.",
              action = function() end },
            { id = "paste_id", label = "PASTE HOST ID",
              desc = "Paste your friend's 17-digit Steam ID directly from the Windows clipboard.",
              action = function() send_bridge_command("paste_steam_id") end },
            { id = "steam_join", label = "JOIN CO-OP",
              desc = "Connect to the host through Steam. Both players need the same mod version.",
              action = function() send_bridge_command("coop_join") end },
            { id = "coop_stop", label = "CANCEL / DISCONNECT",
              desc = "Close your Steam co-op connection.",
              action = function() send_bridge_command("coop_stop") end },
            { id = "steam_match", label = "STEAM MATCHMAKING",
              desc = "Create, discover, and invite friends to Steam lobbies.",
              action = function(rec)
                  send_bridge_command("steam_match_open")
                  rec.page = "steam_match"; rec.focus_index = 1
              end },
            { id = "back", label = "BACK", desc = "Return to Multiplayer.",
              action = function(rec) rec.page = "multiplayer"; rec.focus_index = 1 end },
        }
    end

    if page_id:match("^steam_match") then
        local match = st.steam_match or {}
        local rows = {}
        local function row(id, label, action, desc)
            rows[#rows + 1] = {id = id, label = label, action = action, desc = desc}
        end
        local function page(name, command)
            return function(rec)
                if command then send_bridge_command(command) end
                rec.page, rec.focus_index, rec.steam_offset = name, 1, 0
            end
        end
        local function action(command, payload)
            return function() send_bridge_command(command, payload) end
        end
        local title = "STEAM MATCHMAKING"
        local lobby = match.lobby
        local function password_row()
            rows[#rows + 1] = {
                id = "steam_password", label = match.password_set and "PASSWORD ENTERED" or "LOBBY PASSWORD",
                text_field = "steam_password", text_value = "", secret = true,
                desc = "Enter the lobby password. Press Enter to submit or Esc to cancel.",
            }
        end
        if match.status and match.status ~= "" then
            row("steam_status", match.busy and "CONTACTING STEAM..." or "STEAM STATUS", nil, match.status)
        end

        if page_id == "steam_match_host" then
            title = "HOST STEAM LOBBY"
            rows[#rows + 1] = {id = "steam_match_name", label = "LOBBY NAME", text_field = "lobby_name",
                text_value = host.lobby_name or "Kaffeins Co-op", desc = "Name shown in Steam discovery."}
            rows[#rows + 1] = {id = "steam_match_act", label = "< " .. string.upper(host.act or "Act 1") .. " >",
                desc = "Choose the starting act.",
                action = action("cycle_host_option", {option = "act"}),
                step = function(delta) send_bridge_command("cycle_host_option", {option = "act", delta = delta}) end}
            row("steam_match_capacity", "LOBBY CAPACITY: " .. tostring(host.capacity or 4),
                action("cycle_host_option", {option = "capacity"}))
            local access_label = ({friends_only = "STEAM FRIENDS ONLY", password = "PASSWORD ONLY"})[match.access]
            row("steam_match_access", access_label or "OPEN", action("steam_match_access"),
                "Choose Open, Password Only, or Steam Friends Only.")
            if match.access == "password" and not lobby then password_row() end
            if not match.busy and not lobby then
                row("steam_create", "CREATE STEAM LOBBY", action("steam_match_host"))
            end
        elseif page_id == "steam_match_browse" or page_id == "steam_match_invites" then
            local invites = page_id == "steam_match_invites"
            title = invites and "INVITE STEAM FRIENDS" or "FIND STEAM LOBBIES"
            local data = invites and match.friends or match.results
            data = data or {}
            local offset = record.steam_offset or 0
            if offset >= #data then offset = 0 end
            for i = offset + 1, math.min(offset + 5, #data) do
                local item = data[i]
                local desc = not invites and ((item.act or "") .. " | "
                    .. (({friends_only = "Friends Only", password = "Password Only"})[item.access] or "Open")
                    .. (item.ready and " | In game" or " | Waiting")) or "Send this Steam friend a lobby invitation."
                row("steam_result_" .. i, item.name, action(invites and "steam_match_invite" or "steam_match_join",
                    {id = item.id}), desc)
            end
            if #data == 0 then row("steam_empty", invites and "NO STEAM FRIENDS FOUND" or "NO LOBBIES FOUND") end
            if #data > 5 then
                row("steam_more", "NEXT PAGE", function(rec)
                    rec.steam_offset = offset + 5 < #data and offset + 5 or 0
                end)
            end
            if not invites then row("steam_refresh", "REFRESH", action("steam_match_refresh")) end
        end

        if lobby and page_id ~= "steam_match_invites" then
            if page_id ~= "steam_match" then
                rows = {}
                if match.status and match.status ~= "" then row("steam_status", "STEAM STATUS", nil, match.status) end
            end
            title = "STEAM LOBBY"
            row("steam_lobby_info", lobby.name, nil, (lobby.act or "") .. " | "
                .. tostring(lobby.count or 0) .. "/" .. tostring(lobby.capacity or 0))
            if lobby.access == "password" and not lobby.ready and match.owner then password_row()
            elseif lobby.access == "password" and not match.owner then password_row() end
            row("steam_play", match.owner and "START ACT" or "JOIN ACT", action("steam_match_play"),
                "Travel becomes available to guests when the host finishes loading.")
            if match.owner then
                row("steam_invite", "INVITE FRIENDS", page("steam_match_invites", "steam_match_friends"))
            end
            row("steam_leave", "LEAVE LOBBY", action("steam_match_leave"))
        elseif page_id == "steam_match" then
            row("steam_match_new", "HOST STEAM LOBBY", page("steam_match_host"))
            row("steam_match_list", "FIND STEAM LOBBIES", page("steam_match_browse", "steam_match_refresh"))
            if match.invite and match.invite ~= "" then
                row("steam_accept", "OPEN STEAM INVITATION", action("steam_match_join", {id = match.invite}))
            end
        end
        if match.busy then row("steam_cancel", "CANCEL REQUEST", action("steam_match_leave")) end
        row("back", "BACK", page(page_id == "steam_match" and "steam" or "steam_match"))
        return title, rows
    end

    if page_id == "host" then
        return "HOST A GAME", {
            {
                id = "host_name",
                label = "LOBBY NAME",
                text_field = "lobby_name",
                text_value = tostring(host.lobby_name or "Kaffeins Co-op"),
                desc = "Enter to edit the lobby name. Enter saves and Esc cancels.",
            },
            {
                id = "host_act",
                label = "<  " .. string.upper(tostring(host.act or "Act 1")) .. "  >",
                desc = "Left or Right changes the starting Act. Enter selects the next Act.",
                action = function() send_bridge_command("cycle_host_option", { option = "act" }) end,
                step = function(delta) send_bridge_command("cycle_host_option", { option = "act", delta = delta }) end,
            },
            {
                id = "host_cap",
                label = "MAX PLAYERS: " .. tostring(host.capacity or 4),
                slider_id = "capacity",
                slider_value = cap_to_slider(host.capacity),
                desc = "Drag slider or press Left/Right/Enter to set max players (2, 3, 4, 6, 8).",
                action = function() send_bridge_command("cycle_host_option", { option = "capacity" }) end,
            },
            {
                id = "host_access",
                label = "ACCESS: " .. string.upper(tostring(host.access_mode or "open")),
                desc = "Switch between OPEN, PASSWORD, and FRIENDS_ONLY access modes.",
                action = function() send_bridge_command("cycle_host_option", { option = "access_mode" }) end,
                step = function(delta) send_bridge_command("cycle_host_option", { option = "access_mode", delta = delta }) end,
            },
            {
                id = "create_lobby",
                label = "CREATE & HOST LOBBY",
                desc = "Starts the lobby server on " .. tostring(st.lan_ip or "127.0.0.1") .. ":8765 and opens your room.",
                action = function(rec)
                    send_bridge_command("host_lobby")
                    rec.page = "lobby"
                    rec.focus_index = 1
                end,
            },
            {
                id = "back",
                label = "BACK",
                desc = "Return to Multiplayer.",
                action = function(rec) rec.page = "multiplayer"; rec.focus_index = 1 end,
            },
        }
    end

    if page_id == "browse" then
        local rows = {
            {
                id = "refresh",
                label = "REFRESH LOBBIES",
                desc = "Query " .. tostring(st.server_address or "127.0.0.1:8765") .. " for active lobbies.",
                action = function() send_bridge_command("refresh_lobbies") end,
            },
            {
                id = "browse_server",
                label = "SERVER IP",
                text_field = "server_address",
                text_value = tostring(st.server_address or "127.0.0.1:8765"),
                desc = "Type a friend's LAN IP:8765 or click to switch servers.",
                action = function()
                    send_bridge_command("cycle_host_option", { option = "server_address" })
                    send_bridge_command("refresh_lobbies")
                end,
            },
        }
        local lobbies = st.lobbies or {}
        if #lobbies == 0 then
            rows[#rows + 1] = {
                id = "empty_lobbies",
                label = "(NO ACTIVE LOBBIES FOUND)",
                desc = "No lobbies found at " .. tostring(st.server_address or "127.0.0.1:8765") .. ". Host a game or refresh.",
                action = function() send_bridge_command("refresh_lobbies") end,
            }
        else
            for i = 1, math.min(#lobbies, MAX_MENU_ROWS - 3) do
                local l = lobbies[i]
                local lid = tostring(l.id or "")
                rows[#rows + 1] = {
                    id = "join_" .. lid,
                    label = string.upper(tostring(l.name or "LOBBY")) .. "  [" .. tostring(l.act or "Act 1")
                        .. " | " .. tostring(l.players or 1) .. "/" .. tostring(l.capacity or 4) .. "]",
                    desc = "Host: " .. tostring(l.host or "Host") .. " | Access: " .. tostring(l.visibility or "open")
                        .. " | Click or press Enter/A to join.",
                    action = function(rec)
                        send_bridge_command("join_lobby", { lobby_id = lid })
                        rec.page = "lobby"
                        rec.focus_index = 1
                    end,
                }
            end
        end
        rows[#rows + 1] = {
            id = "back",
            label = "BACK",
            desc = "Return to Multiplayer.",
            action = function(rec) rec.page = "multiplayer"; rec.focus_index = 1 end,
        }
        return "FIND / JOIN A GAME", rows
    end

    if page_id == "lobby" then
        local rows = {}
        if session.active then
            local roster_lines = {
                "Room: " .. tostring(session.lobby_id or "") .. "  |  Address: " .. tostring(session.host_address or ""),
                "Act: " .. tostring(session.act or "Act 1") .. "  |  Access: " .. string.upper(tostring(session.visibility or "open"))
                    .. "  |  Status: " .. string.upper(tostring(session.status or "waiting")),
            }
            if type(session.players) == "table" then
                local names = {}
                for _, p in ipairs(session.players) do
                    local tag = (p.is_host and "[HOST] " or "") .. tostring(p.name or "Player") .. (p.ready and " (READY)" or "")
                    names[#names + 1] = tag
                end
                roster_lines[#roster_lines + 1] = "Players: " .. table.concat(names, ", ")
            end
            local roster_desc = table.concat(roster_lines, "\n")

            if session.role == "host" then
                rows[#rows + 1] = {
                    id = "start_match",
                    label = "START GAME  (" .. tostring(session.act or "Act 1") .. ")",
                    desc = roster_desc,
                    action = function() send_bridge_command("start_match") end,
                }
            end
            rows[#rows + 1] = {
                id = "toggle_ready",
                label = "READY: [" .. (session.ready and "YES" or "NO") .. "]",
                desc = roster_desc,
                action = function() send_bridge_command("toggle_ready") end,
            }
            rows[#rows + 1] = {
                id = "leave_lobby",
                label = "LEAVE / CLOSE LOBBY",
                desc = "Disconnect from this lobby and return to the Multiplayer menu.",
                action = function(rec)
                    send_bridge_command("leave_lobby")
                    rec.page = "multiplayer"
                    rec.focus_index = 1
                end,
            }
        else
            rows[#rows + 1] = {
                id = "lobby_wait",
                label = "CONNECTING TO LOBBY...",
                desc = tostring(st.status_message or "Waiting for lobby server response..."),
                action = function() send_bridge_command("refresh_lobbies") end,
            }
        end
        rows[#rows + 1] = {
            id = "back",
            label = "BACK",
            desc = "Return to Multiplayer (keeps lobby active).",
            action = function(rec) rec.page = "multiplayer"; rec.focus_index = 1 end,
        }
        return "MULTIPLAYER LOBBY", rows
    end

    if page_id == "mods" then
        local rows = {
            {
                id = "feat_mp",
                label = "MULTIPLAYER: [" .. on_off(features.multiplayer) .. "]",
                desc = "Core open-source multiplayer lobby and sync module.",
                action = function() send_bridge_command("toggle_feature", { id = "multiplayer" }) end,
            },
            {
                id = "feat_stab",
                label = "STABILITY FIXES: [" .. on_off(features.stability_fixes) .. "]",
                desc = "Enable crash diagnostics and startup compatibility patch integration.",
                action = function() send_bridge_command("toggle_feature", { id = "stability_fixes" }) end,
            },
            {
                id = "feat_fd",
                label = "FORCE DEATH RECOVERY: [" .. on_off(features.force_death) .. "]",
                desc = "Allow stuck players to trigger personal catch recovery without resetting others.",
                action = function() send_bridge_command("toggle_feature", { id = "force_death" }) end,
            },
            {
                id = "feat_emote",
                label = "EMOTE WHEEL: [" .. on_off(features.emote_wheel) .. "]",
                desc = "Enable radial emote wheel module.",
                action = function() send_bridge_command("toggle_feature", { id = "emote_wheel" }) end,
            },
        }
        local umods = st.ue4ss_mods or {}
        for i = 1, math.min(#umods, MAX_MENU_ROWS - 6) do
            local m = umods[i]
            local mid = tostring(m.id or "")
            rows[#rows + 1] = {
                id = "umod_" .. mid,
                label = "UE4SS: " .. string.upper(mid) .. " [" .. (m.enabled and "ON" or "OFF") .. "]",
                desc = m.core and "Core Kaffeins Patches native menu loader (always enabled)."
                    or ("Toggle UE4SS mod '" .. mid .. "' enabled.txt (applies on restart)."),
                action = function() send_bridge_command("toggle_ue4ss_mod", { id = mid }) end,
            }
        end
        rows[#rows + 1] = {
            id = "reset_defaults",
            label = "RESET MODS TO DEFAULTS",
            desc = "Restore all Kaffeins Patches toggles and modifiers to defaults.",
            action = function() send_bridge_command("reset_defaults") end,
        }
        rows[#rows + 1] = {
            id = "back",
            label = "BACK",
            desc = "Return to Kaffeins Patches.",
            action = function(rec) rec.page = "root"; rec.focus_index = 2 end,
        }
        return "MODS & TOGGLES", rows
    end

    if page_id == "modifiers" then
        return "NEIGHBOR MODIFIERS", {
            {
                id = "mod_speed",
                label = "SPEED  " .. string.upper(tostring(mods.neighbor_speed or "Default (1.0x)")),
                slider_id = "neighbor_speed",
                slider_value = speed_to_slider(mods.neighbor_speed_id),
                desc = "Drag slider or press Left/Right/Enter to change Neighbor speed.",
                action = function() send_bridge_command("toggle_modifier", { id = "neighbor_speed" }) end,
            },
            {
                id = "mod_second",
                label = "SECOND NEIGHBOR: [" .. on_off(mods.second_neighbor) .. "]",
                desc = "Adds a second Neighbor in free-roam sections (suspends during story cutscenes).",
                action = function() send_bridge_command("toggle_modifier", { id = "second_neighbor" }) end,
            },
            {
                id = "mod_detect",
                label = "RANGE  " .. string.upper(tostring(mods.detection_range or "Default (1.0x)")),
                slider_id = "detection_range",
                slider_value = detect_to_slider(mods.detection_range_id),
                desc = "Drag slider or press Left/Right/Enter to change Neighbor detection range.",
                action = function() send_bridge_command("toggle_modifier", { id = "detection_range" }) end,
            },
            {
                id = "reset_mods",
                label = "RESET MODIFIERS",
                desc = "Restore all Neighbor modifiers to vanilla defaults.",
                action = function() send_bridge_command("reset_defaults") end,
            },
            {
                id = "back",
                label = "BACK",
                desc = "Return to Kaffeins Patches.",
                action = function(rec) rec.page = "root"; rec.focus_index = 3 end,
            },
        }
    end

    local installed = patch.installed == true
    return "PATCHES & STABILITY", {
        {
            id = "install_patch",
            label = installed and "STEAM STARTUP PATCH" or "INSTALL STARTUP PATCH",
            icon = installed and "check" or "install",
            desc = tostring(patch.message or "Applies tinyBuild's OPENSSL_ia32cap workaround safely to Steam Launch Options."),
            action = function() if not installed then send_bridge_command("install_startup_patch") end end,
        },
        {
            id = "remove_patch",
            label = "REMOVE STEAM STARTUP PATCH",
            desc = "Safely removes the OPENSSL_ia32cap wrapper while preserving any custom Steam launch arguments.",
            action = function() send_bridge_command("remove_startup_patch") end,
        },
        {
            id = "run_diag",
            label = "RUN STABILITY DIAGNOSTICS",
            desc = tostring(st.diagnostics_summary or "Scan Steam build, crash logs, and environment."),
            action = function() send_bridge_command("run_diagnostics") end,
        },
        {
            id = "export_diag",
            label = "EXPORT DIAGNOSTIC BUNDLE",
            desc = "Save a privacy-scrubbed JSON diagnostic bundle to work/diagnostics/.",
            action = function() send_bridge_command("export_diagnostics") end,
        },
        {
            id = "back",
            label = "BACK",
            desc = "Return to Kaffeins Patches.",
            action = function(rec) rec.page = "root"; rec.focus_index = 4 end,
        },
    }
end

-- Submenu rendering & native control sync
local function editing(box)
    local ok, focus = method(box, "HasKeyboardFocus")
    if ok and focus then return true end
    -- UEditableTextBox delegates keyboard input to an inner Slate widget.
    local child_ok, child = method(box, "HasFocusedDescendants")
    return child_ok and child == true
end

local function finish_edit(record, cancel)
    local row = record.editing
    if not row then return end
    if not cancel and row.field == "steam_target" and record.pending_steam_keys and #record.pending_steam_keys > 0 and not record.native_text_works then
        local live = get_text_string(row.textbox)
        if live ~= (record.edit_buffer or "") then
            record.edit_buffer = live
            record.native_text_works = true
        else
            local buf_pending = record.edit_buffer or live or ""
            for _, item in ipairs(record.pending_steam_keys) do
                if item.kind == "digit" then
                    if #buf_pending < 17 then buf_pending = buf_pending .. item.ch end
                elseif item.kind == "backspace" then
                    if #buf_pending > 0 then buf_pending = buf_pending:sub(1, #buf_pending - 1) end
                elseif item.kind == "clear" then
                    buf_pending = ""
                end
            end
            record.edit_buffer = buf_pending
            record.edit_fallback_used = true
            set_text(row.textbox, buf_pending)
        end
    end
    local buf = record.edit_buffer
    record.editing = nil
    record.edit_started_at = nil
    record.edit_buffer = nil
    record.edit_fallback_used = nil
    record.pending_steam_keys = nil
    local raw = get_text_string(row.textbox)
    if type(buf) == "string" and (raw == "" and buf ~= "" or (row.field == "steam_target" and buf ~= raw)) then
        raw = buf
    end
    local text = raw:match("^%s*(.-)%s*$")
    if row.field == "steam_password" then
        local st = state_or_default()
        if not cancel and type(st.pid) == "number" and #raw <= 128 then
            local slot = tostring(command_seq + 1)
            local path = BRIDGE_RUNTIME .. "\\steam-password-" .. st.pid .. "-" .. slot .. ".tmp"
            local file = io.open(path, "wb")
            if file then
                local ok = file:write(raw)
                local closed = file:close()
                if ok and closed then
                    send_bridge_command("steam_match_password", {slot = slot})
                else
                    os.remove(path)
                    report_failure("bridge.password_input", "temporary password write failed")
                end
            else
                report_failure("bridge.password_input", "temporary password file unavailable")
            end
        end
        set_text(row.textbox, "")
        row.last_text_val = ""
    elseif cancel or (text == "" and row.field ~= "steam_target") then
        set_text(row.textbox, row.last_text_val or "")
        log("Edit cancelled for '" .. tostring(row.field) .. "'.")
    elseif text ~= row.last_text_val then
        if not (row.last_text_val == nil and text == "") then
            row.last_text_val = text
            set_text(row.textbox, text)
            row.text_ack = send_bridge_command("set_host_text", { field = row.field, value = text })
            log("Committed textbox '" .. tostring(row.field) .. "' len=" .. tostring(#text) .. ".")
        end
    end
    local pc = get_player_controller()
    local wbl = class_object("/Script/UMG.Default__WidgetBlueprintLibrary")
    if valid(pc) and valid(wbl) then
        method(wbl, "SetInputMode_GameAndUIEx", pc, record.title, 0, false)
    end
    if editing(row.textbox) then method(record.title, "SetKeyboardFocus") end
    record.needs_refresh = true
end

local function begin_edit(record, row)
    if not row or not valid(row.textbox) then return end
    if record.editing == row then return end
    if record.editing then finish_edit(record, false) end
    record.editing = row
    record.edit_started_at = os.clock()
    record.edit_fallback_used = false
    record.native_text_works = false
    record.pending_steam_keys = nil
    local initial = get_text_string(row.textbox)
    if row.field == "steam_password" then
        initial = ""
    elseif initial == "" and type(row.last_text_val) == "string" then
        initial = row.last_text_val
    end
    record.edit_buffer = initial
    method(row.textbox, "SetIsReadOnly", false)
    method(row.textbox, "SetIsEnabled", true)
    pcall(function() row.textbox.IsReadOnly = false end)
    local pc = get_player_controller()
    local wbl = class_object("/Script/UMG.Default__WidgetBlueprintLibrary")
    if valid(pc) then
        pcall(function() pc.bShowMouseCursor = true end)
        if valid(wbl) then
            method(wbl, "SetInputMode_UIOnlyEx", pc, row.textbox, 0)
        end
        method(row.textbox, "SetUserFocus", pc)
    end
    method(row.textbox, "SetKeyboardFocus")
    local kb_ok, kb_focus = method(row.textbox, "HasKeyboardFocus")
    local ch_ok, ch_focus = method(row.textbox, "HasFocusedDescendants")
    local ro_val = property(row.textbox, "IsReadOnly")
    log("Focused textbox for '" .. tostring(row.field)
        .. "' kb_focus=" .. tostring(kb_ok and kb_focus or false)
        .. " child_focus=" .. tostring(ch_ok and ch_focus or false)
        .. " read_only=" .. tostring(ro_val)
        .. " len=" .. tostring(#initial) .. ".")
    record.needs_refresh = true
end

local function acknowledged(id)
    return not id or (state_or_default().last_command_id or 0) >= id
end

local function refresh_submenu_ui(record)
    if not record or not record.open or not record.submenu then return end
    local page_title, rows = build_page_spec(record.page or "root", record)
    record.page_rows = rows
    if record.focus_index < 1 then record.focus_index = 1 end
    if record.focus_index > #rows then record.focus_index = #rows end

    if valid(record.submenu.header) then
        set_text(record.submenu.header, page_title)
    end

    for i = 1, MAX_MENU_ROWS do
        local slot_row = record.submenu.rows[i]
        local data = rows[i]
        if slot_row and valid(slot_row.root) then
            if data then
                method(slot_row.root, "SetVisibility", 0)
                local width = (data.slider_id or data.text_field) and 480 or 985
                local size = math.max(24, math.min(42, math.floor(width / (0.89 * math.max(1, #data.label)))))
                if slot_row.font_size ~= size then
                    apply_stock_font(slot_row.label, record.title, size)
                    slot_row.font_size = size
                end
                local label = data.label
                if i == 1 then
                    method(slot_row.install_icon, "SetVisibility", data.icon == "install" and 3 or 1)
                    method(slot_row.check_icon, "SetVisibility", data.icon == "check" and 3 or 1)
                    if data.icon and not valid(slot_row[data.icon .. "_icon"]) then
                        label = data.icon == "check" and "STARTUP PATCH INSTALLED" or "INSTALL STARTUP PATCH"
                    end
                end
                set_text(slot_row.label, label)
                local active = i == record.focus_index
                if slot_row.active ~= active then
                    method(slot_row.image, "SetRenderOpacity", active and 1 or 0)
                    slot_row.active = active
                end

                if valid(slot_row.slider) then
                    if data.slider_id then
                        method(slot_row.slider, "SetVisibility", 0)
                        if slot_row.slider_id ~= data.slider_id then
                            slot_row.slider_id = data.slider_id
                            slot_row.slider_ack, slot_row.last_slider_val = nil, nil
                        end
                        local hover_ok, hovered = method(slot_row.slider, "IsHovered")
                        if type(data.slider_value) == "number" and acknowledged(slot_row.slider_ack)
                            and (slot_row.last_slider_val == nil or not (hover_ok and hovered))
                            and slot_row.last_slider_val ~= data.slider_value then
                            method(slot_row.slider, "SetValue", data.slider_value)
                            slot_row.last_slider_val = data.slider_value
                        end
                    else
                        method(slot_row.slider, "SetVisibility", 1)
                    end
                end
                if valid(slot_row.textbox) then
                    local tb_vis_target = valid(slot_row.textbox_box) and slot_row.textbox_box or slot_row.textbox
                    if data.text_field then
                        method(tb_vis_target, "SetVisibility", valid(slot_row.textbox_box) and 4 or 0)
                        method(slot_row.textbox, "SetVisibility", 0)
                        if slot_row.field ~= data.text_field then
                            slot_row.field = data.text_field
                            slot_row.text_ack, slot_row.last_text_val = nil, nil
                            method(slot_row.textbox, "SetIsPassword", data.secret == true)
                        end
                        if record.editing ~= slot_row and not editing(slot_row.textbox)
                            and acknowledged(slot_row.text_ack) and data.text_value ~= slot_row.last_text_val then
                            set_text(slot_row.textbox, data.text_value)
                            slot_row.last_text_val = data.text_value
                        end
                    else
                        method(tb_vis_target, "SetVisibility", 1)
                        method(slot_row.textbox, "SetVisibility", 1)
                    end
                end
            else
                method(slot_row.root, "SetVisibility", 1)
                slot_row.hovered = false
            end
        end
    end

    local focused = rows[record.focus_index]
    local st = state_or_default()
    local detail_lines = {}
    if disconnect_notice and os.clock() <= disconnect_notice_until then
        detail_lines[#detail_lines + 1] = "NOTICE: " .. tostring(disconnect_notice)
    elseif disconnect_notice and os.clock() > disconnect_notice_until then
        disconnect_notice = nil
    end
    if record.editing then
        local field_name = tostring(record.editing.field or "input")
        local shown = field_name == "steam_password"
            and string.rep("*", #(record.edit_buffer or ""))
            or (record.edit_buffer or "")
        detail_lines[#detail_lines + 1] = "Editing " .. field_name .. ": [" .. shown .. "]"
            .. (field_name == "steam_target"
                and "  (Type digits 0-9, Backspace, Ctrl+V to paste, Enter to save, Esc to cancel)"
                or "  (Enter to save, Esc to cancel)")
    elseif focused and focused.desc then
        detail_lines[#detail_lines + 1] = focused.desc
    end
    if st.status_message and st.status_message ~= "" and st.status_message ~= "Ready." then
        detail_lines[#detail_lines + 1] = "Status: " .. tostring(st.status_message)
    end


    if valid(record.submenu.details) then
        set_text(record.submenu.details, table.concat(detail_lines, "\n"))
    end
end

local function activate_submenu_row(record, index, source)
    if not record or not record.open or not record.page_rows then return end
    local now = os.clock()
    if record.activated_at and now - record.activated_at < 0.15 then return end
    if record.row_activated_at and (now - record.row_activated_at) < 0.16 then return end
    local row = record.page_rows[index]
    if not row then return end
    record.row_activated_at = now
    record.focus_index = index
    log("Submenu action '" .. tostring(row.id) .. "' via " .. tostring(source) .. ".")
    if record.editing then finish_edit(record, false) end
    if row.text_field then
        begin_edit(record, record.submenu.rows[index])
        return
    end
    if type(row.action) == "function" then
        safe_call("menu.action." .. tostring(row.id), row.action, record)
    end
    if record.open then
        refresh_submenu_ui(record)
    end
end

local function set_stock_buttons_visible(record, visible)
    if not record or not valid(record.panel) then return end
    if not visible then
        record.saved_stock_vis = {}
        local count_ok, count = method(record.panel, "GetChildrenCount")
        if count_ok and type(count) == "number" and count > 0 then
            local submenu_root = record.submenu and record.submenu.root or nil
            for i = 0, count - 1 do
                local ok, child = method(record.panel, "GetChildAt", i)
                if ok and valid(child) and child ~= record.widget and child ~= submenu_root then
                    local v_ok, prev_vis = method(child, "GetVisibility")
                    record.saved_stock_vis[#record.saved_stock_vis + 1] = {
                        widget = child,
                        vis = (v_ok and type(prev_vis) == "number") and prev_vis or 0,
                    }
                    method(child, "SetVisibility", 1)
                end
            end
        else
            local stock_names = {
                "BT_Continue", "BT_NewGame", "BT_Load", "BT_LoadGame",
                "BT_Settings", "BT_Options", "BT_Modding", "BT_Exit", "BT_Quit",
            }
            for _, name in ipairs(stock_names) do
                local btn = property(record.title, name)
                if valid(btn) then
                    local v_ok, prev_vis = method(btn, "GetVisibility")
                    record.saved_stock_vis[#record.saved_stock_vis + 1] = {
                        widget = btn,
                        vis = (v_ok and type(prev_vis) == "number") and prev_vis or 0,
                    }
                    method(btn, "SetVisibility", 1)
                end
            end
        end
        if record.title_row and valid(record.title_row.root) then
            method(record.title_row.root, "SetVisibility", 1)
        end
    else
        if type(record.saved_stock_vis) == "table" then
            for _, entry in ipairs(record.saved_stock_vis) do
                if valid(entry.widget) then
                    method(entry.widget, "SetVisibility", entry.vis)
                end
            end
            record.saved_stock_vis = nil
        end
        if record.title_row and valid(record.title_row.root) then
            method(record.title_row.root, "SetVisibility", 0)
        end
    end
end

local function set_menu_open(record, should_open, source)
    if current ~= record or not valid(record.title) then return end
    local ok, in_viewport = method(record.title, "IsInViewport")
    if not ok or not in_viewport then return end

    local now = os.clock()
    if record.activated_at and (now - record.activated_at) < 0.18 then return end
    if record.open == should_open then return end

    record.activated_at = now
    record.open = should_open

    if should_open then
        select_title_entry(record)
        record.title.CurScreen = PATCH_SCREEN
        ensure_bridge_running_async()
        read_bridge_state()
        record.page = "root"
        record.focus_index = 1
        if record.submenu and valid(record.submenu.root) then
            set_stock_buttons_visible(record, false)
            method(record.submenu.root, "SetVisibility", 0)
            refresh_submenu_ui(record)
        end
        log("Title panel opened by " .. source .. ".")
    else
        if record.submenu and valid(record.submenu.root) then
            method(record.submenu.root, "SetVisibility", 1)
            set_stock_buttons_visible(record, true)
        end
        if record.editing then
            record.editing = nil
            record.edit_buffer = nil
            record.edit_started_at = nil
            record.edit_fallback_used = nil
        end
        record.title.CurScreen = record.screen
        method(record.title, "SetKeyboardFocus")
        log("Title panel closed by " .. source .. ".")
    end
end

local function activate_title_entry(record, source)
    if current ~= record then return end
    if not record.open and record.title.CurScreen == record.screen then set_menu_open(record, true, source) end
end

-- Unified directional / accept / back handler shared by BOTH Arrow Keybinds AND Controller D-Pad/A/B
local function handle_nav(record, dir, source)
    if current ~= record or not valid(record.title) then return end
    if record.open and record.editing then
        if dir == "accept" or dir == "back" then
            finish_edit(record, dir == "back")
        end
        return
    end

    if not record.open then
        -- Native PressUp/PressDown already move through ButtonsMenuPause.
        if dir == "accept" and record.title.SelectorMenuPause == record.entry_index then
            activate_title_entry(record, source)
        end
        return
    end

    -- Submenu open navigation
    local row_count = record.page_rows and #record.page_rows or 0
    if row_count == 0 then return end

    if dir == "up" then
        record.focus_index = ((record.focus_index - 2) % row_count) + 1
        refresh_submenu_ui(record)
    elseif dir == "down" then
        record.focus_index = (record.focus_index % row_count) + 1
        refresh_submenu_ui(record)
    elseif dir == "left" or dir == "right" then
        local row = record.page_rows[record.focus_index]
        if row and row.slider_id then
            local control = record.submenu.rows[record.focus_index]
            local intervals = SLIDER_INTERVALS[row.slider_id]
            local index = math.floor((control.last_slider_val or row.slider_value) * intervals + 0.5)
            local value = math.max(0, math.min(intervals, index + (dir == "right" and 1 or -1))) / intervals
            control.last_slider_val = value
            method(control.slider, "SetValue", value)
            control.slider_ack = send_bridge_command("set_slider", { id = row.slider_id, value = value })
        elseif row and type(row.step) == "function" then
            row.step(dir == "right" and 1 or -1)
        end
    elseif dir == "accept" then
        activate_submenu_row(record, record.focus_index, source)
    elseif dir == "back" then
        if record.page == "root" then
            set_menu_open(record, false, source)
        elseif record.page:match("^steam_match") then
            record.page = record.page == "steam_match" and "steam" or "steam_match"
            record.focus_index = 1
            refresh_submenu_ui(record)
        elseif record.page == "host" or record.page == "browse" or record.page == "lobby" or record.page == "steam" then
            record.page = "multiplayer"
            record.focus_index = 1
            refresh_submenu_ui(record)
        else
            record.page = "root"
            record.focus_index = 1
            refresh_submenu_ui(record)
        end
    end
end

local function detach()
    local record = current
    if not record then return end
    current = nil
    if record.loop then pcall(CancelDelayedAction, record.loop) end
    if record.open and valid(record.title) then
        record.title.CurScreen = record.screen
        set_stock_buttons_visible(record, true)
    end
    remove_selector_entry(record)
    restore_title_backdrop(record.backdrop_info)
    if record.title_row then
        unbind_button_click(record.title_row.button)
    end
    if record.submenu and record.submenu.rows then
        for _, r in ipairs(record.submenu.rows) do
            unbind_button_click(r.button)
        end
    end
    if valid(record.widget) then method(record.widget, "RemoveFromParent") end
    if record.submenu and valid(record.submenu.root) then method(record.submenu.root, "RemoveFromParent") end
    log("Title probe removed.")
end

local function build_submenu(outer, title, record)
    -- Wrap the entire submenu in Hello Neighbor's own translucent Back1 backdrop!
    local wrapper = construct("/Script/UMG.Overlay", outer)
    local backdrop = construct("/Script/UMG.Image", outer)
    local stack = construct("/Script/UMG.VerticalBox", outer)
    if not stack then return nil end

    local header = construct("/Script/UMG.TextBlock", outer)
    if not header or not set_text(header, menu_title) then
        method(stack, "RemoveFromParent")
        return nil
    end
    apply_stock_font(header, title, 52)
    add_to_vbox(stack, header, { Left = 42, Top = 12, Right = 0, Bottom = 14 })

    local rows = {}
    for i = 1, MAX_MENU_ROWS do
        local row = build_hn_button_row(outer, title, "", 42, 42, true)
        if not row then break end
        method(row.root, "SetVisibility", 1)
        add_to_vbox(stack, row.root, 18)
        if i == 1 and valid(row.controls) then
            local arrow = {{15,1,6,23}, {2,29,32,5}, {2,24,5,6}, {29,24,5,6}}
            local check = {}
            for n = 0, 3 do
                arrow[#arrow+1] = {6+3*n,12+3*n,6,6}
                arrow[#arrow+1] = {24-3*n,12+3*n,6,6}
                check[#check+1] = {1+3*n,15+3*n,6,6}
            end
            for n = 1, 7 do check[#check+1] = {10+3*n,24-3*n,5,6} end
            row.install_icon = add_patch_icon(outer, row.controls, arrow)
            row.check_icon = add_patch_icon(outer, row.controls, check, stock_check)
        end
        local row_index = i
        row.click_bound = bind_button_click(row.button, function(src)
            activate_submenu_row(record, row_index, src)
        end)
        rows[i] = row
    end

    local details_container = construct("/Script/UMG.Overlay", outer)
    local details_bg = construct("/Script/UMG.Image", outer)
    local details = construct("/Script/UMG.TextBlock", outer)
    if details and set_text(details, "") then
        apply_stock_font(details, title, 29)
        -- 4.20 does not expose SetAutoWrapText on every TextBlock.
        pcall(function() details.WrapTextAt = 930 end)
        pcall(function() details.AutoWrapText = true end)
        local bg_tex = class_object(stock_panel_bg) or class_object(stock_shape)
        if details_container and details_bg and bg_tex then
            method(details_bg, "SetBrushFromTexture", bg_tex, false)
            method(details_bg, "SetVisibility", 3)
            method(details_bg, "SetColorAndOpacity", { R = 0, G = 0, B = 0, A = 0.82 })
            add_to_overlay(details_container, details_bg, 0, 0)
            add_to_overlay(details_container, details, 0, 2, { Left = 42, Top = 18, Right = 72, Bottom = 18 })
            add_to_vbox(stack, details_container, 16)
        else
            add_to_vbox(stack, details, 14)
        end
    end

    local root = stack
    local back_tex = class_object(stock_backdrop) or class_object(stock_panel_bg)
    if wrapper and backdrop and back_tex then
        method(backdrop, "SetBrushFromTexture", back_tex, false)
        method(backdrop, "SetVisibility", 3)
        method(backdrop, "SetRenderOpacity", 0.54)
        if add_to_overlay(wrapper, backdrop, 0, 0)
            and add_to_overlay(wrapper, stack, 0, 0, { Left = 28, Top = 24, Right = 28, Bottom = 24 }) then
            root = wrapper
            log("Attached Hello Neighbor Back1 translucent backdrop to Kaffeins Patches submenu.")
        end
    end

    method(root, "SetVisibility", 1)
    return {
        root = root,
        backdrop = backdrop,
        stack = stack,
        header = header,
        rows = rows,
        details = details,
    }
end

-- Per-frame game-thread poll: hover highlights, native slider/textbox sync, controller polling, bridge refresh.
local function poll_tick(record)
    if current ~= record then return end
    if not valid(record.title) or not record.title_row or not valid(record.title_row.button) then
        detach()
        return
    end
    local viewport_ok, in_viewport = method(record.title, "IsInViewport")
    if not viewport_ok or not in_viewport then
        detach()
        return
    end

    local now = os.clock()
    if (record.open or #outbox > 0) and (not record.last_bridge_read or now - record.last_bridge_read >= 0.1) then
        record.last_bridge_read = now
        local loaded = read_bridge_state()
        flush_commands()
        if record.open and loaded and os.time() - (loaded.ts or 0) > 6 then
            ensure_bridge_running_async()
        elseif record.open and loaded then
            if not loaded.launch_command and not loaded.coop_active and loaded.protected_session
                and loaded.protected_session ~= "" and record.released_session ~= loaded.protected_session then
                record.released_session = loaded.protected_session
                send_bridge_command("coop_title", {token=loaded.protected_session})
            end
            if loaded.launch_command and execute_launch_command(loaded.launch_command) then
                -- Retire the poll while the title widgets still belong to this world.
                -- A delayed hover read after OpenLevel can access a freed UWidget.
                if coop_runtime and coop_runtime.current then detach() end
                return
            end
            record.needs_refresh = true
        end
    end
    if not valid(record.pc) then record.pc = get_player_controller() end
    local pc = record.pc

    local function pad_pressed(name, keys)
        local down = false
        if valid(pc) then
            for _, k in ipairs(keys) do
                if is_key_down(pc, k) then down = true; break end
            end
        end
        local prev = record.keys[name] == true
        record.keys[name] = down
        return down and not prev
    end

    if pad_pressed("pad_up", { "Gamepad_DPad_Up", "Gamepad_LeftStick_Up" }) then
        handle_nav(record, "up", "controller")
    elseif pad_pressed("pad_down", { "Gamepad_DPad_Down", "Gamepad_LeftStick_Down" }) then
        handle_nav(record, "down", "controller")
    elseif pad_pressed("pad_left", { "Gamepad_DPad_Left", "Gamepad_LeftStick_Left" }) then
        handle_nav(record, "left", "controller")
    elseif pad_pressed("pad_right", { "Gamepad_DPad_Right", "Gamepad_LeftStick_Right" }) then
        handle_nav(record, "right", "controller")
    elseif pad_pressed("pad_a", { "Gamepad_FaceButton_Bottom" }) then
        handle_nav(record, "accept", "controller")
        return
    elseif pad_pressed("pad_b", { "Gamepad_FaceButton_Right" }) then
        handle_nav(record, "back", "controller")
        return
    end

    if not record.open then
        local btn = record.button
        local ok, hovered = method(btn, "IsHovered")
        if ok and hovered and not record.title_row.hovered then
            select_title_entry(record)
        end
        record.title_row.hovered = ok and hovered
        local active = record.title.SelectorMenuPause == record.entry_index
        if active ~= record.title_row.active then
            method(record.title_row.image, "SetRenderOpacity", active and 1 or 0)
            record.title_row.active = active
        end
        local p_ok, pressed = method(btn, "IsPressed")
        if p_ok and type(pressed) == "boolean" then
            if pressed and not record.title_row.pressed and not record.title_row.click_bound then
                activate_title_entry(record, "button press")
            end
            record.title_row.pressed = pressed
        end
    else
        -- Poll native sliders & textboxes for live edits
        local row_count = record.page_rows and #record.page_rows or 0
        for i = 1, row_count do
            local r = record.submenu and record.submenu.rows[i]
            local data = record.page_rows[i]
            if r and data then
                if valid(r.slider) and data.slider_id then
                    local v_ok, val = method(r.slider, "GetValue")
                    if v_ok and type(val) == "number" and r.last_slider_val ~= nil
                        and math.abs(val - r.last_slider_val) > 0.001 then
                        r.last_slider_val = val
                        r.slider_ack = send_bridge_command("set_slider", { id = data.slider_id, value = val })
                    end
                end
                if valid(r.textbox) and data.text_field then
                    if editing(r.textbox) then
                        record.editing = r
                        record.focus_index = i
                    end
                    -- Keep edit_buffer synced with native UEditableTextBox edits; NEVER auto-cancel
                    -- edit mode just because HasKeyboardFocus() returns false on UE 4.20!
                    if record.editing == r then
                        local live = get_text_string(r.textbox)
                        if live ~= (record.edit_buffer or "") and (not record.edit_fallback_used or #live > #(record.edit_buffer or "")) then
                            record.edit_buffer = live
                            record.native_text_works = true
                            record.needs_refresh = true
                        end
                    end
                end
                if valid(r.button) then
                    local h_ok, hov = method(r.button, "IsHovered")
                    local is_hov = (h_ok and hov == true)
                    if is_hov and not r.hovered and not record.editing then
                        record.focus_index = i
                        r.hovered = true
                        refresh_submenu_ui(record)
                    elseif not is_hov and r.hovered then
                        r.hovered = false
                        refresh_submenu_ui(record)
                    end
                    local p_ok, pr = method(r.button, "IsPressed")
                    if p_ok and type(pr) == "boolean" then
                        if pr and not r.pressed and not r.click_bound then
                            activate_submenu_row(record, i, "button press")
                        end
                        r.pressed = pr
                    end
                end
            end
        end

        if record.needs_refresh then
            record.needs_refresh = false
            refresh_submenu_ui(record)
        end
    end
end

local function start_poll(record)
    local tested, initial = method(record.title_row.button, "IsPressed")
    if not tested or type(initial) ~= "boolean" then return false end
    record.title_row.pressed = initial

    if type(LoopInGameThreadWithDelay) == "function" and type(CancelDelayedAction) == "function" then
        local ok, handle = pcall(LoopInGameThreadWithDelay, 16, function()
            safe_call("title.poll", poll_tick, record)
        end)
        if ok and type(handle) == "number" then
            record.loop = handle
            return true
        end
        report_failure("title.poll.register", handle)
    end
    if type(LoopAsync) == "function" then
        local queued = false
        return pcall(LoopAsync, 16, function()
            if current ~= record then return true end
            if not queued then
                queued = true
                ExecuteInGameThread(function()
                    queued = false
                    safe_call("title.poll", poll_tick, record)
                end)
            end
            return false
        end)
    end
    return false
end

local function attach()
    local target, failure = find_target()
    if not target then
        log_event("WARN", "title.attach", "Attach skipped - " .. tostring(failure) .. ".")
        return false
    end
    if current and current.panel == target.panel and valid(current.widget) then return true end
    detach()
    if StaticConstructObject == nil or FText == nil then
        log("Attach skipped - Widget construction or FText unavailable.")
        return false
    end

    local row_pad, row_h, row_v = sample_stock_vbox_slot(target.stock_button)

    -- BPW_StartGame uses separate Spacer widgets between its buttons.
    local _, size = method(target.stock_button, "GetDesiredSize")
    local row_height = property(size, "Y") or 0
    if row_height <= 0 then row_height = 78 end
    local _, index = method(target.panel, "GetChildIndex", target.exit_button)
    if type(index) == "number" and index > 0 then
        local _, spacer = method(target.panel, "GetChildAt", index - 1)
        local _, extent = method(spacer, "GetDesiredSize")
        local gap = property(extent, "Y")
        if type(gap) == "number" and gap > 0 and gap < row_height then
            row_pad.Top = row_pad.Top + gap
        end
    end

    if row_pad.Top == 0 then row_pad.Top = 40 end

    -- Match the stock label and its slot independently of the spacer.
    local title_row = build_hn_button_row(target.panel, target.title, menu_title, nil, nil, false)
    if not title_row then
        log("Attach skipped - runtime could not construct title button row.")
        return false
    end

    local record = {
        title = target.title,
        panel = target.panel,
        stock_button = target.stock_button,
        exit_button = target.exit_button,
        widget = title_row.root,
        title_row = title_row,
        button = title_row.button,
        label = title_row.label,
        open = false,
        page = "root",
        focus_index = 1,
        screen = target.title.CurScreen,
        keys = {},
    }
    record.close_menu = function(src) set_menu_open(record, false, src) end

    if not add_to_vbox(target.panel, title_row.root, row_pad, row_h, row_v) then
        method(title_row.root, "RemoveFromParent")
        log("Attach skipped - title panel slot unavailable.")
        return false
    end

    if not add_selector_entry(record) then
        method(record.widget, "RemoveFromParent")
        log("Could not register the title selector entry.")
        return false
    end
    current = record
    record.submenu = build_submenu(target.panel, target.title, record)
    if not record.submenu or not add_to_vbox(target.panel, record.submenu.root, 0, 0, 0) then
        detach()
        return false
    end

    -- Expand the stock backdrop once for the added row.
    record.backdrop_info = expand_title_backdrop(target.panel, row_pad.Top + row_height)

    title_row.click_bound = bind_button_click(title_row.button, function(src)
        activate_title_entry(record, src)
    end)

    start_poll(record)
    log("Interactive Kaffeins Patches native title menu attached.")

    -- Returning via the stock menu can destroy the pawn before coop.lua
    -- observes Start. Close the lobby here as well as on normal disconnect.
    local state = read_bridge_state()
    disconnect_return_pending = false
    -- A disconnect can leave the old world running until Unreal returns to
    -- the title. Keep slots isolated through that world's final autosave.
    if state and state.protected_session and state.protected_session ~= "" and not state.launch_command then
        send_bridge_command("coop_title", {token=state.protected_session})
    end
    if coop_runtime and coop_runtime.current then
        coop_runtime.shutdown()
        if state and state.coop_active then send_bridge_command("coop_stop") end
    end
    ensure_bridge_running_async()
    local system = class_object("/Script/Engine.Default__KismetSystemLibrary")
    local has_line, command_line = method(system, "GetCommandLine")
    if has_line and type(command_line) == "string" then
        local invite = command_line:match('%+connect_lobby%s+"?(%d+)')
        if invite and #invite <= 20 then send_bridge_command("steam_match_invite_received", {id = invite}) end
    end
    return true
end

local function diagnose()
    for _, name in ipairs({ title_class, "BP_WidgetStartMenu_C" }) do
        local ok, widgets = pcall(FindAllOf, name)
        local count = ok and type(widgets) == "table" and #widgets or 0
        local active = 0
        if count > 0 then
            for _, widget in ipairs(widgets) do
                local queried, in_viewport = method(widget, "IsInViewport")
                if queried and in_viewport then active = active + 1 end
            end
        end
        log(name .. " instances=" .. count .. " viewport=" .. active)
    end
    local target, failure = find_target()
    log(target and "Title panel located on the stock VerticalBox." or failure)
end

local function scheduled_attach(attempts_left)
    if pending then return end
    pending = true
    local remaining = type(attempts_left) == "number" and attempts_left or 20
    local try
    try = function()
        pending = false
        if current and valid(current.widget) then return end
        log("Title attachment attempt on game thread.")
        local ok, attached = safe_call("title.attach", attach)
        if ok and attached then return end
        if remaining > 0 and type(ExecuteInGameThreadWithDelay) == "function" then
            remaining = remaining - 1
            pending = true
            local scheduled = pcall(ExecuteInGameThreadWithDelay, 500, try)
            if not scheduled then pending = false end
        end
    end
    if type(ExecuteInGameThreadWithDelay) == "function" then
        local ok = pcall(ExecuteInGameThreadWithDelay, 16, try)
        if ok then return end
    end
    pending = false
end

if type(ExecuteInGameThread) ~= "function" or type(FindAllOf) ~= "function" then
    log("Required UE4SS game-thread or reflection API unavailable.")
    return
end

-- Register Arrow Keys, Enter, Escape, and Left Mouse Button via UE4SS Win32Async
-- so keyboard navigation works reliably even while Unreal is in UIOnly input mode!
-- In a loaded act UE4SS can report IsValid=false for a newly constructed
-- widget until the next object scan. Only accept fresh, typed objects with
-- the requested owner here. Never relax validity checks on cached actors.
local function pause_text(label, value)
    local ok, text = pcall(FText, tostring(value))
    return ok and method(label, "SetText", text)
end
local function pause_child(parent, name, child)
    if not method(parent, name, child) then return false end
    local ok, actual = method(child, "GetParent")
    return ok and actual and actual:GetAddress() == parent:GetAddress()
end
local function build_pause_row(outer, widget, text)
    local function allocate(kind)
        local class = class_object("/Script/UMG." .. kind)
        if not class then return nil end
        local ok, obj = pcall(StaticConstructObject, class, outer)
        if not ok or not obj or obj:GetAddress() == 0 then return nil end
        local checked, matches = method(obj, "IsA", class)
        if checked and matches and obj:GetOuter():GetAddress() == outer:GetAddress() then return obj end
    end
    local button, label = allocate("Button"), allocate("TextBlock")
    if not button or not label or not pause_text(label, text) then return nil end
    -- Fresh pause widgets can be absent from UE4SS's validity cache.
    -- Use the reflected setter without probing unregistered Slate methods.
    local font = property(label, "Font")
    if font then
        font.Size = 32
        method(label, "SetFont", font)
    end
    method(button, "SetBackgroundColor", {R=0, G=0, B=0, A=0})
    method(button, "SetVisibility", 0)
    pcall(function() button.IsFocusable = false end)
    if not pause_child(button, "AddChild", label) then return nil end
    return {root = button, button = button, label = label}
end
local pause_nav, third_person, shotgun
if not _G.KAFFEINS_DISABLE_BRIDGE_SPAWN and type(LoopInGameThreadWithDelay) == "function" then
    local info = type(debug) == "table" and type(debug.getinfo) == "function" and debug.getinfo(1, "S")
    local folder = info and info.source:match("^@(.+[/\\])")
    local emote_ok, module = pcall(dofile, (folder or "") .. "emotes.lua")
    if not emote_ok then emote_ok, module = pcall(require, "emotes") end
    if emote_ok and type(module) == "table" then
        local ok, instance = safe_call("emotes.start", module.start, BRIDGE_RUNTIME, log_event, function(dir)
            if current then return end
            if pause_nav and pause_nav(dir) then return end
            if dir=="click" and shotgun then shotgun.fire() end
        end, get_player_controller)
        if ok then emotes = instance end
    else
        log_event("WARN", "emotes.load", "Emote wheel unavailable.")
    end
    local tp_ok, tp_mod = pcall(dofile, (folder or "") .. "third_person.lua")
    if not tp_ok then tp_ok, tp_mod = pcall(require, "third_person") end
    if tp_ok and type(tp_mod) == "table" and type(tp_mod.start) == "function" then
        local ok, instance = safe_call("third_person.start", tp_mod.start, log_event, emotes and emotes.face, get_player_controller)
        if ok then third_person = instance end
    else
        log_event("WARN", "third_person.load", "3rd person module unavailable.")
    end
    local sg_ok, sg_mod = pcall(dofile, (folder or "") .. "pump_shotgun.lua")
    if not sg_ok then sg_ok, sg_mod = pcall(require, "pump_shotgun") end
    if sg_ok and type(sg_mod) == "table" and type(sg_mod.start) == "function" then
        local ok, instance = safe_call("pump_shotgun.start", sg_mod.start, send_bridge_command, log_event, function()
            return coop_runtime and coop_runtime.current or nil
        end, get_player_controller, function()
            return current ~= nil or (emotes and emotes.busy())
        end, function() return third_person and third_person.is_enabled() end)
        if ok then
            shotgun = instance
            if emotes then emotes.pump = instance end
        end
    else
        log_event("WARN", "pump_shotgun.load", "Pump shotgun module unavailable.")
    end
    local loaded, pause = pcall(dofile, (folder or "") .. "pause_menu.lua")
    if not loaded then loaded, pause = pcall(require, "pause_menu") end
    if loaded and type(pause) == "table" and type(pause.start) == "function" then
        local started, input = safe_call("pause.start", pause.start, {
            method = method, property = property, valid = valid, class_object = class_object,
            paused = function()
                local pc = get_player_controller()
                if not pc then return false end
                local ok, paused = method(class_object("/Script/Engine.Default__GameplayStatics"), "IsGamePaused", pc)
                return not ok or paused
            end,
            build_row = build_pause_row,
            add_row = function(panel, child) return pause_child(panel, "AddChildToVerticalBox", child) end,
            -- A fresh pause button has no UE4SS validity entry yet. Calling
            -- IsValid here faults inside UE4SS. Use the existing hover/click path.
            bind = function() return false end, unbind = function() end, set_text = pause_text,
            get_text = get_text_string,
            log = log, log_event = log_event, report = report_failure,
            enabled = function()
                local state = read_bridge_state() or state_or_default()
                return not state.features or state.features.force_death ~= false
            end,
            coop_state = function()
                local state = read_bridge_state() or state_or_default()
                return state.coop_state or { active = state.coop_active == true, is_host = false, peers = {} }
            end,
            coop_command = function(action, payload)
                return send_bridge_command(action, payload or {})
            end,
        })
        if started then pause_nav = input else report_failure("pause.start", input) end
    else
        log_event("WARN", "pause.load", "Pause settings module could not load.")
    end
end
if type(RegisterKeyBind) == "function" and Key then
    local function bind_nav_key(key_const, dir, label)
        if key_const then
            local ok, err = pcall(RegisterKeyBind, key_const, function()
                if emotes and not current and emotes.queue(dir) then return end
                ExecuteInGameThread(function()
                    safe_call("input." .. dir, function()
                        if dir == "respawn" and pause_nav then
                            pause_nav(dir)
                        elseif current then
                            handle_nav(current, dir, "keyboard")
                        elseif pause_nav then
                            pause_nav(dir)
                        end
                    end)
                end)
            end)
            if ok then
                log("Registered keybind: " .. label)
            else
                log_event("WARN", "input.register", "Failed to register keybind " .. label .. ": " .. tostring(err))
            end
        end
    end
    bind_nav_key(Key.UP_ARROW or Key.UP, "up", "UP")
    bind_nav_key(Key.DOWN_ARROW or Key.DOWN, "down", "DOWN")
    bind_nav_key(Key.LEFT_ARROW or Key.LEFT, "left", "LEFT")
    bind_nav_key(Key.RIGHT_ARROW or Key.RIGHT, "right", "RIGHT")
    bind_nav_key(Key.RETURN or Key.ENTER, "accept", "ENTER")
    bind_nav_key(Key.ESCAPE or Key.ESC, "back", "ESCAPE")
    if emotes then
        bind_nav_key(Key.B, "emote", "B")
        if Key.N then bind_nav_key(Key.N, "skins", "N") end
    end
    if pause_nav then
        bind_nav_key(Key.TAB, "tab", "TAB")
        bind_nav_key(Key.F6, "respawn", "F6")
    end

    if Key.LEFT_MOUSE_BUTTON then
        RegisterKeyBind(Key.LEFT_MOUSE_BUTTON, function()
            if emotes and not current and emotes.queue("click") then return end
            ExecuteInGameThread(function()
                safe_call("input.click", function()
                    local record = current
                    if not record then
                        local handled_pause = pause_nav and pause_nav("click")
                        if not handled_pause and shotgun and shotgun.is_equipped() then
                            shotgun.fire()
                        end
                        return
                    end
                    if not record.open then
                        if record.title_row and not record.title_row.click_bound and valid(record.title_row.button) then
                            local ok, hovered = method(record.title_row.button, "IsHovered")
                            if ok and hovered then activate_title_entry(record, "mouse click") end
                        end
                    elseif record.submenu and record.page_rows then
                        for i = 1, #record.page_rows do
                            local r = record.submenu.rows[i]
                            local data = record.page_rows[i]
                            if r and data then
                                local slider_ok, slider_hover = method(r.slider, "IsHovered")
                                local text_ok, text_hover = method(r.textbox, "IsHovered")
                                local box_ok, box_hover = method(r.textbox_box, "IsHovered")
                                if slider_ok and slider_hover then return end
                                if (text_ok and text_hover) or (box_ok and box_hover) then
                                    if data.text_field and valid(r.textbox) then
                                        record.focus_index = i
                                        begin_edit(record, r)
                                    end
                                    return
                                end
                                if not r.click_bound and valid(r.button) then
                                    local ok, hovered = method(r.button, "IsHovered")
                                    if ok and hovered then
                                        activate_submenu_row(record, i, "mouse click")
                                        return
                                    end
                                end
                            end
                        end
                    end
                end)
            end)
        end)
    end

    -- Bulletproof direct digit / backspace / Ctrl+V fallback for steam_target while editing,
    -- in case UE 4.20 UEditableTextBox drops Slate keyboard focus. Avoids double-typing if native input works.
    local function apply_pending_steam_keys(record, row)
        local queue = record.pending_steam_keys
        if not queue or #queue == 0 then return end
        record.pending_steam_keys = {}
        local live = get_text_string(row.textbox)
        if live ~= (record.edit_buffer or "") then
            record.edit_buffer = live
            record.native_text_works = true
            return
        end
        local buf = record.edit_buffer or live or ""
        for _, item in ipairs(queue) do
            if item.kind == "digit" then
                if #buf < 17 then buf = buf .. item.ch end
            elseif item.kind == "backspace" then
                if #buf > 0 then buf = buf:sub(1, #buf - 1) end
            elseif item.kind == "clear" then
                buf = ""
            end
        end
        record.edit_buffer = buf
        record.edit_fallback_used = true
        set_text(row.textbox, buf)
        record.needs_refresh = true
        refresh_submenu_ui(record)
    end

    local function apply_steam_target_key(kind, ch)
        if not current or not current.editing then return end
        ExecuteInGameThread(function()
            safe_call("input.steam_target_key", function()
                local record = current
                if not record or not record.open or not record.editing then return end
                local row = record.editing
                if row.field ~= "steam_target" or not valid(row.textbox) then return end
                if kind == "paste" then
                    log("Ctrl+V detected while editing steam_target; requesting clipboard paste.")
                    record.pending_steam_keys = nil
                    send_bridge_command("paste_steam_id")
                    record.editing = nil
                    record.edit_buffer = nil
                    record.edit_started_at = nil
                    record.edit_fallback_used = nil
                    local pc = get_player_controller()
                    local wbl = class_object("/Script/UMG.Default__WidgetBlueprintLibrary")
                    if valid(pc) and valid(wbl) then
                        method(wbl, "SetInputMode_GameAndUIEx", pc, record.title, 0, false)
                    end
                    record.needs_refresh = true
                    return
                end
                if record.native_text_works then return end
                local live = get_text_string(row.textbox)
                if live ~= (record.edit_buffer or "") then
                    record.edit_buffer = live
                    record.native_text_works = true
                    record.pending_steam_keys = nil
                    record.needs_refresh = true
                    return
                end
                record.pending_steam_keys = record.pending_steam_keys or {}
                record.pending_steam_keys[#record.pending_steam_keys + 1] = { kind = kind, ch = ch }
                if type(ExecuteWithDelay) == "function" then
                    pcall(ExecuteWithDelay, 45, function()
                        ExecuteInGameThread(function()
                            safe_call("input.steam_target_apply", function()
                                if current ~= record or record.editing ~= row or record.native_text_works then return end
                                apply_pending_steam_keys(record, row)
                            end)
                        end)
                    end)
                else
                    apply_pending_steam_keys(record, row)
                end
            end)
        end)
    end

    local digit_names = { "ZERO", "ONE", "TWO", "THREE", "FOUR", "FIVE", "SIX", "SEVEN", "EIGHT", "NINE" }
    local numpad_names = { "NUM_ZERO", "NUM_ONE", "NUM_TWO", "NUM_THREE", "NUM_FOUR", "NUM_FIVE", "NUM_SIX", "NUM_SEVEN", "NUM_EIGHT", "NUM_NINE" }
    for d = 0, 9 do
        local ch = tostring(d)
        for _, kname in ipairs({ digit_names[d + 1], numpad_names[d + 1] }) do
            local k = Key[kname]
            if k then
                pcall(RegisterKeyBind, k, function() apply_steam_target_key("digit", ch) end)
            end
        end
    end
    local bs = Key.BACK_SPACE or Key.BACKSPACE
    if bs then
        pcall(RegisterKeyBind, bs, function() apply_steam_target_key("backspace", "") end)
    end
    local del = Key.DEL or Key.DELETE
    if del then
        pcall(RegisterKeyBind, del, function() apply_steam_target_key("clear", "") end)
    end
    if ModifierKey and ModifierKey.CONTROL and Key.V then
        pcall(RegisterKeyBind, Key.V, { ModifierKey.CONTROL }, function() apply_steam_target_key("paste", "") end)
    end
    if third_person and Key.F5 then
        local ok = pcall(RegisterKeyBind, Key.F5, function()
            ExecuteInGameThread(function()
                safe_call("input.third_person", function()
                    if not current then third_person.toggle() end
                end)
            end)
        end)
        if ok then log("Registered keybind: F5 (3rd Person toggle)") end
    end
    if third_person and Key.SPACE then
        pcall(RegisterKeyBind, Key.SPACE, function()
            ExecuteInGameThread(function()
                if not current then safe_call("input.painting_hurdle", third_person.hurdle_painting) end
            end)
        end)
    end
    if shotgun and ModifierKey and ModifierKey.CONTROL and ModifierKey.SHIFT and Key.P then
        local ok = pcall(RegisterKeyBind, Key.P, { ModifierKey.CONTROL, ModifierKey.SHIFT }, function()
            ExecuteInGameThread(function()
                safe_call("input.pump_shotgun", function()
                    if not current then shotgun.toggle() end
                end)
            end)
        end)
        if ok then log("Registered secret keybind: CTRL+SHIFT+P (Pump Shotgun)") end
    end
    if shotgun and Key.R then
        pcall(RegisterKeyBind, Key.R, function()
            ExecuteInGameThread(function()
                safe_call("input.pump_reload", function()
                    if not current and shotgun.is_equipped() then shotgun.reload() end
                end)
            end)
        end)
    end
    if ModifierKey and ModifierKey.CONTROL and ModifierKey.ALT and Key.F8 then
        RegisterKeyBind(Key.F8, { ModifierKey.CONTROL, ModifierKey.ALT }, function()
            ExecuteInGameThread(function() safe_call("diagnose", diagnose) end)
        end)
    end
end

if type(NotifyOnNewObject) == "function" then
    pcall(NotifyOnNewObject, title_path, scheduled_attach)
end

-- In-game multiplayer gather UI & auto-teleport for cutscenes and side games (Fear Supermarket, etc.)
local function scene_name_to_meta(raw_name, actor_name)
    local name = tostring(raw_name or "")
    name = name:match("([%w_]+)$") or name
    if name == "" or name == "None" then
        local aname = tostring(actor_name or "")
        if aname:find("Supermarket", 1, true) then name = "Fear_Supermarket"
        elseif aname:find("School", 1, true) then name = "Fear_School"
        elseif aname:find("Darkness", 1, true) then name = "Fear_Darkness"
        elseif aname:find("Factory", 1, true) then name = "Fear_Factory"
        elseif aname:find("Apartments", 1, true) then name = "Apartments"
        elseif aname:find("Act3_Intro", 1, true) then name = "Act3_Intro"
        elseif aname:find("TeleportAct1", 1, true) then name = "Act1_Basement_Main"
        elseif aname:find("FinalBattle", 1, true) then name = "FinalBattle_Scene"
        elseif aname:find("FinaleMain", 1, true) then name = "FinaleMain"
        elseif aname:find("ExitAct3Basement", 1, true) then name = "Final"
        elseif aname:find("EndingScene", 1, true) then name = "Final_Thing"
        else return nil end
    end
    local known = GATHER_SCENE_META[name]
    if known then
        return { zone_id = name, label = known.label, boundary_id = known.boundary_id, map = known.map }
    end
    local pretty = name:gsub("_", " ")
    return { zone_id = name, label = pretty, boundary_id = "", map = name }
end

local function read_actor_location(actor)
    if not valid(actor) then return nil end
    local ok, loc = method(actor, "K2_GetActorLocation")
    if ok and loc ~= nil then
        local x, y, z = property(loc, "X"), property(loc, "Y"), property(loc, "Z")
        if type(x) == "number" and type(y) == "number" and type(z) == "number" then
            return x, y, z
        end
    end
    return nil
end

local function get_local_pawn_location(pc)
    if not valid(pc) then return nil end
    local ok, pawn = method(pc, "K2_GetPawn")
    if not (ok and valid(pawn)) then
        ok, pawn = method(pc, "GetControlledPawn")
    end
    if ok and valid(pawn) then
        return read_actor_location(pawn)
    end
    return nil
end

local function destroy_gather_ui()
    if gather_ui and valid(gather_ui.root) then
        method(gather_ui.root, "RemoveFromParent")
    end
    gather_ui = nil
end

local function ensure_gather_ui(pc)
    if gather_ui and valid(gather_ui.root) then return gather_ui end
    if StaticConstructObject == nil or FText == nil or not valid(pc) then return nil end
    local widget_class = class_object("/Script/UMG.UserWidget")
    local overlay = construct("/Script/UMG.Overlay", pc)
    local bg = construct("/Script/UMG.Image", pc)
    local stack = construct("/Script/UMG.VerticalBox", pc)
    local title_tb = construct("/Script/UMG.TextBlock", pc)
    local count_tb = construct("/Script/UMG.TextBlock", pc)
    if not (overlay and stack and title_tb and count_tb) then return nil end

    local font_asset = class_object("/Game/Fonts/NormalFont.NormalFont")
    local function style_text(tb, size)
        local font = property(tb, "Font")
        if font ~= nil then
            pcall(function() font.Size = size end)
            if valid(font_asset) then pcall(function() font.FontObject = font_asset end) end
            method(tb, "SetFont", font)
        end
        method(tb, "SetColorAndOpacity", { SpecifiedColor = { R = 1, G = 1, B = 1, A = 1 }, ColorUseRule = 0 })
        method(tb, "SetShadowOffset", { X = 1, Y = 1 })
        method(tb, "SetShadowColorAndOpacity", { R = 0, G = 0, B = 0, A = 0.85 })
    end
    style_text(title_tb, 26)
    style_text(count_tb, 20)
    add_to_vbox(stack, title_tb, { Left = 22, Top = 12, Right = 22, Bottom = 2 }, 1, 2)
    add_to_vbox(stack, count_tb, { Left = 22, Top = 2, Right = 22, Bottom = 12 }, 1, 2)

    local bg_tex = class_object(stock_panel_bg) or class_object(stock_shape)
    if bg and bg_tex then
        method(bg, "SetBrushFromTexture", bg_tex, false)
        method(bg, "SetColorAndOpacity", { R = 0.05, G = 0.05, B = 0.08, A = 0.86 })
        method(bg, "SetVisibility", 3)
        add_to_overlay(overlay, bg, 0, 0)
    end
    add_to_overlay(overlay, stack, 0, 0)
    method(overlay, "SetVisibility", 1)

    -- Wrap inside a UserWidget if possible so AddToViewport works cleanly in UE4.20
    local root = overlay
    if widget_class then
        local w_ok, host_widget = pcall(function() return StaticConstructObject(widget_class, pc) end)
        if w_ok and valid(host_widget) then
            local tree = property(host_widget, "WidgetTree")
            if valid(tree) then
                pcall(function() tree.RootWidget = overlay end)
                root = host_widget
            end
        end
    end
    local added = method(root, "AddToViewport", 90)
    if not added and root ~= overlay then
        method(overlay, "AddToViewport", 90)
        root = overlay
    end
    gather_ui = { root = root, container = overlay, title = title_tb, count = count_tb }
    return gather_ui
end

local function update_gather_banner(pc, gather_active, teleporting_label, notice_text)
    if notice_text and notice_text ~= "" then
        local ui = ensure_gather_ui(pc)
        if ui then
            set_text(ui.title, "DISCONNECTED")
            set_text(ui.count, tostring(notice_text))
            method(ui.container, "SetVisibility", 3)
        end
        return
    end
    if teleporting_label then
        local ui = ensure_gather_ui(pc)
        if ui then
            set_text(ui.title, string.upper(tostring(teleporting_label)))
            set_text(ui.count, "ALL PLAYERS HERE — TELEPORTING...")
            method(ui.container, "SetVisibility", 3)
        end
        return
    end
    if type(gather_active) == "table" and (gather_active.present_count or 0) > 0 then
        local ui = ensure_gather_ui(pc)
        if ui then
            local lbl = string.upper(tostring(gather_active.label or "NEXT AREA"))
            local cur = tonumber(gather_active.present_count) or 1
            local req = tonumber(gather_active.total_required) or 1
            set_text(ui.title, lbl)
            set_text(ui.count, tostring(cur) .. "/" .. tostring(req) .. " PLAYERS NEEDED HERE")
            method(ui.container, "SetVisibility", 3)
        end
    elseif gather_ui and valid(gather_ui.container) then
        method(gather_ui.container, "SetVisibility", 1)
    end
end

local function execute_teleport_command(cmd)
    if type(cmd) ~= "table" or type(cmd.seq) ~= "number" or cmd.seq <= last_teleport_seq then
        return
    end
    last_teleport_seq = cmd.seq
    local map_name = tostring(cmd.map or "")
    if map_name == "" then return end
    log("Gather auto-teleport triggered: seq=" .. cmd.seq .. " map=" .. map_name)
    local pc = get_player_controller()
    update_gather_banner(pc, nil, cmd.label or map_name)
    gather_active_zone = nil

    if cmd.role == "guest" and type(cmd.host_ip) == "string" and cmd.host_ip ~= "" and valid(pc) then
        -- Wait for host ServerTravel, or fallback to OpenLevel
        local ok = method(pc, "ClientTravel", cmd.host_ip, 0, false, {})
        if ok then return end
        log_event("WARN", "gather.teleport", "ClientTravel failed for " .. map_name .. "; falling back to OpenLevel.")
    end
    local statics = class_object("/Script/Engine.Default__GameplayStatics")
    if valid(statics) and FName ~= nil then
        local world_ctx = pc
        if valid(world_ctx) then
            local opts = cmd.role == "host" and "listen" or ""
            if not method(statics, "OpenLevel", world_ctx, FName(map_name), true, opts) then
                log_event("ERROR", "gather.teleport", "OpenLevel failed for map=" .. map_name .. " opts=" .. opts)
            end
        else
            log_event("ERROR", "gather.teleport", "Missing valid world context/PC for map=" .. map_name)
        end
    else
        log_event("ERROR", "gather.teleport", "GameplayStatics or FName unavailable for map=" .. map_name)
    end
end

-- Teleport triggers are stationary. Cache coordinates, never actor pointers,
-- and refresh one class at a time as streamed levels become available.
local zones = {}
local function find_nearby_gather_zone(pc)
    local px, py, pz = get_local_pawn_location(pc)
    if not px then return nil end
    local ok, world = method(pc, "GetWorld")
    if not ok or not valid(world) then return nil end
    local address, now = world:GetAddress(), os.clock()
    if zones.world ~= address or zones.controller ~= pc:GetAddress() then
        zones = {world=address, controller=pc:GetAddress(), index=1, refresh=0, groups={}}
    end
    if now >= zones.refresh then
        local i, group = zones.index, {}
        local found, actors = pcall(FindAllOf, GATHER_CLASS_NAMES[i])
        if found and type(actors) == "table" then
            for _, actor in ipairs(actors) do
                local ax, ay, az = read_actor_location(actor)
                if ax and actor:GetWorld():GetAddress() == address then
                    local scene = property(actor, "Scene")
                    local converted, value = pcall(function() return type(scene) == "string" and scene or scene:ToString() end)
                    local meta = scene_name_to_meta(converted and value or scene, actor:GetFullName())
                    if meta then group[#group+1] = {x=ax,y=ay,z=az,meta=meta} end
                end
            end
        end
        zones.groups[i] = group
        zones.index = i % #GATHER_CLASS_NAMES + 1
        zones.refresh = now + (zones.index == 1 and 30 or 0.35)
    end
    local best, distance = nil, GATHER_RADIUS^2
    for _, group in pairs(zones.groups) do
        for _, zone in ipairs(group) do
            local d = (zone.x-px)^2 + (zone.y-py)^2 + (zone.z-pz)^2
            if d <= distance then best, distance = zone.meta, d end
        end
    end
    return best
end

local function register_gather_overlap_hook()
    if gather_hook_registered or type(RegisterHook) ~= "function" then return end
    local path = "/Game/Objects/BP_Objects/BP_TeleportScene.BP_TeleportScene_C:OnBeginOverlap"
    local fn = class_object(path)
    if not fn then return end
    local ok, err = pcall(RegisterHook, path, function(context)
        safe_call("gather.overlap_hook", function()
            local st = state_or_default()
            local is_coop = st.coop_active == true
            local is_lan = ENABLE_EXPERIMENTAL_LAN and st.session and st.session.active == true
            if not is_coop and not is_lan then return end
            local got, actor = pcall(function() return context:get() end)
            if not (got and valid(actor)) then return end
            local sc_raw = property(actor, "Scene")
            local sc_str = nil
            if sc_raw ~= nil then
                local t_ok, s = method(sc_raw, "ToString")
                sc_str = t_ok and s or tostring(sc_raw)
            end
            local n_ok, a_name = method(actor, "GetName")
            local meta = scene_name_to_meta(sc_str, n_ok and a_name or "")
            if meta and (not gather_active_zone or gather_active_zone.zone_id ~= meta.zone_id) then
                gather_active_zone = meta
                log_event("INFO", "gather.overlap", "Entered zone=" .. meta.zone_id .. " map=" .. tostring(meta.map) .. " coop=" .. tostring(is_coop))
                if is_coop then
                    send_bridge_command("coop_gather", {
                        map = meta.map,
                        zone_id = meta.zone_id,
                        label = meta.label,
                        boundary_id = meta.boundary_id,
                    })
                else
                    send_bridge_command("gather_enter", {
                        zone_id = meta.zone_id,
                        label = meta.label,
                        map_name = meta.map,
                        boundary_id = meta.boundary_id,
                    })
                end
            end
        end)
    end)
    if ok then
        gather_hook_registered = true
        log_event("INFO", "gather.overlap_hook", "Registered gather overlap hook for BP_TeleportScene_C.")
    else
        report_failure("gather.overlap_hook.register", err)
    end
end

local function return_to_menu_with_notice(pc)
    if coop_runtime then coop_runtime.shutdown() end
    gather_active_zone = nil
    if emotes then emotes.cancel() end
    local statics = class_object("/Script/Engine.Default__GameplayStatics")
    if not valid(statics) or not valid(pc) or not FName then return end
    if at_title(pc) then
        scheduled_attach()
        disconnect_return_pending = false
        return
    end
    -- A valid controller may only appear after an in-progress load finishes.
    if os.clock() >= disconnect_return_pending then
        disconnect_return_pending = os.clock() + 5
        method(statics, "OpenLevel", pc, FName("/Game/Maps/Start"), true, "")
        cached_controller = nil
    end
end

local function gather_poll_tick()
    -- Only monitor in-game gather zones when not on the title screen
    if current ~= nil then
        destroy_gather_ui()
        return
    end
    local loaded = read_bridge_state()
    flush_commands()
    local pc = get_player_controller()
    if coop_runtime and coop_runtime.current and coop_runtime.current.map and pc then
        if at_title(pc) then
            coop_runtime.shutdown()
            if loaded and loaded.coop_active then send_bridge_command("coop_stop") end
            scheduled_attach()
        end
    end
    if disconnect_notice and disconnect_return_pending then
        if disconnect_return_pending == true then disconnect_return_pending = 0 end
        return_to_menu_with_notice(pc)
        return
    end
    local is_coop = loaded and loaded.coop_active == true
    local is_lan = ENABLE_EXPERIMENTAL_LAN and loaded and loaded.session and loaded.session.active == true
    if not is_coop and not is_lan then
        if gather_active_zone then
            gather_active_zone = nil
        end
        destroy_gather_ui()
        return
    end
    if loaded.teleport_command then
        local tp = loaded.teleport_command
        if is_coop then
            -- Never use native ClientTravel during Steam P2P co-op local worlds.
            tp = {
                seq = tp.seq,
                map = tp.map,
                label = tp.label,
                role = "local",
            }
        end
        execute_teleport_command(tp)
    end
    register_gather_overlap_hook()

    if valid(pc) then
        local nearby = find_nearby_gather_zone(pc)
        if nearby then
            if not gather_active_zone or gather_active_zone.zone_id ~= nearby.zone_id then
                gather_active_zone = nearby
                if is_coop then
                    send_bridge_command("coop_gather", {
                        map = nearby.map,
                        zone_id = nearby.zone_id,
                        label = nearby.label,
                        boundary_id = nearby.boundary_id,
                    })
                else
                    send_bridge_command("gather_enter", {
                        zone_id = nearby.zone_id,
                        label = nearby.label,
                        map_name = nearby.map,
                        boundary_id = nearby.boundary_id,
                    })
                end
            end
        elseif gather_active_zone then
            local old = gather_active_zone
            gather_active_zone = nil
            if not is_coop then
                send_bridge_command("gather_leave", { zone_id = old.zone_id })
            end
        end
        local active_g = loaded.gather and loaded.gather.active or nil
        update_gather_banner(pc, active_g, nil)
    end
end

local function start_gather_monitor()
    if gather_loop_started or _G.KAFFEINS_DISABLE_BRIDGE_SPAWN then return end
    if type(LoopInGameThreadWithDelay) == "function" then
        local ok, err = pcall(LoopInGameThreadWithDelay, 250, function()
            safe_call("gather.poll", gather_poll_tick)
        end)
        if ok then gather_loop_started = true else report_failure("gather.start", err) end
    end
end

scheduled_attach()
start_gather_monitor()
log_event("INFO", "startup", "Kaffeins Patches native title menu loaded. log_path=" .. LOG_FILE
    .. " bridge_script=" .. BRIDGE_SCRIPT .. " runtime_dir=" .. BRIDGE_RUNTIME)
