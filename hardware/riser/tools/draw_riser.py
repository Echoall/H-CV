from pathlib import Path
from tempfile import TemporaryDirectory
import json
from math import cos, sin, tan, radians

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from build_pla_riser import read_step, mesh_solid

ROOT=Path(__file__).resolve().parents[1]
FONT="C:/Windows/Fonts/msyh.ttc"
INK="#263947"
BLUE="#1b5d82"
GREEN="#166b58"
RED="#9d372c"
BG="#eef3f6"


def text(d, xy, label, size=17, fill=INK):
    d.text(xy,label,font=ImageFont.truetype(FONT,size),fill=fill)


def dimensions():
    im=Image.new("RGB",(1360,760),BG)
    draw=ImageDraw.Draw(im)
    text(draw,(25,18),"K230 原立柱增高件 · PLA 主块三视图",31)
    text(draw,(26,65),"尺寸单位 mm。视图来自 STEP，橙色引线指向安装界面。",17)
    with TemporaryDirectory() as t:
        p,faces=mesh_solid(read_step(ROOT/"models/riser-120.step"),Path(t)/"view.stl")
    mesh=p[faces]
    norm=np.cross(mesh[:,1]-mesh[:,0],mesh[:,2]-mesh[:,0])
    panels=[
        ("正视　沿 −Y 看",0,2,[(25,114,"总高 121.5"),(25,522,"承载面 +120")]),
        ("侧视　沿 +X 看",1,2,[(460,114,"宽 90"),(460,522,"偏置箱体 + 四角加强筋")]),
        ("俯视　沿 +Z 看",0,1,[(894,114,"外形 64 × 90"),(894,522,"定位座 20.4 × 70.4 × 深 1.5")]),
    ]
    for k,(name,ax1,ax2,labels) in enumerate(panels):
        left=21+k*434
        draw.rounded_rectangle((left,106,left+419,577),10,fill="white",outline="#b6c8d3",width=2)
        text(draw,(left+10,118),name,17)
        basis=np.eye(3)
        depth=np.cross(basis[ax1],basis[ax2])
        uv=mesh[:,:,[ax1,ax2]]
        center=(uv.reshape(-1,2).min(axis=0)+uv.reshape(-1,2).max(axis=0))/2
        def xy(a):
            c=(np.asarray(a)-center)*2.78
            c[...,1]*=-1
            return c+np.array([left+206,344])
        valid=(norm@depth)>0
        shade=np.clip(.78+.21*(norm@(.8*depth+.3*basis[ax2]))/np.maximum(1e-9,np.linalg.norm(norm,axis=1)),.55,1)
        order=np.argsort(mesh.mean(axis=1)@depth)
        for i in order:
            if valid[i]:
                draw.polygon([tuple(v) for v in xy(uv[i])],
                             fill=tuple(int(c*shade[i]) for c in (83,135,159)))
        if ax2==2:
            left_edge=(-13,-45)[k]
            a,b=xy([left_edge,0]),xy([left_edge,121.5])
            x=left+52
            for y in (a[1],b[1]):
                draw.line((x-7,y,x+20,y),fill=RED,width=2)
            draw.line((x,a[1],x,b[1]),fill=RED,width=2)
            text(draw,(x-24,(a[1]+b[1])/2+10),"121.5",14,RED)
        if k==2:
            a,b=xy((-10.2,35.2)),xy((10.2,-35.2))
            draw.rectangle((*a,*b),outline=RED,width=2)
            for x in (-4,4):
                for y in (-27.5,-12.5,12.5,27.5):
                    u,v=xy((x,y))
                    draw.ellipse((u-5.8,v-5.8,u+5.8,v+5.8),fill='white',outline=RED,width=2)
        for _,y,lab in labels:
            text(draw,(left+12, y+23 if y==114 else y),lab,15,RED)
    text(draw,(28,603),"上下各 8 个 M3 铜螺母座。孔中心 X=±4，Y=±12.5／±27.5，孔径 4.15、有效深 6.25。",19)
    text(draw,(28,638),"中段箱体 44 × 90，壁厚 ≥4.2，十字筋 3.6。四个内腔在侧放方向做 45° 收顶。",19)
    text(draw,(28,673),"5／10／15／20 mm 垫片可叠至 30 mm。公止口 20 × 70，母止口每侧预留 0.2 mm。",19)
    im.save(ROOT/"dimensions.png",optimize=True)


