-- Kaffeins Patches: Original Read-Only Retail Loader Probe (UE4SS Lab Environment)
-- Target: Windows Steam Hello Neighbor (App 521890, build 4340169, UE 4.20.2)
-- Safety: Strictly READ-ONLY. Never mutates game state or calls unverified gameplay functions.

local function log(message)
    print("[KaffeinsRetailProbe] " .. tostring(message) .. "\n")
end

-- Resolve sibling Lua helper modules from this script's directory (works in UE4SS and standalone Lua VMs).
local function resolve_script_dir()
    if type(debug) == "table" and type(debug.getinfo) == "function" then
        local ok, info = pcall(debug.getinfo, resolve_script_dir, "S")
        if ok and type(info) == "table" and type(info.source) == "string" then
            local src = info.source
            if string.sub(src, 1, 1) == "@" then
                src = string.sub(src, 2)
            end
            local dir = string.match(src, "^(.*)[/\\][^/\\]+$")
            if dir and #dir > 0 then
                return dir
            end
        end
    end
    return nil
end

local SCRIPT_DIR = resolve_script_dir()

local function load_helper(module_name)
    if SCRIPT_DIR then
        local file_path = SCRIPT_DIR .. "/" .. module_name .. ".lua"
        local ok, mod = pcall(dofile, file_path)
        if ok and type(mod) == "table" then
            return mod
        end
    end
    if type(require) == "function" then
        local ok, mod = pcall(require, module_name)
        if ok and type(mod) == "table" then
            return mod
        end
    end
    return nil
end

if type(RegisterKeyBind) ~= "function" or type(ExecuteInGameThread) ~= "function"
    or type(FindAllOf) ~= "function" or not Key or not Key.F10
    or not ModifierKey or not ModifierKey.CONTROL or not ModifierKey.ALT then
    log("Required UE4SS Lua API is unavailable.")
    return { loaded = false, read_only = true, reason = "missing_required_api" }
end

local probe_trace = load_helper("probe_trace")
local probe_snapshot = load_helper("probe_snapshot")
local probe_hooks = load_helper("probe_hooks")
local sync_adapter = load_helper("sync_adapter")

if not probe_trace or not probe_snapshot or not probe_hooks or not sync_adapter then
    log("Required KaffeinsRetailProbe helper modules could not be loaded.")
    return { loaded = false, read_only = true, reason = "missing_helper_modules" }
end

if not probe_hooks.assert_readonly_guard() then
    log("Refusing to initialize: read-only hook guard check failed.")
    return { loaded = false, read_only = true, reason = "readonly_guard_failed" }
end

local READ_ONLY = true

local tracer = probe_trace.new({
    session_id = "retail-lab",
    act = "unknown",
    boundary_id = "none",
    transition_id = "none",
    role = "local_probe",
    player_id = "local",
})

local adapter_state = sync_adapter.create_state({
    session_id = "retail-lab",
    player_id = "local",
    member_gen = 1,
})

local state = {
    loaded = true,
    read_only = READ_ONLY,
    protocol_version = sync_adapter.PROTOCOL_VERSION,
    last_snapshot = nil,
    last_hooks = nil,
    last_binding_plan = nil,
    tracer = tracer,
    adapter_state = adapter_state,
    modules = {
        trace = probe_trace,
        snapshot = probe_snapshot,
        hooks = probe_hooks,
        sync_adapter = sync_adapter,
    },
}

local function current_api()
    return {
        FindAllOf = FindAllOf,
        StaticFindObject = StaticFindObject,
    }
end

