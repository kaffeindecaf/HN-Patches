"""Build a game-ready stylized Fortnite-style Pump Shotgun in Blender 5.3.

Outputs (same directory):
  - pump_shotgun.blend
  - pump_shotgun.fbx
  - pump_shotgun_preview.png
"""
import math
from pathlib import Path

import bmesh
import bpy
from mathutils import Matrix, Vector

OUT_DIR = Path(__file__).resolve().parent


def clear_scene():
    bpy.ops.wm.read_factory_settings(use_empty=True)


def make_mat(name, base_color, metallic=0.0, roughness=0.45):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*base_color, 1.0)
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = roughness
    return mat


def add_bevel(obj, width=0.003, segments=2):
    mod = obj.modifiers.new(name="Bevel", type="BEVEL")
    mod.width = width
    mod.segments = segments
    mod.limit_method = "ANGLE"
    mod.angle_limit = math.radians(32)


def add_box(name, size, loc, mat, rot=(0.0, 0.0, 0.0), bevel=0.003):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc, rotation=rot)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = size
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.data.materials.append(mat)
    if bevel:
        add_bevel(obj, bevel)
    return obj


def add_cyl(name, radius, depth, loc, mat, rot=(0.0, math.pi / 2, 0.0), verts=24):
    bpy.ops.mesh.primitive_cylinder_add(vertices=verts, radius=radius, depth=depth, location=loc, rotation=rot)
    obj = bpy.context.active_object
    obj.name = name
    for p in obj.data.polygons:
        p.use_smooth = True
    obj.data.materials.append(mat)
    return obj


