-- 3rd Person / 1st Person camera toggle (F5) for Hello Neighbor (UE 4.20.2 / UE4SS).
-- Offset only the render camera. The pawn camera stays at the stock eye position
-- used by the game's interaction and inventory code.
local M = {}

local BACK_DIST = 205.0
local RIGHT_OFFSET = 42.0
local UP_OFFSET = 48.0
local MIN_DIST = 55.0
local VIS_ENFORCE_INTERVAL = 0.25
-- Moving this stock painting exposes the low passage in the Act 1 house.
local PAINTING_HOLE = {X = -2771.1, Y = 1974.3, Z = 904.2}
local PAINTING_PATH = "/Game/Maps/Act1/NeighborHouseContent.NeighborHouseContent:PersistentLevel.BP_Picture_set_28"
local HURDLE_LIFT_TIME, HURDLE_CROSS_TIME = 0.18, 0.26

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

local function same_object(a, b)
    if not (is_valid(a) and is_valid(b)) then return false end
    if a == b then return true end
    local ok, matches = pcall(function() return a:GetAddress() == b:GetAddress() end)
    return ok and matches
end

local function actor_address(actor)
    if actor == nil then return nil end
    local ok, address = pcall(function() return actor:GetAddress() end)
    return ok and address ~= 0 and address or nil
end

local function spawned_camera_id(actor)
    local address = actor_address(actor)
    if not address then return nil end
    local ok, name = pcall(function() return actor:GetFullName() end)
    if ok and type(name) == "string" and name:match("^CameraActor ") then return address end
end

local function enforce_mesh_visible(mesh)
    if not is_valid(mesh) then return end
    pcall(function() mesh:SetOwnerNoSee(false) end)
    pcall(function() mesh:SetHiddenInGame(false, false) end)
    pcall(function() mesh:SetVisibility(true, true) end)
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

local TRACE_COLOR = {R = 0, G = 0, B = 0, A = 0}
local function trace_line(ksl, human, start_pos, end_pos, channel)
    if not is_valid(ksl) then return nil, false end
    local hit = {}
    local ok, blocked, returned = pcall(function()
        return ksl:LineTraceSingle(human, start_pos, end_pos, channel, false, {human},
            0, hit, true, TRACE_COLOR, TRACE_COLOR, 0)
    end)
    if not ok or type(blocked) ~= "boolean" then return nil, false end
    if not blocked then return nil, true end
    return returned or hit, true
end

local function clear_capsule_path(ksl, human, from, to, radius, half_height, profile)
    local hit = {}
    local ok, blocked = pcall(function()
        return ksl:CapsuleTraceSingleByProfile(human, from, to, radius, half_height, profile,
            false, {human}, 0, hit, true, TRACE_COLOR, TRACE_COLOR, 0)
    end)
    return ok and blocked == false
end

local function find_hud_canvas()
    if type(FindAllOf) ~= "function" then return nil, nil, nil end
    for _, class in ipairs({ "BP_Cursor_C", "BP_Inventory_C" }) do
        local ok_all, list = pcall(FindAllOf, class)
        if ok_all and type(list) == "table" then
            for _, hud in ipairs(list) do
                if is_valid(hud) then
                    local ok_vis, in_vp, vis = pcall(function()
                        return hud:IsInViewport(), hud:IsVisible()
                    end)
                    if ok_vis and in_vp == true and vis == true then
                        local ok_tree, tree = pcall(function() return hud.WidgetTree end)
                        if ok_tree and is_valid(tree) then
                            local ok_root, root = pcall(function() return tree.RootWidget end)
                            if ok_root and is_valid(root) then
                                return hud, tree, root
                            end
                        end
                    end
                end
            end
        end
    end
    return nil, nil, nil
end

local function clear_toast(state)
    local t = state.toast
    if not t then return end
    state.toast = nil
    if is_valid(t.tb) then
        pcall(function() t.tb:SetVisibility(1) end)
        if is_valid(t.hud) then
            pcall(function() t.tb:RemoveFromParent() end)
        end
    end
end

