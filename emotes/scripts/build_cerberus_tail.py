"""Build Cerberus body-only FBX and separate physics-ready 16-bone Tail FBX.

Run via Blender 5.3:
  "C:\\Program Files\\Blender Foundation\\Blender 5.3\\blender.exe" --background --python emotes/scripts/build_cerberus_tail.py

Outputs into work/skinassets/:
  1. KPCerberus.fbx      - Body/head only (23,626 verts) on stock 638-bone player_body_Skeleton
                           using the exact T_Cerberus.png 2048x2048 UV atlas layout.
  2. KPCerberusTail.fbx  - Dedicated 646-vert tail mesh + original 16-bone tail armature
                           (C_Root_Main_Root_Jnt -> C_Tail_A_Base_Jnt -> C_Tail_A_1_Jnt..8
                           -> def_snake_head_upper/lower), preserving all smooth vertex weights,
                           using the Body UV quadrant of T_Cerberus.png (M_Cerberus), and
                           transformed into DEF-hips bone-local space so attaching at DEF-hips
                           with SnapToTarget (2, 2, 0) lands flush on Cerberus's lower back.
"""

from pathlib import Path
import collections
import math
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "emotes" / "scripts"))
import build_hn_emotes as hn

SRC_DIR = ROOT / "work" / "skins" / "cerberus"
DEST_DIR = ROOT / "work" / "skinassets"
BONES_JSON = ROOT / "emotes" / "source_rig" / "player_body_bones.json"
PELVIS_ANCHOR = Vector((0.0, 1.14, 89.65))
HEAD_TARGET_Z = 153.91

FBX_EXPORT_KWARGS = dict(
    use_selection=True,
    object_types={"ARMATURE", "MESH"},
    apply_unit_scale=True,
    axis_forward="-Y",
    axis_up="Z",
    use_mesh_modifiers=False,
    add_leaf_bones=False,
    bake_anim=False,
    path_mode="ABSOLUTE",
    mesh_smooth_type="FACE",
)


def _tile_for_material(mat_name: str, tiles: list[Path]) -> int:
    label = mat_name.split(".")[0]
    part = "Body" if "Body" in label else "FaceAcc" if "FaceAcc" in label else "Head"
    path = next(SRC_DIR.glob(f"*_{part}_D.png"))
    if path not in tiles:
        tiles.append(path)
    return tiles.index(path)


