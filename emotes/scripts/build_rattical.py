"""Fit the supplied Rattical FBXs to the HN skeleton and Cerberus tail socket.

Run Blender in background with --python build_rattical.py. Place the two
source FBXs and four base-color textures in work/skins/rattical first.
"""
from collections import defaultdict
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_hn_emotes as hn
from build_cerberus_tail import (
    BONES_JSON, DEST_DIR, FBX_EXPORT_KWARGS, ROOT, _atlas_uvs_for_poly,
    _build_trans, _map_point, _topo_bones,
)

SOURCE = ROOT / "work/skins/rattical"
ATLAS_LAYOUT = ["T_RadRat_Body_D.png", "T_RadRat_Head_D.png",
                "T_RadRat_FaceAcc_D.png", "T_Eye_D.png"]
TILES = {"Body": 0, "Head": 1, "FaceAcc": 2, "Eyes": 3}
SCALE_TO_CM = 43.0


def load(name):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(SOURCE / name), use_anim=False)
    bpy.context.view_layer.update()
    armature = next(o for o in bpy.context.scene.objects if o.type == "ARMATURE")
    return armature, [o for o in bpy.context.scene.objects if o.type == "MESH"]


def simplify(mesh, ratio):
    if ratio >= 1:
        return
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    decimate = mesh.modifiers.new("Triangle budget", "DECIMATE")
    decimate.ratio = ratio
    bpy.ops.object.modifier_apply(modifier=decimate.name)


def influences(vertex, names, resolve):
    result = defaultdict(float)
    for group in vertex.groups:
        if group.weight > 0:
            result[resolve(names[group.group])] += group.weight
    return result


def extract_geometry(meshes, transform):
    vertices, weights, faces, uvs = [], [], [], []
    for mesh in meshes:
        tile = TILES[mesh.data.materials[0].name.rsplit("_", 1)[1].split(".")[0]]
        first = len(vertices)
        names = [g.name for g in mesh.vertex_groups]
        for vertex in mesh.data.vertices:
            point, weight = transform(mesh.matrix_world @ vertex.co, vertex, names)
            vertices.append(point)
            weights.append(sorted(weight.items(), key=lambda pair: -pair[1])[:4])
        for poly in mesh.data.polygons:
            faces.append(tuple(first + i for i in poly.vertices))
            uvs.extend(_atlas_uvs_for_poly(mesh.data, poly, tile))
    return vertices, weights, faces, uvs


def body_data(skeleton):
    arm, meshes = load("M_MED_RadRat.fbx")
    target = {bone["name"][4:]: Vector(bone["head"])
              for bone in skeleton if bone["name"].startswith("ORG-")}
    transforms = _build_trans(arm, target, SCALE_TO_CM)

    def resolve(name):
        bone = arm.data.bones.get(name)
        while bone and bone.name not in transforms:
            bone = bone.parent
        return bone.name if bone else "pelvis"

    def map_vertex(point, vertex, names):
        src = influences(vertex, names, resolve) or {"pelvis": 1}
        mapped, groups = Vector(), defaultdict(float)
        for joint, weight in src.items():
            transform = transforms[joint]
            mapped += _map_point(point * SCALE_TO_CM, transform) * weight
            groups["DEF-" + transform[0]] += weight
        return mapped / sum(src.values()), groups

    for mesh in meshes:
        label = mesh.data.materials[0].name.rsplit("_", 1)[1]
        simplify(mesh, {"Body": 0.53, "Head": 0.75, "FaceAcc": 0.58, "Eyes": 1}[label])
    socket = (arm.matrix_world @ arm.data.bones["Tail"].head_local) * SCALE_TO_CM
    return extract_geometry(meshes, map_vertex), _map_point(socket, transforms["pelvis"])