local function show_toast(state, text)
    if StaticConstructObject == nil or FText == nil then return end
    local t = state.toast
    if t and is_valid(t.hud) and is_valid(t.tb) then
        local ok_vis, in_vp, vis = pcall(function()
            return t.hud:IsInViewport(), t.hud:IsVisible()
        end)
        if ok_vis and in_vp == true and vis == true then
            pcall(function() t.tb:SetText(FText(text)) end)
            pcall(function() t.tb:SetVisibility(3) end)
            t.until_t = os.clock() + 1.6
            return
        end
    end

    clear_toast(state)

    local hud, tree, canvas = find_hud_canvas()
    if not (hud and tree and canvas) then return end
    local tb_cls = asset("/Script/UMG.TextBlock")
    if not tb_cls then return end

    local ok_tb, tb = pcall(StaticConstructObject, tb_cls, tree)
    if not (ok_tb and is_valid(tb)) then return end

    local ok_add, slot = pcall(function() return canvas:AddChildToCanvas(tb) end)
    if not (ok_add and slot ~= nil) then return end

    pcall(function()
        slot:SetAnchors({ Minimum = { X = 0.5, Y = 0.0 }, Maximum = { X = 0.5, Y = 0.0 } })
        slot:SetAlignment({ X = 0.5, Y = 0.0 })
        slot:SetPosition({ X = 0, Y = 42 })
        slot:SetSize({ X = 480, Y = 64 })
        slot:SetZOrder(950)
        local f = tb.Font
        if f ~= nil then
            f.Size = 30
            local font_obj = asset("/Game/Fonts/NormalFont.NormalFont")
            if font_obj then f.FontObject = font_obj end
            tb:SetFont(f)
        end
        tb:SetText(FText(text))
        tb:SetJustification(1)
        tb:SetColorAndOpacity({ SpecifiedColor = { R = 1, G = 0.93, B = 0.73, A = 1 }, ColorUseRule = 0 })
        tb:SetShadowOffset({ X = 2, Y = 3 })
        tb:SetShadowColorAndOpacity({ R = 0, G = 0, B = 0, A = 0.85 })
        tb:SetVisibility(3)
    end)

    state.toast = { hud = hud, tb = tb, until_t = os.clock() + 1.6 }
end

