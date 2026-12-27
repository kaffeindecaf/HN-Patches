-- Kaffeins Patches: Original Sync-Contract Adapter Specification (read-only stub)
-- Aligned with Kaffeins Patches N-player host-authoritative protocol v2.0.0.
-- Provides deterministic revision/hash gating, Red Key / water / cart mismatch detection,
-- idempotent Force Death request sequencing, and UE4 hook-binding planning without mutating game state.

local M = {}

M.PROTOCOL_VERSION = "2.0.0"
M.STEAM_APP_ID = 521890
M.STEAM_BUILD_ID = "4340169"
M.ADAPTER_MODE = "read_only_stub"

-- Canonical item-ID to retail UE4 Blueprint class mapping (aligned with campaign_data.py)
M.ITEM_CLASS_BINDINGS = {
    item_a1_red_key = { class = "BP_Key_Universal_C", code = "Red", sublevel_hint = "NeighborHouseContent" },
    item_a1_car_key = { class = "BP_KeyCar_C", sublevel_hint = "Act1_Main" },
    item_a1_lockpick = { class = "BP_lockpick_C", sublevel_hint = "NeighborHouseContent" },
    item_a3_access_card = { class = "BP_Key_Card_C", sublevel_hint = "Main_Level" },
    item_a3_crowbar = { class = "BP_Crowbar_C", sublevel_hint = "Main_Level" },
    item_a3_red_key = { class = "BP_Key_Universal_C", code = "Red", sublevel_hint = "Main_Level" },
}

local function is_finite_nonneg(n)
    return type(n) == "number" and n == n and n ~= math.huge and n ~= -math.huge and n >= 0
end

local function is_finite_pos_int(n)
    return is_finite_nonneg(n) and n >= 1 and math.floor(n) == n
end

-- Canonical 15 campaign boundaries matching CAMPAIGN-QA.md and campaign_data.py
M.CAMPAIGN_BOUNDARIES = {
    { id = "A1-INTRO",  act = 1, story_neighbor_only = true,  map_hint = "Act1_Main",          controller_hint = "BP_Act1_C" },
    { id = "A1-DOOR",   act = 1, story_neighbor_only = false, map_hint = "NeighborHouseContent", controller_hint = "BP_Lock_Red_C" },
    { id = "A1-BASE",   act = 1, story_neighbor_only = true,  map_hint = "Act1_Basement_Main", controller_hint = "BP_Act1_Basement_C" },
    { id = "A1-EXIT",   act = 1, story_neighbor_only = true,  map_hint = "Act1_Basement_Main", controller_hint = "BP_Act1_Basement_C" },
    { id = "A2-INTRO",  act = 2, story_neighbor_only = true,  map_hint = "Act2_Main",          controller_hint = "BP_Act2_C" },
    { id = "A2-ROUTES", act = 2, story_neighbor_only = false, map_hint = "Act2_Main",          controller_hint = "BP_Act2_C" },
    { id = "A2-EXIT",   act = 2, story_neighbor_only = true,  map_hint = "Act2_Main",          controller_hint = "BP_Act2FinishController_C" },
    { id = "A3-INTRO",  act = 3, story_neighbor_only = true,  map_hint = "Act3_Intro",         controller_hint = "BP_ApartmentsScriptController_C" },
    { id = "A3-HOUSE",  act = 3, story_neighbor_only = false, map_hint = "Main_Level",         controller_hint = "BP_GameMode_C" },
    { id = "F-MARKET",  act = 3, story_neighbor_only = true,  map_hint = "Fear_Supermarket",   controller_hint = "BP_HumanCashBox_C" },
    { id = "F-SCHOOL",  act = 3, story_neighbor_only = true,  map_hint = "Fear_School",        controller_hint = "BP_TeleportScene_C" },
    { id = "F-DARK",    act = 3, story_neighbor_only = true,  map_hint = "Fear_Darkness",      controller_hint = "BP_TeleportScene_C" },
    { id = "A3-BASE",   act = 3, story_neighbor_only = true,  map_hint = "Act3_Basement",      controller_hint = "BP_BasementThing_C" },
    { id = "FINALE-1",  act = 3, story_neighbor_only = true,  map_hint = "Final",              controller_hint = "BP_ExitDoor_NeighborFight_C" },
    { id = "FINALE-2",  act = 3, story_neighbor_only = true,  map_hint = "Final_Thing",        controller_hint = "BP_Kid_C" },
}

