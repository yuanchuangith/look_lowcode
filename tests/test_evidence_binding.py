from __future__ import annotations

import unittest
from unittest.mock import Mock

from gxp_core.canvas import CanvasInspector
from gxp_core.service import GxpReadonlyService


class EvidenceBindingTests(unittest.TestCase):
    def test_compare_declared_key_multisets_without_promoting_partial_rows(self):
        expected = [{"member": "01", "version": "1"}, {"member": "01", "version": "2"}]
        query = {"filters": [{"field": "org", "value": "org1"}],
                 "columns": ["member", "version"], "expected_keys": expected}
        actual = {"row_count": 2, "truncated": False, "rows": [expected[0], expected[0]]}
        self.repository.get_records.return_value = actual
        result = self.service.get_records("training", **query)
        self.assertEqual("different", result["key_comparison"]["status"])
        self.assertEqual([1], result["key_comparison"]["missing_expected_indices"])
        self.assertEqual([1], result["key_comparison"]["unexpected_row_indices"])
        self.assertEqual("business_key_multiset_differs_in_filter_scope", result["counterevidence"][0]["fact"])
        self.assertNotIn("expected_keys", self.repository.get_records.call_args.kwargs)
        actual.update(rows=expected[::-1])
        self.assertEqual("matched", self.service.get_records("training", **query)["key_comparison"]["status"])
        actual.update(rows=[expected[0], {"member": "01", "version": 2}])
        self.assertEqual("different", self.service.get_records("training", **query)["key_comparison"]["status"])
        for truncated, rows in ((True, expected), (False, [{"member": "01"}, expected[0]])):
            actual.update(truncated=truncated, rows=rows)
            result = self.service.get_records("training", **query)
            self.assertEqual("partial", result["coverage_status"])
            self.assertEqual("incomplete", result["key_comparison"]["status"])
            self.assertNotIn("missing_expected_indices", result["key_comparison"])
        self.repository.get_records.reset_mock()
        with self.assertRaisesRegex(ValueError, "Include all"):
            self.service.get_records("training", **{**query, "columns": ["member"]})
        self.repository.get_records.assert_not_called()

    def test_static_counterevidence_needs_inputs_and_actual_call_bindings(self):
        from test_control_flow import block_node, design, predicate

        data = design([
            block_node("if", "IfCondition", filters=[predicate("state", "Equal", "'approved'")]),
            block_node("write", "UpdateData"), block_node("end", "IfEnd"),
            block_node("call", "CallAction", actionName={"value": "callee"},
                       source={"paramName": "items", "dataType": "string", "code": "selected"}),
        ])
        self.repository.load_design.return_value["data_json"] = data
        data["actionData"].append({"key": "callee", "inputParams": [{"name": "items", "dataType": "array"}],
                                   "data": [block_node("code", "CustomCode")]})
        result = self.service.inspect_control_flow("ACTION01", group="main", follow_calls=True,
                                                   scenarios={"draft": {"state": "draft"}, "missing": {}})
        self.assertFalse(result["runtime_verified"])
        self.assertEqual("partial", result["coverage_status"])
        self.assertEqual([("draft", "if")], [(r["scenario"], r["node_key"]) for r in result["counterevidence"]])
        self.assertTrue({"scenario_inputs_unresolved", "call_chain_incomplete"} <= {g["code"] for g in result["evidence_gaps"]})
        self.assertTrue({"dynamic_code_effects_unresolved", "binding_type_difference"}
                        <= {entry["reason"] for entry in result["call_flow"]["unresolved"]})

    def setUp(self):
        self.service = object.__new__(GxpReadonlyService)
        self.service.repository = Mock()
        self.service.inspector = CanvasInspector()
        self.service._evidence_scope = {"database_scope": "a" * 64, "project_id": "a" * 64,
            "environment": "development", "app_id": "app", "site_out_id": "site", "activation_id": "activation"}
        self.page = {"route": "job-task", "page_id": "page-id", "out_id": "page-out", "application_id": "app"}
        self.action = {"ref_id": "ref", "action_code": "ACTION01", "page_id": "page-id", "application_id": "app"}
        self.repository = self.service.repository
        self.repository.resolve_pages.return_value = [self.page]
        self.repository.resolve_action.return_value = [self.action]
        self.repository.list_page_actions.return_value = [self.action]
        self.repository.load_design.return_value = {"design_id": "design-id", "version": "published", "data_sha256": "b" * 64,
            "csharp_sha256": "c" * 64, "metadata": self.action, "data_json": {"actionData": []}}

    def test_mismatched_database_blocks_page_action_and_record_queries(self):
        wrong = {"database_scope": "d" * 64}
        calls = [self.service.list_page_actions("job-task", expected_binding=wrong),
                 self.service.inspect_action("ACTION01", expected_binding=wrong),
                 self.service.inspect_control_flow("ACTION01", expected_binding=wrong),
                 self.service.get_records("business", filters=[], expected_binding=wrong)]
        for result in calls:
            self.assertEqual("evidence_binding_mismatch", result["status"])
            self.assertEqual(["database_scope"], result["mismatched_fields"])
        self.assertEqual([], self.repository.mock_calls)

    def test_page_identity_reused_into_action_and_wrong_page_blocks_design_load(self):
        expected = {**self.service._evidence_scope, "route": "job-task", "page_id": "page-id", "page_out_id": "page-out",
                    "source_kind": "cpm_snapshot", "artifact_role": "draft", "data_version_id": "draft-version"}
        result = self.service.list_page_actions("job-task", expected_binding=expected)
        self.repository.resolve_pages.assert_called_once_with("job-task", application_id="app")
        self.repository.list_page_actions.assert_called_once_with(self.page, limit=50, strict_application=True)
        action_binding = result["actions"][0]["evidence_binding"]
        result = self.service.inspect_action("ACTION01", expected_binding=action_binding)
        self.assertEqual("published", result["evidence_binding"]["artifact_role"])
        self.assertEqual("page-out", result["evidence_binding"]["page_out_id"])
        self.repository.load_design.reset_mock()
        self.repository.resolve_pages.return_value = [{**self.page, "page_id": "other-id", "route": "other", "out_id": "other-out"}]
        blocked = self.service.inspect_action("ACTION01", expected_binding=action_binding)
        self.assertEqual("evidence_binding_mismatch", blocked["status"])
        self.assertIn("page_id", blocked["unverified_fields"])
        self.repository.load_design.assert_not_called()

    def test_current_binding_does_not_fall_back_to_historical_design(self):
        binding = self.service.inspect_control_flow("ACTION01")["evidence_binding"]
        self.repository.load_design.reset_mock()
        self.repository.load_design.return_value.update(design_id="new-design", data_sha256="e" * 64)
        result = self.service.inspect_control_flow("ACTION01", design_id=binding["design_id"], expected_binding=binding)
        self.assertEqual("evidence_binding_mismatch", result["status"])
        self.assertIsNone(self.repository.load_design.call_args.kwargs["design_id"])
        self.assertFalse(self.repository.load_design.call_args.kwargs["include_deleted"])

    def test_database_record_scope_does_not_join_same_table_on_wrong_row(self):
        self.repository.get_records.return_value = {"rows": []}
        filters = [{"field": "id", "value": "qual-001"}]
        first = self.service.get_records("business", filters=filters)
        binding = first["evidence_binding"]
        self.assertEqual("records", binding["artifact_role"])
        self.assertNotIn("qual-001", str(binding))
        self.repository.get_records.reset_mock()
        wrong = self.service.get_records("business", filters=[{"field": "id", "value": "qual-002"}], expected_binding=binding)
        self.assertEqual(["record_scope_sha256"], wrong["mismatched_fields"])
        self.repository.get_records.assert_not_called()
        same = self.service.get_records("business", filters=filters, expected_binding=binding)
        self.assertEqual(binding, same["evidence_binding"])

    def test_declared_record_key_checks_values_and_distinguishes_cardinality(self):
        record_identity = {"entity_type": "qualification", "key_fields": ["qualification_id", "version"]}
        filters = [{"field": "qualification_id", "value": "q1"}, {"field": "version", "value": "01"}]
        self.repository.get_records.return_value = {"row_count": 1, "truncated": True, "rows": [{}]}
        result = self.service.get_records("qualification", filters=filters, record_identity=record_identity, limit=1)
        self.assertEqual("multiple_matches", result["record_identity_status"]["status"])
        self.assertEqual(2, result["record_identity_status"]["matched_at_least"])
        self.repository.get_records.return_value["truncated"] = False
        exact = self.service.get_records("qualification", filters=filters, record_identity=record_identity)
        self.assertEqual("single_match_for_key", exact["record_identity_status"]["status"])
        self.assertEqual(result["evidence_binding"]["record_key_sha256"], exact["evidence_binding"]["record_key_sha256"])
        additional = self.service.get_records("qualification", filters=filters + [{"field": "person", "value": "p1"}],
                                              record_identity=record_identity)
        self.assertEqual("single_match_with_additional_filters", additional["record_identity_status"]["status"])
        self.repository.get_records.reset_mock()
        with self.assertRaisesRegex(ValueError, "version requires one non-empty equality filter"):
            self.service.get_records("qualification", filters=filters[:1], record_identity=record_identity)
        self.repository.get_records.assert_not_called()

    def test_zero_rows_distinguish_key_absence_from_filter_miss(self):
        self.repository.get_records.return_value = {"row_count": 0, "rows": [], "truncated": False}
        identity = {"entity_type": "document_version", "key_fields": ["code", "version"]}
        key = [{"field": "code", "value": "DOC-162"}, {"field": "version", "value": "1.0"}]
        for filters, declared, scope, status in [
            ([{"field": "title", "operator": "like", "value": "%DOC-162/01%"}], None, "no_declared_key", "record_key_not_declared"),
            (key, identity, "key_only", "no_match"),
            (key + [{"field": "state", "value": "active"}], identity, "key_with_additional_filters", "no_match"),
        ]:
            with self.subTest(scope=scope):
                result = self.service.get_records("document_versions", filters=filters, record_identity=declared)
                self.assertEqual(scope, result["record_identity_status"]["filter_scope"])
                self.assertEqual(status, result["record_identity_status"]["status"])
                self.assertEqual(0, result["record_identity_status"]["matched_at_least"])
        self.assertEqual(3, self.repository.get_records.call_count)
