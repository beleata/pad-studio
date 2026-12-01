import io
import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import Mock, patch

from engine import charge, complete_response
from pad_auto import run_job
from providers import AUTO, BASE, DEEPSEEK, DEEPSEEK_PROVIDER, DEFAULT_MODEL, OPENAI, TERRA, credentials, list_models


class ModelSelectionTests(unittest.TestCase):
    def test_pasted_key_goes_only_to_its_provider(self):
        with patch("providers.saved_key", side_effect={OPENAI:"local-oa",DEEPSEEK_PROVIDER:"local-ds"}.get):
            self.assertEqual(credentials(AUTO, "local-ds"), (DEEPSEEK_PROVIDER,"local-ds"))
            self.assertEqual(credentials(AUTO, " sk-proj-example "), (OPENAI,"sk-proj-example"))
            self.assertEqual(credentials(DEEPSEEK_PROVIDER, ""), (DEEPSEEK_PROVIDER,"local-ds"))
            self.assertEqual(credentials(OPENAI, "sk-ambiguous"), (OPENAI,"sk-ambiguous"))
            with self.assertRaises(ValueError):
                credentials(AUTO, "sk-ambiguous")
            with self.assertRaises(ValueError):
                credentials(DEEPSEEK_PROVIDER, "sk-proj-example")

    def test_filter_the_actual_account_list(self):
        catalogs = {
            OPENAI: [{"id":x} for x in ("gpt-image-2",TERRA,"gpt-6.2-astra","gpt-6.2-sol-healthcare",DEFAULT_MODEL)],
            DEEPSEEK_PROVIDER: [{"id":"deepseek-v4-pro","input_modalities":["text"]},
                                {"id":"deepseek-future","input_modalities":["text","image"]},
                                {"id":DEEPSEEK,"input_modalities":["text","image"]}]}
        for provider, items in catalogs.items():
            with patch("providers.urllib.request.build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(json.dumps({"data":items}).encode())
                got, skipped = list_models(provider, "test")
                request = opener.return_value.open.call_args.args[0]
                self.assertEqual(request.full_url, BASE[provider]+"/models")
                self.assertEqual(got, [DEFAULT_MODEL,TERRA,"gpt-6.2-astra"] if provider==OPENAI else [DEEPSEEK,"deepseek-future"])
                self.assertEqual(skipped, [] if provider==OPENAI else ["deepseek-v4-pro"])

    def test_unpriced_model_records_usage_and_can_finish(self):
        usage = {"input_tokens":800,"output_tokens":30,"input_tokens_details":{"cached_tokens":400,"cache_write_tokens":200}}
        report = {"calls":[]}
        response = {"status":"completed","usage":usage}
        complete_response("test",{"model":"deepseek-future"},Mock(return_value=response),"audit",report,lambda _:None)
        self.assertIsNone(report["estimated_usd"])
        self.assertEqual(report["calls"][0]["input"],800)
        self.assertAlmostEqual(charge(TERRA,usage)["estimated_usd"],.00062)
        self.assertEqual(charge(TERRA+"-2026-01-01",usage),charge(TERRA,usage))
        usage["input_tokens"]=273000
        self.assertAlmostEqual(charge(TERRA,usage)["estimated_usd"],(272400*2+400*.10+200*2.50+30*7.5)/1e6)

    def test_preflight_cancellation_leaves_a_report(self):
        stop = Event()
        stop.set()
        with tempfile.TemporaryDirectory() as path, patch("pad_auto.run_agent") as agent:
            run_job(b"", "input.pdf", "", TERRA, "test", Path(path), stop)
            report=json.loads((Path(path)/"report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"],"cancelled")
            self.assertEqual(report["calls"],[])
            agent.assert_not_called()