-- Protocol v2.0.0 operation contract table for future retail UE4 binding
M.ENDPOINTS = {
    ["sync.full"] = {
        route = "/api/lobbies/{id}/sync",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "since_rev", "state_hash" },
        candidate_hook_ids = { "human_get_actors_in_slots" },
        reconcile_policy = "drop_stale_rev_and_request_full_on_gap_or_hash_mismatch",
        binding_status = "unverified_stub",
    },
    ["items.pickup"] = {
        route = "/api/lobbies/{id}/items",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "item_id", "expected_rev", "request_id" },
        candidate_hook_ids = { "flat_component_set_mode", "human_pickup", "human_get_holding_item", "key_universal_class" },
        reconcile_policy = "derive_actor_visibility_and_attachment_solely_from_canonical_item_state",
        binding_status = "unverified_stub",
    },
    ["world.unlock"] = {
        route = "/api/lobbies/{id}/world",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "object_id", "op", "item_id", "request_id" },
        candidate_hook_ids = { "lock_red_open" },
        reconcile_policy = "apply_host_authoritative_door_lock_route_state_never_relock_completed",
        binding_status = "unverified_stub",
    },
    ["cutscene.trigger"] = {
        route = "/api/lobbies/{id}/cutscene",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "boundary_id", "transition_id", "epoch" },
        candidate_hook_ids = {
            "human_play_cutscene", "act1_set_cutscene", "act1_basement_play_cutscene",
            "act2_exit_overlap", "teleport_scene_load_level",
        },
        reconcile_policy = "gate_sequence_by_host_transition_id_and_epoch_restore_input_camera_audio",
        binding_status = "unverified_stub",
    },
    ["cutscene.ack"] = {
        route = "/api/lobbies/{id}/cutscene",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "transition_id", "epoch" },
        candidate_hook_ids = { "act2_finish_basement" },
        reconcile_policy = "reject_stale_epoch_and_queue_late_joiners_until_safe_spawn",
        binding_status = "unverified_stub",
    },
    ["water.enter"] = {
        route = "/api/lobbies/{id}/water",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "water_zone" },
        candidate_hook_ids = { "water_cube_set_underwater", "human_set_underwater", "water_begin_overlap" },
        reconcile_policy = "strictly_local_player_only_postprocess_never_apply_for_remote_pawn",
        binding_status = "unverified_stub",
    },
    ["water.exit"] = {
        route = "/api/lobbies/{id}/water",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "water_zone" },
        candidate_hook_ids = { "human_is_underwater", "water_end_overlap" },
        reconcile_policy = "clear_local_postprocess_on_exit_catch_force_death_respawn_and_travel",
        binding_status = "unverified_stub",
    },
    ["cart.add"] = {
        route = "/api/lobbies/{id}/cart",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "item_id" },
        candidate_hook_ids = { "supermarket_cart_spline_class" },
        reconcile_policy = "render_cart_contents_from_canonical_slots_not_unreliable_physics_overlap",
        binding_status = "unverified_stub",
    },
    ["cart.checkout"] = {
        route = "/api/lobbies/{id}/cart",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op" },
        candidate_hook_ids = { "supermarket_cashbox_class" },
        reconcile_policy = "validate_checkout_against_canonical_cart_slots_and_sync_reset",
        binding_status = "unverified_stub",
    },
    ["neighbor.catch"] = {
        route = "/api/lobbies/{id}/neighbor",
        method = "POST",
        authority = "host_only",
        required_fields = { "token", "op", "target_player_id" },
        candidate_hook_ids = { "sosed_catch" },
        reconcile_policy = "deduplicate_dual_neighbor_catch_and_suspend_second_neighbor_in_story",
        binding_status = "unverified_stub",
    },
    ["recovery.request"] = {
        route = "/api/lobbies/{id}/recovery",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "request_id" },
        candidate_hook_ids = { "human_on_neighbor_catch", "human_die" },
        reconcile_policy = "requester_only_personal_catch_monotonic_request_id_defer_during_transition",
        binding_status = "unverified_stub",
    },
    ["recovery.ack"] = {
        route = "/api/lobbies/{id}/recovery",
        method = "POST",
        authority = "authenticated_member",
        required_fields = { "token", "op", "ticket_serial" },
        candidate_hook_ids = { "human_on_catch_player", "human_on_free_catch_player", "human_refresh" },
        reconcile_policy = "ack_only_after_personal_respawn_and_input_restoration_keep_shared_world",
        binding_status = "unverified_stub",
    },
    ["diagnostics.query"] = {
        route = "/api/lobbies/{id}/diagnostics",
        method = "GET",
        authority = "authenticated_member",
        required_fields = { "token" },
        candidate_hook_ids = {},
        reconcile_policy = "correlate_probe_jsonl_with_server_events_by_session_act_transition_rev",
        binding_status = "unverified_stub",
    },
}

