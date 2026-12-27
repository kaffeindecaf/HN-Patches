-- Kaffeins Patches: Mock UE4SS smoke & contract test suite for KaffeinsRetailProbe
-- Verifies:
-- 1) Keybind registration (F10/F11/F12) & game-thread-only dispatch (zero lookups off game thread).
-- 2) Read-only diagnostic snapshots across core, Red Key, water, supermarket cart, and cutscene actors.
-- 3) Strict read-only invariant (ZERO actor property mutations, ZERO candidate UFunction invocations).
-- 4) Candidate hook discovery + graceful handling when StaticFindObject or FindAllOf throws or is nil.
-- 5) Structured JSONL trace formatting, deterministic hashing, ring buffer bounds, and PII/secret redaction.
-- 6) Sync-contract adapter v2.0.0: monotonic rev/epoch guard, state_hash resync, Act 1 Red Key visibility
--    mismatch detection, per-player water leak detection, Fear Supermarket cart mismatch detection,
--    idempotent Force Death request sequencing, and hook-binding plan generation.

local logs = {}
local jsonl_lines = {}
local bindings = {}
local scheduled_queue = {}
local lookups = 0
local reflection_lookups = 0
local mutations = 0
local forbidden_calls = 0

local original_print = print
print = function(message)
    local text = tostring(message)
    logs[#logs + 1] = text
    local json_payload = string.match(text, "^%[KaffeinsRetailProbe%]%[JSONL%]%s*(.-)%s*$")
    if json_payload then
        jsonl_lines[#jsonl_lines + 1] = json_payload
    end
end

-- Wrap a mock UObject table so ANY write attempt fails loudly (proves strict read-only behavior).
local function readonly_uobject(fields)
    local backing = fields or {}
    local proxy = {}
    return setmetatable(proxy, {
        __index = function(_, k)
            local v = backing[k]
            if type(v) == "function" then
                return v
            end
            return v
        end,
        __newindex = function(_, k, _)
            mutations = mutations + 1
            error("FORBIDDEN MUTATION in read-only probe on key: " .. tostring(k))
        end,
    })
end

local function make_fname(name)
    return readonly_uobject({
        ToString = function() return name end,
    })
end

-- Mock UE4SS Globals
Key = { F9 = 0x78, F10 = 0x79, F11 = 0x7A, F12 = 0x7B }
ModifierKey = { CONTROL = 0x11, ALT = 0x12 }

function RegisterKeyBind(key, modifiers, action)
    assert(modifiers[1] == ModifierKey.CONTROL and modifiers[2] == ModifierKey.ALT, "Expected Ctrl+Alt")
    bindings[key] = action
end

function ExecuteInGameThread(action)
    scheduled_queue[#scheduled_queue + 1] = action
end

local mock_world = {}

function FindAllOf(class_name)
    lookups = lookups + 1
    if class_name == "BP_HumanController_C" then
        error("Simulated unavailable class")
    end
    return mock_world[class_name]
end

function StaticFindObject(path)
    reflection_lookups = reflection_lookups + 1
    if path:find("BP_Act2FinishController", 1, true) then
        error("Simulated StaticFindObject failure")
    end
    local resolved = path:find("OnNeighborCatchPlayer", 1, true) ~= nil
        or path:find("BP_WaterCube", 1, true) ~= nil
        or path:find("FlatComponent:SetMode", 1, true) ~= nil
        or path:find("BP_Key_Universal", 1, true) ~= nil
        or path:find("BP_Act1_Basement", 1, true) ~= nil
        or path:find("BP_HumanCashBox", 1, true) ~= nil
    local obj = {
        IsValid = function() return resolved end,
        GetClass = function()
            return readonly_uobject({
                GetFName = function() return make_fname("Function") end,
            })
        end,
        GetFunctionFlags = function() return 0x04020401 end,
        -- If probe ever tries to invoke the reflected object, count it as a forbidden call!
        Execute = function()
            forbidden_calls = forbidden_calls + 1
            error("FORBIDDEN: probe invoked candidate hook!")
        end,
    }
    return setmetatable(obj, {
        __call = function()
            forbidden_calls = forbidden_calls + 1
            error("FORBIDDEN: probe called candidate UObject directly!")
        end,
    })
end

-- Scenario 1: Act 1 world with 3 players, Neighbor, visible & hidden Red Key candidates, water leak
mock_world = {
    BP_WidgetStartMenu_C = {},
    BP_Act1_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Act1_1") end,
            bReplicates = true,
            bAlwaysRelevant = true,
        }),
    },
    BP_GameState_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_GameState_0") end,
            ConnectedPlayers = 3,
            MaxPlayers = 4,
            CurrentCutscene = "Act1_Basement_Intro",
            NumVotesToSkipCutscene = 1,
        }),
    },
    BP_Human_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Human_Host") end,
            IsLocallyControlled = function() return true end,
            bUnderWater = true,
            bHidePlayer = false,
            bDoubleJump = true,
            Role = 3,
            RemoteRole = 2,
            bReplicates = true,
            m_ActorSlots = { "slot1" },
            GetActorLocation = function() return { X = 120.4, Y = -45.6, Z = 88.2 } end,
        }),
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Human_Guest1") end,
            IsLocallyControlled = function() return false end,
            bUnderWater = true,
            bHidePlayer = false,
            Role = 2,
            RemoteRole = 3,
            bReplicates = true,
        }),
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Human_Guest2") end,
            IsLocallyControlled = function() return false end,
            bUnderWater = false,
            bHidePlayer = false,
            Role = 2,
            RemoteRole = 3,
            bReplicates = true,
        }),
    },
    BP_Sosed_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Sosed_0") end,
            State = "Chase",
            CharacterMovement = readonly_uobject({
                IsValid = function() return true end,
                MaxWalkSpeed = 480.0,
            }),
        }),
    },
    BP_Key_Universal_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Key_Universal_Red") end,
            Code = "Red",
            bHidden = true,
            bReplicates = false,
            FlatComponent = readonly_uobject({
                IsValid = function() return true end,
                Mode = "FM_Inventory",
                Type = "FT_Physic",
            }),
            GetActorLocation = function() return { X = 310.2, Y = 420.8, Z = 150.1 } end,
        }),
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Key_Universal_Yellow") end,
            Code = "Yellow",
            bHidden = false,
            bReplicates = false,
            FlatComponent = readonly_uobject({
                IsValid = function() return true end,
                Mode = "FM_World",
                Type = "FT_Physic",
            }),
        }),
    },
    BP_Lock_Red_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_Lock_Red_Basement") end,
            bHidden = false,
            IsOpen = false,
        }),
    },
    BP_WaterCube_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_WaterCube_Pool") end,
            IsUnderWater = true,
            IsDrainWater = false,
        }),
    },
    LevelSequenceActor = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("Act1_Sneaking_Master") end,
            SequencePlayer = readonly_uobject({
                IsValid = function() return true end,
                IsPlaying = function() return true end,
            }),
        }),
    },
    BP_TeleportScene_C = {
        readonly_uobject({
            IsValid = function() return true end,
            GetFName = function() return make_fname("BP_TeleportScene_Basement") end,
            NumCurrentPlayers = 2,
            NumRequiredPlayers = 3,
            LevelName = "Act1_Basement_Main",
        }),
    },
}

