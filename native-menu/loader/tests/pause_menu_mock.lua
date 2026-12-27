local tick, nav, fail_row, steam, requests
function LoopInGameThreadWithDelay(_, callback) tick = callback end
function FText(value) return value end
local world, level, host, guest, guest_pawn, scope, widget
local in_view, in_cutscene, enabled = true, false, true
local caught, teleported, continued, kicked, destroyed = 0, 0, 0, 0, 0
local local_human, vbox, statics = {}, {}, {}
local host_pawn = {CharacterMovement = {}}
local remote = {}
world = {NetDriver = {ClientConnections = {remote}}}
level = {GetOuter = function() return world end}
local start = {
    K2_GetActorLocation = function() return "start location" end,
    K2_GetActorRotation = function() return "start rotation" end,
}
local mode = {FindPlayerStart = function(_, pc) assert(pc == host); return start end}
function statics:GetGameMode(pc) return pc == host and mode or nil end
host = {
    GetOuter = function() return level end,
    IsLocalPlayerController = function() return true end,
    HasAuthority = function() return true end,
    K2_GetPawn = function() return host_pawn end,
}
function host_pawn:IsA(class) return class == local_human end
function host_pawn:HasAuthority() return true end
function host_pawn:IsPlayCutScene() return in_cutscene end
function host_pawn:GetController() return host end
function host_pawn:K2_TeleportTo(loc, rot)
    assert(loc == "start location" and rot == "start rotation")
    teleported = teleported + 1
    return true
end
function host_pawn:OnNeighborCatchPlayer() caught = caught + 1 end
guest = {
    NetConnection = remote,
    PlayerState = {PlayerId = 7, GetPlayerName = function() return "Guest" end},
    HasAuthority = function() return true end,
    IsLocalPlayerController = function() return false end,
    K2_GetPawn = function() return guest_pawn end,
    ClientWasKicked = function(_, reason)
        assert(reason == "Removed by the host.")
        kicked = kicked + 1
    end,
    K2_DestroyActor = function() destroyed = destroyed + 1 end,
}
guest_pawn = {
    HasAuthority = function() return true end,
    IsA = function(_, class) return class == local_human end,
    GetController = function() return guest end,
    K2_DestroyActor = function() destroyed = destroyed + 1 end,
}
scope = host
local function display()
    return {
        visibility = 0,
        SetVisibility = function(self, vis) self.visibility = vis end,
        GetVisibility = function(self) return self.visibility end,
        IsVisible = function(self) return self.visibility == 0 end,
    }
end
local panel, screen = display(), display()
panel.children = {}
function panel:IsA(class) return class == vbox end
function panel:GetChildrenCount() return #self.children end
function panel:GetChildAt(i) return self.children[i + 1] end
local stock = display()
function stock:GetParent() return panel end
panel.children[1] = stock
widget = {
    CurScreen = 1, ScreenSettings = screen, BT_Control = stock,
    IsVisible = function() return true end,
    IsInViewport = function() return in_view end,
    GetOwningPlayer = function() return scope end,
    Continue = function()
        assert(widget.CurScreen == 1)
        continued = continued + 1
        in_view = false
    end,
}
function FindAllOf(class)
    if class == "BPW_MenuPause_C" then return {widget} end
    if class == "PlayerController" then return {host, guest} end
end
local function click(label)
    for _, row in ipairs(panel.children) do
        if row.visibility == 0 and row.label and row.label.text == label then
            row.button.callback()
            return
        end
    end
    error("Unable to click " .. label)
end
local function shown(label)
    for _, row in ipairs(panel.children) do
        if row.visibility == 0 and row.label and row.label.text == label then return true end
    end
end
nav = dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/pause_menu.lua").start({
    method = function(o, name, ...)
        if o and type(o[name]) == "function" then return true, o[name](o, ...) end
        return false
    end,
    valid = function(o) return type(o) == "table" end,
    property = function(o, key) return o and o[key] end,
    class_object = function(path)
        if path == "/Script/HelloNeighbor.Human" then return local_human end
        if path == "/Script/UMG.VerticalBox" then return vbox end
        return statics
    end,
    build_row = function(_, _, label)
        if fail_row then return nil end
        local row = {root = display(), label = {text = label}, button = {}, image = {}}
        row.root.label, row.root.button = row.label, row.button
        function row.root:RemoveFromParent()
            for i, item in ipairs(panel.children) do
                if item == self then table.remove(panel.children, i); return end
            end
        end
        return row
    end,
    add_row = function(_, child) panel.children[#panel.children + 1] = child; return true end,
    sample_slot = function() end,
    bind = function(button, callback) button.callback = callback; return true end,
    unbind = function(button) button.callback = nil end,
    set_text = function(label, text) label.text = text end,
    get_text = function(label) return label.text end,
    coop_state = function() return steam end,
    coop_command = function(action, payload)
        assert(action == "coop_force_death" and payload.player_id == "self")
        requests = requests + 1
        return true
    end,
    enabled = function() return enabled end,
    log = function() end,
    report = function(_, failure) error(failure) end,
})

tick()
assert(shown("FORCE DEATH") and shown("MULTIPLAYER SETTINGS"))
nav("tab")
nav("accept")
assert(widget.CurScreen == 255 and stock.visibility == 1)
in_cutscene = true
click("SIMULATE A CATCH")
assert(shown("Wait for the cutscene to finish.") and teleported == 0)
in_cutscene = false
enabled = false
click("SIMULATE A CATCH")
assert(shown("Force Death is disabled in Kaffeins Patches.") and teleported == 0)
enabled = true
click("SIMULATE A CATCH")
assert(teleported == 1 and caught == 1 and continued == 1 and stock.visibility == 0)
tick()
assert(#panel.children == 1)

in_view = true
tick()
click("MULTIPLAYER SETTINGS")
assert(shown("KICK Guest #7"))
click("KICK Guest #7")
world.NetDriver.ClientConnections = {}
click("CONFIRM KICK")
assert(kicked == 0 and destroyed == 0 and shown("Player already left or changed connections."))
world.NetDriver.ClientConnections = {remote}
nav("back")
click("MULTIPLAYER SETTINGS")
click("KICK Guest #7")
click("CONFIRM KICK")
assert(kicked == 1 and destroyed == 2 and caught == 1)
nav("back")
in_view = false
tick()

scope = {IsLocalPlayerController = function() return true end, HasAuthority = function() return false end}
in_view = true
tick()
click("MULTIPLAYER SETTINGS")
assert(shown("Only the host can kick players.") and not shown("KICK Guest #7"))
nav("back")
click("FORCE DEATH")
click("SIMULATE A CATCH")
assert(shown("Guest recovery requires host support."))
assert(kicked == 1 and caught == 1)
in_view = false
tick()
fail_row, in_view, requests = true, true, 0
widget.TB_Control = {text = "Controls"}
steam = {active = true, is_host = false}
tick()
assert(widget.TB_Control.text:find("F6 FORCE RESPAWN"))
widget.CurScreen = 0
nav("respawn")
assert(requests == 0)
widget.CurScreen = 1
nav("respawn")
assert(requests == 1 and continued == 2 and teleported == 1)
tick()
assert(widget.TB_Control.text == "Controls")
print("PAUSE_MENU_MOCK_PASSED")
