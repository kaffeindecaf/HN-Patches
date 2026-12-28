-- Lua 5.4. Exercise the same queued input and heartbeat as the retail HUD.
local tick, audio, label, paused, cut, water, x, time = nil, "", "", false, false, false, 0, 0
local function obj()
    local o={children={},Font={}}
    function o:IsValid() return true end
    function o:IsInViewport() return true end
    function o:IsVisible() return true end
    function o:AddChildToCanvas(child)
        self.children[#self.children+1]=child
        return obj()
    end
    function o:GetChildrenCount() return #self.children end
    function o:GetChildAt(i) return self.children[i+1] end
    function o:SetText(s) label=s end
    function o:RemoveFromParent() self.removed=true end
    return setmetatable(o,{__index=function(_,k)
        if k:match("^Set") then return function() end end
    end})
end
local hud, h, pc = obj(),obj(),obj()
hud.WidgetTree={RootWidget=obj()}
function pc:IsLocalPlayerController() return true end
function h:GetController() return pc end
function h:IsPlayCutScene() return cut end
function h:IsUnderWater() return water end
function h:K2_GetActorLocation() return {X=x,Y=0,Z=0} end
function FindFirstOf() return h end
function FindAllOf() return {hud} end
function StaticFindObject()
    local a=obj()
    function a:IsGamePaused() return paused end
    return a
end
function StaticConstructObject() return obj() end
function FText(s) return s end
function LoopInGameThreadWithDelay(_,fn) tick=fn end
os.clock=function() return time end
io.open=function(path)
    assert(path:match("emote.txt$"))
    return {write=function(_,s) audio=s end, close=function() end}
end
local warn_count, allow_warn = 0, false
local api=dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/emotes.lua").start("test",
    function(level,_,message)
        if level=="WARN" then
            warn_count = warn_count + 1
            assert(allow_warn, message)
        else
            assert(level=="INFO", message)
        end
    end)
local function send(...)
    for _,dir in ipairs({...}) do assert(api.queue(dir)) end
    tick()
end
assert(not api.queue("right"))
paused=true
send("emote")
assert(not api.queue("accept"))
paused=false
send("emote","right","accept")
assert(api.active()==2 and audio=="2" and label=="She Buggin" and hud.WidgetTree.RootWidget.children[1].removed)
time=45
tick()
assert(api.active()==2)
x=3
tick()
assert(api.active()==0 and audio=="0")
send("emote","left","emote")
assert(api.active()==1 and audio=="1")
x=30
tick()
assert(api.active()==0 and audio=="0")
send("emote","back")
assert(api.active()==0 and not api.queue("left"))
api.hear(2)
tick()
assert(audio=="2")
api.hear(2,900)
tick()
assert(audio=="2:50")
api.hear(2,1500)
tick()
assert(audio=="0")
api.hear(2,300)
tick()
assert(audio=="2")
time=time+1
tick()
assert(audio=="0")
send("emote","accept")
cut=true
tick()
assert(api.active()==0)
cut,water=false,true
send("emote")
assert(not api.queue("accept"))
water=false
function h:GetAddress() return 55 end
local function model(name)
    local m=obj()
    m.Skeleton={GetFullName=function() return "player_body_Skeleton" end}
    function m:GetFullName() return name end
    return m
