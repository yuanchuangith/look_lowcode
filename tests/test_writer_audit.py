from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import time
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gxp_core.canvas_budget import payload_size
from gxp_core.writer_audit import _add_writer_page, audit_writers
from gxp_core.writer_evidence import extract_writer_evidence
from gxp_core.writer_index import WriterDesignReader, build_writer_index, lookup_writer_index
from gxp_project_context import ProjectContext, database_scope, pin_context
from server import create_mcp


TABLE = "gxp_tms_periodic_equivalent"
FIELD = "equivalent_info"
CONFIG = {"host": "fixture.invalid", "database": "fixture", "port": 3306}


def node(key, element, inputs=None, outputs=None, depth=None):
    return {"key": key, "elementKey": element, "depth": depth or [],
            "paramsValue": {"inputParams": inputs or {}, "outputParams": outputs or {}}}


def design(*nodes):
    return {"actionData": [{"key": "main", "title": "Main", "data": list(nodes)}]}


def update(table=TABLE, field=FIELD, key="change"):
    return node(key, "UpdateData", {"modelName": {"modelName": table}, "updateParams": [{"attribute": field}]})


def dictionary_write(table=TABLE, *, expression=None, depth=None):
    expression = expression or ('new Dictionary<string, object> { '
                                '{ "equivalent_info", string.Join(",", data) }, { "marker", "secret-expression" } }')
    return (
        node("assemble", "SetVariable", {"variableValue": {"code": expression}}, {"variableName": {"code": "record"}}),
        node("save", "UpdateDataByDict", {"modelName": {"modelName": table},
             "dictName": {"code": "record", "paramTypes": "localVariable"}}, depth=depth),
    )


class FixtureReader:
    def __init__(self, designs):
        self.designs = designs
        self.reads = []

    def snapshot(self, ref_id, version):
        design_id, data = self.designs[ref_id, version]
        body = json.dumps(data, ensure_ascii=False)
        encoded = body.encode()
        return {"status": "read", "design_id": design_id, "data_sha256": hashlib.sha256(encoded).hexdigest(),
                "data_bytes": len(encoded), "data_json": body}

    def read(self, ref_id, version, deadline, max_bytes):
        self.reads.append((ref_id, version))
        if (ref_id, version) not in self.designs:
            return {"status": "no_current_design"}
        result = self.snapshot(ref_id, version)
        return result if result["data_bytes"] <= max_bytes else {"status": "design_byte_budget"}


class FixtureRepository:
    database = SimpleNamespace(config=CONFIG)

    def __init__(self, actions):
        self.actions = actions

    def resolve_actions(self, identifiers, *, include_form_names):
        assert not include_form_names
        return [action for action in self.actions if {action["ref_id"], action["action_code"]}.intersection(identifiers)]

    def resolve_pages(self, identifier):
        return [{"page_id": "page"}] if identifier == "page" else []

    def list_page_actions(self, page, *, limit):
        return [action for action in self.actions if action.get("page_id") == page["page_id"]][:limit]


class WriterAuditTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"GXP_PROJECT_RUNTIME_ROOT": temp}))
        self.enterContext(patch("gxp_project_context.context.assert_active"))
        self.ctx = ProjectContext(project_id=database_scope(CONFIG), database_scope=database_scope(CONFIG),
            business_scope_id="fixture", activation_id="a" * 32, refresh_generation="b" * 32, profile_revision="fixture",
            environment="development", managed=True)
        self.actions = [
            {"ref_id": "periodic", "action_code": "qQDujJsW", "action_type": "public"},
            {"ref_id": "skill", "action_code": "bOll90zs", "action_type": "form", "page_id": "page"},
            {"ref_id": "other", "action_code": "other", "action_type": "public"},
        ]
        self.reader = FixtureReader({
            ("periodic", "published"): ("p1", design(*dictionary_write())),
            ("skill", "published"): ("p2", design(*dictionary_write())),
            ("other", "published"): ("p3", design(update(table="different"))),
            ("skill", "draft"): ("d2", design(update(key="draft_writer"))),
        })
        self.repository = FixtureRepository(self.actions)

    def catalog(self):
        designs = []
        for ref_id, version in self.reader.designs:
            row = self.reader.snapshot(ref_id, version)
            designs.append({"ref_id": ref_id, "version": version, "design_id": row["design_id"],
                            "data_sha256": row["data_sha256"], "data_length": row["data_bytes"]})
        return {"actions": self.actions, "designs": designs, "completed_at": "fixture-refresh"}

    def build(self, context=None, deadline=None):
        return build_writer_index(context or self.ctx, self.catalog(), self.reader,
                                  deadline if deadline is not None else time.monotonic() + 8)

    def audit(self, context=None, **kwargs):
        with pin_context(context or self.ctx), patch("gxp_core.writer_audit._repository", return_value=self.repository), \
             patch("gxp_core.writer_audit.WriterDesignReader", return_value=self.reader):
            return audit_writers(TABLE, FIELD, **kwargs)

    def test_index_discovers_independent_public_and_form_writers_and_binds_batch_reads(self):
        self.assertEqual("ready", self.build()["status"])
        self.reader.reads.clear()
        result = self.audit()
        self.assertEqual("writers_found", result["status"])
        self.assertEqual("partial", result["coverage_status"])
        self.assertEqual("writer_scope_incomplete", result["evidence_gaps"][0]["code"])
        self.assertEqual({"fact": "multiple_static_writer_candidates", "at_least": 2}, result["counterevidence"][0])
        self.assertEqual([("periodic", "published"), ("skill", "published")], self.reader.reads)
        self.assertEqual(["qQDujJsW", "bOll90zs"], [item["action"]["action_code"] for item in result["writers"]])
        self.assertTrue(all(item["evidence_strength"] == "structural" for item in result["writers"]))
        self.assertFalse(result["coverage"]["static_scope_complete"])
        self.assertEqual("fixture-refresh", result["coverage"]["as_of_refresh"])
        self.assertFalse(result["runtime_verified"])
        follow = result["next_reads"][0]["arguments"]
        self.assertEqual({"save", "assemble"}, {target["node_key"] for target in follow["targets"]})
        self.assertEqual(self.reader.snapshot("periodic", "published")["data_sha256"], follow["expected_data_sha256"])
        sqlite_file = next(Path(self.ctx.persistent_root("actions")).glob("*.sqlite"))
        self.assertNotIn(b"secret-expression", sqlite_file.read_bytes())

    def test_incremental_refresh_reuses_unchanged_hash_and_invalidates_removed_locations(self):
        self.build()
        new = replace(self.ctx, refresh_generation="c" * 32)
        self.reader.designs["skill", "published"] = ("p2", design(update(field="other_field")))
        self.reader.reads.clear()
        self.assertEqual("index_stale", lookup_writer_index(new, TABLE, FIELD, 12)["status"])
        stats = self.build(new)
        self.assertEqual(2, stats["reused_designs"])
        self.assertEqual([("skill", "published")], self.reader.reads)
        self.assertEqual(["qQDujJsW"], [item["action"]["action_code"] for item in self.audit(new)["writers"]])

    def test_live_fingerprint_mismatch_and_inactive_catalog_do_not_return_stale_writer(self):
        self.build()
        self.reader.designs["periodic", "published"] = ("p1", design(update(field="updated_elsewhere")))
        self.repository.actions = [item for item in self.repository.actions if item["ref_id"] != "skill"]
        result = self.audit()
        self.assertEqual([], result["writers"])
        self.assertEqual("scope_incomplete", result["status"])
        self.assertIn("version_drift", result["coverage"]["issues"])
        self.assertIn("action_catalog_drift", result["coverage"]["issues"])

    def test_cold_project_and_draft_require_exact_scope(self):
        self.assertEqual("scope_incomplete", self.audit()["status"])
        self.assertEqual([], self.reader.reads)
        self.assertEqual(["exact_scope_required_for_draft"], self.audit(version="draft")["coverage"]["issues"])
        result = self.audit(page_identifier="page", version="draft")
        self.assertEqual("draft_writer", result["writers"][0]["node_key"])
        self.assertTrue(result["coverage"]["static_scope_complete"])

    def test_budget_marks_skipped_refresh_and_bounds_wire_size(self):
        self.assertEqual("partial", self.build(deadline=time.monotonic())["status"])
        self.assertIn("index_scan_incomplete", self.audit()["coverage"]["issues"])
        self.reader.designs["periodic", "published"] = ("new", design(*(update(key=f"node{i}") for i in range(40))))
        result = self.audit(action_identifiers=["qQDujJsW"], max_output_bytes=8192)
        self.assertLessEqual(payload_size(result), 8192)
        self.assertTrue(result["coverage"]["response_truncated"])
        self.assertLess(len(result["writers"]), 40)

    def test_conservative_patterns_distinguish_read_and_unresolved_writes(self):
        value = design(update(table="different"), node("read", "SelectData", {"modelName": TABLE}),
                       *dictionary_write(expression='Lookup("equivalent_info")'),
                       node("opaque", "CustomExt"))
        writers, gaps = extract_writer_evidence(value, (TABLE, FIELD))
        self.assertEqual([], writers)
        self.assertEqual([("", "opaque_code"), (TABLE, "dictionary_unresolved")], gaps)
        for source in ('new Dictionary<string,object> { { "other", "equivalent_info" } }',
                       'new Dictionary<string,object> { ["other"] = Value("equivalent_info") }'):
            self.assertEqual(([], []), extract_writer_evidence(design(*dictionary_write(expression=source)), (TABLE, FIELD)))
        self.assertEqual([], extract_writer_evidence(design(*dictionary_write(depth=["different_branch"])), (TABLE, FIELD))[0])

    def test_configures_query_timeout_and_caps_large_value_in_sql(self):
        calls = []
        columns = {name.lower(): name for name in ("id", "ref_Id", "is_publish", "isDeleted", "data", "lastModificationTime", "creationTime")}

        class Session:
            def query(self, sql, params, max_rows):
                calls.append((sql, params, max_rows))
                return [{"design_id": "d", "data_bytes": 100, "data_json": None}], False

        class Database:
            @contextmanager
            def session(self, *, timeout_ms):
                assert timeout_ms <= 3000
                yield Session()

        from gxp_core.repository import GxpRepository
        repository = GxpRepository(Database())
        repository._column_cache["cpm_bizflows_design"] = columns
        result = WriterDesignReader(repository).read("ref", "published", time.monotonic() + 4, 20)
        self.assertEqual("design_byte_budget", result["status"])
        sql, params, max_rows = calls[0]
        self.assertIn("`lastModificationTime` DESC, `creationTime` DESC, `id` ASC LIMIT 1", sql)
        self.assertIn("(COALESCE(`is_publish`,0) <> 0)=%(published)s", sql)
        self.assertIn("<=%(max_bytes)s", sql)
        self.assertEqual({"max_bytes": 20, "published": 1, "ref_id": "ref"}, params)
        self.assertEqual(1, max_rows)

    def test_batch_followups_merge_paths_and_rollback_too_large_row(self):
        seed = {"action": {"ref_id": "ref"}, "design": {"version": "published", "design_id": "id", "data_sha256": "a" * 64},
                "group_key": "group", "node_key": "node", "value_path": "/paramsValue/a", "definition": None}
        merged = {**seed, "value_path": "/paramsValue/b"}
        huge = {**seed, "value_path": "/paramsValue/c", "huge": "x" * 9000}
        result = {"writers": [], "next_reads": [], "coverage": {"next_reads_complete": True}}
        _add_writer_page(result, [seed, merged, huge], 8192)
        self.assertEqual(2, len(result["writers"]))
        self.assertEqual([{"group_key": "group", "node_key": "node", "value_paths": ["/paramsValue/a", "/paramsValue/b"]}],
                         result["next_reads"][0]["arguments"]["targets"])

    def test_local_mcp_contract_validates_before_routing(self):
        app = create_mcp()
        endpoint = next(tool for tool in asyncio.run(app.list_tools()) if tool.name == "audit_action_writers")
        self.assertEqual(40, endpoint.inputSchema["properties"]["max_actions"]["maximum"])
        with patch("server.audit_writers") as implementation:
            with self.assertRaises(Exception):
                asyncio.run(app.call_tool("audit_action_writers", {"table": "invalid.table", "field": FIELD}))
            implementation.assert_not_called()
        with pin_context(self.ctx), patch("gxp_core.writer_audit._repository", return_value=self.repository), \
             patch("gxp_core.writer_audit.WriterDesignReader", return_value=self.reader):
            result = asyncio.run(app.call_tool("audit_action_writers", {
                "table": TABLE, "field": FIELD, "action_identifiers": ["qQDujJsW"],
            }))
        self.assertEqual("writers_found", result[1]["status"])
