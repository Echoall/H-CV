"""Reference geometry audit for the PLA riser. Assumed install coordinates are explicit."""
import json
from math import cos, radians, sin, tan, pi, sqrt, dist
from pathlib import Path

from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
from OCP.TopAbs import TopAbs_SOLID
from OCP.IntCurvesFace import IntCurvesFace_ShapeIntersector
from OCP.TopExp import TopExp_Explorer
from OCP.gp import gp_Ax2, gp_Dir, gp_Lin, gp_Pnt

from build_pla_riser import read_step, transform, volume, boolean
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common


ROOT=Path(__file__).resolve().parents[1]
RAIL_X=-18.0
PIVOT_Z=80.0
PIVOT_Y=-125.0
RAIL_LENGTH=250.0
TUBE_RADIUS=10.0
FOV_H=55.6
FOV_V=33.0
BASELINE_DISTANCE=148.0


def distance(a,b):
    if volume(boolean(BRepAlgoAPI_Common,a,b)) > .01:
        return 0.0
    measure=BRepExtrema_DistShapeShape(a,b)
    assert measure.IsDone()
    return measure.Value()


def tube_at(deg):
    angle=radians(deg)
    axis=gp_Ax2(gp_Pnt(RAIL_X,PIVOT_Y,PIVOT_Z),gp_Dir(0,cos(angle),sin(angle)))
    return BRepPrimAPI_MakeCylinder(axis,TUBE_RADIUS,RAIL_LENGTH).Shape()


def coverage(deg, optical_distance):
    angle=radians(deg)
    reach=tan(radians(FOV_H/2))
    values=[]
    for s in (-120,120):
        y=PIVOT_Y+(s-PIVOT_Y)*cos(angle)
        z=(s-PIVOT_Y)*sin(angle)
        values.append((optical_distance-z)*reach-abs(y)-5)
    return min(values)


def rays_blocked(shape,optical_distance,half_width):
    side=IntCurvesFace_ShapeIntersector()
    side.Load(shape,1e-5)
    lens=(RAIL_X,0,PIVOT_Z+optical_distance)
    blocked=0
    for longitudinal in range(-135,136,5):
        for dx in range(-half_width,half_width+1):
            target=(RAIL_X+dx,longitudinal,PIVOT_Z)
            direction=tuple(b-a for a,b in zip(lens,target))
            line=gp_Lin(gp_Pnt(*lens),gp_Dir(*direction))
            side.Perform(line,5,dist(lens,target)-.1)
            assert side.IsDone()
            blocked += side.NbPnt()>0
    return {"blocked":blocked,"rays":55*(2*half_width+1),"half_width_mm":half_width}


def main():
    riser=read_step(ROOT/"models/riser-120.step")
    stand=read_step(ROOT/"reference/K230-stand.step")
    beam=read_step(ROOT/"reference/ball-beam-assembly.step")
    t=TopExp_Explorer(beam,TopAbs_SOLID)
    solids=[]
    while t.More():
        solids.append(transform(t.Current(),(RAIL_X,-147.7,0),(1,0,0),90))
        t.Next()
    rows=[]
    for angle in (-20,-15,-10,-5,0,5,10,15,20):
        tube=tube_at(angle)
        rows.append({"angle_deg":angle,
                     "tube_to_riser_mm":round(distance(tube,riser),3),
                     "tube_to_stand_no_shim_mm":round(distance(tube,transform(stand,(0,0,120),(1,0,0),90)),3),
                     "ball_end_margin_mm_at_283":round(coverage(angle,283),3),
                     "ball_end_margin_mm_at_295":round(coverage(angle,295),3)})
    fixed=[{"part":name,"distance_to_riser_mm":round(distance(solids[k],riser),3)}
           for k,name in ((0,"support block"),(6,"servo bracket"),(7,"servo"))]
    # The transverse section of the middle is at least a rectangular 4.2-mm shell.
    inertia_main=(90*44**3-81.6*35.6**3)/12
    inertia_original=20*18**3/12
    estimates=[]
    for elastic_modulus in (2200,3000,3600):
        mass_kg=.15
        force=mass_kg*9.80665
        extension=150
        old_length=225
        total=old_length+extension
        old_defl=force*old_length**3/(3*elastic_modulus*inertia_original)
        main_defl=force*(total**3-old_length**3)/(3*elastic_modulus*inertia_main)
        estimates.append({"E_MPa":elastic_modulus,"orig_mm":round(old_defl,4),
                          "riser_plus_shims_mm":round(main_defl,4),
                          "beam_mm":round(old_defl+main_defl,4),
                          "tip_mass_only_Hz":round(sqrt(9.80665/((old_defl+main_defl)/1000))/(2*pi),2)})
    data={"reference_only":True, "assumptions":{"rail_x_relative_to_foot_mm":RAIL_X,
          "near_pivot_z_mm":PIVOT_Z,"near_pivot_y_mm":PIVOT_Y,"tube_radius_mm":TUBE_RADIUS,
          "max_tilt_actual":None,"measured_height":None,"measured_mass":None},
          "rows":rows,"fixed_clearance":fixed,
          "rays_nominal_283":{link:[rays_blocked(s,283,width) for width in (0,10,20)]
                             for link,s in (("riser",riser),
                             ("raised_original_stand",transform(stand,(0,0,135),(1,0,0),90)))},"inertia_mm4":{"original":inertia_original,
          "rectangular_box":inertia_main},"stiffness_estimate":estimates}
    output=ROOT/"verification.json"
    output.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(data,indent=2))


if __name__=="__main__":
    main()
