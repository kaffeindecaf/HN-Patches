-- 3rd Person / 1st Person camera toggle (F5) for Hello Neighbor (UE 4.20.2 / UE4SS).
local M = {}

local BACK_DIST = 245.0
local RIGHT_OFFSET = 46.0
local UP_OFFSET = 58.0
local MIN_DIST = 55.0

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

local function find_camera_component(human)
    for _, field in ipairs({ "Camera", "FirstPersonCamera", "CameraComponent", "FP_Camera" }) do
        local ok, comp = pcall(function() return human[field] end)
        if ok and is_valid(comp) then return comp end
    end
    local cam_cls = asset("/Script/Engine.CameraComponent")
    if cam_cls then
        local ok, comp = pcall(function() return human:GetComponentByClass(cam_cls) end)
        if ok and is_valid(comp) then return comp end
    end
    return nil
end

local function vec_copy(v)
    if v == nil then return nil end
    local ok, x, y, z = pcall(function() return v.X, v.Y, v.Z end)
    if ok and type(x) == "number" and type(y) == "number" and type(z) == "number" then
        return { X = x, Y = y, Z = z }
    end
    return nil
end

local function rot_copy(r)
    if r == nil then return nil end
    local ok, p, y, rl = pcall(function() return r.Pitch, r.Yaw, r.Roll end)
    if ok and type(p) == "number" and type(y) == "number" and type(rl) == "number" then
        return { Pitch = p, Yaw = y, Roll = rl }
    end
    return nil
end

local function show_toast(state, text)
    if StaticConstructObject == nil or FText == nil then return end
    if state.toast and is_valid(state.toast.root) then
        pcall(function() state.toast.text:SetText(FText(text)) end)
        state.toast.until_t = os.clock() + 1.4
        pcall(function() state.toast.root:SetVisibility(3) end)
        return
    end
    local uw_cls = asset("/Script/UMG.UserWidget")
    local tb_cls = asset("/Script/UMG.TextBlock")
    if not (uw_cls and tb_cls) then return end
    local _, pc = get_local_human()
    if not is_valid(pc) then return end
    local ok, root = pcall(function() return StaticConstructObject(uw_cls, pc) end)
    local tok, tb = pcall(function() return StaticConstructObject(tb_cls, root) end)
    if not (ok and tok and is_valid(root) and is_valid(tb)) then return end
    pcall(function()
        local tree = root.WidgetTree
        if is_valid(tree) then tree.RootWidget = tb end
        local f = tb.Font
        f.Size = 26
        local font_obj = asset("/Game/Fonts/NormalFont.NormalFont")
        if font_obj then f.FontObject = font_obj end
        tb:SetFont(f)
        tb:SetText(FText(text))
        tb:SetColorAndOpacity({ SpecifiedColor = { R = 1, G = 0.95, B = 0.72, A = 1 }, ColorUseRule = 0 })
        tb:SetShadowOffset({ X = 2, Y = 2 })
        tb:SetShadowColorAndOpacity({ R = 0, G = 0, B = 0, A = 0.8 })
        root:AddToViewport(85)
    end)
    state.toast = { root = root, text = tb, until_t = os.clock() + 1.4 }
end

