"""Build the PLA riser and shim stack for the original K230 stand (mm)."""
from argparse import ArgumentParser
from math import radians
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon,
                               BRepBuilderAPI_Transform)
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from hcv_print_mesh import inspect_3mf, mesh_solid, write_3mf


BASE_HOLES = [(x, y) for x in (-4, 4) for y in (-27.5, -12.5, 12.5, 27.5)]
SHIMS = (5, 10, 15, 20)
MAIN_RISE = 120
SEAT_DEPTH = 1.5
M3_INSERT_PILOT = 4.15
STACK_LIMIT = 30
XMIN, XMAX, HALF_Y = -13, 51, 45


def box(x1, x2, y1, y2, z1, z2):
    return BRepPrimAPI_MakeBox(gp_Pnt(x1, y1, z1), gp_Pnt(x2, y2, z2)).Shape()


def cyl(radius, low, high, x, y):
    return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, low), gp_Dir(0, 0, 1)),
                                   radius, high-low).Shape()


def volume(shape):
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()


def boolean(operation, a, b):
    result = operation(a, b)
    assert result.IsDone()
    return result.Shape()


def fuse(parts):
    s, *rest = parts
    for b in rest:
        s = boolean(BRepAlgoAPI_Fuse, s, b)
    return s


def remove(shape, tools):
    for tool in tools:
        shape = boolean(BRepAlgoAPI_Cut, shape, tool)
    return shape


def transform(shape, xyz=(0,0,0), axis=(0,0,1), deg=0):
    m = gp_Trsf()
    if deg:
        m.SetRotation(gp_Ax1(gp_Pnt(0,0,0), gp_Dir(*axis)), radians(deg))
    m.SetTranslationPart(gp_Vec(*xyz))
    return BRepBuilderAPI_Transform(shape,m,True).Shape()


def prism(path, y1, y2):
    poly = BRepBuilderAPI_MakePolygon()
    for x, z in path:
        poly.Add(gp_Pnt(x, y1, z))
    poly.Close()
    face = BRepBuilderAPI_MakeFace(poly.Wire()).Face()
    return BRepPrimAPI_MakePrism(face, gp_Vec(0,y2-y1,0)).Shape()


def stock(z1,z2):
    return box(XMIN,XMAX,-HALF_Y,HALF_Y,z1,z2)


def seat(z, clearance=.2, depth=SEAT_DEPTH):
    return box(-10-clearance,10+clearance,-35-clearance,35+clearance,z,z+depth+1)


def shim_mouth_chamfer(opening_z):
    cuts = BRepOffsetAPI_ThruSections(True, True)
    # The taper starts 0.5 mm below the opening and continues past the surface.
    for z, clearance in ((opening_z-.5,.3), (opening_z+.25,1.05)):
        profile = BRepBuilderAPI_MakePolygon()
        for x,y in ((-1,-1),(1,-1),(1,1),(-1,1)):
            profile.Add(gp_Pnt(x*(10+clearance),y*(35+clearance),z))
        profile.Close()
        cuts.AddWire(profile.Wire())
    cuts.Build()
    assert cuts.IsDone()
    return cuts.Shape()


def chamber(x0,x1,y0,y1,offset=0):
    # The pointed end closes at 45 degrees when +Y is on the print bed.
    hw=(x1-x0)/2
    polygon=BRepBuilderAPI_MakePolygon()
    for x,y in [(x0,y1),(x1,y1),(x1,y0+hw),((x0+x1)/2,y0),(x0,y0+hw)]:
        polygon.Add(gp_Pnt(x+offset,y,10))
    polygon.Close()
    face=BRepBuilderAPI_MakeFace(polygon.Wire()).Face()
    return BRepPrimAPI_MakePrism(face,gp_Vec(0,0,101)).Shape()


