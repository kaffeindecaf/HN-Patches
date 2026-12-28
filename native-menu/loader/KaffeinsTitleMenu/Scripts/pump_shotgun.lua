-- Secret Pump Shotgun Easter Egg (Ctrl+Shift+P) for Kaffeins Patches.
-- Equips a Fortnite-inspired Pump Shotgun UI overlay with crosshair, hitmarker, ammo card,
-- stylized barrel/pump silhouette with recoil & muzzle flash, shot audio via the companion bridge,
-- and hitscan knockback against the Neighbor (BP_Sosed_C) and remote co-op players.
local M = {}

local MAX_SHELLS = 5
local PUMP_COOLDOWN = 0.72
local RELOAD_TIME = 1.55
local MAX_RANGE = 2400.0
local HIT_CONE_DOT = 0.987 -- approximately nine degrees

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

-- Only keep names across frames. UE4SS wrappers for spawned actors can
-- outlive their world when a level changes.
local carried = {}
local function carry(owner, mesh, equipped, yaw, pitch, camera, kick, slog)
    local key = owner:GetFullName()
    local name = carried[key]
    if not name and not equipped then return end
    local gun
    if name then
        local attached={}
        owner:GetAttachedActors(attached)
        for _,item in pairs(attached) do
            local a=item:get()
            if a and a:GetFullName()==name then gun=a; break end
        end
    end
    if not gun or gun:GetAddress()==0 then
        if name then carried[key]=nil; error("Lost gun "..name) end
        if not equipped then return end
        local gs = StaticFindObject("/Script/Engine.Default__GameplayStatics")
        local registry = StaticFindObject("/Script/AssetRegistry.Default__AssetRegistryHelpers")
        local model = registry:GetAsset({ObjectPath=FName("/Game/KPSkins/KPPump.KPPump"),
            PackageName=FName("/Game/KPSkins/KPPump"), PackagePath=FName("/Game/KPSkins"),
            AssetName=FName("KPPump"), AssetClass=FName("StaticMesh")})
        if not model or model:GetAddress()==0 then error("Missing KPPump mesh") end
        local tr = {Translation=owner:K2_GetActorLocation(),Rotation={X=0,Y=0,Z=0,W=1},Scale3D={X=1,Y=1,Z=1}}
        local a = gs:BeginDeferredActorSpawnFromClass(owner,StaticFindObject("/Script/Engine.StaticMeshActor"),tr,1,owner)
        a.StaticMeshComponent.Mobility=2
        gun = gs:FinishSpawningActor(a,tr)
        local full = gun:GetFullName()
        carried[key] = full
        gun:SetActorEnableCollision(false)
        local comp = gun.StaticMeshComponent
        comp.Mobility=2
        comp:SetCollisionEnabled(0)
        comp:SetStaticMesh(model)
        gun:K2_AttachToComponent(mesh,FName("DEF-hand_R"),2,2,1,false)
        local parent = gun:GetAttachParentActor()
        if not parent or parent:GetAddress() ~= owner:GetAddress() then
            gun:K2_DestroyActor()
            carried[key]=nil
            error("Hand attachment failed")
        end
        slog("INFO","Mounted "..full.." on "..key)
    end
    if not equipped then
        carried[key] = nil
        gun:K2_DestroyActor()
        return
    end
    local pos = mesh:GetSocketLocation(FName("DEF-hand_R"))
    if camera then
        local y,p = math.rad(yaw),math.rad(pitch)
        local f = 21 - 5*kick
        local d = f*math.cos(p)+16*math.sin(p)
        pos = {X=camera.X+d*math.cos(y)-12*math.sin(y), Y=camera.Y+d*math.sin(y)+12*math.cos(y),
               Z=camera.Z+f*math.sin(p)-16*math.cos(p)}
        yaw = yaw-5
    end
    gun:K2_SetActorLocationAndRotation(pos,{Pitch=pitch+7*kick,Yaw=yaw,Roll=0},false,{},true)
end

