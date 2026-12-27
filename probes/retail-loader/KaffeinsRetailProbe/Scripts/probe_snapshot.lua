-- Kaffeins Patches: Original read-only UE4 actor & property snapshot collector
-- Runs strictly on the UE4 game thread via ExecuteInGameThread.
-- NEVER mutates properties, NEVER spawns/destroys actors, NEVER invokes gameplay UFunctions.

local M = {}

M.MAX_INSTANCES_PER_CLASS = 16

-- Ordered class catalog: first 6 match original probe markers; remaining cover retail mismatch domains.
M.CORE_CLASSES = {
    -- Core / UI / Session / Players / Neighbor
    "BP_GameInstance_C",
    "BP_WidgetStartMenu_C",
    "BPW_StartGame_C",
    "BP_HumanController_C",
    "BP_Human_C",
    "BP_Sosed_C",
    "BP_GameMode_C",
    "BP_GameState_C",
    "BP_PlayerState_C",
    "BPW_MenuPause_C",
    "BP_SosedReplicatorComponent_C",
    -- Act 1 Red Key, Objective Items, Locks & Sync Components
    "BP_Key_Universal_C",
    "BP_KeyCar_C",
    "BP_Key_Card_C",
    "BP_Crowbar_C",
    "BP_lockpick_C",
    "BP_Lock_Red_C",
    "BP_Lock_Blue_C",
    "BP_Lock_Green_C",
    "BP_Lock_Yellow_C",
    "BP_FlatSyncComponent_C",
    "BP_LockSyncComponent_C",
    -- Doors & World Objects
    "Door_inward_C",
    "BP_PlatformDoor_C",
    "BP_DoorWater_C",
    "BP_DoorSyncComponent_C",
    -- Water & Underwater Volumes
    "BP_Water_C",
    "BP_WaterCube_C",
    -- Fear Supermarket Cart & Checkout
    "BP_CartSpline_C",
    "BP_HumanCashBox_C",
    "BP_Goods_1_C",
    "BP_Goods_2_C",
    "BP_Goods_3_C",
    "BP_Goods_4_C",
    "BP_Goods_5_C",
    -- Cutscenes, Transitions & Story Controllers
    "LevelSequenceActor",
    "BP_Act1_C",
    "BP_Act1_Basement_C",
    "BP_Act2_C",
    "BP_Act2FinishController_C",
    "BP_TeleportScene_C",
    "BP_ActionConfirmatorComponent_C",
    "BP_ApartmentsScriptController_C",
    "BP_BasementThing_C",
    "BP_Kid_C",
    "BP_Thing_C",
}

M.CLASS_GROUPS = {
    core = {
        "BP_GameInstance_C", "BP_WidgetStartMenu_C", "BPW_StartGame_C",
        "BP_HumanController_C", "BP_Human_C", "BP_Sosed_C",
        "BP_GameMode_C", "BP_GameState_C", "BP_PlayerState_C",
        "BPW_MenuPause_C", "BP_SosedReplicatorComponent_C",
    },
    items_keys = {
        "BP_Key_Universal_C", "BP_KeyCar_C", "BP_Key_Card_C", "BP_Crowbar_C",
        "BP_lockpick_C", "BP_Lock_Red_C", "BP_Lock_Blue_C", "BP_Lock_Green_C",
        "BP_Lock_Yellow_C", "BP_FlatSyncComponent_C", "BP_LockSyncComponent_C",
    },
    doors = {
        "Door_inward_C", "BP_PlatformDoor_C", "BP_DoorWater_C", "BP_DoorSyncComponent_C",
    },
    water = {
        "BP_Water_C", "BP_WaterCube_C",
    },
    supermarket = {
        "BP_CartSpline_C", "BP_HumanCashBox_C",
        "BP_Goods_1_C", "BP_Goods_2_C", "BP_Goods_3_C", "BP_Goods_4_C", "BP_Goods_5_C",
    },
    cutscene_transition = {
        "LevelSequenceActor", "BP_Act1_C", "BP_Act1_Basement_C", "BP_Act2_C",
        "BP_Act2FinishController_C", "BP_TeleportScene_C", "BP_ActionConfirmatorComponent_C",
        "BP_ApartmentsScriptController_C", "BP_BasementThing_C", "BP_Kid_C", "BP_Thing_C",
    },
}

