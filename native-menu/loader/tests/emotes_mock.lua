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
local api=dofile("native-menu/loader/KaffeinsTitleMenu/Scripts/emotes.lua").start("test",
    function(level,_,message) assert(level=="INFO",message) end)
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
print("EMOTES_MOCK_PASSED")
