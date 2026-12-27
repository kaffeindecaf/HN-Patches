-- Kaffeins Patches: Original read-only UE4 candidate hook discovery module
-- Uses StaticFindObject strictly for metadata inspection.
-- NEVER invokes candidate UFunctions and NEVER installs mutating hooks in read-only mode.

local M = {}

-- Safety invariant: live hook installation/invocation is disabled in the read-only probe.
M.ALLOW_LIVE_HOOKS = false

-- Candidate paths grounded in read-only inspection of Steam build 4340169 (UE 4.20.2).
-- Resolution ONLY confirms a reflected UObject path exists; callable signatures remain unverified
-- until interactively traced on the target retail build.
M.CANDIDATES = {
    -- Catch & Force Death recovery candidates
    {
        id = "human_on_neighbor_catch",
        category = "catch_recovery",
        path = "/Game/Player/BP_Human.BP_Human_C:OnNeighborCatchPlayer",
        purpose = "Observe personal Neighbor catch notification on player pawn",
        sync_contract_op = "recovery.request",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "sosed_catch",
        category = "catch_recovery",
        path = "/Game/Sosed/BP_Sosed.BP_Sosed_C:Catch",
        purpose = "Observe Neighbor AI catch trigger and whether it is player-scoped",
        sync_contract_op = "neighbor.catch",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "human_die",
        category = "catch_recovery",
        path = "/Script/HelloNeighbor.Human:Die",
        purpose = "Candidate native death/respawn entry point for Force Death investigation",
        sync_contract_op = "recovery.request",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "human_on_catch_player",
        category = "catch_recovery",
        path = "/Script/HelloNeighbor.Human:OnCatchPlayer",
        purpose = "Candidate native catch delegate/callback notification",
        sync_contract_op = "recovery.ack",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "human_on_free_catch_player",
        category = "catch_recovery",
        path = "/Script/HelloNeighbor.Human:OnFreeCatchPlayer",
        purpose = "Candidate native catch completion/release notification",
        sync_contract_op = "recovery.ack",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "human_refresh",
        category = "catch_recovery",
        path = "/Script/HelloNeighbor.Human:Refresh",
        purpose = "Candidate player state refresh/respawn reset point",
        sync_contract_op = "recovery.ack",
        mutates_if_called = true,
        verified_runtime = false,
    },

    -- Water & Underwater post-process candidates
    {
        id = "water_cube_set_underwater",
        category = "water_postprocess",
        path = "/Game/Objects/BP_Objects/BP_WaterCube.BP_WaterCube_C:SetUnderWater",
        purpose = "Investigate unguarded local-player FindHuman/SetUnderWater global wobble leak",
        sync_contract_op = "water.enter",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "human_set_underwater",
        category = "water_postprocess",
        path = "/Script/HelloNeighbor.Human:SetUnderWater",
        purpose = "Candidate native per-pawn underwater state setter to guard for local player only",
        sync_contract_op = "water.enter",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "human_is_underwater",
        category = "water_postprocess",
        path = "/Script/HelloNeighbor.Human:IsUnderWater",
        purpose = "Read-only underwater status query on player pawn",
        sync_contract_op = "water.exit",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "water_begin_overlap",
        category = "water_postprocess",
        path = "/Game/Objects/BP_Objects/BP_Water.BP_Water_C:OnWaterBeginOverlap",
        purpose = "Observe water volume entry overlap actor identity",
        sync_contract_op = "water.enter",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "water_end_overlap",
        category = "water_postprocess",
        path = "/Game/Objects/BP_Objects/BP_Water.BP_Water_C:OnWaterEndOverlap",
        purpose = "Observe water volume exit overlap actor identity",
        sync_contract_op = "water.exit",
        mutates_if_called = false,
        verified_runtime = false,
    },

    -- Act 1 Red Key / Item pickup, mode, visibility & lock candidates
    {
        id = "flat_component_set_mode",
        category = "items_keys",
        path = "/Script/HelloNeighbor.FlatComponent:SetMode",
        purpose = "Observe FlatActor EFlatMode transitions (including FM_Inventory hiding)",
        sync_contract_op = "items.pickup",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "human_pickup",
        category = "items_keys",
        path = "/Script/HelloNeighbor.Human:PickUp",
        purpose = "Observe key/item pickup entry point for authoritative conflict resolution",
        sync_contract_op = "items.pickup",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "human_get_holding_item",
        category = "items_keys",
        path = "/Script/HelloNeighbor.Human:GetHoldingItem",
        purpose = "Read-only query of currently held FlatActor",
        sync_contract_op = "items.pickup",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "human_get_actors_in_slots",
        category = "items_keys",
        path = "/Script/HelloNeighbor.Human:GetActorsInSlots",
        purpose = "Read-only query of inventory slot actors for Red Key visibility reconciliation",
        sync_contract_op = "sync.full",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "key_universal_class",
        category = "items_keys",
        path = "/Game/Objects/BP_Objects/BP_Key_Universal.BP_Key_Universal_C",
        purpose = "Verify Red Key Blueprint class load status across NeighborHouseContent streaming",
        sync_contract_op = "items.pickup",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "lock_red_open",
        category = "items_keys",
        path = "/Game/Objects/BP_Objects/BP_Lock_Red.BP_Lock_Red_C:Open",
        purpose = "Observe Act 1 red basement padlock unlock event",
        sync_contract_op = "world.unlock",
        mutates_if_called = true,
        verified_runtime = false,
    },

    -- Cutscene & transition barrier candidates
    {
        id = "human_play_cutscene",
        category = "cutscene_transition",
        path = "/Script/HelloNeighbor.Human:PlayCutScene",
        purpose = "Observe cutscene playback start/control lock per player",
        sync_contract_op = "cutscene.trigger",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "act1_set_cutscene",
        category = "cutscene_transition",
        path = "/Game/Objects/Act1/BP_Act1.BP_Act1_C:SetCutScene",
        purpose = "Observe Act 1 intro/transition cutscene trigger",
        sync_contract_op = "cutscene.trigger",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "act1_basement_play_cutscene",
        category = "cutscene_transition",
        path = "/Game/Objects/Act1/BP_Act1_Basement.BP_Act1_Basement_C:PlayCutScene",
        purpose = "Investigate reported first basement cutscene cutoff",
        sync_contract_op = "cutscene.trigger",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "act2_finish_basement",
        category = "cutscene_transition",
        path = "/Game/Objects/Act2/BP_Act2.BP_Act2_C:FinishBasement",
        purpose = "Observe Act 2 basement wake-up completion for late-join state parity",
        sync_contract_op = "cutscene.ack",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "act2_exit_overlap",
        category = "cutscene_transition",
        path = "/Game/Objects/Act2/BP_Act2FinishController.BP_Act2FinishController_C:OnExitTriggerOverlap",
        purpose = "Observe Act 2 enclosure exit trigger to prevent double transition",
        sync_contract_op = "cutscene.trigger",
        mutates_if_called = true,
        verified_runtime = false,
    },
    {
        id = "teleport_scene_load_level",
        category = "cutscene_transition",
        path = "/Game/Objects/BP_Objects/BP_TeleportScene.BP_TeleportScene_C:OnLoadLevel",
        purpose = "Observe level transition trigger for N-player barrier coordination",
        sync_contract_op = "cutscene.trigger",
        mutates_if_called = true,
        verified_runtime = false,
    },

    -- Fear Supermarket cart & checkout candidates
    {
        id = "supermarket_cashbox_class",
        category = "supermarket_cart",
        path = "/Game/FearRooms/FearSupermarket/BP_HumanCashBox.BP_HumanCashBox_C",
        purpose = "Observe Fear Supermarket checkout actor and PurchasesInCart evaluation",
        sync_contract_op = "cart.checkout",
        mutates_if_called = false,
        verified_runtime = false,
    },
    {
        id = "supermarket_cart_spline_class",
        category = "supermarket_cart",
        path = "/Game/Objects/BP_Objects/BP_CartSpline.BP_CartSpline_C",
        purpose = "Observe cart spline actor relative to canonical cart item slots",
        sync_contract_op = "cart.add",
        mutates_if_called = false,
        verified_runtime = false,
    },
}

