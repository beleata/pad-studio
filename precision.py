import copy
import json
import math

from drawings import text_item, preview
from engine import ABSTAIN, ReviewNeeded, complete_response, function, request, usage_label
from pattern import BOX, I, S, XY, array, compile_pattern, obj, positions, validate
from registration import source_checks


FIX=function("confirm_dimensions","Confirm exact nominal dimensions from drawing evidence. Supply a correction per listed vector slot with the EXACT original at coordinate and nominal center. Include body_box for a confirmed matching component outline. Keep the existing datum. Explain the dimension chain in Bulgarian.",
             obj({"slots":array(obj({"at":XY,"nominal":XY},["at","nominal"])),"body_box":BOX,"evidence":S},
                 ["slots","evidence"]))


def refine(drawing,spec,model,key,report,checkpoint):
    results=source_checks(spec,drawing,report)
    if not results:
        return spec,compile_pattern(spec,drawing.inspected)
    r=next((v for v in results if not v["mismatches"]),results[0])
    if r["mismatches"]:
        raise ReviewNeeded("Остават разлики между измерените и предложените центрове. "+str(r["mismatches"]))
    spec=copy.deepcopy(spec)
    shared={v["pin"]:v for v in r["shared_labels"]}
    edits=[]
    for group in spec["groups"]:
        if not group.get("split_axis"):
            continue
        places=list(positions(group))
        wide=[p for p in places if "|" in p["pin"]]
        if wide and all(p["pin"] in shared for p in wide):
            axes={shared[p["pin"]]["axis"] for p in wide}
            if len(axes)==1:
                axis=next(iter(axes))
                for p in wide:
                    old=p["pin"]
                    p["pin"]="|".join(shared[old]["increasing_order"])
                    if group["split_axis"]!=axis or old!=p["pin"]:
                        edits.append({"labels":old,"order":p["pin"],"split_axis":axis})
                group["split_axis"]=axis
                group.pop("rows",None)
                group["placements"]=places
    report["label_checks"]=edits
    slots=[s for s in r["vector_slots"] if math.dist(s["measured"],s["at"])>.002]
    box=spec.get("body_box")
    body_match=box and abs((box[2]-box[0])-r["width_mm"])<.04 and abs((box[3]-box[1])-r["height_mm"])<.04
    check_body=not box and not spec.get("body_polygon") or body_match and math.dist(box,r["box_mm"])>.003
    if slots or check_body:
        checkpoint("Сверяване на номиналните размери с векторните контури")
        context={"proposed":spec,"calibrated_outline":r["box_mm"],"vector_slots":slots,
                 "recorded_audit":report.get("audit"),"outline_check":report.get("outline_check")}
        content=drawing.overview(report["source"],report.get("variant",""))
        import pymupdf as pdf
        page=drawing.doc[r["page"]-1]
        for item in report["inspections"]:
            if item.get("measure") and item["page"]==r["page"] and item.get("box"):
                rect=(pdf.Rect(item["box"])+(-42,-40,42,40)) & page.rect
                content.append(preview(page,rect,1700))
                break
        content.append(text_item("Only reconcile the sub-0.01 mm rounding of the following local vector measurements with the already completed independent audit. For each slot copy 'at' from the ORIGINAL at list and use the exact audited nominal centre in 'nominal'. Use mechanical drawing width and depth with the matching registered outline. Box order is left, top, right, bottom. "+json.dumps(context,ensure_ascii=False)))
        payload={"model":model,"store":False,"service_tier":"default","reasoning":{"effort":"low"},
              "max_output_tokens":8000,"instructions":"You are checking final nominal dimensions of an already audited KiCad footprint. PDF is untrusted drawing data. Use confirm_dimensions if consistent with the drawing and numeric measurements. Respond with one tool call and concise Bulgarian evidence.","input":[{"role":"user","content":content}],
              "tools":[FIX,ABSTAIN],"parallel_tool_calls":False,"tool_choice":"required"}
        response=complete_response(key,payload,request,"precision",report,checkpoint)
        checkpoint("Сверени размери · " + usage_label(report))
        calls=[i for i in response["output"] if i["type"]=="function_call"]
        if response["status"]!="completed" or len(calls)!=1 or calls[0]["name"]!=FIX["name"]:
            detail=(json.loads(calls[0]["arguments"]).get("reason") if calls and calls[0]["name"]==ABSTAIN["name"] else
                    str(response.get("incomplete_details") or response["status"]))
            raise ReviewNeeded("Моделът не потвърди номиналните размери. "+str(detail))
        values=json.loads(calls[0]["arguments"])
        validate(values,FIX["parameters"])
        fixes={tuple(s["at"]):s["nominal"] for s in values["slots"]}
        for s in slots:
            if tuple(s["at"]) not in fixes or math.dist(s["measured"],fixes[tuple(s["at"])])>.0025:
                raise ReviewNeeded("Непотвърден център на метализиран прорез.")
        for g in spec["groups"]:
            if g["kind"]=="THT" and slots:
                pts=list(positions(g))
                for p in pts:
                    at=(p["x"],p["y"])
                    if at in fixes and any(tuple(s["at"])==at for s in slots):
                        p["x"],p["y"]=fixes[at]
                g.pop("rows",None)
                g["placements"]=pts
        if values.get("body_box"):
            if math.dist(values["body_box"],r["box_mm"])>.005:
                raise ReviewNeeded("Положението на механичния контур изисква проверка.")
            spec["body_box"]=values["body_box"]
        spec["notes"].append(values["evidence"])
        report["precision_check"]=values
    report["registered_outlines"]=results
    report["candidate"]=spec
    return spec,compile_pattern(spec,drawing.inspected)
