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


def seat(z):
    return box(-10.2,10.2,-35.2,35.2,z,z+SEAT_DEPTH+1)


def chamber(x0,x1,y0,y1):
    # The pointed end closes at 45 degrees when +Y is on the print bed.
    hw=(x1-x0)/2
    polygon=BRepBuilderAPI_MakePolygon()
    for x,y in [(x0,y1),(x1,y1),(x1,y0+hw),((x0+x1)/2,y0),(x0,y0+hw)]:
        polygon.Add(gp_Pnt(x,y,10))
    polygon.Close()
    face=BRepBuilderAPI_MakeFace(polygon.Wire()).Face()
    return BRepPrimAPI_MakePrism(face,gp_Vec(0,0,101)).Shape()


def main_block():
    # The middle box is offset away from the rail; the two flanges keep the original datum.
    parts=[stock(0,10),stock(111,MAIN_RISE+SEAT_DEPTH),
           box(7,XMAX,-HALF_Y,HALF_Y,9,114)]
    for y1,y2 in [(-45,-38),(38,45)]:
        parts.extend([
            prism([(-12,9),(13,9),(13,49),(7,49)],y1,y2),
            prism([(-12,112),(13,112),(13,83),(7,83)],y1,y2),
        ])
    shape=fuse(parts)
    cuts=[seat(MAIN_RISE),
          *(cyl(M3_INSERT_PILOT/2,113.75,121,x,y) for x,y in BASE_HOLES),
          *(cyl(M3_INSERT_PILOT/2,-1,6.25,x,y) for x,y in BASE_HOLES),
          *(chamber(x0,x1,y0,y1)
            for x0,x1 in ((11.2,27.4),(31,46.8))
            for y0,y1 in ((-40.8,-1.8),(1.8,40.8)))]
    return remove(shape,cuts)


DIGITS = {"0":"abcdef","1":"bc","2":"abdeg","5":"afgcd"}
SEGMENTS = {
    "a":(.15,1.15,2.35,2.92), "b":(.85,1.40,1.40,2.70),
    "c":(.85,1.40,.25,1.55), "d":(.15,1.15,0,.57),
    "e":(0,.55,.25,1.55), "f":(0,.55,1.40,2.70), "g":(.15,1.15,1.18,1.75),
}


def shim(thickness):
    shape = fuse([stock(SEAT_DEPTH,thickness+SEAT_DEPTH),
                  box(-10,10,-35,35,0,SEAT_DEPTH+.1)])
    cuts = [seat(thickness), *(cyl(1.75,-1,thickness+SEAT_DEPTH+1,x,y) for x,y in BASE_HOLES)]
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


def verify_interfaces(stand, base, shims):
    contact = boolean(BRepAlgoAPI_Common,stand,box(-12,12,-1,3.001,-36,36))
    foot = transform(contact, xyz=(0,0,0),axis=(1,0,0),deg=90)
    assert volume(foot)>3000
    for total, path in [(0,[]),(5,[5]),(10,[10]),(15,[15]),(20,[20]),(25,[5,20]),(30,[10,20]),(30,[5,10,15])]:
        z = MAIN_RISE
        previous = base
        for size in path:
            current = transform(shims[size],(0,0,z))
            assert abs(volume(boolean(BRepAlgoAPI_Common, previous,current))) < 1e-5
            previous = current
            z += size
        assert abs(volume(boolean(BRepAlgoAPI_Common, previous, transform(foot,(0,0,z))))) < 1e-5
        assert z == MAIN_RISE+total
    for x,y in BASE_HOLES:
        bottom=cyl(1.5,-1,6,x,y)
        top=cyl(1.5,114,120.1,x,y)
        assert abs(volume(boolean(BRepAlgoAPI_Common,base,bottom))) < 1e-6
        assert abs(volume(boolean(BRepAlgoAPI_Common,base,top))) < 1e-6
    print("Verified source-foot fit, shim stacks from 0 to 30 mm, and both insert patterns",flush=True)


def build(original_path, out):
    out.mkdir(parents=True,exist_ok=True)
    base=main_block()
    spacers={size:shim(size) for size in SHIMS}
    verify_interfaces(read_step(original_path),base,spacers)
    shapes={"riser-120":base,**{f"shim-{n:02}":shape for n,shape in spacers.items()}}
    meshes=[]
    offsets=[(6,6),(76,6),(146,6),(76,102),(146,102)]
    with TemporaryDirectory() as scratch:
        for (key,shape),(x,y) in zip(shapes.items(),offsets):
            write_step(out/(key+".step"),shape)
            print_shape = transform(shape,axis=(1,0,0),deg=-90) if key=="riser-120" else shape
            p,t=mesh_solid(print_shape,Path(scratch)/"shape.stl")
            p += np.array([x,y,0])-p.min(axis=0)
            meshes.append((key,p,t))
    for i, (a,ap,_) in enumerate(meshes):
        for b,bp,_ in meshes[i+1:]:
            separation=np.maximum(bp.min(axis=0)-ap.max(axis=0),ap.min(axis=0)-bp.max(axis=0))
            assert (separation[:2] >= 5.5).any(), (a,b,separation)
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
    args=parser.parse_args()
    build(args.original,args.output)