def main_block(offset=0, glue=False):
    depth = 2 if glue else SEAT_DEPTH
    # The middle box is offset away from the rail; the two flanges keep the original datum.
    parts=[box(-8.4 if glue else XMIN,XMAX+offset,-HALF_Y,HALF_Y,0,10),
           transform(stock(111,MAIN_RISE+depth),(offset,0,0)),
           box(7+offset,XMAX+offset,-HALF_Y,HALF_Y,9,114)]
    for y1,y2 in [(-45,-38),(38,45)]:
        parts.extend([
            prism([(-12+min(offset,24),9),(13+offset,9),(13+offset,49),(7+offset,49)],y1,y2),
            prism([(-12+offset,112),(13+offset,112),(13+offset,83),(7+offset,83)],y1,y2),
        ])
    shape=fuse(parts)
    cuts=[transform(seat(MAIN_RISE, .3 if glue else .2, depth),(offset,0,0)),
          *(chamber(x0,x1,y0,y1,offset)
            for x0,x1 in ((11.2,27.4),(31,46.8))
            for y0,y1 in ((-40.8,-1.8),(1.8,40.8)))]
    if not glue:
        cuts += [*(cyl(M3_INSERT_PILOT/2,113.75,121,x+offset,y) for x,y in BASE_HOLES),
                 *(cyl(M3_INSERT_PILOT/2,-1,6.25,x,y) for x,y in BASE_HOLES)]
    if offset and not glue:
        # Keep the original bores, but taper the rail-facing part of the lower flange.
        cuts += [box(-14,-8.4,-46,46,-1,10.05),
                 box(-14,13,-46,-32,-1,10.05),box(-14,13,32,46,-1,10.05),
                 box(-14,1.0,-32,32,8,10.05)]
    return remove(shape,cuts)


DIGITS = {"0":"abcdef","1":"bc","2":"abdeg","5":"afgcd"}
SEGMENTS = {
    "a":(.15,1.15,2.35,2.92), "b":(.85,1.40,1.40,2.70),
    "c":(.85,1.40,.25,1.55), "d":(.15,1.15,0,.57),
    "e":(0,.55,.25,1.55), "f":(0,.55,1.40,2.70), "g":(.15,1.15,1.18,1.75),
}


def shim(thickness, glue=False):
    depth = 2 if glue else SEAT_DEPTH
    shape = fuse([stock(depth,thickness+depth),
                  box(-10,10,-35,35,0,depth+.1)])
    cuts = [seat(thickness,.3 if glue else .2,depth)]
    if glue:
        cuts.append(shim_mouth_chamfer(thickness+depth))
    else:
        cuts += [cyl(1.75,-1,thickness+depth+1,x,y) for x,y in BASE_HOLES]
    segments = []
    for i,digit in enumerate(str(thickness)):
        for name in DIGITS[digit]:
            y1,y2,z1,z2 = SEGMENTS[name]
            y = 35 + i * 1.85
            z = SEAT_DEPTH + (thickness-2.92)/2
            segments.append(box(50.35,51.1,y+y1,y+y2,z+z1,z+z2))
    return remove(shape, cuts + segments)


def read_step(path):
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone and reader.TransferRoots()
    return reader.OneShape()


def write_step(path, shape):
    assert BRepCheck_Analyzer(shape).IsValid()
    writer = STEPControl_Writer()
    assert writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
    assert writer.Write(str(path)) == IFSelect_RetDone
    opened = read_step(path)
    solids = TopExp_Explorer(opened, TopAbs_SOLID)
    assert solids.More()
    solids.Next()
    assert not solids.More()
    assert BRepCheck_Analyzer(opened).IsValid()
    assert abs(volume(opened)-volume(shape)) < .02


