"""PDF geometry, footprint primitives and KiCad serialization."""
import json
import math
import os
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

import cv2
import numpy as np
import pymupdf as pdf


@dataclass
class Pad:
    x: float
    y: float
    w: float
    h: float
    shape: str = "rect"
    num: str = ""
    kind: str = "SMD"
    drill: float = 0.0  # millimetres
    angle: float = 0.0  # clockwise on the page
    paste: bool = True
    points: list = field(default_factory=list)  # normalized custom polygon
    windows_x: int = 1
    windows_y: int = 1
    web: float = .25  # millimetres between paste apertures
    drill_y: float | None = None  # None preserves round drills in version 1 projects
    hole_x: float = 0.0  # drill centre relative to copper centre, local axes, mm
    hole_y: float = 0.0

    @property
    def drill_height(self):
        return self.drill if self.drill_y is None else self.drill_y


def local_point(p, u, v):
    a = math.radians(p.angle)
    return (p.x + u * math.cos(a) - v * math.sin(a),
            p.y + u * math.sin(a) + v * math.cos(a))


def hole_outline(p, scale):
    x,y = local_point(p,p.hole_x/scale,p.hole_y/scale)
    return corners(Pad(x,y,p.drill/scale,p.drill_height/scale,"oval",angle=p.angle))


def check_hole(p, scale):
    dx,dy=p.drill,p.drill_height
    if min(dx,dy)<=0:
        raise ValueError("Размерите на отвора трябва да са положителни.")
    w,h=p.w*scale,p.h*scale
    if p.kind=="NPTH":
        required="circle" if dx==dy else "oval"
        if (p.shape!=required or abs(w-dx)>1e-5 or abs(h-dy)>1e-5 or p.hole_x or p.hole_y):
            raise ValueError("При NPTH външният контур съвпада с отвора.")
        return
    # A slot is a segment swept by a disk. Ensure the entire disk has copper
    # around it, including at rounded corners and around concave polygons.
    radius=min(dx,dy)/2
    sx,sy=dx/2-radius,dy/2-radius
    start=(p.hole_x-sx,p.hole_y-sy)
    end=(p.hole_x+sx,p.hole_y+sy)
    if p.shape=="custom":
        poly=np.array(p.points,dtype=np.float32)*[w,h]
        poly=poly.astype(np.float32)
        if not simple_polygon(poly.tolist()):
            raise ValueError("Невалиден многоъгълен контур.")
        clearance=min(cv2.pointPolygonTest(poly,pt,True) for pt in (start,end))
        a,b=np.array(start),np.array(end)
        ab=b-a
        length2=float(ab@ab)
        if length2:
            for c,d in zip(poly,np.roll(poly,-1,axis=0)):
                # Minimum segment distance occurs at an endpoint unless they intersect.
                t=max(0.,min(1.,float((c-a)@ab)/length2))
                clearance=min(clearance,float(np.linalg.norm(c-a-t*ab)))
                v=d-c
                cross=lambda u,v: float(u[0]*v[1]-u[1]*v[0])
                den=cross(ab,v)
                if abs(den)>1e-12 and 0<=cross(c-a,v)/den<=1 and 0<=cross(c-a,ab)/den<=1:
                    clearance=0
    else:
        rounding={"rect":0,"roundrect":.25,"oval":.5,"circle":.5}[p.shape]*min(w,h)
        def distance_to_edge(pt):
            qx=abs(pt[0])-w/2+rounding
            qy=abs(pt[1])-h/2+rounding
            return rounding-math.hypot(max(qx,0),max(qy,0))-min(max(qx,qy),0)
        clearance=min(distance_to_edge(start),distance_to_edge(end))
    if clearance<=radius+1e-6:
        raise ValueError(f"Отворът на {p.num} трябва да е изцяло в медта и да има меден пръстен.")


