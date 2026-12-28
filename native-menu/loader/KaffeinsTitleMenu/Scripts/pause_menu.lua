-- Native pause settings for the retail campaign. Keep actions on the game thread.
local M = {}
local SETTINGS_SCREEN = 1
local PATCH_SCREEN = 255

function M.start(ui)
    local call, prop, valid = ui.method, ui.property, ui.valid
    local function plog(severity, component, message)
        if type(ui.log_event) == "function" then
            ui.log_event(severity, component, message)
        elseif type(ui.log) == "function" then
            ui.log("[" .. tostring(severity) .. "] [" .. tostring(component) .. "] " .. tostring(message))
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
    local function safe_call(component, fn, ...)
        local args = table.pack(...)
        if type(xpcall) == "function" then
            local ok, res = xpcall(function()
                return fn(table.unpack(args, 1, args.n))
            end, trace)
            if not ok then
                plog("CRASH", component, tostring(res))
                if type(ui.report) == "function" then ui.report(component, res) end
                return false, res
            end
            return true, res
        end
        local ok, res = pcall(fn, table.unpack(args, 1, args.n))
        if not ok then
            plog("CRASH", component, tostring(res))
            if type(ui.report) == "function" then ui.report(component, res) end
            return false, res
        end
        return true, res
    end
    local function yes(object, name, ...)
        local ok, value = call(object, name, ...)
        return ok and value == true
    end
    local function same(a, b)
        if not valid(a) or not valid(b) then return false end
        local ok, address = call(a, "GetAddress")
        local other, other_address = call(b, "GetAddress")
        return a == b or (ok and other and address ~= nil and address == other_address)
    end
    local function objects(name)
        local ok, list = pcall(FindAllOf, name)
        return ok and type(list) == "table" and list or {}
    end
    local function active_pause()
        if ui.paused and not ui.paused() then return end
        for _, widget in ipairs(objects("BPW_MenuPause_C")) do
            if yes(widget, "IsInViewport") and yes(widget, "IsVisible") then
                local ok, pc = call(widget, "GetOwningPlayer")
                if ok and yes(pc, "IsLocalPlayerController") then return widget, pc end
            end
        end
    end
    local function game_mode(pc)
        if not yes(pc, "IsLocalPlayerController") or not yes(pc, "HasAuthority") then return nil end
        local statics = ui.class_object("/Script/Engine.Default__GameplayStatics")
        local ok, mode = call(statics, "GetGameMode", pc)
        if ok and valid(mode) then return mode end
    end
    local function coop_info()
        if type(ui.coop_state) ~= "function" then return nil end
        local ok, info = pcall(ui.coop_state)
        if ok and type(info) == "table" and info.active == true then return info end
        return nil
    end
    local function coop_dispatch(action, payload)
        if type(ui.coop_command) ~= "function" then return false end
        local ok, result = pcall(ui.coop_command, action, payload or {})
        return ok and result ~= false
    end
    local function sanitize_label(raw)
        local label = type(raw) == "string" and raw:gsub("[%c]", " ") or "Player"
        if #label > 44 then
            local safe, cutoff = pcall(utf8.offset, label, 45)
            label = safe and (cutoff and label:sub(1, cutoff - 1) or label) or "Player"
        end
        if label == "" then label = "Player" end
        return label
    end
    local function roster(pc)
        local coop = coop_info()
        if coop then
            if not coop.is_host then return nil end
            local guests = {}
            local peers = type(coop.peers) == "table" and coop.peers or {}
            for idx, entry in ipairs(peers) do
                if type(entry) == "table" then
                    local peer_id = entry.id or entry.label
                    local label = sanitize_label(entry.label or ("Guest " .. tostring(idx)))
                    if peer_id ~= nil and tostring(peer_id) ~= "" then
                        guests[#guests + 1] = {
                            coop = true,
                            peer_id = tostring(peer_id),
                            label = label,
                        }
                    end
                elseif type(entry) == "string" and entry ~= "" then
                    guests[#guests + 1] = {
                        coop = true,
                        peer_id = entry,
                        label = sanitize_label(entry),
                    }
                end
            end
            table.sort(guests, function(a, b) return a.label < b.label end)
            return guests
        end
        local mode = game_mode(pc)
        if not mode then return nil end
        local _, level = call(pc, "GetOuter")
        local _, world = call(level, "GetOuter")
        local driver = prop(world, "NetDriver")
        local connections = prop(driver, "ClientConnections")
        local guests = {}
        if connections == nil or valid(prop(driver, "ServerConnection")) then return guests end
        local ok, count = pcall(function() return #connections end)
        if not ok or count == 0 then return guests end
        for _, controller in ipairs(objects("PlayerController")) do
            local local_ok, is_local = call(controller, "IsLocalPlayerController")
            local connection = prop(controller, "NetConnection")
            local state = prop(controller, "PlayerState")
            if local_ok and is_local == false and yes(controller, "HasAuthority")
                and valid(connection) and valid(state) and not same(pc, controller) then
                for i = 1, count do
                    if same(connection, prop(connections, i)) then
                        local _, name = call(state, "GetPlayerName")
                        if type(name) ~= "string" then
                            local saved = prop(state, "PlayerName")
                            if type(saved) == "string" then name = saved
                            else _, name = call(saved, "ToString") end
                        end
                        local id = prop(state, "PlayerId")
                        local label = type(name) == "string" and name:gsub("[%c]", " ") or "Player"
                        if #label > 44 then
                            local safe, cutoff = pcall(utf8.offset, label, 45)
                            label = safe and (cutoff and label:sub(1, cutoff - 1) or label) or "Player"
                        end
                        if label == "" then label = "Player" end
                        if type(id) == "number" then label = label .. " #" .. tostring(id) end
                        guests[#guests + 1] = {
                            controller = controller, connection = connection, state = state, label = label,
                        }
                        break
                    end
                end
            end
        end
        table.sort(guests, function(a, b) return a.label < b.label end)
        return guests
    end
    local function kick(pc, target)
        if target and target.coop then
            local dispatched = coop_dispatch("coop_kick", { peer = target.peer_id, label = target.label })
            plog(dispatched and "INFO" or "ERROR", "pause.kick",
                (dispatched and "Steam P2P kick dispatched for " or "Steam P2P kick failed for ")
                .. tostring(target.label))
            return dispatched and "Kick sent." or "Could not kick this player."
        end
        for _, guest in ipairs(roster(pc) or {}) do
            if same(target.controller, guest.controller) and same(target.connection, guest.connection)
                and same(target.state, guest.state) then
                local controller = guest.controller
                local _, pawn = call(controller, "K2_GetPawn")
                local _, owner = call(pawn, "GetController")
                local human = ui.class_object("/Script/HelloNeighbor.Human")
                if valid(human) and yes(pawn, "IsA", human) and same(owner, controller) and yes(pawn, "HasAuthority") then
                    call(pawn, "K2_DestroyActor")
                end
                call(controller, "ClientWasKicked", FText("Removed by the host."))
                local dispatched = call(controller, "K2_DestroyActor")
                plog(dispatched and "INFO" or "ERROR", "pause.kick",
                    (dispatched and "Host dispatched a guest kick for " or "Guest kick dispatch failed for ")
                    .. tostring(target.label))
                return dispatched and "Kick sent." or "Could not kick this player."
            end
        end
        plog("WARN", "pause.kick", "Target player left or changed connections: " .. tostring(target.label))
        return "Player already left or changed connections."
    end
    local last_recovery, last_pc
    local function recover(rec)
        if not ui.enabled() then
            plog("WARN", "pause.force_death", "Blocked: Force Death is disabled in Kaffeins Patches.")
            return "Force Death is disabled in Kaffeins Patches."
        end
        if last_recovery and os.time() - last_recovery < 3 and same(last_pc, rec.pc) then
            plog("WARN", "pause.force_death", "Blocked: Recovery cooldown active.")
            return "Recovery is already in progress."
        end
        local coop = coop_info()
        if coop then
            local _, pawn = call(rec.pc, "K2_GetPawn")
            local human = ui.class_object("/Script/HelloNeighbor.Human")
            if valid(human) and valid(pawn) and yes(pawn, "IsA", human) then
                local checked, cutscene = call(pawn, "IsPlayCutScene")
                if checked and cutscene == true then
                    plog("MISMATCH", "pause.force_death", "Deferred by cutscene barrier in Steam P2P co-op.")
                    return "Wait for the cutscene to finish."
                end
            end
            local dispatched = coop_dispatch("coop_force_death", { player_id = "self" })
            if not dispatched then
                plog("ERROR", "pause.force_death", "Steam P2P coop_force_death dispatch failed.")
                return "Could not request recovery."
            end
            last_recovery, last_pc = os.time(), rec.pc
            plog("INFO", "pause.force_death", "Steam P2P personal force death requested (host=" .. tostring(coop.is_host) .. ").")
            return nil
        end
        local mode = game_mode(rec.pc)
        if not mode then
            plog("WARN", "pause.force_death", "Blocked: Guest recovery requires host support (no GameMode authority).")
            return "Guest recovery requires host support."
        end
        local _, pawn = call(rec.pc, "K2_GetPawn")
        local human = ui.class_object("/Script/HelloNeighbor.Human")
        if not valid(human) or not yes(pawn, "IsA", human) or not yes(pawn, "HasAuthority") then
            plog("ERROR", "pause.force_death", "Failed: Local human pawn unavailable or lacks authority.")
            return "Your player is unavailable."
        end
        local checked, cutscene = call(pawn, "IsPlayCutScene")
        if not checked or cutscene ~= false then
            plog("MISMATCH", "pause.force_death", "Deferred by cutscene barrier: checked=" .. tostring(checked)
                .. " IsPlayCutScene=" .. tostring(cutscene))
            return "Wait for the cutscene to finish."
        end
        local moving, controller = call(pawn, "GetController")
        if not moving or not same(controller, rec.pc) then
            plog("ERROR", "pause.force_death", "Failed: Pawn controller mismatch or unavailable.")
            return "Your player is unavailable."
        end
        local _, start = call(mode, "FindPlayerStart", rec.pc, "")
        local location_ok, loc = call(start, "K2_GetActorLocation")
        local rotation_ok, rot = call(start, "K2_GetActorRotation")
        if not location_ok or not rotation_ok then
            plog("ERROR", "pause.force_death", "Failed: No safe player start found (loc_ok="
                .. tostring(location_ok) .. " rot_ok=" .. tostring(rotation_ok) .. ").")
            return "No safe player start was found."
        end
        local placed, arrived = call(pawn, "K2_TeleportTo", loc, rot)
        if not placed or arrived ~= true then
            plog("ERROR", "pause.force_death", "Failed: K2_TeleportTo returned placed="
                .. tostring(placed) .. " arrived=" .. tostring(arrived))
            return "Could not move you to the player start."
        end
        last_recovery, last_pc = os.time(), rec.pc
        call(prop(pawn, "CharacterMovement"), "StopMovementImmediately")
        call(rec.pc, "SetControlRotation", rot)
        call(rec.pc, "ResetIgnoreInputFlags")
        -- Use only this pawn's catch notification. The stock Neighbor AI catch
        -- callback has no player parameter and may also advance campaign state.
        local notified = call(pawn, "OnNeighborCatchPlayer")
        plog(notified and "INFO" or "WARN", "pause.force_death",
            notified and "Personal recovery dispatched with catch notification."
            or "Personal recovery completed; catch notification was unavailable.")
        return nil
    end

    local record
    local render
    local activate
    local function visibility(widget)
        local ok, value = call(widget, "GetVisibility")
        if ok then return value end
    end
    local function settings_active(rec)
        local screen = prop(rec.widget, "CurScreen")
        return (screen == SETTINGS_SCREEN or (screen == PATCH_SCREEN and (rec.saved or rec.tab_focus)))
            and yes(prop(rec.widget, "ScreenSettings"), "IsVisible")
            and yes(rec.panel, "IsVisible")
    end
    local function unlock(rec)
        if not rec.tab_focus then return end
        rec.tab_focus = nil
        if prop(rec.widget, "CurScreen") == PATCH_SCREEN then
            pcall(function() rec.widget.CurScreen = SETTINGS_SCREEN end)
        end
    end
    local function restore(rec)
        unlock(rec)
        if rec.saved then
            for _, item in ipairs(rec.saved) do call(item.widget, "SetVisibility", item.visibility) end
            rec.saved = nil
            if valid(rec.widget) then
                pcall(function()
                    if rec.widget.CurScreen == PATCH_SCREEN then rec.widget.CurScreen = rec.screen end
                end)
            end
        end
        rec.page, rec.focus, rec.target, rec.status = nil, nil, nil, nil
        for _, row in ipairs(rec.rows) do call(row.root, "SetVisibility", 1) end
    end
    local function detach()
        if not record then return end
        restore(record)
        if valid(record.hint) then ui.set_text(record.hint, record.original) end
        for _, group in ipairs({record.entries, record.rows}) do
            for _, row in ipairs(group) do
                ui.unbind(row.button)
                call(row.root, "RemoveFromParent")
            end
        end
        record = nil
    end
    local function row_for(rec, label, index, entries)
        local row = ui.build_row(rec.outer, rec.widget, label)
        if not row then return nil end
        if not ui.add_row(rec.panel, row.root) then
            call(row.root, "RemoveFromParent")
            return nil
        end
        row.bound = ui.bind(row.button, function() safe_call("pause.activate", activate, rec, index, entries) end)
        return row
    end
    local function open(rec, page)
        unlock(rec)
        if not rec.saved then
            local ok, count = call(rec.panel, "GetChildrenCount")
            if not ok or type(count) ~= "number" then
                plog("WARN", "pause.open", "GetChildrenCount failed on pause VerticalBox.")
                return
            end
            local saved = {}
            for i = 0, count - 1 do
                local _, child = call(rec.panel, "GetChildAt", i)
                local vis = visibility(child)
                if vis ~= nil then saved[#saved + 1] = {widget = child, visibility = vis} end
            end
            local changed, change_err = pcall(function()
                rec.screen = rec.widget.CurScreen
                rec.widget.CurScreen = PATCH_SCREEN
            end)
            if not changed or prop(rec.widget, "CurScreen") ~= PATCH_SCREEN then
                plog("ERROR", "pause.open", "Could not set CurScreen=PATCH_SCREEN err=" .. tostring(change_err))
                return
            end
            rec.saved = saved
            for _, item in ipairs(saved) do call(item.widget, "SetVisibility", 1) end
        end
        rec.page, rec.focus, rec.status = page, 1, nil
        render(rec)
    end
    render = function(rec)
        local data = {}
        local function add(label, action) data[#data + 1] = {label = label, action = action} end
        if rec.status then add(rec.status) end
        if rec.page == "force_death" then
            add("FORCE DEATH")
            add("Simulate being caught by the Neighbor.")
            add("SIMULATE A CATCH", function()
                local failure = recover(rec)
                if failure then rec.status = failure; render(rec); return end
                restore(rec)
                call(rec.widget, "Continue")
            end)
        elseif rec.page == "kick" then
            add("KICK " .. rec.target.label .. "?")
            add("CONFIRM KICK", function()
                local status = kick(rec.pc, rec.target)
                open(rec, "multiplayer")
                rec.status = status
                render(rec)
            end)
        elseif rec.page == "team_reset" then
            add("RESET ENTIRE TEAM?")
            add("CONFIRM TEAM RESET", function()
                local dispatched = coop_dispatch("coop_team_reset", {})
                plog(dispatched and "INFO" or "ERROR", "pause.team_reset",
                    dispatched and "Host requested Steam P2P team reset." or "Team reset dispatch failed.")
                open(rec, "multiplayer")
                rec.status = dispatched and "Team reset requested." or "Could not request team reset."
                render(rec)
            end)
        elseif rec.page == "multiplayer" then
            add("MULTIPLAYER SETTINGS")
            local coop = coop_info()
            local guests = roster(rec.pc)
            if guests == nil then add("Only the host can kick players.")
            elseif #guests == 0 then add("No connected guests.")
            else
                local first = rec.roster_start or 1
                if first > #guests then first = 1; rec.roster_start = 1 end
                for i = first, math.min(first + 3, #guests) do
                    local guest = guests[i]
                    add("KICK " .. guest.label, function()
                        rec.target = guest
                        open(rec, "kick")
                    end)
                end
                if #guests > 4 then add("NEXT PLAYERS", function()
                    rec.roster_start = first + 4
                    rec.focus = 1
                    render(rec)
                end) end
            end
            if coop and coop.is_host then
                add("TEAM RESET", function()
                    open(rec, "team_reset")
                end)
            end
        end
        add("BACK", function()
            if rec.page == "kick" or rec.page == "team_reset" then open(rec, "multiplayer")
            else restore(rec) end
        end)

        rec.data = data
        if not data[rec.focus] or not data[rec.focus].action then
            for i, item in ipairs(data) do if item.action then rec.focus = i; break end end
        end
        for i, item in ipairs(data) do
            local row = rec.rows[i] or row_for(rec, item.label, i, false)
            if not row then
                restore(rec)
                return
            end
            rec.rows[i] = row
            ui.set_text(row.label, item.label)
            call(row.button, "SetIsEnabled", item.action ~= nil)
            call(row.root, "SetVisibility", 0)
        end
        for i = #data + 1, #rec.rows do call(rec.rows[i].root, "SetVisibility", 1) end
    end
    activate = function(rec, index, entries)
        if rec ~= record or not same(active_pause(), rec.widget) or not settings_active(rec) then return end
        if entries and not rec.page then
            open(rec, index == 1 and "force_death" or "multiplayer")
        elseif not entries and rec.page then
            local item = rec.data[index]
            if item and item.action then item.action() end
        end
    end
    local function poll()
        local widget, pc = active_pause()
        -- Travel can dispose of the whole widget tree between polls. Its
        -- child wrappers must never be dereferenced once the owner is gone.
        if record and not valid(record.widget) then record = nil end
        if record and not same(widget, record.widget) then detach() end
        if not valid(widget) then return end
        if not record then
            local stock = prop(widget, "BT_Control")
            local _, panel = call(stock, "GetParent")
            if not valid(panel) or not yes(panel, "IsA", ui.class_object("/Script/UMG.VerticalBox")) then
                plog("WARN", "pause.attach", "Pause settings BT_Control/VerticalBox missing or invalid.")
                return
            end
            local tree = prop(widget, "WidgetTree")
            record = {
                outer = valid(tree) and tree or widget,
                widget = widget, pc = pc, panel = panel, entries = {}, rows = {},
            }
            for i, label in ipairs({"FORCE DEATH", "MULTIPLAYER SETTINGS"}) do
                local row = row_for(record, label, i, true)
                if not row then
                    -- Some retail builds return invalid UObjects during pause. Keep
                    -- the stock controls usable and advertise the independent key.
                    plog("WARN", "pause.attach", "Could not build " .. label .. ". F6 recovery remains available.")
                    local hint = prop(widget, "TB_Control")
                    if not valid(hint) then local _, child = call(stock, "GetChildAt", 0); hint = child end
                    local original = valid(hint) and ui.get_text and ui.get_text(hint)
                    if original and original ~= "" then
                        record.hint, record.original = hint, original
                        ui.set_text(hint, original .. "  [F6 FORCE RESPAWN]")
                    end
                    return
                end
                record.entries[i] = row
            end
            plog("INFO", "pause.attach", "Force Death and Multiplayer Settings attached to native pause settings.")
        end
        local rec = record
        if (rec.page or rec.tab_focus) and not settings_active(rec) then
            restore(rec)
        end
        if not settings_active(rec) then return end
        local rows = rec.page and rec.rows or rec.entries
        for i, row in ipairs(rows) do
            local actionable = not rec.page or rec.data[i] and rec.data[i].action ~= nil
            local hovered = actionable and yes(row.button, "IsHovered")
            if hovered and rec.page then rec.focus = i end
            local focused = actionable and (hovered or i == rec.focus)
            call(row.label, "SetRenderOpacity", focused and 1 or 0.72)
        end
    end
    local function key(dir)
        local rec = record
        if not rec or not same(active_pause(), rec.widget) or not settings_active(rec) then return end
        if dir == "respawn" then
            local failure = recover(rec)
            if failure then
                if rec.hint then ui.set_text(rec.hint, failure)
                elseif rec.page then rec.status = failure; render(rec)
                elseif rec.entries[1] then ui.set_text(rec.entries[1].label, failure) end
            else
                restore(rec)
                call(rec.widget, "Continue")
            end
        elseif dir == "click" then
            local entries = not rec.page
            for i, row in ipairs(entries and rec.entries or rec.rows) do
                if not row.bound and yes(row.button, "IsHovered") then activate(rec, i, entries); return end
            end
        elseif dir == "back" and rec.page then
            if rec.page == "kick" or rec.page == "team_reset" then open(rec, "multiplayer") else restore(rec) end
        elseif dir == "accept" and rec.focus and (rec.page or rec.tab_focus) then
            activate(rec, rec.focus, not rec.page)
        elseif rec.page and (dir == "up" or dir == "down" or dir == "tab") then
            local step = dir == "up" and -1 or 1
            local i = rec.focus or 1
            for _ = 1, #rec.data do
                i = (i - 1 + step) % #rec.data + 1
                if rec.data[i].action then rec.focus = i; break end
            end
        elseif dir == "tab" and not rec.tab_focus and #rec.entries > 0 then
            local locked = pcall(function() rec.widget.CurScreen = PATCH_SCREEN end)
            if locked and prop(rec.widget, "CurScreen") == PATCH_SCREEN then
                rec.tab_focus, rec.focus = true, 1
            end
        elseif rec.tab_focus then
            if dir == "up" or dir == "down" or dir == "tab" then
                rec.focus = rec.focus % #rec.entries + 1
            elseif dir == "back" then
                unlock(rec)
                rec.focus = nil
            end
        end
    end
    LoopInGameThreadWithDelay(125, function()
        safe_call("pause.poll", poll)
    end)
    return function(dir)
        safe_call("pause.input", key, dir)
    end
end

return M