def material(make_atlas=False):
    path = DEST_DIR / "T_Rattical.png"
    if make_atlas:
        pixels = np.ones((2048, 2048, 4), dtype="f")
        for tile, name in enumerate(ATLAS_LAYOUT):
            image = bpy.data.images.load(str(SOURCE / name))
            image.scale(1024, 1024)
            buf = np.empty(1024 * 1024 * 4, dtype="f")
            image.pixels.foreach_get(buf)
            x, y = tile % 2 * 1024, tile // 2 * 1024
            pixels[y:y+1024, x:x+1024, :3] = buf.reshape((1024, 1024, 4))[:, :, :3]
        atlas = bpy.data.images.new("T_Rattical", 2048, 2048, alpha=False)
        atlas.pixels.foreach_set(pixels.ravel())
        atlas.filepath_raw = str(path)
        atlas.file_format = "PNG"
        atlas.save()
    else:
        atlas = bpy.data.images.load(str(path), check_existing=True)
    mat = bpy.data.materials.new("M_Rattical")
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    texture = nodes.new("ShaderNodeTexImage")
    texture.image = atlas
    mat.node_tree.links.new(texture.outputs["Color"], nodes["Principled BSDF"].inputs["Base Color"])
    return mat


def export(name, data, rig, mat):
    vertices, weights, faces, uvs = data
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    mesh.uv_layers.new(name="UVMap").data.foreach_set("uv", np.asarray(uvs, dtype="f").ravel())
    mesh.materials.append(mat)
    for poly in mesh.polygons:
        poly.use_smooth = True
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    obj.parent = rig
    obj.modifiers.new("Skin", "ARMATURE").object = rig
    groups = {}
    for i, row in enumerate(weights):
        total = sum(weight for _, weight in row)
        for joint, weight in row:
            assert rig.data.bones.get(joint), joint
            if joint not in groups:
                groups[joint] = obj.vertex_groups.new(name=joint)
            groups[joint].add([i], weight / total, "REPLACE")
    bpy.ops.object.select_all(action="DESELECT")
    rig.select_set(True)
    obj.select_set(True)
    bpy.context.view_layer.objects.active = rig
    bpy.ops.export_scene.fbx(filepath=str(DEST_DIR / (name + ".fbx")), **FBX_EXPORT_KWARGS)
    mesh.calc_loop_triangles()
    print(f"RATTICAL {name} vertices={len(vertices)} triangles={len(mesh.loop_triangles)} "
          f"bones={len(rig.data.bones)}", flush=True)


def tail_data(socket, hips):
    arm, meshes = load("M_MED_RadRat_Tail.fbx")
    simplify(meshes[0], 0.32)
    skeleton = _topo_bones(arm)
    root = skeleton[0][0]
    assert skeleton[0][1] is None
    source_anchor = skeleton[0][2].translation * (SCALE_TO_CM / 100)
    placement = hips.inverted() @ Matrix.Translation(socket - source_anchor)

    def map_vertex(point, vertex, names):
        weights = influences(vertex, names, lambda name: name) or {root: 1}
        return placement @ (point * SCALE_TO_CM), weights

    geometry = extract_geometry(meshes, map_vertex)
    for _, _, matrix, _ in skeleton:
        matrix.translation *= SCALE_TO_CM / 100
    return geometry, [(name, parent, placement @ matrix, length * SCALE_TO_CM / 100)
                      for name, parent, matrix, length in skeleton]


def tail_rig(skeleton):
    arm = bpy.data.objects.new("Armature", bpy.data.armatures.new("RatticalTailRig"))
    bpy.context.scene.collection.objects.link(arm)
    bpy.context.view_layer.objects.active = arm
    arm.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bones = arm.data.edit_bones
    for name, parent, matrix, length in skeleton:
        bone = bones.new(name)
        bone.head = matrix.translation
        bone.tail = bone.head + matrix.col[1].to_3d().normalized() * length
        bone.align_roll(matrix.col[2].to_3d().normalized())
        if parent:
            bone.parent = bones[parent]
    bpy.ops.object.mode_set(mode="OBJECT")
    return arm


if __name__ == "__main__":
    DEST_DIR.mkdir(parents=True, exist_ok=True)
    skeleton = hn.load_hn_skeleton_data(str(BONES_JSON))
    body, socket = body_data(skeleton)
    hn.reset_scene_cm(fps=30)
    rig = hn.build_hn_armature(skeleton)
    hips = rig.data.bones["DEF-hips"].matrix_local.copy()
    export("KPRattical", body, rig, material(make_atlas=True))
    tail, bones = tail_data(socket, hips)
    hn.reset_scene_cm(fps=30)
    export("KPRatticalTail", tail, tail_rig(bones), material())
