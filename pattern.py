import math
import re
from dataclasses import replace

import pyclipper

from geometry import Pad, corners, footprint, local_point, simple_polygon


def obj(properties, required=()):
    return {"type":"object","properties":properties,"required":list(required),"additionalProperties":False}


def array(item, size=None):
    a = {"type":"array","items":item}
    if size is not None:
        a.update(minItems=size,maxItems=size)
    return a


def enum(*choices):
    return {"type":"string","enum":list(choices)}


S, N, I, B = ({"type":t} for t in ("string","number","integer","boolean"))
XY = array(N,2)
BOX = array(N,4)
PLACEMENT = obj({"pin":S,"x":N,"y":N}, ["pin","x","y"])
GROUP = obj({"kind":enum("SMD","EP","THT","NPTH"),"shape":enum("rect","roundrect","circle","oval","custom"),
             "size":XY,"placements":array(PLACEMENT),"angle":N,"drill":XY,"hole_offset":XY,
             "rows":array(obj({"origin":XY,"step":XY,"pins":array(S)},["origin","step","pins"])),
             "paste":B,"paste_grid":array(I,2),"paste_web":N,"polygon_mm":array(XY),
             "split_axis":enum("x","y"),"evidence":S},
            ["kind","shape","size","evidence"])
SPEC = obj({"name":S,"pages":array(I),"datum":S,"group_count_check":S,"notes":array(S),
            "body_box":BOX,"body_polygon":array(XY),"groups":array(GROUP)},
           ["name","pages","datum","group_count_check","groups","notes"])


def number(v, limit=5000):
    if type(v) not in (int,float) or not math.isfinite(v) or abs(v)>limit:
        raise ValueError("Invalid dimensional value.")
    return float(v)


def validate(value, schema, where="arguments"):
    kind = schema["type"]
    allowed = {"object":(dict,), "array":(list,), "number":(int,float), "integer":(int,),
               "boolean":(bool,), "string":(str,)}
    if type(value) not in allowed[kind] or ("enum" in schema and value not in schema["enum"]):
        raise ValueError(f"{where}: unexpected type or value.")
    if kind=="object":
        extra = set(value)-schema["properties"].keys()
        missing = set(schema["required"])-value.keys()
        if extra or missing:
            raise ValueError(f"{where}: unknown {sorted(extra)}, missing {sorted(missing)}.")
        for key,entry in value.items():
            validate(entry,schema["properties"][key],where+"."+key)
    if kind=="array":
        if not schema.get("minItems",0)<=len(value)<=schema.get("maxItems",6000):
            raise ValueError(f"{where}: invalid array length.")
        for index,entry in enumerate(value):
            validate(entry,schema["items"],f"{where}[{index}]")
    if kind=="number":
        number(value)


def pair(vals):
    if len(vals)!=2:
        raise ValueError("Expected two dimensions.")
    return tuple(number(v) for v in vals)


def polygon(points):
    pts = [pair(point) for point in points]
    if not 3<=len(pts)<=512 or not simple_polygon(pts):
        raise ValueError("Invalid polygon.")
    return pts


def positions(group):
    yield from group.get("placements",[])
    for row in group.get("rows",[]):
        x,y = pair(row["origin"])
        sx,sy = pair(row["step"])
        for index,pin in enumerate(row["pins"]):
            if pin!="~":
                yield {"pin":pin,"x":x+index*sx,"y":y+index*sy}


def check_overlaps(pads):
    # Sweep by left edge. Adjacent pins of a shared rectangular land may touch.
    # Clipper uses integer geometry. KiCad coordinates are resolved to nanometres.
    units = 1_000_000
    prepared = []
    for pad in pads:
        poly = [(round(x*units),round(y*units)) for x,y in corners(pad)]
        xs,ys=zip(*poly)
        prepared.append((min(xs),max(xs),min(ys),max(ys),pad,poly))
    active = []
    for left,right,top,bottom,p,poly in sorted(prepared,key=lambda item:item[0]):
        active = [entry for entry in active if entry[0]>left]
        for _,upper,lower,q,other in active:
            if p.num and p.num==q.num:
                continue
            if min(bottom,lower)<=max(top,upper):
                continue
            clip = pyclipper.Pyclipper()
            clip.AddPath(poly,pyclipper.PT_SUBJECT,True)
            clip.AddPath(other,pyclipper.PT_CLIP,True)
            overlap = clip.Execute(pyclipper.CT_INTERSECTION)
            if sum(abs(pyclipper.Area(path)) for path in overlap)>1.e-7*units**2:
                raise ValueError(f"Overlapping copper or holes at {p.num!r} and {q.num!r}.")
        active.append((right,top,bottom,p,poly))


