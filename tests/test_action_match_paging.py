from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import unittest
from unittest.mock import patch

from gxp_core.canvas import CanvasInspector, node_facts
from gxp_core.canvas_budget import payload_size
from gxp_core.service import GxpReadonlyService


def assignment(key, value="relatedAttributes.GetFormData('selection_id')"):
    return {"key": key, "elementKey": "SetVariableValue", "paramsValue": {"inputParams": {
        "variableName": {"code": "self.globalVariables['selection_id']"},
        "attributeValue": {"code": value},
    }}}


def group(key, nodes):
    return {"key": key, "title": "Group " + key, "data": nodes}


class Repository:
    def __init__(self, groups):
        self.reads = []
        self.current_id = "current"
        data = {"actionData": groups}
        self.designs = {
            "current": self.snapshot(data, "current", False),
            "historical": self.snapshot(data, "historical", True),
        }

    @staticmethod
    def snapshot(data, design_id, deleted):
        return {"design_id": design_id, "version": "published", "is_deleted": deleted,
                "data_json": data, "data_sha256": hashlib.sha256(json.dumps(data).encode()).hexdigest(),
                "metadata": {"ref_id": "ref", "action_code": "ACTION"}}

    def resolve_action(self, identifier):
        return [{"ref_id": "ref", "action_code": "ACTION"}]

    def load_design(self, ref_id, **kwargs):
        self.reads.append(kwargs)
        return deepcopy(self.designs[kwargs.get("design_id") or self.current_id])


def service_with(groups):
    service = object.__new__(GxpReadonlyService)
    service.repository = Repository(groups)
    service.inspector = CanvasInspector()
    return service


