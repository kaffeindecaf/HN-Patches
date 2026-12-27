"""Run via Blender -b --factory-startup --python emotes/scripts/bake_reference.py"""
from pathlib import Path
import math, json, sys
import bpy
from mathutils import Vector, Quaternion, Matrix
sys.path.insert(0,str(Path(__file__).parent))
import build_hn_emotes as hn

root=Path(__file__).resolve().parents[2]
Z=Vector((0,0,1))
X=Vector((1,0,0))
Y=Vector((0,1,0))

def basis(x,z):
    y=z.cross(x).normalized()
    return Matrix((y.cross(z).normalized(),y,z.normalized())).transposed().to_quaternion()

def bake(track,name):
    frames=json.loads((root/"work"/(track+".json")).read_text())
    data=hn.load_hn_skeleton_data(str(root/"emotes/source_rig/player_body_bones.json"))
    hn.reset_scene_cm(fps=30)
    arm=hn.build_hn_armature(data)
    hn.add_ik_control_bones(arm,data)
    pb=arm.pose.bones
    for side in "LR":
        for key in ("shin","foot"):
            b=pb["ORG-"+key+"_"+side]
            for c in list(b.constraints): b.constraints.remove(c)
        hn.set_finger_pose(arm,side,32,40,44,48,20,2)
    hn.build_stylized_player_proxy(arm,data)
    hn.build_studio_stage()
    scene=bpy.context.scene
    prev={}
    rest={b.name:b.bone.matrix_local.to_quaternion() for b in pb}
    def at(k): return pb["ORG-"+k].bone.head_local
    def qset(k,q):
        b=pb["ORG-"+k]
        parent=world.get(b.parent.name,Quaternion())
        world[b.name]=q
        r=rest[b.name]
        local=r.inverted() @ parent.inverted() @ q @ r
        if k in prev: local.make_compatible(prev[k])
        prev[k]=local.copy()
        b.rotation_mode='QUATERNION'
        b.rotation_quaternion=local
        b.keyframe_insert("rotation_quaternion",frame=idx,group=k)
    def aim(k,child,direction):
        q=(at(child)-at(k)).normalized().rotation_difference(direction.normalized())
        qset(k,q)
        return q
    def limit(v,lo,hi): return max(lo,min(v,hi))
    positions=[]
    for idx,f in enumerate(frames+[frames[0]],1):
        world={}
        scene.frame_set(idx)
        torso=Vector(f["torso"])
        hip=Vector(f["hip"])
        hipq=Quaternion(Z,limit(math.atan2(hip.y,hip.x),-.60,.60)*.75) @ Quaternion(Y,-hip.z*.58)
        qset("hips",hipq)
        chest=basis(Vector(f["across"]),torso)
        qset("spine",hipq.slerp(chest,.52))
        qset("chest",chest)
        face=Vector(f["head"])
        head=Quaternion(Z,limit(face.x,-.55,.55)) @ Quaternion(X,limit(-face.y-.68,-.3,.32)) @ Quaternion(Y,torso.x*.65)
        qset("neck",chest.slerp(head,.55))
        qset("head",head)
        soles=[]
        for side in "LR":
            s="_"+side
            fore=Vector(f["fore"+side])
            upper=Vector(f["arm"+side])
            aim("upper_arm"+s,"forearm"+s,upper)
            hand=aim("forearm"+s,"hand"+s,fore)
            qset("hand"+s,hand)
            thigh=Vector(f["leg"+side])
            shin=Vector(f["shin"+side])
            aim("thigh"+s,"shin"+s,thigh)
            aim("shin"+s,"foot"+s,shin)
            foot=Quaternion(Z,limit(-thigh.x*.7,-.65,.65)) @ Quaternion(X,-min(.56,f["lift"+side]*.014))
            qset("foot"+s,foot)
            base=hipq @ (at("thigh"+s)-at("hips"))
            ankle=base + thigh*(at("thigh"+s)-at("shin"+s)).length + shin*(at("shin"+s)-at("foot"+s)).length
            soles.append(ankle.z)
        lift=min(f["liftL"],f["liftR"],8)
        dz=7.95-min(soles)-at("hips").z+lift
        hn.set_world_delta_loc(arm,"ORG-hips",f["shift"],0,dz)
        pb["ORG-hips"].keyframe_insert("location",frame=idx,group="hips")
        bpy.context.view_layer.update()
        positions.append([list(pb["ORG-"+k].head) for k in ("upper_arm_L","upper_arm_R","forearm_L","forearm_R","hand_L","hand_R","thigh_L","thigh_R","shin_L","shin_R","foot_L","foot_R","head")])
    (root/"work"/(track+"-result.json")).write_text(json.dumps(positions))
    arm.animation_data.action.name=name+"_Edit"
    hn.bake_and_export_ue4_fbx(arm,name,len(frames),str(root/"emotes/fbx"/(name+".fbx")))
    scene.frame_set(1)
    bpy.ops.wm.save_as_mainfile(filepath=str(root/"emotes"/(name+".blend")))

for track,name in (("she","KP_SheBuggin"),("billy","KP_BillyBounce")):
    bake(track,name)

