"""Build normalized pose tracks from the supplied glTF and measured video landmarks."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path("work/pose-env").resolve()))
import base64, json, zipfile
import numpy as np
from scipy.spatial.transform import Rotation
from scipy.ndimage import gaussian_filter1d, median_filter

def source_rig():
    with zipfile.ZipFile(Path.home()/"Downloads/billy-bounce.zip") as z:
        d=json.loads(z.read("source/New Project 406.gltf"))
    def get(i):
        a=d["accessors"][i]
        v=d["bufferViews"][a["bufferView"]]
        raw=base64.b64decode(d["buffers"][v["buffer"]]["uri"].split(",")[1])
        return np.frombuffer(raw,"<f4",offset=v.get("byteOffset",0)+a.get("byteOffset",0)).reshape(a["count"],-1)
    anim=d["animations"][0]
    tracks={}
    for c in anim["channels"]:
        s=anim["samplers"][c["sampler"]]
        tracks[c["target"]["node"],c["target"]["path"]]=get(s["output"])
    world={}
    def walk(i,parent):
        n=d["nodes"][i]
        m=np.tile(np.eye(4),(540,1,1))
        m[:,:3,3]=tracks.get((i,"translation"),n["translation"])
        m[:,:3,:3]=Rotation.from_quat(tracks.get((i,"rotation"),n["rotation"])).as_matrix()*n["scale"]
        world[i]=parent@m
        for child in n.get("children",[]):walk(child,world[i])
    walk(0,np.eye(4))
    return np.stack([world[j][:,:3,3] for j in (28,18,29,19,30,20,41,38,42,39,43,40,17)],1)

def smooth(a,s=1.1):
    return gaussian_filter1d(a,s,axis=0,mode="wrap")

def unit(v):
    return v / np.maximum(np.linalg.norm(v,axis=-1,keepdims=True),1e-5)

def capture(name,n):
    raw=np.load("work/"+name+".npy")[:,[11,12,13,14,15,16,23,24,25,26,27,28,0]]
    # Average overlapping cycles using confidence weights, then remove single-frame depth jumps.
    p=raw[:n].copy()
    b=raw[n:n*2]
    a=p[:len(b)]
    w=a[:,:,2:3]**2
    a[:]=(a*w+b*b[:,:,2:3]**2)/(w+b[:,:,2:3]**2+1e-9)
    a[:5]=b[:5]
    p=smooth(median_filter(p,size=(3,1,1),mode="wrap"),.85)
    xy=p[:,:,:2].copy()
    xy[:,:,0]-=np.mean(xy[:,6:8,0])
    xy[:,:,1]=np.median(np.max(xy[:,10:12,1],axis=1))-xy[:,:,1]
    # Positive x to anatomical left, negative y toward the camera, z up.
    points=np.stack((xy[:,:,0]/307,p[:,:,5],xy[:,:,1]/307),axis=2)
    points[:,:,1]=smooth(points[:,:,1],1.6)
    return points

def tracks(name,n):
    p=capture(name,n)
    hips=p[:,6:8].mean(1)
    shoulders=p[:,0:2].mean(1)
    body=unit(shoulders-hips)
    body[:,1]*=.56
    data=dict(torso=unit(body),across=unit(p[:,0]-p[:,1]),hip=unit(p[:,6]-p[:,7]),
              head=unit(p[:,12]-shoulders),shift=hips[:,0]*93)
    if name=="billy":
        rig=source_rig()[1:n+1].copy()
        # Undo the 15-degree scene yaw, compensate for the gorilla's different limb lengths.
        rig=rig@np.array([[-.965926,-.258819,0],[0,0,1],[-.258819,.965926,0]])
        rig=smooth(rig,.65)
        print("Ankle motion correlation",np.corrcoef(rig[:,10:12,2].ravel(),p[:,10:12,2].ravel())[0,1])
    for side,i in (("L",0),("R",1)):
        for key,a,b in (("arm",0,2),("fore",2,4),("leg",6,8),("shin",8,10)):
            v=unit(p[:,b+i]-p[:,a+i])
            if name=="billy":
                r=unit(rig[:,b+i]-rig[:,a+i])
                # Prefer actual rig depth. Recover the wide lateral kicks from the video.
                mix=.74 if key in ("arm","fore") else .55
                v=unit(r*mix+v*(1-mix))
            data[key+side]=unit(smooth(v,.68))
        data["lift"+side]=np.clip((p[:,10+i,2]-0.025)*85,0,62)
    return [{k:v[j].tolist() for k,v in data.items()} for j in range(n)]

if __name__=="__main__":
    for key,n in (("billy",337),("she",231)):
        Path("work/"+key+".json").write_text(json.dumps(tracks(key,n),allow_nan=False))