local script = "./probes/retail-loader/KaffeinsRetailProbe/Scripts/main.lua"
local probe = dofile(script)
assert(type(probe) == "table" and probe.loaded == true, "Probe should load cleanly")
assert(probe.read_only == true, "Probe must be read-only")
assert(probe.protocol_version == "2.0.0", "Probe must align with v2.0.0 protocol")
assert(bindings[Key.F10] ~= nil, "F10 binding missing")
assert(bindings[Key.F11] ~= nil, "F11 binding missing")
assert(bindings[Key.F12] ~= nil, "F12 binding missing")
assert(lookups == 0 and reflection_lookups == 0, "No UE4 lookups may happen before hotkey fires")

-- Trigger Ctrl+Alt+F10 -> must queue onto game thread, not run immediately
bindings[Key.F10]()
assert(#scheduled_queue == 1 and lookups == 0, "Must dispatch via ExecuteInGameThread")
local snap1 = scheduled_queue[1]()
assert(lookups > 20, "Expected expanded retail class snapshot lookups")
assert(reflection_lookups >= 20, "Expected expanded candidate hook lookups")
assert(mutations == 0, "Read-only probe mutated a mock UObject!")
assert(forbidden_calls == 0, "Read-only probe invoked a candidate hook!")

assert(snap1.summaries.inferred_act == "act1", "Expected act1 inference")
assert(snap1.summaries.players.human_count == 3, "Expected 3 players")
assert(snap1.summaries.players.connected_players == 3, "Expected 3 connected players in GameState")
assert(snap1.summaries.players.max_players == 4, "Expected max_players=4")
assert(snap1.summaries.red_key.universal_key_count == 2, "Expected 2 universal keys")
assert(snap1.summaries.red_key.hidden_key_count == 1, "Expected 1 hidden key")
assert(snap1.summaries.red_key.visible_key_count == 1, "Expected 1 visible key")
assert(snap1.summaries.red_key.red_code_matches == 1, "Expected 1 red code match")
assert(snap1.summaries.red_key.red_code_hidden == 1 and snap1.summaries.red_key.red_code_visible == 0, "Expected Red key specifically reported hidden")
assert(snap1.summaries.water.local_and_remote_underwater == true, "Expected simultaneous underwater pawn flags")
for _, line in ipairs(jsonl_lines) do
    assert(not line:find('"event_type":"water_effect_leak"', 1, true), "Pawn flags alone cannot identify a camera leak")
    assert(not line:find('"water_wobble"', 1, true), "Snapshot should not claim a camera reading")
end
assert(snap1.summaries.cutscene.playing_sequences == 1, "Expected 1 playing sequence")
assert(type(snap1.state_hash) == "string" and #snap1.state_hash == 18, "Expected 18-hex-char state_hash")
assert(snap1.state_hash ~= "000000000000000000", "Hash must be non-zero")
-- Determinism check: hashing the exact same table twice gives identical output
local h_check1 = probe.modules.trace.hash_table({ b = 2, a = 1 })
local h_check2 = probe.modules.trace.hash_table({ a = 1, b = 2 })
assert(h_check1 == h_check2 and #h_check1 == 18, "Hash must be key-order deterministic")

-- Verify classic human-readable markers are preserved
local combined_logs = table.concat(logs, "")
assert(combined_logs:find("Script loaded.", 1, true), "Missing Script loaded marker")
assert(combined_logs:find("Game-thread probe started.", 1, true), "Missing start marker")
assert(combined_logs:find("BP_Human_C: 3 non-default instance(s)", 1, true), "Missing BP_Human_C count")
assert(combined_logs:find("BP_HumanController_C: lookup failed", 1, true), "Missing failure handling marker")
assert(combined_logs:find("OnNeighborCatchPlayer: resolved", 1, true), "Missing resolved hook marker")
assert(combined_logs:find("BP_Sosed.BP_Sosed_C:Catch: unresolved", 1, true), "Missing unresolved hook marker")
assert(combined_logs:find("BP_Act2FinishController.BP_Act2FinishController_C:OnExitTriggerOverlap: lookup failed", 1, true), "Missing hook failure marker")
assert(combined_logs:find("Game-thread probe finished.", 1, true), "Missing finished marker")

-- Scenario 2: Ctrl+Alt+F11 diff probe after Red Key becomes visible & Supermarket cart appears
mock_world.BP_Key_Universal_C[1] = readonly_uobject({
    IsValid = function() return true end,
    GetFName = function() return make_fname("BP_Key_Universal_Red") end,
    Code = "Red",
    bHidden = false,
    bReplicates = false,
    FlatComponent = readonly_uobject({
        IsValid = function() return true end,
        Mode = "FM_World",
        Type = "FT_Physic",
    }),
})
mock_world.BP_CartSpline_C = {
    readonly_uobject({
        IsValid = function() return true end,
        GetFName = function() return make_fname("BP_CartSpline_0") end,
        Pos = 0.42,
        BlockMoving = false,
    }),
}
mock_world.BP_HumanCashBox_C = {
    readonly_uobject({
        IsValid = function() return true end,
        GetFName = function() return make_fname("BP_HumanCashBox_0") end,
        PurchasesInCart = 2,
        IsFinished = false,
    }),
}
mock_world.BP_Goods_1_C = {
    readonly_uobject({
        IsValid = function() return true end,
        GetFName = function() return make_fname("BP_Goods_1_A") end,
        bHidden = false,
    }),
}
bindings[Key.F11]()
local diff_res = scheduled_queue[2]()
assert(diff_res.has_previous == true, "Diff should have previous snapshot")
assert(diff_res.hash_changed == true, "Hash must change after key/cart mutation")
assert(diff_res.summary_changes.red_key ~= nil, "Red key summary diff expected")
assert(diff_res.summary_changes.cart ~= nil, "Cart summary diff expected")

-- Scenario 3: Ctrl+Alt+F12 hooks-only discovery
bindings[Key.F12]()
local hooks_res = scheduled_queue[3]()
assert(hooks_res.api_available == true and hooks_res.read_only == true and hooks_res.allow_live_hooks == false)
assert(hooks_res.resolved == 6, "Expected 6 resolved candidates in mock, got " .. tostring(hooks_res.resolved))
assert(hooks_res.failed == 1, "Expected 1 failed candidate in mock")
assert(probe.last_binding_plan.ready_for_live_bind == false, "Binding plan must stay unverified until retail test")
assert(probe.last_binding_plan.operations_with_resolved_candidate >= 5, "Expected resolved ops in binding plan")

-- Scenario 4: Sync-contract adapter unit tests (Red Key mismatch, Water leak, Cart mismatch, Rev/Hash, Force Death)
local adapter = probe.modules.sync_adapter
local trace_mod = probe.modules.trace
assert(#adapter.CAMPAIGN_BOUNDARIES == 15, "Must define all 15 CAMPAIGN-QA boundaries")

local astate = adapter.create_state({ session_id = "s-test", player_id = "p2", member_gen = 1 })

-- Apply full snapshot rev 5
local r1 = adapter.evaluate_sync_envelope(astate, {
    mode = "full",
    state_rev = 5,
    state_hash = "abc123",
    epoch = 2,
    snapshot = {
        items = {
            item_a1_red_key = { state = "world", visible = true, visible_in_world = true, revision = 5, code = "Red" },
        },
        players = {
            p1 = { in_water = true, water_wobble = true },
            p2 = { in_water = false, water_wobble = false },
            p3 = { in_water = false, water_wobble = false },
        },
        cart = {
            slots = { "goods_1", "goods_2", "goods_3", "goods_4" },
        },
    },
})
assert(r1.action == "applied" and astate.local_state_rev == 5)

-- Reject stale rev 4
local r_stale = adapter.evaluate_sync_envelope(astate, { mode = "delta", state_rev = 4, state_hash = "old", epoch = 2 })
assert(r_stale.action == "drop_stale" and r_stale.mismatch_type == "state_hash_or_rev_mismatch")

-- Reject non-finite state_rev and non-finite epoch
local r_inf = adapter.evaluate_sync_envelope(astate, { mode = "full", state_rev = math.huge, epoch = 2 })
assert(r_inf.action == "invalid_envelope" and r_inf.reason == "invalid_state_rev")
local r_bad_epoch = adapter.evaluate_sync_envelope(astate, { mode = "full", state_rev = 6, epoch = 0 / 0 })
assert(r_bad_epoch.action == "invalid_envelope" and r_bad_epoch.reason == "invalid_epoch")

-- Reject stale epoch 1 even at higher rev
local r_epoch = adapter.evaluate_sync_envelope(astate, { mode = "full", state_rev = 9, state_hash = "old", epoch = 1 })
assert(r_epoch.action == "drop_stale" and r_epoch.reason == "stale_epoch")

-- Detect hash divergence at same rev 5 -> must request full resync
local r_hash = adapter.evaluate_sync_envelope(astate, { mode = "noop", state_rev = 5, state_hash = "DIFFERENT", epoch = 2 })
assert(r_hash.action == "request_full_resync" and r_hash.mismatch_type == "state_hash_or_rev_mismatch")

-- Clean noop when rev & hash match
local r_noop = adapter.evaluate_sync_envelope(astate, { mode = "noop", state_rev = 5, state_hash = "abc123", epoch = 2 })
assert(r_noop.action == "noop")

-- Detect delta revision gap (rev 5 -> rev 8 missing rev 6)
local r_gap = adapter.evaluate_sync_envelope(astate, {
    mode = "delta",
    state_rev = 8,
    state_hash = "def456",
    epoch = 2,
    events = { { rev = 7 }, { rev = 8 } },
})
assert(r_gap.action == "request_full_resync" and r_gap.reason == "delta_revision_gap")

-- Contiguous delta rev 6 -> applied cleanly
local r_delta = adapter.evaluate_sync_envelope(astate, {
    mode = "delta",
    state_rev = 6,
    state_hash = "rev6hash",
    epoch = 2,
    events = { { rev = 6 } },
})
assert(r_delta.action == "applied" and astate.local_state_rev == 6)

-- Red Key mismatch detection: snap1 had BP_Key_Universal_Red hidden with FM_Inventory while server says visible world!
local rk_mismatches = adapter.detect_item_visibility_mismatch(snap1.summaries.red_key.items, astate.items)
assert(#rk_mismatches == 1, "Expected 1 Red Key visibility mismatch")
assert(rk_mismatches[1].mismatch_type == "item_visibility_mismatch")
assert(rk_mismatches[1].reason == "client_flat_mode_stuck_in_inventory")
assert(rk_mismatches[1].state_rev == 5, "Expected state_rev propagated from canonical revision field")
-- Emit the detected mismatch as a JSONL event so Python test can feed it to diagnostics_export.py!
probe.tracer:emit("item_visibility_mismatch", {
    category = "items",
    item_id = rk_mismatches[1].item_id,
    expected_visibility = rk_mismatches[1].expected_visibility,
    actual_visibility = rk_mismatches[1].actual_visibility,
    reason = rk_mismatches[1].reason,
    state_rev = rk_mismatches[1].state_rev,
})

-- Regression (#27): real SyncEngine ItemRecord.to_dict() for carried item has
-- state="carried", visible=true, visible_in_world=false, revision=7 -> hidden+FM_Inventory must NOT false-positive!
local rk_carried_ok = adapter.detect_item_visibility_mismatch(
    snap1.summaries.red_key.items,
    {
        item_a1_red_key = {
            state = "carried",
            visible = true,
            visible_in_world = false,
            revision = 7,
            code = "Red",
        },
    }
)
assert(#rk_carried_ok == 0, "Carried item (visible=true, visible_in_world=false) hidden in FM_Inventory must not false-positive")

-- Red Key missing entirely (e.g. unstreamed NeighborHouseContent.umap)
local rk_missing = adapter.detect_item_visibility_mismatch({}, astate.items)
assert(#rk_missing == 1 and rk_missing[1].actual_visibility == "missing" and rk_missing[1].state_rev == 5)

-- Red Key visible unattached in world when server says carried (visible=true, visible_in_world=false) -> must flag reverse mismatch
local rk_reverse = adapter.detect_item_visibility_mismatch(
    probe.last_snapshot.summaries.red_key.items,
    { item_a1_red_key = { state = "carried", visible = true, visible_in_world = false, revision = 7, code = "Red" } }
)
assert(#rk_reverse == 1 and rk_reverse[1].actual_visibility == "visible" and rk_reverse[1].state_rev == 7)

-- Pawn flags do not measure the effect. Use an explicit camera observation in this fixture.
assert(adapter.detect_water_scope_leak(snap1.summaries.water, astate.players, "p2") == nil)
local w_leak = adapter.detect_water_scope_leak({ local_camera_wobble = true }, astate.players, "p2")
assert(w_leak ~= nil and w_leak.mismatch_type == "water_effect_leak")
assert(w_leak.reason == "local_camera_wobble_while_peer_in_water")
probe.tracer:emit(w_leak.mismatch_type, {
    category = "water",
    in_water = w_leak.in_water,
    water_wobble = w_leak.water_wobble,
    reason = w_leak.reason,
})

-- Supermarket cart mismatch: server has 4 slots, probe observed PurchasesInCart=2
assert(adapter.detect_cart_mismatch({ goods_visible = 2 }, astate.cart) == nil)
local c_mismatch = adapter.detect_cart_mismatch(probe.last_snapshot.summaries.cart, astate.cart)
assert(c_mismatch ~= nil and c_mismatch.mismatch_type == "supermarket_cart_mismatch")
assert(c_mismatch.cart_count == 2 and c_mismatch.expected_cart_count == 4)
probe.tracer:emit("supermarket_cart_mismatch", {
    category = "supermarket",
    cart_count = c_mismatch.cart_count,
    expected_cart_count = c_mismatch.expected_cart_count,
    reason = c_mismatch.reason,
})

-- Force Death idempotency & member_gen reset
local fd1 = adapter.build_force_death_request(astate)
local fd1_retry = adapter.build_force_death_request(astate, { retry = true })
assert(fd1.payload.request_id == 1 and fd1_retry.payload.request_id == 1, "Retry must reuse request_id")
assert(fd1.binding_status == "unverified_stub" and fd1.read_only == true)
adapter.clear_pending_force_death(astate)
local fd2 = adapter.build_force_death_request(astate)
assert(fd2.payload.request_id == 2, "Next request must increment request_id")
local fd_newgen = adapter.build_force_death_request(astate, { member_gen = 2 })
assert(fd_newgen.payload.member_gen == 2 and fd_newgen.payload.request_id == 1, "New member_gen resets seq")

-- Scenario 5: Privacy scrubbing & JSON edge cases (NaN, Inf, paths, SteamID, GUID, UE4CC, email, secrets, cycle)
local dirty = trace_mod.sanitize_string(
    "User C:\\Users\\alice\\Secret Dir\\file.exe 76561198012345678 192.168.1.10 alice@example.com "
    .. "12345678-1234-1234-1234-123456789abc UE4CC-Windows-ABCD1234 resume_token=TOPSECRET wrong_password=PASS123 "
    .. "OPENSSL_IA32CAP=SECRET_CAP_VAL openssl_ia32cap=:~0x20000000"
)
assert(not dirty:find("alice", 1, true), "Path/email leaked in sanitize_string")
assert(not dirty:find("76561198012345678", 1, true), "SteamID leaked")
assert(not dirty:find("192.168.1.10", 1, true), "IP leaked")
assert(not dirty:find("12345678-1234", 1, true), "GUID leaked")
assert(not dirty:find("UE4CC-Windows", 1, true), "Crash ID leaked")
assert(not dirty:find("TOPSECRET", 1, true), "resume_token leaked")
assert(not dirty:find("PASS123", 1, true), "wrong_password leaked")
assert(not dirty:find("SECRET_CAP_VAL", 1, true), "Uppercase OPENSSL_IA32CAP leaked")
assert(not dirty:find("0x20000000", 1, true), "Lowercase openssl_ia32cap leaked")

local cyc = { a = 1 }
cyc.self = cyc
local encoded_edge = trace_mod.json_encode({ nan_v = 0 / 0, inf_v = math.huge, cyc = cyc })
assert(encoded_edge:find('"nan_v":null', 1, true), "NaN must encode as null")
assert(encoded_edge:find('"inf_v":null', 1, true), "Inf must encode as null")
assert(encoded_edge:find('<cycle>', 1, true), "Cycle must encode safely")

-- Emit a trace event containing a sensitive key and path; verify sensitive key is dropped!
local rec, rec_json = probe.tracer:emit("privacy_check", {
    password = "MUST_NOT_APPEAR",
    resume_token = "TOKEN_MUST_NOT_APPEAR",
    reason = "checked C:\\Program Files (x86)\\Hello Neighbor\\file.pak",
})
assert(rec.password == nil and rec.resume_token == nil, "Sensitive keys must be dropped")
assert(not rec_json:find("MUST_NOT_APPEAR", 1, true), "Secret leaked into JSONL")
assert(not rec_json:find("Program Files", 1, true), "Absolute Windows path leaked into JSONL")

-- The first retail test should only enumerate the three menu candidates.
local lookups_before_menu = lookups
local reflection_before_menu = reflection_lookups
local scheduled_before_menu = #scheduled_queue
assert(bindings[Key.F9] ~= nil, "F9 menu binding missing")
bindings[Key.F9]()
assert(#scheduled_queue == scheduled_before_menu + 1 and lookups == lookups_before_menu,
    "Menu check must dispatch to the game thread")
scheduled_queue[#scheduled_queue]()
assert(lookups == lookups_before_menu + 3 and reflection_lookups == reflection_before_menu,
    "Menu check should only enumerate three UI-related classes")
assert(table.concat(logs, ""):find("Game-thread menu probe finished.", 1, true), "Missing menu probe marker")
assert(mutations == 0 and forbidden_calls == 0, "Menu check must preserve the read-only contract")

-- Scenario 6: Graceful missing optional StaticFindObject
StaticFindObject = nil
bindings[Key.F12]()
local no_sfo = scheduled_queue[#scheduled_queue]()
assert(no_sfo.api_available == false and no_sfo.resolved == 0)

-- Scenario 7: Graceful missing required FindAllOf API
FindAllOf = nil
local missing_res = dofile(script)
assert(type(missing_res) == "table" and missing_res.loaded == false and missing_res.reason == "missing_required_api")
assert(logs[#logs]:find("Required UE4SS Lua API is unavailable.", 1, true))

-- Final safety assertions
assert(mutations == 0, "Expected zero mutations across entire run")
assert(forbidden_calls == 0, "Expected zero forbidden candidate calls across entire run")
assert(#jsonl_lines >= 8, "Expected structured JSONL trace lines emitted")

-- Write clean JSONL summary to stdout so Python unittest can parse & cross-check with diagnostics_export.py
for _, line in ipairs(jsonl_lines) do
    io.write("JSONL_OUT:" .. line .. "\n")
end
io.write("MOCK_PROBE_TEST_PASSED count=" .. tostring(#jsonl_lines) .. "\n")
