"""Find paired obrounds from PDF line and Bézier segments, in page coordinates."""
import math
from collections import defaultdict
from dataclasses import dataclass
import pymupdf as pdf
from geometry import Pad


@dataclass
class Slot:
    outer: Pad
    inner: Pad

    def matches(self, other):
        diff=abs((self.outer.angle-other.outer.angle+90)%180-90)
        dims=lambda s:(s.outer.w,s.outer.h,s.inner.w,s.inner.h)
        return diff<1 and all(abs(a-b)<=max(.025,a*.005) for a,b in zip(dims(self),dims(other)))


def paired_slots(page,region):
    box=pdf.Rect(region)
    arcs=defaultdict(list)
    sides=set()
    def key(pt):
        pt=pt*page.rotation_matrix
        return (round(pt.x,2),round(pt.y,2))
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0] not in ("l","c"):continue
            a,b=key(item[1]),key(item[-1])
            if a==b or not box.contains(pdf.Point(a)) or not box.contains(pdf.Point(b)):continue
            if item[0]=="l":
                sides.add(tuple(sorted((a,b))))
                continue
            c,d=key(item[2]),key(item[3])
            mid=tuple((a[i]+3*c[i]+3*d[i]+b[i])/8 for i in range(2))
            arcs[a].append((b,mid))
            arcs[b].append((a,mid))

    def caps(start):
        # A semicircular end may consist of several adjacent Béziers.
        paths={}
        stack=[(start,[start],[])]
        while stack:
            cur,vertices,samples=stack.pop()
            if len(vertices)>8:continue
            for dest,mid in arcs[cur]:
                if dest in vertices:continue
                trace=samples+[mid,dest]
                paths[dest]=trace
                stack.append((dest,vertices+[dest],trace))
        return paths

    outlines=[]
    for a,b in sorted(sides):
        if a not in arcs or b not in arcs:continue
        length=math.dist(a,b)
        if length<.1:continue
        ux,uy=(b[0]-a[0])/length,(b[1]-a[1])/length
        at_b=caps(b)
        for c,first in caps(a).items():
            shift=(c[0]-a[0],c[1]-a[1])
            if abs(shift[0]*ux+shift[1]*uy)>.06:continue
            d=min(at_b,key=lambda pt:math.dist(pt,(b[0]+shift[0],b[1]+shift[1])),default=None)
            if d is None or tuple(sorted((c,d))) not in sides or (a,b)>=tuple(sorted((c,d))):continue
            if math.dist((b[0]+shift[0],b[1]+shift[1]),d)>.06:continue
            radius=math.dist(a,c)/2
            if radius<.25:continue
            def is_cap(p,q,trace,sign):
                ctr=((p[0]+q[0])/2,(p[1]+q[1])/2)
                tol=max(.035,radius*.035)
                return (all(abs(math.dist(pt,ctr)-radius)<tol for pt in trace) and
                        max(sign*((x-ctr[0])*ux+(y-ctr[1])*uy) for x,y in trace)>.9*radius)
            if not (is_cap(a,c,first,-1) and is_cap(b,d,at_b[d],1)):continue
            angle=(math.degrees(math.atan2(uy,ux))-90+90)%180-90
            w,h=2*radius,length+2*radius
            if abs(angle)>45:
                w,h=h,w
                angle=angle-90 if angle>0 else angle+90
            outlines.append(Pad((a[0]+d[0])/2,(a[1]+d[1])/2,w,h,"oval",angle=angle))
    result=[]
    for outer in outlines:
        inside=[p for p in outlines if p.w<outer.w-.05 and p.h<outer.h-.05
                and abs(p.angle-outer.angle)<.5 and math.dist((p.x,p.y),(outer.x,outer.y))<max(.04,min(p.w,p.h)*.01)]
        if len(inside)==1:result.append(Slot(outer,inside[0]))
    return result