end
local stock=model("stock")
local stock_face=model("stock face")
local live_objects = {}
local stock_body=model("stock body")
local function make_mesh(addr, owner, sx, sy, sz)
    local m = {
        SkeletalMesh = stock,
        RelativeScale3D = {X = sx or 1, Y = sy or 1, Z = sz or 1},
        valid = true,
        materials = {[0] = stock_body, [1] = stock_face},
    }
    function m:IsValid() return self.valid end
    local path = "/Game/Test.Mesh"..addr
    live_objects[path] = m
    function m:GetFullName() return "SkeletalMeshComponent "..path end
    function m:GetAddress() return addr end
    function m:GetOwner() return owner end
    function m:SetSkeletalMesh(sm)
        assert(self.SkeletalMesh ~= sm, "Identical live mesh must not be reassigned")
        self.SkeletalMesh = sm
    end
    function m:GetNumMaterials() return self.SkeletalMesh == stock and 2 or 1 end
    function m:GetMaterial(slot) return self.materials[slot] end
    function m:SetMaterial(slot, mat)
        self.materials[slot] = mat
        if slot == 0 then self.mat = mat end
    end
    function m:PlayAnimation(clip) self.clip = clip end
    function m:SetPlayRate(rate) self.play_rate = rate end
    function m:SetRelativeScale3D(s)
        -- Mutate in-place like UE4SS FVector property to verify original scale is copied by value.
        self.RelativeScale3D.X = s.X
        self.RelativeScale3D.Y = s.Y
        self.RelativeScale3D.Z = s.Z
    end
    return m
