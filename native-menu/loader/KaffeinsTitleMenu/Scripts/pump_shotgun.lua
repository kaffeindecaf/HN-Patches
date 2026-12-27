-- Secret Pump Shotgun Easter Egg (Ctrl+Shift+P) for Kaffeins Patches.
-- Equips a Fortnite-inspired Pump Shotgun UI overlay with crosshair, hitmarker, ammo card,
-- stylized barrel/pump silhouette with recoil & muzzle flash, shot audio via the companion bridge,
-- and hitscan knockback against the Neighbor (BP_Sosed_C) and remote co-op players.
local M = {}

local MAX_SHELLS = 5
local PUMP_COOLDOWN = 0.85
local RELOAD_TIME = 1.55
local MAX_RANGE = 2400.0
local HIT_CONE_DOT = 0.90 -- ~25 deg generous shotgun pellet spread cone

local RARE_BLUE = { R = 0.14, G = 0.52, B = 0.96, A = 0.92 }
local RARE_DARK = { R = 0.04, G = 0.12, B = 0.28, A = 0.86 }
local CREAM = { R = 1.0, G = 0.96, B = 0.86, A = 1.0 }
local GOLD = { R = 1.0, G = 0.78, B = 0.18, A = 1.0 }
local STEEL = { R = 0.16, G = 0.18, B = 0.22, A = 0.98 }
local STEEL_HI = { R = 0.34, G = 0.37, B = 0.42, A = 0.98 }
local WOOD = { R = 0.42, G = 0.24, B = 0.11, A = 0.98 }
local FLASH = { R = 1.0, G = 0.76, B = 0.22, A = 0.95 }
local WHITE = { R = 1.0, G = 1.0, B = 1.0, A = 0.96 }
local INK = { R = 0.0, G = 0.0, B = 0.0, A = 0.72 }

local function asset(path)
    if type(StaticFindObject) ~= "function" then return nil end
    local ok, obj = pcall(StaticFindObject, path)
    if ok and obj ~= nil then
        local vok, valid = pcall(function() return obj:IsValid() end)
        if vok and valid == true then return obj end
    end
    return nil
end

local function is_valid(obj)
    if obj == nil then return false end
    local ok, res = pcall(function() return obj:IsValid() end)
    return ok and res == true
end

local function get_local_human()
    if type(FindFirstOf) ~= "function" then return nil, nil end
    local ok, h = pcall(FindFirstOf, "BP_Human_C")
    if not ok or not is_valid(h) then return nil, nil end
    local cok, pc = pcall(function() return h:GetController() end)
    if not cok or not is_valid(pc) then return nil, nil end
    local lok, is_local = pcall(function() return pc:IsLocalPlayerController() end)
    if not lok or is_local ~= true then return nil, nil end
    return h, pc
end

local function get_aim_ray(human, pc)
    local ok_rot, rot = pcall(function() return pc:GetControlRotation() end)
    local ok_loc, loc = pcall(function() return human:K2_GetActorLocation() end)
    if not (ok_rot and ok_loc and rot and loc) then return nil end
    local pitch = math.rad(rot.Pitch or 0)
    local yaw = math.rad(rot.Yaw or 0)
    local cp, sp = math.cos(pitch), math.sin(pitch)
    local cy, sy = math.cos(yaw), math.sin(yaw)
    return {
        ox = loc.X, oy = loc.Y, oz = loc.Z + 58.0,
        fx = cp * cy, fy = cp * sy, fz = sp,
        yaw = rot.Yaw or 0,
    }
end

local function dot_target(ray, tloc)
    local dx = tloc.X - ray.ox
    local dy = tloc.Y - ray.oy
    local dz = (tloc.Z + 40.0) - ray.oz
    local dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    if dist < 1.0 or dist > MAX_RANGE then return nil, dist end
    local dot = (dx * ray.fx + dy * ray.fy + dz * ray.fz) / dist
    return dot, dist
end

