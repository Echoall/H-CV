import csv,io,json,sys,zipfile
from pathlib import Path
import cv2
import numpy as np
root=Path(__file__).resolve().parent
rows=json.loads((root/"manifest.json").read_text(encoding="utf8"))
images={}
for row in rows:
    group=row["placement"]
    if group=="fixed":
        group+="-"+row["light"]
    with zipfile.ZipFile(root/(group+".zip")) as z:
        with np.load(io.BytesIO(z.read(row["session_dir"]+"/track-frames.npz"))) as a:
            images[row["session_dir"]]=np.median(a["frames"],axis=0).astype(np.float32)
base=images[rows[0]["session_dir"]]
writer=csv.writer(sys.stdout,lineterminator="\n")
writer.writerow(("run","label","template_x","dx","dy","match"))
for row in rows:
    image=images[row["session_dir"]]
    shifts=[]
    for x in (96,320,535):
        template=cv2.Sobel(base[66:85,x-28:x+28],cv2.CV_32F,1,0)
        search=cv2.Sobel(image[51:91,x-35:x+35],cv2.CV_32F,1,0)
        scores=cv2.matchTemplate(search,template,cv2.TM_CCOEFF_NORMED)
        _,v,_,(u,w)=cv2.minMaxLoc(scores)
        shifts.append((u-7,w-15,round(v,3)))
    for x,(dx,dy,v) in zip((96,320,535),shifts):
        writer.writerow((row["session_dir"],row["label"],x,dx,dy,v))
