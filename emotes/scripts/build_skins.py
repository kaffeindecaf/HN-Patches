from pathlib import Path
import bpy,sys,json,math
from mathutils import Vector,Matrix
root=Path.cwd()
sys.path.insert(0,str(root/'emotes/scripts'))
import build_hn_emotes as hn
data=hn.load_hn_skeleton_data(str(root/'emotes/source_rig/player_body_bones.json'))
def load(d):
 bpy.ops.wm.read_factory_settings(use_empty=True)
 if d.name=='renegade':bpy.ops.import_scene.gltf(filepath=str(d/'scene.gltf'))
 else:bpy.ops.import_scene.fbx(filepath=str(next(d.glob('*.fbx'))),use_anim=False)
 bpy.context.view_layer.update()
 return [o for o in bpy.context.scene.objects if o.type=='MESH'],[o for o in bpy.context.scene.objects if o.type=='ARMATURE']
import re,collections,numpy as np
dest=root/'work/skinassets'
dest.mkdir(exist_ok=True)
names={'homer':'Homer','chun':'ChunLi','renegade':'Raider','wolfie':'Wolfie','cerberus':'Cerberus','bonnie':'Bonnie'}
target={b["name"][4:]:b['head'] for b in data if b["name"].startswith("ORG-")}
def build(key):
 d=root/'work/skins'/key
 ms,arms=load(d)
 name=names[key]
 raider=key=='renegade'
 def pos(p):
  return Vector((p.x,-p.z-5248.37,p.y-970765.7))*.01 if raider else p*100
 def clean(n):return re.sub(r'_0\d+$','',n) if raider else n
 a=arms[0]
 src={clean(b.name):pos(a.matrix_world@b.head_local) for b in a.data.bones}
 trans={}
 def bind(j,b,start,end,ts,te):
  x,y=src[start],src[end]
  u,v=target[ts],target[te]
  axis=y-x
  rot=axis.rotation_difference(v-u)
  trans[j]=(b,x,u,rot,axis.normalized(),(v-u).length/axis.length-1)
 for side in 'lr':
  l='_'+side; L=l.upper()
  for j,k,b,e in [('upperarm','lowerarm','upper_arm','forearm'),('lowerarm','hand','forearm','hand'),('thigh','calf','thigh','shin'),('calf','foot','shin','foot')]:
   bind(j+l,b+'_01'+L,j+l,k+l,b+L,e+L)
  for j,b in [('hand','hand'),('foot','foot'),('ball','foot')]:
   trans[j+l]=(b+L,src[b+l],target[b+L],Matrix.Identity(3),Vector(),0)
  trans['clavicle'+l]=('shoulder'+L,src['upperarm'+l],target['upper_arm'+L],Matrix.Identity(3),Vector(),0)
 for j,b in [('pelvis','hips'),('spine_01','hips'),('spine_02','spine'),('spine_03','spine'),('spine_04','chest'),('spine_05','chest'),('neck_01','neck'),('neck_02','neck'),('head','head')]:
  if b in ('neck','head'):trans[j]=(b,src['head'],target['head'],Matrix.Identity(3),Vector(),0)
  else:
   trans[j]=(b,src['pelvis'],Vector((0,1.14,89.65)),Matrix.Identity(3),Vector((0,0,1)),(153.91-89.65)/(src['head'].z-src['pelvis'].z)-1)
 def resolve(n):
  bone=a.data.bones.get(n)
  while bone:
   j=clean(bone.name)
   if j in trans:return j
   bone=bone.parent
  return 'pelvis'
 verts=[];weights=[];faces=[];uvs=[];tiles=[]
 for m in ms:
  if 'Pistol' in m.name or m.name=='Icosphere':continue
  hat=raider and not m.vertex_groups
  tail='Tail' in m.name
  mapping=[resolve(g.name) for g in m.vertex_groups]
  start=len(verts)
  for v in m.data.vertices:
   p=m.matrix_world@v.co
   if hat:p=p*.01+Vector((0,0,9))
   else:p=pos(p)
   if tail and key=='wolfie':p+=Vector((0,10,99))
   parts=collections.defaultdict(float)
   for g in v.groups:parts[mapping[g.group]]+=g.weight
   if not parts or hat or tail:parts={'head' if hat else 'pelvis':1}
   skin=collections.defaultdict(float);point=Vector()
   for j,w in parts.items():
    b,x,u,r,axis,stretch=trans[j]
    q=p-x
    point+=(u+r@(q+axis*(q.dot(axis)*stretch)))*w
    skin['DEF-'+b]+=w
   total=sum(skin.values())
   verts.append(point/max(total,1e-6))
   weights.append(sorted(skin.items(),key=lambda x:-x[1])[:4])
  tex=[]
  for mat in m.data.materials:
   label=mat.name.split('.')[0]
   if raider:path=d/(label+'_baseColor.png')
   else:
    part='Body' if 'Body' in label else 'FaceAcc' if 'FaceAcc' in label and key!='homer' else 'Head'
    path=next(d.glob('*_'+part+('_CL.png' if key=='homer' else '_D.png')))
   if path not in tiles:tiles.append(path)
   tex.append(tiles.index(path))
  mesh=m.data
  for f in mesh.polygons:
   label=mesh.materials[f.material_index].name
   if 'Outline' in label or 'Glass' in label:continue
   faces.append(tuple(start+i for i in f.vertices))
   tile=tex[f.material_index]
   uv=[mesh.uv_layers.active.data[i].uv.copy() for i in f.loop_indices]
   sx,sy=[math.floor(sum(c)/len(c)) for c in zip(*uv)]
   for x,y in uv:uvs.append(((tile%2+min(.9999,max(.0001,x-sx)))/2,(tile//2+min(.9999,max(.0001,y-sy)))/2))
 hn.reset_scene_cm(fps=30)
 rig=hn.build_hn_armature(data)
 geo=bpy.data.meshes.new('KP'+name)
 geo.from_pydata(verts,[],faces);geo.update()
 uv=geo.uv_layers.new(name='UVMap')
 uv.data.foreach_set("uv",np.asarray(uvs,dtype='f').ravel())
 obj=bpy.data.objects.new('KP'+name,geo);bpy.context.scene.collection.objects.link(obj)
 obj.parent=rig;obj.modifiers.new('Skin','ARMATURE').object=rig
 groups={}
 for i,row in enumerate(weights):
  for b,w in row:
   assert rig.data.bones.get(b),b
   if b not in groups:groups[b]=obj.vertex_groups.new(name=b)
   groups[b].add([i],w/sum(v for _,v in row),'REPLACE')
 for p in geo.polygons:p.use_smooth=True
 pixels=np.ones((2048,2048,4),dtype='f')
 for i,path in enumerate(tiles):
  img=bpy.data.images.load(str(path));img.scale(1024,1024)
  buf=np.empty(1024*1024*4,dtype='f');img.pixels.foreach_get(buf)
  x=i%2*1024;y=i//2*1024
  pixels[y:y+1024,x:x+1024,:3]=buf.reshape(1024,1024,4)[:,:,:3]
 image=bpy.data.images.new('T_'+name,2048,2048,alpha=False)
 image.pixels.foreach_set(pixels.ravel());image.filepath_raw=str(dest/('T_'+name+'.png'));image.file_format='PNG';image.save()
 mat=bpy.data.materials.new('M_'+name);mat.use_nodes=True
 tree=mat.node_tree;tex=tree.nodes.new('ShaderNodeTexImage');tex.image=image
 tree.links.new(tex.outputs['Color'],tree.nodes.get('Principled BSDF').inputs['Base Color'])
 em_path=dest/('T_'+name+'_E.png')
 if em_path.exists():
  etex=tree.nodes.new('ShaderNodeTexImage');etex.image=bpy.data.images.load(str(em_path))
  tree.links.new(etex.outputs['Color'],tree.nodes.get('Principled BSDF').inputs['Emission Color'])
  if 'Emission Strength' in tree.nodes.get('Principled BSDF').inputs:tree.nodes.get('Principled BSDF').inputs['Emission Strength'].default_value=1.0
 geo.materials.append(mat)
 bpy.ops.object.select_all(action='DESELECT');obj.select_set(True);rig.select_set(True)
 bpy.context.view_layer.update()
 print("SKIN",name,len(verts),len(faces),list(groups),[(round(min(x),1),round(max(x),1)) for x in zip(*verts)],flush=True)
 bpy.ops.export_scene.fbx(filepath=str(dest/('KP'+name+'.fbx')),use_selection=True,object_types={'ARMATURE','MESH'},apply_unit_scale=True,axis_forward='-Y',axis_up='Z',use_mesh_modifiers=False,add_leaf_bones=False,bake_anim=False,path_mode='ABSOLUTE',mesh_smooth_type='FACE')
for key in (sys.argv[sys.argv.index('--')+1:] if '--' in sys.argv else names):build(key)