-- Strict allowlist of pure read-only UObject getters (never setters or gameplay actions).
local SAFE_READONLY_GETTERS = {
    IsValid = true,
    GetFName = true,
    ToString = true,
    GetClass = true,
    IsHidden = true,
    IsLocallyControlled = true,
    IsLocalPlayer = true,
    IsUnderWater = true,
    GetActorLocation = true,
    K2_GetActorLocation = true,
    GetOwner = true,
    GetAttachParentActor = true,
    GetHoldingItem = true,
    IsPlaying = true,
    GetCurrentLevelName = true,
}

local function is_finite_number(n)
    return type(n) == "number" and n == n and n ~= math.huge and n ~= -math.huge
end

local function safe_is_valid(obj)
    if obj == nil then
        return false
    end
    if type(obj) ~= "table" and type(obj) ~= "userdata" then
        return false
    end
    local ok_fn, fn = pcall(function() return obj.IsValid end)
    if ok_fn and type(fn) == "function" then
        local ok, valid = pcall(fn, obj)
        return ok and valid == true
    end
    -- Plain Lua mock tables without IsValid are treated as valid in tests
    return true
end

local function safe_prop(obj, field)
    if not safe_is_valid(obj) then
        return nil
    end
    local ok, val = pcall(function() return obj[field] end)
    if not ok then
        return nil
    end
    return val
end

local function safe_call(obj, method)
    if not SAFE_READONLY_GETTERS[method] or not safe_is_valid(obj) then
        return nil
    end
    local ok_fn, fn = pcall(function() return obj[method] end)
    if not ok_fn or type(fn) ~= "function" then
        return nil
    end
    local ok, res = pcall(fn, obj)
    if not ok then
        return nil
    end
    return res
end

local function short_object_name(obj)
    if not safe_is_valid(obj) then
        return nil
    end
    local fname = safe_call(obj, "GetFName")
    if fname ~= nil then
        if type(fname) == "string" then
            return fname
        end
        local s = safe_call(fname, "ToString")
        if type(s) == "string" and #s > 0 then
            return s
        end
    end
    local name_prop = safe_prop(obj, "Name") or safe_prop(obj, "ObjectName")
    if type(name_prop) == "string" and #name_prop > 0 then
        return name_prop
    end
    return nil
end

local function safe_bool(val)
    if type(val) == "boolean" then
        return val
    end
    if type(val) == "number" then
        if val == 0 then
            return false
        elseif val == 1 then
            return true
        end
    end
    return nil
end

local function safe_int(val)
    if is_finite_number(val) then
        return math.floor(val + 0.5)
    end
    return nil
end

local function safe_location(obj)
    local loc = safe_call(obj, "K2_GetActorLocation")
        or safe_call(obj, "GetActorLocation")
        or safe_prop(obj, "Location")
    if type(loc) == "table" or type(loc) == "userdata" then
        local x = safe_int(safe_prop(loc, "X") or safe_prop(loc, "x"))
        local y = safe_int(safe_prop(loc, "Y") or safe_prop(loc, "y"))
        local z = safe_int(safe_prop(loc, "Z") or safe_prop(loc, "z"))
        if x ~= nil and y ~= nil and z ~= nil then
            return { x = x, y = y, z = z }
        end
    end
    return nil
end

