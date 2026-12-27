local logs = {}
local output = print
print = function(message) logs[#logs + 1] = message end
local texture = {
    IsValid = function() return true end,
    GetFullName = function() return "Texture2D /Game/UMG/Images/FixtureTexture.FixtureTexture" end,
}
local brush = {
    ResourceObject = texture,
    DrawAs = 0,
    ImageSize = {X = 512, Y = 128},
    TintColor = {SpecifiedColor = {R = 0, G = 0, B = 0, A = 0.6}},
    Margin = {Left = 0.1, Top = 0, Right = 0.1, Bottom = 0},
}
local selector = {
    Brush = brush,
    IsValid = function() return true end,
    GetFullName = function() return "Image BPW_StartGame_C_0.WidgetTree.SelectorMenuPause" end,
}
local button = {
    WidgetStyle = {Normal = {DrawAs = 3}, Hovered = {DrawAs = 3}},
    OnClicked = {Add = function() error("Probe must never bind a stock button") end},
}
local title = {
    IsInViewport = function() return true end,
    BT_Continue = button,
    BT_Modding = button,
    SelectorMenuPause = selector,
}
local function denied()
    error("Brush probe attempted to mutate the game")
end
StaticConstructObject = denied
RegisterHook = denied

local key_callback
local queued
Key = { F5 = 0x74 }
ModifierKey = { CONTROL = 0x11, ALT = 0x12 }
function RegisterKeyBind(key, mods, callback)
    assert(key == Key.F5 and mods[1] == ModifierKey.CONTROL and mods[2] == ModifierKey.ALT)
    key_callback = callback
end
function ExecuteInGameThread(callback) queued = callback end
local calls = 0
function FindAllOf(name)
    calls = calls + 1
    if name == "BPW_StartGame_C" then return {title} end
    if name == "Image" then return {selector} end
end

dofile("native-menu/loader/experiments/KaffeinsStockBrushProbe/Scripts/main.lua")
key_callback()
assert(calls == 0 and queued)
queued()
local result = table.concat(logs)
for _, expected in ipairs({
    "Stock title brush inspection finished",
    "BT_Continue.OnClicked luaType=table wrapperType=unavailable add=function",
    "BT_Continue.Normal resource=none draw=3",
    "SelectorMenuPause resource=Texture2D /Game/UMG/Images/FixtureTexture.FixtureTexture draw=0",
    "tint=(0, 0, 0, 0.6)",
}) do
    assert(result:find(expected, 1, true), result)
end
output("STOCK_BRUSH_MOCK_PASSED")