function M.create_state(opts)
    local cfg = type(opts) == "table" and opts or {}
    return {
        protocol_version = M.PROTOCOL_VERSION,
        adapter_mode = M.ADAPTER_MODE,
        read_only = true,
        session_id = cfg.session_id or "lab-session",
        lobby_id = cfg.lobby_id,
        player_id = cfg.player_id or "local",
        member_gen = type(cfg.member_gen) == "number" and math.floor(cfg.member_gen) or 1,
        local_state_rev = 0,
        local_state_hash = nil,
        local_epoch = 0,
        force_death_seq = 0,
        pending_force_death_req = nil,
        items = {},
        players = {},
        cart = {},
        active_transition = nil,
    }
end

-- Monotonic state_rev & state_hash guard for incoming /sync envelopes
function M.evaluate_sync_envelope(state, envelope)
    if type(state) ~= "table" or type(envelope) ~= "table" then
        return { action = "invalid_envelope", reason = "missing_state_or_envelope" }
    end

    local srv_rev = envelope.state_rev
    if not is_finite_nonneg(srv_rev) then
        return { action = "invalid_envelope", reason = "invalid_state_rev" }
    end

    -- Reject non-finite or stale epoch even if revision looks equal or higher
    if envelope.epoch ~= nil then
        if not is_finite_nonneg(envelope.epoch) then
            return { action = "invalid_envelope", reason = "invalid_epoch" }
        end
        if math.floor(envelope.epoch) < state.local_epoch then
            return {
                action = "drop_stale",
                mismatch_type = "state_hash_or_rev_mismatch",
                reason = "stale_epoch",
                client_rev = state.local_state_rev,
                server_rev = srv_rev,
            }
        end
    end

    -- Reject stale out-of-order responses
    if srv_rev < state.local_state_rev then
        return {
            action = "drop_stale",
            mismatch_type = "state_hash_or_rev_mismatch",
            reason = "stale_state_rev",
            client_rev = state.local_state_rev,
            server_rev = srv_rev,
        }
    end

    -- Detect hash mismatch on same revision
    if srv_rev == state.local_state_rev
        and state.local_state_hash ~= nil
        and envelope.state_hash ~= nil
        and envelope.state_hash ~= state.local_state_hash then
        return {
            action = "request_full_resync",
            mismatch_type = "state_hash_or_rev_mismatch",
            reason = "state_hash_diverged_at_same_rev",
            client_rev = state.local_state_rev,
            server_rev = srv_rev,
            expected_hash = envelope.state_hash,
            actual_hash = state.local_state_hash,
        }
    end

    -- Clean noop when revision and hash already match
    if envelope.mode == "noop" and srv_rev == state.local_state_rev then
        return {
            action = "noop",
            mode = "noop",
            state_rev = state.local_state_rev,
            state_hash = state.local_state_hash,
            epoch = state.local_epoch,
        }
    end

    -- Verify contiguous delta chain; request full snapshot on gap
    if envelope.mode == "delta" and srv_rev > state.local_state_rev then
        local events = type(envelope.events) == "table" and envelope.events or {}
        if #events == 0 then
            return {
                action = "request_full_resync",
                mismatch_type = "state_hash_or_rev_mismatch",
                reason = "empty_delta_for_higher_rev",
                client_rev = state.local_state_rev,
                server_rev = srv_rev,
            }
        end
        local expected_next = state.local_state_rev + 1
        for _, evt in ipairs(events) do
            if evt.rev ~= expected_next then
                return {
                    action = "request_full_resync",
                    mismatch_type = "state_hash_or_rev_mismatch",
                    reason = "delta_revision_gap",
                    client_rev = state.local_state_rev,
                    server_rev = srv_rev,
                }
            end
            expected_next = expected_next + 1
        end
        if expected_next - 1 ~= srv_rev then
            return {
                action = "request_full_resync",
                mismatch_type = "state_hash_or_rev_mismatch",
                reason = "delta_tail_mismatch",
                client_rev = state.local_state_rev,
                server_rev = srv_rev,
            }
        end
    end

    -- Apply accepted full snapshot or contiguous delta metadata
    state.local_state_rev = srv_rev
    if envelope.state_hash ~= nil then
        state.local_state_hash = envelope.state_hash
    end
    if type(envelope.epoch) == "number" then
        state.local_epoch = math.floor(envelope.epoch)
    end

    local snap = envelope.snapshot
    if type(snap) == "table" then
        if type(snap.items) == "table" then state.items = snap.items end
        if type(snap.players) == "table" then state.players = snap.players end
        if type(snap.cart) == "table" then state.cart = snap.cart end
        if type(snap.cutscene) == "table" then state.active_transition = snap.cutscene.active end
    end

    return {
        action = "applied",
        mode = envelope.mode or "full",
        state_rev = state.local_state_rev,
        state_hash = state.local_state_hash,
        epoch = state.local_epoch,
    }
