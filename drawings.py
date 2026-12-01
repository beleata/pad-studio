import base64
import io
import json
import math
import re
from collections import Counter, defaultdict

import pymupdf as pdf
from PIL import Image, ImageDraw, ImageFont

from geometry import detect
from slots import paired_slots


def text_item(value):
    return {"type": "input_text", "text": value}


def preview(page, box, extent):
    zoom = min(7, extent / max(box.width, box.height))
    pix = page.get_pixmap(matrix=pdf.Matrix(zoom, zoom), clip=box, colorspace=pdf.csRGB, alpha=False)
    artwork = Image.frombytes("RGB",(pix.width,pix.height),pix.samples)
    margin = 30
    canvas = Image.new("RGB",(pix.width+margin,pix.height+margin),"white")
    canvas.paste(artwork,(margin,margin))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=13)
    def ticks(low,high):
        steps = (1,2,5,10,20,25,50,100,200,500,1000)
        delta = next((v for v in steps if v*zoom>=64),1000)
        return range(math.ceil(low/delta)*delta,math.floor(high/delta)*delta+1,delta)
    ink = "#305b80"
    for x in ticks(box.x0,box.x1):
        px = margin+x*zoom-pix.x
        draw.line((px,margin-6,px,margin-1),fill=ink)
        draw.text((px,margin-8),str(x),fill=ink,font=font,anchor="mb")
    for y in ticks(box.y0,box.y1):
        py = margin+y*zoom-pix.y
        draw.line((margin-4,py,margin-1,py),fill=ink)
        draw.text((margin-5,py),str(y),fill=ink,font=font,anchor="rm")
    encoded = io.BytesIO()
    canvas.save(encoded,format="JPEG",quality=88)
    jpg = encoded.getvalue()
    return {"type": "input_image", "detail": "high",
            "image_url": "data:image/jpeg;base64," + base64.b64encode(jpg).decode("ascii")}


KEYWORDS = re.compile(r"recommended\s+(?:pcb|land|pad|mount|solder)|land\s+pattern|board\s+layout|"
                      r"pcb\s+(?:layout|footprint)|solder\s+footprint|package\s+outline|pin\s+assignment", re.I)


def segmented_boxes(page, area):
    """Recover rectangular outline candidates drawn as a collection of separate dashes."""
    horiz,vert = defaultdict(list),defaultdict(list)
    for path in page.get_drawings():
        for item in path["items"]:
            if item[0]!="l":
                continue
            a,b = (point*page.rotation_matrix for point in item[1:3])
            if not (area.contains(a) and area.contains(b)):
                continue
            if abs(a.y-b.y)<.015 and abs(a.x-b.x)>.1:
                horiz[round((a.y+b.y)/2,1)].append(sorted([a.x,b.x]))
            elif abs(a.x-b.x)<.015 and abs(a.y-b.y)>.1:
                vert[round((a.x+b.x)/2,1)].append(sorted([a.y,b.y]))
    def spans(lines):
        merged=[]
        for coord,segs in lines.items():
            if len(segs)<3:
                continue
            start,end=sorted(segs)[0]
            gap_limit=max(3,min(18,max(b-a for a,b in segs)))
            covered=end-start
            count=1
            for a,b in sorted(segs)[1:]:
                if a-end>gap_limit:
                    if count>=3 and covered>.2*(end-start):
                        merged.append((coord,start,end))
                    start,end,covered,count=a,b,b-a,1
                else:
                    covered+=max(0,b-max(end,a))
                    end=max(end,b)
                    count+=1
            if count>=3 and covered>.2*(end-start):
                merged.append((coord,start,end))
        return merged
    hs=spans(horiz)
    vs=sorted(spans(vert))
    boxes=set()
    for i,(l,t,b) in enumerate(vs):
        for r,t2,b2 in vs[i+1:]:
            if abs(t-t2)>.35 or abs(b-b2)>.35 or r-l<4:
                continue
            if all(any(abs(y-yy)<.35 and a<=l+.35 and e>=r-.35 for y,a,e in hs) for yy in (t,b)):
                boxes.add((l,round(t,2),r,round(b,2)))
    return sorted(boxes,key=lambda box:-(box[2]-box[0])*(box[3]-box[1]))[:20]


