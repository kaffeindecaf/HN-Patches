-- Steam co-op uses a local campaign world on each PC. Only the local human
-- owns input, inventory UI, overlap events, camera and cutscene playback.
local M = {}

local POSE_PERIOD, WORLD_PERIOD = 0.032, 0.075
local INTERPOLATION_DELAY, PREDICTION_LIMIT = 0.055, 0.080
local TELEPORT_DISTANCE = 400
local THROW_SPEED = 1000
local THROW_TRACK_SETTLE, THROW_TRACK_TIME = 2.0, 5.0
local THROW_SETTLE_SPEED = 20
local KNOCKDOWN_TIME = 0.95
local READBACK_MAX_RETRIES = 5
local READBACK_BASE_BACKOFF = 0.15
local READBACK_COOLDOWN = 3.0
local INTENT_TIMEOUT = 3.0
local REPLICA_MAX_BYTES = 2000000

-- Verified Hello Neighbor Mod Kit PDB enums (#31).
-- CRITICAL: EDoorState 0 is OPEN and 2 is CLOSE; ETumblerState 0 is ON and 1 is OFF.
local EDoorState = {
    DS_OPEN = 0,
    DS_CLOSING = 1,
    DS_CLOSE = 2,
    DS_OPENING = 3,
}
local ETumblerState = {
    TUMBLER_ON = 0,
    TUMBLER_OFF = 1,
}
local EFlatMode = {
    FM_Free = 0,
    FM_Delete = 1,
    FM_Fixed = 2,
    FM_Suspend = 3,
    FM_HumanHand = 4,
    FM_SosedHand = 5,
    FM_SosedBelt = 6,
    FM_Inventory = 7,
    FM_FixedNoCollision = 8,
    FM_HoldNoCollision = 9,
    FM_None = 10,
    FM_Hold = 11,
}
local ETrapState = {
    TS_OPEN = 0,
    TS_CLOSE = 1,
    TS_OPENING = 2,
    TS_CLOSING = 3,
    TS_GRAB = 4,
    TS_CLOSING_GRAB = 5,
}
local ETrainMove = {
    TM_STOP = 0,
    TM_FORWARD = 1,
    TM_BACK = 2,
}
local ETrainState = {
    TRAIN_OPENDOOR = 0,
    TRAIN_WAIT = 1,
    TRAIN_CLOSEDOOR = 2,
    TRAIN_MOVING = 3,
    TRAIN_BRAKING = 4,
}
local EMovingState = {
    MS_OPEN = 0,
    MS_CLOSE = 1,
    MS_OPENING = 2,
    MS_CLOSING = 3,
}
local ENeighborState = {
    NS_IDLE = 0,
    NS_HUNT = 1,
    NS_ATTACK = 2,
    NS_DEMO = 3,
    NS_TUTORIAL = 4,
}
local EHumanState = {
    ES_NORMAL = 0,
    ES_DEATH = 3,
    ES_INTRANSPORT = 13,
}
local FLAT_FREE = EFlatMode.FM_Free -- EFlatMode::FM_Free = 0 on Steam build 4340169.

M.ENUMS = {
    EDoorState = EDoorState,
    ETumblerState = ETumblerState,
    EFlatMode = EFlatMode,
    ETrapState = ETrapState,
    ETrainMove = ETrainMove,
    ETrainState = ETrainState,
    EMovingState = EMovingState,
    ENeighborState = ENeighborState,
    EHumanState = EHumanState,
}
M.CONSTANTS = {
    THROW_SPEED = THROW_SPEED,
    THROW_TRACK_SETTLE = THROW_TRACK_SETTLE,
    THROW_TRACK_TIME = THROW_TRACK_TIME,
    KNOCKDOWN_TIME = KNOCKDOWN_TIME,
    FLAT_FREE = FLAT_FREE,
}

local tunpack = table.unpack or unpack

-- System I/O indirection (uses standard Lua 5.4 io/os/load in UE4SS; overridable in mock tests).
local sys = {
    clock = function() return os.clock() end,
    time = function() return os.time() end,
    remove = function(path) return os.remove(path) end,
    rename = function(src, dst) return os.rename(src, dst) end,
    open = function(path, mode) return io.open(path, mode) end,
    load_chunk = function(src, name)
        if type(load) == "function" then
            return load(src, name, "t", {})
        end
        return nil
    end,
    find_all = function(cls) return FindAllOf(cls) end,
    find_first = function(cls) return FindFirstOf(cls) end,
    static_find = function(path) return StaticFindObject(path) end,
    fname = function(s) return FName(s) end,
    loop_delay = function(ms, fn) return LoopInGameThreadWithDelay(ms, fn) end,
}
M._sys = sys

local function now() return sys.clock() end
local function wall_time() return sys.time() end

local function wall_ts(c)
    local ct = now()
    local wt = wall_time()
    if not c._wall_base or math.abs((c._wall_base + ct) - wt) > 1.5 then
        c._wall_base = wt - ct
    end
    return math.floor((c._wall_base + ct) * 1000 + 0.5) / 1000
end

local function valid(o)
    if not o then return false end
    local ok, res = pcall(function() return o:IsValid() end)
    return ok and res == true
end

local function scrub_pii(v)
    if type(v) ~= "string" then return v end
    -- Redact 17-digit SteamIDs from log payloads.
    return (v:gsub("7656119%d%d%d%d%d%d%d%d%d%d", "<steam_id>"))
end

local function json_escape(s)
    return (tostring(s)
        :gsub("\\", "\\\\")
        :gsub("\"", "\\\"")
        :gsub("\n", "\\n")
        :gsub("\r", "\\r")
        :gsub("\t", "\\t")
        :gsub("[%z\1-\31]", function(ch) return string.format("\\u%04x", string.byte(ch)) end))
end

local function mini_json(v)
    local tv = type(v)
    if tv == "nil" then return "null" end
    if tv == "boolean" then return v and "true" or "false" end
    if tv == "number" then
        if v ~= v or v == math.huge or v == -math.huge then return "0" end
        return tostring(v)
    end
    if tv == "string" then return "\"" .. json_escape(scrub_pii(v)) .. "\"" end
    if tv == "table" then
        local keys = {}
        for k in pairs(v) do keys[#keys + 1] = tostring(k) end
        table.sort(keys)
        local parts = {}
        for i = 1, #keys do
            local k = keys[i]
            parts[i] = "\"" .. json_escape(k) .. "\":" .. mini_json(v[k])
        end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    return "\"" .. json_escape(tostring(v)) .. "\""
end

local function clog(c, severity, component, message)
    local clean = scrub_pii(tostring(message))
    if c and type(c.log_event) == "function" then
        c.log_event(severity, component, clean)
    elseif c and type(c.log) == "function" then
        c.log("[" .. tostring(severity) .. "] [" .. tostring(component) .. "] " .. clean)
    end
end

local function clog_throttled(c, key, severity, component, message)
    if not c then return end
    local t = now()
    if t >= (c.errors[key] or 0) and t >= (c.log_next[component] or 0) then
        c.errors[key] = t + 5
        c.log_next[component] = t + 1
        clog(c, severity, component, message)
    end
end

local function sync_log(c, severity, entry)
    if not c then return end
    local rec = {
        sync_schema = 1,
        trace_id = c.replica and c.replica.trace_id or "",
        ts = wall_time(),
        side = "lua",
        role = c.replica and (c.replica.guest and "guest" or "host") or "",
        event = entry.event or entry.outcome or "observation",
        map = c.map or "",
        epoch = entry.epoch ~= nil and entry.epoch or (c.epoch or 0),
        rev = entry.rev ~= nil and entry.rev or 0,
        req_id = entry.req_id ~= nil and entry.req_id or 0,
        obj_id = entry.obj_id or "",
        before = entry.before,
        after = entry.after,
        expected = entry.expected,
        kind = entry.kind,
        outcome = entry.outcome or "info",
    }
    if entry.detail ~= nil then rec.detail = scrub_pii(tostring(entry.detail)) end
    if entry.ipc_drops ~= nil then rec.ipc_drops = entry.ipc_drops end
    if entry.ipc_stale ~= nil then rec.ipc_stale = entry.ipc_stale end
    if entry.applied_acks ~= nil then rec.applied_acks = entry.applied_acks end
    clog(c, severity, "coop.sync", "[SYNC] " .. mini_json(rec))
end

local function sync_log_throttled(c, key, severity, entry)
    if not c then return end
    local t = now()
    if t >= (c.errors[key] or 0) then
        c.errors[key] = t + 5
        sync_log(c, severity, entry)
    end
end

local function trace(err)
    local msg = tostring(err)
    if type(debug) == "table" and type(debug.traceback) == "function" then
        local ok, tb = pcall(debug.traceback, msg, 2)
        if ok and type(tb) == "string" then return tb end
    end
    return msg
end

local function safe_xpcall(fn, ...)
    if type(xpcall) == "function" then
        return xpcall(fn, trace, ...)
    end
    return pcall(fn, ...)
end

-- Safe verified-UFunction invocation & property helpers (NEVER throws out to caller).
local function call_ufn(c, o, name, ...)
    if not valid(o) then return false, "invalid_object" end
    local args = {...}
    local n = select("#", ...)
    local ok, res = pcall(function()
        local fn = o[name]
        if fn == nil then error("missing_ufn:" .. tostring(name)) end
        return fn(o, tunpack(args, 1, n))
    end)
    if not ok then
        if c then
            sync_log_throttled(c, "ufn_" .. tostring(name), "WARN", {
                obj_id = "",
                outcome = "ufn_unavailable",
                detail = tostring(name) .. ":" .. tostring(res),
            })
        end
        return false, res
    end
    return true, res
end

local function read_prop(o, name)
    if not valid(o) then return false, nil end
    return pcall(function() return o[name] end)
end

local function write_prop(o, name, value)
    if not valid(o) then return false, "invalid_object" end
    return pcall(function() o[name] = value end)
end

local function to_enum_int(v, min_v, max_v)
    if type(v) == "boolean" then v = v and 1 or 0 end
    if type(v) ~= "number" then v = tonumber(v) end
    if type(v) ~= "number" or v ~= v then return nil end
    local n = math.floor(v + 0.5)
    if n < min_v or n > max_v then return nil end
    return n
end

local function to_fstring(v)
    if type(v) == "string" then return v end
    if v ~= nil then
        local ok, s = pcall(function()
            if type(v.ToString) == "function" then return v:ToString() end
            return tostring(v)
        end)
        if ok and type(s) == "string" and #s > 0 then return s end
    end
    return nil
end

local function pose(o)
    local p, r = o:K2_GetActorLocation(), o:K2_GetActorRotation()
    return {x = p.X, y = p.Y, z = p.Z, a = r.Yaw}
end

local function safe_pose(o)
    local ok, res = pcall(pose, o)
    if ok and type(res) == "table" then return res end
    return nil
end

local function vector(p) return {X = p.x, Y = p.y, Z = p.z} end

local function dist(p, q)
    if not p or not q then return 0 end
    return math.sqrt((p.x - q.x)^2 + (p.y - q.y)^2 + (p.z - q.z)^2)
end

local function yaw_delta(from, to) return (to - from + 180) % 360 - 180 end

local function move(o, p, upright, roll)
    local r = not upright and o:K2_GetActorRotation()
    o:K2_SetActorLocationAndRotation(vector(p), {Yaw = p.a, Roll = roll or (r and r.Roll or 0), Pitch = r and r.Pitch or 0}, false, {}, true)
end

local function sanitize_id_part(s, max_len)
    if type(s) ~= "string" then return nil end
    s = s:gsub("[^A-Za-z0-9_]", "_")
    if #s == 0 then return nil end
    if #s > max_len then s = s:sub(1, max_len) end
    return s
end

-- Stable canonical IDs supporting PersistentLevel AND streamed sublevels.
-- Matches @sync-core regex: [A-Za-z0-9_]{1,70}(/[A-Za-z0-9_]{1,40})?:[A-Za-z0-9_]{1,90}
local function canonical_actor_id(full_name, fallback_map)
    if type(full_name) ~= "string" then return nil end
    local path = full_name:match("^[^%s]+%s+(.+)$") or full_name
    local sublevel, outer_level, actor_name = path:match("/([^/%.]+)%.[A-Za-z0-9_%-]+:([^%.]+)%.([^%.]+)$")
    if not sublevel then
        sublevel, outer_level, actor_name = path:match("([A-Za-z0-9_%-]+):([^%.]+)%.([^%.]+)$")
    end
    if not sublevel then
        sublevel, actor_name = path:match("([A-Za-z0-9_%-]+):([A-Za-z0-9_%-]+)$")
    end
    if not sublevel then
        local tail = path:match("([A-Za-z0-9_%-]+)$")
        if tail and fallback_map then
            sublevel, actor_name = fallback_map, tail
        end
    end
    local left = sanitize_id_part(sublevel, 70)
    if left and outer_level and outer_level ~= "PersistentLevel" then
        local sub = sanitize_id_part(outer_level, 40)
        if sub and sub ~= left then
            left = left .. "/" .. sub
        end
    end
    local right = sanitize_id_part(actor_name, 90)
    if not left or not right then return nil end
    return left .. ":" .. right
end
M.canonical_actor_id = canonical_actor_id

local function add_sample(track, p, cut, t)
    local samples = track.samples
    local last = samples[#samples]
    if not last or cut ~= track.cut or dist(last, p) >= TELEPORT_DISTANCE then
        samples = {p}
        track.samples, track.draw, track.running, track.last_run = samples, nil, false, nil
        track.teleport = true
    else
        if #samples >= 6 then table.remove(samples, 1) end
        samples[#samples + 1] = p
    end
    p.t = t
    track.cut = cut
end

local function smooth(track, t)
    local samples = track.samples
    local latest = samples[#samples]
    local a, b = latest, latest
    local at = t - INTERPOLATION_DELAY
    for i = 2, #samples do
        a, b = samples[i - 1], samples[i]
        if b.t >= at then break end
    end
    local dt = b.t - a.t
    local alpha, speed_val = 0, 0
    if dt > 0 then
        alpha = math.max(0, math.min((at - a.t) / dt, 1 + PREDICTION_LIMIT / dt))
        local vx, vy = b.x - a.x, b.y - a.y
        speed_val = math.min(1200, math.sqrt(vx * vx + vy * vy) / dt)
        if at > b.t then
            local velocity = math.max(dist(a, b) / dt, 1)
            alpha = 1 + (alpha - 1) * math.min(1, 1200 / velocity)
        end
    end
    if t - latest.t > INTERPOLATION_DELAY + PREDICTION_LIMIT then speed_val = 0 end
    local result = track.draw or {}
    local x, y, z = a.x + (b.x - a.x) * alpha, a.y + (b.y - a.y) * alpha, a.z + (b.z - a.z) * alpha
    local angle = a.a + yaw_delta(a.a, b.a) * math.min(alpha, 2)
    if track.draw then
        local blend = 1 - math.exp(-math.min(t - track.draw_time, 0.10) / 0.032)
        x, y, z = result.x + (x - result.x) * blend, result.y + (y - result.y) * blend, result.z + (z - result.z) * blend
        angle = result.a + yaw_delta(result.a, angle) * blend
    end
    result.x, result.y, result.z, result.a = x, y, z, angle
    track.draw, track.draw_time = result, t
    track.running = speed_val > (track.running and 16 or 38)
    return result
end

local function remote(player, p, teammate_collision)
    local world = player:GetWorld()
    if not valid(world) then return nil end
    local body = world:SpawnActor(sys.static_find("/Script/Engine.SkeletalMeshActor"),
        {X = p.x, Y = p.y, Z = p.z + 200}, {Pitch = 0, Roll = 0, Yaw = p.a})
    if not body then return nil end
    local name = body:GetFullName()
    if not name:match("^SkeletalMeshActor ") then return nil end
    body:SetActorEnableCollision(teammate_collision == true)
    local mesh = body.SkeletalMeshComponent
    mesh:SetSkeletalMesh(player.Mesh.SkeletalMesh, true)
    mesh:SetVisibility(true, true)
    return name
end

local function clips(c, human)
    if not c.clip_actors then
        local mesh = human.Mesh and human.Mesh.SkeletalMesh
        if not valid(mesh) or not valid(mesh.Skeleton) then return end
        c.clip_skeleton = mesh.Skeleton:GetFullName()
        c.clip_actors, c.clip_offset, c.clips = sys.find_all("AnimSequence") or {}, 1, {}
    end
    local last = math.min(c.clip_offset + 63, #c.clip_actors)
    for i = c.clip_offset, last do
        local clip = c.clip_actors[i]
        if valid(clip) then
            local path = clip:GetFullName():lower()
            local state = path:match("idle_player") and "idle" or
                (path:match("runcasual") or path:match("kid_run") or path:match("teen__export_run_scared")) and "run"
            if state and not c.clips[state] and valid(clip.Skeleton) and clip.Skeleton:GetFullName() == c.clip_skeleton then
                c.clips[state] = clip
            end
        end
    end
    c.clip_offset = last + 1
    if last == #c.clip_actors then
        c.clip_actors = nil
        if not c.clips.idle or not c.clips.run then
            clog(c, "WARN", "coop.clips", "Missing animation clips idle=" .. tostring(c.clips.idle ~= nil)
                .. " run=" .. tostring(c.clips.run ~= nil))
        end
    end
end

local function avatars(c, human, t)
    local teammate_collision = c.replica and c.replica.mods and c.replica.mods.teammate_collision == true
    for id, actor in pairs(c.avatars) do
        if valid(actor) then
            if not c.motion[id] then
                pcall(function() actor:K2_DestroyActor() end)
                c.avatars[id], c.pending[id], c.animation[id] = nil, nil, nil
            elseif c.avatar_collision[id] ~= teammate_collision then
                call_ufn(c, actor, "SetActorEnableCollision", teammate_collision)
                c.avatar_collision[id] = teammate_collision
            end
        end
    end
    if c.t < 16 or c.inCut then return end
    for id, track in pairs(c.motion) do
        if id ~= "0" and not c.pending[id] and not track.cut and t >= (c.spawned[id] or 0) + 0.4 then
            c.spawned[id] = t
            c.pending[id] = remote(human, track.samples[#track.samples], teammate_collision)
            if not c.pending[id] then
                clog_throttled(c, "spawn_" .. id, "ERROR", "coop.players", "Failed to spawn remote player.")
            end
        end
    end
end

-- Spawned actors can be missing from UE4SS's validity cache throughout
-- an act. Resolve by the exact engine-assigned name in the current world.
-- Use uncached actors only within this game-thread call, never on a later tick.
local function resolve_avatars(c, clear)
    local missing, live = {}, {}
    for id, name in pairs(c.pending) do
        if not valid(c.avatars[id]) then
            missing[name] = id
            c.avatars[id] = nil
        end
    end
    if not next(missing) or not valid(c.human) then return live end
    local gs = sys.static_find("/Script/Engine.Default__GameplayStatics")
    local class = sys.static_find("/Script/Engine.SkeletalMeshActor")
    if not gs or not class then return live end
    local out = {}
    gs:GetAllActorsOfClass(c.human, class, out)
    for _, entry in pairs(out) do
        local o = entry:get()
        if o and o:GetAddress() ~= 0 then
            local name = o:GetFullName()
            local id = missing[name]
            if id then
                if clear or not c.motion[id] then
                    o:K2_DestroyActor()
                    c.pending[id], c.animation[id], c.avatar_collision[id] = nil, nil, nil
                else
                    if valid(o) then c.avatars[id] = o else live[id] = o end
                    local collision = c.replica.mods and c.replica.mods.teammate_collision == true or false
                    if c.avatar_collision[id] ~= collision then
                        o:SetActorEnableCollision(collision)
                        c.avatar_collision[id] = collision
                    end
                end
                missing[name] = nil
            end
        end
    end
    for _, id in pairs(missing) do
        if not c.motion[id] or now() - (c.spawned[id] or 0) > 1 then
            c.pending[id], c.animation[id], c.avatar_collision[id] = nil, nil, nil
        end
    end
    return live
end

local function clear_avatars(c)
    pcall(resolve_avatars, c, true)
    for id, actor in pairs(c.avatars or {}) do
        if valid(actor) then pcall(function() actor:K2_DestroyActor() end) end
        c.avatars[id] = nil
    end
    c.pending, c.animation, c.avatar_collision = {}, {}, {}
end

local dances = {"KP_BillyBounce","KP_SheBuggin"}

local periods = {KP_BillyBounce=337/30, KP_SheBuggin=231/30}

-- UE4SS reports IsValid=false for dynamically loaded sequences in retail.
-- Resolve only on transitions and hand the fresh reference directly to the mesh.
local function play_dance(mesh, name)
    local folder = "/Game/KPEmotes"
    local package = folder.."/"..name
    local path = package.."."..name
    local registry = sys.static_find("/Script/AssetRegistry.Default__AssetRegistryHelpers")
    local clip = registry:GetAsset({
        ObjectPath=sys.fname(path), PackageName=sys.fname(package),
        PackagePath=sys.fname(folder), AssetName=sys.fname(name), AssetClass=sys.fname("AnimSequence")
    })
    if not clip or clip:GetFullName() ~= "AnimSequence "..path
        or clip.Skeleton:GetFullName() ~= mesh.SkeletalMesh.Skeleton:GetFullName() then
        error("Missing or incompatible animation "..path)
    end
    mesh:PlayAnimation(clip,true)
    mesh:SetPlayRate(clip.SequenceLength / periods[name])
end
M._sys.play_dance = play_dance

local function render_actor(actor, track, t, lift, yaw, upright, roll, dancing)
    local p = smooth(track, t)
    local state = dancing and not track.running and dances[track.emote]
    local dest = track.dest or {}
    dest.x, dest.y, dest.z, dest.a = p.x, p.y, p.z + lift, p.a + yaw
    local prev = track.applied
    if track.teleport or not prev or prev.roll ~= roll or dist(dest, prev) > 0.1 or math.abs(yaw_delta(prev.a, dest.a)) > 0.1 then
        move(actor, dest, upright, roll)
        prev = prev or {}
        prev.x, prev.y, prev.z, prev.a = dest.x, dest.y, dest.z, dest.a
        prev.roll = roll
        track.applied, track.dest, track.teleport = prev, dest, false
    end
    return state
end

local function render(c, t)
    local nearest, audible = 1500, 0
    local live = resolve_avatars(c)
    for id, track in pairs(c.motion) do
        local actor = live[id] or c.avatars[id]
        if live[id] or valid(actor) then
            if track.hidden ~= track.cut then
                actor:SetActorHiddenInGame(track.cut)
                track.hidden = track.cut
            end
            if not track.cut then
                local down = c.replica and c.replica.impacts and c.replica.impacts[id]
                local goal = down and 82 or 0
                local blend = math.min(1, (t - (track.roll_at or t)) * 18)
                local roll = track.roll or 0
                roll = math.abs(goal - roll) < 0.5 and goal or roll + (goal - roll) * blend
                track.roll, track.roll_at = roll, t
                local latest = track.samples[#track.samples]
                local dancing = track.emote and not down and t-latest.t < 0.5
                local clip = render_actor(actor, track, t, c.mesh_lift or 0, c.mesh_yaw or 0, true, roll, dancing)
                if clip and c.listener and not c.inCut then
                    local d = dist(latest, c.listener)
                    if d < nearest then nearest, audible = d, track.emote end
                end
                if track.running then track.last_run = t end
                local state = not down and t - (track.last_run or -1) < 0.12 and "run" or "idle"
                if clip then state = clip end
                if c.animation[id] ~= state then
                    local mesh = actor.SkeletalMeshComponent
                    if clip then
                        local ok, err = pcall(sys.play_dance, mesh, clip)
                        if not ok then
                            clog(c, "WARN", "coop.emotes", tostring(err))
                            mesh:Stop()
                        end
                        c.animation[id] = state
                    elseif c.clips and valid(c.clips[state]) then
                        mesh:PlayAnimation(c.clips[state], true)
                        c.animation[id] = state
                    elseif periods[c.animation[id]] then
                        mesh:Stop()
                        c.animation[id] = nil
                    end
                end
            end
        end
    end
    if c.emotes then c.emotes.hear(audible, nearest) end
    local track = c.motion["0"]
    if track and not c.inCut and valid(c.neighbor) then
        render_actor(c.neighbor, track, t, 0, 0, false)
    end
end

-- Keep the shipped local AI's scripted states on host. Suppress divergent guest AI
-- movement and sync ENeighborState from host (verified ASosed::GetState/SetState UFunctions).
local function neighbor(c, s, n, frame)
    if not valid(n) or frame.cut then return end
    local ok_ai, ai = call_ufn(c, n, "GetController")
    if not ok_ai then ai = nil end
    if s.guest then
        if c.motion["0"] or s.neighbor then
            if valid(ai) then call_ufn(c, ai, "StopMovement") end
        end
        if type(s.neighbor_state) == "number" then
            local target_state = to_enum_int(s.neighbor_state, ENeighborState.NS_IDLE, ENeighborState.NS_TUTORIAL)
            if target_state ~= nil then
                local ok_cur, cur_state = call_ufn(c, n, "GetState")
                local cur_int = ok_cur and to_enum_int(cur_state, ENeighborState.NS_IDLE, ENeighborState.NS_TUTORIAL)
                if cur_int ~= target_state then
                    call_ufn(c, n, "SetState", target_state)
                end
            end
        end
        if not c.motion["0"] and s.neighbor then
            pcall(move, n, s.neighbor, false)
        end
        return
    end
    local np = safe_pose(n)
    if np then frame.neighbor = np end
    local ok_st, nst = call_ufn(c, n, "GetState")
    if ok_st then
        local st_int = to_enum_int(nst, ENeighborState.NS_IDLE, ENeighborState.NS_TUTORIAL)
        if st_int ~= nil then frame.neighbor_state = st_int end
    end
    local ok_frz, frozen = call_ufn(c, n, "IsFreeze")
    if not valid(ai) or c.t % 6 ~= 0 or (ok_frz and frozen) or not frame.neighbor then return end
    local closest = math.min(1350, dist(frame.p, frame.neighbor))
    local target
    for id, actor in pairs(c.avatars) do
        local track = c.motion[id]
        if valid(actor) and track and track.draw and not track.cut then
            local p = track.draw
            local d = dist(frame.neighbor, p)
            local ok_los, has_los = call_ufn(c, ai, "LineOfSightTo", actor, {X = 0, Y = 0, Z = 0}, false)
            if d < closest and ok_los and has_los then
                target, closest = actor, d
            end
        end
    end
    if target and (not c.chasing or c.chase_address ~= target:GetAddress() or c.t >= c.next_chase) then
        local ok_mv, result = call_ufn(c, ai, "MoveToActor", target, 75, true, true, false, ai.DefaultNavigationFilterClass, true)
        if ok_mv then
            if not c.chasing then clog(c, "INFO", "coop.neighbor", "Guest path request result=" .. tostring(result)) end
            c.chasing = true
            c.chase_address, c.next_chase = target:GetAddress(), c.t + 12
        end
    elseif not target and c.chasing then
        call_ufn(c, ai, "StopMovement")
        clog(c, "INFO", "coop.neighbor", "Stopped guest chase redirect.")
        c.chasing = false
    end
end

local THROWABLE_PROPS = {
    BP_Box_C = true, BP_BoxWood_C = true, BP_Bucket_C = true, BP_Chair_C = true, BP_Ball_C = true,
    BP_BabyBall_C = true, BP_Book_C = true, BP_Can_cr_C = true, BP_Trashcan_C = true, BP_Vase_C = true,
}

local PICKABLE_KINDS = {
    item = true,
    goods = true,
    key = true,
    chair = true,
    umbrella = true,
}

local CONTROL_KINDS = {
    door = true,
    lock = true,
    locker = true,
    cupboard = true,
    tumbler = true,
    trap = true,
    camera = true,
    water = true,
    train = true,
    cart = true,
    vent = true,
    moving = true,
    nail = true,
}

local READONLY_KINDS = {
    window = true,
    camera = true,
    openable = true,
}

local function classify(cl)
    if type(cl) ~= "string" then return nil end
    if cl:match("^BP_Goods_%d+_C$") then return "goods" end
    if cl == "BP_Ventilation_door_C" or cl:lower():find("ventilation", 1, true) then return "vent" end
    if cl:match("^BP_Locker") then return "locker" end
    if cl:match("^BP_Chair") then return "chair" end
    if cl:match("^BP_Umbrella") then return "umbrella" end
    if cl:match("^BP_Key") or cl:match("^BP_Card") or cl:match("^BP_lockpick")
        or cl:match("^BP_Lockpick") or cl:match("^BP_Wrench") then
        return "key"
    end
    if cl:match("^BP_Crowbar") or cl:match("^BP_Hammer") or cl:match("^BP_Magnet")
        or THROWABLE_PROPS[cl] or cl:match("^BP_Flashlight")
        or cl:match("^BP_Shovel") or cl:match("^BP_Tomato") or cl:match("^BP_Glue") then
        return "item"
    end
    if cl:match("^BP_Bars_Door") or cl:match("^BP_Moving_door")
        or cl:match("^BP_PlatformDoor") or cl:match("^BP_ElectrticDoor")
        or cl:match("^BP_SmallRedDoor") or cl:match("^BP_Gate")
        or cl:match("^BP_WallGate") then
        return "moving"
    end
    if cl:match("^BP_Stand") or cl:match("^BP_Nightstand") or cl:match("^BP_bathroom_cabinet")
        or cl:match("^BP_kitchen_cabinet") or cl:match("^BP_Hatch")
        or cl:match("^BP_Wardrobe") then
        return "openable"
    end
    return nil
end

-- Priority-ordered scan list (Tier 0 controls first, Tier 1 openables/tools, Tier 2 FlatActor/goods).
local INDEX_SPEC = {
    { class = "Door", kind = "door", tier = 0 },
    { class = "Lock", kind = "lock", tier = 0 },
    { class = "BP_Terminal_C", kind = "lock", tier = 0 },
    { class = "BP_Locker_C", kind = "locker", tier = 0 },
    { class = "Tumbler", kind = "tumbler", tier = 0 },
    { class = "Trap", kind = "trap", tier = 0 },
    { class = "VideoCamera", kind = "camera", tier = 0 },
    { class = "Water", kind = "water", tier = 0 },
    { class = "Train", kind = "train", tier = 0 },
    { class = "BP_CartSpline_C", kind = "cart", tier = 0 },
    { class = "BP_Ventilation_door_C", kind = "vent", tier = 1 },
    { class = "Cupboard", kind = "cupboard", tier = 1 },
    { class = "Window", kind = "window", tier = 1 },
    { class = "Board", kind = "board", tier = 1 },
    { class = "Nail", kind = "nail", tier = 1 },
    { class = "Chair", kind = "chair", tier = 1 },
    { class = "BP_Chair_C", kind = "chair", tier = 1 },
    { class = "Umbrella", kind = "umbrella", tier = 1 },
    { class = "FlatActor", kind = nil, tier = 2 },
}

local function prune_refs(c)
    if not c.prune_needed then return end
    c.prune_needed = false
    local new_order, new_controls = {}, {}
    for i = 1, #c.ref_order do
        local id = c.ref_order[i]
        if c.refs[id] then
            new_order[#new_order + 1] = id
        else
            c.ref_known[id] = nil
        end
    end
    for i = 1, #c.ref_controls do
        local id = c.ref_controls[i]
        if c.refs[id] then
            new_controls[#new_controls + 1] = id
        end
    end
    c.ref_order, c.ref_controls = new_order, new_controls
    if #c.ref_order == 0 or c.ref_cursor > #c.ref_order then c.ref_cursor = 1 end
    if #c.ref_controls == 0 or c.control_cursor > #c.ref_controls then c.control_cursor = 1 end
end

local function index_refs(c)
    local spec = INDEX_SPEC[c.index_class]
    if not spec then c.index_class = nil; return end
    if not c.index_actors then
        local ok, found = pcall(sys.find_all, spec.class)
        c.index_actors = (ok and type(found) == "table") and found or {}
        c.index_offset = 1
    end
    local actors = c.index_actors
    local last = math.min(c.index_offset + 63, #actors)
    for i = c.index_offset, last do
        local o = actors[i]
        pcall(function()
            if not valid(o) then return end
            local address = o:GetAddress()
            local existing_id = c.ref_addresses[address]
            local known = existing_id and c.refs[existing_id] and valid(c.refs[existing_id].actor)
            if known then return end
            local cl_ok, cl_name = pcall(function() return o:GetClass():GetFName():ToString() end)
            local cl = cl_ok and cl_name or ""
            local k = spec.kind
            if k == "cupboard" and cl:lower():find("locker", 1, true) then
                k = "locker"
            elseif not k then
                k = classify(cl)
            end
            if not k then return end
            local world = o:GetWorld()
            if not valid(world) or world:GetAddress() ~= c.world_address then return end
            local id = canonical_actor_id(o:GetFullName(), c.map)
            if not id then return end
            local prev = c.refs[id]
            if prev then c.ref_addresses[prev.address] = nil end
            if not c.ref_known[id] then
                c.ref_known[id] = true
                c.ref_order[#c.ref_order + 1] = id
                if CONTROL_KINDS[k] then c.ref_controls[#c.ref_controls + 1] = id end
            end
            c.refs[id] = {
                actor = o,
                k = k,
                cl = cl,
                v = 0,
                applied_rev = nil,
                address = address,
                init_p = safe_pose(o),
            }
            c.ref_addresses[address] = id
        end)
    end
    c.index_offset = last + 1
    if last >= #actors then
        c.index_actors = nil
        c.index_class = c.index_class < #INDEX_SPEC and (c.index_class + 1) or nil
    end
end

local function safe_find_first(class_name)
    local ok, actor = pcall(sys.find_first, class_name)
    if ok and valid(actor) then return actor end
    return nil
end

local function index_actors(c)
    c.neighbor = safe_find_first("BP_Sosed_C")
    if c.map == "Act2_Main" then
        c.act = safe_find_first("BP_Act2_C")
    elseif c.map == "Act1_Main" then
        c.act = safe_find_first("BP_Act1_C")
    elseif c.map == "Act3_Intro" then
        c.act = safe_find_first("BP_Act3_IntroScriptController_C")
    elseif c.map == "Apartments" then
        c.act = safe_find_first("BP_ApartmentsScriptController_C")
    else
        c.act = safe_find_first("BP_Act1_C") or safe_find_first("BP_Act2_C")
    end
    if c.map == "Fear_Supermarket" then
        c.cash = safe_find_first("BP_HumanCashBox_C")
        if not valid(c.cash) then
            clog_throttled(c, "missing_cash", "WARN", "coop.index", "BP_HumanCashBox_C not found in Fear_Supermarket")
        end
    end
    if not valid(c.neighbor) then
        clog_throttled(c, "missing_neighbor", "WARN", "coop.index", "BP_Sosed_C not found in map=" .. tostring(c.map))
    end
end

local function inventory(c, human)
    local ok_inv, inv = call_ufn(c, human, "GetInventory")
    if not ok_inv or not valid(inv) then return nil, {} end
    local held = {}
    local ok_slots, slots = call_ufn(c, inv, "GetActorsInSlots")
    if ok_slots and type(slots) == "table" then
        for _, slot in pairs(slots) do
            pcall(function()
                local item = type(slot) == "table" and type(slot.get) == "function" and slot:get() or slot
                if valid(item) then held[item:GetAddress()] = true end
            end)
        end
    end
    return inv, held
end

local function speed(o)
    local ok, v = pcall(function() return o:GetVelocity() end)
    if not ok or not v then return 0 end
    return math.sqrt(v.X * v.X + v.Y * v.Y + v.Z * v.Z)
end

local function release_item(c, inv, o)
    if not valid(inv) or not valid(o) then return end
    local ok_rm, removed = call_ufn(c, inv, "RemoveObject", o)
    if not ok_rm or not removed then return end
    local ok_fc, flat = read_prop(o, "FlatComponent")
    if ok_fc and valid(flat) then call_ufn(c, flat, "SetMode", FLAT_FREE) end
    call_ufn(c, o, "SetActorHiddenInGame", false)
    call_ufn(c, o, "SetActorEnableCollision", true)
end

local function end_knockdown(c)
    local k = c.knockdown
    if not k then return end
    c.knockdown = nil
    if k.locked and valid(k.controller) then pcall(function() k.controller:SetIgnoreMoveInput(false) end) end
    if k.roll and valid(k.camera) then
        pcall(function()
            local r = k.camera.RelativeRotation
            if math.abs(yaw_delta(r.Roll, k.roll)) < 1 then
                k.camera:K2_SetRelativeRotation({Pitch = r.Pitch, Yaw = r.Yaw, Roll = k.original}, false, {}, true)
            end
        end)
    end
end

local function tick_knockdown(c, h, t)
    local k = c.knockdown
    if not k then return end
    local ok_cut, in_cut = call_ufn(c, h, "IsPlayCutScene")
    if t >= k.until_time or not valid(h) or (ok_cut and in_cut) or not c.matching_map then
        end_knockdown(c)
        return
    end
    if valid(k.camera) then
        pcall(function()
            local r = k.camera.RelativeRotation
            if not k.roll or math.abs(yaw_delta(r.Roll, k.roll)) < 1 then
                local amount = math.min(1, (t - k.start) * 7, (k.until_time - t) * 5)
                k.roll = k.original + k.direction * 48 * amount
                k.camera:K2_SetRelativeRotation({Pitch = r.Pitch, Yaw = r.Yaw, Roll = k.roll}, false, {}, true)
            end
        end)
    end
end

local function apply_impact(c, s, h, t)
    local hit = s.impacts and s.impacts[s.me]
    if not hit or hit.n <= (c.last_impact or 0) then return end
    c.last_impact = hit.n
    local ok_act, is_active = call_ufn(c, h, "IsActive")
    if c.inCut or (ok_act and not is_active) then return end
    end_knockdown(c)
    local ok_pc, pc = call_ufn(c, h, "GetController")
    if not ok_pc or not valid(pc) then return end
    local ok_loc, is_local = call_ufn(c, pc, "IsLocalPlayerController")
    if not ok_loc or not is_local then return end
    local _, camera = read_prop(h, "Camera")
    local yaw = h:K2_GetActorRotation().Yaw
    local side = math.sin(math.rad(yaw)) * hit.x - math.cos(math.rad(yaw)) * hit.y
    local orig_roll = 0
    if valid(camera) then
        local ok_r, rel = read_prop(camera, "RelativeRotation")
        if ok_r and rel and type(rel.Roll) == "number" then orig_roll = rel.Roll end
    end
    local k = {
        controller = pc,
        camera = camera,
        start = t,
        until_time = t + KNOCKDOWN_TIME,
        direction = side < 0 and -1 or 1,
        original = orig_roll,
    }
    c.knockdown = k
    local ok_ign, ignored = call_ufn(c, pc, "IsMoveInputIgnored")
    if not ok_ign or not ignored then
        call_ufn(c, pc, "SetIgnoreMoveInput", true)
        k.locked = true
    end
    call_ufn(c, h, "LaunchCharacter", {X = hit.x * 240, Y = hit.y * 240, Z = 95}, true, true)
    sync_log(c, "INFO", {event = "throw_hit_applied", rev = hit.n, obj_id = hit.drop, outcome = "knockdown"})
end

local function extract_key_code(ref, o)
    local ok_code, raw = read_prop(o, "Code")
    if ok_code then
        local code = to_fstring(raw)
        if code and #code > 0 then return code end
    end
    local ok_codes, codes = read_prop(o, "m_Codes")
    if ok_codes and type(codes) == "table" then
        for _, entry in pairs(codes) do
            local code = to_fstring(entry)
            if code and #code > 0 then return code end
        end
    end
    local cl = (ref.cl or ""):lower()
    for _, color in ipairs({"red", "blue", "green", "yellow", "universal", "card", "wrench", "lockpick"}) do
        if cl:find(color, 1, true) then
            return color:sub(1, 1):upper() .. color:sub(2)
        end
    end
    return nil
end

local function sample_actor(c, ref, held, obj)
    local o, k = ref.actor, ref.k
    local stationary = (k == "door" or k == "lock" or k == "locker" or k == "cupboard"
        or k == "tumbler" or k == "trap" or k == "camera" or k == "water"
        or k == "window" or k == "moving" or k == "openable")
    local p = (stationary and obj and obj.p) or pose(o)
    local state = 0
    local out = {k = k, p = p, s = 0, v = ref.v}

    if k == "door" then
        local ok, st = call_ufn(c, o, "GetDoorState")
        state = (ok and to_enum_int(st, EDoorState.DS_OPEN, EDoorState.DS_OPENING)) or EDoorState.DS_CLOSE
        local ok_blk, blk = call_ufn(c, o, "IsBlock")
        local ok_chr, chr_blk = call_ufn(c, o, "IsBlockChair")
        if ok_blk or ok_chr then out.blocked = (ok_blk and blk == true) or (ok_chr and chr_blk == true) end
        local ok_lck, lck = call_ufn(c, o, "IsLock")
        if ok_lck then out.locked = (lck == true) end
    elseif k == "locker" or k == "cupboard" then
        local ok, st = call_ufn(c, o, "GetDoorState")
        state = (ok and to_enum_int(st, EDoorState.DS_OPEN, EDoorState.DS_OPENING)) or EDoorState.DS_CLOSE
    elseif k == "lock" then
        local ok, open = call_ufn(c, o, "IsOpen")
        state = (ok and open == true) and 1 or 0
        out.code = extract_key_code(ref, o)
    elseif k == "tumbler" then
        local ok, st = call_ufn(c, o, "GetTumblerState")
        state = (ok and to_enum_int(st, ETumblerState.TUMBLER_ON, ETumblerState.TUMBLER_OFF)) or ETumblerState.TUMBLER_OFF
    elseif k == "trap" then
        local ok, st = call_ufn(c, o, "GetTrapState")
        state = (ok and to_enum_int(st, ETrapState.TS_OPEN, ETrapState.TS_CLOSING_GRAB)) or ETrapState.TS_OPEN
    elseif k == "camera" then
        local ok, broken = call_ufn(c, o, "IsBroken")
        state = (ok and broken == true) and 1 or 0
    elseif k == "water" then
        local ok, frozen = call_ufn(c, o, "IsFreezeWater")
        state = (ok and frozen == true) and 1 or 0
    elseif k == "train" then
        local ok_ts, ts = call_ufn(c, o, "GetTrainState")
        state = (ok_ts and to_enum_int(ts, ETrainState.TRAIN_OPENDOOR, ETrainState.TRAIN_BRAKING)) or ETrainState.TRAIN_OPENDOOR
        local ok_mv, mv = call_ufn(c, o, "GetMoveState")
        if ok_mv then
            out.move = to_enum_int(mv, ETrainMove.TM_STOP, ETrainMove.TM_BACK) or ETrainMove.TM_STOP
        end
    elseif k == "umbrella" then
        state = held[ref.address] and 1 or 0
    elseif k == "nail" then
        local ok_bd, bd = read_prop(o, "Board")
        if ok_bd and valid(bd) then
            state = 0
        else
            state = (ref.init_p and dist(p, ref.init_p) > 2) and 1 or 0
        end
    elseif k == "vent" then
        local ok_m, mode_val = read_prop(o, "Mode")
        if not ok_m or mode_val == nil then
            local ok_fc, fc = read_prop(o, "FlatComponent")
            if ok_fc and valid(fc) then ok_m, mode_val = read_prop(fc, "Mode") end
        end
        local m_int = ok_m and to_enum_int(mode_val, EFlatMode.FM_Free, EFlatMode.FM_Hold)
        if m_int ~= nil then
            state = m_int
        elseif ref.init_p and dist(p, ref.init_p) > 2 then
            state = EFlatMode.FM_Free
        else
            state = EFlatMode.FM_Fixed
        end
    elseif k == "window" then
        -- Read-only properties on AWindow ONLY (ZERO C++-only function calls!).
        local ok1, c1 = read_prop(o, "bCrashed1")
        local ok2, c2 = read_prop(o, "bCrashed2")
        local ok3, c3 = read_prop(o, "bCrashed3")
        local ok_b, bd = read_prop(o, "m_bBoarded")
        state = ((ok1 and c1 == true) and 1 or 0) + ((ok2 and c2 == true) and 2 or 0) + ((ok3 and c3 == true) and 4 or 0)
        if ok_b then out.boarded = (bd == true) end
    elseif k == "board" then
        -- Read-only properties on ABoard ONLY (ZERO C++-only FreeBoard calls!).
        local ok_d, d1 = read_prop(o, "m_pDoor")
        local ok_d2, d2 = read_prop(o, "Door")
        local attached = (ok_d and valid(d1)) or (ok_d2 and valid(d2))
        state = attached and 0 or 1
    elseif k == "moving" then
        local ok_mc, mc = read_prop(o, "MovingComponent")
        if ok_mc and valid(mc) then
            local ok_ms, ms = call_ufn(c, mc, "GetMovingState")
            state = (ok_ms and to_enum_int(ms, EMovingState.MS_OPEN, EMovingState.MS_CLOSING)) or EMovingState.MS_CLOSE
        else
            state = EMovingState.MS_CLOSE
        end
    elseif k == "openable" then
        -- Read-only properties on AStand ONLY (ZERO C++-only Open/Close calls!).
        local ok_st, st = read_prop(o, "state")
        state = (ok_st and to_enum_int(st, 0, 3)) or 0
    elseif k == "cart" then
        local ok_cp, cp = read_prop(o, "CurPos")
        if ok_cp and type(cp) == "number" then p.a = cp end
        state = (obj and obj.s) or 0
    else
        -- item / goods / key / chair
        state = held[ref.address] and 1 or 0
        if k == "key" then
            out.code = extract_key_code(ref, o)
        elseif k == "chair" then
            local ok_bd, bd = read_prop(o, "m_pBlockDoor")
            if ok_bd then out.blocked = valid(bd) end
        end
    end

    out.s = state
    return out
end

local function readback_matches(ref, obj, after, me)
    local k = ref.k
    if READONLY_KINDS[k] or k == "board" or k == "nail" then
        return true
    end
    if k == "door" or k == "cupboard" or k == "locker" then
        if after.s ~= obj.s then return false end
        if k == "door" and obj.blocked ~= nil and after.blocked ~= nil and after.blocked ~= obj.blocked then
            return false
        end
        return true
    elseif k == "lock" or k == "tumbler" or k == "trap" or k == "water" or k == "moving" then
        return after.s == obj.s
    elseif k == "train" then
        return after.s == obj.s and (obj.move == nil or after.move == obj.move)
    elseif k == "cart" then
        return math.abs((after.p.a or 0) - (obj.p.a or 0)) <= 0.05
    elseif k == "vent" then
        local mode_ok = (after.s == obj.s)
        local pos_ok = (not obj.p) or dist(after.p, obj.p) <= 4
        return mode_ok and pos_ok
    else
        -- Pickable item/goods/key/chair
        local owner = obj.owner or ""
        if owner ~= "" and owner ~= me then
            return ref.hidden == true
        end
        if owner == "" then
            local ok_h, is_hidden = read_prop(ref.actor, "bHidden")
            return (not obj.p or dist(after.p, obj.p) <= 4) and not (ok_h and is_hidden == true)
        end
        return true
    end
end

local function apply_state(c, id, ref, obj, localState, inv, human, me)
    local o, k = ref.actor, ref.k
    if k == "door" then
        if localState.s ~= obj.s then
            local ok = call_ufn(c, o, "SetForceDoorState", obj.s, human)
            if not ok then
                call_ufn(c, o, "SetDoorState", obj.s, human, 1.0)
            end
        end
        if obj.blocked ~= nil and localState.blocked ~= obj.blocked then
            call_ufn(c, o, "SetBlock", obj.blocked == true)
        end
    elseif k == "cupboard" or k == "locker" then
        if localState.s ~= obj.s then
            call_ufn(c, o, "SetDoorState", obj.s)
        end
    elseif k == "lock" then
        if localState.s ~= obj.s then
            -- Verified ALock::OnChange(bool) UFunction; NEVER calls C++-only ALock::Open().
            call_ufn(c, o, "OnChange", obj.s == 1)
        end
    elseif k == "tumbler" then
        if localState.s ~= obj.s then
            -- Verified ATumbler::SetTumblerState(ETumblerState); NEVER calls NeighborChangeTumblerState.
            call_ufn(c, o, "SetTumblerState", obj.s)
        end
    elseif k == "trap" then
        if localState.s ~= obj.s then
            call_ufn(c, o, "SetTrapState", obj.s)
        end
    elseif k == "water" then
        if localState.s ~= obj.s then
            call_ufn(c, o, "FreezeWater", obj.s == 1)
        end
    elseif k == "train" then
        if localState.s ~= obj.s then
            call_ufn(c, o, "SetTrainState", obj.s, human)
        end
        if obj.move ~= nil and localState.move ~= obj.move then
            call_ufn(c, o, "SetMoveState", obj.move, human)
        end
    elseif k == "nail" then
        if obj.s == 1 and localState.s == 0 then
            call_ufn(c, o, "Eject")
        end
    elseif k == "moving" then
        if localState.s ~= obj.s then
            local ok_mc, mc = read_prop(o, "MovingComponent")
            if ok_mc and valid(mc) then
                call_ufn(c, mc, "SetMovingState", obj.s)
            end
        end
    elseif k == "vent" then
        if localState.s ~= obj.s then
            local ok_fc, fc = read_prop(o, "FlatComponent")
            if ok_fc and valid(fc) then
                call_ufn(c, fc, "SetMode", obj.s)
            end
        end
        if obj.p and (dist(localState.p, obj.p) > 2 or math.abs(yaw_delta(localState.p.a, obj.p.a)) > 2) then
            move(o, obj.p)
        end
    elseif k == "cart" then
        if obj.p and obj.p.a ~= nil then
            write_prop(o, "CurPos", obj.p.a)
        end
    elseif k == "board" then
        if obj.s == 1 and obj.p and (dist(localState.p, obj.p) > 2 or math.abs(yaw_delta(localState.p.a, obj.p.a)) > 2) then
            move(o, obj.p)
        end
    elseif READONLY_KINDS[k] then
        -- Read-only / C++-only classes: observe without calling non-UFunction C++ methods.
        return
    else
        local owner = obj.owner or ""
        local hidden = owner ~= "" and owner ~= me
        if localState.s == 1 and owner ~= me and valid(inv) then
            sync_log_throttled(c, "inventory_" .. id, "MISMATCH", {
                rev = obj.v,
                obj_id = id,
                before = localState.s,
                after = 0,
                outcome = "ownership_conflict_remove",
            })
            if owner == "" then
                release_item(c, inv, o)
            else
                call_ufn(c, inv, "RemoveObject", o)
            end
        end
        if (hidden or ref.hidden) and ref.hidden ~= hidden then
            call_ufn(c, o, "SetActorHiddenInGame", hidden)
            call_ufn(c, o, "SetActorEnableCollision", not hidden)
            ref.hidden = hidden
        end
        if owner == "" and obj.p then
            local d = dist(localState.p, obj.p)
            local da = math.abs(yaw_delta(localState.p.a, obj.p.a))
            if d > 2 or da > 2 then
                move(o, obj.p)
            end
            local ok_h, is_hidden = read_prop(o, "bHidden")
            if ok_h and is_hidden then
                call_ufn(c, o, "SetActorHiddenInGame", false)
            end
        end
    end
end

-- Reconcile remote authoritative state with readback verification + bounded retry/backoff.
local TRACE_READBACK_KINDS = {
    door=true, lock=true, locker=true, cupboard=true, vent=true, tumbler=true,
    trap=true, water=true, moving=true, train=true, cart=true,
}

local function readback_values(kind, state)
    if not state then return nil end
    if kind == "cart" then return {cart_pos = state.p.a} end
    local values = {s = state.s}
    if kind == "door" then values.blocked = state.blocked end
    if kind == "train" then values.move = state.move end
    return values
end

local function reconcile(c, id, ref, obj, localState, held, inv, human, me, t)
    if ref.retry_rev == obj.v and ref.retry_at and t < ref.retry_at then
        return false
    end
    local ok_apply, apply_err = pcall(apply_state, c, id, ref, obj, localState, inv, human, me)
    if not ok_apply then
        sync_log_throttled(c, "apply_err_" .. id, "WARN", {
            rev = obj.v,
            obj_id = id,
            before = localState.s,
            after = obj.s,
            outcome = "apply_error",
            detail = tostring(apply_err),
        })
    end
    local ok_rb, after = pcall(sample_actor, c, ref, held, obj)
    local traced = TRACE_READBACK_KINDS[ref.k]
    local observed = ok_rb and after or nil
    if ok_apply and ok_rb and after and readback_matches(ref, obj, after, me) then
        ref.applied_rev = obj.v
        ref.v = obj.v
        ref.retry_count = 0
        ref.retry_at = nil
        ref.retry_rev = nil
        if traced and (obj.v > 1 or localState.s ~= obj.s) then
            local actual = readback_values(ref.k, after)
            local last = ref.trace_readback
            if not last or last.s ~= actual.s or last.blocked ~= actual.blocked or last.move ~= actual.move
                or (actual.cart_pos and t >= (ref.trace_cart_at or 0) and last.cart_pos ~= actual.cart_pos) then
                ref.trace_readback, ref.trace_cart_at = actual, t + 0.75
                sync_log(c, "INFO", {event = "actor_readback", kind = ref.k, rev = obj.v, obj_id = id,
                    before = readback_values(ref.k, localState), after = actual,
                    expected = readback_values(ref.k, obj), outcome = "applied"})
            end
        elseif localState.s ~= obj.s then
            sync_log(c, "INFO", {
                rev = obj.v,
                obj_id = id,
                before = localState.s,
                after = after.s,
                outcome = "applied",
            })
        end
        return true
    end
    -- Readback did NOT verify: do NOT advance ref.applied_rev! Apply bounded exponential backoff.
    local retries = (ref.retry_rev == obj.v and (ref.retry_count or 0) or 0) + 1
    ref.retry_rev = obj.v
    ref.retry_count = retries
    local after_s = (ok_rb and after) and after.s or "err"
    local expected = traced and readback_values(ref.k, obj) or nil
    local actual = traced and readback_values(ref.k, observed) or after_s
    if traced then ref.trace_readback = nil end
    if retries >= READBACK_MAX_RETRIES then
        ref.retry_at = t + READBACK_COOLDOWN
        sync_log_throttled(c, "rb_exhaust_" .. id, "WARN", {
            event = traced and "actor_readback" or nil,
            kind = ref.k,
            expected = expected,
            rev = obj.v,
            obj_id = id,
            before = localState.s,
            after = actual,
            outcome = "readback_exhausted",
            detail = "expected=" .. tostring(obj.s) .. " retries=" .. tostring(retries),
        })
    else
        ref.retry_at = t + READBACK_BASE_BACKOFF * (2 ^ (retries - 1))
        sync_log_throttled(c, "rb_retry_" .. id, "WARN", {
            event = traced and "actor_readback" or nil,
            kind = ref.k,
            expected = expected,
            rev = obj.v,
            obj_id = id,
            before = localState.s,
            after = actual,
            outcome = "readback_mismatch",
            detail = "expected=" .. tostring(obj.s) .. " retry=" .. tostring(retries),
        })
    end
    return false
end

local function enqueue_intent(c, obj_id, kind, intent_name, args, expected_rev, before_val, after_val, t)
    local dedup = tostring(obj_id) .. "|" .. tostring(intent_name) .. "|" .. mini_json(args or {})
    local existing_id = c.intent_dedup[dedup]
    if existing_id and c.inflight_intents[existing_id] then
        return existing_id
    end
    c.next_req_id = (c.next_req_id or 0) + 1
    local req_id = c.next_req_id
    local item = {
        req_id = req_id,
        obj_id = obj_id or "",
        kind = kind or "",
        intent = intent_name,
        args = args or {},
        epoch = c.epoch or (c.replica and c.replica.epoch) or 0,
        expected_rev = expected_rev or 0,
    }
    c.pending_intents[#c.pending_intents + 1] = item
    c.inflight_intents[req_id] = {
        item = item,
        dedup = dedup,
        sent_at = t,
        before = before_val,
        after = after_val,
    }
    c.intent_dedup[dedup] = req_id
    c.world_dirty = true
    sync_log(c, "INFO", {
        rev = expected_rev or 0,
        req_id = req_id,
        obj_id = obj_id or "",
        before = before_val,
        after = after_val,
        outcome = "intent_queued",
        detail = intent_name,
    })
    return req_id
end

local function has_inflight_for(c, obj_id)
    for _, rec in pairs(c.inflight_intents) do
        if rec.item.obj_id == obj_id then return true end
    end
    return false
end

local function remove_pending_intent(c, req_id)
    for i = #c.pending_intents, 1, -1 do
        if c.pending_intents[i].req_id == req_id then
            table.remove(c.pending_intents, i)
        end
    end
end

local function eject_from_locker(c, hide_obj, human)
    if not valid(hide_obj) then return end
    local ok = call_ufn(c, hide_obj, "GetOut", true)
    if not ok and valid(human) then
        call_ufn(c, hide_obj, "OnCharacterOut", human)
    end
end

local function process_acks(c, s, held, inv, human, t)
    if type(s.acks) ~= "table" then return end
    for i = 1, #s.acks do
        local ack = s.acks[i]
        if type(ack) == "table" and type(ack.req_id) == "number" and not c.processed_acks[ack.req_id] then
            c.processed_acks[ack.req_id] = true
            c.applied_acks = (c.applied_acks or 0) + 1
            local inflight = c.inflight_intents[ack.req_id]
            if inflight then
                c.inflight_intents[ack.req_id] = nil
                if c.intent_dedup[inflight.dedup] == ack.req_id then
                    c.intent_dedup[inflight.dedup] = nil
                end
            end
            remove_pending_intent(c, ack.req_id)
            local obj_id = ack.obj_id or (inflight and inflight.item.obj_id) or ""
            local ref = c.refs[obj_id]
            if ack.ok == true then
                sync_log(c, "INFO", {
                    rev = ack.rev or 0,
                    req_id = ack.req_id,
                    obj_id = obj_id,
                    before = inflight and inflight.before or nil,
                    after = ack.state,
                    outcome = "ack_ok",
                    applied_acks = c.applied_acks,
                })
                if ref then
                    ref.retry_count = 0
                    ref.retry_at = nil
                end
            else
                local code = tostring(ack.code or "rejected")
                sync_log(c, "MISMATCH", {
                    rev = ack.rev or 0,
                    req_id = ack.req_id,
                    obj_id = obj_id,
                    before = inflight and inflight.after or nil,
                    after = ack.state,
                    outcome = "nack_revert",
                    detail = code,
                    applied_acks = c.applied_acks,
                })
                if code == "locker_occupied" then
                    local ok_h, hide_obj = call_ufn(c, human, "GetHideObject")
                    if ok_h and valid(hide_obj) then
                        eject_from_locker(c, hide_obj, human)
                    end
                    c.active_locker = nil
                end
                if ref and valid(ref.actor) then
                    local obj = s.objects[obj_id] or (type(ack.state) == "table" and ack.state)
                    if obj then
                        ref.applied_rev = nil
                        ref.retry_count = 0
                        ref.retry_at = nil
                        local ok_s, localState = pcall(sample_actor, c, ref, held, obj)
                        if ok_s and localState then
                            reconcile(c, obj_id, ref, obj, localState, held, inv, human, s.me, t)
                        end
                    end
                end
            end
        end
    end
end

local function process_tombstones(c, s, inv)
    if type(s.removed) ~= "table" then return end
    for id, rev in pairs(s.removed) do
        if type(rev) == "number" and rev > (c.tombstoned[id] or 0) then
            c.tombstoned[id] = rev
            local ref = c.refs[id]
            if ref then
                local o = ref.actor
                if valid(o) then
                    if valid(inv) then call_ufn(c, inv, "RemoveObject", o) end
                    call_ufn(c, o, "SetActorHiddenInGame", true)
                    call_ufn(c, o, "SetActorEnableCollision", false)
                end
                c.ref_addresses[ref.address] = nil
                c.refs[id] = nil
                c.observations[id] = nil
                c.prune_needed = true
                sync_log(c, "INFO", {
                    rev = rev,
                    obj_id = id,
                    outcome = "tombstoned",
                })
            end
        end
    end
end

local function process_keyring(c, s)
    local set = {}
    if type(s.keyring) == "table" then
        for i = 1, #s.keyring do
            local code = s.keyring[i]
            if type(code) == "string" and #code > 0 then
                set[code] = true
                if not c.keyring_set[code] then
                    sync_log(c, "INFO", {
                        after = code,
                        outcome = "keyring_unlocked",
                    })
                end
            end
        end
    end
    c.keyring_set = set
end

local function process_lockers(c, s, human, t)
    local ok_h, hide_obj = call_ufn(c, human, "GetHideObject")
    local current_id = nil
    if ok_h and valid(hide_obj) then
        local ok_a, addr = pcall(function() return hide_obj:GetAddress() end)
        if ok_a and addr then
            current_id = c.ref_addresses[addr]
        end
    end
    -- Check if another player owns the locker we are currently inside.
    if current_id and type(s.lockers) == "table" then
        local occ = s.lockers[current_id]
        if occ and occ ~= "" and occ ~= s.me then
            eject_from_locker(c, hide_obj, human)
            sync_log(c, "MISMATCH", {
                obj_id = current_id,
                outcome = "locker_evicted",
                detail = "occupied_by_peer",
            })
            c.active_locker = nil
            return
        end
    end
    if current_id ~= c.active_locker then
        if c.active_locker then
            local prev_obj = s.objects[c.active_locker]
            enqueue_intent(c, c.active_locker, "locker", "locker_exit", {},
                prev_obj and prev_obj.v or 0, 1, 0, t)
        end
        if current_id then
            local cur_obj = s.objects[current_id]
            enqueue_intent(c, current_id, "locker", "locker_enter", {},
                cur_obj and cur_obj.v or 0, 0, 1, t)
        end
        c.active_locker = current_id
    end
end

local function process_barrier(c, s, f, t)
    local b = s.barrier
    if type(b) ~= "table" or not b.transition_id then return end
    local tid = tostring(b.transition_id)
    local sent = c.barrier_sent[tid]
    if not sent then
        sent = {}
        c.barrier_sent[tid] = sent
    end
    local ready, participants, loaded = #(b.ready or {}), #(b.participants or {}), #(b.loaded or {})
    if b.state ~= sent.state or ready ~= sent.ready_count or participants ~= sent.participant_count
        or loaded ~= sent.loaded_count then
        sent.state, sent.ready_count, sent.participant_count, sent.loaded_count = b.state, ready, participants, loaded
        sync_log(c, "INFO", {event = "barrier_state", obj_id = tid, outcome = b.state,
            after = {boundary = b.boundary_id, target_map = b.target_map, ready = ready,
                participants = participants, loaded = loaded, delayed = #(b.delayed or {})}})
    end
    local base_args = {
        transition_id = b.transition_id,
        boundary_id = b.boundary_id,
        target_map = b.target_map,
    }
    local can_auto_ready = (not b.target_map or b.target_map == "" or c.map == b.target_map) or (f and f.cut == true)
    if not sent.ready and b.state ~= "completed" and can_auto_ready then
        sent.ready = true
        enqueue_intent(c, "", "cutscene", "barrier_ready", {
            transition_id = base_args.transition_id,
            boundary_id = base_args.boundary_id,
            target_map = base_args.target_map,
            phase = "ready",
        }, 0, b.state, "ready", t)
    end
    if not sent.loaded and b.target_map and b.target_map ~= "" and c.map == b.target_map then
        sent.loaded = true
        enqueue_intent(c, "", "cutscene", "barrier_ready", {
            transition_id = base_args.transition_id,
            boundary_id = base_args.boundary_id,
            target_map = base_args.target_map,
            phase = "loaded",
        }, 0, b.state, "loaded", t)
    end
    if not sent.acked and (b.state == "proceeding" or b.state == "completed") then
        sent.acked = true
        enqueue_intent(c, "", "cutscene", "barrier_ready", {
            transition_id = base_args.transition_id,
            boundary_id = base_args.boundary_id,
            target_map = base_args.target_map,
            phase = "acked",
        }, 0, b.state, "acked", t)
    end
end

local function process_recovery(c, s, human, inv, t)
    local recs = s.recoveries
    if type(recs) ~= "table" then return end
    local rec = recs[s.me]
    if type(rec) ~= "table" or type(rec.seq) ~= "number" or rec.acked then return end
    if rec.seq <= (c.last_recovery_seq or 0) then
        if rec.seq == c.last_recovery_seq and t >= (c.next_recovery_ack or 0) then
            enqueue_intent(c, "", "controller", "ack_recovery", {recovery_seq = rec.seq}, 0, rec.reason, "acked", t)
            c.next_recovery_ack = t + 1
        end
        return
    end
    if s.barrier and s.barrier.state == "proceeding" then return end
    if c.retry_recovery == rec.seq and t < c.retry_recovery_at then return end
    local p = rec.spawn
    if type(p) ~= "table" or not p.x or not p.y or not p.z then return end
    local rotation = {Yaw = p.a or 0, Pitch = 0, Roll = 0}
    local attempted, placed = call_ufn(c, human, "K2_TeleportTo", {X = p.x, Y = p.y, Z = p.z}, rotation)
    if not attempted or placed ~= true then
        c.retry_recovery, c.retry_recovery_at = rec.seq, t + 1
        sync_log_throttled(c, "teleport_failed", "WARN", {event = "recovery", rev = rec.seq, outcome = "teleport_failed"})
        return
    end
    c.last_recovery_seq = rec.seq
    if c.emotes then c.emotes.cancel() end
    c.next_recovery_ack, c.placed = t + 1, true
    end_knockdown(c)
    local _, movement = read_prop(human, "CharacterMovement")
    call_ufn(c, movement, "StopMovementImmediately")
    local _, pc = call_ufn(c, human, "GetController")
    if valid(pc) then
        call_ufn(c, pc, "SetControlRotation", rotation)
        call_ufn(c, pc, "ResetIgnoreInputFlags")
    end
    if type(rec.dropped) == "table" and valid(inv) then
        for i = 1, #rec.dropped do
            local ref = c.refs[rec.dropped[i]]
            if ref and valid(ref.actor) then
                release_item(c, inv, ref.actor)
            end
        end
    end
    enqueue_intent(c, "", "controller", "ack_recovery", {recovery_seq = rec.seq}, 0, rec.reason, "acked", t)
    sync_log(c, "INFO", {
        event = "recovery",
        rev = rec.seq,
        outcome = "recovery_applied",
        expected = rec.spawn,
        after = safe_pose(human),
        detail = tostring(rec.reason or "recovery"),
    })
    return true
end

local function process_natural_catch(c, human, hp, t)
    local ok_hs, hstate = call_ufn(c, human, "GetState")
    local is_death = ok_hs and to_enum_int(hstate, 0, 15) == EHumanState.ES_DEATH
    local is_fall = type(hp) == "table" and type(hp.z) == "number" and hp.z < -5000
    if is_death or is_fall then
        if not c.catch_active and t >= (c.next_catch_at or 0) then
            c.catch_active = true
            c.next_catch_at = t + 2.0
            local reason = is_fall and "fall" or "neighbor"
            sync_log(c, "INFO", {event = "natural_catch", outcome = reason,
                after = {human_state = to_enum_int(hstate, 0, 15), z = hp and hp.z}})
            enqueue_intent(c, "", "controller", "request_catch", {reason = reason}, 0, "alive", reason, t)
        end
    else
        c.catch_active = false
    end
end

local function emit_guest_intent(c, s, id, ref, obj, localState, frame, t)
    local k = ref.k
    if k == "door" or k == "cupboard" or k == "locker" then
        if localState.s ~= obj.s then
            enqueue_intent(c, id, k, "set_door_state", {state = localState.s}, obj.v, obj.s, localState.s, t)
            return true
        end
    elseif k == "lock" then
        if localState.s ~= obj.s then
            local code = localState.code
            if (not code or not c.keyring_set[code]) and type(s.keyring) == "table" and #s.keyring > 0 then
                code = code or s.keyring[1]
            end
            enqueue_intent(c, id, k, "set_lock_state", {state = localState.s, code = code}, obj.v, obj.s, localState.s, t)
            return true
        end
    elseif k == "tumbler" then
        if localState.s ~= obj.s then
            enqueue_intent(c, id, k, "set_tumbler_state", {state = localState.s}, obj.v, obj.s, localState.s, t)
            return true
        end
    elseif k == "vent" then
        local moved = obj.p and (dist(localState.p, obj.p) >= 2 or math.abs(yaw_delta(localState.p.a, obj.p.a)) >= 2)
        if localState.s ~= obj.s or moved then
            enqueue_intent(c, id, k, "set_vent_state", {state = localState.s, p = localState.p}, obj.v, obj.s, localState.s, t)
            return true
        end
    elseif k == "cart" then
        local cur_pos = localState.p.a or 0
        local remote_pos = (obj.p and obj.p.a) or 0
        local pusher = s.cart_pusher and s.cart_pusher[id]
        if math.abs(cur_pos - remote_pos) >= 0.05 then
            if pusher and pusher ~= "" and pusher ~= s.me then
                -- Another player is pushing this cart: revert cleanly and log reason.
                write_prop(ref.actor, "CurPos", remote_pos)
                sync_log_throttled(c, "cart_busy_" .. id, "MISMATCH", {
                    rev = obj.v,
                    obj_id = id,
                    before = cur_pos,
                    after = remote_pos,
                    outcome = "cart_busy",
                })
                return true
            end
            if pusher ~= s.me then
                enqueue_intent(c, id, k, "cart_claim", {}, obj.v, pusher or "", s.me, t)
            end
            enqueue_intent(c, id, k, "cart_push", {cur_pos = cur_pos, p = localState.p}, obj.v, remote_pos, cur_pos, t)
            c.cart_last_push[id] = t
            return true
        elseif pusher == s.me then
            local idle = t - (c.cart_last_push[id] or 0) > 1.5
            local far = obj.p and dist(frame.p, obj.p) > 450
            if idle or far then
                enqueue_intent(c, id, k, "cart_release", {}, obj.v, s.me, "", t)
                c.cart_last_push[id] = nil
                return true
            end
        end
    elseif PICKABLE_KINDS[k] then
        local owner = obj.owner or ""
        if localState.s == 1 and owner == "" then
            enqueue_intent(c, id, k, "pickup_item", {code = localState.code}, obj.v, 0, 1, t)
            if k == "key" and localState.code and not c.keyring_set[localState.code] then
                enqueue_intent(c, id, k, "add_keyring", {code = localState.code}, obj.v, "", localState.code, t)
            end
            return true
        elseif localState.s == 0 and owner == s.me then
            enqueue_intent(c, id, k, "drop_item", {p = localState.p, throw_speed = localState.throw_speed}, obj.v, 1, 0, t)
            return true
        end
    else
        -- trap, water, train, moving, nail, window, board, openable, camera
        if localState.s ~= obj.s or (obj.move ~= nil and localState.move ~= obj.move) then
            enqueue_intent(c, id, k, "set_openable_state", {
                state = localState.s,
                move = localState.move,
                boarded = localState.boarded,
                p = localState.p,
            }, obj.v, obj.s, localState.s, t)
            return true
        end
    end
    return false
end

local function items(c, s, human, frame, t)
    local inv, held = inventory(c, human)
    process_tombstones(c, s, inv)
    process_keyring(c, s)
    process_acks(c, s, held, inv, human, t)
    if process_recovery(c, s, human, inv, t) then
        frame.p = safe_pose(human) or frame.p
        inv, held = inventory(c, human)
    end
    process_lockers(c, s, human, t)

    if not next(c.refs) then
        c.held = held
        frame.held = ""
        return
    end

    local ok_h, selected = call_ufn(c, human, "GetHoldingItem")
    if (not ok_h or not valid(selected)) and valid(inv) then
        local ok_c, cur_obj = call_ufn(c, inv, "GetCurrentObject")
        if ok_c then selected = cur_obj end
    end
    frame.held = (valid(selected) and c.ref_addresses[selected:GetAddress()]) or ""

    local visited = {}
    local function remember(id, sample_val)
        local old = c.observations[id]
        if old == sample_val then return end
        if old and sample_val and old.v == sample_val.v and old.s == sample_val.s
            and old.throw_speed == sample_val.throw_speed
            and old.move == sample_val.move and old.blocked == sample_val.blocked
            and old.locked == sample_val.locked and old.boarded == sample_val.boarded
            and dist(old.p, sample_val.p) < 0.2 and math.abs((old.p.a or 0) - (sample_val.p.a or 0)) < 0.02 then
            return
        end
        c.observations[id], c.world_dirty = sample_val, true
    end

    -- Expire timed-out inflight intents safely (fallback if host is legacy or packet lost).
    for req_id, rec in pairs(c.inflight_intents) do
        if t - rec.sent_at >= INTENT_TIMEOUT then
            c.inflight_intents[req_id] = nil
            if c.intent_dedup[rec.dedup] == req_id then c.intent_dedup[rec.dedup] = nil end
            remove_pending_intent(c, req_id)
            sync_log(c, "WARN", {
                rev = rec.item.expected_rev or 0,
                req_id = req_id,
                obj_id = rec.item.obj_id or "",
                before = rec.before,
                after = rec.after,
                outcome = "intent_timeout",
                detail = rec.item.intent,
            })
            local ref = c.refs[rec.item.obj_id]
            if ref then ref.applied_rev = nil end
        end
    end

    local function visit_inner(id)
        local ref = c.refs[id]
        if not ref or visited[id] then return end
        visited[id] = true
        local o = ref.actor
        if not valid(o) then
            c.refs[id] = nil
            c.ref_addresses[ref.address] = nil
            c.prune_needed = true
            remember(id, nil)
            return
        end
        local obj = s.objects[id]
        -- Host init handshake fix: sync ref.v & ref.applied_rev when host authored this exact rev.
        if obj and s.authored and s.authored[id] == obj.v then
            ref.v = obj.v
            ref.applied_rev = obj.v
        end
        local localState = sample_actor(c, ref, held, obj)

        -- Host keyring emission when host picks up a key.
        if not s.guest and ref.k == "key" and localState.s == 1 and localState.code and not c.keyring_set[localState.code] then
            enqueue_intent(c, id, "key", "add_keyring", {code = localState.code}, obj and obj.v or 0, "", localState.code, t)
        end

        -- Preserved #29 throwing mechanics upgraded to 2s settle / 5s max lease.
        local flight = c.flights[id]
        if flight and localState.s == 0 and obj and (obj.owner == s.me or obj.thrower == s.me) then
            local velocity = speed(o)
            if velocity >= THROW_SPEED and velocity <= 12000 then
                localState.throw_speed = math.floor(velocity / 25) * 25
                flight.settled_since = nil
            elseif velocity < THROW_SETTLE_SPEED then
                flight.settled_since = flight.settled_since or t
            else
                flight.settled_since = nil
            end
            if obj.thrower == s.me then
                ref.v, ref.applied_rev, localState.v = obj.v, obj.v, obj.v
                remember(id, localState)
                return
            end
        end

        -- Reconcile whenever remote authoritative revision differs from verified applied_rev,
        -- or when another player owns an item we still hold locally.
        local needs_reconcile = obj and (
            ref.applied_rev ~= obj.v
            or ((obj.owner or "") ~= "" and obj.owner ~= s.me and localState.s == 1)
        )
        if needs_reconcile then
            reconcile(c, id, ref, obj, localState, held, inv, human, s.me, t)
            remember(id, nil)
            return
        end

        -- Local changes against verified authoritative state:
        if s.guest then
            if obj and not has_inflight_for(c, id) then
                if emit_guest_intent(c, s, id, ref, obj, localState, frame, t) then
                    remember(id, nil)
                    return
                end
            end
            remember(id, nil)
        else
            -- Host: register any new actor (NO 400 cap!) or publish local authoritative changes.
            local host_changed = (not obj) or (
                (obj.owner == "" or obj.owner == s.me) and (
                    localState.s ~= obj.s
                    or (obj.move ~= nil and localState.move ~= obj.move)
                    or (obj.blocked ~= nil and localState.blocked ~= obj.blocked)
                    or (obj.locked ~= nil and localState.locked ~= obj.locked)
                    or (obj.boarded ~= nil and localState.boarded ~= obj.boarded)
                    or (obj.owner == "" and not (ref.k == "door" or ref.k == "lock" or ref.k == "tumbler" or ref.k == "locker" or ref.k == "cupboard")
                        and (dist(localState.p, obj.p) >= 2
                            or (ref.k == "cart" and math.abs((localState.p.a or 0) - (obj.p.a or 0)) >= 0.05)
                            or (ref.k ~= "cart" and math.abs(yaw_delta(localState.p.a or 0, obj.p.a or 0)) >= 2)))
                )
            )
            if host_changed then
                remember(id, localState)
            else
                remember(id, nil)
            end
        end
    end

    -- Per-actor pcall isolation: one broken actor NEVER aborts the rest of items()!
    local function visit(id)
        if not id or visited[id] then return end
        local ok, err = pcall(visit_inner, id)
        if not ok then
            visited[id] = true
            sync_log_throttled(c, "actor_err_" .. tostring(id), "WARN", {
                obj_id = tostring(id),
                outcome = "actor_pcall_error",
                detail = tostring(err),
            })
        end
    end

    -- 1. Held & recently released / throwing-flight items first.
    for address in pairs(held) do visit(c.ref_addresses[address]) end
    for address in pairs(c.held) do
        local id = c.ref_addresses[address]
        if id and not held[address] and not c.flights[id] then
            c.flights[id] = {started = t, max_until = t + THROW_TRACK_TIME, settled_since = nil}
        end
        visit(id)
    end
    for id, fl in pairs(c.flights) do
        local settled = fl.settled_since and (t - fl.settled_since >= THROW_TRACK_SETTLE)
        if t >= fl.max_until or settled or not c.refs[id] or held[c.refs[id].address] then
            c.flights[id] = nil
        else
            visit(id)
        end
    end
    c.held = held

    -- 2. Reconcile mismatched revisions (prioritize Tier 0 controls before props).
    local updates = 0
    for id, obj in pairs(s.objects) do
        local ref = c.refs[id]
        if ref and ref.applied_rev ~= obj.v and not visited[id] then
            if CONTROL_KINDS[ref.k] then
                visit(id)
                updates = updates + 1
                if updates >= 24 then break end
            end
        end
    end
    if updates < 24 then
        for id, obj in pairs(s.objects) do
            local ref = c.refs[id]
            if ref and ref.applied_rev ~= obj.v and not visited[id] then
                visit(id)
                updates = updates + 1
                if updates >= 24 then break end
            end
        end
    end

    -- 3. Check controls (nearby first + round-robin remote controls so >600u doors are never starved).
    local controls = c.ref_controls
    local checked = 0
    for _ = 1, #controls do
        local id = controls[c.control_cursor]
        c.control_cursor = c.control_cursor % #controls + 1
        if id and not visited[id] then
            visit(id)
            checked = checked + 1
            if checked >= 20 then break end
        end
    end

    -- 4. Round-robin remaining actors.
    local order = c.ref_order
    for _ = 1, math.min(64, #order) do
        local id = order[c.ref_cursor]
        c.ref_cursor = c.ref_cursor % #order + 1
        if id then visit(id) end
    end

    prune_refs(c)
end

-- NO 400-object cap: prioritize known objects then all newly observed actors.
local function outgoing_objects(c, s)
    local objects = {}
    for id, sample_val in pairs(c.observations) do
        if s.objects[id] then objects[id] = sample_val end
    end
    for id, sample_val in pairs(c.observations) do
        if not objects[id] then objects[id] = sample_val end
    end
    return objects
end

local ABILITY_UFNS = {
    { flag = "DoubleJump", get = "IsDoubleJump", set = "SetDoubleJump" },
    { flag = "Invisibility", get = "IsInvisibility", set = "SetInvisibility" },
    { flag = "Evade", get = "IsEvade", set = "SetEvade" },
    { flag = "Emission", get = "IsEmission", set = "SetEmission" },
    { flag = "PowerThrow", get = "IsPowerThrow", set = "SetPowerThrow" },
}

local function objectives(c, s, f, h, t)
    if valid(c.act) then
        local keys
        if c.map == "Act2_Main" then
            keys = {"bFinishBasement", "bEndAmusementPark", "bEndHospital"}
        elseif c.map == "Act3_Intro" then
            keys = {"bWatchCutSceneArrive", "bWatchCutSceneNeighbor", "bWatchCutSceneUnpack"}
        else
            keys = {"bFinishCarCrash", "bFinishBigNeighbor"}
        end
        for _, k in ipairs(keys) do
            local ok_v, value = read_prop(c.act, k)
            if ok_v and type(value) == "boolean" then
                f.flags[k] = value
                if s.guest and not f.cut and s.flags and s.flags[k] and not value and not c.completed[k] then
                    c.completed[k] = true
                    clog(c, "MISMATCH", "coop.objectives", "Syncing host act objective flag=" .. k .. " map=" .. tostring(c.map))
                    if k == "bFinishBasement" then call_ufn(c, c.act, "FinishBasement")
                    elseif k == "bEndAmusementPark" then call_ufn(c, c.act, "FinishAmusementPark")
                    elseif k == "bEndHospital" then call_ufn(c, c.act, "FinishHospital")
                    else write_prop(c.act, k, true) end
                end
            end
        end
    end
    if valid(h) then
        for i = 1, #ABILITY_UFNS do
            local ab = ABILITY_UFNS[i]
            local ok_g, val = call_ufn(c, h, ab.get)
            if ok_g and type(val) == "boolean" then
                f.flags[ab.flag] = val
                if s.guest and s.flags and type(s.flags[ab.flag]) == "boolean" and s.flags[ab.flag] ~= val then
                    call_ufn(c, h, ab.set, s.flags[ab.flag])
                end
            end
        end
    end
    if valid(c.cash) then
        c.sync_cash_flags = c.sync_cash_flags or {}
        for _, key in ipairs({"bAllFound", "HumanFinishedSupermarket"}) do
            local ok_v, val = read_prop(c.cash, key)
            if ok_v and type(val) == "boolean" then
                f.flags[key] = val
                if s.guest then
                    if key == "HumanFinishedSupermarket" and val == true and not (s.flags and s.flags[key]) then
                        -- Guest triggered supermarket checkout: request host validation via cart_checkout intent.
                        for cid, ref in pairs(c.refs) do
                            if ref.k == "cart" then
                                enqueue_intent(c, cid, "cart", "cart_checkout", {}, (s.objects[cid] and s.objects[cid].v) or 0, false, true, t)
                                break
                            end
                        end
                    elseif s.flags and s.flags[key] ~= nil and val ~= s.flags[key] then
                        clog_throttled(c, "cash_" .. key, "MISMATCH", "coop.objectives",
                            "Supermarket flag mismatch key=" .. key .. " local=" .. tostring(val)
                            .. " remote=" .. tostring(s.flags[key]))
                        local wrote = write_prop(c.cash, key, s.flags[key])
                        local read, applied = read_prop(c.cash, key)
                        sync_log_throttled(c, "checkout_write_" .. key, "INFO", {
                            event = "checkout_write", obj_id = key, before = val, after = applied,
                            expected = s.flags[key], outcome = wrote and read and applied == s.flags[key]
                                and "applied" or "readback_mismatch"})
                    end
                elseif s.flags and s.flags[key] == true and val == false then
                    -- Host latches guest-completed supermarket checkout back into BP_HumanCashBox_C.
                    clog_throttled(c, "host_cash_" .. key, "INFO", "coop.objectives",
                        "Applying guest-completed supermarket flag on host key=" .. key)
                    local wrote = write_prop(c.cash, key, true)
                    local read, applied = read_prop(c.cash, key)
                    sync_log_throttled(c, "checkout_write_" .. key, "INFO", {
                        event = "checkout_write", obj_id = key, before = val, after = applied,
                        expected = true, outcome = wrote and read and applied == true and "applied" or "readback_mismatch"})
                    f.flags[key] = true
                end
                if c.sync_cash_flags[key] ~= val then
                    c.sync_cash_flags[key] = val
                    sync_log(c, "INFO", {event = "checkout_flag", obj_id = key, after = val, epoch = s.epoch})
                end
            end
        end
    end
end

local function guarded(c, name, fn, ...)
    local ok, err = safe_xpcall(fn, ...)
    if not ok then
        clog_throttled(c, "guard_" .. name, "CRASH", "coop." .. name, tostring(err))
    end
end

-- Zero-loss atomic IPC writer: NEVER deletes destination before renaming replacement!
-- Write .tmp -> try direct rename -> if exists on Windows, rotate target -> .bak then rename .tmp -> target;
-- restore .bak on failure so readers never see ENOENT or lose the last valid frame.
local function write_local(c, path, data)
    local tmp = path .. ".tmp"
    local bak = path .. ".bak"
    local file = sys.open(tmp, "wb")
    if not file then
        c.ipc_drops = (c.ipc_drops or 0) + 1
        sync_log_throttled(c, "write_open_" .. path, "WARN", {
            outcome = "ipc_write_open_failed",
            ipc_drops = c.ipc_drops,
        })
        return false
    end
    local wrote = file:write(data)
    local closed = file:close()
    if not wrote or closed == false then
        pcall(sys.remove, tmp)
        c.ipc_drops = (c.ipc_drops or 0) + 1
        sync_log_throttled(c, "write_flush_" .. path, "WARN", {
            outcome = "ipc_write_flush_failed",
            ipc_drops = c.ipc_drops,
        })
        return false
    end
    if sys.rename(tmp, path) then
        return true
    end
    -- Windows destination exists: rotate path -> .bak (clear stale .bak first), then rename tmp -> path.
    pcall(sys.remove, bak)
    local rotated = sys.rename(path, bak)
    if sys.rename(tmp, path) then
        return true
    end
    -- Failure recovery: restore .bak so last valid frame is never lost!
    if rotated then
        pcall(sys.rename, bak, path)
    end
    pcall(sys.remove, tmp)
    c.ipc_drops = (c.ipc_drops or 0) + 1
    sync_log_throttled(c, "write_swap_" .. path, "WARN", {
        outcome = "ipc_write_swap_failed",
        ipc_drops = c.ipc_drops,
    })
    return false
end
M._write_local = write_local

local function parse_replica_file(c, path)
    local file = sys.open(path, "rb")
    if not file then return nil, "open_failed" end
    local header = file:read("*l")
    if header and header == c.replica_header and path == c.replica_path then
        file:close()
        return c.replica, "cached"
    end
    local body = file:read(REPLICA_MAX_BYTES + 1)
    file:close()
    if not header or not body or #body > REPLICA_MAX_BYTES then
        return nil, "size_or_header"
    end
    local loader = sys.load_chunk(header .. "\n" .. body, "replica.lua")
    if not loader then return nil, "compile_failed" end
    local ok, s = pcall(loader)
    if not ok or type(s) ~= "table" or s.token ~= c.token or type(s.ts) ~= "number"
        or type(s.objects) ~= "table" then
        return nil, "invalid_payload"
    end
    if math.abs(wall_time() - s.ts) > 5 then
        return nil, "stale_ts"
    end
    if type(s.replica_seq) == "number" and c.last_replica_seq and s.replica_seq < c.last_replica_seq then
        return nil, "stale_seq"
    end
    return s, "ok", header
end

local function replica(c)
    local s, status, header = parse_replica_file(c, c.replica_path)
    if status == "cached" then return c.replica end
    if status ~= "ok" then
        -- Fall back to .bak if primary is mid-swap or unreadable.
        local bs, bstatus, bheader = parse_replica_file(c, c.replica_path .. ".bak")
        if bstatus == "ok" then
            s, status, header = bs, bstatus, bheader
        else
            if status == "stale_ts" or status == "stale_seq" or bstatus == "stale_ts" or bstatus == "stale_seq" then
                c.ipc_stale = (c.ipc_stale or 0) + 1
                sync_log_throttled(c, "replica_stale", "WARN", {
                    outcome = "replica_stale",
                    detail = tostring(status),
                    ipc_stale = c.ipc_stale,
                })
            elseif status ~= "open_failed" or c.replica ~= nil then
                c.ipc_drops = (c.ipc_drops or 0) + 1
                sync_log_throttled(c, "replica_drop", "WARN", {
                    outcome = "replica_read_drop",
                    detail = tostring(status),
                    ipc_drops = c.ipc_drops,
                })
            end
            return c.replica
        end
    end
    c.replica, c.replica_header = s, header
    if type(s.replica_seq) == "number" then c.last_replica_seq = s.replica_seq end
    c.replica_count = 0
    for _ in pairs(s.objects) do c.replica_count = c.replica_count + 1 end
    return s
end

local function read_text_with_fallback(path, limit)
    for _, candidate in ipairs({path, path .. ".bak"}) do
        local file = sys.open(candidate, "rb")
        if file then
            local data = file:read(limit + 1)
            file:close()
            if data and #data <= limit then
                return data
            end
        end
    end
    return nil
end

local function read_motion(c, t)
    local data = read_text_with_fallback(c.motion_path, 4096)
    if not data or data == c.motion_raw then return end
    -- The Windows bridge writes text, while this bounded reader uses binary mode.
    local normalized = data:gsub("\r\n","\n")
    local token, map, epoch, seq, body = normalized:match("^(%x+) ([%w_]+) (%d+) (%d+)\n(.*)$")
    seq, epoch = tonumber(seq), tonumber(epoch)
    if token ~= c.token or map ~= c.map or epoch ~= c.epoch or not seq then
        c.ipc_drops = (c.ipc_drops or 0) + 1
        return
    end
    if seq <= (c.motion_seq or 0) then
        c.ipc_stale = (c.ipc_stale or 0) + 1
        return
    end
    local seen, count = {}, 0
    for row in body:gmatch("[^\n]+") do
        count = count + 1
        if count > 16 then
            c.ipc_drops = (c.ipc_drops or 0) + 1
            return
        end
        local id, x, y, z, yaw, cut, suffix = row:match("^(%d+) (-?[%d.]+) (-?[%d.]+) (-?[%d.]+) (-?[%d.]+) ([01])(.*)$")
        local emote = suffix and suffix:match("^ ([12])$")
        x, y, z, yaw = tonumber(x), tonumber(y), tonumber(z), tonumber(yaw)
        if not id or (#id ~= 17 and (id ~= "0" or not (c.replica and c.replica.guest)))
            or (c.replica and id == c.replica.me) or seen[id] or (suffix ~= "" and not emote)
            or (emote and (id=="0" or cut=="1"))
            or not x or not y or not z or not yaw
            or math.max(math.abs(x), math.abs(y), math.abs(z), math.abs(yaw)) > 500000 then
            c.ipc_drops = (c.ipc_drops or 0) + 1
            return
        end
        seen[id] = {x = x, y = y, z = z, a = yaw, cut = cut == "1", emote = tonumber(emote)}
    end
    for id, p in pairs(seen) do
        local track = c.motion[id] or {samples = {}}
        local rec = c.replica and c.replica.recoveries and c.replica.recoveries[id]
        local last = track.samples[#track.samples]
        -- Never blend a short respawn or extrapolate across a network stall.
        if (rec and rec.acked and rec.seq ~= track.recovery_seq)
            or (last and t - last.t > 0.35) then
            track = {samples = {}, recovery_seq = track.recovery_seq}
            if rec and rec.acked then track.recovery_seq = rec.seq end
        end
        add_sample(track, p, p.cut, t)
        if track.emote ~= p.emote then track.emote, track.started = p.emote, t end
        c.motion[id] = track
    end
    for id in pairs(c.motion) do
        if not seen[id] then c.motion[id] = nil end
    end
    c.motion_raw, c.motion_seq = data, seq
end

local function tick_pose(c, t)
    local h, s = c.human, c.replica
    if not c.map or not s or not valid(h) then return end
    local ok_cut, in_cut = call_ufn(c, h, "IsPlayCutScene")
    c.inCut = ok_cut and (in_cut == true) or false
    local p = safe_pose(h)
    if not p then return end
    c.listener = p
    local ok_uw, uw = call_ufn(c, h, "IsUnderWater")
    local frame = {
        token = c.token,
        map = c.map,
        epoch = s.epoch,
        p = p,
        cut = c.inCut,
        underwater = (ok_uw and uw == true) or false,
    }
    if not s.guest and not c.inCut and valid(c.neighbor) then
        local np = safe_pose(c.neighbor)
        if np then frame.neighbor = np end
        local ok_ns, nst = call_ufn(c, c.neighbor, "GetState")
        if ok_ns then
            local st_int = to_enum_int(nst, ENeighborState.NS_IDLE, ENeighborState.NS_TUTORIAL)
            if st_int ~= nil then frame.neighbor_state = st_int end
        end
    end
    if c.emotes then
        if c.inCut or frame.underwater or c.knockdown or c.catch_active then c.emotes.cancel() end
        frame.emote = c.emotes.active()
    end
    for _, sample_p in ipairs({p, frame.neighbor}) do
        for _, k in ipairs({"x", "y", "z", "a"}) do
            sample_p[k] = math.floor(sample_p[k] * 10 + 0.5) / 10
        end
    end
    local key_data = c.encode(frame)
    if key_data ~= c.pose_data or t >= c.next_pose_heartbeat then
        c.pose_seq = (c.pose_seq or 0) + 1
        frame.obs_seq = c.pose_seq
        frame.lua_ts = wall_ts(c)
        if write_local(c, c.pose_path, c.encode(frame)) then
            c.pose_data, c.next_pose_heartbeat = key_data, t + 0.25
        end
    end
    if c.matching_map then read_motion(c, t) end
end

local function tick_world(c, t)
    local s = replica(c)
    if not s or wall_time() - s.ts > 5 then
        c.matching_map = false
        if wall_time() - c.last > 60 then
            clog(c, "ERROR", "coop.replica", "Replica timeout >60s; stopping co-op tick.")
            return true
        end
        return false
    end
    c.last = wall_time()

    -- Decision #8: Immediate clean stop on host_left / kicked goodbye.
    if type(s.goodbye) == "string" and s.goodbye ~= "" then
        sync_log(c, "INFO", {
            event = "session_notice",
            epoch = s.epoch or c.epoch or 0,
            rev = s.state_rev or 0,
            outcome = "goodbye",
            detail = s.goodbye,
            ipc_drops = c.ipc_drops or 0,
            ipc_stale = c.ipc_stale or 0,
            applied_acks = c.applied_acks or 0,
        })
        clog(c, "INFO", "coop.session", "Co-op session ended cleanly reason=" .. s.goodbye)
        end_knockdown(c)
        clear_avatars(c)
        if type(c.stop) == "function" then pcall(c.stop, s.goodbye) end
        return true
    end

    if not valid(c.human) then
        c.matching_map = false
        if t < c.next_human then return false end
        c.next_human = t + 0.25
        c.human = safe_find_first("BP_Human_C")
        if not valid(c.human) then
            clog_throttled(c, "missing_human", "WARN", "coop.tick", "BP_Human_C not found yet.")
            return false
        end
    end
    local h = c.human
    local world = h:GetWorld()
    if not valid(world) then
        c.matching_map = false
        clog_throttled(c, "missing_world", "WARN", "coop.tick", "Human world invalid.")
        return false
    end
    local address = world:GetAddress()
    local map = c.map
    if address ~= c.world_address then
        map = world:GetFullName():match("%.([%w_]+)$")
    end
    if not map or map == "Start" then
        if c.map then
            sync_log(c, "INFO", {event = "return_to_title", after = map or "Start", outcome = "ok"})
            clog(c, "INFO", "coop.map", "Returned to menu map=" .. tostring(map) .. "; stopping co-op.")
            clear_avatars(c)
            if type(c.stop) == "function" then pcall(c.stop, "menu") end
            return true
        end
        return false
    end
    if c.map ~= map or address ~= c.world_address then
        end_knockdown(c)
        clear_avatars(c)
        c.world_address = address
        c.map, c.refs, c.avatars, c.t = map, {}, {}, 0
        c.pending, c.animation, c.completed, c.clips, c.spawned = {}, {}, {}, nil, {}
        c.avatar_collision = {}
        c.motion, c.motion_raw, c.matching_map = {}, nil, false
        c.ref_order, c.ref_controls, c.ref_known, c.ref_addresses = {}, {}, {}, {}
        c.ref_cursor, c.control_cursor, c.held, c.observations = 1, 1, {}, {}
        c.flights, c.selected, c.last_impact = {}, nil, nil
        c.index_actors, c.index_class, c.clip_actors = nil, nil, nil
        c.world_dirty, c.last_flags, c.cut_exit = true, {}, nil
        c.chasing, c.epoch, c.waiting, c.safe = false, nil, nil, 0
        c.neighbor, c.cash, c.act, c.lastCut, c.placed, c.loading = nil, nil, nil, nil, nil, nil
        c.pending_intents, c.inflight_intents, c.intent_dedup = {}, {}, {}
        c.tombstoned, c.keyring_set, c.cart_last_push = {}, {}, {}
        c.active_locker, c.prune_needed = nil, false
        c.catch_active, c.next_catch_at = false, 0
        c.last_recovery_seq, c.retry_recovery = nil, nil
        clog(c, "INFO", "coop.map", "Co-op world=" .. map .. " guest=" .. tostring(s.guest) .. " epoch=" .. tostring(s.epoch))
        c.sync_cash_flags = nil
        sync_log(c, "INFO", {event = "map_loaded", epoch = s.epoch, after = map, outcome = "ok"})
    end
    c.t = c.t + 1
    local hp = safe_pose(h) or {x = 0, y = 0, z = 0, a = 0}
    local ok_cut, in_cut = call_ufn(c, h, "IsPlayCutScene")
    local ok_uw, uw = call_ufn(c, h, "IsUnderWater")
    local f = {
        token = c.token,
        map = map,
        epoch = s.epoch,
        p = hp,
        cut = (ok_cut and in_cut == true) or false,
        underwater = (ok_uw and uw == true) or false,
        objects = {},
        flags = {},
    }
    if c.lastCut ~= nil and c.lastCut ~= f.cut then
        sync_log(c, "INFO", {event = "cutscene", epoch = s.epoch, before = c.lastCut, after = f.cut})
    end
    c.safe = f.cut and 0 or (c.safe + 1)

    -- Process cutscene transition barrier even across map transitions!
    guarded(c, "barrier", process_barrier, c, s, f, t)

    if s.guest and s.map ~= map then
        c.matching_map = false
        c.waiting = c.waiting or wall_time()
        clog_throttled(c, "map_mismatch", "MISMATCH", "coop.map",
            "Guest map mismatch local=" .. tostring(map) .. " host=" .. tostring(s.map)
            .. " epoch=" .. tostring(s.epoch) .. " cut=" .. tostring(f.cut))
        if c.t < 12 or c.safe < 6 or (c.epoch == nil and wall_time() - c.waiting < 12) then return false end
        if f.cut then
            clog_throttled(c, "cutscene_barrier_travel", "MISMATCH", "coop.cutscene",
                "Map catch-up blocked by local cutscene barrier host_map=" .. tostring(s.map))
        elseif s.path and c.loading ~= s.epoch then
            c.loading = s.epoch
            sync_log(c, "INFO", {event = "map_catchup", epoch = s.epoch, before = map, after = s.map})
            clog(c, "INFO", "coop.map", "Loading authoritative host map=" .. tostring(s.path) .. " epoch=" .. tostring(s.epoch))
            local gs = sys.static_find("/Script/Engine.Default__GameplayStatics")
            if gs then gs:OpenLevel(h, sys.fname(s.path), true, "") end
        end
        return false
    end
    if c.epoch ~= nil and c.epoch ~= s.epoch then
        -- Full same-map epoch reset (e.g. host team_reset): clear all per-epoch state and ref revisions.
        c.motion, c.motion_raw = {}, nil
        c.pending_intents, c.inflight_intents, c.intent_dedup = {}, {}, {}
        c.observations, c.tombstoned, c.keyring_set, c.barrier_sent = {}, {}, {}, {}
        c.cart_last_push, c.completed, c.flights = {}, {}, {}
        c.active_locker, c.placed, c.cut_exit = nil, nil, nil
        c.last_flags, c.world_dirty = {}, true
        c.catch_active, c.next_catch_at = false, 0
        c.last_recovery_seq, c.retry_recovery = nil, nil
        for _, ref in pairs(c.refs) do
            ref.applied_rev = nil
            ref.v = 0
            ref.retry_count = nil
            ref.retry_at = nil
            ref.retry_rev = nil
            ref.hidden = nil
        end
    end
    c.epoch, c.waiting, c.matching_map = s.epoch, nil, true

    if c.t % 60 == 1 or c.t == 15 then
        guarded(c, "index_actors", index_actors, c)
        c.index_class = c.index_class or 1
    end
    if c.t == 16 or (c.clip_actors and c.t % 2 == 0) then
        guarded(c, "clips", clips, c, h)
    elseif c.index_class then
        guarded(c, "index_refs", index_refs, c)
    end
    c.inCut = f.cut
    if h.Mesh and h.Mesh.RelativeLocation and h.Mesh.RelativeRotation then
        c.mesh_lift, c.mesh_yaw = h.Mesh.RelativeLocation.Z, h.Mesh.RelativeRotation.Yaw
    end
    guarded(c, "players", avatars, c, h, t)
    guarded(c, "neighbor", neighbor, c, s, c.neighbor, f)
    guarded(c, "objectives", objectives, c, s, f, h, t)

    if not f.cut then
        guarded(c, "catch", process_natural_catch, c, h, hp, t)
        guarded(c, "impact", apply_impact, c, s, h, t)
        guarded(c, "items", items, c, s, h, f, t)
        if not s.guest then
            if c.lastCut == true then c.cut_exit = f.p end
            if c.cut_exit and s.checkpoint and dist(c.cut_exit, s.checkpoint) < 0.2
                and math.abs(yaw_delta(c.cut_exit.a, s.checkpoint.a)) < 0.2 then
                c.cut_exit = nil
            end
            f.checkpoint, f.checkpoint_pose = c.cut_exit ~= nil, c.cut_exit
        end
        local barrier_waiting = type(s.barrier) == "table" and s.barrier.state == "waiting"
        if s.guest and not barrier_waiting and not c.placed and s.checkpoint and c.safe >= 12 and c.t >= 15 and next(c.refs) then
            c.placed = true
            local d = dist(f.p, s.checkpoint)
            if d > 450 then
                clog(c, "MISMATCH", "coop.checkpoint", "Guest far from host checkpoint dist=" .. string.format("%.1f", d) .. "; teleporting.")
                local p = s.checkpoint
                call_ufn(c, h, "K2_TeleportTo", {X = p.x + 85, Y = p.y, Z = p.z}, {Yaw = p.a, Pitch = 0, Roll = 0})
            end
        end
    else
        -- Even during cutscenes, still process ACKs/keyring so state stays crisp.
        local inv, held = inventory(c, h)
        guarded(c, "acks_cut", process_acks, c, s, held, inv, h, t)
        guarded(c, "keyring_cut", process_keyring, c, s)
    end

    for key, value in pairs(f.flags) do
        if c.last_flags[key] ~= value then c.world_dirty = true end
    end
    for key in pairs(c.last_flags) do
        if f.flags[key] == nil then c.world_dirty = true end
    end

    local has_intents = #c.pending_intents > 0
    if c.world_dirty or has_intents or c.lastCut ~= f.cut or c.cut_exit or f.held ~= c.selected or t >= c.next_world_heartbeat then
        if not f.cut then f.objects = outgoing_objects(c, s) end
        if has_intents then f.intents = c.pending_intents end
        c.obs_seq = (c.obs_seq or 0) + 1
        f.obs_seq = c.obs_seq
        f.lua_ts = wall_ts(c)
        if write_local(c, c.world_path, c.encode(f)) then
            c.world_dirty, c.next_world_heartbeat, c.last_flags = false, t + 0.5, f.flags
            c.selected = f.held
        end
    end
    c.lastCut = f.cut
    return false
end

function M.tick(c)
    local t = now()
    if t >= c.next_world then
        c.next_world = math.max(c.next_world + WORLD_PERIOD, t + 0.032)
        if tick_world(c, t) then end_knockdown(c); return true end
    end
    if t >= c.next_pose then
        c.next_pose = math.max(c.next_pose + POSE_PERIOD, t + 0.008)
        guarded(c, "pose", tick_pose, c, t)
    end
    if c.matching_map then guarded(c, "render", render, c, t) end
    guarded(c, "knockdown", tick_knockdown, c, c.human, t)
    return false
end

function M.start(dir, token, encode, log, stop, log_event, emotes)
    if M.current then end_knockdown(M.current) end
    local c = {
        token = token,
        emotes = emotes,
        encode = encode,
        log = log,
        log_event = log_event,
        stop = stop,
        errors = {},
        log_next = {},
        last = wall_time(),
        replica_path = dir .. "\\replica.lua",
        world_path = dir .. "\\observation.json",
        pose_path = dir .. "\\pose.json",
        motion_path = dir .. "\\motion.txt",
        next_pose = 0,
        next_world = 0,
        next_pose_heartbeat = 0,
        next_world_heartbeat = 0,
        next_resolve = 0,
        next_human = 0,
        obs_seq = 0,
        pose_seq = 0,
        ipc_drops = 0,
        ipc_stale = 0,
        applied_acks = 0,
        next_req_id = 0,
        pending_intents = {},
        inflight_intents = {},
        intent_dedup = {},
        processed_acks = {},
        barrier_sent = {},
        tombstoned = {},
        keyring_set = {},
        cart_last_push = {},
        avatar_collision = {},
    }
    M.current = c
    clog(c, "INFO", "coop.start", "Co-op runtime started dir=" .. tostring(dir))
    -- One game-thread callback. Queuing a second async callback while Lua
    -- is traversing inventory can invalidate UE4SS's active Lua references.
    sys.loop_delay(16, function()
        if c ~= M.current then return true end
        local ok, done = safe_xpcall(M.tick, c)
        if not ok then
            clog_throttled(c, "tick_crash", "CRASH", "coop.tick", tostring(done))
        end
        if ok and done then M.current = nil; return true end
        return false
    end)
    return c
end

return M
