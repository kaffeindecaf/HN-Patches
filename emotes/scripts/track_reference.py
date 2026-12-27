"""Sample the supplied front-view video locally at 30 fps."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path("work/pose-env").resolve()))
import cv2
import numpy as np
import mediapipe as mp

def track(path, out, left, seconds):
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS)
    opt = mp.tasks.vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path="work/pose.task"),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        min_pose_detection_confidence=0.35, min_tracking_confidence=0.4)
    frames = []
    with mp.tasks.vision.PoseLandmarker.create_from_options(opt) as model:
        n = 0
        for i in range(round(30*seconds)):
            while n <= round(i*fps/30):
                ok, im = cap.read()
                n += 1
            if not ok: break
            rgb = cv2.cvtColor(im[:,left:left+640], cv2.COLOR_BGR2RGB)
            r = model.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB,data=rgb),round(i*1000/30))
            if r.pose_landmarks:
                frames.append([[p.x*640,p.y*720,p.visibility,w.x,w.y,w.z] for p,w in zip(r.pose_landmarks[0],r.pose_world_landmarks[0])])
            else:
                frames.append(np.full((33,6),np.nan))
    print(path.name,len(frames),np.isnan(np.array(frames)[:,0,0]).sum(),flush=True)
    np.save(out,frames)

if __name__=="__main__":
    d = Path.home()/"Downloads"
    track(next(d.glob("She Bugging*Emote.mp4")),"work/she.npy",520,16)
    track(next(d.glob("Billy Bounce*Emote.mp4")),"work/billy.npy",320,18)

