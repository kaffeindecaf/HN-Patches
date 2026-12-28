_G.KAFFEINS_DISABLE_BRIDGE_SPAWN = true

local logs = {}
local clock = 0
os.clock = function() return clock end
local output = print
print = function(message) logs[#logs + 1] = message end
local function seen(marker)
    return table.concat(logs):find(marker, 1, true) ~= nil
end

local function object(fields)
    fields.IsValid = function() return true end
    return fields
end

local classes = {}
for _, name in ipairs({"VerticalBox", "HorizontalBox", "TextBlock", "Button", "Overlay", "Image", "SizeBox", "Slider", "EditableTextBox", "CanvasPanelSlot"}) do
    classes["/Script/UMG." .. name] = object({kind = name})
end
local stock_shape = "/Game/UMG/Images/BackButton_1.BackButton_1"
local stock_backdrop = "/Game/UMG/Images/Back1.Back1"
local stock_panel_bg = "/Game/UMG/Images/BackText_1.BackText_1"
local shape_texture = object({kind = "Texture2D"})
local backdrop_texture = object({kind = "Texture2D"})
local panel_texture = object({kind = "Texture2D"})
local check_texture = object({kind = "Texture2D"})
function backdrop_texture:GetFullName() return "Texture2D /Game/UMG/Images/Back1.Back1" end
classes[stock_shape] = shape_texture
classes[stock_backdrop] = backdrop_texture
classes[stock_panel_bg] = panel_texture
classes["/Script/UMG.Widget:InvalidateLayoutAndVolatility"] = object({kind = "UFunction"})

-- Stock trapezoid backdrop behind all title menu items (must expand to fit KAFFEINS PATCHES!)
local backdrop_slot = object({ X = 500, Y = 520 })
function backdrop_slot:IsA(class) return class == classes["/Script/UMG.CanvasPanelSlot"] end
function backdrop_slot:GetSize() return { X = self.X, Y = self.Y } end
function backdrop_slot:SetSize(sz) self.X = sz.X; self.Y = sz.Y end

local stock_backdrop_img = object({
    Brush = { ResourceObject = backdrop_texture },
    Slot = backdrop_slot,
})
function stock_backdrop_img:IsA(class) return class == classes["/Script/UMG.Image"] end

local outer_canvas = object({ children = {} })
function outer_canvas:GetChildrenCount() return #self.children end
function outer_canvas:GetChildAt(idx) return self.children[idx + 1] end

local column = object({children = {}})
function column:IsA(class) return class == classes["/Script/UMG.VerticalBox"] end
function column:GetParent() return outer_canvas end
function column:GetChildrenCount() return #self.children end
function column:GetChildAt(idx) return self.children[idx + 1] end
function column:AddChildToVerticalBox(widget)
    self.children[#self.children + 1] = widget
    self.child = widget
    widget.parent = self
    return object({
        SetPadding = function(_, padding) widget.padding = padding end,
        SetHorizontalAlignment = function() end,
        SetVerticalAlignment = function() end,
    })
end

outer_canvas.children = { stock_backdrop_img, column }

local stock_continue = object({
    visibility = 1,
    hovered = false,
    focused = false,
    WidgetStyle = { Hovered = { TintColor = { SpecifiedColor = { R = 1, G = 1, B = 1, A = 0.55 } } } },
})
function stock_continue:GetVisibility() return self.visibility end
function stock_continue:SetVisibility(v) self.visibility = v end

local stock_modding = object({
    visibility = 0,
    Slot = { Padding = { Top = 24 } },
})
function stock_modding:GetParent() return column end
function stock_modding:GetVisibility() return self.visibility end
function stock_modding:SetVisibility(v) self.visibility = v end

local stock_exit = object({
    visibility = 0,
    hovered = false,
    focused = false,
})
function stock_exit:GetVisibility() return self.visibility end
function stock_exit:SetVisibility(v) self.visibility = v end
function stock_exit:IsHovered() return self.hovered end
function stock_exit:HasAnyUserFocus() return self.focused end
function stock_exit:SetUserFocus() self.focused = true end
function stock_exit:SetKeyboardFocus() self.focused = true end

local spacer = object({ GetDesiredSize = function() return { Y = 40 } end })
column.children = { stock_continue, stock_modding, spacer, stock_exit }
function column:GetChildIndex(child) if child == stock_exit then return 3 end end
function stock_modding:GetDesiredSize() return { Y = 78 } end

local stock_font_info = { Size = 54, FontObject = object({ name = "NormalFont" }) }
local title = object({
    visible = false,
    BT_Continue = stock_continue,
    BT_Modding = stock_modding,
    BT_Exit = stock_exit,
    TB_Modding = object({ Font = stock_font_info }),
    SelectorMenuPause = 1, CurScreen = 0,
    ButtonsMenuPause = { stock_modding, stock_exit },
})
function title:OnPressDown()
    self.SelectorMenuPause = (self.SelectorMenuPause + 1) % #self.ButtonsMenuPause
end
function title:IsInViewport() return self.visible end
function title:IsVisible() return self.visible end

local startup = object({visible = true, BT_Modding = title.BT_Modding})
function startup:IsInViewport() return self.visible end

local pressed_keys = {}
local pc = object({})
function pc:GetWorld() return {GetAddress=function() return 1 end} end
function pc:IsLocalPlayerController() return true end
function pc:IsInputKeyDown(key_struct)
    return pressed_keys[key_struct.KeyName:ToString()] == true
end

local keybinds, callbacks, delayed, game_thread, loops, hooks = {}, {}, {}, {}, {}, {}
local next_loop = 0
local next_hook = 0
Key = {
    F8 = 119, LEFT_MOUSE_BUTTON = 1,
    ONE = 49,
    UP_ARROW = 38, DOWN_ARROW = 40, LEFT_ARROW = 37, RIGHT_ARROW = 39,
    RETURN = 13, ESCAPE = 27,
}
ModifierKey = { CONTROL = 17, ALT = 18 }

function FindAllOf(name)
    if name == "BPW_StartGame_C" then return {title} end
    if name == "BP_WidgetStartMenu_C" then return {startup} end
    if name == "PlayerController" then return {pc} end
end
function StaticFindObject(path) return classes[path] end
function LoadAsset(path)
    assert(path == "/Game/UMG/Images/tick.tick")
    return check_texture
end
FText = setmetatable({}, {__call = function(_, value) return value end})
FName = setmetatable({}, {__call = function(_, value)
    return { ToString = function() return value end }
end})

function RegisterHook(path, fn)
    next_hook = next_hook + 1
    hooks[path] = fn
    return next_hook, next_hook + 100
end
function RegisterKeyBind(key, modifiers, action)
    if type(modifiers) == "function" then
        keybinds[key] = modifiers
    else
        keybinds[key] = action
    end
end
function ExecuteInGameThread(action) game_thread[#game_thread + 1] = action end
function ExecuteInGameThreadWithDelay(ms, action)
    assert(ms == 16, "UI must attach promptly (16ms), not delayed!")
    delayed[#delayed + 1] = action
end
function NotifyOnNewObject(path, callback) callbacks[path] = callback end
function LoopInGameThreadWithDelay(ms, action)
    assert(ms == 16)
    next_loop = next_loop + 1
    loops[next_loop] = action
    return next_loop
end
function CancelDelayedAction(handle)
    assert(loops[handle], "Only cancel the probe's active loop")
    loops[handle] = nil
end

function StaticConstructObject(class, outer)
    assert(outer == column)
    local widget = object({kind = class.kind, visibility = 0})
    function widget:IsA(c) return c == class end
    function widget:SetVisibility(mode) self.visibility = mode end
    function widget:GetVisibility() return self.visibility end
    function widget:RemoveFromParent()
        if self.parent and self.parent.children then
            for index, child in ipairs(self.parent.children) do
                if child == self then table.remove(self.parent.children, index); break end
            end
            if self.parent.child == self then self.parent.child = nil end
        end
        self.parent = nil
    end
    if class.kind == "TextBlock" then
        widget.Font = { Size = 24 }
        function widget:SetText(text) self.text = text end
        function widget:SetFont(f) self.Font = f; self.set_font_called = true end
        function widget:SetColorAndOpacity() end
        function widget:SetShadowOffset() end
        function widget:SetShadowColorAndOpacity() end
    elseif class.kind == "Button" then
        widget.pressed = false
        widget.hovered = false
        widget.focused = false
        widget.OnClicked = {
            bound = {},
            Add = function(self, target, fn_name) self.bound[target] = fn_name end,
            Remove = function(self, target) self.bound[target] = nil end,
        }
        function widget:IsHovered() return self.hovered end
        function widget:HasAnyUserFocus() return self.focused end
        function widget:HasKeyboardFocus() return self.focused end
        function widget:SetUserFocus() self.focused = true end
        function widget:SetKeyboardFocus() self.focused = true end
        function widget:SetBackgroundColor(color) assert(color.A == 0) end
        function widget:SetIsEnabled(enabled) assert(enabled == true) end
        function widget:IsPressed() return self.pressed end
        function widget:SimulateNativeClick()
            local hook = hooks["/Script/UMG.Widget:InvalidateLayoutAndVolatility"]
            hook({ get = function() return self end })
        end
        function widget:AddChild(child)
            self.child = child
            child.parent = self
            return object({
                SetHorizontalAlignment = function() end,
                SetVerticalAlignment = function() end,
                SetPadding = function() end,
            })
        end
    elseif class.kind == "Image" then
        widget.opacity = 1.0
        function widget:SetBrushFromTexture(texture, match_size)
            assert(match_size == false)
            self.texture = texture
        end
        function widget:SetRenderOpacity(alpha) self.opacity = alpha end
    elseif class.kind == "SizeBox" then
        function widget:AddChild(child) self.child = child end
    elseif class.kind == "Slider" then
        widget.value = 0.5
        function widget:SetValue(v) self.value = v end
        function widget:GetValue() return self.value end
    elseif class.kind == "EditableTextBox" then
        function widget:SetKeyboardFocus()
            self.focused = true
            function title:SetKeyboardFocus() widget.focused = false end
        end
        widget.text = ""
        widget.focused = false
        function widget:SetText(t) self.text = t end
        function widget:GetText() return self.text end
        function widget:HasKeyboardFocus() return self.focused end
    elseif class.kind == "Overlay" or class.kind == "VerticalBox" or class.kind == "HorizontalBox" then
        widget.children = {}
        local function add_child(self, child)
            self.children[#self.children + 1] = child
            child.parent = self
            return object({
                SetHorizontalAlignment = function() end,
                SetVerticalAlignment = function() end,
                SetPadding = function() end,
                SetSize = function() end,
            })
        end
        widget.AddChildToOverlay = add_child
        widget.AddChildToVerticalBox = add_child
        widget.AddChildToHorizontalBox = add_child
    end
    return widget
end

local function tick()
    local _, loop = next(loops)
    assert(loop, "Expected active poll loop")
    loop()
end

local function press_key(key)
    assert(keybinds[key], "Expected keybind for key " .. tostring(key))
    if title.CurScreen == 0 then
        if key == Key.DOWN_ARROW then title:OnPressDown() end
        if key == Key.UP_ARROW then title.SelectorMenuPause = (title.SelectorMenuPause - 1) % #title.ButtonsMenuPause end
        if key == Key.RETURN then
            assert(title.ButtonsMenuPause[title.SelectorMenuPause+1] == column.children[5].children[2], "Enter leaked to stock")
        end
    end
    keybinds[key]()
    assert(#game_thread == 1)
    table.remove(game_thread, 1)()
    tick()
end

dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/main.lua")
assert(seen("Kaffeins Patches native title menu loaded."))
table.remove(delayed, 1)()
assert(not column.child, "Should ignore the startup wrapper")

-- Activate title screen and construct
title.visible = true
callbacks["/Game/UMG/Start/BPW_StartGame.BPW_StartGame_C"]()
table.remove(delayed, 1)()
assert(seen("Interactive Kaffeins Patches native title menu attached."))
assert(backdrop_slot.Y == 520 + 78 + 40 + 88)
local title_overlay = assert(column.children[5], "Title button must be a direct child of stock VerticalBox")
local submenu_wrapper = assert(column.children[6], "Submenu must be a direct collapsed child of stock VerticalBox")
local title_img, title_btn = title_overlay.children[1], title_overlay.children[2]
assert(title_btn.child.text == "KAFFEINS PATCHES")
assert(title_btn.child.set_font_called, "SetFont() must be called so Slate applies NormalFont!")
assert(title_btn.child.Font.FontObject == stock_font_info.FontObject and title_btn.child.Font.Size == 54)
assert(title_overlay.padding.Top == 40 and title.ButtonsMenuPause[3] == title_btn)
assert(title_img.opacity == 0.0, "Idle button trapezoid must be invisible")

-- Verify translucent Hello Neighbor Back1 backdrop on submenu
local submenu_bg, submenu_stack = submenu_wrapper.children[1], submenu_wrapper.children[2]
assert(submenu_bg.texture == backdrop_texture and submenu_bg.opacity == 0.54, "Submenu must use translucent Back1 backdrop!")
assert(submenu_wrapper.visibility == 1)

-- The native selector moves from Quit to our entry before the keybind runs.
clock = 1.0
stock_exit.focused = true
tick()
press_key(Key.DOWN_ARROW)
assert(title_img.opacity == 1 and title.SelectorMenuPause == 2, "Down Arrow from Exit must select KAFFEINS PATCHES!")
clock = 1.5
press_key(Key.RETURN)
assert(submenu_wrapper.visibility == 0, "Enter must open Kaffeins Patches submenu!")
assert(submenu_stack.children[1].text == "KAFFEINS PATCHES")

-- Navigate down to NEIGHBOR MODIFIERS with Down Arrow + Enter and verify native USlider is visible!
clock = 2.0
press_key(Key.DOWN_ARROW) -- Mods & Toggles
press_key(Key.DOWN_ARROW) -- Neighbor Modifiers
press_key(Key.RETURN)
assert(submenu_stack.children[1].text == "NEIGHBOR MODIFIERS")
local speed_hbox = submenu_stack.children[2].children[3]
assert(speed_hbox.children[2].kind == "Slider" and speed_hbox.children[2].visibility == 0, "Native USlider must be visible!")

-- Escape goes back to root, then Escape closes submenu and restores exact stock visibilities
clock = 2.5
press_key(Key.ESCAPE)
assert(submenu_stack.children[1].text == "KAFFEINS PATCHES")
clock = 3.0
press_key(Key.ESCAPE)
assert(submenu_wrapper.visibility == 1)
assert(stock_continue.visibility == 1 and stock_modding.visibility == 0 and stock_exit.visibility == 0)

assert(title.CurScreen == 0 and title.SelectorMenuPause == 2)
press_key(Key.DOWN_ARROW)
assert(title.SelectorMenuPause == 0 and title_img.opacity == 0)
press_key(Key.UP_ARROW)
assert(title.SelectorMenuPause == 2 and title_img.opacity == 1)
press_key(Key.UP_ARROW)
clock = 4
title_btn.hovered = true
tick()
assert(title.SelectorMenuPause == 2)
title_btn:SimulateNativeClick()
assert(submenu_wrapper.visibility == 0)
-- Simulate the bridge in memory. No real lobby or patch commands are sent.
local written
local state = {pid=42, ts=os.time(), last_command_id=0, host={act="Act 1", capacity=4},
    startup_patch={installed=false}}
local function serialize(value)
    if type(value) == "string" then return string.format("%q", value) end
    if type(value) ~= "table" then return tostring(value) end
    local fields = {}
    for k, v in pairs(value) do fields[#fields + 1] = k .. "=" .. serialize(v) end
    return "{" .. table.concat(fields, ",") .. "}"
end
io.open = function(path)
    return {
        read=function() return "return " .. serialize(state) end,
        write=function(self, body)
            if path:match("command%.tmp$") then written=body end
            return self
        end,
        close=function() return true end,
    }
end
os.remove = function() return true end
os.rename = function() return true end
local function press(k)
    clock = clock + 0.3
    press_key(k)
end
press(Key.RETURN)
press(Key.RETURN)
assert(submenu_stack.children[1].text == "STEAM DIRECT")
press(Key.DOWN_ARROW)
press(Key.DOWN_ARROW)
press(Key.DOWN_ARROW)
press(Key.RETURN)
assert(written:find("coop_host"))
local opened, joined = 0, 0
classes["/Script/Engine.Default__GameplayStatics"] = object({
    OpenLevel=function(_, ctx, map, absolute, opts)
        assert(ctx == pc and map:ToString() == "/Game/Maps/Act1/Act1_Main" and absolute and opts == "listen")
        opened = opened + 1
    end
})
function pc:ClientTravel(url, travel, seamless)
    assert(url == "steam.76561198000000001:7777" and travel == 0 and not seamless)
    joined = joined + 1
end
state.launch_command = {transport="steam", role="host", seq=1, map="/Game/Maps/Act1/Act1_Main", expires=os.time()+8}
clock = clock + 0.3
tick()
press(Key.DOWN_ARROW)
press(Key.RETURN)
local target = submenu_stack.children[6].children[3].children[3]
target = target.child or target
assert(target.focused)
target.text = "76561198000000001"
press(Key.ONE)
press(Key.RETURN)
assert(written:find("steam_target"))
press(Key.DOWN_ARROW)
press(Key.DOWN_ARROW)
press(Key.RETURN)
assert(written:find("coop_join"))
state.launch_command = {transport="steam", role="guest", seq=2, url="steam.76561198000000001:7777", expires=os.time()+8}
clock = clock + 0.3
tick()
clock = clock + 0.3
tick()
state.launch_command.seq = 3
state.launch_command.url = "127.0.0.1"
clock = clock + 0.3
tick()
assert(opened == 1 and joined == 1 and written:find("steam_failed"))
state.launch_command = nil
press(Key.DOWN_ARROW)
press(Key.DOWN_ARROW)
press(Key.RETURN)
press(Key.RETURN)
assert(submenu_stack.children[1].text == "HOST STEAM LOBBY")
local function controls(i) return submenu_stack.children[i+1].children[3].children end
local name = controls(1)[3].kind == "SizeBox" and controls(1)[3].child or controls(1)[3]
press(Key.RETURN)
assert(name.focused)
name.text = "Private game"
clock = clock + 0.3
tick()
assert(name.text == "Private game")
press(Key.ESCAPE)
assert(not name.focused and name.text == "Kaffeins Co-op")
press(Key.RETURN)
name.text = "My Room"
press(Key.RETURN)
assert(not name.focused and name.text == "My Room" and written:find("My Room"))
press(Key.DOWN_ARROW)
press(Key.LEFT_ARROW)
assert(written:find("cycle_host_option") and written:find('"delta":-1', 1, true) and written:find("My Room"))
state.host.act = "Act 3"
state.host.lobby_name = "My Room"
state.last_command_id = 2
press(Key.DOWN_ARROW)
assert(controls(2)[1].text:find("ACT 3"))
press(Key.RETURN)
assert(written:find("capacity"))
press(Key.DOWN_ARROW)
press(Key.RETURN)
assert(written:find("steam_match_access"))
press(Key.ESCAPE)
press(Key.ESCAPE)
press(Key.ESCAPE)
press(Key.ESCAPE)
press(Key.UP_ARROW)
press(Key.UP_ARROW)
press(Key.RETURN)
assert(submenu_stack.children[1].text == "PATCHES & STABILITY")
assert(controls(1)[4].visibility == 3 and controls(1)[5].visibility == 1)
press(Key.RETURN)
assert(written:find("install_startup_patch") and controls(1)[5].visibility == 1)
state.startup_patch.installed = true
clock = clock + 0.3
tick()
assert(controls(1)[4].visibility == 1 and controls(1)[5].visibility == 3)
assert(controls(1)[5].child.children[1].texture == check_texture)
state.startup_patch.installed = false
clock = clock + 0.3
tick()
assert(controls(1)[4].visibility == 3 and controls(1)[5].visibility == 1)
-- Leaving title restores stock trapezoid backdrop size and cleans up
title.visible = false
tick()
assert(backdrop_slot.Y == 520, "Stock trapezoid backdrop height must restore on detach!")
assert(#title.ButtonsMenuPause == 2 and title.CurScreen == 0)
assert(#column.children == 4 and not next(loops))

-- A save adds Continue and shifts all indices. Rebuild and verify wraparound.
title.visible = true
stock_continue.visibility = 0
title.ButtonsMenuPause = { stock_continue, stock_modding, stock_exit }
title.SelectorMenuPause = 0
callbacks["/Game/UMG/Start/BPW_StartGame.BPW_StartGame_C"]()
table.remove(delayed, 1)()
clock = clock + 1
press_key(Key.UP_ARROW)
assert(title.SelectorMenuPause == 3 and #title.ButtonsMenuPause == 4)
press_key(Key.RETURN)
assert(column.children[6].visibility == 0 and title.CurScreen ~= 0)
clock = clock + 1
press_key(Key.ESCAPE)
assert(stock_continue.visibility == 0 and title.CurScreen == 0)
title.visible = false
tick()
assert(#title.ButtonsMenuPause == 3 and not next(loops))
output("TITLE_MENU_MOCK_PASSED")
