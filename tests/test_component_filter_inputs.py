from __future__ import annotations

import json
import unittest

from gxp_core.canvas import CanvasInspector, node_facts
from gxp_core.canvas_references import expression_variable_accesses, variable_access
from gxp_core.canvas_budget import payload_size
from gxp_core.service import GxpReadonlyService


GLOBAL_IDS = "self.globalVariables['selection_ids']"


def node(key, element, inputs=None, title=None):
    return {"key": key, "title": title or element, "elementKey": element,
            "paramsValue": {"inputParams": inputs or {}}}


def assignment(key, target, value):
    return node(key, "SetVariableValue", {
        "variableName": {"code": target}, "attributeValue": {"code": value},
    })


def data_filter(expression, *, operand_kind="custom"):
    return node("picker-filter", "DataFilter", {
        "name": {"value": "picker", "label": "Selection", "componentType": "EformDynamicList"},
        "whereConditions": {"Logic": "And", "Filters": [{
            "Field": "items.id", "Operator": "Any",
            "ParamInput": {"code": expression, "paramTypes": operand_kind},
        }]},
    })


def group(key, *nodes, title=None):
    return {"key": key, "title": title or key, "data": list(nodes)}


def service_for(design):
    class Repository:
        def resolve_action(self, identifier):
            return [{"ref_id": "fixture-action"}]

        def load_design(self, ref_id, **kwargs):
            return {"design_id": "fixture-design", "version": "published", "data_sha256": "fixture-data",
                    "metadata": {"ref_id": ref_id}, "data_json": design}

    service = object.__new__(GxpReadonlyService)
    service.repository, service.inspector = Repository(), CanvasInspector()
    return service


