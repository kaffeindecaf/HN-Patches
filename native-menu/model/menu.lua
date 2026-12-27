-- Kaffeins Patches title menu behavior. Retail UMG and persistence live in the host adapter.
local Model = {}
Model.__index = Model

Model.entry = { id = "kaffeins_patches", label = "Kaffeins Patches" }
Model.assets = {
    title_class = "/Game/UMG/Start/BPW_StartGame.BPW_StartGame_C",
    wrapper_class = "/Game/UMG/Start/BP_WidgetStartMenu.BP_WidgetStartMenu_C",
    body_font = "/Game/Fonts/NormalFont.NormalFont",
    display_font_face = "/Game/Fonts/FuturaOrto_Font.FuturaOrto_Font",
    select_keyboard = "/Game/UMG/Images/Icon_Enter.Icon_Enter",
    select_gamepad = "/Game/UMG/Images/Icon_Gamepad_A.Icon_Gamepad_A",
    back_gamepad = "/Game/UMG/Images/Icon_Gamepad_B.Icon_Gamepad_B",
}

local PAGES = {
    root = {
        { id = "multiplayer", label = "Multiplayer", page = "multiplayer" },
        { id = "emote_wheel", label = "Emote Wheel", page = "emote_wheel" },
        { id = "stability_fixes", label = "Stability Fixes", page = "stability_fixes" },
        { id = "back", label = "Back" },
    },
    multiplayer = {
        { id = "multiplayer_toggle", label = "Multiplayer", toggle = true },
        { id = "host_lobby", label = "Host a Game" },
        { id = "find_lobbies", label = "Find a Game" },
        { id = "back", label = "Back" },
    },
    emote_wheel = {
        { id = "emote_wheel_toggle", label = "Emote Wheel", toggle = true },
        { id = "back", label = "Back" },
    },
    stability_fixes = {
        { id = "stability_fixes_toggle", label = "Stability Fixes", toggle = true },
        { id = "back", label = "Back" },
    },
}
local TITLES = {
    root = Model.entry.label,
    multiplayer = "Multiplayer",
    emote_wheel = "Emote Wheel",
    stability_fixes = "Stability Fixes",
}

function Model.new(capabilities)
    return setmetatable({
        capabilities = capabilities or {},
        settings = {},
        page = nil,
        focus = nil,
    }, Model)
end

function Model:set_capabilities(capabilities, settings)
    self.capabilities = capabilities or {}
    self.settings = settings or {}
end

function Model:view()
    local rows = {}
    if self.page then
        for _, row in ipairs(PAGES[self.page]) do
            local enabled = row.page ~= nil or row.id == "back" or self.capabilities[row.id] == true
            local entry = {
                id = row.id,
                label = row.label,
                enabled = enabled,
            }
            if row.toggle then
                entry.checked = self.settings[row.id] == true
            end
            if not enabled then
                entry.reason = type(self.capabilities[row.id]) == "string" and self.capabilities[row.id]
                    or "Unavailable in this build."
            end
            rows[#rows + 1] = entry
        end
    end
    return { page = self.page, title = TITLES[self.page], focus = self.focus, rows = rows }
end

local function focus(self, index)
    local row = PAGES[self.page][index]
    self.focus = row.id
    return { kind = "focus", target = row.id }
end

function Model:dispatch(action, row_id)
    if action == "open" and not self.page then
        self.page = "root"
        return focus(self, 1)
    end
    if not self.page then
        return nil
    end
    if action == "back" or (action == "activate" and (row_id or self.focus) == "back") then
        if self.page == "root" then
            self.page, self.focus = nil, nil
            return { kind = "close", target = Model.entry.id }
        end
        self.page, self.focus = "root", self.page
        return { kind = "focus", target = self.focus }
    end
    local page = PAGES[self.page]
    local target = row_id or self.focus
    for index, row in ipairs(page) do
        if row.id == target then
            if action == "previous" then
                return focus(self, (index - 2) % #page + 1)
            elseif action == "next" then
                return focus(self, index % #page + 1)
            elseif action == "focus" then
                return focus(self, index)
            elseif action == "activate" then
                if row.page then
                    self.page = row.page
                    return focus(self, 1)
                elseif self.capabilities[target] == true then
                    if row.toggle then
                        return { kind = "action", target = target, desired = self.settings[target] ~= true }
                    end
                    return { kind = "action", target = target }
                end
            end
            return nil
        end
    end
    return nil
end

return Model
