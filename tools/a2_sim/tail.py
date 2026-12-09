import sys, json, numpy as np, collections; sys.path.insert(0,'.')
from a2sim import *
clips = load_clips(); cal = calibrate_a2(clips); ball=[c for c in clips if c[1]!='empty']
cases = [dict()] + [dict(dy=v) for v in (-8,-4,4,8)] + [dict(dx=v) for v in (-20,-8,8,20)] + [dict(rot_deg=v) for v in (-1.5,1.5)] + \
        [dict(tilt_deg=v) for v in (-8,-5,-2,2,5,8)] + [dict(tilt_deg=5,dy=4,dx=8), dict(tilt_deg=-5,dy=-4,dx=-8,rot_deg=1.0)]
T={}
for l,p,mm,fr in ball:
    m=A2v6(cal); v=[m.step(f)[0] for f in fr]; T[l]=float(np.median([x for x in v if x is not None]))
byclip=collections.Counter(); bycase=collections.Counter(); first=collections.Counter(); tot=0
for w in cases:
    for l,p,mm,fr in ball:
        m=A2v6(cal)
        for i,f in enumerate(fr):
            v,_=m.step(warp(f,**w))
            if v is not None and abs(v-T[l])>2:
                tot+=1; byclip[l]+=1; bycase[json.dumps(w)]+=1
                if i<5: first['first5frames']+=1
print('bad frames',tot); print('by clip',byclip.most_common(8)); print('by case',bycase.most_common(8)); print(first)
