local camera_path = "native-menu/loader/KaffeinsTitleMenu/Scripts/third_person.lua"
local tick, view, reported = nil, nil, nil
local clock, yaw = 0, 0
os.clock = function() return clock end
local spawned, deferred, fail_direct, fail_deferred = nil, 0, false, false
local function object(o)
    o = o or {}
    function o:IsValid() return not self.destroyed end
    return o
end
local function no_op() end
local state = { X = 100, Y = 200, Z = 300 }
local eye = object({ bUsePawnControlRotation = true, RelativeLocation = { X = 0, Y = 0, Z = 60 } })
function eye:K2_GetComponentLocation() return { X = state.X, Y = state.Y, Z = state.Z + 60 } end
function eye:K2_SetWorldLocationAndRotation() error("Gameplay eye must not be moved") end
function eye:K2_SetRelativeLocation() error("Gameplay eye must not be moved") end
local mesh = object({ bOwnerNoSee = true, bHiddenInGame = false, SetHiddenInGame = no_op, SetVisibility = no_op })
function mesh:SetOwnerNoSee(v) self.bOwnerNoSee = v end
local function new_camera(pos, rot)
    local cam = object({ CameraComponent = object(), location = pos, rotation = rot })
    function cam:SetActorEnableCollision(value) self.collision = value end
    function cam:K2_SetActorLocationAndRotation(p, r) self.location, self.rotation = p, r end
    function cam:K2_DestroyActor() self.destroyed = true end
    function cam:GetAddress() return 1 end
    function cam:GetFullName() return "CameraActor TestCamera" end
    spawned = cam
    return cam
end
local world = object()
local map = "Act1_Main"
function world:GetFullName() return "World /Game/Maps/Act1/" .. map .. "." .. map end
function world:SpawnActor(_, pos, rot)
    if fail_direct then error("Missing UWorld SpawnActor helper") end
    return new_camera(pos, rot)
end
local pc = object()
function pc:IsLocalPlayerController() return true end
function pc:GetControlRotation() return { Pitch = 0, Yaw = yaw } end
function pc:SetViewTargetWithBlend(target) view = target end
function pc:GetViewTarget() return view end
local human = object({ Camera = eye, Mesh = mesh })
function human:GetAddress() return 42 end
function mesh:GetAddress() return 43 end
function human:GetWorld() return world end
function human:GetController() return pc end
function human:K2_GetActorLocation() return state end
function human:IsPlayCutScene() return false end
function human:IsUnderWater() return false end
function human:IsActive() return true end
function human:GetVelocity() return { X = 0, Y = 0, Z = 0 } end
function pc:IsMoveInputIgnored() return false end
local moved = 0
function human:K2_SetActorLocation(location, sweep, _, teleport)
    assert(sweep and not teleport)
    state = location
    moved = moved + 1
end
human.CharacterMovement = object({ StopMovementImmediately = no_op, IsMovingOnGround = function() return true end })
human.CapsuleComponent = object({
    GetScaledCapsuleRadius = function() return 28 end,
    GetScaledCapsuleHalfHeight = function() return 48 end,
    GetCollisionProfileName = function() return "Human" end,
})
function pc:K2_GetPawn() return human end
local gs = object()
function gs:BeginDeferredActorSpawnFromClass(_, _, transform)
    deferred = deferred + 1
    if fail_deferred then return nil end
    return new_camera(transform.Translation, nil)
end
function gs:FinishSpawningActor(actor) return actor end
local ksl = object()
function ksl:LineTraceSingle() return false end
local blocked, tested = false, 0
function ksl:CapsuleTraceSingleByProfile(_, a, b, radius, height, profile)
    assert(radius == 28 and height == 48 and profile == "Human")
    assert(a.Y >= b.Y and math.abs(b.X - (-2771.1)) < 60)
    tested = tested + 1
    return blocked
end
local painting = object()
local painting_x = -2771.1
function painting:K2_GetActorLocation() return { X = painting_x, Y = 1974.3, Z = 904.2 } end
function painting:GetActorEnableCollision() return true end
function StaticFindObject(path)
    if path == "/Script/Engine.CameraActor" then return object() end
    if path == "/Script/Engine.Default__GameplayStatics" then return gs end
    if path == "/Script/Engine.Default__KismetSystemLibrary" then return ksl end
    if path:find("BP_Picture_set_28", 1, true) then return painting end
end
function FindFirstOf() return human end
function FindAllOf() return {spawned} end
function LoopInGameThreadWithDelay(_, callback) tick = callback end
local tp = dofile(camera_path).start(function(_, _, message) reported = message end)

view = human
assert(tp.toggle() and view == spawned and spawned.collision == false)
assert(eye.bUsePawnControlRotation and eye.RelativeLocation.Z == 60)
assert(spawned.location.X < state.X and spawned.location.Y > state.Y)
assert(math.abs(spawned.rotation.Yaw + 6.31) < 0.1)
state.X = 150
tick()
assert(math.abs(spawned.location.X - (state.X - 205)) < 0.1)
assert(eye:K2_GetComponentLocation().X == 150)
assert(not tp.toggle() and view == human and spawned.destroyed and mesh.bOwnerNoSee)

fail_direct = true
assert(tp.toggle() and deferred == 1 and view == spawned)
assert(tp.toggle() == false)
assert(tp.toggle())
view = nil
tp.disable()
assert(not spawned.destroyed, "Unresolved camera ownership must not trigger destruction")
view = human
assert(tp.toggle())
local cutscene = object()
function cutscene:GetAddress() return 4455 end
view = cutscene
local stale_checks = 0
function spawned:IsValid() stale_checks = stale_checks + 1; return false end
tp.disable()
assert(stale_checks == 0, "Never validate a cached dynamic camera after the view changes")
assert(view == cutscene and spawned.destroyed)
assert(not tp.toggle(), "A cutscene camera must retain the view")
view = human
fail_deferred = true
assert(not tp.toggle() and view == human and not tp.is_enabled())
assert(reported:find("Could not create", 1, true))
print("Third-person mock passed: stock eye unchanged, dedicated camera, fallback and native view restoration")

state.X, state.Y, state.Z, yaw = -2771, 2029, 851, -90
assert(not tp.hurdle_painting() and tested == 0 and moved == 0, "Mounted painting must block the assist")
painting_x = -2841
map = "Act2_Main"
assert(not tp.hurdle_painting() and tested == 0, "Other maps keep their normal jump")
map = "Act1_Main"
yaw = 90
assert(not tp.hurdle_painting() and tested == 0, "Looking away keeps the normal jump")
yaw, blocked = -90, true
assert(not tp.hurdle_painting() and tested > 0 and moved == 0, "Blocked collision sweeps must not move the pawn")
blocked = false
assert(tp.hurdle_painting() and moved == 0)
assert(not tp.hurdle_painting(), "Held jump cannot repeat the assist")
for step = 1, 28 do clock = step / 60; tick() end
assert(moved > 10 and state.Y < 1974.3 and state.Z == 905)
print("Act 1 painting mock passed: open passage only, swept movement, native jump elsewhere")
