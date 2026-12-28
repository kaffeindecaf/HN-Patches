-- Cosmetic only. Neither selecting a dance nor drawing the wheel changes input mode.
local M = {}
local names = {"Billy Bounce", "She Buggin"}
local outfits = {"Default", "Homer Simpson", "Chun-Li", "Renegade Raider", "Wolfie", "Cerberus", "Bonnie the Rabbit", "KD Rattical"}
local packages = {"Homer", "ChunLi", "Raider", "Wolfie", "Cerberus", "Bonnie", "Rattical"}
local CERBERUS_ID = 5
local CERBERUS_SCALE = 1.15
local TAIL_SIM_ROOTS = {[CERBERUS_ID] = "C_Tail_A_1_Jnt", [7] = "C_Tail_A_3_Jnt"}
local function load_content(folder, name, class)
    local package = folder.."/"..name
    local path = package.."."..name
    local registry = StaticFindObject("/Script/AssetRegistry.Default__AssetRegistryHelpers")
    local obj = registry:GetAsset({ObjectPath=FName(path), PackageName=FName(package),
        PackagePath=FName(folder), AssetName=FName(name), AssetClass=FName(class)})
    if not obj or obj:GetFullName() ~= class.." "..path then error("Missing "..path) end
    return obj
end
local cream = {R=1,G=0.93,B=0.73,A=1}
local ink = {R=0.018,G=0.026,B=0.055,A=1}
local gold = {R=1,G=0.57,B=0.06,A=1}
local teal = {R=0.025,G=0.37,B=0.43,A=1}
local function asset(path)
    local ok, a = pcall(StaticFindObject, path)
    if ok and a and a:IsValid() then return a end
end
local function actor(controller)
    if controller then
        local pc = controller()
        local h = pc and pc:K2_GetPawn()
        if h and h:IsValid() and h:IsA(StaticFindObject("/Script/HelloNeighbor.Human")) then return h end
    end
    local h = FindFirstOf("BP_Human_C")
    if not h or not h:IsValid() then return end
    local pc = h:GetController()
    if not pc or not pc:IsValid() or not pc:IsLocalPlayerController() then return end
    return h
end
local function safe(h, statics)
    if not (h and h:IsValid()) or h:IsPlayCutScene() or h:IsUnderWater() or statics:IsGamePaused(h) then
        return false
    end
    local ok, state = pcall(function() return h:GetState() end)
    return not ok or tonumber(state) ~= 3  -- EHumanState::ES_DEATH
end
local function rotate(w, angle)
    w:SetRenderTransform({Translation={X=0,Y=0},Scale={X=1,Y=1},Shear={X=0,Y=0},Angle=angle})
end
local function place(canvas, widget, x, y, width, height, layer)
    local slot = canvas:AddChildToCanvas(widget)
    slot:SetAnchors({Minimum={X=0.5,Y=0.5},Maximum={X=0.5,Y=0.5}})
    slot:SetAlignment({X=0.5,Y=0.5})
    slot:SetPosition({X=x,Y=y})
    slot:SetSize({X=width,Y=height})
    slot:SetZOrder(layer or 0)
    widget:SetVisibility(3)
    return slot