def verify_interfaces(stand, base, shims, offset=0, glue=False):
    contact = boolean(BRepAlgoAPI_Common,stand,box(-12,12,-1,3.001,-36,36))
    foot = transform(contact, xyz=(0,0,0),axis=(1,0,0),deg=90)
    assert volume(foot)>3000
    for total, path in [(0,[]),(5,[5]),(10,[10]),(15,[15]),(20,[20]),(25,[5,20]),(30,[10,20]),(30,[5,10,15])]:
        z = MAIN_RISE
        previous = base
        for size in path:
            current = transform(shims[size],(offset,0,z))
            assert abs(volume(boolean(BRepAlgoAPI_Common, previous,current))) < 1e-5
            previous = current
            z += size
        assert abs(volume(boolean(BRepAlgoAPI_Common, previous, transform(foot,(offset,0,z))))) < 1e-5
        assert z == MAIN_RISE+total
    for x,y in BASE_HOLES:
        bottom=cyl(1.5,-1,6,x,y)
        top=cyl(1.5,114,120.1,x+offset,y)
        if glue:
            assert volume(boolean(BRepAlgoAPI_Common,base,bottom)) > 41
            assert volume(boolean(BRepAlgoAPI_Common,base,top)) > 40
            for size, spacer in shims.items():
                assert volume(boolean(BRepAlgoAPI_Common,spacer,cyl(1.5,0,size,x,y))) > 7 * size
        else:
            assert abs(volume(boolean(BRepAlgoAPI_Common,base,bottom))) < 1e-6
            assert abs(volume(boolean(BRepAlgoAPI_Common,base,top))) < 1e-6
    if glue:
        skin = box(-8.4,XMAX+offset,-HALF_Y,HALF_Y,0,.5)
        assert abs(volume(skin)-volume(boolean(BRepAlgoAPI_Common,base,skin))) < 1e-5
    print("Verified source-foot fit, shim stacks from 0 to 30 mm, and requested mounting interface",flush=True)


def build(original_path, out, offset, glue=False):
    out.mkdir(parents=True,exist_ok=True)
    base=main_block(offset,glue)
    spacers={size:shim(size,glue) for size in SHIMS}
    verify_interfaces(read_step(original_path),base,spacers,offset,glue)
    shapes={"riser-120":base,**{f"shim-{n:02}":shape for n,shape in spacers.items()}}
    meshes=[]
    offsets = ([(6,6),(6,134),(96,6),(102,76),(102,146)] if offset or glue else
               [(6,6),(76,6),(146,6),(76,102),(146,102)])
    with TemporaryDirectory() as scratch:
        for (key,shape),(x,y) in zip(shapes.items(),offsets):
            write_step(out/(key+".step"),shape)
            if key == 'riser-120':
                print_shape = transform(shape,axis=(1,0,0),deg=-90)
            elif glue:
                flipped = transform(shape,axis=(1,0,0),deg=180)
                print_shape = transform(flipped,deg=90)
            else:
                print_shape = transform(shape,deg=90) if offset else shape
            p,t=mesh_solid(print_shape,Path(scratch)/"shape.stl")
            p += np.array([x,y,0])-p.min(axis=0)
            meshes.append((key,p,t))
    for i, (a,ap,_) in enumerate(meshes):
        for b,bp,_ in meshes[i+1:]:
            separation=np.maximum(bp.min(axis=0)-ap.max(axis=0),ap.min(axis=0)-bp.max(axis=0))
            assert (separation[:2] >= 5.5).any(), (a,b,separation)
    assert (np.concatenate([p for _,p,_ in meshes]).max(axis=0)[:2] <= 214).all()
    destination=out/"K230-riser-print.3mf"
    write_3mf(destination,meshes)
    for name,points,triangles,net_volume in inspect_3mf(destination):
        assert points[:,2].min()==0
        assert abs(net_volume/volume(shapes[name])-1)<.005
        print(name,len(points),len(triangles),np.ptp(points,axis=0),round(net_volume,2),flush=True)


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("original",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument('--offset',type=float,default=0,help='Cross-rail offset of the upper seat in mm')
    parser.add_argument('--glue',action='store_true',help='Flat glue-on base and screw-free locating pockets')
    args=parser.parse_args()
    if not 0 <= args.offset <= 25:
        parser.error('--offset must be in [0, 25]')
    build(args.original,args.output,args.offset,args.glue)
