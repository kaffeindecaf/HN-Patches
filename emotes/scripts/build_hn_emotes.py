"""
Hello Neighbor 1 (UE 4.20.2) — Multiplayer Emote Rig & Animation Generator
==========================================================================
Generates TWO original, full-body, seamlessly looping 30 FPS dance animations
on the exact 638-bone Hello Neighbor player skeleton (`/Game/Player/hands/player_body_Skeleton`,
shared by Adult `player_body` and Child `player_kid`), preserving every bone name,
hierarchy parent index, and bind pose.

Emote 1: AN_Player_Emote_BounceGroove
  - Inspired by Billy_Bounce energy/mechanics + uploaded_media_1 audio
  - 85.5 BPM (171 BPM double-time bounce) | 16 beats (4 bars) | 30 FPS
  - Loop frame range: 1..337 (337 frames = 11.233s; audio loop 11.230s, +3ms)

Emote 2: AN_Player_Emote_ClubStep
  - Inspired by She_Bugging energy/mechanics + uploaded_media_0 audio
  - 124.7 BPM | 16 beats (4 bars) | 30 FPS
  - Loop frame range: 1..231 (231 frames = 7.700s; audio loop 7.700s, 0.0ms)

Run inside Blender 5.x (or via Blender MCP execute_blender_code):
  exec(open(r"c:/Users/jazep/OneDrive/Desktop/HN-Patches/emotes/scripts/build_hn_emotes.py").read())
"""

import json
import math
import os
import bpy
import bmesh
from mathutils import Vector, Quaternion, Matrix, Euler

ROOT_DIR = r"C:\Users\jazep\OneDrive\Desktop\HN-Patches\emotes"
BONES_JSON = os.path.join(ROOT_DIR, "source_rig", "player_body_bones.json")
FBX_DIR = os.path.join(ROOT_DIR, "fbx")
PREVIEW_DIR = os.path.join(ROOT_DIR, "previews")

# ---------------------------------------------------------------------------
# Coordinate conversion: UE4 (cm, left-handed, +Y fwd, +X left, +Z up)
#                     -> Blender (cm with scale_length=0.01, right-handed, -Y fwd, +X left, +Z up)
# Exact similarity transform: S_y = diag(1, -1, 1)
#   p_bl = S_y * p_ue
#   R_bl = S_y * R_ue * S_y   (det = +1, preserves exact right-handed rest frames!)
# ---------------------------------------------------------------------------

def _qmul_ue(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    )

def _qrot_ue(q, v):
    qx, qy, qz, qw = q
    vx, vy, vz = v
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    )

def ue_quat_to_bl_mat3(q_xyzw):
    """Convert UE4 quaternion (x,y,z,w) into Blender 3x3 rotation matrix via S_y * R_ue * S_y."""
    ex = _qrot_ue(q_xyzw, (1.0, 0.0, 0.0))
    ey = _qrot_ue(q_xyzw, (0.0, 1.0, 0.0))
    ez = _qrot_ue(q_xyzw, (0.0, 0.0, 1.0))
    # S_y * R_ue * S_y flips row 1 and col 1
    m = Matrix((
        ( ex[0], -ey[0],  ez[0]),
        (-ex[1],  ey[1], -ez[1]),
        ( ex[2], -ey[2],  ez[2]),
    ))
    return m

def load_hn_skeleton_data(json_path=BONES_JSON):
    with open(json_path, "r", encoding="utf-8") as f:
        bones = json.load(f)
    world_loc_ue = []
    world_rot_ue = []
    children_map = {i: [] for i in range(len(bones))}
    for i, b in enumerate(bones):
        pi = b["parent"]
        if pi < 0:
            wl = tuple(b["loc"])
            wr = tuple(b["rot"])
        else:
            children_map[pi].append(i)
            rl = _qrot_ue(world_rot_ue[pi], b["loc"])
            wl = (world_loc_ue[pi][0] + rl[0], world_loc_ue[pi][1] + rl[1], world_loc_ue[pi][2] + rl[2])
            wr = _qmul_ue(world_rot_ue[pi], b["rot"])
        world_loc_ue.append(wl)
        world_rot_ue.append(wr)

    # Explicit ORG parent->child length map so Blender IK chains match exact anatomical limb lengths
    # (never truncated by midpoint DEF-*_02 twist bones; UE4 ignores bone tail length!)
    preferred_child = {
        "ORG-hips": "ORG-spine",
        "ORG-spine": "ORG-chest",
        "ORG-chest": "ORG-neck",
        "ORG-neck": "ORG-head",
        "ORG-shoulder_L": "ORG-upper_arm_L",
        "ORG-upper_arm_L": "ORG-forearm_L",
        "ORG-forearm_L": "ORG-hand_L",
        "ORG-shoulder_R": "ORG-upper_arm_R",
        "ORG-upper_arm_R": "ORG-forearm_R",
        "ORG-forearm_R": "ORG-hand_R",
        "ORG-thigh_L": "ORG-shin_L",
        "ORG-shin_L": "ORG-foot_L",
        "ORG-foot_L": "ORG-toe_L",
        "ORG-thigh_R": "ORG-shin_R",
        "ORG-shin_R": "ORG-foot_R",
        "ORG-foot_R": "ORG-toe_R",
    }
    name_to_idx = {b["name"]: i for i, b in enumerate(bones)}

    bl_data = []
    for i, b in enumerate(bones):
        wl = world_loc_ue[i]
        head = Vector((wl[0], -wl[1], wl[2]))
        rot3 = ue_quat_to_bl_mat3(world_rot_ue[i])
        # Compute clean visual bone length along local +Y without altering matrix
        y_dir = Vector((rot3[0][1], rot3[1][1], rot3[2][1])).normalized()
        length = 5.0
        pref = preferred_child.get(b["name"])
        if pref and pref in name_to_idx:
            cwl = world_loc_ue[name_to_idx[pref]]
            chead = Vector((cwl[0], -cwl[1], cwl[2]))
            length = max(2.0, (chead - head).length)
        else:
            ch = children_map[i]
            if ch:
                best_proj = 0.0
                for ci in ch:
                    cwl = world_loc_ue[ci]
                    chead = Vector((cwl[0], -cwl[1], cwl[2]))
                    diff = chead - head
                    proj = diff.dot(y_dir)
                    if proj > 0.5 and (best_proj == 0.0 or proj < best_proj):
                        best_proj = proj
                if best_proj > 0.5:
                    length = min(best_proj, 45.0)
        if b["name"] == "root":
            length = 18.0
        bl_data.append({
            "idx": i,
            "name": b["name"],
            "parent": b["parent"],
            "head": head,
            "rot3": rot3,
            "length": max(length, 2.0),
        })
    return bl_data


# ---------------------------------------------------------------------------
# Scene & Exact 638-Bone Armature Builder
# ---------------------------------------------------------------------------

