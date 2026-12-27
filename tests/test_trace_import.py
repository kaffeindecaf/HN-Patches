"""Regression coverage for importing tagged UE4SS captures."""

import json
from pathlib import Path
import tempfile
import unittest

from diagnostics_export import build_diagnostic_bundle, parse_trace_text


class RetailTraceImportTests(unittest.TestCase):
    def test_import_mixed_ue4ss_log(self):
        log = (
            "[12:34:00] Engine: started\n"
            "[12:34:01] [KaffeinsRetailProbe][JSONL] "
            '{"source":"retail_probe","event_type":"item_visibility_mismatch",'
            '"item_id":"item_a1_red_key","expected_visibility":"visible","actual_visibility":"hidden",'
            '"password":"local-test-secret"}\n'
            "[12:34:01] [KaffeinsRetailProbe][JSONL] {broken}\n"
            "[KaffeinsRetailProbe][JSONL] "
            '{"source":"retail_probe","event_type":"water_effect_leak","water_wobble":true}\n'
        )
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "UE4SS.log"
            path.write_text(log, encoding="utf-8-sig")
            bundle = build_diagnostic_bundle(stability_report={}, client_trace_events=path)
        summary = bundle["trace_summary"]
        self.assertEqual(summary["total_events"], 2)
        self.assertEqual(summary["malformed_lines"], 1)
        self.assertIn("item_visibility_mismatch", summary["findings"])
        self.assertIn("water_effect_leak", summary["findings"])
        self.assertNotIn("local-test-secret", json.dumps(bundle))

    def test_jsonl_with_a_quoted_marker_keeps_normal_json_parsing(self):
        text = (
            '{"event_type":"note","reason":"[KaffeinsRetailProbe][JSONL] documentation"}\n'
            '{"event_type":"connected"}\n'
        )
        records, meta = parse_trace_text(text)
        self.assertEqual([record["event_type"] for record in records], ["note", "connected"])
        self.assertEqual(meta["malformed_lines"], 0)

    def test_single_player_red_key_audit_is_not_a_divergence(self):
        for visibility in ("hidden", "missing"):
            with self.subTest(visibility=visibility):
                audit = {
                    "source": "retail_probe",
                    "event_type": "red_key_audit",
                    "item_id": "item_a1_red_key",
                    "visibility": visibility,
                    "outcome": visibility,
                }
                bundle = build_diagnostic_bundle(stability_report={}, client_trace_events=[audit])
                self.assertEqual(bundle["trace_summary"]["total_events"], 1)
                self.assertNotIn("item_visibility_mismatch", bundle["trace_summary"]["findings"])