local function get_aim_ray(human, pc)
    local ok_rot, rot = pcall(function() return pc:GetControlRotation() end)
    local ok_loc, loc = pcall(function() return human:K2_GetActorLocation() end)
    if not (ok_rot and ok_loc and rot and loc) then return nil end
    local ok, camera = pcall(function() return pc.PlayerCameraManager:GetCameraLocation() end)
    if ok and camera then
        loc = {X=camera.X,Y=camera.Y,Z=camera.Z-58}
        rot = pc.PlayerCameraManager:GetCameraRotation()
    end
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

local function is_default_object(obj)
    local ok, name = pcall(function() return obj:GetFullName() end)
    return ok and type(name) == "string" and name:find("Default__", 1, true) ~= nil
end

local function get_world_addr(actor)
    if actor == nil then return nil end
    local ok_w, w = pcall(function() return actor:GetWorld() end)
    if not ok_w or w == nil then return nil end
    local ok_a, addr = pcall(function() return w:GetAddress() end)
    if ok_a and addr ~= nil then return addr end
    return nil
end

local function find_neighbor(human, coop)
    if coop and is_valid(coop.neighbor) and not is_default_object(coop.neighbor) then
        return coop.neighbor
    end
    if type(FindAllOf) ~= "function" then
        if type(FindFirstOf) == "function" then
            local ok, n = pcall(FindFirstOf, "BP_Sosed_C")
            if ok and is_valid(n) and not is_default_object(n) then return n end
        end
        return nil
    end

    local ok_all, list = pcall(FindAllOf, "BP_Sosed_C")
    if not ok_all or not list then return nil end

    local human_world = get_world_addr(human)
    local ok_hloc, hloc = pcall(function() return human:K2_GetActorLocation() end)
    if not ok_hloc then hloc = nil end

    local best_n = nil
    local best_d2 = nil
    for _, n in ipairs(list) do
        if is_valid(n) and not is_default_object(n) then
            local same_world = true
            if human_world ~= nil then
                local nw = get_world_addr(n)
                if nw ~= nil and nw ~= human_world then
                    same_world = false
                end
            end
            if same_world then
                if hloc then
                    local ok_nl, nloc = pcall(function() return n:K2_GetActorLocation() end)
                    if ok_nl and nloc then
                        local dx = (nloc.X or 0) - (hloc.X or 0)
                        local dy = (nloc.Y or 0) - (hloc.Y or 0)
                        local dz = (nloc.Z or 0) - (hloc.Z or 0)
                        local d2 = dx * dx + dy * dy + dz * dz
                        if not best_d2 or d2 < best_d2 then
                            best_d2 = d2
                            best_n = n
                        end
                    end
                elseif not best_n then
                    best_n = n
                end
            end
        end
    end
    return best_n
end

local function dot_target(ray, tloc)
    local dx = tloc.X - ray.ox
    local dy = tloc.Y - ray.oy
    local best_dot, best_dist = nil, nil
    for _, z_off in ipairs({ -25.0, 0.0, 28.0, 58.0 }) do
        local dz = (tloc.Z + z_off) - ray.oz
        local dist = math.sqrt(dx * dx + dy * dy + dz * dz)
        if dist >= 1.0 and dist <= MAX_RANGE then
            local dot = (dx * ray.fx + dy * ray.fy + dz * ray.fz) / dist
            if not best_dot or dot > best_dot then
                best_dot, best_dist = dot, dist
            end
        end
    end
    return best_dot, best_dist
end

local function find_live_hud()
    if type(FindAllOf) ~= "function" then return nil, nil, nil end
    for _, class_name in ipairs({ "BP_Cursor_C", "BP_Inventory_C" }) do
        local ok_all, list = pcall(FindAllOf, class_name)
        if ok_all and list then
            for _, hud in ipairs(list) do
                if is_valid(hud) then
                    local ok_v, vis = pcall(function() return hud:IsInViewport() and hud:IsVisible() end)
                    if ok_v and vis == true then
                        local ok_t, tree = pcall(function() return hud.WidgetTree end)
                        if ok_t and is_valid(tree) then
                            local ok_r, root_w = pcall(function() return tree.RootWidget end)
                            if ok_r and is_valid(root_w) then
                                return hud, tree, class_name
                            end
                        end
                    end
                end
            end
        end
    end
    return nil, nil, nil