end
h.Mesh = make_mesh(5501, h, 1, 1, 1)
local constructed_tails = {}
local function make_tail(outer)
    local c = obj()
    c.outer = outer
    c.valid = true
    function c:IsValid() return self.valid end
    function c:SetSkeletalMesh(sm, reinit) self.tail_mesh = sm; self.reinit = reinit end
    function c:SetPhysicsAsset(pa) self.physics_asset = pa end
    function c:SetMaterial(idx, mat) self.tail_mat = mat; self.mat_idx = idx end
    function c:SetRelativeScale3D(s) self.rel_scale = {X=s.X, Y=s.Y, Z=s.Z} end
    function c:SetCollisionEnabled(mode) self.collision_enabled = mode end
    function c:SetCollisionResponseToAllChannels(resp) self.collision_resp = resp end
    function c:SetOwnerNoSee(v) self.owner_no_see = v end
    function c:SetHiddenInGame(v) self.hidden_in_game = v end
    function c:SetVisibility(v) self.visible = v end
    function c:K2_AttachToComponent(parent, socket, loc_r, rot_r, scale_r, weld)
        self.attached = {parent=parent, socket=socket, loc_r=loc_r, rot_r=rot_r, scale_r=scale_r, weld=weld}
        return true
    end
    function c:RegisterComponent() self.registered = true end
    function c:SetAllBodiesBelowSimulatePhysics(bone, sim, inc_self)
        self.sim_physics = {bone=bone, sim=sim, inc_self=inc_self}
    end
    function c:SetAllBodiesBelowPhysicsBlendWeight(bone, weight, skip_custom, inc_self)
        self.blend_weight = {bone=bone, weight=weight, skip_custom=skip_custom, inc_self=inc_self}
    end
    constructed_tails[#constructed_tails+1] = c
    local actor = {SkeletalMeshComponent=c, IsValid=function() return c.valid end,
        GetAddress=function() return 100+#constructed_tails end,
        GetFullName=function() return "SkeletalMeshActor /Game/Test.Tail" end}
    live_objects["/Game/Test.Tail"] = actor
    function actor:K2_DestroyActor() c.destroyed = true; c.valid = false end
    return actor
end
local oldFind=StaticFindObject
local missing_tail = false
local assets = {}
function FName(s) return s end
function StaticFindObject(path)
    if live_objects[path] then
        if live_objects[path]:IsValid() then return live_objects[path] end
        return nil
    end
    local a=oldFind(path)
    if path == "/Script/Engine.Default__GameplayStatics" then
        function a:BeginDeferredActorSpawnFromClass(owner, class)
            assert(class._path == "/Script/Engine.SkeletalMeshActor")
            return make_tail(owner)
        end
        function a:FinishSpawningActor(actor)
            actor.SkeletalMeshComponent:RegisterComponent()
            return actor
        end
    end
    a._path = path
    function a:GetAsset(info)
        if missing_tail and info.AssetName == "KPCerberusTail" then return nil end
        if not assets[info.ObjectPath] then
            assets[info.ObjectPath] = model(info.AssetClass.." "..info.ObjectPath)
            assets[info.ObjectPath].SequenceLength = 8
        end
        return assets[info.ObjectPath]
    end
    return a
end
local function approx(a, b) return math.abs(a - b) < 1e-6 end
send("skins","up","back")
assert(api.skin()==0 and h.Mesh.SkeletalMesh==stock)
for i=1,7 do
    send("skins","down","accept")
    assert(api.skin()==i and h.Mesh.mat and api.stock(h)==stock)
    if i == 5 then
        -- Cerberus: scaled 1.15x and tail attached to DEF-hips with PhysX enabled below C_Tail_A_1_Jnt
        assert(approx(h.Mesh.RelativeScale3D.X, 1.15) and approx(h.Mesh.RelativeScale3D.Z, 1.15))
        assert(#constructed_tails == 1)
        local t = constructed_tails[1]
        assert(t.registered and t.outer == h)
        assert(t.tail_mesh:GetFullName() == "SkeletalMesh /Game/KPSkins/KPCerberusTail.KPCerberusTail")
        assert(t.tail_mat == h.Mesh.mat)
        assert(t.rel_scale.X == 1 and t.rel_scale.Y == 1 and t.rel_scale.Z == 1)
        assert(t.collision_enabled == 2 and t.collision_resp == 0)
        assert(t.owner_no_see == false and t.hidden_in_game == false and t.visible == true)
        assert(t.attached.parent == h.Mesh and t.attached.socket == "DEF-hips")
        assert(t.attached.loc_r == 2 and t.attached.rot_r == 2 and t.attached.scale_r == 0 and t.attached.weld == false)
        assert(t.sim_physics.bone == "C_Tail_A_1_Jnt" and t.sim_physics.sim == true and t.sim_physics.inc_self == true)
        assert(t.blend_weight.bone == "C_Tail_A_1_Jnt" and approx(t.blend_weight.weight, 0.85))
    elseif i == 6 then
        -- Switching away from Cerberus destroys tail and restores exact original scale
        assert(constructed_tails[1].destroyed)
        assert(approx(h.Mesh.RelativeScale3D.X, 1.0) and approx(h.Mesh.RelativeScale3D.Z, 1.0))
    elseif i == 7 then
        assert(h.Mesh.SkeletalMesh:GetFullName() == "SkeletalMesh /Game/KPSkins/KPRattical.KPRattical")
        local t = constructed_tails[2]
        assert(t.registered and t.attached.parent == h.Mesh and t.attached.socket == "DEF-hips")
        assert(t.tail_mesh:GetFullName() == "SkeletalMesh /Game/KPSkins/KPRatticalTail.KPRatticalTail")
        assert(t.tail_mat == h.Mesh.mat and t.sim_physics.bone == "C_Tail_A_3_Jnt")
        assert(t.sim_physics.sim and approx(t.blend_weight.weight, 0.85))
        send("emote","left","accept")
        assert(h.Mesh.clip == assets["/Game/KPEmotes/KP_BillyBounce.KP_BillyBounce"])
        send("emote","right","accept")
        assert(h.Mesh.clip == assets["/Game/KPEmotes/KP_SheBuggin.KP_SheBuggin"])
        api.cancel()
    end
end
send("skins","down","accept")
assert(api.skin()==0 and h.Mesh.SkeletalMesh==stock and h.Mesh:GetMaterial(0)==stock_body
    and h.Mesh:GetMaterial(1)==stock_face)
send("skins","up","up","accept")
assert(api.skin()==6)

-- Identical wear must preserve scale and avoid recreating the tail or mesh.
local remote_owner = obj()
remote_owner.K2_GetActorLocation = h.K2_GetActorLocation
local remote_mesh = make_mesh(9901, remote_owner, 0.9, 0.9, 0.9)
api.wear(remote_mesh, 5, stock)
assert(approx(remote_mesh.RelativeScale3D.X, 0.9 * 1.15))
local first_remote_tail = constructed_tails[#constructed_tails]
assert(first_remote_tail.attached.parent == remote_mesh and not first_remote_tail.destroyed)
api.wear(remote_mesh, 5, stock)
assert(approx(remote_mesh.RelativeScale3D.X, 0.9 * 1.15))
assert(not first_remote_tail.destroyed and constructed_tails[#constructed_tails] == first_remote_tail)

-- Test invalidating remote mesh prunes and destroys its tail on tick
remote_mesh.valid = false
time = time + 2
tick()
assert(first_remote_tail.destroyed)

-- Test graceful fallback when KPCerberusTail isn't cooked yet
missing_tail, allow_warn = true, true
local before_warns = warn_count
api.wear(h.Mesh, 5, stock)
assert(warn_count == before_warns + 1)
assert(h.Mesh.SkeletalMesh:GetFullName() == "SkeletalMesh /Game/KPSkins/KPCerberus.KPCerberus")
assert(approx(h.Mesh.RelativeScale3D.X, 1.15))
api.wear(h.Mesh, 0, stock)
assert(approx(h.Mesh.RelativeScale3D.X, 1.0))
missing_tail, allow_warn = false, false

-- Retail can reset the mesh on the same pawn at death. Wait for respawn and
-- restore the equipped outfit without making the wardrobe's marker stale.
local dead = true
function h:GetState() return dead and 3 or 0 end
time = time + 1
tick()
assert(h.Mesh.SkeletalMesh == stock and api.skin() == 6)
dead = false
time = time + 1
tick()
assert(h.Mesh.SkeletalMesh:GetFullName():find("KPBonnie", 1, true) and api.skin() == 6)

-- Repair material-only resets without swapping the live skeletal mesh.
h.Mesh:SetMaterial(0, stock_body)
time = time + 1
tick()
assert(h.Mesh:GetMaterial(0) == assets["/Game/KPSkins/M_Bonnie.M_Bonnie"])

-- A genuine respawn model with a different skeleton falls back to Default
-- and the wardrobe shows that state when reopened.
local incompatible = model("alternate stock")
incompatible.Skeleton = {GetFullName = function() return "another_skeleton" end}
h.Mesh = make_mesh(5502, h)
h.Mesh.SkeletalMesh = incompatible
allow_warn = true
send("skins")
allow_warn = false
assert(api.skin() == 0 and h.Mesh.SkeletalMesh == incompatible and label == "SKIN RESET TO DEFAULT")

-- A remote avatar keeps the face material selected by its skeletal mesh,
-- even when the viewer's own pawn has a face from a different UV layout.
local coop = dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/coop.lua")
local kid_head = model("MaterialInstanceConstant /Game/Player/PlayerChild/player_child_head_Inst.player_child_head_Inst")
local act2_head = model("MaterialInstanceConstant /Game/Player/PlayerChild/player_child_head_face_act2Inst.player_child_head_face_act2Inst")
local avatar = make_mesh(9902, remote_owner)
avatar.materials[1] = kid_head
local clothing = model("clothing override")
coop._sys.copy_avatar_materials(avatar, {[0] = clothing, [1] = act2_head})
assert(avatar:GetMaterial(0) == clothing and avatar:GetMaterial(1) == kid_head)
local adult = make_mesh(9903, remote_owner)
adult.SkeletalMesh = model("SkeletalMesh /Game/Player/hands/player_body.player_body")
function adult:GetNumMaterials() return 9 end
local gray = model("Material /Game/Player/materials/head_m.head_m")
adult.materials[4] = gray
api.face(adult, false)
assert(adult.materials[4] == gray)
api.face(adult, true)
assert(adult.materials[4]:GetFullName():find("player_child_head_face_act1_Inst",1,true))
assert(adult.materials[0] == stock_body and adult.materials[8] == adult.materials[4])
adult.materials[4] = act2_head
api.face(adult, true)
assert(adult.materials[4] == act2_head)
print("EMOTES_MOCK_PASSED")
