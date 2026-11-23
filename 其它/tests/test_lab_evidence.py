import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from fastapi.testclient import TestClient

from reviewdesk.lab_evidence import preview_lab_evidence
from reviewdesk.web_api import create_app


def export(*, include_summary=True, step_run="weekly"):
    buffer = io.BytesIO()
    step = {"run_id": step_run, "actor": "warehouse", "title": "隔离来料", "status": "done",
            "detail": "隔离 1 个电机", "sim_minute": 1440, "before": {"internal": "raw snapshot"}}
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if include_summary:
            record = {"kind": "test", "status": "failed", "metrics": {"run_id": "weekly", "checks": []}}
            archive.writestr("reviewdesk-evidence.json", json.dumps(record))
        archive.writestr("events.jsonl", json.dumps(step))
    return buffer.getvalue()


class LabEvidenceTests(unittest.TestCase):
    def test_existing_export_previews_only_journal_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            app = create_app(Path(folder))
            with TestClient(app, base_url="http://127.0.0.1") as client:
                url = "/api/lab/evidence-preview"
                headers = {"Content-Type": "application/zip"}
                self.assertEqual(client.post(url, headers=headers, content=export()).status_code, 403)
                headers["X-ReviewDesk-Token"] = client.get("/api/bootstrap").json()["token"]
                result = client.post(url, headers=headers, content=export())
                self.assertEqual(result.status_code, 200, result.text)
                payload = result.json()
                self.assertEqual(payload["metrics"]["lab_events"], [{"actor": "仓管员 / 质检",
                    "title": "隔离来料", "status": "done", "detail": "隔离 1 个电机", "sim_minute": 1440}])
                self.assertEqual(payload["status"], "failed")
                self.assertEqual(client.post("/api/import", headers=headers, content=export()).status_code, 415)

    def test_missing_version_binding_other_run_and_invalid_zip(self):
        with self.assertRaisesRegex(ValueError, "绑定代码版本"):
            preview_lab_evidence(export(include_summary=False))
        with self.assertRaisesRegex(ValueError, "运行编号不一致"):
            preview_lab_evidence(export(step_run="another"))
        with self.assertRaisesRegex(ValueError, "无法读取"):
            preview_lab_evidence(b"invalid")