function M.start(log_event)
    local function tlog(sev, msg)
        if type(log_event) == "function" then
            pcall(log_event, sev, "third_person", msg)
        end
    end

    local state = {
        enabled = false,
        human = nil,
        cam = nil,
        mesh = nil,
        saved_loc = nil,
        saved_rot = nil,
        saved_ctrl_rot = nil,
        saved_owner_no_see = nil,
        saved_hidden = nil,
        toast = nil,
        started = false,
    }

    local function restore_first_person(silent)
        if is_valid(state.cam) and state.saved_loc then
            pcall(function()
                state.cam:K2_SetRelativeLocation(state.saved_loc, false, {}, true)
            end)
            if state.saved_rot then
                pcall(function()
                    state.cam:K2_SetRelativeRotation(state.saved_rot, false, {}, true)
                end)
            end
            if state.saved_ctrl_rot ~= nil then
                pcall(function() state.cam.bUsePawnControlRotation = state.saved_ctrl_rot end)
            end
        end
        if is_valid(state.mesh) then
            if state.saved_owner_no_see ~= nil then
                pcall(function() state.mesh:SetOwnerNoSee(state.saved_owner_no_see) end)
            end
            if state.saved_hidden ~= nil then
                pcall(function() state.mesh:SetHiddenInGame(state.saved_hidden, false) end)
            end
        end
        state.enabled = false
        state.human = nil
        state.cam = nil
        state.mesh = nil
        state.saved_loc = nil
        state.saved_rot = nil
        state.saved_ctrl_rot = nil
        state.saved_owner_no_see = nil
        state.saved_hidden = nil
        if not silent then
            tlog("INFO", "Switched camera to 1st person.")
            show_toast(state, "1ST PERSON")
        end
    end

    local function capture_and_enable(human)
        local cam = find_camera_component(human)
        if not cam then
            tlog("WARN", "Cannot enable 3rd person: CameraComponent not found on BP_Human_C.")
            show_toast(state, "CAMERA UNAVAILABLE")
            return false
        end
        state.human = human
        state.cam = cam
        state.saved_loc = vec_copy(pcall(function() return cam.RelativeLocation end) and cam.RelativeLocation or nil) or { X = 0, Y = 0, Z = 64 }
        state.saved_rot = rot_copy(pcall(function() return cam.RelativeRotation end) and cam.RelativeRotation or nil)
        local ok_cr, cr = pcall(function() return cam.bUsePawnControlRotation end)
        state.saved_ctrl_rot = ok_cr and cr or nil

        local ok_mesh, mesh = pcall(function() return human.Mesh end)
        if ok_mesh and is_valid(mesh) then
            state.mesh = mesh
            local o_ok, ons = pcall(function() return mesh.bOwnerNoSee end)
            state.saved_owner_no_see = o_ok and ons or true
            local h_ok, hid = pcall(function() return mesh.bHiddenInGame end)
            state.saved_hidden = h_ok and hid or false
            pcall(function()
                mesh:SetOwnerNoSee(false)
                mesh:SetHiddenInGame(false, false)
                mesh:SetVisibility(true, true)
            end)
        end
        state.enabled = true
        tlog("INFO", "Switched camera to 3rd person.")
        show_toast(state, "3RD PERSON (F5)")
        return true
    end

    local function update_camera()
        local now = os.clock()
        if state.toast and is_valid(state.toast.root) and now > state.toast.until_t then
            pcall(function() state.toast.root:SetVisibility(1) end)
        end
        if not state.enabled then return end
        local human, pc = get_local_human()
        if not human or human ~= state.human or not is_valid(state.cam) then
            restore_first_person(true)
            return
        end
        local cut_ok, in_cut = pcall(function() return human:IsPlayCutScene() end)
        local uw_ok, in_water = pcall(function() return human:IsUnderWater() end)
        if (cut_ok and in_cut == true) or (uw_ok and in_water == true) then
            restore_first_person(true)
            return
        end

        local ok_rot, ctrl_rot = pcall(function() return pc:GetControlRotation() end)
        local ok_loc, hloc = pcall(function() return human:K2_GetActorLocation() end)
        if not (ok_rot and ok_loc and ctrl_rot and hloc) then return end

        local pitch = math.rad(ctrl_rot.Pitch or 0)
        local yaw = math.rad(ctrl_rot.Yaw or 0)
        local cp, sp = math.cos(pitch), math.sin(pitch)
        local cy, sy = math.cos(yaw), math.sin(yaw)

        -- Forward & right unit vectors from control rotation
        local fx, fy, fz = cp * cy, cp * sy, sp
        local rx, ry = -sy, cy

        local origin = {
            X = hloc.X + rx * RIGHT_OFFSET,
            Y = hloc.Y + ry * RIGHT_OFFSET,
            Z = hloc.Z + UP_OFFSET,
        }
        local desired = {
            X = origin.X - fx * BACK_DIST,
            Y = origin.Y - fy * BACK_DIST,
            Z = origin.Z - fz * BACK_DIST,
        }

        -- Wall-clip check via KismetSystemLibrary:LineTraceSingle
        local target = desired
        local ksl = asset("/Script/Engine.Default__KismetSystemLibrary")
        if ksl then
            local ok_hit, did_hit, hit_res = pcall(function()
                return ksl:LineTraceSingle(
                    human, origin, desired, 0, false, { human }, 0, {}, true,
                    { R = 1, G = 0, B = 0, A = 1 }, { R = 0, G = 1, B = 0, A = 1 }, 0.0
                )
            end)
            if ok_hit and did_hit == true and hit_res ~= nil then
                local lok, hx, hy, hz = pcall(function()
                    return hit_res.ImpactPoint.X, hit_res.ImpactPoint.Y, hit_res.ImpactPoint.Z
                end)
                if lok and type(hx) == "number" then
                    local dx, dy, dz = hx - origin.X, hy - origin.Y, hz - origin.Z
                    local d = math.sqrt(dx * dx + dy * dy + dz * dz)
                    local pull = math.max(MIN_DIST, d - 18.0)
                    local scale = d > 1.0 and (pull / d) or 0.0
                    target = {
                        X = origin.X + dx * scale,
                        Y = origin.Y + dy * scale,
                        Z = origin.Z + dz * scale,
                    }
                end
            end
        end

        pcall(function()
            state.cam.bUsePawnControlRotation = true
            state.cam:K2_SetWorldLocationAndRotation(
                target,
                { Pitch = ctrl_rot.Pitch or 0, Yaw = ctrl_rot.Yaw or 0, Roll = 0 },
                false, {}, true
            )
        end)
    end

    if not state.started and type(LoopInGameThreadWithDelay) == "function" then
        state.started = true
        pcall(LoopInGameThreadWithDelay, 16, function()
            pcall(update_camera)
            return false
        end)
    end

    return {
        toggle = function()
            local human = get_local_human()
            if not human then
                tlog("INFO", "F5 ignored (not in gameplay).")
                return false
            end
            if state.enabled then
                restore_first_person(false)
                return false
            else
                return capture_and_enable(human)
            end
        end,
        is_enabled = function() return state.enabled end,
        disable = function() restore_first_person(true) end,
    }
end

return M