end

local function build_overlay(slog, warn_on_missing)
    if StaticConstructObject == nil or FText == nil then return nil end
    local canvas_cls = asset("/Script/UMG.CanvasPanel")
    local img_cls = asset("/Script/UMG.Image")
    local txt_cls = asset("/Script/UMG.TextBlock")
    local font_obj = asset("/Engine/EngineFonts/Roboto.Roboto")
    if not (canvas_cls and img_cls and txt_cls) then
        if warn_on_missing and slog then
            slog("WARN", "Pump Shotgun HUD missing UMG classes")
        end
        return nil
    end

    local hud, tree, class_name = find_live_hud()
    if not (hud and tree) then
        if warn_on_missing and slog then
            slog("WARN", "Pump Shotgun HUD skipped: no visible BP_Cursor_C or BP_Inventory_C")
        end
        return nil
    end

    local ok_c, canvas = pcall(function() return StaticConstructObject(canvas_cls, tree) end)
    if not (ok_c and canvas and canvas:GetAddress()~=0) then
        if warn_on_missing and slog then
            slog("WARN", "Pump Shotgun HUD failed to construct root CanvasPanel")
        end
        return nil
    end

    local ok_slot, root_slot = pcall(function() return tree.RootWidget:AddChildToCanvas(canvas) end)
    if not (ok_slot and root_slot ~= nil) then
        if warn_on_missing and slog then
            slog("WARN", "Pump Shotgun HUD failed to attach canvas to " .. tostring(class_name))
        end
        return nil
    end

    pcall(function()
        root_slot:SetAnchors({ Minimum = { X = 0.0, Y = 0.0 }, Maximum = { X = 1.0, Y = 1.0 } })
        root_slot:SetAlignment({ X = 0.0, Y = 0.0 })
    end)
    local ok_off = pcall(function()
        root_slot:SetOffsets({ Left = 0.0, Top = 0.0, Right = 0.0, Bottom = 0.0 })
    end)
    if not ok_off then
        pcall(function()
            root_slot:SetPosition({ X = 0.0, Y = 0.0 })
            root_slot:SetSize({ X = 1920.0, Y = 1080.0 })
        end)
    end
    pcall(function() root_slot:SetZOrder(85) end)
    pcall(function() canvas:SetVisibility(3) end)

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
        local img = StaticConstructObject(img_cls, tree)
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
        local tb = StaticConstructObject(txt_cls, tree)
        local f = tb.Font
        f.Size = size
        if font_obj then f.FontObject = font_obj end
        if font_obj then f.TypefaceFontName=FName("Bold") end
        tb:SetFont(f)
        tb:SetRenderTransform({Translation={X=0,Y=0},Scale={X=.92,Y=1},Shear={X=-8,Y=0},Angle=0})
        tb:SetText(FText(str))
        tb:SetJustification(justify or 1)
        tb:SetColorAndOpacity({ SpecifiedColor = color, ColorUseRule = 0 })
        tb:SetShadowOffset({ X = 2, Y = 2 })
        tb:SetShadowColorAndOpacity(INK)
        place(tb, ax, ay, x, y, w, h, z or 15)
        return tb
    end

    local ui = { root = canvas, canvas = canvas, hud = hud, tree = tree, hud_class = class_name, root_slot = root_slot }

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
    ui.dmg = label(0.5, 0.5, 135, -42, 360, 48, "", 28, GOLD, 0, 26)
    ui.dmg:SetVisibility(1)

    -- Selected slot with a diagonal pump profile and brass shell indicators.
    local x,y = -106,-102
    rect(1,1,x+2,y+4,118,118,INK,9)
    rect(1,1,x,y,116,116,WHITE,10)
    rect(1,1,x,y,108,108,RARE_DARK,11)
    for i=0,11 do
        local t=i/11
        rect(1,1,x,y-49.5+i*9,108,9,{R=.018+t*.04,G=.08+t*.32,B=.33+t*.61,A=.98},12)
    end
    local function part(dx,dy,w,h,col,a,z)
        rect(1,1,x+.81*dx+.59*dy,y-.59*dx+.81*dy,w,h,col,z or 16,-36+(a or 0))
    end
    part(2,1,104,10,INK,0,13)
    part(-38,6,36,13,WOOD,-12)
    part(-54,9,5,16,STEEL)
    part(-32,1,23,4,GOLD,-12)
    part(-18,10,7,17,WOOD,22)
    part(30,-3,58,6,STEEL)
    part(28,-6,57,2,WHITE)
    part(24,4,43,5,STEEL_HI)
    part(22,4,25,9,WOOD)
    for i=12,32,4 do part(i,4,1,8,GOLD) end
    part(-5,0,27,15,STEEL)
    part(-6,-6,26,3,STEEL_HI)
    part(-3,-1,12,4,INK)
    part(55,-7,3,3,GOLD)
    rect(1,1,x,y+50,108,6,RARE_BLUE,18)
    ui.ammo=label(1,1,-292,-121,86,74,"5",44,WHITE,2,16)
    rect(1,1,-236,-119,3,36,WHITE,15,13)
    label(1,1,-203,-117,52,48,"∞",28,WHITE,1,16)
    ui.title=label(1,1,-292,-69,220,35,"PUMP SHOTGUN",17,WHITE,2,16)
    ui.shells={}
    for i=1,MAX_SHELLS do
        local sx=-275+(i-1)*11
        ui.shells[i]=rect(1,1,sx,-89,7,11,WHITE,16)
        rect(1,1,sx,-83,9,3,GOLD,17)
    end
    ui.flash1=rect(.5,.5,34,32,46,8,FLASH,18,30)
    ui.flash2=rect(.5,.5,34,32,46,8,FLASH,18,-40)
    ui.flash3=rect(.5,.5,34,32,16,16,WHITE,19,45)

    if slog then
        slog("INFO", "Pump Shotgun HUD attached to " .. tostring(class_name))
    end
    return ui
