-- No HUD or assets. Fire must still work when either fails to load.
local t, held, paused, blocked, tick = 0, false, false, false
local commands = {}
local prior = os.clock
os.clock = function() return t end
function LoopInGameThreadWithDelay(_,fn) tick=fn end
function FName(s) return s end
local function valid() return true end
local function loc() return {X=0,Y=0,Z=0} end
local function rotation() return {Pitch=0,Yaw=0} end
local h={IsValid=valid,IsA=valid,IsUnderWater=function() return false end,
    IsPlayCutScene=function() return false end,GetFullName=function() return "player" end,K2_GetActorLocation=loc}
local pc={IsValid=valid,K2_GetPawn=function() return h end,GetControlRotation=rotation,
    PlayerCameraManager={GetCameraLocation=loc,GetCameraRotation=rotation},
    IsInputKeyDown=function(_,key) return key.KeyName=="LeftMouseButton" and held end}
function StaticFindObject() return {IsGamePaused=function() return paused end} end
local peer="76561198000000002"
local c={matching_map=true,motion={[peer]={draw={x=300,y=0,z=0}}}}
local gun=dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/pump_shotgun.lua").start(
    function(action,data) commands[#commands+1]={action,data} end,nil,function() return c end,
    function() return pc end,function() return blocked end,function() return false end)
assert(gun.toggle())
assert(gun.fire())
assert(commands[1][1]=="play_shotgun_sound" and commands[2][1]=="shotgun_hit")
assert(commands[2][2].target_id==peer)
held=true
tick()
assert(#commands==2)
t,paused=1,true
tick()
paused,blocked=false,true
tick()
assert(#commands==2)
blocked=false
for i=1,4 do t=i;tick() end
assert(#commands==10 and commands[9][2].shells_left==0)
t=5; tick()
assert(#commands==10)
t=6; tick()
assert(#commands==12 and commands[11][2].shells_left==4)
gun.reload()
c.motion[peer].cut=true
t=7; gun.fire()
assert(#commands==13 and commands[13][1]=="play_shotgun_sound")
gun.stow()
t=9;tick()
assert(#commands==13)
os.clock=prior
print("PUMP_MOCK_PASSED")