def reset_scene_cm(fps=30):
    # Cleanly clear existing scene data without touching user preferences or addons
    scene = bpy.context.scene
    for obj in list(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for coll in list(bpy.data.collections):
        bpy.data.collections.remove(coll)
    for data_block in (bpy.data.meshes, bpy.data.armatures, bpy.data.actions,
                       bpy.data.materials, bpy.data.lights, bpy.data.cameras, bpy.data.worlds):
        for item in list(data_block):
            if item.users == 0:
                data_block.remove(item)

    scene.unit_settings.system = 'METRIC'
    scene.unit_settings.scale_length = 0.01  # 1 Blender unit = 1 UE4 cm
    scene.render.fps = fps
    scene.render.fps_base = 1.0
    scene.render.engine = 'BLENDER_EEVEE'
    scene.render.resolution_x = 1280
    scene.render.resolution_y = 720
    scene.render.resolution_percentage = 100
    # Clean studio slate background
    world = bpy.data.worlds.new("StudioWorld")
    scene.world = world
    if world.node_tree:
        bg = world.node_tree.nodes.get("Background")
        if bg:
            bg.inputs[0].default_value = (0.14, 0.16, 0.21, 1.0)
            bg.inputs[1].default_value = 0.75
    return scene


def build_hn_armature(bl_data, name="Armature"):
    """Create the exact 638-bone Hello Neighbor player_body_Skeleton armature."""
    arm_data = bpy.data.armatures.new(name + "_Data")
    arm_obj = bpy.data.objects.new(name, arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)
    arm_data.display_type = 'STICK'

    bpy.ops.object.mode_set(mode='EDIT')
    ebones = arm_data.edit_bones
    created = []
    for bd in bl_data:
        eb = ebones.new(bd["name"])
        eb.head = bd["head"]
        y_axis = Vector((bd["rot3"][0][1], bd["rot3"][1][1], bd["rot3"][2][1])).normalized()
        eb.tail = bd["head"] + y_axis * bd["length"]
        # Align exact roll to match rot3's Z axis
        z_axis = Vector((bd["rot3"][0][2], bd["rot3"][1][2], bd["rot3"][2][2])).normalized()
        eb.align_roll(z_axis)
        eb.use_deform = bd["name"].startswith("DEF-")
        created.append(eb)

    for bd in bl_data:
        if bd["parent"] >= 0:
            eb = created[bd["idx"]]
            eb.parent = created[bd["parent"]]
            eb.use_connect = False

    bpy.ops.object.mode_set(mode='OBJECT')
    return arm_obj


def add_ik_control_bones(arm_obj, bl_data):
    """
    Add temporary IK helper bones (prefixed `CTRL_`) for clean foot planting & knee poles,
    plus constraints so EVERY DEF-* bone (including detached Rigify DEF-hips, DEF-thigh_01,
    DEF-upper_arm_01, DEF-forearm_01, DEF-shin_01, DEF-f_*_01_*_01) tracks ORG-* seamlessly.
    These CTRL_ bones are removed from the animation-only FBX export copy after baking!
    """
    by_name = {b["name"]: b for b in bl_data}
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.mode_set(mode='EDIT')
    eb = arm_obj.data.edit_bones

    for side, sx in (("L", 1.0), ("R", -1.0)):
        foot_bd = by_name[f"ORG-foot_{side}"]
        foot_head = foot_bd["head"].copy()
        foot_rot3 = foot_bd["rot3"]
        knee_head = by_name[f"ORG-shin_{side}"]["head"].copy()

        # Foot IK target (matches ORG-foot rest orientation EXACTLY so 0-delta keeps shoe sole 100% flat on floor!)
        ik = eb.new(f"CTRL_IK_foot_{side}")
        ik.head = foot_head
        fy = Vector((foot_rot3[0][1], foot_rot3[1][1], foot_rot3[2][1])).normalized()
        fz = Vector((foot_rot3[0][2], foot_rot3[1][2], foot_rot3[2][2])).normalized()
        ik.tail = foot_head + fy * 14.0
        ik.align_roll(fz)
        ik.parent = eb["root"]
        ik.use_deform = False

        # Knee pole target (placed 55cm in front of knee along -Y)
        pole = eb.new(f"CTRL_POLE_knee_{side}")
        pole.head = knee_head + Vector((sx * 4.0, -55.0, 0.0))
        pole.tail = pole.head + Vector((0.0, -8.0, 0.0))
        pole.parent = eb["root"]
        pole.use_deform = False

    bpy.ops.object.mode_set(mode='POSE')
    pb = arm_obj.pose.bones

    # Set Euler XYZ on animated ORG/CTRL/DEF-head bones for clean curves
    for b in pb:
        b.rotation_mode = 'XYZ'

    # Leg 2-bone IK on ORG-shin_L/R -> ORG-thigh_L/R
    for side in ("L", "R"):
        shin = pb[f"ORG-shin_{side}"]
        thigh = pb[f"ORG-thigh_{side}"]
        # Slight natural knee preference forward (-Y in Blender)
        shin.ik_stiffness_x = 0.0
        shin.ik_stiffness_y = 0.6
        shin.ik_stiffness_z = 0.6

        c_ik = shin.constraints.new('IK')
        c_ik.name = f"HN_IK_{side}"
        c_ik.target = arm_obj
        c_ik.subtarget = f"CTRL_IK_foot_{side}"
        c_ik.pole_target = arm_obj
        c_ik.pole_subtarget = f"CTRL_POLE_knee_{side}"
        c_ik.chain_count = 2
        # Verify pole angle dynamically after building
        c_ik.pole_angle = math.radians(-90.0)

        # Foot matches CTRL_IK_foot world rotation identically (0 delta = exact flat bind pose on floor!)
        foot = pb[f"ORG-foot_{side}"]
        c_rot = foot.constraints.new('COPY_ROTATION')
        c_rot.name = f"HN_FOOT_ROT_{side}"
        c_rot.target = arm_obj
        c_rot.subtarget = f"CTRL_IK_foot_{side}"
        c_rot.mix_mode = 'REPLACE'
        c_rot.target_space = 'WORLD'
        c_rot.owner_space = 'WORLD'

    # Tie EVERY detached / twist DEF-* bone to its driving ORG-* bone so UE4 mesh never tears!
    def_copy_transforms = [
        ("DEF-hips", "ORG-hips"),
        ("DEF-spine", "ORG-spine"),
        ("DEF-chest", "ORG-chest"),
        ("DEF-neck", "ORG-neck"),
        ("DEF-head", "ORG-head"),
        ("DEF-shoulder_L", "ORG-shoulder_L"),
        ("DEF-shoulder_R", "ORG-shoulder_R"),
        ("DEF-upper_arm_01_L", "ORG-upper_arm_L"),
        ("DEF-upper_arm_01_R", "ORG-upper_arm_R"),
        ("DEF-forearm_01_L", "ORG-forearm_L"),
        ("DEF-forearm_01_R", "ORG-forearm_R"),
        ("DEF-hand_L", "ORG-hand_L"),
        ("DEF-hand_R", "ORG-hand_R"),
        ("DEF-thigh_01_L", "ORG-thigh_L"),
        ("DEF-thigh_01_R", "ORG-thigh_R"),
        ("DEF-shin_01_L", "ORG-shin_L"),
        ("DEF-shin_01_R", "ORG-shin_R"),
        ("DEF-foot_L", "ORG-foot_L"),
        ("DEF-foot_R", "ORG-foot_R"),
        ("DEF-toe_L", "ORG-toe_L"),
        ("DEF-toe_R", "ORG-toe_R"),
    ]
    for dst, src in def_copy_transforms:
        if dst in pb and src in pb:
            c = pb[dst].constraints.new('COPY_TRANSFORMS')
            c.name = f"HN_DEF_{dst}"
            c.target = arm_obj
            c.subtarget = src
            c.target_space = 'WORLD'
            c.owner_space = 'WORLD'

    # Proximal finger DEF-*_01_*_01 bones are parented to ORG-palm, so copy rotation from ORG-f_*_01_*
    for side in ("L", "R"):
        for fname in ("f_index", "f_middle", "f_ring", "f_pinky", "thumb"):
            dst = f"DEF-{fname}_01_{side}_01"
            src = f"ORG-{fname}_01_{side}"
            if dst in pb and src in pb:
                c = pb[dst].constraints.new('COPY_TRANSFORMS')
                c.name = f"HN_DEF_{dst}"
                c.target = arm_obj
                c.subtarget = src
                c.target_space = 'WORLD'
                c.owner_space = 'WORLD'

    # Calibrate exact IK pole angle for both legs in rest pose so knees bend strictly forward (-Y)
    bpy.context.view_layer.update()
    for side in ("L", "R"):
        shin = pb[f"ORG-shin_{side}"]
        thigh = pb[f"ORG-thigh_{side}"]
        ik_bone = pb[f"CTRL_IK_foot_{side}"]
        c_ik = shin.constraints[f"HN_IK_{side}"]
        # Temporarily lift foot slightly in world +Z to test knee bend direction
        set_world_delta_loc(arm_obj, f"CTRL_IK_foot_{side}", 0.0, 0.0, 15.0)
        best_ang = 0.0
        best_y = 1e9
        for deg in range(-180, 180, 15):
            c_ik.pole_angle = math.radians(deg)
            bpy.context.view_layer.update()
            knee_pos = arm_obj.matrix_world @ shin.head
            if knee_pos.y < best_y:
                best_y = knee_pos.y
                best_ang = deg
        # Fine search around best_ang
        for deg_x2 in range((best_ang - 15) * 2, (best_ang + 15) * 2 + 1):
            ang = deg_x2 * 0.5
            c_ik.pole_angle = math.radians(ang)
            bpy.context.view_layer.update()
            knee_pos = arm_obj.matrix_world @ shin.head
            if knee_pos.y < best_y:
                best_y = knee_pos.y
                best_ang = ang
        c_ik.pole_angle = math.radians(best_ang)
        ik_bone.location = Vector((0.0, 0.0, 0.0))
        print(f"Calibrated IK pole_angle {side}: {best_ang:.1f} deg (knee Y={best_y:.2f}cm)")

    bpy.context.view_layer.update()
    bpy.ops.object.mode_set(mode='OBJECT')


# ---------------------------------------------------------------------------
# Stylized Hello Neighbor Player Proxy Mesh (for Preview Videos Only)
# Skinned directly to DEF-* bones — never included in animation-only FBX!
# ---------------------------------------------------------------------------

def _make_mat(name, rgba, roughness=0.55):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = roughness
    return m


def build_stylized_player_proxy(arm_obj, bl_data):
    """Build a stylized Hello Neighbor player proxy skinned strictly to DEF-* bones."""
    by_name = {b["name"]: b for b in bl_data}

    mat_skin = _make_mat("HN_Skin", (0.86, 0.66, 0.52, 1.0), 0.55)
    mat_shirt = _make_mat("HN_Shirt", (0.20, 0.44, 0.72, 1.0), 0.65)
    mat_vest = _make_mat("HN_Vest", (0.68, 0.25, 0.16, 1.0), 0.6)
    mat_pants = _make_mat("HN_Pants", (0.16, 0.20, 0.28, 1.0), 0.7)
    mat_shoes = _make_mat("HN_Shoes", (0.82, 0.80, 0.74, 1.0), 0.45)
    mat_hair = _make_mat("HN_Hair", (0.20, 0.12, 0.07, 1.0), 0.5)
    mat_accent = _make_mat("HN_Accent", (0.95, 0.78, 0.22, 1.0), 0.35)

    parts = []

    def add_limb_capsule(name, p0, p1, r0, r1, bone_name, mat, segs=14):
        mesh = bpy.data.meshes.new(name + "_Mesh")
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        bm = bmesh.new()
        vec = p1 - p0
        length = vec.length
        if length < 0.5:
            length = 5.0
            vec = Vector((0, 0, 5.0))
        z_dir = vec.normalized()
        up = Vector((0, 1, 0)) if abs(z_dir.y) < 0.9 else Vector((1, 0, 0))
        x_dir = up.cross(z_dir).normalized()
        y_dir = z_dir.cross(x_dir).normalized()
        rot = Matrix((x_dir, y_dir, z_dir)).transposed().to_4x4()
        mid = (p0 + p1) * 0.5
        bmesh.ops.create_cone(
            bm, cap_ends=True, cap_tris=False, segments=segs,
            radius1=r0, radius2=r1, depth=length,
            matrix=Matrix.Translation(mid) @ rot
        )
        # Slightly tapered round caps to avoid joint z-fighting
        bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=8, radius=r0 * 0.88, matrix=Matrix.Translation(p0))
        bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=8, radius=r1 * 0.88, matrix=Matrix.Translation(p1))
        bm.to_mesh(mesh)
        bm.free()
        for poly in mesh.polygons:
            poly.use_smooth = True
        obj.data.materials.append(mat)
        vg = obj.vertex_groups.new(name=bone_name)
        vg.add(list(range(len(mesh.vertices))), 1.0, 'REPLACE')
        parts.append(obj)
        return obj

    def add_box_part(name, center, size_xyz, bone_name, mat):
        mesh = bpy.data.meshes.new(name + "_Mesh")
        obj = bpy.data.objects.new(name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        bm = bmesh.new()
        bmesh.ops.create_cube(bm, size=1.0)
        bmesh.ops.scale(bm, vec=Vector(size_xyz), verts=bm.verts)
        bmesh.ops.bevel(bm, geom=list(bm.edges), offset=min(size_xyz) * 0.22, segments=2, affect='EDGES')
        bmesh.ops.translate(bm, vec=center, verts=bm.verts)
        bm.to_mesh(mesh)
        bm.free()
        for poly in mesh.polygons:
            poly.use_smooth = True
        obj.data.materials.append(mat)
        vg = obj.vertex_groups.new(name=bone_name)
        vg.add(list(range(len(mesh.vertices))), 1.0, 'REPLACE')
        parts.append(obj)
        return obj

    p_hips = by_name["ORG-hips"]["head"]
    p_spine = by_name["ORG-spine"]["head"]
    p_chest = by_name["ORG-chest"]["head"]
    p_neck = by_name["ORG-neck"]["head"]
    p_head = by_name["DEF-head"]["head"]

    # Torso & Pelvis (generous overlapping volumes so zero gaps appear at any bend!)
    add_box_part("Proxy_Pelvis", p_hips + Vector((0, -1.0, 5.5)), (27.5, 18.5, 24.0), "DEF-hips", mat_pants)
    add_box_part("Proxy_Waist", p_spine + Vector((0, -0.5, 7.5)), (26.0, 18.0, 29.0), "DEF-spine", mat_shirt)
    add_box_part("Proxy_Chest", p_chest + Vector((0, -1.0, 10.5)), (32.5, 20.5, 30.0), "DEF-chest", mat_vest)
    # Front chest emblem (makes forward facing unmistakably readable in videos)
    add_box_part("Proxy_Emblem", p_chest + Vector((0, -11.5, 13.0)), (8.5, 2.2, 8.5), "DEF-chest", mat_accent)
    add_limb_capsule("Proxy_Neck", p_neck - Vector((0, 0, 2.0)), p_head + Vector((0, 0, 4.0)), 6.0, 5.2, "DEF-neck", mat_skin)

    # Stylized Hello Neighbor Head + Nose + Hair cap
    add_box_part("Proxy_Head", p_head + Vector((0, -1.5, 11.5)), (19.0, 20.5, 23.5), "DEF-head", mat_skin)
    add_box_part("Proxy_Nose", p_head + Vector((0, -12.2, 10.5)), (3.8, 4.8, 5.0), "DEF-head", mat_skin)
    add_box_part("Proxy_Hair", p_head + Vector((0, 0.8, 22.0)), (20.8, 21.5, 9.5), "DEF-head", mat_hair)
    add_box_part("Proxy_EyeL", p_head + Vector((4.4, -11.5, 14.0)), (3.2, 1.6, 3.2), "DEF-head", mat_pants)
    add_box_part("Proxy_EyeR", p_head + Vector((-4.4, -11.5, 14.0)), (3.2, 1.6, 3.2), "DEF-head", mat_pants)

    # Arms, Hands & Fingers
    for side in ("L", "R"):
        p_sh = by_name[f"ORG-shoulder_{side}"]["head"]
        p_ua = by_name[f"ORG-upper_arm_{side}"]["head"]
        p_ua2 = by_name[f"DEF-upper_arm_02_{side}"]["head"]
        p_fa = by_name[f"ORG-forearm_{side}"]["head"]
        p_fa2 = by_name[f"DEF-forearm_02_{side}"]["head"]
        p_ha = by_name[f"ORG-hand_{side}"]["head"]
        p_p2 = by_name[f"ORG-palm_02_{side}"]["head"]
        p_m1 = by_name[f"ORG-f_middle_01_{side}"]["head"]

        add_limb_capsule(f"Proxy_Clav_{side}", p_sh, p_ua, 5.6, 6.4, f"DEF-shoulder_{side}", mat_vest)
        add_limb_capsule(f"Proxy_UA1_{side}", p_ua, p_ua2, 6.3, 5.5, f"DEF-upper_arm_01_{side}", mat_shirt)
        add_limb_capsule(f"Proxy_UA2_{side}", p_ua2, p_fa, 5.5, 4.9, f"DEF-upper_arm_02_{side}", mat_shirt)
        add_limb_capsule(f"Proxy_FA1_{side}", p_fa, p_fa2, 4.7, 4.2, f"DEF-forearm_01_{side}", mat_skin)
        add_limb_capsule(f"Proxy_FA2_{side}", p_fa2, p_ha, 4.2, 3.6, f"DEF-forearm_02_{side}", mat_skin)
        add_limb_capsule(f"Proxy_Hand_{side}", p_ha, p_m1, 3.8, 4.2, f"DEF-hand_{side}", mat_skin)

        # Clean proportional articulated fingers skinned to DEF-f_*
        for fname in ("f_index", "f_middle", "f_ring", "f_pinky", "thumb"):
            f1 = by_name[f"ORG-{fname}_01_{side}"]["head"]
            f2 = by_name[f"ORG-{fname}_02_{side}"]["head"]
            f3 = by_name[f"ORG-{fname}_03_{side}"]["head"]
            tip = f3 + (f3 - f2) * 0.55
            add_limb_capsule(f"Proxy_{fname}1_{side}", f1, f2, 1.15, 1.0, f"DEF-{fname}_01_{side}_01", mat_skin, segs=8)
            add_limb_capsule(f"Proxy_{fname}2_{side}", f2, f3, 1.0, 0.85, f"DEF-{fname}_02_{side}", mat_skin, segs=8)
            add_limb_capsule(f"Proxy_{fname}3_{side}", f3, tip, 0.85, 0.65, f"DEF-{fname}_03_{side}", mat_skin, segs=8)

    # Legs & Shoes (sole bottom touches Z=0.0!)
    for side in ("L", "R"):
        p_th = by_name[f"ORG-thigh_{side}"]["head"]
        p_th2 = by_name[f"DEF-thigh_02_{side}"]["head"]
        p_sh = by_name[f"ORG-shin_{side}"]["head"]
        p_sh2 = by_name[f"DEF-shin_02_{side}"]["head"]
        p_ft = by_name[f"ORG-foot_{side}"]["head"]
        p_to = by_name[f"ORG-toe_{side}"]["head"]

        add_limb_capsule(f"Proxy_Th1_{side}", p_th, p_th2, 8.6, 7.6, f"DEF-thigh_01_{side}", mat_pants)
        add_limb_capsule(f"Proxy_Th2_{side}", p_th2, p_sh, 7.6, 6.2, f"DEF-thigh_02_{side}", mat_pants)
        add_limb_capsule(f"Proxy_Sh1_{side}", p_sh, p_sh2, 6.2, 5.2, f"DEF-shin_01_{side}", mat_pants)
        add_limb_capsule(f"Proxy_Sh2_{side}", p_sh2, p_ft, 5.2, 4.4, f"DEF-shin_02_{side}", mat_pants)

        # Sneaker rear (DEF-foot) and toe box (DEF-toe), resting cleanly at Z=0
        heel_c = Vector((p_ft.x, p_ft.y - 2.0, 4.2))
        add_box_part(f"Proxy_Shoe_{side}", heel_c, (9.5, 16.5, 8.4), f"DEF-foot_{side}", mat_shoes)
        toe_c = Vector((p_to.x, p_to.y - 3.0, 3.2))
        add_box_part(f"Proxy_Toe_{side}", toe_c, (9.2, 10.5, 6.4), f"DEF-toe_{side}", mat_accent)

    # Join all proxy parts into a single mesh bound to arm_obj
    bpy.ops.object.select_all(action='DESELECT')
    for obj in parts:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = parts[0]
    bpy.ops.object.join()
    proxy = bpy.context.view_layer.objects.active
    proxy.name = "HN_Player_PreviewMesh"
    proxy.parent = arm_obj
    mod = proxy.modifiers.new("Armature", 'ARMATURE')
    mod.object = arm_obj
    return proxy


def build_studio_stage():
    """Add ground grid plane + 3-point studio lighting + Front and Side cameras."""
    # Studio floor plane at Z = 0.0
    bpy.ops.mesh.primitive_plane_add(size=600.0, location=(0.0, 0.0, 0.0))
    floor = bpy.context.active_object
    floor.name = "Preview_Floor"
    mat_floor = _make_mat("FloorMat", (0.14, 0.16, 0.20, 1.0), 0.75)
    # Checkerboard texture for unmistakable foot-plant verification (zero skating!)
    nt = mat_floor.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    tex_coord = nt.nodes.new("ShaderNodeTexCoord")
    checker = nt.nodes.new("ShaderNodeTexChecker")
    checker.inputs["Scale"].default_value = 24.0
    checker.inputs["Color1"].default_value = (0.16, 0.18, 0.23, 1.0)
    checker.inputs["Color2"].default_value = (0.11, 0.125, 0.16, 1.0)
    nt.links.new(tex_coord.outputs["Generated"], checker.inputs["Vector"])
    nt.links.new(checker.outputs["Color"], bsdf.inputs["Base Color"])
    floor.data.materials.append(mat_floor)

    # Key, Fill, Rim Area Lights
    def add_light(name, loc, rot_deg, energy, size, color):
        ld = bpy.data.lights.new(name, type='AREA')
        ld.energy = energy
        ld.size = size
        ld.color = color
        lo = bpy.data.objects.new(name, ld)
        lo.location = Vector(loc)
        lo.rotation_euler = Euler([math.radians(a) for a in rot_deg], 'XYZ')
        bpy.context.scene.collection.objects.link(lo)
        return lo

    # Studio 3-point lighting calibrated for cm-scaled scene (distance ~350 units)
    add_light("KeyLight", (200.0, -280.0, 320.0), (52.0, 0.0, 35.0), 38000.0, 140.0, (1.0, 0.96, 0.90))
    add_light("FillLight", (-230.0, -210.0, 210.0), (62.0, 0.0, -45.0), 16000.0, 180.0, (0.80, 0.90, 1.0))
    add_light("RimLight", (0.0, 250.0, 270.0), (-55.0, 0.0, 180.0), 26000.0, 150.0, (0.92, 0.96, 1.0))
    # Subtle studio top sun for clean grounding shadows on floor
    sun_d = bpy.data.lights.new("TopSun", type='SUN')
    sun_d.energy = 1.6
    sun_d.angle = math.radians(18.0)
    sun_o = bpy.data.objects.new("TopSun", sun_d)
    sun_o.rotation_euler = Euler((math.radians(32.0), math.radians(15.0), math.radians(20.0)), 'XYZ')
    bpy.context.scene.collection.objects.link(sun_o)

    def add_cam(name, loc, target):
        cd = bpy.data.cameras.new(name)
        cd.lens = 44.0
        cd.clip_start = 1.0
        cd.clip_end = 5000.0
        co = bpy.data.objects.new(name, cd)
        co.location = Vector(loc)
        direction = Vector(target) - co.location
        co.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
        bpy.context.scene.collection.objects.link(co)
        return co

    # Character faces -Y -> Front camera at (0, -415, 96); Side camera at (-415, 0, 96) with full headroom & shoe margin
    cam_front = add_cam("Cam_Front", (0.0, -415.0, 96.0), (0.0, 0.0, 86.0))
    cam_side = add_cam("Cam_Side", (-415.0, -10.0, 96.0), (0.0, 0.0, 86.0))
    bpy.context.scene.camera = cam_front
    return cam_front, cam_side


# ---------------------------------------------------------------------------
# Procedural World-Space -> Bone-Local Pose Helper
# Applies intuitive world-space rotations (pitch/roll/yaw in degrees) onto
# any Rigify ORG-* bone regardless of its quirky bind-pose local roll!
# ---------------------------------------------------------------------------

def set_world_delta_rot(arm_obj, bone_name, pitch_deg=0.0, roll_deg=0.0, yaw_deg=0.0):
    """
    Apply a clean world-space rotation delta on top of the bone's rest orientation:
      pitch_deg: + tilts forward (nod down / bow forward, around Blender +X? Wait: -Y is forward,
                 right-hand rule around +X rotates -Y -> -Z (nod down / pitch forward)! Wait:
                 check cross((1,0,0), (0,-1,0)) = (0,0,-1) -> YES! +pitch around +X bows forward!)
      roll_deg:  + tilts character's top toward character's LEFT (+X):
                 cross((0,-1,0), (0,0,1)) = (-1,0,0), so around +Y rotates +Z -> +X!
                 Wait: cross((0,1,0), (0,0,1)) = (+1,0,0) -> +roll around +Y tilts top toward +X (char LEFT)!
      yaw_deg:   + turns character toward character's LEFT (+X -> -Y? cross((0,0,1), (0,-1,0)) = (+1,0,0)):
                 YES! +yaw around +Z turns character's nose (-Y) toward character's LEFT (+X)!
    """
    pb = arm_obj.pose.bones[bone_name]
    # Convert world delta into bone-local delta using rest matrix of bone in armature space
    rest_rot = pb.bone.matrix_local.to_3x3()
    delta_world = Euler((math.radians(pitch_deg), math.radians(roll_deg), math.radians(yaw_deg)), 'XYZ').to_matrix()
    # Local delta R_local such that rest_rot @ R_local = delta_world @ rest_rot
    # => R_local = rest_rot.transposed() @ delta_world @ rest_rot
    delta_local = rest_rot.transposed() @ delta_world @ rest_rot
    pb.rotation_mode = 'XYZ'
    pb.rotation_euler = delta_local.to_euler('XYZ')


def set_world_delta_loc(arm_obj, bone_name, dx=0.0, dy=0.0, dz=0.0):
    """Apply a clean world-space translation delta (in cm) into bone-local space."""
    pb = arm_obj.pose.bones[bone_name]
    rest_rot = pb.bone.matrix_local.to_3x3()
    delta_world = Vector((dx, dy, dz))
    pb.location = rest_rot.transposed() @ delta_world


def set_finger_pose(arm_obj, side, curl_index=20.0, curl_middle=24.0, curl_ring=28.0, curl_pinky=32.0, curl_thumb=18.0, spread=0.0):
    """Articulate all 5 fingers naturally (curl in degrees along natural flexion axis)."""
    # In this Rigify skeleton, local X is the finger flexion hinge! Let's verify sign: +X curls inward for L/R.
    # For safety, apply curl in bone-local X across 3 phalanges (0.45, 0.85, 0.65 distribution)
    specs = [
        ("f_index", curl_index, -spread),
        ("f_middle", curl_middle, -spread * 0.2),
        ("f_ring", curl_ring, spread * 0.4),
        ("f_pinky", curl_pinky, spread),
        ("thumb", curl_thumb, spread * 0.6),
    ]
    for fname, curl, spr in specs:
        for seg, mult in (("01", 0.55), ("02", 0.90), ("03", 0.65)):
            bn = f"ORG-{fname}_{seg}_{side}"
            if bn in arm_obj.pose.bones:
                pb = arm_obj.pose.bones[bn]
                pb.rotation_mode = 'XYZ'
                z_sp = math.radians(spr) if seg == "01" else 0.0
                pb.rotation_euler = Euler((math.radians(curl * mult), 0.0, z_sp), 'XYZ')


# ---------------------------------------------------------------------------
# Smooth Periodic Signal Helpers (Guarantee C1 Seamless Loops!)
# ---------------------------------------------------------------------------

def smoothstep(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)

def periodic_bump(b, center, half_width, period=16.0):
    """Smooth raised-cosine pulse in [0, 1] centered at beat `center` mod `period`."""
    d = ((b - center + period * 0.5) % period) - period * 0.5
    if abs(d) >= half_width:
        return 0.0
    return 0.5 * (1.0 + math.cos(math.pi * d / half_width))

def periodic_window(b, start, end, feather=0.45, period=16.0):
    """Smooth plateau in [0, 1] active across [start, end] mod `period`."""
    # Shift into [0, period)
    bb = b % period
    # Evaluate shortest distance inside [start, end]
    def eval_at(x):
        if x < start - feather or x > end + feather:
            return 0.0
        if x < start:
            return smoothstep((x - (start - feather)) / feather)
        if x > end:
            return smoothstep(((end + feather) - x) / feather)
        return 1.0
    return max(eval_at(bb), eval_at(bb + period), eval_at(bb - period))


# ---------------------------------------------------------------------------
# EMOTE 1: AN_Player_Emote_BounceGroove (Billy Bounce-inspired, 85.5 BPM)
# 16 beats (4 bars) | 30 FPS | 337 frames (1..337, 11.233s)
# ---------------------------------------------------------------------------

def pose_bounce_groove(arm_obj, u):
    """
    Evaluate Emote 1 at normalized loop phase u in [0, 1) -> beat b in [0, 16).
    Bar 1 (0..4):  Elastic double-bounce step-touch R/L + diagonal arm pump
    Bar 2 (4..8):  Heel-toe pivot + alternating crisp kick-flicks + chest wave
    Bar 3 (8..12): Low-stance pocket drop + crisp ribcage pops + forearm flicks
    Bar 4 (12..16): Cross-tap shuffle + upward chest lift + smooth settle into Bar 1
    """
    b = (u % 1.0) * 16.0
    tau = 2.0 * math.pi

    # Phase weights for the 4 distinct bars (smooth transitions, wrap seamlessly at 0/16)
    w1 = periodic_window(b, 0.2, 3.8, 0.45)
    w2 = periodic_window(b, 4.2, 7.8, 0.45)
    w3 = periodic_window(b, 8.2, 11.8, 0.45)
    w4 = periodic_window(b, 12.2, 15.8, 0.45)

    # Signature Billy-Bounce double-time vertical elastic bounce (2 bounces per beat = 32 cycles / 16 beats)
    # Sharp drop on beat/half-beat, buoyant rebound in between
    bounce_raw = -0.5 * (1.0 + math.cos(tau * 2.0 * b))
    bounce_amp = 4.2 * w1 + 4.8 * w2 + 3.6 * w3 + 4.5 * w4 + 3.8 * (1.0 - min(1.0, w1 + w2 + w3 + w4))
    pelvis_z = -4.5 + bounce_raw * bounce_amp

    # Delayed follow-through phases
    b_sp = (b - 0.10) % 16.0
    b_ch = (b - 0.18) % 16.0
    b_arm = (b - 0.22) % 16.0
    b_hd = (b - 0.26) % 16.0

    # --- FOOT IK TARGETS (in cm delta from rest) & PELVIS WEIGHT TRANSFER ---
    # Default planted stance at rest
    fl_x = fl_y = fl_z = fl_pitch = fl_yaw = fl_roll = 0.0
    fr_x = fr_y = fr_z = fr_pitch = fr_yaw = fr_roll = 0.0
    pelvis_x = 0.0
    pelvis_y = 0.0
    pelvis_pitch = 5.0
    pelvis_roll = 0.0
    pelvis_yaw = 0.0

    # --- BAR 1 (beats 0..4): Grounded step-touch R (0..2), then L (2..4) ---
    # Beat 0.5..1.5: shift weight onto L (+X), R foot steps out (-X) and taps heel out (-Y)
    p_b1_r = periodic_bump(b, 1.0, 0.85)
    p_b1_r_lift = periodic_bump(b, 0.55, 0.35) + periodic_bump(b, 1.45, 0.35)
    p_b1_l = periodic_bump(b, 3.0, 0.85)
    p_b1_l_lift = periodic_bump(b, 2.55, 0.35) + periodic_bump(b, 3.45, 0.35)

    pelvis_x += 7.5 * p_b1_r - 7.5 * p_b1_l
    pelvis_roll += -6.0 * p_b1_r + 6.0 * p_b1_l
    pelvis_yaw += 12.0 * p_b1_r - 12.0 * p_b1_l
    fr_x += -18.0 * p_b1_r
    fr_y += -8.0 * p_b1_r
    fr_z += 9.5 * p_b1_r_lift + 1.2 * p_b1_r
    fr_pitch += -18.0 * p_b1_r  # heel tap (toe up!)
    fr_yaw += -22.0 * p_b1_r

    fl_x += 18.0 * p_b1_l
    fl_y += -8.0 * p_b1_l
    fl_z += 9.5 * p_b1_l_lift + 1.2 * p_b1_l
    fl_pitch += -18.0 * p_b1_l
    fl_yaw += 22.0 * p_b1_l

    # --- BAR 2 (beats 4..8): Signature elastic side-kick & ankle flick (R at 4.5..5.8, L at 6.5..7.8) ---
    p_b2_r_sup = periodic_window(b, 4.15, 5.85, 0.35)  # weight planted on Left!
    p_b2_r_kick = periodic_bump(b, 4.75, 0.45)         # forward-side kick
    p_b2_r_flick = periodic_bump(b, 5.45, 0.42)        # playful back/out ankle flick
    p_b2_l_sup = periodic_window(b, 6.15, 7.85, 0.35)  # weight planted on Right!
    p_b2_l_kick = periodic_bump(b, 6.75, 0.45)
    p_b2_l_flick = periodic_bump(b, 7.45, 0.42)

    pelvis_x += 9.2 * p_b2_r_sup - 9.2 * p_b2_l_sup
    pelvis_roll += -8.5 * p_b2_r_sup + 8.5 * p_b2_l_sup
    pelvis_yaw += 16.0 * p_b2_r_kick - 10.0 * p_b2_r_flick - 16.0 * p_b2_l_kick + 10.0 * p_b2_l_flick

    fr_x += -22.0 * p_b2_r_kick - 20.0 * p_b2_r_flick
    fr_y += -16.0 * p_b2_r_kick + 14.0 * p_b2_r_flick
    fr_z += 22.0 * p_b2_r_kick + 19.0 * p_b2_r_flick
    fr_pitch += -22.0 * p_b2_r_kick + 28.0 * p_b2_r_flick
    fr_yaw += -26.0 * p_b2_r_kick - 14.0 * p_b2_r_flick

    fl_x += 22.0 * p_b2_l_kick + 20.0 * p_b2_l_flick
    fl_y += -16.0 * p_b2_l_kick + 14.0 * p_b2_l_flick
    fl_z += 22.0 * p_b2_l_kick + 19.0 * p_b2_l_flick
    fl_pitch += -22.0 * p_b2_l_kick + 28.0 * p_b2_l_flick
    fl_yaw += 26.0 * p_b2_l_kick + 14.0 * p_b2_l_flick

    # --- BAR 3 (beats 8..12): Low-stance pocket groove + wide planted feet + ribcage pops ---
    p_b3_wide = periodic_window(b, 8.2, 11.75, 0.45)
    p_b3_step_in = periodic_bump(b, 8.15, 0.28)
    p_b3_step_out = periodic_bump(b, 11.80, 0.28)
    pelvis_z += -6.5 * p_b3_wide
    pelvis_pitch += 10.0 * p_b3_wide
    # Slight rhythmic hip sway inside wide stance
    b3_sway = math.sin(tau * (b - 8.0) * 0.5) * p_b3_wide
    pelvis_x += 6.5 * b3_sway
    pelvis_roll += -5.5 * b3_sway
    fl_x += 11.0 * p_b3_wide
    fr_x += -11.0 * p_b3_wide
    fl_z += 8.0 * (p_b3_step_in + p_b3_step_out)
    fr_z += 8.0 * (p_b3_step_in + p_b3_step_out)
    fl_yaw += 14.0 * p_b3_wide
    fr_yaw += -14.0 * p_b3_wide

    # --- BAR 4 (beats 12..16): Cross-tap shuffle (R cross 12.5, L cross 14.0) + celebratory lift 15.2 ---
    p_b4_rx = periodic_bump(b, 12.75, 0.65)
    p_b4_lx = periodic_bump(b, 14.25, 0.65)
    p_b4_lift = periodic_bump(b, 15.35, 0.55)

    pelvis_x += 8.0 * p_b4_rx - 8.0 * p_b4_lx
    pelvis_z += 3.8 * p_b4_lift
    pelvis_yaw += -18.0 * p_b4_rx + 18.0 * p_b4_lx
    # R crosses in front of L (+X, -Y)
    fr_x += 18.0 * p_b4_rx
    fr_y += -14.0 * p_b4_rx
    fr_z += 12.0 * periodic_bump(b, 12.45, 0.28) + 10.0 * periodic_bump(b, 13.10, 0.28) + 1.5 * p_b4_rx
    fr_pitch += 20.0 * p_b4_rx  # toe tap
    # L crosses in front of R (-X, -Y)
    fl_x += -18.0 * p_b4_lx
    fl_y += -14.0 * p_b4_lx
    fl_z += 12.0 * periodic_bump(b, 13.95, 0.28) + 10.0 * periodic_bump(b, 14.60, 0.28) + 1.5 * p_b4_lx
    fl_pitch += 20.0 * p_b4_lx
    # Subtle heel rise on celebratory beat 15.35
    fl_pitch += 14.0 * p_b4_lift
    fr_pitch += 14.0 * p_b4_lift
    fl_z += 2.2 * p_b4_lift
    fr_z += 2.2 * p_b4_lift

    # Clamp feet strictly >= 0 (never sink through floor!)
    fl_z = max(0.0, fl_z)
    fr_z = max(0.0, fr_z)

    # Apply Pelvis & Foot IK + Knee Poles
    set_world_delta_loc(arm_obj, "ORG-hips", pelvis_x, pelvis_y, pelvis_z)
    set_world_delta_rot(arm_obj, "ORG-hips", pelvis_pitch, pelvis_roll, pelvis_yaw)

    set_world_delta_loc(arm_obj, "CTRL_IK_foot_L", fl_x, fl_y, fl_z)
    set_world_delta_rot(arm_obj, "CTRL_IK_foot_L", fl_pitch, fl_roll, fl_yaw)
    set_world_delta_loc(arm_obj, "CTRL_IK_foot_R", fr_x, fr_y, fr_z)
    set_world_delta_rot(arm_obj, "CTRL_IK_foot_R", fr_pitch, fr_roll, fr_yaw)

    # Dynamic knee pole vectors follow foot X/yaw so knees track naturally over toes!
    set_world_delta_loc(arm_obj, "CTRL_POLE_knee_L", fl_x * 0.9 + 6.0 * p_b3_wide, -10.0, fl_z * 0.3)
    set_world_delta_loc(arm_obj, "CTRL_POLE_knee_R", fr_x * 0.9 - 6.0 * p_b3_wide, -10.0, fr_z * 0.3)

    # --- SPINE, CHEST, NECK, HEAD (with lag + contrapposto + ribcage pops) ---
    sp_bounce = math.sin(tau * 2.0 * b_sp)
    ch_bounce = math.sin(tau * 2.0 * b_ch)
    hd_nod = -0.5 * (1.0 + math.cos(tau * 2.0 * b_hd))

    # Bar 3 crisp ribcage isolations on half-beats
    rib_pop = math.sin(tau * 1.0 * (b_ch - 8.0)) * periodic_window(b_ch, 8.2, 11.8, 0.45)

    spine_pitch = 4.0 + 3.5 * sp_bounce + 6.0 * p_b3_wide - 5.0 * p_b4_lift
    spine_roll = -pelvis_roll * 0.45 + 7.5 * rib_pop
    spine_yaw = -pelvis_yaw * 0.35 + 8.0 * math.sin(tau * 0.5 * b_sp) * w1

    chest_pitch = 3.0 + 4.5 * ch_bounce - 8.0 * p_b4_lift + 5.0 * (p_b2_r_kick + p_b2_l_kick)
    chest_roll = -pelvis_roll * 0.4 + 10.0 * rib_pop
    chest_yaw = -pelvis_yaw * 0.45 + 14.0 * (p_b1_l - p_b1_r) + 12.0 * (p_b4_rx - p_b4_lx)

    neck_pitch = -3.0 + 4.5 * hd_nod
    neck_roll = -chest_roll * 0.35
    neck_yaw = -chest_yaw * 0.35

    head_pitch = -4.0 + 10.5 * hd_nod + 6.0 * p_b3_wide - 8.0 * p_b4_lift
    head_roll = -chest_roll * 0.4 + 9.0 * (p_b2_r_kick - p_b2_l_kick) + 7.0 * (p_b1_r - p_b1_l)
    head_yaw = -chest_yaw * 0.5 - pelvis_yaw * 0.3 + 8.0 * rib_pop

    set_world_delta_rot(arm_obj, "ORG-spine", spine_pitch, spine_roll, spine_yaw)
    set_world_delta_rot(arm_obj, "ORG-chest", chest_pitch, chest_roll, chest_yaw)
    set_world_delta_rot(arm_obj, "ORG-neck", neck_pitch, neck_roll, neck_yaw)
    set_world_delta_rot(arm_obj, "ORG-head", head_pitch, head_roll, head_yaw)

    # --- SHOULDERS, ARMS, FOREARMS, HANDS & FINGERS ---
    # Note: In rest pose (A-pose), upper_arm_L points (+0.85, 0, -0.53) (~32 deg below horizontal).
    # In world delta rot:
    #   roll_deg (+ around +Y rotates +X -> -Z? Check: cross((0,1,0), (1,0,0)) = (0,0,-1) -> YES!
    #     So +roll drops Left arm DOWN toward hip, -roll raises Left arm UP!
    #     And for Right arm (-X): +roll raises Right arm UP, -roll drops Right arm DOWN!)
    #   yaw_deg (+ around +Z rotates +X -> +Y (BACK), so -yaw swings Left arm FORWARD (-Y)!
    #     And for Right arm (-X): +yaw swings Right arm FORWARD (-Y)!)
    arm_pulse = math.sin(tau * 2.0 * b_arm)

    # Base groovy relaxed street-dance arm posture (arms down ~28 deg from A-pose, elbows forward & bent)
    # Bar 1: Diagonal opposite-arm pump with relaxed shoulder bounce
    # Bar 2: Chest-level double-wrist wave + swagger sway
    # Bar 3: Low pocket forearm pops (elbows bent ~85 deg, snapping on rib pops)
    # Bar 4: Cross-body sweep into celebratory open-arm lift on beat 15.35
    sh_l_roll = -6.0 * arm_pulse * w1 - 12.0 * p_b2_l_kick - 10.0 * max(0.0, rib_pop) - 10.0 * p_b4_lift
    sh_r_roll = -6.0 * arm_pulse * w1 + 12.0 * p_b2_r_kick - 10.0 * max(0.0, -rib_pop) + 10.0 * p_b4_lift
    set_world_delta_rot(arm_obj, "ORG-shoulder_L", 0.0, sh_l_roll, -5.0 * p_b1_r)
    set_world_delta_rot(arm_obj, "ORG-shoulder_R", 0.0, sh_r_roll, 5.0 * p_b1_l)

    # Upper arms (Left: +roll=down, -roll=up, -yaw=forward; Right: -roll=down, +roll=up, +yaw=forward)
    # Kept wide/asymmetric so forearms NEVER clip across chest while silhouettes stay super expressive!
    ua_l_roll = (
        28.0                                  # relaxed groove from A-pose
        - 26.0 * p_b1_r + 14.0 * p_b1_l       # Bar 1 asymmetric diagonal pump
        - 32.0 * w2 + 18.0 * math.sin(tau * b_arm) * w2  # Bar 2 alternating chest wave
        - 16.0 * w3 - 20.0 * rib_pop          # Bar 3 pocket pop
        - 18.0 * p_b4_rx - 52.0 * p_b4_lift   # Bar 4 sweep & celebratory open lift
        + 7.0 * arm_pulse
    )
    ua_l_yaw = (
        -14.0
        - 24.0 * p_b1_r + 14.0 * p_b1_l
        - 16.0 * w2 - 14.0 * math.cos(tau * b_arm) * w2
        - 18.0 * w3 - 14.0 * rib_pop
        - 18.0 * p_b4_rx + 22.0 * p_b4_lift
    )
    ua_l_pitch = -18.0 - 16.0 * w2 - 12.0 * p_b3_wide - 20.0 * p_b4_lift

    ua_r_roll = (
        -28.0
        + 26.0 * p_b1_l - 14.0 * p_b1_r
        + 32.0 * w2 + 18.0 * math.sin(tau * b_arm) * w2
        + 16.0 * w3 - 20.0 * rib_pop
        + 18.0 * p_b4_lx + 52.0 * p_b4_lift
        - 7.0 * arm_pulse
    )
    ua_r_yaw = (
        14.0
        + 24.0 * p_b1_l - 14.0 * p_b1_r
        + 16.0 * w2 - 14.0 * math.cos(tau * b_arm) * w2
        + 18.0 * w3 - 14.0 * rib_pop
        + 18.0 * p_b4_lx - 22.0 * p_b4_lift
    )
    ua_r_pitch = -18.0 - 16.0 * w2 - 12.0 * p_b3_wide - 20.0 * p_b4_lift

    set_world_delta_rot(arm_obj, "ORG-upper_arm_L", ua_l_pitch, ua_l_roll, ua_l_yaw)
    set_world_delta_rot(arm_obj, "ORG-upper_arm_R", ua_r_pitch, ua_r_roll, ua_r_yaw)

    # Forearms: clean elbow flexion + controlled lift (zero forearm collision!)
    fa_l_bend = 50.0 + 28.0 * p_b1_r + 24.0 * w2 + 34.0 * w3 + 18.0 * p_b4_rx - 28.0 * p_b4_lift + 12.0 * arm_pulse
    fa_r_bend = 50.0 + 28.0 * p_b1_l + 24.0 * w2 + 34.0 * w3 + 18.0 * p_b4_lx - 28.0 * p_b4_lift - 12.0 * arm_pulse
    fa_l_up = 16.0 + 18.0 * p_b1_r + 22.0 * w2 + 16.0 * w3 + 18.0 * p_b4_lift
    fa_r_up = -(16.0 + 18.0 * p_b1_l + 22.0 * w2 + 16.0 * w3 + 18.0 * p_b4_lift)
    for side, bend, twist, up_z in (
        ("L", fa_l_bend, 16.0 * w2 + 12.0 * rib_pop, fa_l_up),
        ("R", fa_r_bend, -16.0 * w2 - 12.0 * rib_pop, fa_r_up),
    ):
        pb = arm_obj.pose.bones[f"ORG-forearm_{side}"]
        pb.rotation_mode = 'XYZ'
        pb.rotation_euler = Euler((math.radians(bend), math.radians(twist), math.radians(up_z)), 'XYZ')

    # Loose-wrist secondary snap (natural relaxed range)
    wrist_wave = math.sin(tau * 2.0 * (b - 0.30))
    for side, sgn in (("L", 1.0), ("R", -1.0)):
        pb = arm_obj.pose.bones[f"ORG-hand_{side}"]
        pb.rotation_mode = 'XYZ'
        w_flex = 12.0 * wrist_wave + 14.0 * w2 * math.cos(tau * b_arm) - 10.0 * p_b4_lift
        w_dev = sgn * (8.0 * w3 + 8.0 * p_b4_lift)
        pb.rotation_euler = Euler((math.radians(w_flex), 0.0, math.radians(w_dev)), 'XYZ')

    # Expressive relaxed street-dance hands (natural curl, open spread on Bar 4 lift!)
    open_f = 1.0 - 0.65 * p_b4_lift
    set_finger_pose(arm_obj, "L", 34 * open_f, 44 * open_f, 52 * open_f, 56 * open_f, 24 * open_f, spread=8 * p_b4_lift)
    set_finger_pose(arm_obj, "R", 34 * open_f, 44 * open_f, 52 * open_f, 56 * open_f, 24 * open_f, spread=8 * p_b4_lift)


# ---------------------------------------------------------------------------
# EMOTE 2: AN_Player_Emote_ClubStep (She Bugging-inspired, 124.7 BPM)
# 16 beats (4 bars) | 30 FPS | 231 frames (1..231, 7.700s, 0.0ms drift!)
# ---------------------------------------------------------------------------

def pose_club_step(arm_obj, u):
    """
    Evaluate Emote 2 at normalized loop phase u in [0, 1) -> beat b in [0, 16).
    Bar 1 (0..4):   Snappy high-knee in-place club march + tight elbow-tuck shoulder pops
    Bar 2 (4..8):   Syncopated double-tap hip sway (R-R, L-L) + palm-out wrist flicks
    Bar 3 (8..12):  Athletic side-lunge attitude lean + double chest-pop accents (beats 9.5 & 10.5)
    Bar 4 (12..16): Rapid heel-bounce pivot + alternating rising arm roll back into Bar 1
    """
    b = (u % 1.0) * 16.0
    tau = 2.0 * math.pi

    w1 = periodic_window(b, 0.15, 3.85, 0.35)
    w2 = periodic_window(b, 4.15, 7.85, 0.35)
    w3 = periodic_window(b, 8.15, 11.85, 0.35)
    w4 = periodic_window(b, 12.15, 15.85, 0.35)

    b_sp = (b - 0.08) % 16.0
    b_ch = (b - 0.14) % 16.0
    b_arm = (b - 0.16) % 16.0
    b_hd = (b - 0.20) % 16.0

    # Punchy on-beat club bounce (1 strong drop per beat!)
    club_drop = -0.5 * (1.0 + math.cos(tau * b))
    pelvis_z = -3.8 + club_drop * (4.6 * w1 + 4.0 * w2 + 3.0 * w3 + 4.8 * w4 + 3.8 * (1.0 - min(1.0, w1 + w2 + w3 + w4)))
    pelvis_x = 0.0
    pelvis_y = 0.0
    pelvis_pitch = 4.0
    pelvis_roll = 0.0
    pelvis_yaw = 0.0

    fl_x = fl_y = fl_z = fl_pitch = fl_yaw = fl_roll = 0.0
    fr_x = fr_y = fr_z = fr_pitch = fr_yaw = fr_roll = 0.0

    # --- BAR 1 (beats 0..4): Crisp alternating high-knee club march (R on 0.5 & 2.5, L on 1.5 & 3.5) ---
    m_r = periodic_bump(b, 0.5, 0.44) + periodic_bump(b, 2.5, 0.44)
    m_l = periodic_bump(b, 1.5, 0.44) + periodic_bump(b, 3.5, 0.44)

    pelvis_x += 7.8 * m_r - 7.8 * m_l
    pelvis_roll += -7.0 * m_r + 7.0 * m_l
    pelvis_yaw += 11.0 * m_r - 11.0 * m_l
    # High snappy knee lift (foot lifts 26cm and tucks slightly back/in!)
    fr_z += 26.0 * m_r
    fr_y += 6.0 * m_r
    fr_x += 3.0 * m_r
    fr_pitch += 28.0 * m_r  # toe pointed slightly down on lift

    fl_z += 26.0 * m_l
    fl_y += 6.0 * m_l
    fl_x += -3.0 * m_l
    fl_pitch += 28.0 * m_l

    # --- BAR 2 (beats 4..8): Syncopated double-tap hip sway R-R (4.2..5.8), L-L (6.2..7.8) ---
    sw_r_hold = periodic_window(b, 4.15, 5.85, 0.30)
    sw_r_tap = periodic_bump(b, 4.5, 0.30) + periodic_bump(b, 5.25, 0.30)
    sw_l_hold = periodic_window(b, 6.15, 7.85, 0.30)
    sw_l_tap = periodic_bump(b, 6.5, 0.30) + periodic_bump(b, 7.25, 0.30)

    pelvis_x += (7.5 + 3.5 * sw_r_tap) * sw_r_hold - (7.5 + 3.5 * sw_l_tap) * sw_l_hold
    pelvis_roll += (-7.5 - 4.5 * sw_r_tap) * sw_r_hold + (7.5 + 4.5 * sw_l_tap) * sw_l_hold
    pelvis_yaw += -14.0 * sw_r_hold + 14.0 * sw_l_hold

    fr_x += -14.0 * sw_r_hold
    fr_y += -6.0 * sw_r_hold
    fr_z += 7.5 * sw_r_tap
    fr_pitch += 22.0 * sw_r_hold

    fl_x += 14.0 * sw_l_hold
    fl_y += -6.0 * sw_l_hold
    fl_z += 7.5 * sw_l_tap
    fl_pitch += 22.0 * sw_l_hold

    # --- BAR 3 (beats 8..12): Athletic side-lunge attitude pose onto R + double chest pop ---
    lunge = periodic_window(b, 8.35, 11.45, 0.40)
    lunge_step_in = periodic_bump(b, 8.20, 0.25)
    lunge_step_out = periodic_bump(b, 11.60, 0.28)
    pop1 = periodic_bump(b, 9.5, 0.32)
    pop2 = periodic_bump(b, 10.5, 0.32)
    pop_hit = pop1 + pop2

    pelvis_x += -12.5 * lunge
    pelvis_z += -6.0 * lunge + 2.2 * pop_hit
    pelvis_roll += 11.0 * lunge
    pelvis_yaw += 24.0 * lunge

    fr_x += -16.0 * lunge
    fr_y += -5.0 * lunge
    fr_z += 12.0 * (lunge_step_in + lunge_step_out)
    fr_yaw += -16.0 * lunge

    fl_x += 10.0 * lunge
    fl_y += 6.0 * lunge
    fl_z += 3.0 * pop_hit + 5.0 * lunge_step_out
    fl_pitch += 24.0 * lunge  # trailing toe point

    # --- BAR 4 (beats 12..16): Rapid alternating club heel-bounce pivot back to center ---
    p4_a = periodic_bump(b, 12.5, 0.42) + periodic_bump(b, 14.5, 0.42)
    p4_b = periodic_bump(b, 13.5, 0.42) + periodic_bump(b, 15.5, 0.42)

    pelvis_x += 6.5 * p4_a - 6.5 * p4_b
    pelvis_yaw += 16.0 * p4_a - 16.0 * p4_b
    pelvis_roll += -5.5 * p4_a + 5.5 * p4_b

    fr_z += 13.0 * p4_a
    fr_yaw += -22.0 * p4_a + 10.0 * p4_b
    fr_pitch += -14.0 * p4_a

    fl_z += 13.0 * p4_b
    fl_yaw += 22.0 * p4_b - 10.0 * p4_a
    fl_pitch += -14.0 * p4_b

    fl_z = max(0.0, fl_z)
    fr_z = max(0.0, fr_z)

    set_world_delta_loc(arm_obj, "ORG-hips", pelvis_x, pelvis_y, pelvis_z)
    set_world_delta_rot(arm_obj, "ORG-hips", pelvis_pitch, pelvis_roll, pelvis_yaw)

    set_world_delta_loc(arm_obj, "CTRL_IK_foot_L", fl_x, fl_y, fl_z)
    set_world_delta_rot(arm_obj, "CTRL_IK_foot_L", fl_pitch, fl_roll, fl_yaw)
    set_world_delta_loc(arm_obj, "CTRL_IK_foot_R", fr_x, fr_y, fr_z)
    set_world_delta_rot(arm_obj, "CTRL_IK_foot_R", fr_pitch, fr_roll, fr_yaw)

    set_world_delta_loc(arm_obj, "CTRL_POLE_knee_L", fl_x * 0.85, -14.0, fl_z * 0.45)
    set_world_delta_loc(arm_obj, "CTRL_POLE_knee_R", fr_x * 0.85, -14.0, fr_z * 0.45)

    # --- SPINE, CHEST, NECK, HEAD (tight club attitude + crisp chest pops) ---
    sp_hit = -0.5 * (1.0 + math.cos(tau * b_sp))
    hd_hit = -0.5 * (1.0 + math.cos(tau * b_hd))

    spine_pitch = 4.0 + 4.5 * sp_hit + 5.0 * lunge - 9.0 * pop_hit
    spine_roll = -pelvis_roll * 0.45 - 6.0 * lunge
    spine_yaw = -pelvis_yaw * 0.35

    chest_pitch = 4.0 + 6.0 * sp_hit - 14.0 * pop_hit + 5.0 * w1
    chest_roll = -pelvis_roll * 0.45 + 10.0 * (m_l - m_r) - 7.0 * lunge
    chest_yaw = -pelvis_yaw * 0.55 + 14.0 * (m_r - m_l) + 14.0 * (p4_b - p4_a)

    neck_pitch = -3.0 + 5.0 * hd_hit + 4.0 * pop_hit
    neck_roll = -chest_roll * 0.4
    neck_yaw = -chest_yaw * 0.4

    head_pitch = -4.0 + 11.0 * hd_hit + 8.0 * pop_hit
    head_roll = -chest_roll * 0.45 + 12.0 * lunge + 8.0 * (sw_r_hold - sw_l_hold)
    head_yaw = -chest_yaw * 0.55 - pelvis_yaw * 0.40 - 10.0 * lunge

    set_world_delta_rot(arm_obj, "ORG-spine", spine_pitch, spine_roll, spine_yaw)
    set_world_delta_rot(arm_obj, "ORG-chest", chest_pitch, chest_roll, chest_yaw)
    set_world_delta_rot(arm_obj, "ORG-neck", neck_pitch, neck_roll, neck_yaw)
    set_world_delta_rot(arm_obj, "ORG-head", head_pitch, head_roll, head_yaw)

    # --- SHOULDERS, ARMS, FOREARMS, HANDS & FINGERS ---
    # Bar 1: Tight alternating elbow-tuck shoulder pops (signature compact attitude!)
    # Bar 2: Snappy palm-out "dismiss/wave" flick on active side, hip-frame on other
    # Bar 3: Confident hands-near-chest / chin frame pulsing sharply on pop1 & pop2
    # Bar 4: Alternating tight forearm roll rising from waist to chest
    roll_cyc = math.sin(tau * 2.0 * (b_arm - 12.0)) * w4

    sh_l_roll = -14.0 * m_l - 8.0 * pop_hit - 10.0 * sw_l_tap - 8.0 * roll_cyc
    sh_r_roll = 14.0 * m_r + 8.0 * pop_hit + 10.0 * sw_r_tap - 8.0 * roll_cyc
    set_world_delta_rot(arm_obj, "ORG-shoulder_L", 0.0, sh_l_roll, -6.0 * m_l)
    set_world_delta_rot(arm_obj, "ORG-shoulder_R", 0.0, sh_r_roll, 6.0 * m_r)

    ua_l_roll = (
        28.0
        - 24.0 * m_l + 8.0 * m_r                # Bar 1 compact alternating pop
        - 36.0 * sw_l_hold - 16.0 * sw_l_tap    # Bar 2 wave flick on L
        - 20.0 * lunge - 14.0 * pop_hit         # Bar 3 asymmetric attitude frame (L slightly lower)
        - 20.0 * w4 - 16.0 * roll_cyc           # Bar 4 arm roll
    )
    ua_l_yaw = (
        -16.0
        - 16.0 * m_l - 8.0 * m_r
        - 18.0 * sw_l_hold - 10.0 * sw_r_hold
        - 22.0 * lunge - 8.0 * pop_hit
        - 22.0 * w4 - 12.0 * math.cos(tau * 2.0 * (b_arm - 12.0)) * w4
    )
    ua_l_pitch = -22.0 - 16.0 * w1 - 14.0 * lunge - 12.0 * w4

    ua_r_roll = (
        -28.0
        + 24.0 * m_r - 8.0 * m_l
        + 36.0 * sw_r_hold + 16.0 * sw_r_tap
        + 36.0 * lunge + 16.0 * pop_hit         # Bar 3 R arm higher (clean asymmetric silhouette!)
        + 20.0 * w4 - 16.0 * roll_cyc
    )
    ua_r_yaw = (
        16.0
        + 16.0 * m_r + 8.0 * m_l
        + 18.0 * sw_r_hold + 10.0 * sw_l_hold
        + 22.0 * lunge + 8.0 * pop_hit
        + 22.0 * w4 - 12.0 * math.cos(tau * 2.0 * (b_arm - 12.0)) * w4
    )
    ua_r_pitch = -22.0 - 16.0 * w1 - 18.0 * lunge - 12.0 * w4

    set_world_delta_rot(arm_obj, "ORG-upper_arm_L", ua_l_pitch, ua_l_roll, ua_l_yaw)
    set_world_delta_rot(arm_obj, "ORG-upper_arm_R", ua_r_pitch, ua_r_roll, ua_r_yaw)

    # Tight bent elbows lifted cleanly to chest/shoulder height with ZERO forearm crossing!
    fa_l_bend = 64.0 + 22.0 * m_l - 26.0 * sw_l_tap + 14.0 * lunge + 14.0 * pop_hit + 18.0 * roll_cyc
    fa_r_bend = 64.0 + 22.0 * m_r - 26.0 * sw_r_tap + 18.0 * lunge + 14.0 * pop_hit - 18.0 * roll_cyc
    fa_l_up = 22.0 + 14.0 * m_l - 14.0 * sw_l_tap + 10.0 * lunge + 12.0 * roll_cyc
    fa_r_up = -(22.0 + 14.0 * m_r - 14.0 * sw_r_tap + 20.0 * lunge - 12.0 * roll_cyc)
    for side, bend, twist, up_z in (
        ("L", fa_l_bend, 16.0 * w1 + 12.0 * lunge + 14.0 * roll_cyc, fa_l_up),
        ("R", fa_r_bend, -16.0 * w1 - 12.0 * lunge + 14.0 * roll_cyc, fa_r_up),
    ):
        pb = arm_obj.pose.bones[f"ORG-forearm_{side}"]
        pb.rotation_mode = 'XYZ'
        pb.rotation_euler = Euler((math.radians(bend), math.radians(twist), math.radians(up_z)), 'XYZ')

    # Crisp wrist flicks on palm-out Bar 2 taps & chest-frame pops
    for side, flick in (("L", sw_l_tap), ("R", sw_r_tap)):
        pb = arm_obj.pose.bones[f"ORG-hand_{side}"]
        pb.rotation_mode = 'XYZ'
        w_flex = -22.0 * flick + 12.0 * pop_hit + 10.0 * math.sin(tau * b_arm) * w1
        pb.rotation_euler = Euler((math.radians(w_flex), 0.0, 0.0), 'XYZ')

    # Finger articulation: expressive index/open gesture on taps & attitude pops!
    open_l = 1.0 - 0.7 * max(sw_l_tap, pop_hit)
    open_r = 1.0 - 0.7 * max(sw_r_tap, pop_hit)
    set_finger_pose(arm_obj, "L", 22 * open_l, 36 * open_l, 48 * open_l, 52 * open_l, 22 * open_l, spread=8 * sw_l_tap)
    set_finger_pose(arm_obj, "R", 22 * open_r, 36 * open_r, 48 * open_r, 52 * open_r, 22 * open_r, spread=8 * sw_r_tap)


# ---------------------------------------------------------------------------
# Keyframing, Baking, Verification, Export & Preview Rendering
# ---------------------------------------------------------------------------

ANIM_CONTROLS = [
    "ORG-hips", "ORG-spine", "ORG-chest", "ORG-neck", "ORG-head",
    "ORG-shoulder_L", "ORG-upper_arm_L", "ORG-forearm_L", "ORG-hand_L",
    "ORG-shoulder_R", "ORG-upper_arm_R", "ORG-forearm_R", "ORG-hand_R",
    "CTRL_IK_foot_L", "CTRL_IK_foot_R", "CTRL_POLE_knee_L", "CTRL_POLE_knee_R",
]
for _s in ("L", "R"):
    for _fn in ("f_index", "f_middle", "f_ring", "f_pinky", "thumb"):
        for _sg in ("01", "02", "03"):
            ANIM_CONTROLS.append(f"ORG-{_fn}_{_sg}_{_s}")


def keyframe_emote_controls(arm_obj, action_name, pose_fn, num_frames):
    """
    Keyframe all control/ORG bones over 1..(num_frames + 1) where frame (num_frames + 1)
    matches frame 1 identically for a C1 seamless loop, with root strictly locked at origin.
    """
    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = num_frames

    arm_obj.animation_data_create()
    act = bpy.data.actions.new(name=action_name + "_CTRL")
    arm_obj.animation_data.action = act

    # Keyframe every frame 1..num_frames+1 directly from the smooth C1 periodic choreography
    # so there is zero spline overshoot on foot plants and exact beat-grid alignment!
    root_pb = arm_obj.pose.bones["root"]
    root_pb.rotation_mode = 'XYZ'
    root_pb.location = Vector((0.0, 0.0, 0.0))
    root_pb.rotation_euler = Euler((0.0, 0.0, 0.0), 'XYZ')
    root_pb.scale = Vector((1.0, 1.0, 1.0))

    for f in range(1, num_frames + 2):
        u = (f - 1) / float(num_frames)
        pose_fn(arm_obj, u)
        # Lock root every frame (strictly in-place, zero root motion!)
        root_pb.location = Vector((0.0, 0.0, 0.0))
        root_pb.rotation_euler = Euler((0.0, 0.0, 0.0), 'XYZ')
        root_pb.keyframe_insert(data_path="location", frame=f)
        root_pb.keyframe_insert(data_path="rotation_euler", frame=f)

        for bn in ANIM_CONTROLS:
            pb = arm_obj.pose.bones.get(bn)
            if pb is None:
                continue
            if bn in ("ORG-hips", "CTRL_IK_foot_L", "CTRL_IK_foot_R", "CTRL_POLE_knee_L", "CTRL_POLE_knee_R"):
                pb.keyframe_insert(data_path="location", frame=f)
            if not bn.startswith("CTRL_POLE"):
                pb.keyframe_insert(data_path="rotation_euler", frame=f)

    scene.frame_set(1)
    bpy.context.view_layer.update()
    return act


def strip_scale_fcurves(action):
    """Ensure ZERO bone scale keyframes exist (UE4 game-ready requirement)."""
    # Support both Blender <=4.3 (action.fcurves) and Blender 5.x (action.layers / channelbags)
    removed = 0
    if hasattr(action, "layers") and len(action.layers) > 0:
        for layer in action.layers:
            for strip in layer.strips:
                if hasattr(strip, "channelbags"):
                    for bag in strip.channelbags:
                        to_del = [fc for fc in bag.fcurves if fc.data_path.endswith(".scale")]
                        for fc in to_del:
                            bag.fcurves.remove(fc)
                            removed += 1
    elif hasattr(action, "fcurves"):
        to_del = [fc for fc in action.fcurves if fc.data_path.endswith(".scale")]
        for fc in to_del:
            action.fcurves.remove(fc)
            removed += 1
    return removed


def bake_and_export_ue4_fbx(arm_obj, action_name, num_frames, fbx_path):
    """
    Create a clean duplicate of the Armature, bake ALL IK and DEF-* constraints into
    pure bone keyframes (visual_keying=True, clear_constraints=True), delete temporary
    CTRL_* bones so ONLY the exact 638 Hello Neighbor player_body_Skeleton bones remain,
    verify loop seam + zero root motion + zero scale curves, push to NLA, and export
    animation-only UE 4.20.2-compatible FBX!
    """
    scene = bpy.context.scene
    scene.frame_start = 1
    scene.frame_end = num_frames

    # Duplicate armature so the editable rig stays live in the .blend!
    bpy.ops.object.mode_set(mode='OBJECT')
    bpy.ops.object.select_all(action='DESELECT')
    arm_obj.select_set(True)
    bpy.context.view_layer.objects.active = arm_obj
    bpy.ops.object.duplicate()
    exp_arm = bpy.context.view_layer.objects.active
    # Rename original temporarily so export armature is named exactly "Armature" (UE4 root stripping convention!)
    orig_name = arm_obj.name
    arm_obj.name = "HN_ControlRig_Editable"
    exp_arm.name = "Armature"

    # Select all non-CTRL bones to bake
    bpy.ops.object.mode_set(mode='POSE')
    for pb in exp_arm.pose.bones:
        pb.select = not pb.name.startswith("CTRL_")

    bpy.ops.nla.bake(
        frame_start=1,
        frame_end=num_frames + 1,
        step=1,
        only_selected=True,
        visual_keying=True,
        clear_constraints=True,
        clear_parents=False,
        use_current_action=False,
        clean_curves=False,
        bake_types={'POSE'},
    )

    baked_act = exp_arm.animation_data.action
    baked_act.name = action_name

    # Delete temporary CTRL_* bones from export armature -> exact 638 bones remain!
    bpy.ops.object.mode_set(mode='EDIT')
    for eb in list(exp_arm.data.edit_bones):
        if eb.name.startswith("CTRL_"):
            exp_arm.data.edit_bones.remove(eb)
    bpy.ops.object.mode_set(mode='OBJECT')

    # Strip any bone scale keyframes
    removed_scales = strip_scale_fcurves(baked_act)

    # Verify exact 638 bones, zero root motion, and seamless loop seam (frame 1 vs frame num_frames+1)
    bone_count = len(exp_arm.data.bones)
    max_root_drift = 0.0
    for f in (1, num_frames // 2, num_frames, num_frames + 1):
        scene.frame_set(f)
        bpy.context.view_layer.update()
        rpb = exp_arm.pose.bones["root"]
        max_root_drift = max(max_root_drift, rpb.location.length)

    scene.frame_set(1)
    bpy.context.view_layer.update()
    p1 = {b: exp_arm.pose.bones[b].matrix.copy() for b in ("DEF-hips", "DEF-chest", "DEF-head", "DEF-foot_L", "DEF-foot_R", "DEF-hand_L", "DEF-hand_R")}
    scene.frame_set(num_frames + 1)
    bpy.context.view_layer.update()
    max_seam = 0.0
    for b, m1 in p1.items():
        m2 = exp_arm.pose.bones[b].matrix
        diff = (m2.to_translation() - m1.to_translation()).length
        max_seam = max(max_seam, diff)

    # Check floor clearance across animation
    min_foot_z = 999.0
    for f in range(1, num_frames + 1, 3):
        scene.frame_set(f)
        bpy.context.view_layer.update()
        for fn in ("DEF-foot_L", "DEF-foot_R"):
            z = (exp_arm.matrix_world @ exp_arm.pose.bones[fn].head).z
            min_foot_z = min(min_foot_z, z)

    print(f"[{action_name}] Baked verification: bones={bone_count} (expected 638), "
          f"removed_scale_fcurves={removed_scales}, max_root_drift={max_root_drift:.5f}cm, "
          f"loop_seam_delta={max_seam:.5f}cm, min_ankle_z={min_foot_z:.2f}cm (rest=7.90cm)")

    # Push baked action into NLA strip (game export best practice)
    if exp_arm.animation_data.nla_tracks:
        for tr in list(exp_arm.animation_data.nla_tracks):
            exp_arm.animation_data.nla_tracks.remove(tr)
    track = exp_arm.animation_data.nla_tracks.new()
    track.name = action_name
    strip = track.strips.new(action_name, 1, baked_act)
    strip.frame_end = num_frames

    # Export animation-only FBX for UE 4.20.2 (frames 1..num_frames = exact loop cycle!)
    os.makedirs(os.path.dirname(fbx_path), exist_ok=True)
    bpy.ops.object.select_all(action='DESELECT')
    exp_arm.select_set(True)
    bpy.context.view_layer.objects.active = exp_arm
    scene.frame_start = 1
    scene.frame_end = num_frames

    bpy.ops.export_scene.fbx(
        filepath=fbx_path,
        use_selection=True,
        object_types={'ARMATURE'},
        global_scale=1.0,
        apply_unit_scale=True,
        apply_scale_options='FBX_SCALE_NONE',
        axis_forward='-Y',
        axis_up='Z',
        use_mesh_modifiers=False,
        armature_nodetype='NULL',
        primary_bone_axis='Y',
        secondary_bone_axis='X',
        use_armature_deform_only=False,
        add_leaf_bones=False,
        bake_anim=True,
        bake_anim_use_all_bones=True,
        bake_anim_use_nla_strips=False,
        bake_anim_use_all_actions=False,
        bake_anim_force_startend_keying=True,
        bake_anim_step=1.0,
        bake_anim_simplify_factor=0.0,
    )
    print(f"[{action_name}] Exported UE 4.20.2 animation-only FBX -> {fbx_path} ({os.path.getsize(fbx_path)} bytes)")

    # Keep baked action on editable rig too? Remove exp_arm after export OR keep in hidden Export collection
    exp_col = bpy.data.collections.new("UE4_Baked_Export_Armature")
    scene.collection.children.link(exp_col)
    for col in list(exp_arm.users_collection):
        col.objects.unlink(exp_arm)
    exp_col.objects.link(exp_arm)
    exp_arm.hide_viewport = True
    exp_arm.hide_render = True
    arm_obj.name = orig_name
    return exp_arm, baked_act


def render_qa_frames(cam_front, cam_side, name, num_frames, out_dir):
    """Render key pose stills from Front and Side for visual quality verification."""
    os.makedirs(out_dir, exist_ok=True)
    scene = bpy.context.scene
    scene.render.resolution_x = 640
    scene.render.resolution_y = 480
    scene.render.resolution_percentage = 100
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 8
    scene.render.image_settings.file_format = 'PNG'

    sample_fracs = [0.0, 0.06, 0.18, 0.30, 0.44, 0.58, 0.72, 0.88]
    for idx, frac in enumerate(sample_fracs):
        f = max(1, min(num_frames, 1 + int(round(frac * num_frames))))
        scene.frame_set(f)
        bpy.context.view_layer.update()
        scene.camera = cam_front
        scene.render.filepath = os.path.join(out_dir, f"{name}_front_{idx:02d}_f{f:03d}.png")
        bpy.ops.render.render(write_still=True)
    for idx, frac in enumerate((0.06, 0.30, 0.58, 0.88)):
        f = max(1, min(num_frames, 1 + int(round(frac * num_frames))))
        scene.frame_set(f)
        bpy.context.view_layer.update()
        scene.camera = cam_side
        scene.render.filepath = os.path.join(out_dir, f"{name}_side_{idx:02d}_f{f:03d}.png")
        bpy.ops.render.render(write_still=True)


def render_preview_video(cam_obj, num_frames, out_mp4_no_audio):
    scene = bpy.context.scene
    scene.camera = cam_obj
    scene.frame_start = 1
    scene.frame_end = num_frames
    scene.render.resolution_x = 960
    scene.render.resolution_y = 540
    scene.render.resolution_percentage = 100
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 8
    if hasattr(scene.render.image_settings, "media_type"):
        scene.render.image_settings.media_type = 'VIDEO'
    scene.render.image_settings.file_format = 'FFMPEG'
    scene.render.ffmpeg.format = 'MPEG4'
    scene.render.ffmpeg.codec = 'H264'
    scene.render.ffmpeg.constant_rate_factor = 'MEDIUM'
    scene.render.ffmpeg.ffmpeg_preset = 'GOOD'
    scene.render.filepath = out_mp4_no_audio
    bpy.ops.render.render(animation=True)
    print(f"Rendered preview -> {out_mp4_no_audio}")


def build_emote(name, pose_fn, num_frames, blend_path, fbx_path, render_videos=False, qa_dir=None):
    bl_data = load_hn_skeleton_data()
    reset_scene_cm(fps=30)
    arm_obj = build_hn_armature(bl_data, name="Armature")
    add_ik_control_bones(arm_obj, bl_data)
    build_stylized_player_proxy(arm_obj, bl_data)
    cam_front, cam_side = build_studio_stage()

    keyframe_emote_controls(arm_obj, name, pose_fn, num_frames)
    bake_and_export_ue4_fbx(arm_obj, name, num_frames, fbx_path)

    # Save editable .blend project
    os.makedirs(os.path.dirname(blend_path), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=blend_path)
    print(f"[{name}] Saved editable .blend -> {blend_path}")

    if qa_dir:
        render_qa_frames(cam_front, cam_side, name, num_frames, qa_dir)

    if render_videos:
        os.makedirs(PREVIEW_DIR, exist_ok=True)
        render_preview_video(cam_front, num_frames, os.path.join(PREVIEW_DIR, f"{name}_front_silent.mp4"))
        render_preview_video(cam_side, num_frames, os.path.join(PREVIEW_DIR, f"{name}_side_silent.mp4"))

    return arm_obj, cam_front, cam_side


if __name__ == "__main__":
    import sys
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    mode = argv[0] if argv else "qa"
    qa_out = os.path.join(ROOT_DIR, "qa_frames") if mode in ("qa", "all") else None
    do_vid = mode in ("videos", "all")
    emotes = [
        (
            "AN_Player_Emote_BounceGroove",
            pose_bounce_groove,
            337,
            os.path.join(ROOT_DIR, "HN_Emote_BounceGroove.blend"),
            os.path.join(FBX_DIR, "AN_Player_Emote_BounceGroove.fbx"),
        ),
        (
            "AN_Player_Emote_ClubStep",
            pose_club_step,
            231,
            os.path.join(ROOT_DIR, "HN_Emote_ClubStep.blend"),
            os.path.join(FBX_DIR, "AN_Player_Emote_ClubStep.fbx"),
        ),
    ]
    for ename, fn, nframes, bpath, fpath in emotes:
        build_emote(ename, fn, nframes, bpath, fpath, render_videos=do_vid, qa_dir=qa_out)
    print("ALL EMOTES COMPLETE.")
