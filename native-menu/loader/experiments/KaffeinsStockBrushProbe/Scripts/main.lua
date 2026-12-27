-- Read-only inspection of installed title widget styling. Run in the isolated lab.
local function log(line)
    print("[KaffeinsStockBrushProbe] " .. line .. "\n")
end

local function field(object, name)
    local ok, value = pcall(function() return object[name] end)
    if ok then return value end
end

local function call(object, name)
    local ok, value = pcall(function() return object[name](object) end)
    if ok then return value end
end

local function object_name(object)
    if call(object, "IsValid") ~= true then return "none" end
    return call(object, "GetFullName") or "unnamed"
end

local function scalar(value)
    if type(value) == "string" or type(value) == "number" or type(value) == "boolean" then
        return tostring(value)
    end
    return "unavailable"
end

local function vector(value, names)
    local values = {}
    for _, name in ipairs(names) do values[#values + 1] = scalar(field(value, name)) end
    return "(" .. table.concat(values, ", ") .. ")"
end

local function brush_info(id, brush)
    if brush == nil then
        log(id .. " brush unavailable")
        return
    end
    local color = field(field(brush, "TintColor"), "SpecifiedColor")
    log(id .. " resource=" .. object_name(field(brush, "ResourceObject"))
        .. " draw=" .. scalar(field(brush, "DrawAs"))
        .. " imageSize=" .. vector(field(brush, "ImageSize"), {"X", "Y"})
        .. " tint=" .. vector(color, {"R", "G", "B", "A"})
        .. " margin=" .. vector(field(brush, "Margin"), {"Left", "Top", "Right", "Bottom"}))
end

local function inspect()
    local ok, titles = pcall(FindAllOf, "BPW_StartGame_C")
    if not ok or type(titles) ~= "table" then
        log("No retail title menu instances.")
        return
    end
    local matching_title = false
    for _, title in ipairs(titles) do
        if call(title, "IsInViewport") == true then
            matching_title = true
            for _, name in ipairs({"BT_Continue", "BT_Modding"}) do
                local button = field(title, name)
                local style = field(button, "WidgetStyle")
                local clicked = field(button, "OnClicked")
                log(name .. ".OnClicked luaType=" .. type(clicked)
                    .. " wrapperType=" .. scalar(call(clicked, "type"))
                    .. " add=" .. type(field(clicked, "Add")))
                log(name .. " background=" .. vector(field(button, "BackgroundColor"), {"R", "G", "B", "A"}))
                for _, state in ipairs({"Normal", "Hovered", "Pressed", "Disabled"}) do
                    brush_info(name .. "." .. state, field(style, state))
                end
            end
            for _, name in ipairs({
                "Selector", "Selector1", "Selector2", "Selector3", "Selector4", "SelectorMenuPause",
                "SelectorMenuActs", "SelectorMenuSettings", "Image_Back1", "Image_Back2",
            }) do
                local component = field(title, name)
                if component ~= nil then
                    log(name .. " object=" .. object_name(component))
                    local selector = field(component, "Selector")
                    brush_info(name, field(component, "Brush") or field(selector, "Brush"))
                end
            end
        end
    end
    if not matching_title then log("Open the visible retail title first."); return end

    local found, images = pcall(FindAllOf, "Image")
    if not found or type(images) ~= "table" then return end
    local recorded = 0
    for _, image in ipairs(images) do
        local name = object_name(image)
        if name:find("BPW_StartGame_C", 1, true)
            and (name:find("Selector", 1, true) or name:find("Back", 1, true)) then
            log(name .. " opacity=" .. scalar(field(image, "RenderOpacity"))
                .. " color=" .. vector(field(image, "ColorAndOpacity"), {"R", "G", "B", "A"}))
            brush_info(name, field(image, "Brush"))
            recorded = recorded + 1
            if recorded >= 20 then break end
        end
    end
    log("Stock title brush inspection finished.")
end

if type(RegisterKeyBind) ~= "function" or type(ExecuteInGameThread) ~= "function"
    or type(FindAllOf) ~= "function" or not Key or not Key.F5 or not ModifierKey
    or not ModifierKey.CONTROL or not ModifierKey.ALT then
    log("Required UE4SS probe APIs unavailable.")
    return
end

RegisterKeyBind(Key.F5, {ModifierKey.CONTROL, ModifierKey.ALT}, function()
    ExecuteInGameThread(inspect)
end)
log("Loaded. Ctrl+Alt+F5 reads active stock title brush metadata.")