local function build_overlay(pc)
    if StaticConstructObject == nil or FText == nil or not is_valid(pc) then return nil end
    local uw_cls = asset("/Script/UMG.UserWidget")
    local canvas_cls = asset("/Script/UMG.CanvasPanel")
    local img_cls = asset("/Script/UMG.Image")
    local txt_cls = asset("/Script/UMG.TextBlock")
    local font_obj = asset("/Game/Fonts/NormalFont.NormalFont")
    if not (uw_cls and canvas_cls and img_cls and txt_cls) then return nil end

    local ok_w, root_widget = pcall(function() return StaticConstructObject(uw_cls, pc) end)
    local ok_c, canvas = pcall(function() return StaticConstructObject(canvas_cls, root_widget) end)
    if not (ok_w and ok_c and is_valid(root_widget) and is_valid(canvas)) then return nil end
    pcall(function() root_widget.WidgetTree.RootWidget = canvas end)

    local function place(widget, ax, ay, x, y, w, h, z)
        local slot = canvas:AddChildToCanvas(widget)
        slot:SetAnchors({ Minimum = { X = ax, Y = ay }, Maximum = { X = ax, Y = ay } })
        slot:SetAlignment({ X = 0.5, Y = 0.5 })
        slot:SetPosition({ X = x, Y = y })
        slot:SetSize({ X = w, Y = h })
        slot:SetZOrder(z or 10)
        widget:SetVisibility(3)
        return slot
    end

    local function rect(ax, ay, x, y, w, h, color, z, angle)
        local img = StaticConstructObject(img_cls, root_widget)
        img:SetColorAndOpacity(color)
        local slot = place(img, ax, ay, x, y, w, h, z)
        if angle then
            pcall(function()
                img:SetRenderTransform({ Translation = { X = 0, Y = 0 }, Scale = { X = 1, Y = 1 }, Shear = { X = 0, Y = 0 }, Angle = angle })
            end)
        end
        return img, slot
    end

    local function label(ax, ay, x, y, w, h, str, size, color, justify, z)
        local tb = StaticConstructObject(txt_cls, root_widget)
        local f = tb.Font
        f.Size = size
        if font_obj then f.FontObject = font_obj end
        tb:SetFont(f)
        tb:SetText(FText(str))
        tb:SetJustification(justify or 1)
        tb:SetColorAndOpacity({ SpecifiedColor = color, ColorUseRule = 0 })
        tb:SetShadowOffset({ X = 2, Y = 2 })
        tb:SetShadowColorAndOpacity(INK)
        place(tb, ax, ay, x, y, w, h, z or 15)
        return tb
    end

    local ui = { root = root_widget, canvas = canvas }

    -- 1. Center shotgun crosshair (4 ticks + dot)
    ui.dot = rect(0.5, 0.5, 0, 0, 5, 5, WHITE, 20)
    ui.ch_top, ui.ch_top_s = rect(0.5, 0.5, 0, -22, 4, 16, WHITE, 20)
    ui.ch_bot, ui.ch_bot_s = rect(0.5, 0.5, 0, 22, 4, 16, WHITE, 20)
    ui.ch_lft, ui.ch_lft_s = rect(0.5, 0.5, -22, 0, 16, 4, WHITE, 20)
    ui.ch_rgt, ui.ch_rgt_s = rect(0.5, 0.5, 22, 0, 16, 4, WHITE, 20)

    -- 2. Hitmarker X (hidden until hit)
    ui.hm = {
        (rect(0.5, 0.5, -14, -14, 16, 4, GOLD, 25, 45)),
        (rect(0.5, 0.5, 14, -14, 16, 4, GOLD, 25, -45)),
        (rect(0.5, 0.5, -14, 14, 16, 4, GOLD, 25, -45)),
        (rect(0.5, 0.5, 14, 14, 16, 4, GOLD, 25, 45)),
    }
    for _, w in ipairs(ui.hm) do w:SetVisibility(1) end

    -- 3. Floating damage text
    ui.dmg = label(0.5, 0.5, 65, -42, 220, 48, "", 28, GOLD, 0, 26)
    ui.dmg:SetVisibility(1)

    -- 4. Bottom-center stylized Pump Shotgun viewmodel silhouette (with recoil + muzzle flash)
    local gun_canvas = StaticConstructObject(canvas_cls, root_widget)
    ui.gun_slot = place(gun_canvas, 0.5, 1.0, 220, -145, 520, 260, 12)
    ui.gun = gun_canvas
    local function gpart(x, y, w, h, col, angle, z)
        local img = StaticConstructObject(img_cls, root_widget)
        img:SetColorAndOpacity(col)
        local s = gun_canvas:AddChildToCanvas(img)
        s:SetAnchors({ Minimum = { X = 0.5, Y = 0.5 }, Maximum = { X = 0.5, Y = 0.5 } })
        s:SetAlignment({ X = 0.5, Y = 0.5 })
        s:SetPosition({ X = x, Y = y })
        s:SetSize({ X = w, Y = h })
        s:SetZOrder(z or 12)
        if angle then
            pcall(function()
                img:SetRenderTransform({ Translation = { X = 0, Y = 0 }, Scale = { X = 1, Y = 1 }, Shear = { X = 0, Y = 0 }, Angle = angle })
            end)
        end
        img:SetVisibility(3)
        return img, s
    end
    -- Muzzle flash burst (hidden until fire)
    ui.flash1 = gpart(-148, -42, 110, 40, FLASH, -18, 11)
    ui.flash2 = gpart(-148, -42, 46, 108, FLASH, 14, 11)
    ui.flash3 = gpart(-142, -42, 54, 54, WHITE, 45, 12)
    ui.flash1:SetVisibility(1); ui.flash2:SetVisibility(1); ui.flash3:SetVisibility(1)
    -- Barrel & under-tube
    gpart(-42, -26, 255, 22, STEEL, -8, 13)
    gpart(-42, -32, 240, 6, STEEL_HI, -8, 14)
    gpart(-32, -8, 175, 18, STEEL, -8, 13)
    -- Wooden pump foregrip (animated backward on cycle!)
    ui.pump, ui.pump_slot = gpart(-42, -2, 86, 28, WOOD, -8, 14)
    -- Receiver & grip & rear stock
    gpart(92, -6, 112, 44, STEEL, -8, 14)
    gpart(90, -14, 96, 10, STEEL_HI, -8, 15)
    gpart(150, 38, 42, 74, WOOD, -24, 13)
    gpart(185, 18, 110, 38, WOOD, -14, 13)

    -- 5. Bottom-right Fortnite Rare Pump Shotgun HUD slot card
    rect(1.0, 1.0, -175, -92, 290, 116, RARE_BLUE, 10)
    rect(1.0, 1.0, -175, -92, 278, 104, RARE_DARK, 11)
    ui.title = label(1.0, 1.0, -175, -120, 260, 34, "PUMP SHOTGUN", 22, CREAM, 1, 14)
    ui.ammo = label(1.0, 1.0, -175, -80, 260, 56, "5 / 5", 38, WHITE, 1, 14)
    ui.hint = label(1.0, 1.0, -175, -46, 270, 28, "LMB FIRE  |  R RELOAD  |  CTRL+SHIFT+P", 13, CREAM, 1, 14)

    pcall(function() root_widget:AddToViewport(80) end)
    return ui