local function emit_snapshot_traces(snap)
    local s = snap.summaries or {}
    tracer:set_context({ act = s.inferred_act or "unknown" })

    tracer:emit("probe_snapshot", {
        category = "snapshot",
        outcome = "captured",
        state_hash = snap.state_hash,
        count = s.players and s.players.human_count or 0,
        neighbor_count = s.players and s.players.sosed_count or 0,
        cart_count = s.cart and s.cart.cashbox_purchases,
        in_water = s.water and s.water.local_underwater or false,
    })

    if s.red_key and (s.red_key.universal_key_count > 0 or s.red_key.red_lock_count > 0 or s.inferred_act == "act1") then
        local rk_vis
        local rk_visible_bool = false
        if s.red_key.red_code_matches > 0 then
            if s.red_key.red_code_visible > 0 then
                rk_vis = "visible"
                rk_visible_bool = true
            elseif s.red_key.red_code_hidden > 0 then
                rk_vis = "hidden"
            else
                rk_vis = "unknown"
            end
        elseif s.red_key.universal_key_count == 0 then
            rk_vis = "missing"
        elseif s.red_key.visible_key_count > 0 then
            rk_vis = "visible"
            rk_visible_bool = true
        elseif s.red_key.hidden_key_count > 0 then
            rk_vis = "hidden"
        else
            rk_vis = "unknown"
        end
        tracer:emit("red_key_audit", {
            category = "items",
            item_id = "item_a1_red_key",
            count = s.red_key.universal_key_count,
            visibility = rk_vis,
            visible = rk_visible_bool,
            outcome = rk_vis,
            state_hash = snap.state_hash,
        })
    end

    if s.water and (s.water.water_cube_count > 0 or s.water.water_actor_count > 0 or s.water.players_underwater > 0) then
        tracer:emit("water_audit", {
            category = "water",
            in_water = s.water.local_underwater,
            count = s.water.players_underwater,
            outcome = s.water.local_and_remote_underwater and "multiple_pawns_underwater" or "captured",
            reason = "pawn_flags_only_camera_effect_unobserved",
        })
    end

    if s.cart and (s.cart.cart_count > 0 or s.cart.cashbox_count > 0 or s.cart.goods_total > 0) then
        tracer:emit("supermarket_cart_audit", {
            category = "supermarket",
            cart_count = s.cart.cashbox_purchases,
            count = s.cart.goods_total,
            outcome = s.cart.cashbox_finished and "checkout_finished" or "active",
        })
    end

    if s.cutscene and (s.cutscene.sequence_actor_count > 0 or s.cutscene.game_state_cutscene ~= nil or s.cutscene.teleport_actor_count > 0) then
        tracer:emit("cutscene_audit", {
            category = "cutscene",
            count = s.cutscene.playing_sequences,
            outcome = s.cutscene.playing_sequences > 0 and "playing" or "idle",
            status = s.cutscene.game_state_cutscene or "none",
            locked = s.cutscene.hidden_players > 0,
        })
    end
end

local function run_hooks_discovery(emit_logs)
    local report = probe_hooks.discover(current_api())
    state.last_hooks = report
    state.last_binding_plan = sync_adapter.build_hook_binding_plan(report)

    if not report.api_available then
        if emit_logs then
            log("Optional catch candidate lookup API is unavailable.")
        end
        tracer:emit("hook_discovery", {
            category = "hooks",
            outcome = "api_unavailable",
            count = 0,
        })
        return report
    end

    if emit_logs then
        for _, item in ipairs(report.results) do
            log(string.format("%s: %s", item.path, item.outcome))
        end
        log(string.format(
            "Candidate hooks summary (read-only, unverified): %d resolved, %d unresolved, %d failed (total %d); sync ops with resolved candidate: %d/%d",
            report.resolved,
            report.unresolved,
            report.failed,
            report.total,
            state.last_binding_plan.operations_with_resolved_candidate,
            state.last_binding_plan.total_operations
        ))
    end

    tracer:emit("hook_discovery", {
        category = "hooks",
        outcome = "completed",
        count = report.resolved,
        status = string.format("resolved=%d/total=%d", report.resolved, report.total),
    })

    return report
end

local function run_menu_probe()
    log("Game-thread menu probe started.")
    for _, class_name in ipairs({ "BP_GameInstance_C", "BP_WidgetStartMenu_C", "BPW_StartGame_C" }) do
        local ok, objects = pcall(FindAllOf, class_name)
        if ok then
            local count = type(objects) == "table" and #objects or 0
            log(string.format("%s: %d non-default instance(s)", class_name, count))
        else
            log(string.format("%s: lookup failed", class_name))
        end
    end
    log("Game-thread menu probe finished.")