end

local function match_observed_item(canonical_id, canonical_item, observed_items)
    local id_low = string.lower(tostring(canonical_id or ""))
    local want_red_key = string.find(id_low, "red_key", 1, true) ~= nil
        or string.find(id_low, "key_red", 1, true) ~= nil

    local uncoded_fallback = nil
    for _, obs in ipairs(observed_items or {}) do
        if obs.item_id == canonical_id or obs.name == canonical_id then
            return obs
        end
        if want_red_key and obs.class == "BP_Key_Universal_C" then
            if type(obs.code) == "string" and string.find(string.lower(obs.code), "red", 1, true) then
                return obs
            end
            if canonical_item and canonical_item.code and obs.code == canonical_item.code then
                return obs
            end
            if obs.code == nil and uncoded_fallback == nil then
                uncoded_fallback = obs
            end
        end
    end
    return uncoded_fallback
end

-- Compare observed UE4 items against canonical server items to catch Act 1 Red Key mismatches.
function M.detect_item_visibility_mismatch(observed_items, canonical_items)
    local mismatches = {}
    if type(canonical_items) ~= "table" then
        return mismatches
    end

    local keys = {}
    for k, _ in pairs(canonical_items) do
        keys[#keys + 1] = k
    end
    table.sort(keys, function(a, b) return tostring(a) < tostring(b) end)

    for _, item_id in ipairs(keys) do
        local canon = canonical_items[item_id]
        if type(canon) == "table" then
            local expected_in_world
            if canon.visible_in_world ~= nil then
                expected_in_world = canon.visible_in_world == true
            elseif canon.state ~= nil then
                expected_in_world = (canon.state == "world" or canon.state == "placed")
            elseif canon.visible ~= nil then
                expected_in_world = canon.visible == true
            else
                expected_in_world = false
            end
            local item_rev = canon.revision
            if item_rev == nil then
                item_rev = canon.rev
            end
            local obs = match_observed_item(item_id, canon, observed_items)
            if expected_in_world then
                if obs == nil then
                    mismatches[#mismatches + 1] = {
                        mismatch_type = "item_visibility_mismatch",
                        item_id = tostring(item_id),
                        expected_visibility = "visible",
                        actual_visibility = "missing",
                        reason = "canonical_world_item_missing_in_client_scene",
                        state = canon.state,
                        state_rev = item_rev,
                    }
                elseif obs.hidden == true or obs.visible == false or obs.flat_mode == "FM_Inventory" then
                    mismatches[#mismatches + 1] = {
                        mismatch_type = "item_visibility_mismatch",
                        item_id = tostring(item_id),
                        expected_visibility = "visible",
                        actual_visibility = "hidden",
                        reason = obs.flat_mode == "FM_Inventory"
                            and "client_flat_mode_stuck_in_inventory"
                            or "client_actor_hidden_in_game",
                        state = canon.state,
                        state_rev = item_rev,
                    }
                end
            else
                if obs ~= nil and obs.hidden == false and obs.attached ~= true then
                    mismatches[#mismatches + 1] = {
                        mismatch_type = "item_visibility_mismatch",
                        item_id = tostring(item_id),
                        expected_visibility = "hidden",
                        actual_visibility = "visible",
                        reason = "client_still_renders_carried_or_consumed_item_in_world",
                        state = canon.state,
                        state_rev = item_rev,
                    }
                end
            end
        end
    end

    return mismatches
end

-- Compare a separately observed local camera effect with canonical water state.
function M.detect_water_scope_leak(observed_water, canonical_players, local_player_id)
    if type(observed_water) ~= "table" or type(canonical_players) ~= "table" then
        return nil
    end
    local local_canon = canonical_players[local_player_id]
    if type(local_canon) ~= "table" then
        return nil
    end

    local local_should_wobble = (local_canon.in_water == true) or (local_canon.water_wobble == true)
    local observed_camera_wobble = observed_water.local_camera_wobble == true

    if observed_camera_wobble and local_canon.in_water == false and not local_should_wobble then
        local peer_in_water = false
        for pid, pstate in pairs(canonical_players) do
            if pid ~= local_player_id and type(pstate) == "table" and pstate.in_water == true then
                peer_in_water = true
                break
            end
        end
        return {
            mismatch_type = "water_effect_leak",
            player_id = tostring(local_player_id),
            in_water = false,
            water_wobble = true,
            reason = peer_in_water
                and "local_camera_wobble_while_peer_in_water"
                or "local_camera_wobble_without_water_entry",
        }
    end
    return nil
end

-- Detect Fear Supermarket cart item count divergence between observed UE4 scene and canonical cart.
function M.detect_cart_mismatch(observed_cart, canonical_cart)
    if type(observed_cart) ~= "table" or type(canonical_cart) ~= "table" then
        return nil
    end
    local expected_count = type(canonical_cart.slots) == "table" and #canonical_cart.slots or nil
    if expected_count == nil then
        return nil
    end
    local actual_count = observed_cart.cashbox_purchases
    if type(actual_count) == "number" and actual_count == actual_count and actual_count ~= expected_count then
        return {
            mismatch_type = "supermarket_cart_mismatch",
            cart_count = actual_count,
            expected_cart_count = expected_count,
            reason = "observed_cart_item_count_diverges_from_canonical_slots",
        }
    end
    return nil
end

-- Build idempotent Force Death recovery request (monotonic request_id per (player_id, member_gen)).
function M.build_force_death_request(state, opts)
    local cfg = type(opts) == "table" and opts or {}
    if cfg.member_gen ~= nil and is_finite_pos_int(cfg.member_gen) and cfg.member_gen ~= state.member_gen then
        state.member_gen = cfg.member_gen
        state.force_death_seq = 0
        state.pending_force_death_req = nil
    end

    local req_id
    if cfg.retry == true and state.pending_force_death_req ~= nil then
        req_id = state.pending_force_death_req
    else
        state.force_death_seq = state.force_death_seq + 1
        req_id = state.force_death_seq
        state.pending_force_death_req = req_id
    end

    return {
        route = "/api/lobbies/{id}/recovery",
        method = "POST",
        binding_status = "unverified_stub",
        read_only = true,
        payload = {
            op = "request",
            player_id = state.player_id,
            member_gen = state.member_gen,
            request_id = req_id,
        },
    }
end

function M.clear_pending_force_death(state)
    if type(state) == "table" then
        state.pending_force_death_req = nil
    end
end

-- Cross-reference live read-only hook discovery against required v2.0.0 adapter bindings.
function M.build_hook_binding_plan(discovery_report)
    local by_id = {}
    if type(discovery_report) == "table" and type(discovery_report.results) == "table" then
        for _, res in ipairs(discovery_report.results) do
            by_id[res.id] = res
        end
    end

    local ops = {}
    local op_names = {}
    for op_name, _ in pairs(M.ENDPOINTS) do
        op_names[#op_names + 1] = op_name
    end
    table.sort(op_names)

    local total_ops = 0
    local ops_with_resolved_candidate = 0

    for _, op_name in ipairs(op_names) do
        local spec = M.ENDPOINTS[op_name]
        total_ops = total_ops + 1
        local resolved_hooks = {}
        local unresolved_hooks = {}
        for _, hid in ipairs(spec.candidate_hook_ids or {}) do
            local found = by_id[hid]
            if found and found.outcome == "resolved" then
                resolved_hooks[#resolved_hooks + 1] = hid
            else
                unresolved_hooks[#unresolved_hooks + 1] = hid
            end
        end
        if #resolved_hooks > 0 then
            ops_with_resolved_candidate = ops_with_resolved_candidate + 1
        end
        ops[#ops + 1] = {
            op = op_name,
            route = spec.route,
            authority = spec.authority,
            resolved_candidates = resolved_hooks,
            unresolved_candidates = unresolved_hooks,
            binding_status = spec.binding_status,
            ready_for_live_bind = false, -- Always false until interactive retail runtime verification
        }
    end

    return {
        protocol_version = M.PROTOCOL_VERSION,
        adapter_mode = M.ADAPTER_MODE,
        total_operations = total_ops,
        operations_with_resolved_candidate = ops_with_resolved_candidate,
        ready_for_live_bind = false,
        operations = ops,
    }
end

return M
