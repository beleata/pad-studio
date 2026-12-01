import copy
import json
import unittest
from unittest.mock import Mock, patch
from datetime import datetime, timezone

import pymupdf as pdf
from drawings import segmented_boxes
from engine import DEEPSEEK, charge, complete_response, ReviewNeeded, run_agent
from pattern import compile_pattern
from registration import register
from geometry import Pad
from slots import Slot


def example(groups):
    return {"name":"Fixture","pages":[1],"datum":"centre","group_count_check":"checked",
            "notes":[],"body_box":[-6,-6,6,6],"groups":groups}


class PadAutoTests(unittest.TestCase):
    def test_registration_detects_shifted_drill_row(self):
        pads=[Pad(20+10*i,30,4,8) for i in range(6)]
        slots=[Slot(Pad(20+50*i,53,10,20,"oval"),Pad(20+50*i,53,6,16,"oval")) for i in range(2)]
        views={(1,(0,0,100,100)):([(15,25,75,60)],pads,slots)}
        group={"kind":"SMD","shape":"rect","size":[.4,.8],"rows":[{"origin":[0,0],"step":[1,0],
               "pins":list("ABCDEF")}]}
        holes={"kind":"THT","shape":"oval","size":[1,2],"drill":[.6,1.6],
               "placements":[{"pin":"SH","x":0,"y":2},{"pin":"SH","x":5,"y":2}]}
        spec={"groups":[group,holes],"pages":[1]}
        result=register(spec,views)[0]
        self.assertEqual(len(result["mismatches"]),2)
        self.assertEqual(result["box_mm"],[-.5,-.5,5.5,3])
        for hole in holes["placements"]:
            hole["y"]=2.3
        self.assertFalse(register(spec,views)[0]["mismatches"])

    def test_segmented_outline(self):
        with pdf.open() as doc:
            p=doc.new_page(width=110,height=85)
            for y in (20,60):
                for x in range(10,90,8):
                    p.draw_line((x,y),(x+6,y))
                p.draw_line((88,y),(90,y))
            for x in (10,90):
                for y in range(20,60,8):
                    p.draw_line((x,y),(x,y+6))
                p.draw_line((x,58),(x,60))
            self.assertIn((10,20,90,60),segmented_boxes(p,p.rect))

    def test_group_geometry(self):
        groups=[
            {"kind":"SMD","shape":"rect","size":[.6,1.15],"split_axis":"x",
             "placements":[{"pin":"A|B","x":0,"y":0}],"evidence":"wide common land"},
            {"kind":"SMD","shape":"circle","size":[.6,.6],"rows":[{"origin":[0,3],"step":[1,0],
             "pins":["D1","~","D3"]}],"evidence":"pitch 1"},
            {"kind":"THT","shape":"oval","size":[1,1.8],"drill":[.6,1.4],
             "placements":[{"pin":"SH","x":4,"y":0}],"evidence":"plated slot"},
            {"kind":"NPTH","shape":"circle","size":[1,1],"drill":[1,1],
             "placements":[{"pin":"","x":-4,"y":0}],"evidence":"mounting hole"},
            {"kind":"EP","shape":"rect","size":[1.6,1.6],"paste_grid":[2,2],"paste_web":.25,
             "placements":[{"pin":"EP","x":0,"y":-3}],"evidence":"paste detail"},
        ]
        spec=example(groups)
        data,pads = compile_pattern(spec,{1})
        a,b=pads[:2]
        self.assertEqual((a.x,b.x,a.w,b.w),(-.15,.15,.3,.3))
        self.assertEqual([p.x for p in pads if p.num.startswith("D")],[0,2])
        self.assertIn("(drill oval 0.6 1.4)",data)
        self.assertEqual(data.count('(layers "F.Paste")'),4)
        for edit in ("oversize_drill","overlap","ambiguous_field"):
            broken = copy.deepcopy(spec)
            if edit=="oversize_drill":
                broken["groups"][2]["drill"]=[1.2,1.4]
            elif edit=="overlap":
                broken["groups"][2]["placements"][0]["x"]=0
            else:
                broken["groups"][0]["rotation"]=30
            with self.assertRaises(ValueError):
                compile_pattern(broken,{1})
        with self.assertRaises(ValueError):
            compile_pattern(spec,{2})

    def test_review_and_cost(self):
        usage={"input_tokens":1000,"output_tokens":100,"input_tokens_details":{"cached_tokens":400}}
        self.assertAlmostEqual(charge("gpt-5.4",usage)["estimated_usd"],.0031)
        drawing=Mock()
        drawing.overview.return_value=[]
        response={"usage":usage,"status":"completed","output":[{"type":"function_call","name":"needs_review",
                  "arguments":json.dumps({"reason":"Няма размер на отвора."}),"call_id":"1"}]}
        report={"calls":[],"inspections":[]}
        with self.assertRaisesRegex(ReviewNeeded,"Няма размер"):
            run_agent(drawing,"fixture.pdf","","gpt-5.4","unused",report,lambda message:None,
                      caller=lambda key,payload:response)
        self.assertAlmostEqual(report["estimated_usd"],.0031)

    def test_sol_prices_cache_writes_separately(self):
        usage={"input_tokens":1000,"output_tokens":100,
               "input_tokens_details":{"cached_tokens":400,"cache_write_tokens":200}}
        self.assertAlmostEqual(charge("gpt-6.2-sol",usage)["estimated_usd"],.00234)
        usage["input_tokens"]=273000
        expected=(272400*4+400*.2+200*5+100*15)/1_000_000
        self.assertAlmostEqual(charge("gpt-6.2-sol",usage)["estimated_usd"],expected)

    def test_batch_in_audit_returns_each_result_before_approval(self):
        drawing=Mock()
        drawing.views={}
        drawing.inspected=set()
        drawing.overview.return_value=[]
        def inspect(page):
            drawing.inspected.add(page)
            return [{"type":"input_image","image_url":f"test:image-{page}"}]
        drawing.inspect.side_effect=inspect
        spec=example([{"kind":"SMD","shape":"circle","size":[1,1],
                       "placements":[{"pin":"1","x":0,"y":0}],"evidence":"dimension"}])
        spec["pages"]=[1,2]
        def call(cid,tool,**args):
            return {"type":"function_call","call_id":cid,"name":tool,"arguments":json.dumps(args)}
        def reads(prefix):
            return [call(prefix+str(n),"inspect_region",page=n) for n in (1,2)]
        steps=iter([reads("d"),[call("p","propose_footprint",**spec)],
                    reads("a")+[call("bad","inspect_region",page="x"),call("early","accept_footprint",checks="early")],
                    [call("done","accept_footprint",checks="checked both views")]])
        def model(key,payload):
            calls=next(steps)
            if calls[0]["call_id"]=="done":
                items=payload["input"][-4:]
                self.assertEqual([i["call_id"] for i in items],["a1","a2","bad","early"])
                self.assertEqual([i["output"][0]["image_url"] for i in items[:2]],["test:image-1","test:image-2"])
                self.assertTrue(all("Tool validation failed" in i["output"][0]["text"] for i in items[2:]))
            return {"status":"completed","usage":{"input_tokens":10,"output_tokens":5},"output":calls}
        report={"calls":[],"inspections":[]}
        proposal,_=run_agent(drawing,"file.pdf","","gpt-6.2-sol","unused",report,lambda message:None,caller=model)
        self.assertEqual(proposal,spec)
        self.assertEqual(report["audit"],"checked both views")
        self.assertEqual([s["page"] for s in report["inspections"] if s["stage"]=="audit"],[1,2])
        self.assertEqual(len(report["calls"]),4)

    def test_deepseek_rates_and_key_selection(self):
        from engine import api_key
        with patch("os.name","posix"), patch.dict("os.environ",{"OPENAI_API_KEY":"oa","DEEPSEEK_API_KEY":"ds"}):
            self.assertEqual(api_key(DEEPSEEK),"ds")
            self.assertEqual(api_key(),"oa")
        usage={"input_tokens":1000,"output_tokens":100,"input_tokens_details":{"cached_tokens":400}}
        for day,hour,rate in [(1,12,.0001512),(1,8,.0003024),(5,8,.0001512)]:
            stamp=datetime(2026,12,day,hour,tzinfo=timezone.utc).timestamp()
            self.assertAlmostEqual(charge(DEEPSEEK,usage,stamp)["estimated_usd"],rate)

    def test_incomplete_response_retries_same_input_and_bills_both_attempts(self):
        payload={"model":DEEPSEEK,"input":["drawing"],"max_output_tokens":12000,"reasoning":{"effort":"medium"}}
        usage={"input_tokens":100,"output_tokens":30}
        cut={"status":"incomplete","output":[{"type":"function_call","arguments":"{"}],
             "usage":usage,"incomplete_details":{"reason":"max_output_tokens"}}
        ok={"status":"completed","usage":usage,"output":[]}
        model=Mock(side_effect=[cut,ok])
        report={"calls":[]}
        self.assertIs(complete_response("key",payload,model,"audit",report,lambda _:None),ok)
        retry=model.call_args_list[1].args[1]
        self.assertEqual(retry["input"],["drawing"])
        self.assertEqual(retry["max_output_tokens"],24000)
        self.assertEqual(retry["reasoning"]["effort"],"low")
        self.assertEqual([c["status"] for c in report["calls"]],["incomplete","completed"])
        self.assertAlmostEqual(report["estimated_usd"],sum(c["estimated_usd"] for c in report["calls"]))
        for can_retry,expected in [(False,1),(True,2)]:
            model=Mock(return_value=cut)
            with self.assertRaisesRegex(ReviewNeeded,"max_output_tokens"):
                complete_response("key",payload,model,"audit",{"calls":[]},lambda _:None,can_retry)
            self.assertEqual(model.call_count,expected)


if __name__=="__main__":
    unittest.main()