end

local function run_full_probe()
    log("Game-thread probe started.")
    local snap = probe_snapshot.capture(current_api(), {
        hash_fn = probe_trace.hash_table,
    })

    for _, class_name in ipairs(probe_snapshot.CORE_CLASSES) do
        local count = snap.counts[class_name]
        if snap.errors[class_name] then
            log(string.format("%s: lookup failed", class_name))
        elseif count and (count > 0 or class_name == "BP_GameInstance_C"
            or class_name == "BP_WidgetStartMenu_C" or class_name == "BPW_StartGame_C"
            or class_name == "BP_HumanController_C" or class_name == "BP_Human_C"
            or class_name == "BP_Sosed_C" or class_name == "BP_Key_Universal_C"
            or class_name == "BP_Lock_Red_C" or class_name == "BP_WaterCube_C"
            or class_name == "BP_HumanCashBox_C" or class_name == "LevelSequenceActor") then
            log(string.format("%s: %d non-default instance(s)", class_name, count))
        end
    end

    log(string.format(
        "Snapshot summary: act=%s hash=%s red_keys=%d(vis=%d,hid=%d) water_uw=%d visible_goods=%d seq_playing=%d",
        tostring(snap.summaries.inferred_act),
        tostring(snap.state_hash),
        snap.summaries.red_key.universal_key_count,
        snap.summaries.red_key.visible_key_count,
        snap.summaries.red_key.hidden_key_count,
        snap.summaries.water.players_underwater,
        snap.summaries.cart.goods_visible,
        snap.summaries.cutscene.playing_sequences
    ))

    emit_snapshot_traces(snap)
    run_hooks_discovery(true)
    state.last_snapshot = snap
    log("Game-thread probe finished.")
    return snap
end

local function run_diff_probe()
    log("Game-thread diff probe started.")
    local curr = probe_snapshot.capture(current_api(), {
        hash_fn = probe_trace.hash_table,
    })
    local diff = probe_snapshot.diff(state.last_snapshot, curr)
    state.last_snapshot = curr

    local changed_classes = 0
    for _, _ in pairs(diff.count_changes) do
        changed_classes = changed_classes + 1
    end

    tracer:emit("probe_diff", {
        category = "snapshot_diff",
        outcome = diff.hash_changed and "changed" or "unchanged",
        count = changed_classes,
        state_hash = curr.state_hash,
    })

    log(string.format(
        "Game-thread diff probe finished: hash_changed=%s changed_classes=%d hash=%s",
        tostring(diff.hash_changed),
        changed_classes,
        tostring(curr.state_hash)
    ))
    return diff
end

local function run_hooks_only_probe()
    log("Game-thread hook discovery started.")
    local report = run_hooks_discovery(true)
    log("Game-thread hook discovery finished.")
    return report
end

state.run_full_probe = run_full_probe
state.run_diff_probe = run_diff_probe
state.run_hooks_only_probe = run_hooks_only_probe

if Key.F9 then
    pcall(RegisterKeyBind, Key.F9, { ModifierKey.CONTROL, ModifierKey.ALT }, function()
        ExecuteInGameThread(run_menu_probe)
    end)
end

RegisterKeyBind(Key.F10, { ModifierKey.CONTROL, ModifierKey.ALT }, function()
    ExecuteInGameThread(run_full_probe)
end)

if Key.F11 then
    pcall(RegisterKeyBind, Key.F11, { ModifierKey.CONTROL, ModifierKey.ALT }, function()
        ExecuteInGameThread(run_diff_probe)
    end)
end

if Key.F12 then
    pcall(RegisterKeyBind, Key.F12, { ModifierKey.CONTROL, ModifierKey.ALT }, function()
        ExecuteInGameThread(run_hooks_only_probe)
    end)
end

log("Script loaded. With the game in focus, hold Ctrl+Alt and press F9 for the menu, F10 for a snapshot, F11 for a diff, or F12 for candidate lookup.")

return state