class ComponentFilterInputTests(unittest.TestCase):
    def test_global_input_exposes_new_assignment_and_old_value_in_called_group(self):
        design = {"actionData": [
            group("main", assignment("fresh-ids", GLOBAL_IDS, "queryResults.map(item => item.id).join(',')"),
                  data_filter(GLOBAL_IDS),
                  node("if-call", "IfCondition", {"condition": {"Filters": [{
                      "target": {"code": "needsOwner"}, "equalTo": "Equal", "value": {"code": "true"},
                  }]}}),
                  node("call-owner", "CallAction", {"actionName": {"value": "resolve-owner", "label": "Resolve owner"}}),
                  node("end-call", "IfEnd")),
            group("resolve-owner", node("if-old", "IfCondition", {"condition": {"Filters": [{
                "target": {"code": "useSavedValue"}, "equalTo": "Equal", "value": {"code": "true"},
            }]}}), assignment("restore-saved", GLOBAL_IDS, "relatedAttributes.GetFormData('selection_id')"),
                  node("end-old", "IfEnd"), title="Resolve owner"),
            group("custom", node("custom-code", "CustomCode", {"code": "SetValues();"})),
        ]}
        result = CanvasInspector().inspect_component_filters(design, "picker")
        self.assertEqual(1, result["writer_count"])
        writer = result["writers"][0]
        self.assertEqual(["fresh-ids", "restore-saved"], [item["node_key"] for item in writer["input_assignment_candidates"]])
        old = writer["input_assignment_candidates"][1]
        self.assertEqual({"scope": "global", "name": "selection_ids"}, old["input_variable"])
        self.assertEqual(2, old["canvas_line"])
        self.assertEqual("relatedAttributes.GetFormData('selection_id')", old["assignment_value"])
        self.assertEqual("useSavedValue Equal true", old["parent_conditions"][0]["condition"])
        self.assertEqual("valid", old["control_flow"]["structure_status"])
        self.assertEqual("call-owner", old["call_sites"][0]["node_key"])
        self.assertEqual("needsOwner Equal true", old["call_sites"][0]["parent_conditions"][0]["condition"])
        self.assertFalse(writer["input_assignment_coverage"]["runtime_verified"])
        self.assertEqual("selected_action_design", writer["input_assignment_coverage"]["scope"])
        self.assertTrue(writer["input_assignment_coverage"]["dynamic_code_unresolved"])
        self.assertEqual(["SetVariableValue"], writer["input_assignment_coverage"]["supported_assignment_node_types"])
        self.assertEqual("custom-code", writer["input_assignment_coverage"]["dynamic_code_nodes"][0]["node_key"])

        summary = service_for(design).inspect_component_filters("fixture-action", "picker", max_output_bytes=32768)
        self.assertFalse(summary["evidence_complete"])
        brief = summary["writers"][0]
        self.assertEqual("main", brief["action_group"])
        self.assertEqual(2, brief["canvas_line"])
        self.assertEqual(2, brief["input_assignment_candidate_count"])
        self.assertEqual(["main/fresh-ids", "resolve-owner/restore-saved"], brief["input_assignment_refs"])
        catalog = {item["candidate_id"]: item for item in summary["input_assignment_catalog"]}
        self.assertEqual("restore-saved", catalog["resolve-owner/restore-saved"]["node_key"])
        self.assertEqual(old["assignment_value"], catalog["resolve-owner/restore-saved"]["assignment_value"])
        self.assertNotIn("paramsValue", brief)
        self.assertNotIn("input_assignment_candidates", brief)
        self.assertNotIn("parent_conditions", catalog["resolve-owner/restore-saved"])
        self.assertEqual(1, catalog["resolve-owner/restore-saved"]["parent_count"])
        self.assertEqual(1, len(catalog["resolve-owner/restore-saved"]["call_sites"]))

    def test_atomic_property_targets_are_not_reported_as_whole_variable_writes(self):
        design = {"actionData": [group("main", data_filter(GLOBAL_IDS),
            assignment("indexed", GLOBAL_IDS, "freshIds"),
            assignment("attribute", "self.globalVariables.selection_ids", "freshIds"),
            assignment("arithmetic", GLOBAL_IDS + " + 'suffix'", "savedIds"),
            assignment("nested", GLOBAL_IDS + ".nested", "savedIds"),
            assignment("literal", '"self.globalVariables[\'selection_ids\']"', "savedIds"))]}
        writer = CanvasInspector().inspect_component_filters(design, "picker")["writers"][0]
        self.assertEqual(["indexed", "attribute", "nested"], [item["node_key"] for item in writer["input_assignment_candidates"]])
        self.assertEqual("property", writer["input_assignment_candidates"][2]["write_kind"])
        self.assertEqual(["nested"], writer["input_assignment_candidates"][2]["assignment_access"]["path"])

    def test_comments_do_not_hide_the_assignment_in_default_summary(self):
        design = {"actionData": [
            group("main", data_filter(GLOBAL_IDS)),
            group("resolve", assignment("restore-saved", GLOBAL_IDS, "relatedAttributes.GetFormData('selection_id')")),
            group("notes", *(node(f"note-{index}", "CustomExt", {"content": "Explain this step"}) for index in range(50)),
                  node("empty-code", "CustomCode"), node("comment-code", "CustomCode", {"code": "// no execution\n/* only a comment */"})),
        ]}
        summary = service_for(design).inspect_component_filters("fixture-action", "picker")
        self.assertLessEqual(payload_size(summary), 16384)
        self.assertNotIn("record_value_page", summary)
        self.assertEqual("restore-saved", summary["input_assignment_catalog"][0]["node_key"])
        self.assertEqual(["resolve/restore-saved"], summary["writers"][0]["input_assignment_refs"])
        self.assertNotIn("input_assignment_coverage", summary["writers"][0])

    def test_local_input_only_matches_assignments_in_same_group(self):
        design = {"actionData": [
            group("main", assignment("local-new", "selection_ids", "queryResults"), data_filter("selection_ids")),
            group("other", assignment("local-old", "selection_ids", "savedIds"),
                  assignment("global-old", GLOBAL_IDS, "savedIds")),
        ]}
        writer = CanvasInspector().inspect_component_filters(design, "picker")["writers"][0]
        self.assertEqual(["local-new"], [item["node_key"] for item in writer["input_assignment_candidates"]])
        self.assertEqual({"scope": "local", "name": "selection_ids", "group_key": "main"},
                         writer["input_assignment_candidates"][0]["input_variable"])

    def test_quoted_text_and_typed_literals_are_not_variable_references(self):
        for expression, kind in (("'selection_ids'", "custom"), ('"self.globalVariables[\'selection_ids\']"', "custom"),
                                 ("selection_ids", "literal"), ("selection_ids", "dictionaryVariable")):
            with self.subTest(expression=expression, kind=kind):
                design = {"actionData": [group("main", assignment("local", "selection_ids", "savedIds"),
                                               assignment("global", GLOBAL_IDS, "savedIds"),
                                               data_filter(expression, operand_kind=kind))]}
                writer = CanvasInspector().inspect_component_filters(design, "picker")["writers"][0]
                self.assertEqual([], writer["input_assignment_candidates"])

    def test_large_assignment_catalog_uses_existing_lossless_envelope_pages(self):
        assignments = [assignment(f"write-{index}", GLOBAL_IDS, "saved" + str(index) + "x" * 700) for index in range(24)]
        design = {"actionData": [group("main", data_filter(GLOBAL_IDS), *assignments)]}
        service = service_for(design)
        args = {"max_output_bytes": 8192, "response_detail": "summary"}
        page = service.inspect_component_filters("fixture-action", "picker", **args)
        self.assertFalse(page["envelope_complete"])
        chunks = []
        while True:
            self.assertLessEqual(payload_size(page), 8192)
            self.assertEqual(1, page["total_count"])
            self.assertFalse(page["response_complete"])
            self.assertFalse(page["evidence_complete"])
            if "envelope_value_page" in page:
                value = page["envelope_value_page"]
                self.assertEqual(sum(map(len, chunks)), value["offset"])
                chunks.append(value["text"])
            if not page["has_more"]:
                break
            page = service.inspect_component_filters("fixture-action", "picker", **args, cursor=page["next_cursor"])
        restored = json.loads("".join(chunks))
        self.assertEqual(24, len(restored["input_assignment_catalog"]))
        self.assertEqual([f"write-{index}" for index in range(24)],
                         [item["node_key"] for item in restored["input_assignment_catalog"]])
        self.assertEqual(1, len(CanvasInspector().inspect_component_filters(design, "picker")["writers"]))

    def test_attribute_write_retains_real_target_and_excludes_sibling_properties(self):
        target = "self.globalVariables['selected']"
        title = assignment("set-title", target, "'new title'")
        title["paramsValue"]["inputParams"]["attributeName"] = "title"
        relevant = assignment("set-id", target, "newId")
        relevant["paramsValue"]["inputParams"]["attributeName"] = "id"
        whole = assignment("replace-object", target, "newSelection")
        facts = node_facts(title)
        self.assertEqual(target + ".title", facts["assignment_target"])
        self.assertEqual(["title"], facts["assignment_access"]["path"])
        self.assertNotIn("assignment_target_type", facts)
        result = CanvasInspector().inspect_component_filters({"actionData": [group("main", title, relevant, whole,
            data_filter(target + ".id"))]}, "picker")["writers"][0]
        self.assertEqual(["set-id", "replace-object"], [item["node_key"] for item in result["input_assignment_candidates"]])
        self.assertEqual(["property", "whole_variable"], [item["write_kind"] for item in result["input_assignment_candidates"]])

    def test_nested_object_named_self_does_not_alias_runtime_globals(self):
        design = {"actionData": [group("main", assignment("real-global", GLOBAL_IDS, "newIds"),
            data_filter("other.self.globalVariables['selection_ids']"))]}
        writer = CanvasInspector().inspect_component_filters(design, "picker")["writers"][0]
        self.assertEqual([], writer["input_assignment_candidates"])
        access = variable_access("other.self.globalVariables['selection_ids']")
        self.assertEqual(("local", "other", ["self", "globalVariables", "selection_ids"]),
                         (access["scope"], access["name"], access["path"]))

    def test_dynamic_property_and_global_keys_remain_unresolved(self):
        unknown = assignment("dynamic-target", "self.globalVariables[key]", "newId")
        attribute = assignment("dynamic-attribute", GLOBAL_IDS, "newId")
        attribute["paramsValue"]["inputParams"]["attributeName"] = "[key]"
        design = {"actionData": [group("main", unknown, attribute, data_filter(GLOBAL_IDS + "[field]"))]}
        writer = CanvasInspector().inspect_component_filters(design, "picker")["writers"][0]
        self.assertEqual([], writer["input_assignment_candidates"])
        coverage = writer["input_assignment_coverage"]
        self.assertEqual(1, len(coverage["unresolved_filter_inputs"]))
        self.assertEqual(2, len(coverage["unresolved_assignment_targets"]))
        self.assertIsNone(variable_access("self.globalVariables[key]")["name"])
        self.assertIsNone(variable_access("self.globalVariables[`prefix${key}`]")["name"])
        self.assertFalse(variable_access(GLOBAL_IDS + "[field]")["path_complete"])

    def test_shared_access_identity_preserves_atomic_roots_and_paths(self):
        for source in ("self.globalVariables['selected'].id", 'globalVariables.selected["id"]'):
            access = variable_access(source)
            self.assertEqual(("global", "selected", ["id"], True),
                             (access["scope"], access["name"], access["path"], access["path_complete"]))
        self.assertEqual("selected", variable_access(r"self.globalVariables['\u0073elected']")["name"])
        self.assertIsNone(variable_access(GLOBAL_IDS + " + suffix"))
        self.assertEqual([], expression_variable_accesses("'selection_ids'"))
        reads = expression_variable_accesses(GLOBAL_IDS + " + other.id")
        self.assertEqual([("global", "selection_ids", []), ("local", "other", ["id"])],
                         [(item["scope"], item["name"], item["path"]) for item in reads])

    def test_shared_candidates_are_not_repeated_in_every_filter_summary(self):
        filters = []
        for index in range(5):
            current = data_filter(GLOBAL_IDS)
            current["key"] = "filter-" + str(index)
            filters.append(current)
        design = {"actionData": [group("main", assignment("fresh", GLOBAL_IDS, "newIds"), *filters),
                                  group("child", assignment("saved", GLOBAL_IDS, "savedIds"))]}
        page = service_for(design).inspect_component_filters("fixture-action", "picker")
        self.assertEqual(5, page["returned_count"])
        self.assertEqual(2, len(page["input_assignment_catalog"]))
        self.assertTrue(all(len(item["input_assignment_refs"]) == 2 for item in page["writers"]))
        self.assertTrue(all("input_assignment_candidates" not in item for item in page["writers"]))


if __name__ == "__main__":
    unittest.main()