end

function M.start(send_command, log_event, get_coop, controller, blocked, third_person)
    local function get_local_human()
        local pc = controller()
        if not is_valid(pc) then return end
        local h = pc:K2_GetPawn()
        if is_valid(h) and h:IsA(StaticFindObject("/Script/HelloNeighbor.Human")) then return h,pc end
    end
    local function allowed(h)
        if blocked() or h:IsUnderWater() then return false end
        local gs = StaticFindObject("/Script/Engine.Default__GameplayStatics")
        if gs:IsGamePaused(h) or h:IsPlayCutScene() then return false end
        local c = get_coop()
        return not c or not (c.knockdown or c.catch_active or c.inCut)
    end
    local function slog(sev, msg)
        if type(log_event) == "function" then
            pcall(log_event, sev, "pump_shotgun", msg)
        end
    end

    local retry = {}
    local function mount(owner,mesh,on,yaw,pitch,camera,kick)
        local key = owner:GetFullName()
        if not on and not carried[key] then return end
        if on and os.clock() < (retry[key] or 0) then return end
        local ok,err = pcall(carry,owner,mesh,on,yaw,pitch,camera,kick,slog)
        if not ok then
            retry[key] = os.clock()+3
            slog("WARN","Carry failed "..tostring(err))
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
        last_hud_warn = -10,
        ui = nil,
        started = false,
        get_coop = get_coop,
    }

    local function destroy_ui()
        if state.ui then
            local old = state.ui
            state.ui = nil
            if is_valid(old.hud) then
                pcall(function() old.root:RemoveFromParent() end)
            end
        end
    end

    local function refresh_ui()
        local ui = state.ui
        if not ui then return end
        local now = os.clock()
        local reloading = state.reload_until > now
        if ui.count ~= state.shells or ui.loading ~= reloading then
            ui.ammo:SetText(FText(tostring(state.shells)))
            ui.ammo:SetColorAndOpacity({SpecifiedColor=state.shells<=1 and GOLD or WHITE,ColorUseRule=0})
            ui.title:SetText(FText(reloading and "RELOADING" or "PUMP SHOTGUN"))
            for i,w in ipairs(ui.shells) do w:SetColorAndOpacity(i<=state.shells and WHITE or INK) end
            ui.count,ui.loading=state.shells,reloading
        end
        -- Crosshair bloom & muzzle flash & recoil kickback
        local kick = math.max(0.0, (state.recoil_until - now) / 0.25)
        local spread = 22 + kick * 28
        pcall(function()
            ui.ch_top_s:SetPosition({ X = 0, Y = -spread })
            ui.ch_bot_s:SetPosition({ X = 0, Y = spread })
            ui.ch_lft_s:SetPosition({ X = -spread, Y = 0 })
            ui.ch_rgt_s:SetPosition({ X = spread, Y = 0 })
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
        if state.ui and is_valid(state.ui.hud) then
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

    local function knockback_neighbor(target, ray)
        local launched = pcall(function()
            target:LaunchCharacter({ X = ray.fx * 1100.0, Y = ray.fy * 1100.0, Z = 380.0 }, true, true)
        end)
        local teleported = false
        if not launched then
            local ok_l, tloc = pcall(function() return target:K2_GetActorLocation() end)
            if ok_l and tloc then
                teleported = pcall(function()
                    target:K2_TeleportTo(
                        { X = tloc.X + ray.fx * 160.0, Y = tloc.Y + ray.fy * 160.0, Z = tloc.Z + 25.0 },
                        { Pitch = 0, Yaw = ray.yaw, Roll = 0 }
                    )
                end)
            end
        end
        local state_reset = pcall(function() target:SetState(0) end)
        return launched, teleported, state_reset
    end

    local function fire()
        if not state.equipped then return false end
        local human, pc = get_local_human()
        if not human or not allowed(human) then return false end
        local now = os.clock()
        if now < state.next_fire then return true end
        if state.reload_until > now and state.shells == 0 then return true end
        state.reload_until = 0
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
            local best_target_id = nil
            local best_kind = nil
            local best_dot = HIT_CONE_DOT
            local best_dist = MAX_RANGE + 1.0

            local coop = type(state.get_coop) == "function" and state.get_coop() or nil

            -- 1. Check Neighbor (BP_Sosed_C)
            local neighbor = find_neighbor(human, coop)
            if is_valid(neighbor) then
                local lok, nloc = pcall(function() return neighbor:K2_GetActorLocation() end)
                if lok and nloc then
                    local dot, dist = dot_target(ray, nloc)
                    if dot and dot >= HIT_CONE_DOT and dist < best_dist then
                        best_dot, best_dist, best_hit, best_target_id, best_kind = dot, dist, neighbor, nil, "neighbor"
                    end
                end
            end

            -- 2. Check live co-op remote players directly via coop.motion
            if coop and coop.matching_map and type(coop.motion) == "table" then
                local me = coop.replica and coop.replica.me or nil
                for id, track in pairs(coop.motion) do
                    if id ~= "0" and id ~= me and type(track) == "table" and not track.cut then
                        local p = track.draw or (type(track.samples) == "table" and track.samples[#track.samples])
                        if type(p) == "table" and type(p.x) == "number" and type(p.y) == "number" and type(p.z) == "number" then
                            local dot, dist = dot_target(ray, { X = p.x, Y = p.y, Z = p.z })
                            if dot and dot >= HIT_CONE_DOT and dist < best_dist then
                                best_dot, best_dist, best_hit, best_target_id, best_kind = dot, dist, nil, id, "player"
                            end
                        end
                    end
                end
            end

            if best_kind == "neighbor" and best_hit then
                local dmg = best_dot > 0.997 and 185 or 95
                local launched, teleported, state_reset = knockback_neighbor(best_hit, ray)
                show_hit(dmg >= 185 and ("CRIT -" .. dmg .. "!") or ("-" .. dmg), dmg >= 185 and GOLD or WHITE)
                slog("INFO", "Shotgun hit Neighbor dmg=" .. tostring(dmg)
                    .. " dist=" .. string.format("%.1f", best_dist)
                    .. " dot=" .. string.format("%.3f", best_dot)
                    .. " launch=" .. tostring(launched)
                    .. " tp=" .. tostring(teleported)
                    .. " state_reset=" .. tostring(state_reset))
            elseif best_kind == "player" and best_target_id then
                local dmg = best_dot > 0.997 and 185 or 95
                slog("INFO", "Shotgun hit request id=" .. tostring(best_target_id)
                    .. " dist=" .. string.format("%.1f", best_dist)
                    .. " dot=" .. string.format("%.3f", best_dot))
                show_hit(tostring(dmg), GOLD)
                if type(send_command) == "function" then
                    pcall(send_command, "shotgun_hit", {
                        target_kind = "player",
                        target_id = best_target_id,
                        damage = dmg,
                        fx = ray.fx,
                        fy = ray.fy,
                    })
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
        local hud_ok = state.ui and is_valid(state.ui.hud)
        if hud_ok then
            local ok_v, still_vis = pcall(function()
                return state.ui.hud:IsInViewport() and state.ui.hud:IsVisible()
            end)
            if ok_v and still_vis ~= true then
                hud_ok = false
            end
        end
        local ready = allowed(human)
        local cam = pc.PlayerCameraManager
        local rot = cam:GetCameraRotation()
        mount(human,human.Mesh,ready,rot.Yaw,rot.Pitch,not third_person() and cam:GetCameraLocation() or nil,
            math.max(0,(state.recoil_until-now)/0.25))
        if ready and now>=state.next_fire and now>=state.reload_until then
            local ok,held=pcall(function() return pc:IsInputKeyDown({KeyName=FName("LeftMouseButton")}) end)
            if ok and held then fire() end
        end
        if not hud_ok then
            destroy_ui()
            if now >= (state.next_hud_retry or 0) then
                state.next_hud_retry = now + 0.5
                local should_warn = (now - state.last_hud_warn) >= 2.0
                state.ui = build_overlay(slog, should_warn)
                if not state.ui and should_warn then
                    state.last_hud_warn = now
                end
            end
        end
        refresh_ui()
    end

    if not state.started and type(LoopInGameThreadWithDelay) == "function" then
        state.started = true
        pcall(LoopInGameThreadWithDelay, 16, function()
            local ok,err = pcall(tick)
            if not ok and os.clock() >= (state.warn or 0) then
                state.warn=os.clock()+3
                slog("WARN",tostring(err))
            end
            return false
        end)
    end

    return {
        toggle = function()
            local human = get_local_human()
            if not human then
                slog("INFO", "Secret combo ignored (not in gameplay).")
                return false
            end
            state.equipped = not state.equipped
            if state.equipped then
                destroy_ui()
                state.ui = build_overlay(slog, true)
                slog("INFO", "SECRET UNLOCKED: Fortnite Pump Shotgun equipped!")
                refresh_ui()
            else
                destroy_ui()
                mount(human,human.Mesh,false)
                slog("INFO", "Pump Shotgun stowed.")
            end
            return state.equipped
        end,
        remote = function(actor,on,yaw)
            mount(actor,actor.SkeletalMeshComponent,on,yaw,0,nil,0)
        end,
        is_equipped = function() return state.equipped end,
        fire = fire,
        reload = function()
            if state.equipped then start_reload(); return true end
            return false
        end,
        stow = function()
            local h=get_local_human()
            if h then mount(h,h.Mesh,false) end
            state.equipped = false
            destroy_ui()
        end,
    }
end

return M
