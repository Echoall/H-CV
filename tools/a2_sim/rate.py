import sys, json, numpy as np; sys.path.insert(0,'.')
from a2sim import *
clips = load_clips(); cal = calibrate_a2(clips); cal = calibrate_a2v8(clips, cal); print('corr8', np.round(cal['corr8_u'],2), np.round(cal['corr8'],2)); ball=[c for c in clips if c[1]!='empty']
cases = [dict()] + [dict(dy=v) for v in (-8,-4,4,8)] + [dict(dx=v) for v in (-20,-8,8,20)] + [dict(rot_deg=v) for v in (-1.5,1.5)] + \
        [dict(tilt_deg=v) for v in (-8,-5,-2,2,5,8)] + [dict(tilt_deg=5,dy=4,dx=8), dict(tilt_deg=-5,dy=-4,dx=-8,rot_deg=1.0)]
def own(cls):
    t={}
    for l,p,mm,fr in ball:
        m=cls(cal) if cls is not A1 else cls(); v=[m.step(f)[0] for f in fr]; v=[x for x in v if x is not None]; t[l]=float(np.median(v))
    return t
out={}
for cls in (A2v6, A2v8):
    T=own(cls); errs=[]; miss=0; n=0
    for w in cases:
        for l,p,mm,fr in ball:
            m=cls(cal) if cls is not A1 else cls()
            for f in fr:
                v,_=m.step(warp(f,**w)); n+=1
                if v is None: miss+=1
                else: errs.append(abs(v-T[l]))
    e=np.array(errs)
    out[cls.__name__]=dict(frames=n, missed=miss, med=float(np.median(e)), p95=float(np.percentile(e,95)), p99=float(np.percentile(e,99)),
                           gt1=float((e>1).mean()), gt2=float((e>2).mean()), gt5=float((e>5).mean()))
    print(cls.__name__, json.dumps({k:(round(v,4) if isinstance(v,float) else v) for k,v in out[cls.__name__].items()}))