local function safe_array_len(val)
    if type(val) == "table" then
        return #val
    end
    if type(val) == "userdata" then
        local ok, n = pcall(function() return #val end)
        if ok and is_finite_number(n) then
            return math.floor(n)
        end
    end
    return nil
end

local function is_key_or_item_class(class_name)
    return string.find(class_name, "BP_Key", 1, true) ~= nil
        or string.find(class_name, "BP_Lock_", 1, true) ~= nil
        or class_name == "BP_Crowbar_C"
        or class_name == "BP_lockpick_C"
        or string.find(class_name, "BP_Goods_", 1, true) ~= nil
end

function M.inspect_instance(class_name, obj, index)
    local valid = safe_is_valid(obj)
    local info = {
        index = index,
        class = class_name,
        valid = valid,
    }
    if not valid then
        return info
    end

    info.name = short_object_name(obj) or string.format("%s_%d", class_name, index)

    -- Universal replication / authority / visibility / owner metadata (read-only)
    local role = safe_prop(obj, "Role")
    if is_finite_number(role) or type(role) == "string" then
        info.role = role
    end
    local remote_role = safe_prop(obj, "RemoteRole")
    if is_finite_number(remote_role) or type(remote_role) == "string" then
        info.remote_role = remote_role
    end
    info.replicates = safe_bool(safe_prop(obj, "bReplicates"))
    info.always_relevant = safe_bool(safe_prop(obj, "bAlwaysRelevant"))
    info.only_relevant_to_owner = safe_bool(safe_prop(obj, "bOnlyRelevantToOwner"))
    info.net_use_owner_relevancy = safe_bool(safe_prop(obj, "bNetUseOwnerRelevancy"))

    local dormancy = safe_prop(obj, "NetDormancy")
    if is_finite_number(dormancy) or type(dormancy) == "string" then
        info.net_dormancy = dormancy
    end

    local hidden = safe_bool(safe_prop(obj, "bHidden"))
    if hidden == nil then
        hidden = safe_bool(safe_prop(obj, "bHiddenInGame"))
    end
    if hidden == nil then
        hidden = safe_bool(safe_call(obj, "IsHidden"))
    end
    info.hidden = hidden
    if hidden ~= nil then
        info.visible = not hidden
    end

    local owner_obj = safe_call(obj, "GetOwner") or safe_prop(obj, "Owner")
    if owner_obj ~= nil then
        info.owner = short_object_name(owner_obj) or "valid_owner"
    end

    local attach_parent = safe_call(obj, "GetAttachParentActor") or safe_prop(obj, "AttachParent")
    info.attached = attach_parent ~= nil and safe_is_valid(attach_parent)
    if info.attached then
        info.attach_parent = short_object_name(attach_parent) or "attached_parent"
    end

    info.location = safe_location(obj)

    -- Class-specific read-only fields
    if is_key_or_item_class(class_name) then
        local code = safe_prop(obj, "Code")
        if type(code) == "string" and #code > 0 then
            info.code = code
        end
        local flat_comp = safe_prop(obj, "FlatComponent")
        if flat_comp ~= nil and safe_is_valid(flat_comp) then
            local fmode = safe_prop(flat_comp, "Mode") or safe_prop(flat_comp, "m_eMode")
            local ftype = safe_prop(flat_comp, "Type") or safe_prop(flat_comp, "m_eType")
            if fmode ~= nil then info.flat_mode = tostring(fmode) end
            if ftype ~= nil then info.flat_type = tostring(ftype) end
        else
            local fmode = safe_prop(obj, "Mode")
            if fmode ~= nil then info.flat_mode = tostring(fmode) end
        end
        local root = safe_prop(obj, "RootComponent")
        if root ~= nil and safe_is_valid(root) then
            info.root_visible = safe_bool(safe_prop(root, "bVisible"))
            info.root_hidden_in_game = safe_bool(safe_prop(root, "bHiddenInGame"))
            if info.hidden == nil then
                if info.root_hidden_in_game ~= nil then
                    info.hidden = info.root_hidden_in_game
                    info.visible = not info.hidden
                elseif info.root_visible ~= nil then
                    info.hidden = not info.root_visible
                    info.visible = info.root_visible
                end
            end
        end
        local is_open = safe_bool(safe_prop(obj, "IsOpen") or safe_prop(obj, "bOpen"))
        if is_open ~= nil then
            info.is_open = is_open
        end
    elseif class_name == "BP_Human_C" then
        info.local_player = safe_bool(safe_call(obj, "IsLocallyControlled"))
        if info.local_player == nil then
            info.local_player = safe_bool(safe_call(obj, "IsLocalPlayer"))
        end
        local uw = safe_bool(safe_prop(obj, "bUnderWater"))
        if uw == nil then
            uw = safe_bool(safe_call(obj, "IsUnderWater"))
        end
        info.underwater = uw
        info.hide_player = safe_bool(safe_prop(obj, "bHidePlayer"))
        info.hide_inventory = safe_bool(safe_prop(obj, "bHideInventory"))
        info.double_jump = safe_bool(safe_prop(obj, "bDoubleJump"))
        info.invisibility = safe_bool(safe_prop(obj, "bInvisibility"))
        info.evade = safe_bool(safe_prop(obj, "bEvade"))
        local holding = safe_call(obj, "GetHoldingItem") or safe_prop(obj, "CurrentObject")
        if holding ~= nil and safe_is_valid(holding) then
            info.holding_item = short_object_name(holding) or "held_item"
        end
        local slots = safe_prop(obj, "m_ActorSlots") or safe_prop(obj, "ActorSlots")
        info.inventory_slot_count = safe_array_len(slots)
    elseif class_name == "BP_Sosed_C" then
        local ai_state = safe_prop(obj, "State") or safe_prop(obj, "m_eState")
        if ai_state ~= nil then info.ai_state = tostring(ai_state) end
        local move = safe_prop(obj, "CharacterMovement")
        if move ~= nil and safe_is_valid(move) then
            info.max_walk_speed = safe_int(safe_prop(move, "MaxWalkSpeed"))
        end
    elseif class_name == "BP_Water_C" or class_name == "BP_WaterCube_C" then
        info.is_underwater = safe_bool(safe_prop(obj, "IsUnderWater") or safe_prop(obj, "UnderWater"))
        info.is_drain_water = safe_bool(safe_prop(obj, "IsDrainWater"))
        info.freeze = safe_bool(safe_prop(obj, "bFreeze"))
        local ov = safe_prop(obj, "OverlapPlayer")
        if ov ~= nil then
            info.overlap_player = type(ov) == "boolean" and ov or short_object_name(ov)
        end
    elseif class_name == "BP_CartSpline_C" then
        local pos = safe_prop(obj, "Pos")
        if is_finite_number(pos) then
            info.cart_pos = math.floor(pos * 100 + 0.5) / 100
        end
        info.block_moving = safe_bool(safe_prop(obj, "BlockMoving"))
    elseif class_name == "BP_HumanCashBox_C" then
        local purchases = safe_prop(obj, "PurchasesInCart")
        if is_finite_number(purchases) then
            info.purchases_in_cart = math.floor(purchases)
        else
            info.purchases_in_cart = safe_array_len(purchases)
        end
        info.is_finished = safe_bool(safe_prop(obj, "IsFinished") or safe_prop(obj, "HumanFinishedSupermarket"))
    elseif class_name == "BP_GameState_C" then
        local cs = safe_prop(obj, "CurrentCutscene")
        if cs ~= nil then
            info.current_cutscene = type(cs) == "string" and cs or short_object_name(cs)
        end
        info.votes_to_skip = safe_int(safe_prop(obj, "NumVotesToSkipCutscene"))
        info.max_players = safe_int(safe_prop(obj, "MaxPlayers"))
        local conn = safe_prop(obj, "ConnectedPlayers") or safe_prop(obj, "PlayerArray")
        info.connected_players = is_finite_number(conn) and math.floor(conn) or safe_array_len(conn)
    elseif class_name == "LevelSequenceActor" then
        local sp = safe_prop(obj, "SequencePlayer")
        if sp ~= nil and safe_is_valid(sp) then
            info.is_playing = safe_bool(safe_call(sp, "IsPlaying") or safe_prop(sp, "IsPlaying"))
        else
            info.is_playing = safe_bool(safe_prop(obj, "IsPlaying"))
        end
    elseif class_name == "BP_TeleportScene_C" then
        info.num_current_players = safe_int(safe_prop(obj, "NumCurrentPlayers"))
        info.num_required_players = safe_int(safe_prop(obj, "NumRequiredPlayers"))
        local level_name = safe_prop(obj, "LevelName") or safe_prop(obj, "NameScene")
        if type(level_name) == "string" and #level_name > 0 then
            info.target_level = level_name
        end
    elseif class_name == "BP_ActionConfirmatorComponent_C" then
        info.all_confirmed = safe_bool(safe_prop(obj, "bAllConfirmed"))
        info.required_players = safe_int(safe_prop(obj, "RequiredPlayers"))
        info.confirmations = safe_array_len(safe_prop(obj, "Confirmations"))
    elseif class_name == "BP_Act2_C" then
        info.finish_basement = safe_bool(safe_prop(obj, "bFinishBasement"))
        info.need_load_scene = safe_bool(safe_prop(obj, "bNeedLoadScene"))
    elseif class_name == "Door_inward_C" or class_name == "BP_PlatformDoor_C" or class_name == "BP_DoorWater_C" then
        local dstate = safe_prop(obj, "State") or safe_prop(obj, "m_eState") or safe_prop(obj, "DoorState")
        if dstate ~= nil then info.door_state = tostring(dstate) end
        info.blocked = safe_bool(safe_prop(obj, "bBlock") or safe_prop(obj, "m_bBlock"))
    end

    return info
end

local function infer_act(counts)
    if (counts.BP_HumanCashBox_C or 0) > 0 or (counts.BP_CartSpline_C or 0) > 0 then
        return "fear_supermarket"
    end
    if (counts.BP_Kid_C or 0) > 0 or (counts.BP_Thing_C or 0) > 0 then
        return "finale"
    end
    if (counts.BP_Act1_Basement_C or 0) > 0 then
        return "act1_basement"
    end
    if (counts.BP_Act1_C or 0) > 0 then
        return "act1"
    end
    if (counts.BP_Act2_C or 0) > 0 or (counts.BP_Act2FinishController_C or 0) > 0 then
        return "act2"
    end
    if (counts.BP_ApartmentsScriptController_C or 0) > 0 or (counts.BP_BasementThing_C or 0) > 0 then
        return "act3"
    end
    if (counts.BP_WidgetStartMenu_C or 0) > 0 or (counts.BPW_StartGame_C or 0) > 0 then
        return "menu"
    end
    return "unknown"
end

function M.capture(api, options)
    local opts = type(options) == "table" and options or {}
    local classes = opts.classes or M.CORE_CLASSES
    local max_per_class = opts.max_instances_per_class or M.MAX_INSTANCES_PER_CLASS
    local hash_fn = opts.hash_fn

    local counts = {}
    local errors = {}
    local instances = {}

    for _, class_name in ipairs(classes) do
        local ok, objects = pcall(api.FindAllOf, class_name)
        if ok then
            local total = safe_array_len(objects) or 0
            counts[class_name] = total
            if total > 0 then
                local cap = math.min(total, max_per_class)
                local list = {}
                for i = 1, cap do
                    local ok_item, item = pcall(function() return objects[i] end)
                    list[#list + 1] = M.inspect_instance(class_name, ok_item and item or nil, i)
                end
                instances[class_name] = list
            end
        else
            counts[class_name] = -1
            errors[class_name] = "lookup failed"
        end
    end

    -- Build targeted retail mismatch summaries
    local red_key_items = {}
    local visible_keys = 0
    local hidden_keys = 0
    local red_code_keys = 0
    local red_code_visible = 0
    local red_code_hidden = 0
    for _, item in ipairs(instances.BP_Key_Universal_C or {}) do
        red_key_items[#red_key_items + 1] = item
        if item.hidden == true then
            hidden_keys = hidden_keys + 1
        elseif item.hidden == false then
            visible_keys = visible_keys + 1
        end
        if type(item.code) == "string" and string.find(string.lower(item.code), "red", 1, true) then
            red_code_keys = red_code_keys + 1
            if item.hidden == true then
                red_code_hidden = red_code_hidden + 1
            elseif item.hidden == false then
                red_code_visible = red_code_visible + 1
            end
        end
    end

    local water_players_uw = 0
    local local_uw = false
    local remote_uw = 0
    local hidden_players = 0
    for _, human in ipairs(instances.BP_Human_C or {}) do
        if human.underwater == true then
            water_players_uw = water_players_uw + 1
            if human.local_player == true then
                local_uw = true
            else
                remote_uw = remote_uw + 1
            end
        end
        if human.hide_player == true or human.hidden == true then
            hidden_players = hidden_players + 1
        end
    end

    local goods_total = 0
    local goods_visible = 0
    for idx = 1, 5 do
        local cname = "BP_Goods_" .. tostring(idx) .. "_C"
        local c = counts[cname] or 0
        if c > 0 then
            goods_total = goods_total + c
            for _, g in ipairs(instances[cname] or {}) do
                if g.hidden ~= true then
                    goods_visible = goods_visible + 1
                end
            end
        end
    end

    local cashbox_purchases = nil
    local cashbox_finished = false
    for _, cb in ipairs(instances.BP_HumanCashBox_C or {}) do
        if cb.purchases_in_cart ~= nil then
            cashbox_purchases = cb.purchases_in_cart
        end
        if cb.is_finished == true then
            cashbox_finished = true
        end
    end

    local playing_sequences = 0
    for _, seq_actor in ipairs(instances.LevelSequenceActor or {}) do
        if seq_actor.is_playing == true then
            playing_sequences = playing_sequences + 1
        end
    end

    local gs_cutscene = nil
    local gs_connected = nil
    local gs_max_players = nil
    for _, gs in ipairs(instances.BP_GameState_C or {}) do
        if gs.current_cutscene ~= nil then gs_cutscene = gs.current_cutscene end
        if gs.connected_players ~= nil then gs_connected = gs.connected_players end
        if gs.max_players ~= nil then gs_max_players = gs.max_players end
    end

    local summaries = {
        inferred_act = infer_act(counts),
        players = {
            human_count = math.max(0, counts.BP_Human_C or 0),
            controller_count = math.max(0, counts.BP_HumanController_C or 0),
            player_state_count = math.max(0, counts.BP_PlayerState_C or 0),
            sosed_count = math.max(0, counts.BP_Sosed_C or 0),
            connected_players = gs_connected,
            max_players = gs_max_players,
        },
        red_key = {
            universal_key_count = math.max(0, counts.BP_Key_Universal_C or 0),
            red_lock_count = math.max(0, counts.BP_Lock_Red_C or 0),
            visible_key_count = visible_keys,
            hidden_key_count = hidden_keys,
            red_code_matches = red_code_keys,
            red_code_visible = red_code_visible,
            red_code_hidden = red_code_hidden,
            flat_sync_count = math.max(0, counts.BP_FlatSyncComponent_C or 0),
            items = red_key_items,
        },
        water = {
            water_actor_count = math.max(0, counts.BP_Water_C or 0),
            water_cube_count = math.max(0, counts.BP_WaterCube_C or 0),
            players_underwater = water_players_uw,
            local_underwater = local_uw,
            remote_underwater = remote_uw,
            local_and_remote_underwater = (local_uw and remote_uw > 0),
        },
        cart = {
            cart_count = math.max(0, counts.BP_CartSpline_C or 0),
            cashbox_count = math.max(0, counts.BP_HumanCashBox_C or 0),
            goods_total = goods_total,
            goods_visible = goods_visible,
            cashbox_purchases = cashbox_purchases,
            cashbox_finished = cashbox_finished,
        },
        cutscene = {
            sequence_actor_count = math.max(0, counts.LevelSequenceActor or 0),
            playing_sequences = playing_sequences,
            game_state_cutscene = gs_cutscene,
            teleport_actor_count = math.max(0, counts.BP_TeleportScene_C or 0),
            confirmator_count = math.max(0, counts.BP_ActionConfirmatorComponent_C or 0),
            hidden_players = hidden_players,
        },
    }

    local state_hash = nil
    if type(hash_fn) == "function" then
        state_hash = hash_fn({ counts = counts, summaries = summaries })
    end

    return {
        read_only = true,
        counts = counts,
        errors = errors,
        instances = instances,
        summaries = summaries,
        state_hash = state_hash,
    }
end

function M.diff(prev, curr)
    if type(prev) ~= "table" or type(curr) ~= "table" then
        return {
            has_previous = false,
            hash_changed = true,
            count_changes = {},
            summary_changes = {},
        }
    end

    local count_changes = {}
    local seen = {}
    for k, v in pairs(curr.counts or {}) do
        seen[k] = true
        local old_v = prev.counts and prev.counts[k]
        if old_v ~= v then
            count_changes[k] = { before = old_v, after = v }
        end
    end
    for k, old_v in pairs(prev.counts or {}) do
        if not seen[k] then
            count_changes[k] = { before = old_v, after = nil }
        end
    end

    local summary_changes = {}
    local p_rk = prev.summaries and prev.summaries.red_key or {}
    local c_rk = curr.summaries and curr.summaries.red_key or {}
    if p_rk.universal_key_count ~= c_rk.universal_key_count
        or p_rk.visible_key_count ~= c_rk.visible_key_count
        or p_rk.hidden_key_count ~= c_rk.hidden_key_count then
        summary_changes.red_key = {
            before = {
                total = p_rk.universal_key_count,
                visible = p_rk.visible_key_count,
                hidden = p_rk.hidden_key_count,
            },
            after = {
                total = c_rk.universal_key_count,
                visible = c_rk.visible_key_count,
                hidden = c_rk.hidden_key_count,
            },
        }
    end

    local p_w = prev.summaries and prev.summaries.water or {}
    local c_w = curr.summaries and curr.summaries.water or {}
    if p_w.local_underwater ~= c_w.local_underwater
        or p_w.players_underwater ~= c_w.players_underwater then
        summary_changes.water = {
            before = { local_uw = p_w.local_underwater, total_uw = p_w.players_underwater },
            after = { local_uw = c_w.local_underwater, total_uw = c_w.players_underwater },
        }
    end

    local p_c = prev.summaries and prev.summaries.cart or {}
    local c_c = curr.summaries and curr.summaries.cart or {}
    if p_c.goods_visible ~= c_c.goods_visible
        or p_c.cashbox_purchases ~= c_c.cashbox_purchases
        or p_c.cashbox_finished ~= c_c.cashbox_finished then
        summary_changes.cart = {
            before = { visible = p_c.goods_visible, purchases = p_c.cashbox_purchases, finished = p_c.cashbox_finished },
            after = { visible = c_c.goods_visible, purchases = c_c.cashbox_purchases, finished = c_c.cashbox_finished },
        }
    end

    local p_cs = prev.summaries and prev.summaries.cutscene or {}
    local c_cs = curr.summaries and curr.summaries.cutscene or {}
    if p_cs.playing_sequences ~= c_cs.playing_sequences
        or p_cs.game_state_cutscene ~= c_cs.game_state_cutscene then
        summary_changes.cutscene = {
            before = { playing = p_cs.playing_sequences, current = p_cs.game_state_cutscene },
            after = { playing = c_cs.playing_sequences, current = c_cs.game_state_cutscene },
        }
    end

    return {
        has_previous = true,
        hash_changed = prev.state_hash ~= curr.state_hash,
        prev_hash = prev.state_hash,
        curr_hash = curr.state_hash,
        count_changes = count_changes,
        summary_changes = summary_changes,
    }
end

return M
