-- Cosmetic only. Neither selecting a dance nor drawing the wheel changes input mode.
local M = {}
local names = {"Billy Bounce", "She Buggin"}
local cream = {R=1,G=0.93,B=0.73,A=1}
local ink = {R=0.018,G=0.026,B=0.055,A=1}
local gold = {R=1,G=0.57,B=0.06,A=1}
local teal = {R=0.025,G=0.37,B=0.43,A=1}
local function asset(path)
    local ok, a = pcall(StaticFindObject, path)
    if ok and a and a:IsValid() then return a end
end
local function actor()
    local h = FindFirstOf("BP_Human_C")
    if not h or not h:IsValid() then return end
    local pc = h:GetController()
    if not pc or not pc:IsValid() or not pc:IsLocalPlayerController() then return end
    return h
end
local function safe(h, statics)
    return h and h:IsValid() and not h:IsPlayCutScene() and not h:IsUnderWater()
        and not statics:IsGamePaused(h)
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

function M.start(dir, log, pause_input)
    local api, view, chosen, slot = {}, nil, 1, 0
    local human, origin, statics
    local remote, remote_at, sound, heartbeat = 0, 0, 0, 0
    local function close()
        if view then
            local old = view
            view = nil
            if old.hud:IsValid() then old.root:RemoveFromParent() end
        end
    end
    local function stop()
        slot, origin, human = 0, nil, nil
        close()
    end
    local function open()
        local h = actor()
        statics = asset("/Script/Engine.Default__GameplayStatics")
        if not statics or not safe(h,statics) then return end
        for _,class in ipairs({"BP_Cursor_C","BP_Inventory_C"}) do
            for _,hud in ipairs(FindAllOf(class) or {}) do
                if hud:IsInViewport() and hud:IsVisible() then
                    local tree = hud.WidgetTree
                    local canvas = StaticConstructObject(asset("/Script/UMG.CanvasPanel"),tree)
                    view = {root=canvas,tree=tree,hud=hud}
                    human = h
                    place(tree.RootWidget,canvas,0,0,700,840,900)
                    canvas:SetRenderScale({X=1.6,Y=1.6})
                    draw(view)
                    select_side(view,chosen)
                    log("INFO","emotes.wheel","Opened two slots on "..class)
                    return
                end
            end
        end
        log("WARN","emotes.wheel","No visible player HUD")
    end
    local function input(dir)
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
        if not pause_input and dir~="emote" and (not view or slot~=0) and #keys==0 then return false end
        if #keys<8 then keys[#keys+1]=dir end
        return true
    end
    local function dispatch(dir)
        local ok, consumed = pcall(input,dir)
        if not ok then stop(); log("WARN","emotes.input",tostring(consumed)); return false end
        return consumed
    end
    function api.active() return slot end
    function api.cancel() if slot~=0 or view then stop() end end
    local gain = 100
    function api.hear(id, distance)
        remote, remote_at = id, os.clock()
        gain = math.min(100, math.max(0, math.ceil((1500 - (distance or 0)) / 12)))
    end
    local function tick()
        local now = os.clock()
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
