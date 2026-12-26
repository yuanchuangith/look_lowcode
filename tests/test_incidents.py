"""Privacy, failure isolation and in-progress diagnostics at the actual tool boundary."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from gxp_core import incidents
from gxp_core.telemetry import stage, traced_tool


class IncidentTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(incidents, "_log_dir", return_value=self.folder))
        self.path = self.folder / "incidents.jsonl"

    def records(self):
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]

    def test_failure_stages_are_local_bounded_and_free_of_payloads(self):
        @traced_tool
        def locate(request):
            with stage("service.read"):
                with stage("database.read", query=request):
                    if request:
                        raise ValueError("private_exception " + request)
            return {"error_code": "private_code", "error": "private_result",
                    "error_details": {"phase": "private_phase"}}

        first = locate("private_input")
        second = locate("")
        raised, returned = self.records()
        self.assertEqual((raised["trace_id"], returned["trace_id"]), (first["trace_id"], second["trace_id"]))
        self.assertEqual((raised["exception"], raised["stage"]), ("ValueError", "database.read"))
        self.assertEqual(returned["event"], "returned_error")
        self.assertTrue(any(row.startswith("test_incidents.py:") for row in raised["locations"]))
        self.assertNotIn("private_", self.path.read_text(encoding="utf-8"))
        self.assertNotIn(str(Path.cwd()), str(raised))
        self.assertNotIn("locations", first)
        if os.name != "nt":
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)

    def test_stall_written_before_return_and_resumption_uses_same_trace(self):
        notified = threading.Event()
        write = incidents._write

        def capture(row):
            write(row)
            if row["event"] == "stalled":
                notified.set()

        @traced_tool
        def inspect_plan():
            with stage("compiler.generate"):
                return {"observed_live": notified.wait(3)}

        with patch.object(incidents, "_SLOW_SECONDS", 0.04), patch.object(incidents, "_write", side_effect=capture):
            response = inspect_plan()
        self.assertTrue(response["observed_live"])
        rows = self.records()
        self.assertEqual([r["event"] for r in rows], ["stalled", "resumed"])
        self.assertEqual({r["trace_id"] for r in rows}, {response["trace_id"]})
        self.assertEqual(rows[0]["stage"], "compiler.generate")
        self.assertTrue(rows[0]["locations"])

    def test_rotation_and_failed_writer_never_change_tool_results(self):
        @traced_tool
        def status(ok):
            return {"ok": True} if ok else {"error": "not found"}

        self.assertTrue(status(True)["ok"])
        self.assertFalse(self.path.exists())
        with patch.object(incidents, "_LIMIT", 400):
            for _ in range(4):
                status(False)
        self.assertEqual({p.name for p in self.folder.iterdir()}, {"incidents.jsonl", "incidents.1.jsonl"})
        with patch.object(incidents, "_write", side_effect=OSError("full disk")):
            self.assertEqual(status(False)["error"], "not found")
            self.assertTrue(status(True)["ok"])