def build_stock(mat_wood, mat_rubber):
    # Tapered walnut buttstock cleanly joined into the receiver & pistol grip
    bm = bmesh.new()
    sections = [
        (-0.100, 0.017, 0.022, -0.018),
        (-0.155, 0.017, 0.016, -0.032),
        (-0.240, 0.018, 0.008, -0.058),
        (-0.340, 0.020, 0.002, -0.094),
        (-0.420, 0.021, -0.004, -0.126),
    ]
    rings = []
    for x, hw, z_top, z_bot in sections:
        ring = [
            bm.verts.new((x, -hw, z_bot)),
            bm.verts.new((x, hw, z_bot)),
            bm.verts.new((x, hw, z_top)),
            bm.verts.new((x, -hw, z_top)),
        ]
        rings.append(ring)
    for i in range(len(rings) - 1):
        a, b = rings[i], rings[i + 1]
        for j in range(4):
            jn = (j + 1) % 4
            bm.faces.new((a[j], a[jn], b[jn], b[j]))
    bm.faces.new(list(reversed(rings[0])))
    bm.faces.new(rings[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new("ButtstockMesh")
    bm.to_mesh(mesh)
    bm.free()
    stock = bpy.data.objects.new("PumpShotgun_Stock", mesh)
    bpy.context.collection.objects.link(stock)
    stock.data.materials.append(mat_wood)
    add_bevel(stock, width=0.005, segments=3)
    # Rubber recoil buttpad
    add_box("PumpShotgun_Buttpad", (0.018, 0.044, 0.128), (-0.429, 0.0, -0.066), mat_rubber, bevel=0.004)
    return stock


def build_pump_shotgun():
    clear_scene()
    col = bpy.data.collections.new("PumpShotgun")
    bpy.context.scene.collection.children.link(col)

    mat_gunmetal = make_mat("Gunmetal", (0.055, 0.065, 0.085), metallic=0.90, roughness=0.32)
    mat_steel = make_mat("SteelAccent", (0.30, 0.33, 0.38), metallic=0.94, roughness=0.24)
    mat_wood = make_mat("WalnutWood", (0.14, 0.055, 0.022), metallic=0.0, roughness=0.44)
    mat_rubber = make_mat("RubberGrip", (0.03, 0.03, 0.035), metallic=0.0, roughness=0.86)
    mat_shell_red = make_mat("ShellRed", (0.68, 0.05, 0.045), metallic=0.05, roughness=0.35)
    mat_brass = make_mat("Brass", (0.88, 0.66, 0.20), metallic=0.96, roughness=0.22)

    # 1. Receiver (+X forward)
    add_box("PumpShotgun_Receiver", (0.21, 0.040, 0.068), (-0.01, 0.0, 0.014), mat_gunmetal, bevel=0.004)
    # Ejection port & chrome bolt on right side (-Y)
    add_box("PumpShotgun_EjectionPort", (0.078, 0.006, 0.025), (0.008, -0.019, 0.026), mat_rubber, bevel=0.001)
    add_box("PumpShotgun_Bolt", (0.070, 0.006, 0.021), (0.006, -0.017, 0.026), mat_steel, bevel=0.0015)
    # Top rail ridge & rear ghost-ring sight
    add_box("PumpShotgun_TopRail", (0.17, 0.022, 0.008), (-0.01, 0.0, 0.051), mat_steel, bevel=0.0015)
    add_box("PumpShotgun_RearSight", (0.016, 0.024, 0.014), (-0.082, 0.0, 0.060), mat_gunmetal, bevel=0.0015)

    # 2. Barrel & Magazine Tube (+X)
    add_cyl("PumpShotgun_Barrel", 0.0155, 0.56, (0.37, 0.0, 0.029), mat_gunmetal, verts=28)
    add_cyl("PumpShotgun_BarrelBore", 0.0110, 0.02, (0.645, 0.0, 0.029), mat_rubber, verts=24)
    # Muzzle ring & front bead sight
    add_cyl("PumpShotgun_MuzzleRing", 0.0180, 0.018, (0.638, 0.0, 0.029), mat_steel, verts=28)
    add_box("PumpShotgun_FrontSightBase", (0.018, 0.010, 0.014), (0.625, 0.0, 0.049), mat_gunmetal, bevel=0.0015)
    add_cyl("PumpShotgun_FrontBead", 0.0038, 0.008, (0.625, 0.0, 0.057), mat_brass, rot=(0.0, 0.0, 0.0), verts=14)
    # Under-barrel tubular magazine + end cap + barrel clamp
    add_cyl("PumpShotgun_MagTube", 0.0135, 0.44, (0.31, 0.0, -0.004), mat_gunmetal, verts=24)
    add_cyl("PumpShotgun_MagCap", 0.0160, 0.026, (0.535, 0.0, -0.004), mat_steel, verts=24)
    add_box("PumpShotgun_Clamp", (0.022, 0.036, 0.062), (0.49, 0.0, 0.013), mat_steel, bevel=0.002)

    # 3. Sleek continuous vented barrel shroud / heat shield
    add_cyl("PumpShotgun_HeatShield", 0.0176, 0.34, (0.27, 0.0, 0.033), mat_steel, verts=24)
    for i in range(7):
        add_box(f"PumpShotgun_HeatVent_{i}", (0.022, 0.038, 0.008), (0.13 + i * 0.044, 0.0, 0.038), mat_rubber, bevel=0.001)

    # 4. Iconic ribbed wooden Pump Foregrip (on mag tube)
    add_cyl("PumpShotgun_Foregrip", 0.0245, 0.165, (0.295, 0.0, -0.006), mat_wood, verts=24)
    for i in range(7):
        x = 0.228 + i * 0.022
        add_cyl(f"PumpShotgun_PumpRib_{i}", 0.0272, 0.009, (x, 0.0, -0.006), mat_wood, verts=24)
    # Twin action bars connecting pump to receiver
    for side in (-1, 1):
        add_box(f"PumpShotgun_ActionBar_{side}", (0.14, 0.004, 0.009), (0.155, side * 0.017, -0.004), mat_steel, bevel=0.001)

    # 5. Trigger guard, trigger, pistol grip, and walnut stock
    add_box("PumpShotgun_TriggerGuardBot", (0.068, 0.014, 0.006), (-0.048, 0.0, -0.046), mat_gunmetal, bevel=0.001)
    add_box("PumpShotgun_TriggerGuardFwd", (0.007, 0.014, 0.028), (-0.016, 0.0, -0.033), mat_gunmetal, bevel=0.001)
    add_box("PumpShotgun_TriggerGuardBack", (0.007, 0.014, 0.028), (-0.080, 0.0, -0.033), mat_gunmetal, bevel=0.001)
    add_box("PumpShotgun_Trigger", (0.007, 0.008, 0.024), (-0.056, 0.0, -0.030), mat_steel, rot=(0.0, 0.35, 0.0), bevel=0.001)
    add_box("PumpShotgun_PistolGrip", (0.052, 0.033, 0.105), (-0.114, 0.0, -0.036), mat_wood, rot=(0.0, 0.62, 0.0), bevel=0.005)
    build_stock(mat_wood, mat_rubber)

    # 6. Side saddle with 4 red 12-gauge shells (left side +Y)
    add_box("PumpShotgun_SideSaddle", (0.135, 0.012, 0.042), (-0.015, 0.024, 0.016), mat_rubber, bevel=0.002)
    for i in range(4):
        sx = -0.062 + i * 0.031
        add_cyl(f"PumpShotgun_ShellRed_{i}", 0.0105, 0.052, (sx, 0.031, 0.016), mat_shell_red, rot=(0.0, 0.0, 0.0), verts=16)
        add_cyl(f"PumpShotgun_ShellBrass_{i}", 0.0108, 0.015, (sx, 0.031, -0.004), mat_brass, rot=(0.0, 0.0, 0.0), verts=16)

    # Move all parts into PumpShotgun collection and export FBX
    for obj in list(bpy.context.scene.objects):
        for c in list(obj.users_collection):
            c.objects.unlink(obj)
        col.objects.link(obj)

    # Join into one clean multi-material mesh? Keep separate named parts inside .blend for easy pump animation,
    # and export all selected mesh objects to FBX!
    bpy.ops.object.select_all(action="SELECT")
    fbx_path = OUT_DIR / "pump_shotgun.fbx"
    bpy.ops.export_scene.fbx(filepath=str(fbx_path), use_selection=True, apply_scale_options="FBX_SCALE_ALL")

    blend_path = OUT_DIR / "pump_shotgun.blend"
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

    # Studio preview render
    cam_data = bpy.data.cameras.new("PreviewCam")
    cam_data.lens = 50
    cam_obj = bpy.data.objects.new("PreviewCam", cam_data)
    bpy.context.scene.collection.objects.link(cam_obj)
    cam_obj.location = (0.30, -1.52, 0.26)
    direction = Vector((0.11, 0.0, -0.01)) - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam_obj

    for name, loc, energy, size in (
        ("KeyLight", (0.8, -1.4, 1.2), 180.0, 1.5),
        ("FillLight", (-1.0, -0.9, 0.6), 90.0, 2.0),
        ("RimLight", (0.2, 1.2, 0.9), 150.0, 1.2),
    ):
        ld = bpy.data.lights.new(name=name, type="AREA")
        ld.energy = energy
        ld.size = size
        lo = bpy.data.objects.new(name=name, object_data=ld)
        bpy.context.scene.collection.objects.link(lo)
        lo.location = loc
        d = Vector((0.10, 0.0, 0.0)) - lo.location
        lo.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()

    world = bpy.data.worlds.new("PreviewWorld")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs["Color"].default_value = (0.08, 0.11, 0.16, 1.0)
        bg.inputs["Strength"].default_value = 0.6

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1280
    scene.render.resolution_y = 720
    scene.render.filepath = str(OUT_DIR / "pump_shotgun_preview.png")
    bpy.ops.render.render(write_still=True)

    tris = sum(len(o.data.polygons) for o in col.objects if o.type == "MESH")
    print(f"BLENDER_SHOTGUN_OK parts={len(col.objects)} faces={tris} fbx={fbx_path.stat().st_size}B")


if __name__ == "__main__":
    build_pump_shotgun()
