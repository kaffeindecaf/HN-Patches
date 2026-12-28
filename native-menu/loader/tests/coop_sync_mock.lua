-- Comprehensive mock VM unit test for native-menu/loader/KaffeinsTitleMenu/Scripts/coop.lua
-- Runs under Luau (`luau native-menu/loader/tests/coop_sync_mock.lua`) or Lua 5.1/5.4.

local clock_val = 10.0
local time_val = 1700000000
local logs = {}
local sync_logs = {}
local stop_reasons = {}
local open_level_calls = {}
local scheduled_loop = nil

-- In-memory filesystem simulating Windows rename semantics (rename fails if dst exists).
local fs = {}
local fs_ops = {}
local fail_second_rename = false

local function reset_fs()
    fs = {}
    fs_ops = {}
    fail_second_rename = false
end

local function make_file(path, mode)
    if mode:find("w", 1, true) then
        local buf = {}
        return {
            write = function(_, data)
                buf[#buf + 1] = tostring(data)
                return true
            end,
            close = function()
                fs[path] = table.concat(buf)
                fs_ops[#fs_ops + 1] = {op = "write", path = path}
                return true
            end,
        }
    else
        local content = fs[path]
        if not content then return nil end
        local pos = 1
        return {
            read = function(_, fmt)
                if pos > #content then return nil end
                if fmt == "*l" or fmt == "l" then
                    local nl = content:find("\n", pos, true)
                    if nl then
                        local line = content:sub(pos, nl - 1)
                        pos = nl + 1
                        return line
                    else
                        local line = content:sub(pos)
                        pos = #content + 1
                        return line
                    end
                elseif type(fmt) == "number" then
                    local chunk = content:sub(pos, pos + fmt - 1)
                    pos = pos + #chunk
                    return chunk
                else
                    local rest = content:sub(pos)
                    pos = #content + 1
                    return rest
                end
            end,
            close = function() return true end,
        }
    end
end

local function mock_remove(path)
    fs_ops[#fs_ops + 1] = {op = "remove", path = path}
    if fs[path] ~= nil then
        fs[path] = nil
        return true
    end
    return nil, "ENOENT"
end

local function mock_rename(src, dst)
    fs_ops[#fs_ops + 1] = {op = "rename", src = src, dst = dst}
    if fs[src] == nil then return nil, "ENOENT" end
    if fs[dst] ~= nil then return nil, "EEXIST" end -- Windows behavior!
    if fail_second_rename and src:sub(-4) == ".tmp" then
        return nil, "EACCES"
    end
    fs[dst] = fs[src]
    fs[src] = nil
    return true
end

local function mock_load_chunk(src, name)
    if type(load) == "function" then
        return load(src, name, "t", {})
    end
    if type(loadstring) == "function" then
        local fn, err = loadstring(src, name)
        if not fn then return nil, err end
        if type(setfenv) == "function" then setfenv(fn, {}) end
        return fn
    end
    error("No load or loadstring available")
end

-- Minimal JSON encoder/decoder for verifying observation.json & pose.json payloads.
local function json_encode(v)
    local tv = type(v)
    if tv == "nil" then return "null" end
    if tv == "boolean" then return v and "true" or "false" end
    if tv == "number" then return tostring(v) end
    if tv == "string" then
        return "\"" .. v:gsub("\\", "\\\\"):gsub("\"", "\\\""):gsub("\n", "\\n") .. "\""
    end
    if tv == "table" then
        local is_array = true
        local max_i = 0
        for k in pairs(v) do
            if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
                is_array = false
                break
            end
            if k > max_i then max_i = k end
        end
        if is_array and max_i > 0 then
            local parts = {}
            for i = 1, max_i do parts[i] = json_encode(v[i]) end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        local keys = {}
        for k in pairs(v) do keys[#keys + 1] = tostring(k) end
        table.sort(keys)
        local parts = {}
        for i = 1, #keys do
            local k = keys[i]
            parts[i] = json_encode(k) .. ":" .. json_encode(v[k])
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    return "null"
end

-- Simple Lua literal serializer for replica.lua generation.
local function lua_serialize(v)
    local tv = type(v)
    if tv == "nil" then return "nil" end
    if tv == "boolean" then return v and "true" or "false" end
    if tv == "number" then return tostring(v) end
    if tv == "string" then return string.format("%q", v) end
    if tv == "table" then
        local parts = {}
        local is_arr = true
        local n = 0
        for k in pairs(v) do
            n = n + 1
            if type(k) ~= "number" or k ~= n then is_arr = false; break end
        end
        if is_arr and n > 0 then
            for i = 1, n do parts[i] = lua_serialize(v[i]) end
        else
            for k, val in pairs(v) do
                parts[#parts + 1] = "[" .. lua_serialize(k) .. "]=" .. lua_serialize(val)
            end
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    return "nil"
end

-- UE4SS Global Mocks
local mock_world = {}
local world_actors = {}
local first_actors = {}
local gameplay_statics = {}

function gameplay_statics:GetAllActorsOfClass(_, _, _) end
function gameplay_statics:OpenLevel(_, path)
    open_level_calls[#open_level_calls + 1] = path
end

function FName(s) return s end
function StaticFindObject(path)
    if path == "/Script/Engine.Default__GameplayStatics" then return gameplay_statics end
    return {path = path}
end
function FindAllOf(class_name)
    return world_actors[class_name] or {}
end
function FindFirstOf(class_name)
    return first_actors[class_name]
end
function LoopInGameThreadWithDelay(ms, fn)
    assert(ms == 1, "Render once per game frame")
    scheduled_loop = fn
end

-- Load coop.lua cleanly under either Luau (`require`) or standard Lua (`dofile`).
local coop
if type(dofile) == "function" then
    coop = dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/coop.lua")
else
    coop = require("../KaffeinsTitleMenu/Scripts/coop")
end
assert(type(coop) == "table" and type(coop.start) == "function", "coop module failed to load")

-- Bind mocked sys layer
coop._sys.clock = function() return clock_val end
coop._sys.time = function() return time_val end
coop._sys.open = make_file
coop._sys.remove = mock_remove
coop._sys.rename = mock_rename
coop._sys.load_chunk = mock_load_chunk
coop._sys.find_all = FindAllOf
coop._sys.find_first = FindFirstOf
coop._sys.static_find = StaticFindObject
coop._sys.fname = FName
coop._sys.loop_delay = LoopInGameThreadWithDelay

-- Helper factories for UE4 mock actors
local next_addr = 1000
local function make_world(map_name)
    next_addr = next_addr + 1
    local addr = next_addr
    return {
        _valid = true,
        _addr = addr,
        _name = "World /Game/Maps/Act1/" .. map_name .. "." .. map_name,
        IsValid = function(self) return self._valid end,
        GetAddress = function(self) return self._addr end,
        GetFullName = function(self) return self._name end,
        SpawnActor = function() return nil end,
    }
end

local function make_actor(world, class_name, full_name, x, y, z, yaw)
    next_addr = next_addr + 1
    local addr = next_addr
    return {
        _valid = true,
        _addr = addr,
        _world = world,
        _class = class_name,
        _full = full_name,
        _pos = {X = x or 0, Y = y or 0, Z = z or 0},
        _rot = {Pitch = 0, Yaw = yaw or 0, Roll = 0},
        _vel = {X = 0, Y = 0, Z = 0},
        bHidden = false,
        _collision = true,
        IsValid = function(self) return self._valid end,
        GetAddress = function(self) return self._addr end,
        GetFullName = function(self) return self._full end,
        GetWorld = function(self) return self._world end,
        GetClass = function(self)
            return { GetFName = function() return { ToString = function() return self._class end } end }
        end,
        K2_GetActorLocation = function(self) return self._pos end,
        K2_GetActorRotation = function(self) return self._rot end,
        K2_SetActorLocationAndRotation = function(self, loc, rot)
            self._pos = {X = loc.X, Y = loc.Y, Z = loc.Z}
            self._rot = {Pitch = rot.Pitch or 0, Yaw = rot.Yaw or 0, Roll = rot.Roll or 0}
        end,
        GetVelocity = function(self) return self._vel end,
        SetActorHiddenInGame = function(self, h) self.bHidden = (h == true) end,
        SetActorEnableCollision = function(self, e) self._collision = (e == true) end,
        K2_DestroyActor = function(self) self._valid = false end,
    }
end

local function make_human(world)
    local h = make_actor(world, "BP_Human_C", "BP_Human_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Human_C_0", 10, 20, 30, 45)
    local inv_slots = {}
    local inv = {
        _valid = true,
        _current = nil,
        IsValid = function(self) return self._valid end,
        GetActorsInSlots = function()
            local out = {}
            for i = 1, #inv_slots do
                local item = inv_slots[i]
                out[i] = { get = function() return item end }
            end
            return out
        end,
        GetCurrentObject = function(self) return self._current end,
        RemoveObject = function(self, o)
            for i = #inv_slots, 1, -1 do
                if inv_slots[i] == o then
                    table.remove(inv_slots, i)
                    if self._current == o then self._current = nil end
                    return true
                end
            end
            return false
        end,
        _add = function(self, o)
            inv_slots[#inv_slots + 1] = o
            self._current = o
        end,
    }
    local cam = {
        _valid = true,
        RelativeRotation = {Pitch = 0, Yaw = 0, Roll = 0},
        IsValid = function(self) return self._valid end,
        K2_SetRelativeRotation = function(self, rot)
            self.RelativeRotation = {Pitch = rot.Pitch, Yaw = rot.Yaw, Roll = rot.Roll}
        end,
    }
    local pc = {
        _valid = true,
        _ignore_move = false,
        IsValid = function(self) return self._valid end,
        IsLocalPlayerController = function() return true end,
        IsMoveInputIgnored = function(self) return self._ignore_move end,
        SetIgnoreMoveInput = function(self, v) self._ignore_move = (v == true) end,
    }
    h._inv = inv
    h._pc = pc
    h._cut = false
    h._underwater = false
    h._hide_obj = nil
    h._launched = nil
    h._teleported = nil
    h.Camera = cam
    h.Mesh = { RelativeLocation = {X = 0, Y = 0, Z = -90}, RelativeRotation = {Pitch = 0, Yaw = -90, Roll = 0} }
    h.Mesh.K2_GetComponentLocation = function() return {Z=h._pos.Z + h.Mesh.RelativeLocation.Z * 0.7} end
    h._human_state = 0 -- EHumanState::ES_NORMAL
    h.GetState = function(self) return self._human_state end
    h._double_jump = false
    h.IsDoubleJump = function(self) return self._double_jump end
    h.SetDoubleJump = function(self, v) self._double_jump = (v == true) end
    h.IsInvisibility = function() return false end
    h.IsEvade = function() return false end
    h.IsEmission = function() return false end
    h.IsPowerThrow = function() return false end
    h.GetInventory = function(self) return self._inv end
    h.GetHoldingItem = function(self) return self._inv._current end
    h.IsPlayCutScene = function(self) return self._cut end
    h.IsUnderWater = function(self) return self._underwater end
    h.IsActive = function() return true end
    h.GetController = function(self) return self._pc end
    h.GetHideObject = function(self) return self._hide_obj end
    h.LaunchCharacter = function(self, vel) self._launched = vel end
    h.K2_TeleportTo = function(self, loc, rot)
        self._pos = {X = loc.X, Y = loc.Y, Z = loc.Z}
        self._rot = {Pitch = rot.Pitch or 0, Yaw = rot.Yaw or 0, Roll = rot.Roll or 0}
        self._teleported = loc
        return true
    end
    return h
end

local function write_replica(dir, seq, tbl)
    fs[dir .. "\\replica.lua"] = "-- " .. tostring(seq) .. "\nreturn " .. lua_serialize(tbl) .. "\n"
end

local function start_session(dir, token)
    logs = {}
    sync_logs = {}
    stop_reasons = {}
    return coop.start(dir, token, json_encode,
        function(msg) logs[#logs + 1] = msg end,
        function(reason) stop_reasons[#stop_reasons + 1] = reason or "stop" end,
        function(sev, comp, msg)
            local line = "[" .. sev .. "] [" .. comp .. "] " .. msg
            logs[#logs + 1] = line
            if msg:find("[SYNC]", 1, true) then
                sync_logs[#sync_logs + 1] = msg
            end
        end)
end

local function step(c, dt)
    clock_val = clock_val + (dt or 0.08)
    return coop.tick(c)
end

local function has_sync_log(substr)
    for i = 1, #sync_logs do
        if sync_logs[i]:find(substr, 1, true) then return true end
    end
    return false
end

local passed = 0
local function run_test(name, fn)
    reset_fs()
    world_actors = {}
    first_actors = {}
    open_level_calls = {}
    clock_val = 10.0
    time_val = 1700000000
    fn()
    passed = passed + 1
    print("PASS: " .. name)
end

-- ============================================================================
-- TEST 1: Verified Mod Kit Enums & Canonical Sublevel Actor IDs
-- ============================================================================
run_test("verified_enums_and_canonical_sublevel_ids", function()
    assert(coop.ENUMS.EDoorState.DS_OPEN == 0, "DS_OPEN must be 0")
    assert(coop.ENUMS.EDoorState.DS_CLOSING == 1)
    assert(coop.ENUMS.EDoorState.DS_CLOSE == 2, "DS_CLOSE must be 2")
    assert(coop.ENUMS.EDoorState.DS_OPENING == 3)
    assert(coop.ENUMS.ETumblerState.TUMBLER_ON == 0, "TUMBLER_ON must be 0")
    assert(coop.ENUMS.ETumblerState.TUMBLER_OFF == 1, "TUMBLER_OFF must be 1")
    assert(coop.ENUMS.EFlatMode.FM_Free == 0 and coop.ENUMS.EFlatMode.FM_Hold == 11)
    assert(coop.ENUMS.ETrapState.TS_OPEN == 0 and coop.ENUMS.ETrapState.TS_CLOSING_GRAB == 5)
    assert(coop.ENUMS.ETrainMove.TM_STOP == 0 and coop.ENUMS.ETrainMove.TM_BACK == 2)
    assert(coop.ENUMS.ETrainState.TRAIN_OPENDOOR == 0 and coop.ENUMS.ETrainState.TRAIN_BRAKING == 4)
    assert(coop.ENUMS.EMovingState.MS_OPEN == 0 and coop.ENUMS.EMovingState.MS_CLOSING == 3)
    assert(coop.ENUMS.ENeighborState.NS_IDLE == 0 and coop.ENUMS.ENeighborState.NS_TUTORIAL == 4)

    assert(coop.canonical_actor_id("BP_Door_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Door_2", "Act1_Main")
        == "Act1_Main:BP_Door_2")
    assert(coop.canonical_actor_id("BP_Door_C /Game/Maps/Act1/NeighborHouseContent.NeighborHouseContent:PersistentLevel.BP_Door_14", "Act1_Main")
        == "NeighborHouseContent:BP_Door_14")
    assert(coop.canonical_actor_id("BP_Ventilation_door_C /Game/Maps/Act2/Act2_NeighborHouse.Act2_NeighborHouse:SubLevelA.BP_Ventilation_door_C_1", "Act2_Main")
        == "Act2_NeighborHouse/SubLevelA:BP_Ventilation_door_C_1")
end)

-- ============================================================================
-- TEST 2: Doors (DS_OPEN=0 / DS_CLOSE=2), Vents, Locks (open+close), Tumblers,
--         Windows (read-only), Per-Actor pcall Isolation, Readback Retry
-- ============================================================================
run_test("doors_vents_locks_pcall_isolation_and_readback_retry", function()
    local dir = "C:\\runtime"
    local world = make_world("Act1_Main")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human

    -- 1) Broken door that throws on GetDoorState() (caught by call_ufn -> ufn_unavailable)
    --    and a broken prop that throws inside pose() (caught by per-actor pcall -> actor_pcall_error).
    local bad_door = make_actor(world, "BP_Door_C", "BP_Door_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Door_Bad", 10, 0, 0, 0)
    bad_door.GetDoorState = function() error("simulated_native_fault") end
    local crash_prop = make_actor(world, "BP_Box_C", "BP_Box_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Box_Crash", 15, 0, 0, 0)
    crash_prop.K2_GetActorLocation = function() error("simulated_actor_crash") end

    -- 2) Stubborn door requiring 3 retries before SetForceDoorState takes effect!
    local stubborn_door = make_actor(world, "BP_Door_C", "BP_Door_C /Game/Maps/Act1/NeighborHouseContent.NeighborHouseContent:PersistentLevel.BP_Door_Stubborn", 20, 0, 0, 0)
    stubborn_door._state = 2 -- DS_CLOSE
    stubborn_door._calls = 0
    stubborn_door.GetDoorState = function(self) return self._state end
    stubborn_door.SetForceDoorState = function(self, st)
        self._calls = self._calls + 1
        if self._calls >= 3 then self._state = st end -- fail first 2 attempts!
    end

    -- 3) Vent (BP_Ventilation_door_C -> ASimple with FlatComponent:SetMode)
    local vent = make_actor(world, "BP_Ventilation_door_C", "BP_Ventilation_door_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Vent_1", 50, 0, 0, 0)
    vent.Mode = 2 -- FM_Fixed
    vent.FlatComponent = {
        _valid = true,
        IsValid = function(self) return self._valid end,
        SetMode = function(_, m) vent.Mode = m end,
    }

    -- 4) Lock (BP_Terminal_C -> ALock: IsOpen/OnChange, ZERO Open() calls!)
    local lock = make_actor(world, "BP_Terminal_C", "BP_Terminal_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Terminal_1", 60, 0, 0, 0)
    lock._open = false
    lock._onchange_vals = {}
    lock.IsOpen = function(self) return self._open end
    lock.OnChange = function(self, b) self._open = b; self._onchange_vals[#self._onchange_vals + 1] = b end
    lock.Open = function() error("FORBIDDEN C++-only ALock::Open called!") end

    -- 5) Tumbler (ATumbler: TUMBLER_ON=0, TUMBLER_OFF=1, ZERO NeighborChangeTumblerState!)
    local tumbler = make_actor(world, "BP_Tumbler_C", "BP_Tumbler_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Tumbler_1", 70, 0, 0, 0)
    tumbler._st = 1 -- TUMBLER_OFF
    tumbler.GetTumblerState = function(self) return self._st end
    tumbler.SetTumblerState = function(self, st) self._st = st end
    tumbler.NeighborChangeTumblerState = function() error("FORBIDDEN C++-only method called!") end

    -- 6) Window (AWindow: read-only properties ONLY, ZERO C++ methods!)
    local win = make_actor(world, "BP_Window_C", "BP_Window_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Window_1", 80, 0, 0, 0)
    win.bCrashed1 = true
    win.bCrashed2 = false
    win.bCrashed3 = false
    win.m_bBoarded = true
    win.SetCrashed = function() error("FORBIDDEN C++-only AWindow::SetCrashed called!") end

    world_actors["Door"] = {bad_door, stubborn_door}
    world_actors["BP_Ventilation_door_C"] = {vent}
    world_actors["Lock"] = {lock}
    world_actors["Tumbler"] = {tumbler}
    world_actors["Window"] = {win}
    world_actors["FlatActor"] = {crash_prop}

    local replica_state = {
        token = "tok1",
        trace_id = "ab12cd34ef56ab12cd34ef56",
        me = "76561198000000002",
        guest = true,
        map = "Act1_Main",
        path = "/Game/Maps/Act1/Act1_Main",
        epoch = 1,
        ts = time_val,
        replica_seq = 1,
        players = {},
        flags = {},
        objects = {
            ["Act1_Main:BP_Door_Bad"] = {k = "door", p = {x = 10, y = 0, z = 0, a = 0}, s = 0, v = 2, owner = ""},
            ["NeighborHouseContent:BP_Door_Stubborn"] = {k = "door", p = {x = 20, y = 0, z = 0, a = 0}, s = 0, v = 3, owner = ""}, -- DS_OPEN=0
            ["Act1_Main:BP_Vent_1"] = {k = "vent", p = {x = 55, y = 5, z = 0, a = 0}, s = 0, v = 2, owner = ""}, -- FM_Free=0
            ["Act1_Main:BP_Terminal_1"] = {k = "lock", p = {x = 60, y = 0, z = 0, a = 0}, s = 1, v = 2, owner = ""},
            ["Act1_Main:BP_Tumbler_1"] = {k = "tumbler", p = {x = 70, y = 0, z = 0, a = 0}, s = 0, v = 2, owner = ""}, -- TUMBLER_ON=0
            ["Act1_Main:BP_Window_1"] = {k = "window", p = {x = 80, y = 0, z = 0, a = 0}, s = 1, v = 1, owner = ""},
        },
        impacts = {},
        keyring = {},
        lockers = {},
        cart_pusher = {},
        acks = {},
        removed = {},
    }
    write_replica(dir, 1, replica_state)

    local c = start_session(dir, "tok1")
    -- Run enough ticks to scan all INDEX_SPEC classes and reach initial reconciliation.
    for _ = 1, 25 do step(c, 0.08) end

    -- Per-actor pcall isolation: bad door & crashing prop errored, yet vent/lock/tumbler all applied cleanly!
    assert(has_sync_log("GetDoorState"), "Throwing UFunction should log ufn_unavailable for GetDoorState")
    assert(has_sync_log("actor_pcall_error"), "Crashing actor read should log actor_pcall_error")
    assert(vent.Mode == 0 and vent._pos.X == 55, "Vent should be set to FM_Free=0 and moved to (55,5,0)")
    assert(lock._open == true and lock._onchange_vals[1] == true, "Lock should open via OnChange(true)")
    assert(tumbler._st == 0, "Tumbler should switch to TUMBLER_ON=0")

    -- Readback retry: stubborn_door took 3 attempts with backoff; verify applied_rev advanced ONLY after state matched!
    local ref_stub = c.refs["NeighborHouseContent:BP_Door_Stubborn"]
    assert(ref_stub ~= nil, "Sublevel door must be indexed")
    assert(stubborn_door._calls >= 1, "Stubborn door should have attempted apply")
    -- Advance time past backoff intervals (0.15s + 0.30s) so attempts 2 and 3 execute.
    for _ = 1, 10 do step(c, 0.16) end
    assert(stubborn_door._calls == 3, "Stubborn door should stop retrying once readback succeeds on attempt 3 (got " .. stubborn_door._calls .. ")")
    assert(stubborn_door._state == 0, "Stubborn door should now be DS_OPEN=0")
    assert(ref_stub.applied_rev == 3, "applied_rev must advance to 3 ONLY after readback matches")
    assert(has_sync_log("readback_mismatch"), "Failed readbacks must log readback_mismatch")
    local logged_door = false
    for _, line in ipairs(sync_logs) do
        if line:find('"event":"actor_readback"', 1, true)
            and line:find('"obj_id":"NeighborHouseContent:BP_Door_Stubborn"', 1, true)
            and line:find('"outcome":"applied"', 1, true)
            and line:find('"trace_id":"ab12cd34ef56ab12cd34ef56"', 1, true)
            and line:match('"after":{[^}]*"s":0') then logged_door = true end
    end
    assert(logged_door, "Successful door readback should record its actual state and shared trace ID")

    -- Lock closing (two-way ALock::OnChange(false))
    replica_state.objects["Act1_Main:BP_Terminal_1"].s = 0
    replica_state.objects["Act1_Main:BP_Terminal_1"].v = 3
    replica_state.replica_seq = 2
    write_replica(dir, 2, replica_state)
    step(c, 0.08)
    assert(lock._open == false and lock._onchange_vals[2] == false, "Lock should close via OnChange(false)")
end)

-- ============================================================================
-- TEST 3: Guest Intents + NACK Revert + ACK Processing (NO 16-tick rubberband)
-- ============================================================================
run_test("guest_intents_and_nack_revert", function()
    local dir = "C:\\runtime"
    local world = make_world("Act1_Main")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human

    local door = make_actor(world, "BP_Door_C", "BP_Door_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Door_1", 15, 20, 30, 0)
    door._state = 2 -- DS_CLOSE
    door.GetDoorState = function(self) return self._state end
    door.SetForceDoorState = function(self, st) self._state = st end
    world_actors["Door"] = {door}

    local replica_state = {
        token = "tok2",
        me = "76561198000000002",
        guest = true,
        map = "Act1_Main",
        epoch = 1,
        ts = time_val,
        replica_seq = 1,
        players = {},
        flags = {},
        objects = {
            ["Act1_Main:BP_Door_1"] = {k = "door", p = {x = 15, y = 20, z = 30, a = 0}, s = 2, v = 5, owner = ""},
        },
        acks = {},
    }
    write_replica(dir, 1, replica_state)

    local c = start_session(dir, "tok2")
    for _ = 1, 20 do step(c, 0.08) end
    assert(c.refs["Act1_Main:BP_Door_1"].applied_rev == 5)

    -- Guest opens door locally (DS_CLOSE=2 -> DS_OPEN=0)
    door._state = 0
    step(c, 0.08)

    local obs = fs[dir .. "\\observation.json"]
    assert(obs ~= nil, "observation.json should be written")
    assert(obs:find("\"intent\":\"set_door_state\"", 1, true), "Must emit explicit set_door_state intent, never toggle")
    assert(obs:find("\"state\":0", 1, true), "Intent must carry explicit DS_OPEN=0")
    assert(obs:find("\"expected_rev\":5", 1, true), "Intent must carry expected_rev=5")
    assert(obs:find("\"obs_seq\":", 1, true) and obs:find("\"lua_ts\":", 1, true), "Must include obs_seq and lua_ts")
    assert(not obs:find("toggle", 1, true), "NEVER emit toggle intent")
    local req_id = c.next_req_id
    assert(req_id >= 1)

    -- Host NACKs with door_locked -> guest MUST revert immediately and log exact reason!
    replica_state.replica_seq = 2
    replica_state.acks = {
        {req_id = req_id, ok = false, code = "door_locked", obj_id = "Act1_Main:BP_Door_1", rev = 5, state = 2},
    }
    write_replica(dir, 2, replica_state)
    step(c, 0.08)

    assert(door._state == 2, "Door must revert immediately to DS_CLOSE=2 on NACK")
    assert(c.applied_acks == 1, "applied_acks counter must increment")
    assert(has_sync_log("door_locked") and has_sync_log("nack_revert"), "Must log explicit NACK reason")
end)

-- ============================================================================
-- TEST 4: Zero-Loss Atomic IPC Swap + .bak Fallback + Stale/Drop Counters
-- ============================================================================
run_test("atomic_ipc_bak_swap_and_fallback", function()
    local dir = "C:\\runtime"
    local c = start_session(dir, "tok3")
    local target = dir .. "\\observation.json"
    local bak = target .. ".bak"

    -- Initial write (target does not exist -> direct rename)
    assert(coop._write_local(c, target, "{\"obs_seq\":1}") == true)
    assert(fs[target] == "{\"obs_seq\":1}")

    -- Second write (target exists on Windows -> MUST NOT remove target before rename! Must rotate to .bak!)
    fs_ops = {}
    assert(coop._write_local(c, target, "{\"obs_seq\":2}") == true)
    assert(fs[target] == "{\"obs_seq\":2}")
    assert(fs[bak] == "{\"obs_seq\":1}", "Previous frame must be preserved in .bak")
    for _, op in ipairs(fs_ops) do
        assert(not (op.op == "remove" and op.path == target), "FORBIDDEN: os.remove(target) must NEVER be called!")
    end

    -- Simulated failure on tmp -> target rename after rotating target -> .bak: MUST restore .bak!
    fail_second_rename = true
    assert(coop._write_local(c, target, "{\"obs_seq\":3}") == false)
    assert(fs[target] == "{\"obs_seq\":2}", "Previous valid frame must be restored from .bak on rename failure!")
    assert(c.ipc_drops == 1, "ipc_drops must increment on write failure")
    fail_second_rename = false

    -- Reader .bak fallback: remove primary replica.lua, keep valid replica.lua.bak!
    local world = make_world("Act1_Main")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human
    local good_rep = {
        token = "tok3", me = "76561198000000001", guest = false,
        map = "Act1_Main", epoch = 1, ts = time_val, replica_seq = 10,
        players = {}, flags = {}, objects = {},
    }
    fs[dir .. "\\replica.lua"] = "CORRUPT{{{{"
    fs[dir .. "\\replica.lua.bak"] = "-- 10\nreturn " .. lua_serialize(good_rep) .. "\n"
    step(c, 0.08)
    assert(c.replica ~= nil and c.replica.replica_seq == 10, "Replica reader must fall back to .bak on corrupt primary")

    -- Stale ts detection
    local stale_rep = {
        token = "tok3", me = "76561198000000001", guest = false,
        map = "Act1_Main", epoch = 1, ts = time_val - 20, replica_seq = 11,
        players = {}, flags = {}, objects = {},
    }
    fs[dir .. "\\replica.lua"] = "-- 11\nreturn " .. lua_serialize(stale_rep) .. "\n"
    fs[dir .. "\\replica.lua.bak"] = nil
    step(c, 0.08)
    assert(c.ipc_stale >= 1, "Stale replica must increment ipc_stale")
    assert(c.replica.replica_seq == 10, "Must retain last valid replica when new one is stale")
end)

-- ============================================================================
-- TEST 5: NO 400-Object Cap + Dead Actor Pruning
-- ============================================================================
run_test("no_400_cap_and_dead_actor_pruning", function()
    local dir = "C:\\runtime"
    local world = make_world("Act1_Main")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human

    local boxes = {}
    for i = 1, 425 do
        boxes[i] = make_actor(world, "BP_Box_C",
            "BP_Box_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Box_" .. i, i * 2, 0, 0, 0)
    end
    world_actors["FlatActor"] = boxes

    write_replica(dir, 1, {
        token = "tok4", me = "76561198000000001", guest = false,
        map = "Act1_Main", epoch = 1, ts = time_val, replica_seq = 1,
        players = {}, flags = {}, objects = {},
    })
    local c = start_session(dir, "tok4")
    for _ = 1, 40 do step(c, 0.08) end

    assert(#c.ref_order == 425, "All 425 actors must be indexed (got " .. #c.ref_order .. ")")
    local obs_count = 0
    for _ in pairs(c.observations) do obs_count = obs_count + 1 end
    assert(obs_count == 425, "Host must observe all 425 objects with NO 400 cap (got " .. obs_count .. ")")

    -- Invalidate 50 actors and verify ref_order is pruned!
    for i = 1, 50 do boxes[i]._valid = false end
    for _ = 1, 10 do step(c, 0.08) end
    assert(#c.ref_order == 375, "Dead actors must be pruned from ref_order (got " .. #c.ref_order .. ")")
end)

-- ============================================================================
-- TEST 6: Preserved #29 Throwing Mechanics (2s settle / 5s cap) & Knockdown
-- ============================================================================
run_test("throwing_mechanics_2s_settle_5s_cap_and_knockdown", function()
    local dir = "C:\\runtime"
    local world = make_world("Act1_Main")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human

    local ball = make_actor(world, "BP_Ball_C", "BP_Ball_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Ball_1", 10, 20, 30, 0)
    ball.FlatComponent = { _valid = true, IsValid = function() return true end, SetMode = function(_, m) ball._mode = m end }
    world_actors["FlatActor"] = {ball}
    human._inv:_add(ball)

    local rep = {
        token = "tok5", me = "76561198000000001", guest = false,
        map = "Act1_Main", epoch = 1, ts = time_val, replica_seq = 1,
        players = {}, flags = {},
        objects = {
            ["Act1_Main:BP_Ball_1"] = {k = "item", p = {x = 10, y = 20, z = 30, a = 0}, s = 1, v = 2, owner = "76561198000000001"},
        },
        authored = {["Act1_Main:BP_Ball_1"] = 2},
        impacts = {},
    }
    write_replica(dir, 1, rep)
    local c = start_session(dir, "tok5")
    for _ = 1, 25 do step(c, 0.08) end

    -- Verify frame.held reports selected ball!
    local obs1 = fs[dir .. "\\observation.json"]
    assert(obs1:find("\"held\":\"Act1_Main:BP_Ball_1\"", 1, true), "frame.held must report held ball")

    -- Throw ball! Remove from inventory and impart velocity = 1500
    human._inv:RemoveObject(ball)
    ball._vel = {X = 1500, Y = 0, Z = 0}
    ball._pos = {X = 80, Y = 20, Z = 40}
    step(c, 0.08)
    assert(c.flights["Act1_Main:BP_Ball_1"] ~= nil, "Flight tracking must start on throw")
    assert(c.observations["Act1_Main:BP_Ball_1"] and c.observations["Act1_Main:BP_Ball_1"].throw_speed == 1500,
        "throw_speed must be quantized & emitted")

    -- Still moving past 2.5s (within 5s hard cap) -> still tracked!
    rep.objects["Act1_Main:BP_Ball_1"].owner = ""
    rep.objects["Act1_Main:BP_Ball_1"].thrower = "76561198000000001"
    rep.objects["Act1_Main:BP_Ball_1"].s = 0
    rep.objects["Act1_Main:BP_Ball_1"].v = 3
    rep.replica_seq = 2
    write_replica(dir, 2, rep)
    ball._vel = {X = 1200, Y = 0, Z = 0}
    step(c, 2.5)
    assert(c.flights["Act1_Main:BP_Ball_1"] ~= nil, "Moving thrown prop must remain tracked past 2s up to 5s cap")

    -- Settle (velocity = 0) -> ends after 2s settle window!
    ball._vel = {X = 0, Y = 0, Z = 0}
    step(c, 0.1)
    assert(c.flights["Act1_Main:BP_Ball_1"] ~= nil and c.flights["Act1_Main:BP_Ball_1"].settled_since ~= nil)
    step(c, 2.1)
    assert(c.flights["Act1_Main:BP_Ball_1"] == nil, "Settled prop must end flight after 2s settle window")

    -- Knockdown impact from teammate throw
    rep.impacts = { ["76561198000000001"] = {n = 1, x = 1, y = 0, drop = ""} }
    rep.replica_seq = 3
    write_replica(dir, 3, rep)
    step(c, 0.08)
    assert(human._launched ~= nil and human._launched.X == 240, "apply_impact must call LaunchCharacter")
    assert(human._pc._ignore_move == true, "apply_impact must lock move input during knockdown")
    step(c, 1.0)
    assert(human._pc._ignore_move == false and c.knockdown == nil, "Knockdown must end cleanly after KNOCKDOWN_TIME")
end)

-- ============================================================================
-- TEST 7: Keyring, Lockers (1/spot), Barriers, Cart Pusher, Sosed & Goodbye
-- ============================================================================
run_test("keyring_lockers_barrier_cart_sosed_and_goodbye", function()
    local dir = "C:\\runtime"
    local world = make_world("Act1_Main")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human

    local sosed_ai = {
        _valid = true,
        _stopped = 0,
        IsValid = function(self) return self._valid end,
        StopMovement = function(self) self._stopped = self._stopped + 1 end,
    }
    local sosed = make_actor(world, "BP_Sosed_C", "BP_Sosed_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Sosed_1", 100, 100, 0, 0)
    sosed._state = 0 -- NS_IDLE
    sosed.GetController = function() return sosed_ai end
    sosed.GetState = function(self) return self._state end
    sosed.SetState = function(self, st) self._state = st end
    first_actors["BP_Sosed_C"] = sosed

    local locker = make_actor(world, "BP_Locker_C", "BP_Locker_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Locker_1", 20, 20, 0, 0)
    locker._state = 2
    locker._ejected = 0
    locker.GetDoorState = function(self) return self._state end
    locker.SetDoorState = function(self, st) self._state = st end
    locker.GetOut = function(self) self._ejected = self._ejected + 1; human._hide_obj = nil end
    world_actors["BP_Locker_C"] = {locker}

    local cart = make_actor(world, "BP_CartSpline_C", "BP_CartSpline_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Cart_1", 30, 30, 0, 0)
    cart.CurPos = 0.0
    world_actors["BP_CartSpline_C"] = {cart}

    local red_key = make_actor(world, "BP_Key_Red_C", "BP_Key_Red_C /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.BP_Key_Red_1", 12, 20, 30, 0)
    red_key.Code = "Red"
    world_actors["FlatActor"] = {red_key}

    local rep = {
        token = "tok6",
        me = "76561198000000002",
        guest = true,
        map = "Act1_Main",
        epoch = 1,
        ts = time_val,
        replica_seq = 1,
        players = {},
        flags = {DoubleJump = true},
        neighbor = {x = 120, y = 130, z = 0, a = 90},
        neighbor_state = 2, -- NS_ATTACK
        objects = {
            ["Act1_Main:BP_Locker_1"] = {k = "locker", p = {x = 20, y = 20, z = 0, a = 0}, s = 2, v = 1, owner = ""},
            ["Act1_Main:BP_Cart_1"] = {k = "cart", p = {x = 30, y = 30, z = 0, a = 0.0}, s = 0, v = 1, owner = ""},
            ["Act1_Main:BP_Key_Red_1"] = {k = "key", p = {x = 12, y = 20, z = 30, a = 0}, s = 0, v = 1, owner = ""},
        },
        keyring = {},
        lockers = {["Act1_Main:BP_Locker_1"] = "76561198000000001"}, -- host occupies locker!
        cart_pusher = {},
        barrier = {transition_id = "tr1", epoch = 1, boundary_id = "b1", target_map = "Act1_Main", state = "waiting"},
        acks = {},
    }
    write_replica(dir, 1, rep)
    local c = start_session(dir, "tok6")
    for _ = 1, 25 do step(c, 0.08) end

    -- Sosed guest suppression + ENeighborState sync + ability flag sync
    assert(sosed_ai._stopped >= 1, "Guest Sosed AI must call StopMovement()")
    assert(sosed._state == 2, "Guest Sosed ENeighborState must sync to NS_ATTACK=2")
    assert(human._double_jump == true, "Guest DoubleJump ability must sync via SetDoubleJump")

    -- Cutscene barrier ready/loaded intents, then proceeding -> acked!
    local obs = fs[dir .. "\\observation.json"]
    assert(obs:find("\"intent\":\"barrier_ready\"", 1, true) and obs:find("\"phase\":\"ready\"", 1, true),
        "Must emit barrier_ready phase=ready")
    assert(obs:find("\"phase\":\"loaded\"", 1, true), "Must emit barrier_ready phase=loaded on target_map match")
    rep.barrier.state = "proceeding"
    rep.replica_seq = 2
    write_replica(dir, 2, rep)
    step(c, 0.08)
    obs = fs[dir .. "\\observation.json"]
    assert(obs:find("\"phase\":\"acked\"", 1, true), "Must emit barrier_ready phase=acked when barrier proceeds")

    -- Locker 1/spot guard: trying to hide in host's occupied locker immediately ejects!
    human._hide_obj = locker
    step(c, 0.08)
    assert(locker._ejected == 1, "Occupied locker must eject guest via GetOut()")

    -- Keyring: guest picks up red key -> emits pickup_item + add_keyring!
    human._inv:_add(red_key)
    step(c, 0.08)
    obs = fs[dir .. "\\observation.json"]
    assert(obs:find("\"intent\":\"add_keyring\"", 1, true) and obs:find("\"code\":\"Red\"", 1, true),
        "Picking up key must emit add_keyring with code=Red")

    local cart_id = "Act1_Main:BP_Cart_1"
    rep.objects[cart_id].p.a, rep.objects[cart_id].v = 80, 2
    rep.replica_seq = 2.5
    write_replica(dir, 25, rep)
    step(c, 0.08)
    step(c, 0.05)
    assert(cart.CurPos > 0 and cart.CurPos < 80, "Remote cart must interpolate")
    step(c, 0.10)
    assert(cart.CurPos == 80, "Cart must arrive at the latest authoritative position")
    assert(not fs[dir .. "\\observation.json"]:find("cart_claim", 1, true), "Do not echo interpolated movement")
    -- Cart pusher: guest pushes unclaimed cart -> emits cart_claim + cart_push!
    cart.CurPos = 0.45
    step(c, 0.08)
    obs = fs[dir .. "\\observation.json"]
    assert(obs:find("\"intent\":\"cart_claim\"", 1, true) and obs:find("\"intent\":\"cart_push\"", 1, true),
        "Guest cart push must emit cart_claim + cart_push")

    for _, request in ipairs(c.pending_intents) do
        if request.intent == "cart_push" then
            assert(request.expected_rev == 3, "The claim advances the cart revision before the push")
        end
    end

    -- Clean host_left goodbye stops loop immediately with reason!
    rep.goodbye = "host_left"
    rep.replica_seq = 3
    write_replica(dir, 3, rep)
    local done = step(c, 0.08)
    assert(done == true, "tick() must return true immediately on goodbye")
    assert(stop_reasons[1] == "host_left", "stop callback must receive host_left reason")
end)

-- ============================================================================
-- TEST 8: Neon-Verifier Regression Suite (Umbrella, Train 2-arg, Guarded bHidden,
--         Cross-Map Barrier Wait, Host CashBox Writeback, Team Reset, Natural Catch/Fall)
-- ============================================================================
run_test("verifier_regressions_umbrella_train_barrier_cash_reset_catch", function()
    local dir = "C:\\runtime"
    local world = make_world("Fear_Supermarket")
    local human = make_human(world)
    first_actors["BP_Human_C"] = human

    -- 1) Umbrella open on ground (must sample s=0, and hide when owned by teammate)
    local umb = make_actor(world, "BP_Umbrella_C", "BP_Umbrella_C /Game/Maps/Fear_Supermarket.Fear_Supermarket:PersistentLevel.BP_Umbrella_1", 10, 10, 10, 0)
    umb.IsOpen = function() return true end
    world_actors["Umbrella"] = {umb}

    -- 2) Train (must pass human as 2nd arg to SetTrainState & SetMoveState!)
    local train = make_actor(world, "BP_Train_C", "BP_Train_C /Game/Maps/Fear_Supermarket.Fear_Supermarket:PersistentLevel.BP_Train_1", 40, 40, 0, 0)
    train._ts, train._mv = 0, 0
    train._ts_char, train._mv_char = nil, nil
    train.GetTrainState = function(self) return self._ts end
    train.GetMoveState = function(self) return self._mv end
    train.SetTrainState = function(self, st, ch) self._ts = st; self._ts_char = ch end
    train.SetMoveState = function(self, mv, ch) self._mv = mv; self._mv_char = ch end
    world_actors["Train"] = {train}

    -- 3) Door for team_reset epoch-bump test
    local door = make_actor(world, "BP_Door_C", "BP_Door_C /Game/Maps/Fear_Supermarket.Fear_Supermarket:PersistentLevel.BP_Door_1", 25, 25, 0, 0)
    door._state = 0 -- DS_OPEN
    door.GetDoorState = function(self) return self._state end
    door.SetForceDoorState = function(self, st) self._state = st end
    world_actors["Door"] = {door}

    -- 4) Host CashBox writeback when guest completes checkout
    local cash = make_actor(world, "BP_HumanCashBox_C", "BP_HumanCashBox_C /Game/Maps/Fear_Supermarket.Fear_Supermarket:PersistentLevel.BP_CashBox_1", 30, 30, 0, 0)
    cash.bAllFound = false
    cash.HumanFinishedSupermarket = false
    first_actors["BP_HumanCashBox_C"] = cash

    -- 5) Prop whose bHidden getter throws (readback_matches must guard via read_prop)
    local weird_box = make_actor(world, "BP_Box_C", "BP_Box_C /Game/Maps/Fear_Supermarket.Fear_Supermarket:PersistentLevel.BP_Box_HiddenThrow", 15, 15, 15, 0)
    weird_box.bHidden = nil
    setmetatable(weird_box, {
        __index = function(_, key)
            if key == "bHidden" then error("bHidden_read_fault") end
            return nil
        end,
    })
    world_actors["FlatActor"] = {weird_box}

    -- Start as HOST first to verify host CashBox writeback + ground umbrella s=0 + cross-map barrier wait!
    local rep = {
        token = "tok8",
        me = "76561198000000001",
        guest = false,
        map = "Fear_Supermarket",
        epoch = 1,
        ts = time_val,
        replica_seq = 1,
        players = {},
        flags = {bAllFound = true, HumanFinishedSupermarket = true},
        objects = {
            ["Fear_Supermarket:BP_Umbrella_1"] = {k = "umbrella", p = {x = 10, y = 10, z = 10, a = 0}, s = 1, v = 2, owner = "76561198000000002"},
            ["Fear_Supermarket:BP_Train_1"] = {k = "train", p = {x = 40, y = 40, z = 0, a = 0}, s = 3, move = 1, v = 2, owner = ""},
            ["Fear_Supermarket:BP_Door_1"] = {k = "door", p = {x = 25, y = 25, z = 0, a = 0}, s = 0, v = 5, owner = ""},
            ["Fear_Supermarket:BP_Box_HiddenThrow"] = {k = "item", p = {x = 15, y = 15, z = 15, a = 0}, s = 0, v = 2, owner = ""},
        },
        -- Cross-map barrier targeting Act2_Main while on Fear_Supermarket & cut=false -> MUST NOT auto-ready!
        barrier = {transition_id = "gather_act2", epoch = 1, boundary_id = "exit", target_map = "Act2_Main", state = "waiting"},
        keyring = {"Red"},
        removed = {},
        acks = {},
    }
    write_replica(dir, 1, rep)
    local c = start_session(dir, "tok8")
    for _ = 1, 25 do step(c, 0.08) end

    -- Assert 1: Umbrella owned by peer was hidden (not skipped by READONLY_KINDS!)
    assert(umb.bHidden == true, "Teammate-owned umbrella must be hidden by apply_state")
    -- Drop umbrella -> unhidden & moved & sampled s=0 even though IsOpen()==true
    rep.objects["Fear_Supermarket:BP_Umbrella_1"] = {k = "umbrella", p = {x = 99, y = 10, z = 10, a = 0}, s = 0, v = 3, owner = ""}
    rep.replica_seq = 2
    write_replica(dir, 2, rep)
    step(c, 0.08)
    assert(umb.bHidden == false and umb._pos.X == 99, "Dropped umbrella must unhide and move to drop pose")

    -- Assert 2: Train UFunctions received human as 2nd argument!
    assert(train._ts == 3 and train._ts_char == human, "SetTrainState must pass human as 2nd arg")
    assert(train._mv == 1 and train._mv_char == human, "SetMoveState must pass human as 2nd arg")

    -- Assert 3: Throwing bHidden property did not crash reconcile!
    assert(c.refs["Fear_Supermarket:BP_Box_HiddenThrow"].applied_rev == 2, "Guarded bHidden readback must succeed cleanly")

    -- Assert 4: Cross-map barrier did NOT auto-ready while on Fear_Supermarket outside cutscene!
    local obs = fs[dir .. "\\observation.json"] or ""
    assert(not obs:find("\"intent\":\"barrier_ready\"", 1, true), "Cross-map gather barrier MUST NOT auto-ready")

    -- Assert 5: Host wrote guest-completed supermarket flags back into BP_HumanCashBox_C!
    assert(cash.bAllFound == true and cash.HumanFinishedSupermarket == true,
        "Host must write guest-completed checkout flags back into BP_HumanCashBox_C")

    -- Assert 6: Same-map epoch bump (team_reset epoch 1 -> 2) clears ref.applied_rev/keyring/barrier_sent and reconciles v=1 door!
    assert(c.refs["Fear_Supermarket:BP_Door_1"].applied_rev == 5)
    assert(c.keyring_set["Red"] == true)
    rep.epoch = 2
    rep.keyring = {}
    rep.objects["Fear_Supermarket:BP_Door_1"] = {k = "door", p = {x = 25, y = 25, z = 0, a = 0}, s = 2, v = 1, owner = ""} -- DS_CLOSE=2 at v=1!
    rep.replica_seq = 3
    write_replica(dir, 3, rep)
    step(c, 0.08)
    assert(door._state == 2, "Same-map team_reset epoch bump must reconcile v=1 door back to DS_CLOSE=2")
    assert(c.refs["Fear_Supermarket:BP_Door_1"].applied_rev == 1, "ref.applied_rev must reset and verify v=1 after epoch bump")
    assert(c.keyring_set["Red"] == nil, "keyring_set must clear on same-map epoch bump")

    -- Assert 7: Natural Neighbor catch (ES_DEATH=3) emits debounced request_catch reason=neighbor; void fall emits reason=fall!
    human._human_state = 3 -- ES_DEATH
    step(c, 0.08)
    obs = fs[dir .. "\\observation.json"] or ""
    assert(obs:find("\"intent\":\"request_catch\"", 1, true) and obs:find("\"reason\":\"neighbor\"", 1, true),
        "ES_DEATH transition must emit request_catch reason=neighbor")
    local count_after_death = c.next_req_id
    step(c, 0.08)
    assert(c.next_req_id == count_after_death, "request_catch must debounce while still in ES_DEATH")

    -- Recover to alive, advance past cooldown, then fall into void (z < -5000)
    human._human_state = 0
    step(c, 2.2)
    human._pos.Z = -5500
    step(c, 0.08)
    obs = fs[dir .. "\\observation.json"] or ""
    assert(obs:find("\"reason\":\"fall\"", 1, true), "Void fall (z < -5000) must emit request_catch reason=fall")
end)

run_test("natural_catch_preserves_native_respawn_and_reacquires_neighbor", function()
    local dir, me = "C:\\runtime", "76561198000000001"
    local world = make_world("Act1_Main")
    local human = make_human(world)
    human.CharacterMovement = {
        IsValid = function() return true end,
        IsMovingOnGround = function() return human._grounded end,
    }
    human._grounded = true
    local old = make_actor(world, "BP_Sosed_C", "old", 0, 0, 0, 0)
    first_actors.BP_Human_C, first_actors.BP_Sosed_C = human, old
    local state = {token="catch", me=me, map="Act1_Main", epoch=1, ts=time_val,
        players={}, objects={}, flags={}, acks={}}
    write_replica(dir, 1, state)
    local c = start_session(dir, "catch")
    step(c, 0.08)
    assert(c.neighbor == old, "The original Neighbor must be tracked")
    human._human_state, human._grounded = 3, false
    step(c, 0.08)
    state.recoveries = {[me]={seq=1, reason="neighbor", spawn={x=500,y=0,z=30,a=0}}}
    state.ts = time_val
    write_replica(dir, 2, state)
    step(c, 0.08)
    assert(not human._teleported and not c.last_recovery_seq, "A pending catch must wait for stock death to finish")

    old._valid = false
    first_actors.BP_Sosed_C = make_actor(make_world("Act1_Main"), "BP_Sosed_C", "stale world", 0, 0, 0, 0)
    local replacement = make_actor(world, "BP_Sosed_C", "replacement", 100, 0, 0, 0)
    world_actors.Sosed = {first_actors.BP_Sosed_C, replacement}
    human._human_state, human._pos.X = 0, 240
    step(c, 0.5)
    assert(c.neighbor == replacement, "Resolve the current-world replacement promptly")
    assert(not human._teleported and not c.last_recovery_seq, "Wait until the stock pawn is grounded")
    human._grounded = true
    step(c, 0.08)
    assert(not human._teleported and human._pos.X == 240 and c.last_recovery_seq == 1,
        "A completed stock respawn should be acknowledged at its own position")
    assert(has_sync_log("native_neighbor_respawn"))
    assert((fs[dir .. "\\observation.json"] or ""):find('"intent":"ack_recovery"', 1, true))
    step(c, 0.08)
    assert(c.neighbor == replacement, "Keep tracking the respawned Neighbor after acknowledging the catch")
end)

run_test("lost_world_rebinds_controller_without_respawning_guest", function()
    local dir="C:\\runtime"
    local world=make_world("Act1_Main")
    local stale=make_human(world)
    first_actors.BP_Human_C=stale
    write_replica(dir,1,{token="abc",guest=true,me="76561198000000001",map="Act1_Main",
        epoch=1,ts=time_val,players={},objects={},flags={},acks={}})
    local c=start_session(dir,"abc")
    step(c,0.08)
    assert(c.matching_map and math.abs(c.mesh_lift+63)<0.001)
    c.placed=true
    stale._world=nil
    step(c,0.08)
    assert(not c.matching_map and not c.human)
    local replacement=make_human(world)
    replacement.IsA=function() return true end
    replacement._pc.K2_GetPawn=function() return replacement end
    replacement._pc.GetWorld=function() return world end
    world_actors.PlayerController={replacement._pc}
    world._valid=false
    local prev=c.pose_seq
    step(c,0.3)
    assert(c.human==replacement and c.matching_map and c.placed and c.pose_seq>prev)
    replacement._world=nil
    replacement._pc.GetWorld=function() return nil end
    replacement._pc.GetFullName=function() return "PlayerController /Game/Maps/Act1/Act1_Main.Act1_Main:PersistentLevel.PC" end
    replacement.GetOuter=function() return {GetAddress=function() return 7 end,GetOuter=function() return world end} end
    prev=c.pose_seq
    step(c,0.3)
    assert(c.matching_map and c.pose_seq>prev and c.placed)
    coop.shutdown()
    assert(not coop.current)
end)

run_test("guest_exact_spawn_once_without_indexed_props", function()
    local dir = "C:\\runtime"
    local h = make_human(make_world("Act1_Main"))
    first_actors.BP_Human_C = h
    local attempts, teleport = 0, h.K2_TeleportTo
    h.K2_TeleportTo = function(self, p, r)
        attempts = attempts + 1
        if attempts == 1 then return false end
        if attempts == 2 then return true end -- success without moving
        return teleport(self,p,r)
    end
    local s = {token="abc",guest=true,me="76561198000000001",map="Act1_Main",
        epoch=1,ts=time_val,players={},objects={},flags={},acks={},
        checkpoint={x=65,y=10,z=20,a=73},barrier={state="waiting"}}
    write_replica(dir,1,s)
    local c = start_session(dir,"abc")
    for _=1,6 do step(c,0.08) end
    assert(attempts==0 and not c.placed)
    s.barrier=nil
    write_replica(dir,2,s)
    for _=1,8 do step(c,0.08) end
    assert(attempts==2 and not c.placed)
    for _=1,8 do step(c,0.08) end
    assert(attempts==3 and c.placed and h._pos.X==65 and h._pos.Y==10 and h._pos.Z==20 and h._rot.Yaw==73)
    h._pos.X=999
    for _=1,12 do step(c,0.08) end
    assert(attempts==3 and h._pos.X==999)
end)

run_test("guest_motion_spacing_and_stall", function()
    local dir, peer = "C:\\runtime", "76561198000000002"
    local world=make_world("Act1_Main")
    first_actors.BP_Human_C=make_human(world)
    write_replica(dir,1,{token="abc",me="76561198000000001",guest=true,map="Act1_Main",
        epoch=1,ts=time_val,players={},objects={},flags={},acks={}})
    local c=start_session(dir,"abc")
    step(c,0.08)
    local actor=make_actor(world,"SkeletalMeshActor","test",0,0,0,0)
    for seq=1,6 do
        if seq==2 then c.avatars[peer]=actor end
        fs[c.motion_path]="abc Act1_Main 1 "..seq.." "..(seq*2).."\n"..peer.." "..(seq*20).." 0 5 0 0\n"
        step(c,seq%2==0 and 0.091 or 0.037)
    end
    local samples=c.motion[peer].samples
    assert(#samples==6)
    local gap=samples[6].t-samples[5].t
    assert(gap>0.058 and gap<0.073,tostring(gap)..' source '..tostring(samples[6].source_seq)..' teleport '..tostring(c.motion[peer].teleport))
    local x=actor._pos.X
    step(c,0.008)
    assert(actor._pos.X>x and actor._pos.X<120)
    for _=1,60 do step(c,0.01) end
    assert(math.abs(actor._pos.X-120)<0.2 and not c.motion[peer].running)
end)

run_test("guest_joins_host_basement_even_during_local_intro", function()
    local dir = "C:\\runtime"
    local human = make_human(make_world("Act1_Main"))
    human._cut = true
    first_actors["BP_Human_C"] = human
    local path = "/Game/Maps/Act1_Basement/Act1_Basement_Main"
    write_replica(dir,1,{token="abc",guest=true,map="Act1_Basement_Main",path=path,
        epoch=1,ts=time_val,players={},flags={},objects={},acks={}})
    local c = start_session(dir, "abc")
    for _=1,25 do step(c,0.08) end
    assert(#open_level_calls==1 and open_level_calls[1]==path)
    assert(not c.matching_map and not fs[c.pose_path])
end)

run_test("personal_recovery_retry_and_remote_respawn_snap", function()
    local dir, me, peer = "C:\\runtime", "76561198000000001", "76561198000000002"
    local human = make_human(make_world("Act1_Main"))
    first_actors["BP_Human_C"] = human
    local attempts, resets, teleport = 0, 0, human.K2_TeleportTo
    human.K2_TeleportTo = function(self, loc, rot)
        attempts = attempts + 1
        if attempts == 1 then return false end
        return teleport(self, loc, rot)
    end
    human._pc.ResetIgnoreInputFlags = function() resets = resets + 1 end
    local rep = {token="abc", me=me, guest=true, map="Act1_Main", epoch=1, ts=time_val,
        replica_seq=1, players={}, flags={}, objects={}, acks={}, recoveries={
            [me]={seq=1, spawn={x=10,y=20,z=30,a=90},reason="force_death",acked=false},
        }}
    write_replica(dir, 1, rep)
    local c = start_session(dir, "abc")
    for _=1,5 do step(c, 0.08) end
    assert(attempts == 1 and not c.last_recovery_seq and resets == 0)
    assert(not (fs[dir .. "\\observation.json"] or ""):find("ack_recovery"))
    for _=1,20 do step(c, 0.08) end
    assert(attempts == 2 and resets == 1 and c.last_recovery_seq == 1)
    assert(human._teleported.X == 10 and has_sync_log("ack_recovery"))
    local function motion(seq, dt)
        fs[c.motion_path] = "abc Act1_Main 1 " .. seq .. "\n" .. peer .. " " .. seq .. " 2 3 90 0\n"
        step(c, dt)
        return #c.motion[peer].samples
    end
    assert(motion(1,0.08)==1 and motion(2,0.08)==2)
    rep.recoveries[peer] = {seq=2,acked=true}
    rep.replica_seq = 2
    write_replica(dir, 2, rep)
    assert(motion(3,0.12)==1 and motion(4,0.08)==2)
    assert(motion(5,0.5)==1)
    assert(attempts == 2 and resets == 1)
end)

run_test("windows_motion_emotes_and_timeout", function()
    local dir, peer = "C:\\runtime", "76561198000000002"
    local world = make_world("Act1_Main")
    first_actors.BP_Human_C = make_human(world)
    write_replica(dir,1,{token="abc", me="76561198000000001",guest=false,map="Act1_Main",
        epoch=1, ts=time_val, players={}, flags={}, objects={}, acks={}})
    local c = start_session(dir,"abc")
    local heard = 0
    c.emotes = {active=function() return 2 end, cancel=function() end, hear=function(id) heard=id end}
    local function motion(seq, suffix)
        fs[c.motion_path] = "abc Act1_Main 1 "..seq.."\r\n"..peer.." 60 0 5 0 0"..suffix.."\r\n"
        step(c,0.08)
    end
    motion(1," 1")
    assert(c.motion[peer].emote==1 and fs[c.pose_path]:find('"emote":2',1,true))
    local avatar = make_actor(world,"SkeletalMeshActor","test",0,0,0,0)
    local played
    avatar.SkeletalMeshComponent={PlayAnimation=function(_,clip) played=clip end}
    c.avatars[peer]=avatar
    local function clip() return {IsValid=function() return true end} end
    c.clips={KP_BillyBounce=clip(),KP_SheBuggin=clip(),idle=clip()}
    local previous = coop._sys.play_dance
    coop._sys.play_dance=function(mesh,name) mesh:PlayAnimation(c.clips[name],true) end
    motion(2," 1")
    assert(heard==1 and played==c.clips.KP_BillyBounce and avatar._pos.Z == 5+c.mesh_lift)
    motion(3," 2")
    assert(heard==2 and played==c.clips.KP_SheBuggin)
    motion(4," 3")
    assert(c.motion_seq==3)
    step(c,0.6)
    assert(heard==0 and played==c.clips.idle and avatar._pos.Z==5+c.mesh_lift)
    motion(5,"")
    assert(not c.motion[peer].emote)
    local worn
    c.emotes.stock=function() return {} end
    c.emotes.wear=function(_,id) worn=id end
    motion(6," 1 5")
    assert(worn==5 and c.motion[peer].emote==1 and played==c.clips.KP_BillyBounce)
    motion(7," 0 2")
    assert(worn==2 and not c.motion[peer].emote)
    motion(8," 1 7")
    assert(c.motion_seq==8 and worn==7)
    motion(9," 1 8")
    assert(c.motion_seq==8 and worn==7)
    motion(10,"")
    assert(worn==0)
    coop._sys.play_dance=previous
end)

run_test("Cumulative replica changes retain untouched objects across skipped updates", function()
    local dir = "delta"
    local c = start_session(dir, "delta")
    local function send(seq, base, objects)
        write_replica(dir, seq, {token="delta", ts=time_val, map="Main_Level", epoch=1,
            replica_seq=seq, replica_base=base, objects=objects, players={}, flags={}, acks={}})
        step(c, 0.1)
    end
    send(1, nil, {a={v=1}, b={v=2}})
    send(3, 1, {a={v=3}})
    assert(c.replica.objects.a.v == 3 and c.replica.objects.b.v == 2)
    send(4, 2, {a={v=4}})
    assert(c.replica.objects.a.v == 3 and not c.full_replica)
    send(5, nil, {a={v=5}})
    assert(c.replica.objects.a.v == 5 and not c.replica.objects.b)
end)

run_test("Act1 car crash exits via native lighting cleanup before recovery", function()
    local world = make_world("Act1_Main")
    local h = make_human(world)
    first_actors.BP_Human_C = h
    local c = start_session("crash", "abc")
    write_replica("crash",1,{token="abc", me="76561198000000001",guest=false,map="Act1_Main",
        epoch=1, ts=time_val, players={}, flags={}, objects={}, acks={}})
    step(c)
    local level = make_actor(world, "LevelStreamingKismet", "CarCrash",0,0,0,0)
    local visible, calls = true, 0
    level.IsLevelVisible = function() return visible end
    c.gameplay_statics = {IsValid=function() return true end, GetStreamingLevel=function(_,_,k)
        assert(k=="CarCrash")
        return level
    end}
    c.act = make_actor(world, "BP_Act1_C", "Act",0,0,0,0)
    c.act.FinishCarCrash = function()
        calls, visible, h._pos.Z = calls+1, false, 178
    end
    step(c,1.1)
    h._cut = true
    h._pos.Z = -5607
    step(c,2.1)
    assert(calls==0)
    h._cut = false
    step(c,0.2)
    assert(calls==0 and not c.catch_active)
    step(c,2.1)
    assert(calls==1 and h._pos.Z==178 and not has_sync_log("natural_catch"))
    h._pos.Z = -6000
    step(c,0.2)
    assert(c.catch_active and has_sync_log("natural_catch"))
end)

run_test("Act1 demo watchdog and guest native day mode respect cutscenes", function()
    local world = make_world("Act1_Main")
    local h = make_human(world)
    first_actors.BP_Human_C = h
    local c = start_session("day", "abc")
    write_replica("day",1,{token="abc", me="76561198000000001",guest=true,map="Act1_Main",
        epoch=1, ts=time_val, players={}, flags={DayNight=true}, objects={}, acks={}})
    step(c)
    local n = make_actor(world, "BP_Sosed_C", "Neighbor", 0,0,0,0)
    local act = make_actor(world, "BP_Act1_C", "Act", 0,0,0,0)
    local gm = make_actor(world, "BP_GameMode_C", "Mode", 0,0,0,0)
    c.act, c.neighbor = act, n
    local mode, changes, finishes = 1, 0, 0
    gm.GetDayMode = function() return mode end
    gm.IsRandomDayMode = function() return false end
    gm.SetDayMode = function(_,v) mode, changes = v, changes+1 end
    c.gameplay_statics = {IsValid=function() return true end, GetGameMode=function() return gm end}
    n.bHidden, n.GetState = true, function() return 3 end
    act.bFinishCarCrash = false
    act.FinishCarCrash = function() finishes = finishes+1; act.bFinishCarCrash = true end
    h._cut = true
    step(c,4)
    assert(changes==0 and finishes==0)
    h._cut = false
    step(c,0.2)
    assert(mode==3 and changes==1 and finishes==0)
    step(c,3.2)
    step(c,1.2)
    assert(finishes==1 and changes==1)
end)

run_test("Missing replica reports health and closes once after timeout", function()
    local c = start_session("timeout", "timeout")
    assert(not step(c))
    assert(not step(c, 11))
    assert(has_sync_log("runtime_health"))
    assert(#stop_reasons == 0)
    assert(step(c, 50))
    assert(#stop_reasons == 1 and stop_reasons[1] == "replica_timeout")
end)

print("ALL " .. tostring(passed) .. " COOP_SYNC_MOCK TESTS PASSED")