class ActionMatchPagingTests(unittest.TestCase):
    def test_page_counts_every_match_but_only_extracts_needed_facts(self):
        service = service_with([group("main", [assignment(f"n{i}") for i in range(300)])])
        with patch("gxp_core.canvas.node_facts", wraps=node_facts) as facts:
            first = service.inspect_action("ACTION", group="main", max_nodes=4, include_params=True)
            self.assertEqual(4, facts.call_count)
            self.assertEqual(300, first["matched_node_count"])
            self.assertTrue(first["params_omitted"])
            self.assertTrue(all("paramsValue" not in row for row in first["nodes"]))
            self.assertTrue(all(row["facts"]["reference_count"] for row in first["nodes"]))
            second = service.inspect_action(**first["next_read"][0]["arguments"])
            self.assertEqual(["n4", "n5", "n6", "n7"], [row["node_key"] for row in second["nodes"]])
            self.assertLessEqual(facts.call_count, 12)  # First page hints and the current page.
        focused = service.inspect_action("ACTION", group="main", focus_fields=["selection_id"], max_nodes=4)
        self.assertEqual(300, focused["field_match_count"])
        self.assertIn("references", focused["nodes"][0]["facts"])

    def test_expansion_only_reads_selected_facts_but_validates_whole_group(self):
        service = service_with([group("main", [assignment(f"n{i}") for i in range(50)])])
        control = service.inspector.control_flow
        with patch.object(control, "resolve_scope", wraps=control.resolve_scope) as resolve, \
             patch("gxp_core.call_flow.node_facts", wraps=node_facts) as facts:
            result = service.inspect_control_flow("ACTION", group="main", node_key="n40", follow_calls=True)
            self.assertEqual(1, resolve.call_count)
            self.assertEqual(1, facts.call_count)
            self.assertEqual(["n40"], result["call_flow"]["selected_scope"]["groups"][0]["node_keys"])
            self.assertEqual(50, result["step_analysis"]["entries"][0]["steps"])
        invalid = service_with([group("main", [assignment("n40"), {"key": "bad", "elementKey": "IfEnd"}])])
        result = invalid.inspect_control_flow("ACTION", group="main", node_key="n40", follow_calls=True)
        self.assertEqual("invalid_control_structure", result["call_flow"]["unresolved"][0]["reason"])

    def collect(self, service, **request):
        nodes, fragments = [], {}
        first = None
        for _ in range(1000):
            page = service.inspect_action(**{"identifier": "ACTION", **request})
            if first is None:
                first = page
            self.assertLessEqual(payload_size(page), request.get("max_output_bytes", 32768))
            self.assertEqual(first["matched_node_count"], page["matched_node_count"])
            self.assertEqual(first["scanned_node_count"], page["scanned_node_count"])
            nodes.extend(page["nodes"])
            if "record_value_page" in page:
                self.assertFalse(page["response_complete"])
                self.assertFalse(page["evidence_complete"])
                value = page["record_value_page"]
                parts = fragments.setdefault(value["record_index"], [])
                self.assertEqual(sum(map(len, parts)), value["offset"])
                parts.append(value["text"])
                if sum(map(len, parts)) == value["total_characters"]:
                    restored = json.loads("".join(parts))
                    self.assertEqual(restored["group_key"], page["record_location"]["group_key"])
                    nodes.append(restored)
            if not page["match_page"]["has_more"]:
                return first, nodes
            reads = [item["arguments"] for item in page["next_read"] if item["arguments"].get("match_cursor")]
            self.assertEqual(1, len(reads))
            request = reads[0]
        self.fail("Action match pagination did not terminate")

    def test_nine_matches_keep_their_facts_instead_of_recursively_clipping_them(self):
        service = service_with([group("main", [assignment(f"n{index}") for index in range(9)])])
        first, nodes = self.collect(service, terms=["selection_id"], focus_fields=["selection_id"], max_nodes=100)
        self.assertEqual(9, first["matched_node_count"])
        self.assertTrue(first["nodes"])
        self.assertEqual([f"n{index}" for index in range(9)], [node["node_key"] for node in nodes])
        for item in nodes:
            self.assertEqual("relatedAttributes.GetFormData('selection_id')", item["facts"]["assignment_value"])
            self.assertTrue(item["facts"]["references"])

    def test_fifty_matches_recover_the_later_child_group(self):
        service = service_with([group("main", [assignment(f"n{index}") for index in range(49)]),
                                group("child", [assignment("restore-saved")])])
        first, nodes = self.collect(service, terms=["selection_id"], focus_fields=["selection_id"], max_nodes=100)
        self.assertEqual(50, first["matched_node_count"])
        self.assertEqual(50, len(nodes))
        self.assertEqual(("child", "restore-saved", 0, 1),
                         tuple(nodes[-1][key] for key in ("group_key", "node_key", "internal_index", "canvas_line")))

    def test_matches_beyond_max_nodes_remain_discoverable_without_changing_group_indexes(self):
        service = service_with([group("main", [assignment(f"n{index}") for index in range(105)]),
                                group("child", [assignment(f"tail-{index}") for index in range(16)])])
        first, nodes = self.collect(service, terms=["selection_id"], max_nodes=7, max_output_bytes=8192)
        self.assertEqual(121, first["matched_node_count"])
        self.assertEqual(121, len(nodes))
        self.assertEqual(121, len({(node["group_key"], node["node_key"]) for node in nodes}))
        self.assertEqual(0, nodes[105]["internal_index"])
        self.assertEqual(1, nodes[105]["canvas_line"])
        self.assertEqual(15, nodes[-1]["internal_index"])

    def test_oversized_focus_node_keeps_complete_reference_evidence_in_fragments(self):
        value = "'" + "中文😀\\\"" * 1200 + "' + selection_id"
        service = service_with([group("main", [assignment("large", value), assignment("after")])])
        first, nodes = self.collect(service, terms=["selection_id"], focus_fields=["selection_id"],
                                    include_params=True, max_output_bytes=8192)
        self.assertIn("record_value_page", first)
        self.assertEqual(["large", "after"], [item["node_key"] for item in nodes])
        restored = nodes[0]
        self.assertEqual(value, restored["facts"]["assignment_value"])
        self.assertEqual(value, restored["paramsValue"]["inputParams"]["attributeValue"]["code"])
        self.assertTrue(any(item["symbol"] == "selection_id" and item["role"] == "read"
                            for item in restored["facts"]["references"]))

    def test_current_design_pin_keeps_batch_guidance_and_history_never_switches_to_current(self):
        service = service_with([group("main", [assignment(f"n{index}") for index in range(3)])])
        current = service.inspect_action("ACTION", group="main", node_key="n0", design_id="current")
        self.assertEqual("current", current["next_read"][0]["arguments"]["design_id"])
        self.assertIn("targets", current["next_read"][0]["arguments"])
        verified = service.inspect_action("ACTION", group="main", node_key="n0", design_id="current",
                                          expected_binding=current["evidence_binding"])
        self.assertIn("targets", verified["next_read"][0]["arguments"])

        historical, nodes = self.collect(service, design_id="historical", terms=["selection_id"],
                                         max_nodes=1, max_output_bytes=8192)
        self.assertEqual("historical", historical["design"]["design_id"])
        self.assertEqual(3, len(nodes))
        self.assertFalse(any("targets" in item["arguments"] for item in historical.get("next_read", [])))
        self.assertEqual("historical", service.repository.reads[-1]["design_id"])

    def test_match_cursor_rejects_changed_queries_sources_and_other_read_modes(self):
        service = service_with([group("main", [assignment(f"n{index}") for index in range(4)])])
        first = service.inspect_action("ACTION", terms=["selection_id"], max_nodes=1)
        args = first["next_read"][0]["arguments"]
        with self.assertRaisesRegex(ValueError, "MATCH_CURSOR"):
            service.inspect_action(**{**args, "terms": ["different"]})
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            service.inspect_action(**{**args, "targets": [{"group_key": "main", "node_key": "n0"}]})
        with self.assertRaisesRegex(ValueError, "cannot be combined"):
            service.inspect_action(**{**args, "value_path": "/paramsValue"})
        with self.assertRaisesRegex(ValueError, "nonempty"):
            service.inspect_action("ACTION", match_cursor="")
        service.repository.designs["current"]["data_sha256"] = "b" * 64
        changed = service.inspect_action(**args)
        self.assertEqual("evidence_binding_mismatch", changed["status"])
        self.assertNotIn("nodes", changed)


if __name__ == "__main__":
    unittest.main()