def compile_pattern(spec, inspected):
    validate(spec,SPEC)
    name = spec["name"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,100}", name) or name.endswith(".") or name.upper().split(".")[0] in {
        "CON","PRN","AUX","NUL",*(f"COM{i}" for i in range(1,10)),*(f"LPT{i}" for i in range(1,10))}:
        raise ValueError("Use a portable ASCII KiCad name.")
    if not spec["pages"] or not set(spec["pages"])<=inspected:
        raise ValueError("Inspect every cited drawing page with inspect_region first.")
    if not spec["datum"].strip() or not spec["group_count_check"].strip():
        raise ValueError("Explain datum and physical count.")
    box = spec.get("body_box")
    outline = spec.get("body_polygon")
    if box and outline:
        raise ValueError("Specify only one F.Fab body.")
    body = polygon(outline) if outline else None
    if box:
        if len(box)!=4:
            raise ValueError("Expected four body coordinates.")
        l,t,r,b = [number(v) for v in box]
        if r<=l or b<=t:
            raise ValueError("Reversed body bounds.")
        body = [l,t,r,b]
    pads = []
    for group in spec["groups"]:
        w,h = pair(group["size"])
        if min(w,h)<=0 or not (group.get("placements") or group.get("rows")) or not group["evidence"].strip():
            raise ValueError("Every group needs dimensions, placements and drawing evidence.")
        kind,shape = group["kind"],group["shape"]
        drilled = kind in ("THT","NPTH")
        if drilled!=("drill" in group) or (not drilled and "hole_offset" in group):
            raise ValueError("Specify drills only for through-hole pads.")
        dx,dy = pair(group.get("drill",(0,0)))
        ox,oy = pair(group.get("hole_offset",(0,0)))
        gx,gy = group.get("paste_grid",(1,1))
        if type(gx)!=int or type(gy)!=int or (kind!="EP" and (gx,gy)!=(1,1)):
            raise ValueError("Paste grids require an exposed pad.")
        points = []
        if shape=="custom":
            points = [(x/w,y/h) for x,y in polygon(group["polygon_mm"])]
            if any(abs(x)>.5001 or abs(y)>.5001 for x,y in points):
                raise ValueError("Custom polygon exceeds the declared size.")
        elif "polygon_mm" in group:
            raise ValueError("Set shape custom for a polygon.")
        before = len(pads)
        for place in positions(group):
            ids = place["pin"].split("|")
            if any(len(pin)>64 or pin!=pin.strip() or any(ord(c)<32 for c in pin) for pin in ids):
                raise ValueError("Invalid pin label.")
            if kind=="NPTH" and ids!=[""]:
                raise ValueError("NPTH has no pin.")
            x,y = pair([place["x"],place["y"]])
            base = Pad(x,y,w,h,shape,ids[0],kind,dx,number(group.get("angle",0)),group.get("paste",not drilled),
                       points,gx,gy,number(group.get("paste_web",.25)),dy,ox,oy)
            if len(ids)==1:
                pads.append(base)
            else:
                if kind!="SMD" or shape!="rect" or "split_axis" not in group or len(set(ids))!=len(ids):
                    raise ValueError("Shared pins need a rectangular SMD land and an explicit split axis.")
                horizontal = group["split_axis"]=="x"
                for i,pin in enumerate(ids):
                    fraction=(i+.5)/len(ids)-.5
                    px,py=local_point(base,w*fraction if horizontal else 0,0 if horizontal else h*fraction)
                    pads.append(replace(base,x=px,y=py,w=w/len(ids) if horizontal else w,
                                        h=h if horizontal else h/len(ids),num=pin))
            if len(pads)>6000:
                raise ValueError("Too many pads.")
        if len(pads)==before:
            raise ValueError("No populated positions in this group.")
    data = footprint(name,pads,1,body=body,origin=(0,0))
    check_overlaps(pads)
    return data,pads