def atomic_write(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(data, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def similar(a, b):
    return (a.shape == b.shape and abs(a.w-b.w) <= max(.14, a.w*.075)
            and abs(a.h-b.h) <= max(.14, a.h*.075))


def same_position(a, b):
    return (math.hypot(a.x-b.x,a.y-b.y) < max(.15, min(a.w,a.h)*.14)
            and abs(a.w-b.w) < max(.25,.22*a.w)
            and abs(a.h-b.h) < max(.25,.22*a.h))


def simple_polygon(pts):
    def cross(a,b,c):
        return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    n=len(pts)
    if n<3 or len(set(map(tuple,pts)))!=n:return False
    for i in range(n):
        a,b=pts[i],pts[(i+1)%n]
        for j in range(i+2,n):
            if (j+1)%n==i:continue
            c,d=pts[j],pts[(j+1)%n]
            if (max(a[0],b[0])<min(c[0],d[0]) or max(c[0],d[0])<min(a[0],b[0])
                or max(a[1],b[1])<min(c[1],d[1]) or max(c[1],d[1])<min(a[1],b[1])):continue
            if cross(a,b,c)*cross(a,b,d)<=0 and cross(c,d,a)*cross(c,d,b)<=0:return False
    return bool(cv2.contourArea(np.float32(pts))>1.e-8)


def corners(p):
    if p.shape == "custom":
        pts = p.points
    elif p.shape == "circle":
        pts = [(math.cos(i*math.pi/24)/2,math.sin(i*math.pi/24)/2) for i in range(48)]
    elif p.shape in ("oval", "roundrect"):
        r = min(p.w,p.h) * (.5 if p.shape == "oval" else .25)
        pts = []
        for sx,sy,start in [(1,1,0),(-1,1,90),(-1,-1,180),(1,-1,270)]:
            for step in range(9):
                a = math.radians(start+step*90/8)
                pts.append(((sx*(p.w/2-r)+r*math.cos(a))/p.w,
                            (sy*(p.h/2-r)+r*math.sin(a))/p.h))
    else:
        pts = [(-.5,-.5),(.5,-.5),(.5,.5),(-.5,.5)]
    c,s = math.cos(math.radians(p.angle)),math.sin(math.radians(p.angle))
    return [(p.x+c*u*p.w-s*v*p.h,p.y+s*u*p.w+c*v*p.h) for u,v in pts]


def detect(page, region):
    """Prefer exact axis-aligned PDF rectangles; recover closed outlines from pixels."""
    box = pdf.Rect(region)
    found = []
    def add(x0,y0,x1,y1,shape):
        r = pdf.Rect(x0,y0,x1,y1)
        if r.width < .6 or r.height < .6 or not box.contains(r):
            return
        p = Pad((x0+x1)/2,(y0+y1)/2,r.width,r.height,shape)
        if not any(same_position(p,q) for q in found):
            found.append(p)
    horizontal_segments={}
    vertical_segments={}
    def key(a,b):return tuple(sorted((round(a,2),round(b,2))))
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] == "re":
                r = item[1] * page.rotation_matrix
                add(*r,"rect")
            elif item[0]=="l":
                a,b=(pt*page.rotation_matrix for pt in item[1:3])
                if box.contains(a) and box.contains(b):
                    if abs(a.y-b.y)<.015 and abs(a.x-b.x)>.6:
                        horizontal_segments.setdefault(key(a.x,b.x),set()).add(round((a.y+b.y)/2,2))
                    elif abs(a.x-b.x)<.015 and abs(a.y-b.y)>.6:
                        vertical_segments.setdefault(key(a.y,b.y),set()).add(round((a.x+b.x)/2,2))
        items = path["items"]
        if len(items) == 4 and all(i[0]=="c" for i in items):
            r = path["rect"] * page.rotation_matrix
            if r.width and abs(r.height/r.width-1)<.025:
                add(*r,"circle")
    for (l,r),ys in horizontal_segments.items():
        for top,bottom in zip(sorted(ys),sorted(ys)[1:]):
            sides=vertical_segments.get((top,bottom),set())
            if l in sides and r in sides:add(l,top,r,bottom,"rect")
    zoom = min(5, 2100/max(box.width, box.height))
    pix = page.get_pixmap(matrix=pdf.Matrix(zoom,zoom),clip=box,colorspace=pdf.csGRAY,alpha=False)
    img = np.frombuffer(pix.samples,dtype=np.uint8).reshape(pix.height,pix.width)
    _,binary = cv2.threshold(img,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
    # Dimension arrows and centre lines often touch a pad. Find parallel
    # straight sides before considering whole connected outlines.
    def line_runs(vertical):
        length=max(8,round(zoom*2))
        kernel=np.ones((length,1) if vertical else (1,length),np.uint8)
        mask=cv2.morphologyEx(binary,cv2.MORPH_OPEN,kernel)
        n,_,stats,centres=cv2.connectedComponentsWithStats(mask)
        lines=[]
        for i in range(1,n):
            x,y,w,h,area=stats[i]
            span,thick=(h,w) if vertical else (w,h)
            if span<3*thick or area/(span*thick)<.48:continue
            start=y if vertical else x
            pos=centres[i,0 if vertical else 1]
            lines.append((float(pos),int(start),int(start+span-1)))
        return sorted(lines)
    horizontal=line_runs(False)
    vertical=line_runs(True)
    # Bin matching ranges to avoid comparing all segments on a dense page.
    bins={}
    for y,l,r in horizontal:
        key=(round(l/5),round(r/5))
        for dl in (-1,0,1):
            for dr in (-1,0,1):
                for t,ll,rr in bins.get((key[0]+dl,key[1]+dr),[]):
                    if y-t<5 or abs(l-ll)>4 or abs(r-rr)>4:continue
                    sides=[]
                    for target in ((l+ll)/2,(r+rr)/2):
                        possible=[x for x,u,v in vertical if abs(x-target)<=4 and u<=t+4 and v>=y-4]
                        if possible:sides.append(min(possible,key=lambda x:abs(x-target)))
                    if len(sides)==2:
                        add((pix.x+sides[0]+.5)/zoom,(pix.y+t+.5)/zoom,
                            (pix.x+sides[1]+.5)/zoom,(pix.y+y+.5)/zoom,"rect")
        bins.setdefault(key,[]).append((y,l,r))
    contours,_ = cv2.findContours(binary,cv2.RETR_LIST,cv2.CHAIN_APPROX_SIMPLE)
    for contour in sorted(contours,key=cv2.contourArea,reverse=True):
        x,y,w,h = cv2.boundingRect(contour)
        if min(w,h)<5 or x<=0 or y<=0 or x+w>=pix.width or y+h>=pix.height:
            continue
        area = cv2.contourArea(contour)
        extent = area/max(1,(w-1)*(h-1))
        poly = cv2.approxPolyDP(contour,.025*cv2.arcLength(contour,True),True)
        if extent>.88 and len(poly) in (4,5,6):
            shape = "rect"
        elif .68<extent<.86 and .92<w/h<1.09 and len(poly)>=6:
            shape="circle"
            w=h=(w+h)/2
        elif .72<extent<1 and len(poly)>=6 and cv2.isContourConvex(poly):
            shape="oval"
        else:
            continue
        add((pix.x+x)/zoom,(pix.y+y)/zoom,(pix.x+x+w)/zoom,(pix.y+y+h)/zoom,shape)
    return found


def clusters(values, tolerance):
    groups=[]
    for v in sorted(values):
        if not groups or abs(v-sum(groups[-1])/len(groups[-1]))>tolerance:
            groups.append([])
        groups[-1].append(v)
    return [sum(g)/len(g) for g in groups]


def numbering(group, seed, order, start=1):
    xs = clusters([p.x for p in group],min(p.w for p in group)*.35)
    ys = clusters([p.y for p in group],min(p.h for p in group)*.35)
    if abs(seed.x-xs[-1])<abs(seed.x-xs[0]): xs.reverse()
    if abs(seed.y-ys[-1])<abs(seed.y-ys[0]): ys.reverse()
    def rc(p):
        return (min(range(len(ys)),key=lambda i:abs(ys[i]-p.y)),
                min(range(len(xs)),key=lambda i:abs(xs[i]-p.x)))
    if order=="BGA":
        letters="ABCDEFGHJKLMNPRTUVWY"
        def row_name(i):
            name=""
            while i>=0:
                name=letters[i%len(letters)]+name
                i=i//len(letters)-1
            return name
        return [row_name(rc(p)[0])+str(start+rc(p)[1]) for p in group]
    if order in ("CCW","CW"):
        cx,cy=(min(xs)+max(xs))/2,(min(ys)+max(ys))/2
        seq=sorted(group,key=lambda p:math.atan2(p.y-cy,p.x-cx),reverse=order=="CCW")
    else:
        seq=sorted(group,key=lambda p:rc(p) if order=="rows" else rc(p)[::-1])
    idx=seq.index(seed)
    seq=seq[idx:]+seq[:idx]
    labels={id(p):str(start+i) for i,p in enumerate(seq)}
    return [labels[id(p)] for p in group]


def f(v):
    return f"{v:.6f}".rstrip("0").rstrip(".") if abs(v)>=.0000005 else "0"


def quote(s):
    return json.dumps(str(s),ensure_ascii=False)

def body_points(body):
    if not body:return []
    if isinstance(body[0],(int,float)):
        l,t,r,b=body
        return [(l,t),(r,t),(r,b),(l,b)]
    return list(body)

def footprint(name,pads,scale,body=None,origin=None,mirror=False,turn=0):
    if not pads or not math.isfinite(scale) or scale<=0:
        raise ValueError("Нужни са площадки и зададен мащаб.")
    if not name.strip() or any(ord(c)<32 for c in name):
        raise ValueError("Невалидно име на отпечатъка.")
    outline=body_points(body)
    rectangular=bool(body and isinstance(body[0],(int,float)))
    if outline and not simple_polygon(outline):
        raise ValueError("Контурът на корпуса трябва да е прост затворен многоъгълник.")
    if turn:
        angle=-turn if mirror else turn
        c,s=round(math.cos(math.radians(angle))),round(math.sin(math.radians(angle)))
        def rotate(x,y):return c*x-s*y,s*x+c*y
        pads=[replace(p,x=rotate(p.x,p.y)[0],y=rotate(p.x,p.y)[1],angle=p.angle+angle) for p in pads]
        if origin:origin=rotate(*origin)
        outline=[rotate(x,y) for x,y in outline]
    for p in pads:
        if not all(math.isfinite(v) for v in [p.x,p.y,p.w,p.h,p.angle,p.drill,p.drill_height,p.hole_x,p.hole_y]) or min(p.w,p.h)<=0:
            raise ValueError("Невалиден размер или координата.")
        if p.kind not in ("SMD","EP","THT","NPTH") or p.shape not in ("rect","roundrect","circle","oval","custom"):
            raise ValueError("Непозната форма или тип.")
        if p.kind!="NPTH" and (not p.num.strip() or any(ord(c)<32 for c in p.num)):
            raise ValueError("Всяка електрическа площадка трябва да има номер от символа.")
        if p.kind in ("THT","NPTH"):
            check_hole(p,scale)
        if p.shape=="circle" and abs(p.w-p.h)*scale>.00001:
            raise ValueError("Кръглата площадка трябва да има равни размери.")
        if p.kind=="EP" and p.paste:
            if not (1<=p.windows_x<=30 and 1<=p.windows_y<=30 and math.isfinite(p.web) and p.web>=0):
                raise ValueError("Провери решетката за паста (1 до 30 прозореца по ос).")
            if p.windows_x*p.windows_y>1 and (p.shape!="rect" or p.web<=0 or
                p.w*scale<=(p.windows_x-1)*p.web or p.h*scale<=(p.windows_y-1)*p.web):
                raise ValueError("Разделената паста изисква правоъгълен EP и положителни прозорци и междина.")
    pts=[v for p in pads for v in corners(p)]
    pts.extend(outline)
    xx,yy=zip(*pts)
    ox,oy=origin or ((min(xx)+max(xx))/2,(min(yy)+max(yy))/2)
    def xy(x,y):
        return (x-ox)*scale*(-1 if mirror else 1),(y-oy)*scale
    def pos(x,y):
        a,b=xy(x,y)
        return f"{f(a)} {f(b)}"
    left,top=xy(min(xx),min(yy))
    right,bottom=xy(max(xx),max(yy))
    left,right=sorted([left,right])
    out=[f'(footprint {quote(name)} (version 20240108) (generator "padstudio") (layer "F.Cu")',
         f'  (fp_text reference "REF**" (at 0 {f(top-1.4)}) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))',
         f'  (fp_text value {quote(name)} (at 0 {f(bottom+1.4)}) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))',
         f'  (fp_rect (start {f(left-.25)} {f(top-.25)}) (end {f(right+.25)} {f(bottom+.25)}) (stroke (width 0.05) (type default)) (fill none) (layer "F.CrtYd"))']
    if rectangular:
        out.append(f'  (fp_rect (start {pos(*outline[0])}) (end {pos(*outline[2])}) (stroke (width 0.1) (type default)) (fill none) (layer "F.Fab"))')
    elif outline:
        coords=" ".join(f"(xy {pos(*pt)})" for pt in outline)
        out.append(f'  (fp_poly (pts {coords}) (stroke (width 0.1) (type default)) (fill none) (layer "F.Fab"))')
    for p in pads:
        kind={"THT":"thru_hole","NPTH":"np_thru_hole"}.get(p.kind,"smd")
        split=p.kind=="EP" and p.paste and p.windows_x*p.windows_y>1
        layers='"*.Cu" "*.Mask"' if kind!="smd" else '"F.Cu" "F.Mask"'+(' "F.Paste"' if p.paste and not split else '')
        drill=""
        size=f"{f(p.w*scale)} {f(p.h*scale)}"
        extra=" (roundrect_rratio 0.25)" if p.shape=="roundrect" else ""
        x,y=p.x,p.y
        if kind!="smd":
            x,y=local_point(p,p.hole_x/scale,p.hole_y/scale)
            dims=f(p.drill) if p.drill==p.drill_height else f"oval {f(p.drill)} {f(p.drill_height)}"
            offset=""
            if (p.hole_x or p.hole_y) and p.shape!="custom":
                offset=f" (offset {f(p.hole_x if mirror else -p.hole_x)} {f(-p.hole_y)})"
            drill=f" (drill {dims}{offset})"
        if p.shape=="custom":
            # Place the circular anchor wholly inside the polygon, including concave outlines.
            poly=np.array(p.points,dtype=np.float32)
            if len(poly)<3 or not np.isfinite(poly).all(): raise ValueError("Невалиден многоъгълник.")
            polygon=poly*np.float32([p.w,p.h])
            if kind=="thru_hole":
                u,v=p.hole_x/scale,p.hole_y/scale
                dist=min(p.drill,p.drill_height)/scale
            else:
                samples=[(float(u*p.w),float(v*p.h)) for u in np.linspace(-.48,.48,31) for v in np.linspace(-.48,.48,31)]
                dist,(u,v)=max((cv2.pointPolygonTest(polygon,a,True),a) for a in samples)
                if dist<=0:raise ValueError("Провери контура на многоъгълната площадка.")
            x,y=local_point(p,u,v)
            size=f"{f(dist*scale)} {f(dist*scale)}"
            coords=" ".join(f"(xy {f((px-u)*scale*(-1 if mirror else 1))} {f((py-v)*scale)})" for px,py in polygon)
            extra=f" (options (clearance outline) (anchor circle)) (primitives (gr_poly (pts {coords}) (width 0) (fill yes)))"
        angle=p.angle if mirror else -p.angle
        out.append(f'  (pad {quote("" if p.kind=="NPTH" else p.num)} {kind} {p.shape} (at {pos(x,y)} {f(angle)}) (size {size}){drill} (layers {layers}){extra})')
        if split:
            w=(p.w*scale-(p.windows_x-1)*p.web)/p.windows_x
            h=(p.h*scale-(p.windows_y-1)*p.web)/p.windows_y
            c,s=math.cos(math.radians(p.angle)),math.sin(math.radians(p.angle))
            for row in range(p.windows_y):
                for col in range(p.windows_x):
                    u=(col-(p.windows_x-1)/2)*(w+p.web)/scale
                    v=(row-(p.windows_y-1)/2)*(h+p.web)/scale
                    xy_pad=pos(p.x+c*u-s*v,p.y+s*u+c*v)
                    out.append(f'  (pad "" smd rect (at {xy_pad} {f(angle)}) (size {f(w)} {f(h)}) (layers "F.Paste"))')
    return "\n".join(out+[')',''])