end
local function draw(view)
    local tree, canvas = view.tree, view.root
    local image, text = asset("/Script/UMG.Image"), asset("/Script/UMG.TextBlock")
    local font = asset("/Game/Fonts/NormalFont.NormalFont")
    local brush = asset("/Game/UMG/Images/BackButton_1.BackButton_1")
    local function rect(x,y,w,h,tint,angle,texture,layer)
        local o = StaticConstructObject(image, tree)
        if texture then o:SetBrushFromTexture(texture, false) end
        o:SetColorAndOpacity(tint)
        place(canvas,o,x,y,w,h,layer)
        if angle then rotate(o,angle) end
        return o
    end
    local function label(str,x,y,size,color)
        local o = StaticConstructObject(text,tree)
        local f = o.Font
        f.Size = size
        if font then f.FontObject = font end
        o:SetFont(f)
        o:SetText(FText(str))
        o:SetJustification(1)
        o:SetColorAndOpacity({SpecifiedColor=color,ColorUseRule=0})
        o:SetShadowOffset({X=2,Y=3})
        o:SetShadowColorAndOpacity({R=0,G=0,B=0,A=0.65})
        place(canvas,o,x,y,650,size*2,5)
        return o
    end
    if view.wardrobe then
        rect(6,9,518,651,ink,1.3,nil,0)
        rect(-3,0,510,640,{R=.075,G=.12,B=.16,A=.98},-1,nil,1)
        rect(-7,-263,425,91,teal,-3,brush,2)
        rotate(label("WARDROBE",0,-261,42,cream),-3)
        view.rows = {}
        for i,name in ipairs(outfits) do
            local y = -172+(i-1)*54
            local bg = rect(0,y,461,51,ink,i%2==0 and 1 or -1,brush,2)
            local title = label(name,0,y,27,cream)
            view.rows[i] = {bg=bg, title=title}
        end
        rect(0,270,480,66,ink,1,brush,2)
        view.help = label("UP / DOWN    ENTER TO WEAR    ESC",0,269,19,cream)
        return
    end
    -- Fan the panels around an open hub. The two gaps divide
    -- the selectable halves, with no empty or locked slots.
    view.arcs = {{},{}}
    for side=1,2 do
        for i=0,23 do
            local deg = (side-1)*180 + 7 + i*166/23
            local r = math.rad(deg)
            local x,y = -math.sin(r),math.cos(r)
            rect(x*169,y*169+4,170,34,ink,deg-90,nil,0)
            local band = rect(x*169,y*169,155,33,ink,deg-90,nil,1)
            table.insert(view.arcs[side],band)
        end
    end
    -- Original paper-cut dancers. Coordinates are relative to the hip.
    view.dancers = {}
    local function dancer(x, limbs, tilt)
        local body = StaticConstructObject(asset("/Script/UMG.CanvasPanel"),tree)
        place(canvas,body,x,0,158,188,3)
        local wheel = canvas
        canvas = body
        table.insert(view.dancers,body)
        local function line(a,b,c,d,w)
            rect((a+c)/2,(b+d)/2,math.sqrt((c-a)^2+(d-b)^2)+5,w,cream,
                math.deg(math.atan(d-b,c-a)),nil,3)
        end
        line(0,7,tilt,-34,26)
        line(tilt,-33,tilt*1.25,-49,10)
        for i=0,3 do rect(tilt*1.25,-55,25,17,cream,tilt+i*45,nil,3) end
        for _,v in ipairs(limbs) do line(v[1],v[2],v[3],v[4],v[5] or 11) end
        canvas = wheel
    end
    dancer(-168,{{-7,-30,-34,-14},{-34,-14,-47,-35},{2,-30,29,-48},{29,-48,42,-77},
        {0,5,-25,33,15},{-25,33,-11,66,13},{-11,66,-23,70},
        {0,5,39,0,15},{39,0,34,29,13},{34,29,46,29}},-8)
    dancer(168,{{6,-31,-19,-41},{-19,-41,-43,-28},{13,-30,36,-9},{36,-9,52,-16},
        {0,4,-18,33,15},{-18,33,-43,59,13},{-43,59,-55,56},
        {0,4,27,32,15},{27,32,13,64,13},{13,64,28,66}},10)
    rect(0,-316,305,79,ink,-3,brush,2)
    label("EMOTES",0,-316,38,cream)
    rect(0,0,78,78,cream,-4,asset("/Game/UMG/Images/Input/Keyboard/pc_B.pc_B"),3)
    rect(0,317,475,86,ink,-2,brush,2)
    view.name = label("",0,316,37,gold)
    rect(0,388,664,54,ink,1,brush,2)
    label("LEFT / RIGHT     B TO PLAY     ESC TO CLOSE",0,388,20,cream)
end
local function select_side(view, side)
    for i,arc in ipairs(view.arcs) do
        for _,w in ipairs(arc) do w:SetColorAndOpacity(i==side and teal or ink) end
        view.dancers[i]:SetRenderOpacity(i==side and 1 or 0.65)
    end
    view.name:SetText(FText(names[side]))
end