local function safe_class_name(obj)
    local ok, cls = pcall(function()
        if type(obj.GetClass) == "function" then
            return obj:GetClass()
        end
        return nil
    end)
    if not ok or cls == nil then
        return nil
    end
    local ok_name, name = pcall(function()
        if type(cls.GetFName) == "function" then
            local fn = cls:GetFName()
            if type(fn) == "string" then return fn end
            if fn ~= nil and type(fn.ToString) == "function" then
                return fn:ToString()
            end
        end
        return nil
    end)
    if ok_name and type(name) == "string" and #name > 0 then
        return name
    end
    return nil
end

local function safe_function_flags(obj)
    local ok, flags = pcall(function()
        if type(obj.GetFunctionFlags) == "function" then
            return obj:GetFunctionFlags()
        end
        return nil
    end)
    if ok and type(flags) == "number" and flags == flags and flags ~= math.huge and flags ~= -math.huge then
        return math.floor(flags)
    end
    return nil
end

function M.assert_readonly_guard()
    return M.ALLOW_LIVE_HOOKS == false
end

function M.discover(api, candidates)
    local list = candidates or M.CANDIDATES
    if type(api) ~= "table" or type(api.StaticFindObject) ~= "function" then
        return {
            api_available = false,
            read_only = true,
            allow_live_hooks = M.ALLOW_LIVE_HOOKS,
            total = #list,
            resolved = 0,
            unresolved = 0,
            failed = 0,
            by_category = {},
            results = {},
        }
    end

    local resolved = 0
    local unresolved = 0
    local failed = 0
    local by_category = {}
    local results = {}

    for _, cand in ipairs(list) do
        local outcome = "lookup failed"
        local class_name = nil
        local func_flags = nil

        local ok, valid, obj = pcall(function()
            local found = api.StaticFindObject(cand.path)
            if found == nil then
                return false, nil
            end
            if type(found) == "table" or type(found) == "userdata" then
                local is_valid = false
                if type(found.IsValid) == "function" then
                    is_valid = found:IsValid() == true
                end
                return is_valid, found
            end
            return false, nil
        end)

        if ok then
            if valid then
                outcome = "resolved"
                resolved = resolved + 1
                class_name = safe_class_name(obj)
                func_flags = safe_function_flags(obj)
            else
                outcome = "unresolved"
                unresolved = unresolved + 1
            end
        else
            failed = failed + 1
        end

        local cat = cand.category or "uncategorized"
        if not by_category[cat] then
            by_category[cat] = { total = 0, resolved = 0, unresolved = 0, failed = 0 }
        end
        by_category[cat].total = by_category[cat].total + 1
        if outcome == "resolved" then
            by_category[cat].resolved = by_category[cat].resolved + 1
        elseif outcome == "unresolved" then
            by_category[cat].unresolved = by_category[cat].unresolved + 1
        else
            by_category[cat].failed = by_category[cat].failed + 1
        end

        results[#results + 1] = {
            id = cand.id,
            category = cat,
            path = cand.path,
            outcome = outcome,
            reflected_class = class_name,
            function_flags = func_flags,
            sync_contract_op = cand.sync_contract_op,
            mutates_if_called = cand.mutates_if_called == true,
            verified_runtime = false,
        }
    end

    return {
        api_available = true,
        read_only = true,
        allow_live_hooks = M.ALLOW_LIVE_HOOKS,
        total = #list,
        resolved = resolved,
        unresolved = unresolved,
        failed = failed,
        by_category = by_category,
        results = results,
    }
end

return M