class Drawing:
    def __init__(self, path):
        self.doc = pdf.open(stream=path,filetype="pdf") if isinstance(path,bytes) else pdf.open(path)
        if self.doc.needs_pass or not self.doc.is_pdf or not len(self.doc):
            raise ValueError("Нужен е четим PDF без парола.")
        self.texts = [page.get_text() for page in self.doc]
        self.inspected = set()
        self.views = {}

    def overview(self, filename, variant):
        ranked = sorted(range(len(self.doc)), key=lambda i: -len(KEYWORDS.findall(self.texts[i])))
        chosen = list(dict.fromkeys([ranked[0], 0, len(self.doc)-1] + ranked[:3]))[:4]
        content = [text_item(f"Source file {filename!r}, {len(self.doc)} pages. Requested variant: {variant or '(infer only if unique)'}. "
                             "Blue rulers outside artwork display absolute PDF x/y points, with upper left (0,0). "
                             "Page indexes are 1-based. search_pages searches the entire file.")]
        for i in chosen:
            p = self.doc[i]
            content.append(text_item(f"Page {i+1}, size {p.rect.width:.2f} x {p.rect.height:.2f} pt. "
                                     + " ".join(self.texts[i].split())[:3300]))
            content.append(preview(p, p.rect, 1280))
        return content

    def search(self, query):
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Supply a nonempty literal search term.")
        hits = []
        for i,t in enumerate(self.texts):
            normalized = " ".join(t.split())
            at = normalized.casefold().find(query.strip().casefold())
            if at >= 0:
                hits.append([i+1, normalized[max(0,at-70):at+150]])
        return [text_item(json.dumps({"count":len(hits), "first_matches": hits[:60]}, ensure_ascii=False))]

    def inspect(self, page, box=None, measure=False):
        if type(page) is not int or not 1 <= page <= len(self.doc):
            raise ValueError("Page is out of range.")
        p = self.doc[page-1]
        if box and (len(box)!=4 or not all(type(v) in (float,int) and math.isfinite(v) for v in box)):
            raise ValueError("Use four finite coordinates.")
        area = (pdf.Rect(box) & p.rect) if box else p.rect
        if area.width < 2 or area.height < 2:
            raise ValueError("Empty crop. Use page points, not pixels.")
        words = []
        for *coords, word, block, line, index in p.get_text("words"):
            r = pdf.Rect(coords) * p.rotation_matrix
            if area.contains((r.tl + r.br)*.5):
                words.append([round((r.x0+r.x1)/2,1),round((r.y0+r.y1)/2,1),word])
        info = {"page":page,"crop_in_page_points":[round(v,1) for v in area],
                "words_as_center_x_y_text":words[:480]}
        if measure:
            shapes = detect(p,area)
            slots = paired_slots(p,area)
            boxes = segmented_boxes(p,area)
            if boxes and len(self.views)<48:
                self.views[(page,tuple(area))]=(boxes,shapes,slots)
            def vector(item):
                return [round(v,2) for v in (item.x,item.y,item.w,item.h,item.angle)]
            counts = Counter((s.shape,round(s.w,1),round(s.h,1)) for s in shapes)
            ordered = sorted(shapes, key=lambda s: (-counts[(s.shape,round(s.w,1),round(s.h,1))],s.y,s.x))
            info.update(candidate_count=len(ordered),
                        segmented_outline_candidates_left_top_right_bottom_pt=boxes,
                        candidates_xywh_angle_shape=[vector(i)+[i.shape] for i in ordered[:180]],
                        paired_slots_outer_inner=[(vector(s.outer),vector(s.inner)) for s in slots[:100]])
        self.inspected.add(page)
        return [text_item(json.dumps(info,ensure_ascii=False,separators=(",",":"))), preview(p,area,1980)]

    def calibrate(self,page,box,origin,reference_a,reference_b,distance_mm):
        if not 1<=page<=len(self.doc) or not 0<distance_mm<5000:
            raise ValueError("Invalid page or reference length.")
        p = self.doc[page-1]
        area = pdf.Rect(box) & p.rect
        if area.width<2 or area.height<2:
            raise ValueError("Empty crop.")
        span = math.dist(reference_a,reference_b)
        if span<3 or any(not p.rect.contains(pdf.Point(pt)) for pt in (origin,reference_a,reference_b)):
            raise ValueError("Use distinct endpoints in page points.")
        factor = distance_mm/span
        def metric(s):
            return [round((s.x-origin[0])*factor,3),round((s.y-origin[1])*factor,3),
                    round(s.w*factor,3),round(s.h*factor,3),round(s.angle,2)]
        measured = sorted(detect(p,area),key=lambda s:(round(s.y,1),s.x))
        return [text_item(json.dumps({"mm_per_point":factor,"origin_pt":origin,
               "measured_xywh_mm_angle_shape":[metric(s)+[s.shape] for s in measured[:240]],
               "paired_slot_outer_inner_mm":[[metric(s.outer),metric(s.inner)] for s in paired_slots(p,area)[:100]],
               "segmented_outline_candidates_ltrb_mm":[[round((v-origin[i%2])*factor,3) for i,v in enumerate(box)]
                                                      for box in segmented_boxes(p,area)],
               "total_candidates":len(measured)},separators=(",",":")))]