function M.start(dir, log, pause_input, controller)
    local api, view, chosen, slot = {}, nil, 1, 0
    local human, origin, statics
    local equipped, cursor, next_check, next_prune, animating = 0,1,0,0,nil
    local skin_notice
    local tails, scales, appearances = {}, {}, {}
    local function mesh_key(mesh)
        local ok, addr = pcall(function() return mesh:GetAddress() end)
        if ok and addr and addr ~= 0 then return addr end
        return mesh
    end
    local function same_object(a, b)
        if a == b then return true end
        local ok, same = pcall(function()
            local address = a:GetAddress()
            return address ~= 0 and address == b:GetAddress()
        end)
        return ok and same
    end
    local function material_at(mesh, slot)
        local ok, material = pcall(function() return mesh:GetMaterial(slot) end)
        if ok and material and material:IsValid() then return material end
    end
    local function materials(mesh)
        local result = {}
        local ok, count = pcall(function() return mesh:GetNumMaterials() end)
        if ok and type(count) == "number" then
            for slot = 0, count - 1 do result[slot] = material_at(mesh, slot) end
        end
        return result
    end
    local function read_scale(mesh)
        local ok, x, y, z = pcall(function()
            local s = mesh.RelativeScale3D
            return s.X, s.Y, s.Z
        end)
        if ok and type(x) == "number" and type(y) == "number" and type(z) == "number"
            and x ~= 0 and y ~= 0 and z ~= 0 then
            return {X = x, Y = y, Z = z}
        end
        return {X = 1, Y = 1, Z = 1}
    end
    -- UE4SS path lookup may miss dynamically spawned actors. Resolve the
    -- current world's live instance and match both path and address.
    local function retire(entry)
        local h = actor(controller)
        local gs = asset("/Script/Engine.Default__GameplayStatics")
        if h and gs and gs.GetAllActorsOfClass then
            local out = {}
            gs:GetAllActorsOfClass(h, asset("/Script/Engine.SkeletalMeshActor"), out)
            for _,ptr in pairs(out) do
                local live = ptr:get()
                if live and live:GetAddress() == entry.address
                    and live:GetFullName() == "SkeletalMeshActor "..entry.path then
                    live:SetActorHiddenInGame(true)
                    live:K2_DestroyActor()
                    return
                end
            end
        end
        local live = entry.path and StaticFindObject(entry.path)
        if live and live:GetAddress() == entry.address then live:K2_DestroyActor() end
    end
    local function destroy_tail(key)
        local entry = tails[key]
        if not entry then return end
        tails[key] = nil
        pcall(retire, entry)
    end
    local function tracked_mesh(mesh)
        return mesh:GetFullName():match("^%S+ (.+)$")
    end
    -- StaticFindObject can miss a dynamic component even while it renders.
    -- Snapshot live mesh identities once per prune, never store the wrappers.
    local function live_meshes()
        local h = actor(controller)
        local gs = asset("/Script/Engine.Default__GameplayStatics")
        if not h or not gs or not gs.GetAllActorsOfClass then return end
        local live, out = {}, {}
        local function add(mesh)
            if mesh and mesh:GetAddress() ~= 0 then live[mesh:GetAddress()] = tracked_mesh(mesh) end
        end
        add(h.Mesh)
        gs:GetAllActorsOfClass(h, asset("/Script/Engine.SkeletalMeshActor"), out)
        for _,ptr in pairs(out) do
            local sk = ptr:get()
            if sk and sk:GetAddress() ~= 0 then add(sk.SkeletalMeshComponent) end
        end
        return live
    end
    -- The cutscene face has its own UVs. Keep collision and animation on
    -- player_kid and let a non-colliding follower use the matching face rig.
    local faces = {}
    local function clear_face(key, mesh)
        local entry = faces[key]
        if not entry then return end
        faces[key] = nil
        pcall(retire, entry)
        if mesh then
            mesh:SetHiddenInGame(false, false)
            if entry.update then mesh.MeshComponentUpdateFlag = entry.update end
        end
    end
    function api.face(mesh, enabled)
        local key = mesh_key(mesh)
        local model = enabled and mesh.SkeletalMesh and mesh.SkeletalMesh:GetFullName() or ""
        if model == "SkeletalMesh /Game/Player/hands/player_body.player_body" then
            clear_face(key,mesh)
            -- The adult head has matching UVs, but ships with a gray base material.
            local head = mesh:GetMaterial(4)
            if head and head:GetFullName() == "Material /Game/Player/materials/head_m.head_m" then
                -- Slot 8 draws the visible face at close range and is empty
                -- on the stock mesh. Updating head_m alone leaves it gray.
                local face = mesh:GetNumMaterials() > 8 and mesh:GetMaterial(8)
                if not face or not face:GetFullName() then
                    local skin = load_content("/Game/Player/PlayerChild","player_child_head_face_act1_Inst","MaterialInstanceConstant")
                    if mesh:GetNumMaterials() > 8 then mesh:SetMaterial(8,skin) end
                    mesh:SetMaterial(4,skin)
                end
            end
            return
        end
        if not model:find("/player_kid.player_kid",1,true) then
            clear_face(key,mesh)
            return
        end
        if faces[key] then mesh:SetHiddenInGame(true,false); return end
        local rig = load_content("/Game/Player/PlayerChild/player_for_cutscene","player_body_face_rig","SkeletalMesh")
        local gs = asset("/Script/Engine.Default__GameplayStatics")
        local owner = mesh:GetOwner()
        local transform = {Translation=owner:K2_GetActorLocation(),Rotation={X=0,Y=0,Z=0,W=1},Scale3D={X=1,Y=1,Z=1}}
        local class = asset("/Script/Engine.SkeletalMeshActor")
        local a = gs:BeginDeferredActorSpawnFromClass(owner,class,transform,1,nil)
        if not a or a:GetAddress()==0 then return end
        a = gs:FinishSpawningActor(a,transform)
        if not a or a:GetAddress()==0 then return end
        local ok,err = pcall(function()
            a:SetActorEnableCollision(false)
            local vis = a.SkeletalMeshComponent
            vis:SetSkeletalMesh(rig,true)
            if not vis:K2_AttachToComponent(mesh,FName("None"),2,2,2,false) then error("face attachment") end
            vis:SetMasterPoseComponent(mesh,true)
            local entry = {address=a:GetAddress(),path=a:GetFullName():match("^SkeletalMeshActor (.+)$"),mesh=tracked_mesh(mesh)}
            if type(mesh.MeshComponentUpdateFlag)=="number" then
                entry.update=mesh.MeshComponentUpdateFlag
                mesh.MeshComponentUpdateFlag=0
            end
            mesh:SetHiddenInGame(true,false)
            faces[key]=entry
            log("INFO","skins.face","Bound child face to "..entry.mesh)
        end)
        if not ok then a:K2_DestroyActor(); log("WARN","skins.face",tostring(err)) end
    end
    local function prune_attachments()
        if not next(faces) and not next(tails) and not next(appearances) and not next(scales) then return end
        local meshes = live_meshes()
        local function present(key, entry)
            if meshes then return meshes[key] ~= nil and meshes[key] == entry.mesh end
            local live = entry.mesh and StaticFindObject(entry.mesh)
            return live and live:GetAddress() == key
        end
        for key, entry in pairs(faces) do
            if not present(key,entry) then clear_face(key) end
        end
        for key, entry in pairs(tails) do
            local ok, alive = pcall(present, key, entry)
            if not ok or not alive then destroy_tail(key) end
        end
        for key, entry in pairs(scales) do
            local ok, alive = pcall(present, key, entry)
            if not ok or not alive then scales[key] = nil end
        end
        for key, entry in pairs(appearances) do
            local ok, alive = pcall(present, key, entry)
            if not ok or not alive then appearances[key] = nil end
        end
    end
    local function apply_scale(mesh, key, id)
        if id == CERBERUS_ID then
            if not scales[key] then
                local orig = read_scale(mesh)
                scales[key] = {mesh = tracked_mesh(mesh), X = orig.X, Y = orig.Y, Z = orig.Z}
            end
            local s = scales[key]
            pcall(function()
                mesh:SetRelativeScale3D({
                    X = s.X * CERBERUS_SCALE,
                    Y = s.Y * CERBERUS_SCALE,
                    Z = s.Z * CERBERUS_SCALE,
                })
            end)
        elseif scales[key] then
            local s = scales[key]
            scales[key] = nil
            pcall(function()
                mesh:SetRelativeScale3D({X = s.X, Y = s.Y, Z = s.Z})
            end)
        end
    end
    local function attach_tail(mesh, key, outfit, material, sim_bone)
        destroy_tail(key)
        local ok, err = pcall(function()
            local name = "KP"..outfit.."Tail"
            local tail_mesh = load_content("/Game/KPSkins", name, "SkeletalMesh")
            local class = asset("/Script/Engine.SkeletalMeshActor")
            local gs = asset("/Script/Engine.Default__GameplayStatics")
            local owner = mesh:GetOwner()
            local transform = {Translation = owner:K2_GetActorLocation(),
                Rotation = {X=0,Y=0,Z=0,W=1}, Scale3D = {X=1,Y=1,Z=1}}
            local tail = gs:BeginDeferredActorSpawnFromClass(owner, class, transform, 1, nil)
            if not tail or tail:GetAddress() == 0 then error("Failed to spawn tail actor") end
            local entry = {mesh = tracked_mesh(mesh)}
            tails[key] = entry
            tail = gs:FinishSpawningActor(tail, transform)
            if not tail or tail:GetAddress() == 0 then error("Failed to finish tail actor") end
            entry.address = tail:GetAddress()
            entry.path = tail:GetFullName():match("^SkeletalMeshActor (.+)$")
            local comp = tail.SkeletalMeshComponent
            comp:SetSkeletalMesh(tail_mesh, true)
            comp:SetPhysicsAsset(load_content("/Game/KPSkins", name.."_PhysicsAsset", "PhysicsAsset"), true)
            if material then comp:SetMaterial(0, material) end
            -- Inherit the body scale once at the hips socket.
            pcall(function() comp:SetRelativeScale3D({X = 1, Y = 1, Z = 1}) end)
            -- PhysicsOnly (2) + Ignore all channels (0): simulates gravity/inertia without blocking player or camera.
            pcall(function() comp:SetCollisionEnabled(2) end)
            pcall(function() comp:SetCollisionResponseToAllChannels(0) end)
            pcall(function() comp:SetOwnerNoSee(false) end)
            pcall(function() comp:SetHiddenInGame(false, false) end)
            pcall(function() comp:SetVisibility(true, true) end)
            if not comp:K2_AttachToComponent(mesh, FName("DEF-hips"), 2, 2, 0, false) then
                error("Failed to attach tail to DEF-hips")
            end
            local sim_root = FName(sim_bone)
            comp:SetAllBodiesBelowSimulatePhysics(sim_root, true, true)
            comp:SetAllBodiesBelowPhysicsBlendWeight(sim_root, 0.85, false, true)
            log("INFO", "skins.tail", "Attached "..name.." to DEF-hips")
        end)
        if not ok then
            destroy_tail(key)
            log("WARN", "skins.tail", tostring(err))
        end
    end
    local function highlight()
        for i,row in ipairs(view.rows) do
            row.bg:SetColorAndOpacity(i==cursor and teal or ink)
            row.title:SetColorAndOpacity({SpecifiedColor=i==cursor and gold or cream,ColorUseRule=0})
            row.title:SetText(FText((i==cursor and ">  " or "")..outfits[i]..(i==equipped+1 and "  *" or "")))
        end
    end
    function api.skin() return equipped end
    function api.stock(h)
        local mesh = h.Mesh
        local look = appearances[mesh_key(mesh)]
        local current = mesh.SkeletalMesh
        if look and look.stock:IsValid() and (same_object(current, look.model) or same_object(current, look.stock)) then
            return look.stock
        end
        return current
    end
    function api.stock_materials(h)
        local mesh = h.Mesh
        local look = appearances[mesh_key(mesh)]
        if look and same_object(mesh.SkeletalMesh, look.model) then return look.materials end
        return materials(mesh)
    end
    function api.wear(mesh, id, stock)
        if id ~= 0 then clear_face(mesh_key(mesh), mesh) end
        local outfit = packages[id]
        if id~=0 and not outfit then error("Unknown outfit") end
        local model, material = stock
        if outfit then
            model = load_content("/Game/KPSkins","KP"..outfit,"SkeletalMesh")
            material = load_content("/Game/KPSkins","M_"..outfit,"Material")
            if model.Skeleton:GetFullName() ~= stock.Skeleton:GetFullName() then error("Incompatible skeleton") end
        end
        -- Never re-assign an identical mesh: repeated SetSkeletalMesh on a live
        -- pawn (esp. with the 3rd-person camera) crashed UE4SS/the game.
        local key = mesh_key(mesh)
        local look = appearances[key]
        local same = same_object(mesh.SkeletalMesh, model)
        if id == 0 then
            if not same then mesh:SetSkeletalMesh(stock, false) end
            if look then
                -- Mesh swaps leave OverrideMaterials in place. Restore the act's
                -- actual material slots rather than clearing just the skin atlas.
                mesh:SetMaterial(0, look.materials[0])
                for index, original in pairs(look.materials) do
                    if index ~= 0 and original:IsValid() then mesh:SetMaterial(index, original) end
                end
                appearances[key] = nil
            end
            destroy_tail(key)
            apply_scale(mesh, key, id)
            return
        end
        if not look or not same_object(stock, look.stock) then
            look = {mesh = tracked_mesh(mesh), stock = stock, materials = materials(mesh)}
        end
        if same and look.id == id then
            if not same_object(material_at(mesh, 0), material) then mesh:SetMaterial(0, material) end
            return
        end
        if not TAIL_SIM_ROOTS[id] then destroy_tail(key) end
        local physics = stock.PhysicsAsset
        if not same then mesh:SetSkeletalMesh(model,false) end
        mesh:SetMaterial(0, material)
        if physics and physics:GetAddress()~=0 then
            pcall(function() mesh:SetPhysicsAsset(physics,true) end)
        end
        apply_scale(mesh, key, id)
        if TAIL_SIM_ROOTS[id] then
            attach_tail(mesh, key, outfit, material, TAIL_SIM_ROOTS[id])
        end
        look.model, look.material, look.id = model, material, id
        appearances[key] = look
        log("INFO","skins.wear",outfits[id+1].." mesh="..tostring(mesh.SkeletalMesh:GetFullName()))
    end
    local function equip(h,id)
        local stock = api.stock(h)
        local ok,err = pcall(api.wear,h.Mesh,id,stock)
        if not ok then
            log("WARN","skins.load",tostring(err))
            return false
        end
        equipped, skin_notice = id, nil
        return true
    end
    local remote, remote_at, sound, heartbeat = 0, 0, 0, 0
    local function close()
        if view then
            local old = view
            view = nil
            if old.hud:IsValid() then old.root:RemoveFromParent() end
        end
    end
    local function stop()
        if animating then
            local h = animating
            animating = nil
            pcall(function()
                if h:IsValid() then h.Mesh:SetAnimationMode(0) end
            end)
        end
        slot, origin, human = 0, nil, nil
        close()
    end
    local function refresh_skin(h)
        if equipped == 0 or not statics or not safe(h, statics) then return end
        local mesh = h.Mesh
        local look = appearances[mesh_key(mesh)]
        if look and look.id == equipped and same_object(mesh.SkeletalMesh, look.model)
            and same_object(material_at(mesh, 0), look.material) then return end
        if equip(h, equipped) then return end
        pcall(api.wear, mesh, 0, api.stock(h))
        equipped, cursor, skin_notice = 0, 1, "SKIN RESET TO DEFAULT"
        if view and view.wardrobe then
            highlight()
            view.help:SetText(FText(skin_notice))
        end
        log("INFO", "skins.reset", skin_notice)
    end
    local function open(wardrobe)
        local h = actor(controller)
        statics = asset("/Script/Engine.Default__GameplayStatics")
        if not statics or not safe(h,statics) then
            if controller then log("INFO","cosmetics.skip","human="..tostring(h~=nil).." statics="..tostring(statics~=nil)
                .." cut="..tostring(h and h:IsPlayCutScene()).." water="..tostring(h and h:IsUnderWater())
                .." paused="..tostring(statics and h and statics:IsGamePaused(h))) end
            return
        end
        if wardrobe then refresh_skin(h) end
        for _,class in ipairs({"BP_Cursor_C","BP_Inventory_C"}) do
            for _,hud in ipairs(FindAllOf(class) or {}) do
                if hud:IsInViewport() and hud:IsVisible() then
                    local tree = hud.WidgetTree
                    local canvas = StaticConstructObject(asset("/Script/UMG.CanvasPanel"),tree)
                    view = {root=canvas,tree=tree,hud=hud,wardrobe=wardrobe}
                    human = h
                    place(tree.RootWidget,canvas,0,0,700,840,900)
                    local scale = wardrobe and 1.15 or 1.6
                    canvas:SetRenderScale({X=scale,Y=scale})
                    draw(view)
                    if wardrobe then
                        cursor = equipped+1
                        highlight()
                        if skin_notice then view.help:SetText(FText(skin_notice)) end
                        log("INFO","skins.menu","Opened wardrobe")
                        return
                    end
                    select_side(view,chosen)
                    log("INFO","emotes.wheel","Opened two slots on "..class)
                    return
                end
            end
        end
        log("WARN","emotes.wheel","No visible player HUD")
    end
    local function input(dir)
        if dir=="skins" then
            local toggle = view and view.wardrobe
            stop()
            if not toggle then open(true) end
            return true
        end
        if view and view.wardrobe then
            if dir=="back" then stop()
            elseif dir=="up" or dir=="down" then
                cursor = (cursor-1+(dir=="up" and -1 or 1)) % #outfits + 1
                highlight()
            elseif dir=="accept" then
                if not safe(human,statics) or equip(human,cursor-1) then stop()
                else view.help:SetText(FText("SKIN UNAVAILABLE   /   ESC TO CLOSE")) end
            end
            return true
        end
        if view and slot==0 then
            if dir=="back" then stop()
            elseif dir=="left" or dir=="right" or dir=="tab" then
                chosen = dir=="left" and 1 or dir=="right" and 2 or 3-chosen
                select_side(view,chosen)
            elseif dir=="emote" or dir=="accept" then
                if not safe(human,statics) then stop(); return true end
                local p = human:K2_GetActorLocation()
                origin = {x=p.X,y=p.Y,z=p.Z}
                close()
                slot = chosen
                if equipped~=0 then
                    local ok,err = pcall(function()
                        local clip=load_content("/Game/KPEmotes",slot==1 and "KP_BillyBounce" or "KP_SheBuggin","AnimSequence")
                        if clip.Skeleton:GetFullName()~=human.Mesh.SkeletalMesh.Skeleton:GetFullName() then return end
                        human.Mesh:PlayAnimation(clip,true)
                        animating=human
                        human.Mesh:SetPlayRate(clip.SequenceLength/(slot==1 and 337/30 or 231/30))
                    end)
                    if not ok then log("WARN","skins.dance",tostring(err)) end
                end
                log("INFO","emotes.play",names[slot])
            end
            return true
        end
        if dir~="emote" then return false end
        if slot~=0 then stop() end
        open()
        return true
    end
    -- UE4SS key callbacks can arrive while a co-op tick is serializing the
    -- world. Drain the small queue on the existing game-thread timer.
    local keys = {}
    function api.queue(dir)
        if not pause_input and dir~="emote" and dir~="skins" and (not view or slot~=0) and #keys==0 then return false end
        if #keys<8 then keys[#keys+1]=dir end
        return true
    end
    local function dispatch(dir)
        local ok, consumed = pcall(input,dir)
        if not ok then stop(); log("WARN","emotes.input",tostring(consumed)); return false end
        return consumed
    end
    function api.busy() return view ~= nil or slot ~= 0 end
    function api.active() return slot end
    function api.cancel() if slot~=0 or view then stop() end end
    local gain = 100
    function api.hear(id, distance)
        remote, remote_at = id, os.clock()
        gain = math.min(100, math.max(0, math.ceil((1500 - (distance or 0)) / 12)))
    end
    local function tick()
        local now = os.clock()
        if now >= next_prune then
            next_prune = now + 1
            prune_attachments()
        end
        if equipped~=0 and now>=next_check then
            next_check=now+0.25
            refresh_skin(actor(controller))
        end
        if #keys>0 then
            local pending = keys
            keys = {}
            for _,dir in ipairs(pending) do
                if not dispatch(dir) and pause_input then pause_input(dir) end
            end
        end
        if human then
            if not safe(human,statics) or (view and (not view.hud:IsValid() or not view.hud:IsInViewport())) then
                stop()
            elseif slot~=0 then
                local p = human:K2_GetActorLocation()
                if (p.X-origin.x)^2+(p.Y-origin.y)^2+(p.Z-origin.z)^2 > 2^2 then stop() end
            end
        end
        local desired = slot~=0 and slot or (now-remote_at<0.5 and remote or 0)
        if slot==0 and desired~=0 and gain<100 then
            desired = gain>0 and (desired..":"..gain) or 0
        end
        if sound~=desired or (desired~=0 and now>=heartbeat) then
            local f = io.open(dir.."\\emote.txt","w")
            if f then
                f:write(tostring(desired))
                f:close()
                sound,heartbeat = desired,now+0.4
            end
        end
    end
    LoopInGameThreadWithDelay(65,function()
        local ok, err = pcall(tick)
        if not ok then stop(); log("WARN","emotes.tick",tostring(err)) end
    end)
    return api
end
return M