def coverage():
    im=Image.new("RGB",(1360,830),BG)
    draw=ImageDraw.Draw(im)
    text(draw,(25,17),"视场与摆杆包络 · 参考装配检查",30)
    text(draw,(25,62),"工作距离 283 mm，转轴在支撑台一端。立柱与摆杆原始 STEP 未配准，以下采用标明的假设。",17)
    box=(20,103,949,684)
    draw.rounded_rectangle(box,12,fill="white",outline="#b6c8d3",width=2)
    def xy(u,z): return (486+u*1.75,642-z*1.40)
    def segment(coords, color, width=3):
        draw.line([xy(*p) for p in coords],fill=color,width=width)
    text(draw,(36,116),"侧视（沿横向）　水平 FOV 55.6°",19)
    for z in (0,80,363):
        segment([(-185,z),(185,z)],"#d5dfe5",2)
    r=(363-80)*tan(radians(27.8))
    segment([(0,363),(-r,80)],BLUE)
    segment([(0,363),(r,80)],BLUE)
    segment([(0,363),(0,80)],"#8294a1",1)
    segment([(-135,80),(135,80)],"#795338",2)
    segment([(-135,75),(-135,85)],"#795338",3)
    segment([(135,75),(135,85)],"#795338",3)
    text(draw,(492,146),"镜头，约 Z=363",16,BLUE)
    text(draw,(222,555),"保护段 ±135 mm",16,"#795338")
    for angle,col,label_dx,label_dy in ((-15,RED,2,5),(0,GREEN,4,10),(15,RED,2,-25)):
        a=radians(angle)
        end=(-125+250*cos(a),80+250*sin(a))
        segment([(-125,80),end],col)
        x,y=xy(*end)
        text(draw,(x+label_dx,y+label_dy),f"{angle:+}°",15,col)
    x,y=xy(-125,80)
    draw.ellipse((x-4,y-4,x+4,y+4),fill="black")
    text(draw,(x-52,y+12),"假定转轴",15)
    text(draw,(40,632),"±15° 为演算样例。实际最大角度待测。红线在当前参考位置有间隙不足或超视场。",17,RED)

    draw.rounded_rectangle((972,103,1338,684),12,fill="white",outline="#b6c8d3",width=2)
    text(draw,(986,116),"正视（沿轨道）　纵向 FOV 约 33°",17)
    def uv(x,z):return (1158+x*1.30,642-z*1.35)
    q=(363-80)*tan(radians(16.5))
    draw.line([uv(-18-q,80),uv(-18,363),uv(-18+q,80)],fill=BLUE,width=3)
    draw.rectangle((*uv(-13,121.5),*uv(51,0)),outline="#b2c4ce",width=2)
    draw.rectangle((*uv(7,111),*uv(51,10)),fill="#a6bbc6")
    draw.rectangle((*uv(-10,345),*uv(10,120)),outline="#a64230",width=2)
    text(draw,(984,160),"光轴参考 X=−18",15,BLUE)
    text(draw,(1165,407),"立柱",15,RED)
    text(draw,(1165,515),"增高块",15)
    text(draw,(994,625),"框线仅示意投影；实物定位须复测。",14)
    text(draw,(29,720),"按 X=−18 计算，水平管–主块 12.56 mm，+5° 仅 4.39 mm，+10° 发生干涉。",20,RED)
    text(draw,(29,758),"这说明参考装配尚不满足 R5。原立柱的近侧还可能挡住管带边缘，R6 要配准后复核。",18,RED)
    im.save(ROOT/"clearance-check.png",optimize=True)


if __name__=="__main__":
    dimensions()
    coverage()
