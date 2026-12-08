import csv,io,json,sys,zipfile
from pathlib import Path
import numpy as np
r=Path(__file__).resolve().parent
sys.path.insert(0,str(r.parents[3]/"tools/analysis"))
from m2_contour_replay import ContourDetector
from m2_dorm_replay import ProfileDetector

rows=json.loads((r/"manifest.json").read_text(encoding="utf8"))
def load(row):
    group=row["placement"]
    if group=="fixed":
        group+="-"+row["light"]
    with zipfile.ZipFile(r/(group+".zip")) as z:
        with np.load(io.BytesIO(z.read(row["session_dir"]+"/track-frames.npz"))) as a:
            return a["frames"][:,20:68].copy()

params=json.loads((r.parent.parent/"M1/m1-config-1080p60.json").read_text())["detector"]["params"]
refs={m["light"]:load(m)[:60].mean(axis=(0,1)).astype(np.uint8)
      for m in rows if m["placement"]=="empty"}
def stats(xs):
    return dict(count=len(xs),mean=float(np.mean(xs)) if xs else None,
                sd=float(np.std(xs)) if xs else None)

out=[]
contour=ContourDetector(13.35)
for m in rows:
    frames=load(m)
    old=ProfileDetector(refs[m["light"]],params)
    px=[]; cx=[]
    for frame in frames[60:] if m["placement"]=="empty" else frames:
        old.update(frame.mean(axis=0).astype(np.uint8),roi_pixels=frame.tobytes())
        if old.found:
            px.append(old.u)
        candidate=contour.detect(frame)
        if "x" in candidate:
            cx.append(candidate["x"])
    out.append(dict(label=m["label"],position_mm=m["position_mm"],placement=m["placement"],
                    light=m["light"],frames=len(frames),profile=stats(px),contour=stats(cx),
                    run=m["session_dir"]))

transitions=[]
for d in sorted(r.glob("*-transition-*")):
    with (d/"ball.csv").open() as f:
        data=list(csv.DictReader(f))
    valid=[int(x["frame"]) for x in data if int(x["status"])&1]
    transitions.append(dict(run=d.name,frames=len(data),valid=len(valid),
                            first_valid=valid[0] if valid else None,
                            calibrated=sum(bool(int(x["status"])&4) for x in data)))

print(json.dumps(dict(static=out,transitions=transitions),indent=2))
