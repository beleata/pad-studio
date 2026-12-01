"""Fit the top-view pad pattern to observed PDF centres and register dashed outlines."""
import math
from statistics import median
import re
import pymupdf as pdf
from pattern import positions


def register(spec, views):
    features=[(p["x"],p["y"],*g["size"],g["shape"],g["kind"],g.get("drill"))
              for g in spec["groups"] for p in positions(g) if not g.get("angle",0)]
    if not 3<=len(features)<=256:
        return []
    answers=[]
    for (page,box),(rects,shapes,slots) in views.items():
        if not rects or page not in spec["pages"]:
            continue
        compatible=[]
        for x,y,w,h,shape,kind,drill in features:
            if kind=="THT" and shape=="oval" and slots:
                options=[s.outer for s in slots if abs(s.inner.w/s.outer.w-drill[0]/w)<.04 and
                         abs(s.inner.h/s.outer.h-drill[1]/h)<.04]
            else:
                options=[s for s in shapes if s.shape==shape]
            compatible.append([s for s in options if abs(math.log((s.w/s.h)/(w/h)))<.07])
        if any(not opts for opts in compatible):
            continue
        seeds={}
        for i,f in enumerate(features):
            seeds.setdefault(tuple(f[2:6]),i)
        hypotheses=[(features[i],a) for i in seeds.values() for a in compatible[i][:60]]
        for source,anchor in hypotheses:
            x,y,w,h,*_=source
            scale=(w/anchor.w+h/anchor.h)/2
            pairs=[]
            inliers=[]
            for f,options in zip(features,compatible):
                matches=[s for s in options if abs(s.w*scale-f[2])<.055 and abs(s.h*scale-f[3])<.055]
                if not matches:
                    break
                def residual(s):
                    return math.hypot((s.x-anchor.x)*scale+x-f[0],(s.y-anchor.y)*scale+y-f[1])
                match=min(matches,key=residual)
                if residual(match)>1.25:
                    break
                pairs.append((match.x,match.y,f[0],f[1]))
                if residual(match)<=.06:
                    inliers.append(pairs[-1])
            if len(pairs)!=len(features) or len({p[:2] for p in pairs})!=len(pairs):
                continue
            if len(inliers)<max(3,len(features)*.72):
                continue
            mx,my,ux,uy=[sum(v)/len(v) for v in zip(*inliers)]
            variance=sum((px-mx)**2+(py-my)**2 for px,py,_,_ in inliers)
            if variance<1:
                continue
            scale=sum((px-mx)*(xx-ux)+(py-my)*(yy-uy) for px,py,xx,yy in inliers)/variance
            sample=inliers[::max(1,len(inliers)//32)]
            scales=[(a[axis+2]-b[axis+2])/(a[axis]-b[axis])
                    for i,a in enumerate(sample) for b in sample[:i] for axis in (0,1)
                    if abs(a[axis+2]-b[axis+2])>.8 and abs(a[axis]-b[axis])>.1]
            if scales:
                robust=median(scales)
                if abs(robust-scale)<.01*scale:
                    scale=robust
                    mx=my=0
                    ux=median(xx-px*scale for px,py,xx,yy in inliers)
                    uy=median(yy-py*scale for px,py,xx,yy in inliers)
            def mm(px,py):
                return ((px-mx)*scale+ux,(py-my)*scale+uy)
            error=max(math.dist(mm(px,py),(xx,yy)) for px,py,xx,yy in inliers)
            if error>.025:
                continue
            mismatches=[{"proposed_center":[xx,yy],"measured_center":[round(v,3) for v in mm(px,py)],"kind":f[5]}
                        for (px,py,xx,yy),f in zip(pairs,features) if math.dist(mm(px,py),(xx,yy))>.06]
            spanx=max(f[0] for f in features)-min(f[0] for f in features)
            spany=max(f[1] for f in features)-min(f[1] for f in features)
            for l,t,r,b in rects:
                left,top=mm(l,t)
                right,bottom=mm(r,b)
                if right-left<max(.2,spanx*.5) or bottom-top<max(.2,spany*.5):
                    continue
                bounds=[round(v,3) for v in (left,top,right,bottom)]
                if not any(a["page"]==page and math.dist(a["box_mm"],bounds)<.02 for a in answers):
                    vector_slots=[]
                    for (px,py,xx,yy),f in zip(pairs,features):
                        if f[5]=="THT" and any(math.dist((px,py),(s.outer.x,s.outer.y))<.001 for s in slots):
                            vector_slots.append({"at":[xx,yy],"measured":[round(v,3) for v in mm(px,py)]})
                    answers.append({"page":page,"box_mm":bounds,"width_mm":round(right-left,3),
                                    "height_mm":round(bottom-top,3),"matched_physical_lands":len(inliers),"mismatches":mismatches,
                                    "mm_per_point":scale,"zero_pt":[mx-ux/scale,my-uy/scale],"vector_slots":vector_slots,
                                    "max_center_residual_mm":round(error,4)})
            break
    return answers[:12]


def source_checks(spec,drawing,report):
    results=register(spec,drawing.views)
    if not results:
        for item in report["inspections"]:
            if not item.get("measure") or item["page"] not in spec["pages"] or not item.get("box"):
                continue
            box=pdf.Rect(item["box"])+(-30,-30,30,30)
            drawing.inspect(item["page"],list(box),True)
            results=register(spec,drawing.views)
            if results:
                break
    for r in results:
        r["shared_labels"]=[]
        page=drawing.doc[r["page"]-1]
        words=[]
        for *coords,word,block,line,index in page.get_text("words"):
            b=pdf.Rect(coords)*page.rotation_matrix
            words.append((word,(b.x0+b.x1)/2,(b.y0+b.y1)/2))
        ox,oy=r["zero_pt"]
        scale=r["mm_per_point"]
        for g in spec["groups"]:
            if not g.get("split_axis") or g.get("angle",0):
                continue
            for p in positions(g):
                ids=p["pin"].split("|")
                if len(ids)<2:
                    continue
                cx,cy=ox+p["x"]/scale,oy+p["y"]/scale
                points=[]
                for pin in ids:
                    locs=[(x,y) for word,x,y in words if word==pin and math.dist((cx,cy),(x,y))*scale<3]
                    if len(locs)!=1:
                        break
                    points.append(locs[0])
                if len(points)!=len(ids):
                    continue
                dx,dy=(points[-1][i]-points[0][i] for i in (0,1))
                if max(abs(dx),abs(dy))<4*max(.3,min(abs(dx),abs(dy))):
                    continue
                axis="x" if abs(dx)>abs(dy) else "y"
                r["shared_labels"].append({"pin":p["pin"],"axis":axis,
                    "increasing_order":sorted(ids,key=lambda pin:points[ids.index(pin)][axis=="y"])})
    return results