def _atlas_uvs_for_poly(mesh, poly, tile: int) -> list[tuple[float, float]]:
    uv_layer = mesh.uv_layers.active.data
    uv = [uv_layer[i].uv.copy() for i in poly.loop_indices]
    sx, sy = [math.floor(sum(c) / len(c)) for c in zip(*uv)]
    out = []
    for x, y in uv:
        u = (tile % 2 + min(0.9999, max(0.0001, x - sx))) / 2.0
        v = (tile // 2 + min(0.9999, max(0.0001, y - sy))) / 2.0
        out.append((u, v))
    return out


def _ensure_cerberus_material(tiles: list[Path]):
    tex_path = DEST_DIR / "T_Cerberus.png"
    if tex_path.exists():
        image = bpy.data.images.load(str(tex_path), check_existing=True)
    else:
        pixels = np.ones((2048, 2048, 4), dtype="f")
        for i, path in enumerate(tiles):
            img = bpy.data.images.load(str(path))
            img.scale(1024, 1024)
            buf = np.empty(1024 * 1024 * 4, dtype="f")
            img.pixels.foreach_get(buf)
            x = (i % 2) * 1024
            y = (i // 2) * 1024
            pixels[y : y + 1024, x : x + 1024, :3] = buf.reshape(1024, 1024, 4)[:, :, :3]
        image = bpy.data.images.new("T_Cerberus", 2048, 2048, alpha=False)
        image.pixels.foreach_set(pixels.ravel())
        image.filepath_raw = str(tex_path)
        image.file_format = "PNG"
        image.save()

    mat = bpy.data.materials.new("M_Cerberus")
    mat.use_nodes = True
    tree = mat.node_tree
    tex = tree.nodes.new("ShaderNodeTexImage")
    tex.image = image
    bsdf = tree.nodes.get("Principled BSDF")
    if bsdf:
        tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
        em_path = DEST_DIR / "T_Cerberus_E.png"
        if em_path.exists():
            etex = tree.nodes.new("ShaderNodeTexImage")
            etex.image = bpy.data.images.load(str(em_path), check_existing=True)
            tree.links.new(etex.outputs["Color"], bsdf.inputs["Emission Color"])
            if "Emission Strength" in bsdf.inputs:
                bsdf.inputs["Emission Strength"].default_value = 1.0
    return mat


def _build_trans(body_arm, target: dict[str, Vector], source_to_cm=100.0):
    src = {b.name: (body_arm.matrix_world @ b.head_local) * source_to_cm for b in body_arm.data.bones}
    trans = {}

    def bind(j, b, start, end, ts, te):
        x, y = src[start], src[end]
        u, v = target[ts], target[te]
        axis = y - x
        rot = axis.rotation_difference(v - u)
        trans[j] = (b, x, u, rot, axis.normalized(), (v - u).length / axis.length - 1.0)

    for side in "lr":
        l = "_" + side
        L = l.upper()
        for j, k, b, e in [
            ("upperarm", "lowerarm", "upper_arm", "forearm"),
            ("lowerarm", "hand", "forearm", "hand"),
            ("thigh", "calf", "thigh", "shin"),
            ("calf", "foot", "shin", "foot"),
        ]:
            bind(j + l, b + "_01" + L, j + l, k + l, b + L, e + L)
        for j, b in [("hand", "hand"), ("foot", "foot"), ("ball", "foot")]:
            trans[j + l] = (b + L, src[b + l], target[b + L], Matrix.Identity(3), Vector(), 0.0)
        trans["clavicle" + l] = (
            "shoulder" + L,
            src["upperarm" + l],
            target["upper_arm" + L],
            Matrix.Identity(3),
            Vector(),
            0.0,
        )

    pelvis_stretch = (HEAD_TARGET_Z - PELVIS_ANCHOR.z) / (src["head"].z - src["pelvis"].z) - 1.0
    for j, b in [
        ("pelvis", "hips"),
        ("spine_01", "hips"),
        ("spine_02", "spine"),
        ("spine_03", "spine"),
        ("spine_04", "chest"),
        ("spine_05", "chest"),
        ("neck_01", "neck"),
        ("neck_02", "neck"),
        ("head", "head"),
    ]:
        if b in ("neck", "head"):
            trans[j] = (b, src["head"], target["head"], Matrix.Identity(3), Vector(), 0.0)
        else:
            trans[j] = (
                b,
                src["pelvis"],
                PELVIS_ANCHOR.copy(),
                Matrix.Identity(3),
                Vector((0.0, 0.0, 1.0)),
                pelvis_stretch,
            )
    return trans


def _map_point(p: Vector, params) -> Vector:
    _, x, u, rot, axis, stretch = params
    q = p - x
    return u + rot @ (q + axis * (q.dot(axis) * stretch))


def _topo_bones(arm_obj):
    """Extract (name, parent_name, world_matrix_cm, length_cm) in parent-first order."""
    ordered = []
    seen = set()

    def visit(bone):
        if bone.name in seen:
            return
        if bone.parent is not None:
            visit(bone.parent)
        seen.add(bone.name)
        m_world = arm_obj.matrix_world @ bone.matrix_local
        rot3 = m_world.to_3x3().normalized()
        m_cm = rot3.to_4x4()
        m_cm.translation = m_world.translation * 100.0
        # Compute world-space length in cm from head_local -> tail_local
        h_cm = (arm_obj.matrix_world @ bone.head_local) * 100.0
        t_cm = (arm_obj.matrix_world @ bone.tail_local) * 100.0
        length_cm = max((t_cm - h_cm).length, 1.0)
        ordered.append((bone.name, bone.parent.name if bone.parent else None, m_cm, length_cm))

    for b in arm_obj.data.bones:
        visit(b)
    return ordered


def extract_cerberus_data(skel_data):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    fbx_path = SRC_DIR / "Cerberus.fbx"
    bpy.ops.import_scene.fbx(filepath=str(fbx_path), use_anim=False)
    bpy.context.view_layer.update()

    meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
    arms = [o for o in bpy.context.scene.objects if o.type == "ARMATURE"]

    body_arm = next(a for a in arms if "Tail" not in a.name)
    tail_arm = next(a for a in arms if "Tail" in a.name)
    tail_mesh = next(m for m in meshes if "Tail" in m.name)

    target = {b["name"][4:]: b["head"] for b in skel_data if b["name"].startswith("ORG-")}
    trans = _build_trans(body_arm, target)

    def resolve(bone_name: str) -> str:
        bone = body_arm.data.bones.get(bone_name)
        while bone:
            if bone.name in trans:
                return bone.name
            bone = bone.parent
        return "pelvis"

    # 1. Extract body/head ONLY (skip Tail, Pistol, Icosphere)
    body_verts = []
    body_weights = []
    body_faces = []
    body_uvs = []
    tiles: list[Path] = []

    for m in meshes:
        if "Pistol" in m.name or m.name == "Icosphere" or "Tail" in m.name:
            continue
        mapping = [resolve(g.name) for g in m.vertex_groups]
        start = len(body_verts)
        for v in m.data.vertices:
            p = (m.matrix_world @ v.co) * 100.0
            parts = collections.defaultdict(float)
            for g in v.groups:
                parts[mapping[g.group]] += g.weight
            if not parts:
                parts = {"pelvis": 1.0}
            skin = collections.defaultdict(float)
            point = Vector()
            for j, w in parts.items():
                b_name = trans[j][0]
                point += _map_point(p, trans[j]) * w
                skin["DEF-" + b_name] += w
            total = sum(skin.values())
            body_verts.append(point / max(total, 1e-6))
            body_weights.append(sorted(skin.items(), key=lambda item: -item[1])[:4])

        tex = [_tile_for_material(mat.name, tiles) for mat in m.data.materials]
        mesh_data = m.data
        for poly in mesh_data.polygons:
            label = mesh_data.materials[poly.material_index].name
            if "Outline" in label or "Glass" in label:
                continue
            body_faces.append(tuple(start + i for i in poly.vertices))
            body_uvs.extend(_atlas_uvs_for_poly(mesh_data, poly, tex[poly.material_index]))

    # 2. Extract dedicated Tail mesh + 16-bone Tail armature with all original smooth weights
    tail_bones = _topo_bones(tail_arm)
    root_bone_name = tail_bones[0][0]
    assert root_bone_name == "C_Root_Main_Root_Jnt", f"Unexpected tail root: {root_bone_name}"
    tail_root_src_cm = tail_bones[0][2].translation.copy()
    tail_root_hn_cm = _map_point(tail_root_src_cm, trans["pelvis"])
    delta_hn = tail_root_hn_cm - tail_root_src_cm

    vg_names = [g.name for g in tail_mesh.vertex_groups]
    tail_bone_set = {b[0] for b in tail_bones}
    tail_verts_src_cm = [(tail_mesh.matrix_world @ v.co) * 100.0 for v in tail_mesh.data.vertices]
    tail_weights = []
    for v in tail_mesh.data.vertices:
        row = []
        for g in v.groups:
            if g.weight > 0.0:
                bname = vg_names[g.group]
                assert bname in tail_bone_set, f"Tail vertex group missing from tail armature: {bname}"
                row.append((bname, float(g.weight)))
        row.sort(key=lambda item: -item[1])
        row = row[:4]
        if not row:
            row = [(root_bone_name, 1.0)]
        total = sum(w for _, w in row)
        tail_weights.append([(bname, w / total) for bname, w in row])

    tail_tex = [_tile_for_material(mat.name, tiles) for mat in tail_mesh.data.materials]
    tail_faces = []
    tail_uvs = []
    for poly in tail_mesh.data.polygons:
        label = tail_mesh.data.materials[poly.material_index].name
        if "Outline" in label or "Glass" in label:
            continue
        tail_faces.append(tuple(poly.vertices))
        tail_uvs.extend(_atlas_uvs_for_poly(tail_mesh.data, poly, tail_tex[poly.material_index]))

    return {
        "tiles": tiles,
        "body": {
            "verts": body_verts,
            "weights": body_weights,
            "faces": body_faces,
            "uvs": body_uvs,
        },
        "tail": {
            "bones": tail_bones,
            "verts_src_cm": tail_verts_src_cm,
            "weights": tail_weights,
            "faces": tail_faces,
            "uvs": tail_uvs,
            "tail_root_src_cm": tail_root_src_cm,
            "tail_root_hn_cm": tail_root_hn_cm,
            "delta_hn": delta_hn,
        },
    }


def export_cerberus_body(skel_data, extracted) -> Matrix:
    hn.reset_scene_cm(fps=30)
    rig = hn.build_hn_armature(skel_data)
    m_hips_bl = rig.data.bones["DEF-hips"].matrix_local.copy()

    body = extracted["body"]
    geo = bpy.data.meshes.new("KPCerberus")
    geo.from_pydata(body["verts"], [], body["faces"])
    geo.update()
    uv = geo.uv_layers.new(name="UVMap")
    uv.data.foreach_set("uv", np.asarray(body["uvs"], dtype="f").ravel())
    for p in geo.polygons:
        p.use_smooth = True

    obj = bpy.data.objects.new("KPCerberus", geo)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = rig
    obj.modifiers.new("Skin", "ARMATURE").object = rig

    groups = {}
    for i, row in enumerate(body["weights"]):
        total = sum(w for _, w in row)
        for bname, w in row:
            assert rig.data.bones.get(bname), f"Missing body bone {bname}"
            if bname not in groups:
                groups[bname] = obj.vertex_groups.new(name=bname)
            groups[bname].add([i], w / total, "REPLACE")

    mat = _ensure_cerberus_material(extracted["tiles"])
    geo.materials.append(mat)

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    rig.select_set(True)
    bpy.context.view_layer.update()

    out_path = DEST_DIR / "KPCerberus.fbx"
    bpy.ops.export_scene.fbx(filepath=str(out_path), **FBX_EXPORT_KWARGS)
    bounds = [(round(min(c), 2), round(max(c), 2)) for c in zip(*body["verts"])]
    print(
        f"EXPORTED KPCerberus.fbx: verts={len(body['verts'])} faces={len(body['faces'])} "
        f"bones={len(rig.data.bones)} vgroups={len(groups)} bounds_cm={bounds}",
        flush=True,
    )
    return m_hips_bl


def export_cerberus_tail(extracted, m_hips_bl: Matrix):
    hn.reset_scene_cm(fps=30)
    tail = extracted["tail"]

    # Rigid transform: Cerberus FBX cm -> HN component space (lower back) -> DEF-hips bone-local space
    t_to_hips = m_hips_bl.inverted() @ Matrix.Translation(tail["delta_hn"])

    # Name armature 'Armature' so UE4 FBX import strips the Blender container node
    # and keeps C_Root_Main_Root_Jnt as bone index 0.
    arm_data = bpy.data.armatures.new("Armature_Data")
    arm_obj = bpy.data.objects.new("Armature", arm_data)
    bpy.context.scene.collection.objects.link(arm_obj)
    bpy.context.view_layer.objects.active = arm_obj
    arm_obj.select_set(True)
    arm_data.display_type = "STICK"

    bpy.ops.object.mode_set(mode="EDIT")
    ebones = arm_data.edit_bones
    created = {}
    for bname, pname, orig_mat_cm, length_cm in tail["bones"]:
        m = t_to_hips @ orig_mat_cm
        eb = ebones.new(bname)
        eb.head = m.translation
        y_axis = m.col[1].to_3d().normalized()
        z_axis = m.col[2].to_3d().normalized()
        eb.tail = eb.head + y_axis * length_cm
        eb.align_roll(z_axis)
        eb.use_deform = True
        created[bname] = eb

    for bname, pname, _, _ in tail["bones"]:
        if pname is not None:
            created[bname].parent = created[pname]
            created[bname].use_connect = False

    bpy.ops.object.mode_set(mode="OBJECT")

    tail_verts_local = [t_to_hips @ p for p in tail["verts_src_cm"]]
    geo = bpy.data.meshes.new("KPCerberusTail")
    geo.from_pydata(tail_verts_local, [], tail["faces"])
    geo.update()
    uv = geo.uv_layers.new(name="UVMap")
    uv.data.foreach_set("uv", np.asarray(tail["uvs"], dtype="f").ravel())
    for p in geo.polygons:
        p.use_smooth = True

    obj = bpy.data.objects.new("KPCerberusTail", geo)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = arm_obj
    obj.modifiers.new("Skin", "ARMATURE").object = arm_obj

    groups = {}
    for i, row in enumerate(tail["weights"]):
        for bname, w in row:
            assert arm_obj.data.bones.get(bname), f"Missing tail bone {bname}"
            if bname not in groups:
                groups[bname] = obj.vertex_groups.new(name=bname)
            groups[bname].add([i], w, "REPLACE")

    mat = _ensure_cerberus_material(extracted["tiles"])
    geo.materials.append(mat)

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    arm_obj.select_set(True)
    bpy.context.view_layer.update()

    out_path = DEST_DIR / "KPCerberusTail.fbx"
    bpy.ops.export_scene.fbx(filepath=str(out_path), **FBX_EXPORT_KWARGS)
    bounds_local = [(round(min(c), 2), round(max(c), 2)) for c in zip(*tail_verts_local)]
    print(
        f"EXPORTED KPCerberusTail.fbx: verts={len(tail_verts_local)} faces={len(tail['faces'])} "
        f"bones={len(arm_obj.data.bones)} vgroups={len(groups)} bounds_hips_local_cm={bounds_local}",
        flush=True,
    )


def verify_exports(expected_root_hn_cm: Vector):
    # 1. Verify KPCerberus.fbx
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(DEST_DIR / "KPCerberus.fbx"), use_anim=False)
    bpy.context.view_layer.update()
    body_arm = next(o for o in bpy.context.scene.objects if o.type == "ARMATURE")
    body_mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    body_pts = [(body_mesh.matrix_world @ v.co) * 100.0 for v in body_mesh.data.vertices]
    body_bounds = [(round(min(c), 2), round(max(c), 2)) for c in zip(*body_pts)]
    hips_bone = body_arm.data.bones["DEF-hips"]
    m_hips_reimp = body_arm.matrix_world @ hips_bone.matrix_local
    m_hips_reimp_cm = m_hips_reimp.to_3x3().normalized().to_4x4()
    m_hips_reimp_cm.translation = m_hips_reimp.translation * 100.0

    body_vert_count = len(body_mesh.data.vertices)
    body_poly_count = len(body_mesh.data.polygons)
    body_bone_count = len(body_arm.data.bones)
    assert body_vert_count == 23626, f"Expected 23626 body verts, got {body_vert_count}"
    assert body_bone_count == 638, f"Expected 638 body bones, got {body_bone_count}"
    assert body_bounds[1][1] < 30.0, f"Rigid tail still present in KPCerberus! Y max={body_bounds[1][1]}"

    # 2. Verify KPCerberusTail.fbx
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(DEST_DIR / "KPCerberusTail.fbx"), use_anim=False)
    bpy.context.view_layer.update()
    tail_arm = next(o for o in bpy.context.scene.objects if o.type == "ARMATURE")
    tail_mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH")
    tail_pts_local = [(tail_mesh.matrix_world @ v.co) * 100.0 for v in tail_mesh.data.vertices]
    tail_bounds_local = [(round(min(c), 2), round(max(c), 2)) for c in zip(*tail_pts_local)]

    assert len(tail_mesh.data.vertices) == 646, f"Expected 646 tail verts, got {len(tail_mesh.data.vertices)}"
    assert len(tail_mesh.data.polygons) == 1092, f"Expected 1092 tail polys, got {len(tail_mesh.data.polygons)}"
    assert len(tail_arm.data.bones) == 16, f"Expected 16 tail bones, got {len(tail_arm.data.bones)}"
    root_bones = [b.name for b in tail_arm.data.bones if b.parent is None]
    assert root_bones == ["C_Root_Main_Root_Jnt"], f"Unexpected tail root bones: {root_bones}"

    # Verify all weights preserved and normalized
    zero_w = 0
    min_sum, max_sum = 999.0, 0.0
    vg_counts = collections.Counter()
    for v in tail_mesh.data.vertices:
        s = sum(g.weight for g in v.groups)
        if s <= 0.0:
            zero_w += 1
        else:
            min_sum = min(min_sum, s)
            max_sum = max(max_sum, s)
        for g in v.groups:
            if g.weight > 0.0:
                vg_counts[tail_mesh.vertex_groups[g.group].name] += 1
    assert zero_w == 0, f"Found {zero_w} unweighted tail vertices"
    assert 0.99 <= min_sum and max_sum <= 1.01, f"Unnormalized weights: [{min_sum}, {max_sum}]"
    assert len(vg_counts) == 12, f"Expected 12 weighted tail bone groups, got {len(vg_counts)}"

    # Verify UVs stay inside Body quadrant [0, 0.5] x [0, 0.5]
    uv_data = tail_mesh.data.uv_layers.active.data
    us = [l.uv.x for l in uv_data]
    vs = [l.uv.y for l in uv_data]
    assert 0.0 <= min(us) and max(us) <= 0.5, f"Tail U outside Body quadrant: [{min(us)}, {max(us)}]"
    assert 0.0 <= min(vs) and max(vs) <= 0.5, f"Tail V outside Body quadrant: [{min(vs)}, {max(vs)}]"

    # Verify reconstructed world-space attachment at DEF-hips
    root_head_local = (tail_arm.matrix_world @ tail_arm.data.bones["C_Root_Main_Root_Jnt"].head_local) * 100.0
    root_head_attached = m_hips_reimp_cm @ root_head_local
    err_cm = (root_head_attached - expected_root_hn_cm).length
    assert err_cm < 0.05, f"Tail attachment mismatch: {err_cm:.4f} cm"

    attached_pts = [m_hips_reimp_cm @ p for p in tail_pts_local]
    attached_bounds = [(round(min(c), 2), round(max(c), 2)) for c in zip(*attached_pts)]

    print("VERIFY_OK:", flush=True)
    print(f"  KPCerberus.fbx     : verts={body_vert_count} polys={body_poly_count} bones={body_bone_count} bounds_cm={body_bounds}", flush=True)
    print(f"  KPCerberusTail.fbx : verts={len(tail_mesh.data.vertices)} polys={len(tail_mesh.data.polygons)} bones={len(tail_arm.data.bones)} root={root_bones[0]}", flush=True)
    print(f"  Tail weights       : groups={len(vg_counts)} zero_verts={zero_w} sum=[{min_sum:.4f}, {max_sum:.4f}]", flush=True)
    print(f"  Tail UVs (Body Q0) : u=[{min(us):.4f}, {max(us):.4f}] v=[{min(vs):.4f}, {max(vs):.4f}]", flush=True)
    print(f"  Tail DEF-hips local: bounds_cm={tail_bounds_local}", flush=True)
    print(f"  Tail attached world: root_err={err_cm:.4f}cm root_pos={tuple(round(x,2) for x in root_head_attached)} bounds_cm={attached_bounds}", flush=True)


def main():
    DEST_DIR.mkdir(parents=True, exist_ok=True)
    skel_data = hn.load_hn_skeleton_data(str(BONES_JSON))
    extracted = extract_cerberus_data(skel_data)
    m_hips_bl = export_cerberus_body(skel_data, extracted)
    export_cerberus_tail(extracted, m_hips_bl)
    verify_exports(extracted["tail"]["tail_root_hn_cm"])


if __name__ == "__main__":
    main()
