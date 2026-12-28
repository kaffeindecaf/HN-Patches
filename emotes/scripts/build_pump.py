"""Blender background script. Original low-poly pump, grip at the origin, +X forward."""
import bpy, math
from pathlib import Path
out=Path('work/skinassets').resolve()
bpy.ops.wm.read_factory_settings(use_empty=True)
colors=['192136','384666','708398','974128','de7533','ffc35e','090e1b','ba272d']
img=bpy.data.images.new('T_Pump',128,16,alpha=False)
img.pixels[:]=[v for y in range(16) for c in colors for x in range(16) for v in [*(b/255 for b in bytes.fromhex(c)),1]]
img.filepath_raw=str(out/'T_Pump.png')
img.file_format='PNG'
img.save()
mat=bpy.data.materials.new('M_Pump')
mat.use_nodes=True
tree=mat.node_tree
tex=tree.nodes.new('ShaderNodeTexImage')
tex.image=img
tree.links.new(tex.outputs['Color'],tree.nodes.get('Principled BSDF').inputs['Base Color'])
def part(x,z,l,w,h,i,angle=0,y=0,tube=False):
    if tube:
        bpy.ops.mesh.primitive_cylinder_add(vertices=16,rotation=(0,math.pi/2,0))
    else:
        bpy.ops.mesh.primitive_cube_add()
    ob=bpy.context.object
    ob.location=(x/100,y/100,z/100)
    ob.dimensions=(l/100,w/100,h/100)
    bpy.ops.object.transform_apply(location=True,rotation=True,scale=True)
    if angle:
        bpy.context.scene.cursor.location=(x/100,y/100,z/100)
        bpy.ops.object.origin_set(type='ORIGIN_CURSOR')
        ob.rotation_euler.y=math.radians(angle)
    bevel=ob.modifiers.new('Edges','BEVEL')
    bevel.width=min(.006,min(l,w,h)/400)
    bevel.segments=2
    ob.data.materials.append(mat)
    for uv in ob.data.uv_layers.active.data: uv.uv=((i+.25+.5*uv.uv.x)/8,.25+.5*uv.uv.y)
part(-16,0,21,5,8,3,-9)
part(-16,2,21,5.1,2,4,-9)
part(-27,-1,2,5.5,10,6,-6)
part(-3,2,12,4,5,3,-22)
part(0,0,5,4,12,3,22)
part(10,4,19,5,8,0)
part(11,7,21,5.3,2.4,1)
part(11,8.4,18,3,.6,2)
part(6,-2,9,1,1,0)
part(10,-1,1,1,3,0)
part(5,-1,1,1,2,5,-12)
part(44,6,52,3.8,3.8,1,tube=True)
part(43,2,47,3,3,0,tube=True)
part(38,1,21,5,5,4)
for x in range(29,48,2): part(x,1,1,5.3,5.4,3)
for x in [23,61,66]: part(x,4,2,4.2,7.8,0)
part(70,6,.2,3.1,3.1,6,tube=True)
part(68,8.3,1,1,1.3,7)
for y in [-2.55,2.55]:
    part(12,4,10,.4,3,6,y=y)
    part(13,4,7,.6,2,2,y=y)
    part(5,4,1,.6,1,5,y=y)
bpy.ops.object.select_all(action='SELECT')
bpy.ops.object.convert(target='MESH')
bpy.ops.object.join()
bpy.context.scene.cursor.location=(0,0,0)
bpy.ops.object.origin_set(type='ORIGIN_CURSOR')
bpy.ops.object.transform_apply(location=True,rotation=True,scale=True)
bpy.context.object.name='KPPump'
bpy.ops.export_scene.fbx(filepath=str(out/'KPPump.fbx'),axis_forward='-Y',axis_up='Z',bake_anim=False,path_mode='ABSOLUTE',mesh_smooth_type='FACE')