function M.start(log_event, face, controller)
    local function tlog(sev, msg)
        if type(log_event) == "function" then
            pcall(log_event, sev, "third_person", msg)
        end
    end

    local state = {
        enabled = false,
        human_id = nil,
        camera_id = nil,
        eye = nil,
        mesh_id = nil,
        saved_owner_no_see = nil,
        saved_hidden = nil,
        last_vis_t = 0,
        ksl = nil,
        current_dist = BACK_DIST,
        last_tick_t = nil,
        toast = nil,
        started = false,
    }

    local function get_local_human()
        -- Get the currently possessed pawn after travel, respawns and cutscenes.
        if controller then
            local pc = controller()
            if not is_valid(pc) then return end
            local h = pc:K2_GetPawn()
            if is_valid(h) and h:IsA(StaticFindObject("/Script/HelloNeighbor.Human")) then return h, pc end
            return nil, pc
        end
        local h = FindFirstOf("BP_Human_C")
        if not is_valid(h) then return end
        local pc = h:GetController()
        if is_valid(pc) and pc:IsLocalPlayerController() and pc:K2_GetPawn() == h then return h, pc end
    end

    local function sync_local_mesh(human, force_vis)
        if not is_valid(human) then return end
        local ok_mesh, mesh = pcall(function() return human.Mesh end)
        if not (ok_mesh and is_valid(mesh)) then return end
        state.mesh_id = actor_address(mesh)

        local now = os.clock()
        if force_vis or (now - (state.last_vis_t or 0)) >= VIS_ENFORCE_INTERVAL then
            enforce_mesh_visible(mesh)
            if face then pcall(face, mesh, true) end
            state.last_vis_t = now
        end

    end

    local function compute_camera_pose(human, pc, cur_dist, dt)
        local ok_rot, ctrl_rot = pcall(function() return pc:GetControlRotation() end)
        local ok_loc, hloc = pcall(function() return human:K2_GetActorLocation() end)
        if not (ok_rot and ok_loc and ctrl_rot and hloc) then return nil, nil, cur_dist end

        local pitch_deg = ctrl_rot.Pitch or 0
        local yaw_deg = ctrl_rot.Yaw or 0
        local pitch = math.rad(pitch_deg)
        local yaw = math.rad(yaw_deg)
        local cp, sp = math.cos(pitch), math.sin(pitch)
        local cy, sy = math.cos(yaw), math.sin(yaw)

        -- Forward & right unit vectors from control rotation
        local fx, fy, fz = cp * cy, cp * sy, sp
        local rx, ry = -sy, cy

        local eye = {X = hloc.X, Y = hloc.Y, Z = hloc.Z + UP_OFFSET}
        if is_valid(state.eye) then
            local ok_eye, component_eye = pcall(function() return state.eye:K2_GetComponentLocation() end)
            if ok_eye then eye = vec_copy(component_eye) or eye end
        end
        local origin = {
            X = eye.X + rx * RIGHT_OFFSET,
            Y = eye.Y + ry * RIGHT_OFFSET,
            Z = eye.Z,
        }
        local desired = {
            X = origin.X - fx * BACK_DIST,
            Y = origin.Y - fy * BACK_DIST,
            Z = origin.Z - fz * BACK_DIST,
        }

        -- Wall-clip check via cached KismetSystemLibrary:LineTraceSingle
        if not is_valid(state.ksl) then
            state.ksl = asset("/Script/Engine.Default__KismetSystemLibrary")
        end

        local target_dist = BACK_DIST
        local hit = trace_line(state.ksl, human, origin, desired, 0)
        if hit then
            local lok, pt = pcall(function() return vec_copy(hit.ImpactPoint) end)
            if lok and pt then
                local dx, dy, dz = pt.X - origin.X, pt.Y - origin.Y, pt.Z - origin.Z
                local d = math.sqrt(dx * dx + dy * dy + dz * dz)
                target_dist = math.max(MIN_DIST, math.min(BACK_DIST, d - 18.0))
            end
        end

        -- Fast exponential pull-in when obstructed (k=32), smooth ease-out when clear (k=8)
        local next_dist
        if dt == nil then
            next_dist = target_dist
        else
            local d = cur_dist or BACK_DIST
            if target_dist < d then
                local pull_alpha = 1.0 - math.exp(-32.0 * dt)
                next_dist = d + (target_dist - d) * pull_alpha
            else
                local ease_alpha = 1.0 - math.exp(-8.0 * dt)
                next_dist = d + (target_dist - d) * ease_alpha
            end
        end

        local final_pos = {
            X = origin.X - fx * next_dist,
            Y = origin.Y - fy * next_dist,
            Z = origin.Z - fz * next_dist,
        }
        -- Converge the shoulder view toward the stock eye ray at interaction
        -- range. The player's control rotation remains the engine's aim.
        local aim_dist = 175
        local ax = eye.X + fx * aim_dist - final_pos.X
        local ay = eye.Y + fy * aim_dist - final_pos.Y
        local az = eye.Z + fz * aim_dist - final_pos.Z
        local atan2 = math.atan2 or math.atan
        local cam_rot = {
            Pitch = math.deg(atan2(az, math.sqrt(ax * ax + ay * ay))),
            Yaw = math.deg(atan2(ay, ax)),
            Roll = 0,
        }
        return final_pos, cam_rot, next_dist
    end

    local function spawn_camera_actor(human, pc, init_pos, init_rot)
        local cam_cls = asset("/Script/Engine.CameraActor")
        if not cam_cls then return nil end
        local ok, cam_actor = pcall(function()
            local world = human:GetWorld()
            if is_valid(world) then return world:SpawnActor(cam_cls, init_pos, init_rot) end
        end)
        local camera_id = ok and spawned_camera_id(cam_actor)
        if not camera_id then
            -- Streamed retail pawns can expose their world without the
            -- UE4SS UWorld SpawnActor helper. GameplayStatics resolves context.
            local gs = asset("/Script/Engine.Default__GameplayStatics")
            if not gs then return nil end
            ok, cam_actor = pcall(function()
                local transform = {
                    Translation = init_pos, Rotation = {X = 0, Y = 0, Z = 0, W = 1},
                    Scale3D = {X = 1, Y = 1, Z = 1},
                }
                local actor = gs:BeginDeferredActorSpawnFromClass(human, cam_cls, transform, 1, nil)
                if actor and actor:GetAddress() ~= 0 then return gs:FinishSpawningActor(actor, transform) end
            end)
            camera_id = ok and spawned_camera_id(cam_actor)
            if camera_id then
                pcall(function() cam_actor:K2_SetActorLocationAndRotation(init_pos, init_rot, false, {}, true) end)
            end
        end
        if not camera_id then return nil end

        pcall(function() cam_actor:SetActorEnableCollision(false) end)
        pcall(function()
            local cc = cam_actor.CameraComponent
            if cc ~= nil then cc.bConstrainAspectRatio = false end
        end)
        local ok_vt = pcall(function()
            pc:SetViewTargetWithBlend(cam_actor, 0.0, 0, 0.0, false)
        end)
        if not ok_vt then
            pcall(function() cam_actor:K2_DestroyActor() end)
            return nil
        end

        return cam_actor, camera_id
    end

    local function selected_camera(pc)
        local ok, target = pcall(function() return pc:GetViewTarget() end)
        if not ok or not target or not actor_address(target) then return nil, false end
        if state.camera_id and actor_address(target) == state.camera_id and target:GetFullName() == state.camera_name then
            return target, true
        end
        return nil, true
    end

    local function restore_first_person(silent)
        local human, pc = get_local_human()
        if state.camera_id then
            local selected = pc and selected_camera(pc)
            if selected and human then
                pcall(function() pc:SetViewTargetWithBlend(human, 0, 0, 0, false) end)
            end
            -- A camera wrapper can already be freed when the engine takes
            -- the view. Resolve by name and address from live actors only.
            local owned = selected
            if not owned and pc and type(FindAllOf) == "function" then
                local ok_find, actors = pcall(FindAllOf, "CameraActor")
                for _, actor in ipairs(ok_find and actors or {}) do
                    if actor_address(actor) == state.camera_id and actor:GetFullName() == state.camera_name then
                        owned = actor
                        break
                    end
                end
            end
            -- A failed view query does not prove that the camera is unused.
            local active, resolved = nil, false
            if owned and pc then active, resolved = selected_camera(pc) end
            if resolved and not active then
                pcall(function() owned:K2_DestroyActor() end)
            end
        end

        local mesh = human and actor_address(human) == state.human_id and human.Mesh
        if mesh and is_valid(mesh) and actor_address(mesh) == state.mesh_id then
            if face then pcall(face, mesh, false) end
            if state.saved_owner_no_see ~= nil then
                pcall(function() mesh:SetOwnerNoSee(state.saved_owner_no_see) end)
            end
            if state.saved_hidden ~= nil then
                pcall(function() mesh:SetHiddenInGame(state.saved_hidden, false) end)
            end
        end

        state.enabled = false
        state.human_id, state.camera_name = nil, nil
        state.camera_id = nil
        state.eye = nil
        state.mesh_id = nil
        state.saved_owner_no_see = nil
        state.saved_hidden = nil
        state.last_vis_t = 0
        state.current_dist = BACK_DIST
        state.last_tick_t = nil

        if not silent then
            tlog("INFO", "Switched camera to 1st person.")
            show_toast(state, "1ST PERSON")
        end
    end

    local function update_camera()
        if not state.enabled then return end
        local human, pc = get_local_human()
        local camera = pc and selected_camera(pc)
        if not human or actor_address(human) ~= state.human_id or not camera then
            restore_first_person(true)
            return
        end

        local cut_ok, in_cut = pcall(function() return human:IsPlayCutScene() end)
        local uw_ok, in_water = pcall(function() return human:IsUnderWater() end)
        if (cut_ok and in_cut == true) or (uw_ok and in_water == true) then
            restore_first_person(true)
            return
        end

        local now = os.clock()
        local dt = state.last_tick_t and (now - state.last_tick_t) or (1 / 60)
        state.last_tick_t = now
        if dt < 0.0005 then dt = 0.0005 end
        if dt > 0.1 then dt = 0.1 end

        local final_pos, cam_rot, next_dist = compute_camera_pose(human, pc, state.current_dist, dt)
        if not (final_pos and cam_rot) then return end
        state.current_dist = next_dist

        local ok_set = pcall(function()
            camera:K2_SetActorLocationAndRotation(final_pos, cam_rot, false, {}, true)
        end)
        if not ok_set then restore_first_person(true) end
    end

    local function capture_and_enable(human, pc)
        if not (is_valid(human) and is_valid(pc)) then
            return false
        end
        local view_ok, target = pcall(function() return pc:GetViewTarget() end)
        if view_ok and is_valid(target) and not same_object(target, human) then return false end

        state.eye = find_camera_component(human)
        local init_pos, init_rot, init_dist = compute_camera_pose(human, pc, BACK_DIST, nil)
        local cam_actor, camera_id
        if init_pos then cam_actor, camera_id = spawn_camera_actor(human, pc, init_pos, init_rot) end
        if not cam_actor then
            state.eye = nil
            tlog("WARN", "Could not create the third-person CameraActor.")
            show_toast(state, "CAMERA UNAVAILABLE")
            return false
        end

        state.human_id = actor_address(human)
        state.camera_name = cam_actor:GetFullName()
        state.camera_id = camera_id

        local ok_mesh, mesh = pcall(function() return human.Mesh end)
        if ok_mesh and is_valid(mesh) then
            state.mesh_id = actor_address(mesh)
            local o_ok, ons = pcall(function() return mesh.bOwnerNoSee end)
            if o_ok and type(ons) == "boolean" then
                state.saved_owner_no_see = ons
            else
                state.saved_owner_no_see = nil
            end
            local h_ok, hid = pcall(function() return mesh.bHiddenInGame end)
            if h_ok and type(hid) == "boolean" then
                state.saved_hidden = hid
            else
                state.saved_hidden = nil
            end
        else
            state.mesh_id = nil
            state.saved_owner_no_see = nil
            state.saved_hidden = nil
        end

        state.last_vis_t = 0
        state.current_dist = init_dist or BACK_DIST
        state.last_tick_t = os.clock()
        state.enabled = true

        sync_local_mesh(human, true)

        tlog("INFO", "Switched camera to 3rd person (CameraActor).")
        show_toast(state, "3RD PERSON")
        return true
    end

    local function watchdog_tick()
        local now = os.clock()
        if state.toast and now > state.toast.until_t then
            clear_toast(state)
        end
        if not state.enabled then return end
        local human = get_local_human()
        if not human or actor_address(human) ~= state.human_id then
            restore_first_person(true)
            return
        end
        local cut_ok, in_cut = pcall(function() return human:IsPlayCutScene() end)
        local uw_ok, in_water = pcall(function() return human:IsUnderWater() end)
        if (cut_ok and in_cut == true) or (uw_ok and in_water == true) then
            restore_first_person(true)
            return
        end
        sync_local_mesh(human, false)
    end

    local function hurdle_painting()
        local human, pc = get_local_human()
        if not human or not pc or os.clock() < (state.next_hurdle or 0) then return false end
        local pos = vec_copy(human:K2_GetActorLocation())
        local hole = PAINTING_HOLE
        if not pos or math.abs(pos.X - hole.X) > 65 or math.abs(pos.Z - hole.Z) > 125 then return false end
        local side = pos.Y > hole.Y and 1 or -1
        local approach = side * (pos.Y - hole.Y)
        if approach < 24 or approach > 122 then return false end
        local rot = pc:GetControlRotation()
        if -side * math.sin(math.rad(rot.Yaw)) < 0.65 or human:IsPlayCutScene() or human:IsUnderWater()
            or not human:IsActive() or pc:IsMoveInputIgnored() then return false end
        local world = human:GetWorld()
        if not is_valid(world) or not world:GetFullName():match("Act1_Main%.Act1_Main$") then return false end
        local painting = asset(PAINTING_PATH)
        if painting then
            local painting_pos = vec_copy(painting:K2_GetActorLocation())
            if not painting_pos or (math.abs(painting_pos.X - hole.X) < 36
                and math.abs(painting_pos.Y - hole.Y) < 36 and math.abs(painting_pos.Z - hole.Z) < 36
                and painting:GetActorEnableCollision()) then return false end
        end

        local movement = human.CharacterMovement
        local capsule = human.CapsuleComponent
        if not is_valid(movement) or not is_valid(capsule) then return false end
        local velocity = vec_copy(human:GetVelocity())
        if not movement:IsMovingOnGround() and (not velocity or velocity.Z < 100) then return false end
        local radius, height = capsule:GetScaledCapsuleRadius(), capsule:GetScaledCapsuleHalfHeight()
        local profile = capsule:GetCollisionProfileName()
        if type(radius) ~= "number" or type(height) ~= "number" or radius < 10 or height < radius
            or height > 120 or not profile then return false end
        if not is_valid(state.ksl) then state.ksl = asset("/Script/Engine.Default__KismetSystemLibrary") end
        if not state.ksl then return false end

        -- Retail's standing capsule only fits near this height. Lift to the
        -- sill before crossing at level height so a ballistic jump cannot
        -- strike the rim while it is still ascending.
        local lip = {X = hole.X, Y = pos.Y, Z = 905}
        local landing = {X = lip.X, Y = hole.Y - side * (radius + 18), Z = lip.Z}
        local start = {X = pos.X, Y = pos.Y, Z = pos.Z + 2}
        if not clear_capsule_path(state.ksl, human, start, lip, radius, height, profile)
            or not clear_capsule_path(state.ksl, human, lip, landing, radius, height, profile) then return false end
        local t = os.clock()
        state.hurdle = {human = human, started = t, start = pos, lip = lip, landing = landing}
        state.next_hurdle = t + 0.65
        tlog("INFO", "Assisted jump through the open Act 1 painting passage.")
        return true
    end

    local function advance_hurdle()
        local hurdle = state.hurdle
        local human = get_local_human()
        if not same_object(human, hurdle.human) or human:IsPlayCutScene() or not human:IsActive() then
            state.hurdle = nil
            return
        end
        local elapsed = os.clock() - hurdle.started
        local from, to, phase
        if elapsed < HURDLE_LIFT_TIME then
            from, to, phase = hurdle.start, hurdle.lip, elapsed / HURDLE_LIFT_TIME
        else
            from, to = hurdle.lip, hurdle.landing
            phase = math.min(1, (elapsed - HURDLE_LIFT_TIME) / HURDLE_CROSS_TIME)
        end
        local dest = {X = from.X + (to.X - from.X) * phase,
            Y = from.Y + (to.Y - from.Y) * phase, Z = from.Z + (to.Z - from.Z) * phase}
        human.CharacterMovement:StopMovementImmediately()
        local hit = {}
        human:K2_SetActorLocation(dest, true, hit, false)
        local current = vec_copy(human:K2_GetActorLocation())
        if phase == 1 or not current or math.abs(current.X - dest.X) + math.abs(current.Y - dest.Y)
            + math.abs(current.Z - dest.Z) > 3 then state.hurdle = nil end
    end

    if not state.started and type(LoopInGameThreadWithDelay) == "function" then
        state.started = true
        state.next_watchdog = 0
        pcall(LoopInGameThreadWithDelay, 1, function()
            if state.hurdle and not pcall(advance_hurdle) then state.hurdle = nil end
            if state.enabled then
                pcall(update_camera)
            end
            local now = os.clock()
            if now >= (state.next_watchdog or 0) then
                state.next_watchdog = now + 0.15
                pcall(watchdog_tick)
            end
            return false
        end)
    end

    return {
        toggle = function()
            local human, pc = get_local_human()
            if not (human and pc) then
                tlog("INFO", "F5 ignored (not in gameplay).")
                return false
            end
            if state.enabled then
                restore_first_person(false)
                return false
            else
                return capture_and_enable(human, pc)
            end
        end,
        is_enabled = function() return state.enabled end,
        hurdle_painting = hurdle_painting,
        disable = function() restore_first_person(true) end,
    }
end

return M
