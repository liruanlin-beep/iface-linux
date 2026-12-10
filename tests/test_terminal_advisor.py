import argparse
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app import terminal_advisor as advisor


class TerminalAdvisorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.report = self.root / "review.json"
        self.out = self.root / "selected"
        self.parser = argparse.ArgumentParser()
        advisor.register(self.parser.add_subparsers())
        self.incar = self.root / "INCAR"
        self.original = b"SYSTEM = private-title\nencut = 400 ; nelm = 60 # private-note\nLDAUU=3.5\n"
        self.incar.write_bytes(self.original)
        (self.root/"OUTCAR").write_text("private-log-message\nBRMIX: serious problem\n", encoding="utf-8")
        self.payload = {"summary":"SCF mixing","diagnosis":["BRMIX"],"warnings":[],
                        "changes":[{"key":"NELM","new_value":"120","reason":"SCF budget"},
                                   {"key":"ISMEAR","new_value":0},{"key":"LDAUU","new_value":1},
                                   {"key":"ALGO","new_value":"Normal = extra"}]}

    def invoke(self, *argv):
        args = self.parser.parse_args(["advice",str(self.root),*map(str,argv)])
        return args.handler(args)

    @patch("app.cluster_ai.request_official_reply")
    def test_minimal_structured_context_and_core_whitelist(self, post):
        post.return_value = ({"model":"deepseek-flash"},json.dumps(self.payload))
        result = self.invoke("--save-report",self.report)
        self.assertEqual([s["key"] for s in result["changes"]],["NELM","ISMEAR"])
        self.assertEqual(len(result["warnings"]),2)
        system, context, model = post.call_args.args
        self.assertEqual(model,"deepseek-flash")
        parsed = json.loads(context)
        self.assertEqual(parsed["incar"],{"ENCUT":"400","NELM":"60","LDAUU":"3.5"})
        self.assertIn("BRMIX",parsed["status"]["error_codes"])
        for private in ("private-title","private-note","private-log-message",str(self.root)):
            self.assertNotIn(private,context)
        self.assertEqual(self.incar.read_bytes(),self.original)
        self.assertEqual(json.loads(self.report.read_text(encoding="utf-8")),result)

    @patch("app.cluster_ai.request_official_reply")
    def test_offline_replay_rechecks_source_preserves_comments_and_audits_only_selected(self, post):
        post.return_value = ({},json.dumps(self.payload))
        self.invoke("--save-report",self.report)
        self.invoke("--from-report",self.report,"--apply","NELM","--out",self.out)
        self.assertEqual(post.call_count,1)
        self.assertEqual((self.out/"INCAR").read_bytes(),self.original.replace(b"nelm = 60",b"nelm = 120"))
        audit = json.loads((self.out/"changes.json").read_text(encoding="utf-8"))
        self.assertEqual(audit["selected"][0]["old_value"],"60")
        self.assertNotEqual(audit["source_sha256"],audit["revised_sha256"])
        with self.assertRaisesRegex(ValueError,"new output directory"):
            self.invoke("--from-report",self.report,"--apply","NELM","--out",self.out)
        self.incar.write_bytes(self.original+b"ISPIN=2\n")
        with self.assertRaisesRegex(ValueError,"exact source"):
            self.invoke("--from-report",self.report,"--apply","NELM","--out",self.root/"later")

    @patch("app.cluster_ai.request_official_reply")
    def test_edited_report_cannot_apply_protected_or_invalid_value(self, post):
        post.return_value = ({},json.dumps(self.payload))
        result = self.invoke("--save-report",self.report)
        result["changes"] = [{"key":"LDAUU","new_value":"0"},{"key":"ISMEAR","new_value":"2.4"}]
        self.report.write_text(json.dumps(result),encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"validated report"):
            self.invoke("--from-report",self.report,"--apply","LDAUU","--out",self.out)
        self.assertFalse(self.out.exists())
        self.assertEqual(self.incar.read_bytes(),self.original)

    @patch.dict(os.environ, DEEPSEEK_API_KEY="unit-test-placeholder")
    @patch("app.cluster_ai.http.client.HTTPSConnection")
    def test_shared_official_transport_rejects_truncation_and_has_no_sampling_conflict(self, conn):
        response = conn.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({"choices":[{"finish_reason":"length","message":{"content":json.dumps(self.payload)}}]}).encode()
        with self.assertRaisesRegex(ValueError,"finish_reason"):
            self.invoke("--save-report",self.report)
        self.assertFalse(self.report.exists())
        conn.assert_called_once_with("api.deepseek.com",timeout=90)
        req = json.loads(conn.return_value.request.call_args.args[2])
        self.assertEqual(req["response_format"],{"type":"json_object"})
        self.assertNotIn("temperature",req)