end

function M.start(send_command, log_event)
    local function slog(sev, msg)
        if type(log_event) == "function" then
            pcall(log_event, sev, "pump_shotgun", msg)
        end
    end

    local state = {
        equipped = false,
        shells = MAX_SHELLS,
        next_fire = 0,
        reload_until = 0,
        flash_until = 0,
        hitmarker_until = 0,
        dmg_until = 0,
        recoil_until = 0,
        ui = nil,
        started = false,
    }

    local function destroy_ui()
        if state.ui and is_valid(state.ui.root) then
            pcall(function() state.ui.root:RemoveFromParent() end)
        end
        state.ui = nil
    end

    local function refresh_ui()
        local ui = state.ui
        if not ui or not is_valid(ui.root) then return end
        local now = os.clock()
        local reloading = state.reload_until > now
        pcall(function()
            if reloading then
                ui.ammo:SetText(FText("RELOADING..."))
                ui.ammo:SetColorAndOpacity({ SpecifiedColor = GOLD, ColorUseRule = 0 })
            else
                ui.ammo:SetText(FText(tostring(state.shells) .. " / " .. tostring(MAX_SHELLS)))
                ui.ammo:SetColorAndOpacity({ SpecifiedColor = state.shells <= 1 and GOLD or WHITE, ColorUseRule = 0 })
            end
        end)

        -- Crosshair bloom & muzzle flash & recoil kickback
        local kick = math.max(0.0, (state.recoil_until - now) / 0.25)
        local spread = 22 + kick * 28
        pcall(function()
            ui.ch_top_s:SetPosition({ X = 0, Y = -spread })
            ui.ch_bot_s:SetPosition({ X = 0, Y = spread })
            ui.ch_lft_s:SetPosition({ X = -spread, Y = 0 })
            ui.ch_rgt_s:SetPosition({ X = spread, Y = 0 })
            ui.gun_slot:SetPosition({ X = 220 + kick * 34, Y = -145 + kick * 28 })
            local pump_t = math.max(0.0, (state.next_fire - now) / PUMP_COOLDOWN)
            local pump_back = (pump_t > 0.25 and pump_t < 0.72) and math.sin((pump_t - 0.25) / 0.47 * math.pi) * 28 or 0
            ui.pump_slot:SetPosition({ X = -42 + pump_back, Y = -2 + pump_back * 0.14 })
        end)

        local flash_vis = now < state.flash_until and 3 or 1
        pcall(function()
            ui.flash1:SetVisibility(flash_vis)
            ui.flash2:SetVisibility(flash_vis)
            ui.flash3:SetVisibility(flash_vis)
        end)

        local hm_vis = now < state.hitmarker_until and 3 or 1
        for _, w in ipairs(ui.hm) do pcall(function() w:SetVisibility(hm_vis) end) end
        pcall(function() ui.dmg:SetVisibility(now < state.dmg_until and 3 or 1) end)
    end

    local function show_hit(dmg_text, color)
        local now = os.clock()
        state.hitmarker_until = now + 0.28
        state.dmg_until = now + 0.75
        if state.ui and is_valid(state.ui.dmg) then
            pcall(function()
                state.ui.dmg:SetText(FText(dmg_text))
                state.ui.dmg:SetColorAndOpacity({ SpecifiedColor = color or GOLD, ColorUseRule = 0 })
            end)
        end
    end

    local function start_reload()
        local now = os.clock()
        if state.reload_until > now or state.shells >= MAX_SHELLS then return end
        state.reload_until = now + RELOAD_TIME
        slog("INFO", "Pump Shotgun reloading shells=" .. tostring(state.shells))
    end

    local function knockback_actor(target, ray, push, lift)
        local pushed = false
        pcall(function()
            target:LaunchCharacter({ X = ray.fx * push, Y = ray.fy * push, Z = lift }, true, true)
            pushed = true
        end)
        if not pushed then
            local ok_l, tloc = pcall(function() return target:K2_GetActorLocation() end)
            if ok_l and tloc then
                pcall(function()
                    target:K2_TeleportTo(
                        { X = tloc.X + ray.fx * 240.0, Y = tloc.Y + ray.fy * 240.0, Z = tloc.Z + 35.0 },
                        { Pitch = 0, Yaw = ray.yaw, Roll = 0 }
                    )
                    pushed = true
                end)
            end
        end
        return pushed
    end

    local function fire()
        if not state.equipped then return false end
        local human, pc = get_local_human()
        if not human then return false end
        local now = os.clock()
        if state.reload_until > now or now < state.next_fire then return true end
        if state.shells <= 0 then
            start_reload()
            return true
        end

        state.shells = state.shells - 1
        state.next_fire = now + PUMP_COOLDOWN
        state.flash_until = now + 0.08
        state.recoil_until = now + 0.25

        -- Play shot sound via Python bridge (synthesized pump_shotgun.wav, drop-in replaceable)
        if type(send_command) == "function" then
            pcall(send_command, "play_shotgun_sound", { shells_left = state.shells })
        end
        slog("INFO", "Pump Shotgun fired shells_left=" .. tostring(state.shells))

        local ray = get_aim_ray(human, pc)
        if ray then
            local best_hit = nil
            local best_kind = nil
            local best_dot = HIT_CONE_DOT
            local best_dist = MAX_RANGE + 1.0

            -- 1. Check Neighbor (BP_Sosed_C)
            local n_ok, neighbor = pcall(FindFirstOf, "BP_Sosed_C")
            if n_ok and is_valid(neighbor) then
                local lok, nloc = pcall(function() return neighbor:K2_GetActorLocation() end)
                if lok and nloc then
                    local dot, dist = dot_target(ray, nloc)
                    if dot and dot >= HIT_CONE_DOT and dist < best_dist then
                        best_dot, best_dist, best_hit, best_kind = dot, dist, neighbor, "neighbor"
                        slog("INFO", "Shotgun hit Neighbor dist=" .. string.format("%.1f", dist) .. " dot=" .. string.format("%.3f", dot))
                    end
                end
            end

            -- 2. Check remote co-op player meshes (SkeletalMeshActor)
            if type(FindAllOf) == "function" then
                local s_ok, actors = pcall(FindAllOf, "SkeletalMeshActor")
                if s_ok and type(actors) == "table" then
                    for _, actor in ipairs(actors) do
                        if is_valid(actor) and actor ~= human then
                            local lok, aloc = pcall(function() return actor:K2_GetActorLocation() end)
                            if lok and aloc then
                                local dot, dist = dot_target(ray, aloc)
                                if dot and dot >= HIT_CONE_DOT and dist < best_dist then
                                    best_dot, best_dist, best_hit, best_kind = dot, dist, actor, "player"
                                    slog("INFO", "Shotgun hit remote player dist=" .. string.format("%.1f", dist) .. " dot=" .. string.format("%.3f", dot))
                                end
                            end
                        end
                    end
                end
            end

            if best_hit then
                local dmg = best_dot > 0.985 and 185 or 95
                if best_kind == "neighbor" then
                    knockback_actor(best_hit, ray, 980.0, 340.0)
                    show_hit(dmg >= 185 and ("CRIT -" .. dmg .. "!") or ("-" .. dmg), dmg >= 185 and GOLD or WHITE)
                else
                    knockback_actor(best_hit, ray, 780.0, 280.0)
                    show_hit("PLAYER -" .. dmg, dmg >= 185 and GOLD or WHITE)
                    if type(send_command) == "function" then
                        local n_ok2, name = pcall(function() return best_hit:GetFullName() end)
                        pcall(send_command, "shotgun_hit", {
                            target_kind = "player",
                            damage = dmg,
                            fx = ray.fx, fy = ray.fy,
                            target_name = n_ok2 and tostring(name) or "",
                        })
                    end
                end
            end
        end

        if state.shells <= 0 then
            start_reload()
        end
        refresh_ui()
        return true
    end

    local function tick()
        if not state.equipped then return end
        local human, pc = get_local_human()
        if not human then
            state.equipped = false
            destroy_ui()
            return
        end
        local now = os.clock()
        if state.reload_until > 0 and now >= state.reload_until then
            state.reload_until = 0
            state.shells = MAX_SHELLS
            slog("INFO", "Pump Shotgun reloaded shells=" .. tostring(state.shells))
        end
        if not state.ui or not is_valid(state.ui.root) then
            state.ui = build_overlay(pc)
        end
        refresh_ui()
    end

    if not state.started and type(LoopInGameThreadWithDelay) == "function" then
        state.started = true
        pcall(LoopInGameThreadWithDelay, 16, function()
            pcall(tick)
            return false
        end)
    end

    return {
        toggle = function()
            local human, pc = get_local_human()
            if not human then
                slog("INFO", "Secret combo ignored (not in gameplay).")
                return false
            end
            state.equipped = not state.equipped
            if state.equipped then
                state.ui = build_overlay(pc)
                slog("INFO", "SECRET UNLOCKED: Fortnite Pump Shotgun equipped!")
                refresh_ui()
            else
                destroy_ui()
                slog("INFO", "Pump Shotgun stowed.")
            end
            return state.equipped
        end,
        is_equipped = function() return state.equipped end,
        fire = fire,
        reload = function()
            if state.equipped then start_reload(); return true end
            return false
        end,
        stow = function()
            state.equipped = false
            destroy_ui()
        end,
    }
end

return M
