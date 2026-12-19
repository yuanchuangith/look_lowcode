from __future__ import annotations

import unittest

from gxp_core.call_flow import expand_calls
from gxp_core.canvas import CanvasInspector
from gxp_core.canvas_budget import canvas_payload, payload_size


GLOBAL = "self.globalVariables['selection_id']"


def node(key, element, **inputs):
    return {"key": key, "title": key, "elementKey": element,
            "paramsValue": {"inputParams": inputs}}


def assignment(key, target, value, **extra):
    return node(key, "SetVariableValue", variableName={"code": target},
                attributeValue={"code": value}, **extra)


def group(key, *nodes):
    return {"key": key, "title": key, "inputParams": [], "outputParams": [], "data": list(nodes)}


def snapshot(*groups, ref_id="root"):
    return {"design_id": ref_id + "-design", "version": "published",
            "metadata": {"ref_id": ref_id}, "data_json": {"actionData": list(groups)}}


class Repository:
    def __init__(self, children=None):
        self.children = children or {}

    def resolve_action(self, identifier):
        return [{"ref_id": identifier}] if identifier in self.children else []

    def load_design(self, ref_id, **kwargs):
        return self.children[ref_id]


def expand(root, **kwargs):
    return expand_calls(Repository(), CanvasInspector(), root, group="main", node_key=None,
                        version="published", at_time=None, **kwargs)


class CallFlowScopeTests(unittest.TestCase):
    def test_whole_entry_size_counts_sites_not_unique_groups_or_executions(self):
        child = snapshot(group("main", node("hint", "CustomExt"), node("ret", "ExitAction")), ref_id="child")
        root = snapshot(group("main", node("register", "ComponentEvent", action={"value": "open"}),
                    node("a", "CallAction", actionName={"value": "work"}),
                    node("b", "CallAction", actionName={"value": "work"})),
            group("work", node("public", "CallPublicAction", actionName={"id": "child"})),
            group("open", node("debug", "breakpoint"), node("return", "ExitAction")))
        evidence = {}
        expand_calls(Repository({"child": child}), CanvasInspector(), root, group=None, node_key=None,
                     scope="action", version="published", at_time=None, step_analysis=evidence)
        self.assertTrue(evidence["complete"])
        self.assertEqual({"child": "child-design"}, evidence["public_designs"])
        self.assertEqual([("main", 7), ("open", 1)], [(row["group_key"], row["steps"]) for row in evidence["entries"]])
        self.assertEqual(2, evidence["entries"][0]["contributions"][-1]["visits"])

    def test_partial_calls_do_not_report_a_complete_entry(self):
        root = snapshot(group("main", node("call", "CallPublicAction", actionName={"code": "missing"})))
        evidence = {}
        expand(root, step_analysis=evidence)
        self.assertFalse(evidence["complete"])
        self.assertEqual("public_unavailable", evidence["entries"][0]["unresolved"][0]["reason"])

    def test_large_graph_keeps_entry_count_and_coverage_together(self):
        root = snapshot(group("main", *(node(str(i), "CallAction", actionName={"value": "missing"})
                                        for i in range(190))))
        evidence = {}
        flow = expand(root, step_analysis=evidence)
        response = canvas_payload({"call_flow": flow, "step_analysis": evidence}, 8192,
                                  identifier="root", tool="inspect_control_flow")
        self.assertLessEqual(payload_size(response), 8192)
        self.assertTrue(response["step_analysis"]["details_omitted"])
        entry = response["step_analysis"]["entries"][0]
        self.assertEqual(190, entry["steps"])
        self.assertFalse(entry["complete"])

    def test_global_identity_is_shared_but_local_and_property_targets_stay_distinct(self):
        root = snapshot(
            group("main", assignment("fresh", GLOBAL, "newId"),
                  assignment("local-main", "selection_id", "newId"),
                  node("call", "CallAction", actionName={"value": "resolve-owner"})),
            group("resolve-owner", assignment("restore", "globalVariables.selection_id", "savedId"),
                  assignment("local-child", "selection_id", "savedId"),
                  assignment("property", GLOBAL, "newLabel", attributeName="label")))
        inspector = CanvasInspector()
        graph = inspector.inspect_control_flow(root["data_json"], scope="action")["graph"]
        globals_ = [item for item in graph["nodes"] if item.get("variable_scope") == "global"]
        roots = [item for item in globals_ if item["property_path"] == []]
        self.assertEqual(1, len(roots))
        self.assertEqual(2, len([edge for edge in graph["edges"] if edge["type"] == "assigns" and edge["target"] == roots[0]["id"]]))
        self.assertEqual(1, len([item for item in globals_ if item["property_path"] == ["label"]]))
        self.assertEqual(2, len([item for item in graph["nodes"] if item.get("variable_scope") == "local" and item.get("name") == "selection_id"]))

        flow = expand(root)
        self.assertEqual("ok", flow["status"])
        globals_ = [item for item in flow["nodes"] if item.get("variable_scope") == "global"]
        self.assertEqual(1, len([item for item in globals_ if item["property_path"] == []]))
        self.assertEqual(1, len([item for item in globals_ if item["property_path"] == ["label"]]))
        self.assertEqual(2, len([item for item in flow["nodes"] if item.get("variable_scope") == "local" and item.get("name") == "selection_id"]))

    def test_public_actions_do_not_inherit_a_shared_global_identity(self):
        root = snapshot(group("main", assignment("fresh", GLOBAL, "newId"),
                        node("call", "CallPublicAction", actionName={"code": "child"})))
        child = snapshot(group("main", assignment("restore", GLOBAL, "savedId")), ref_id="child")
        flow = expand_calls(Repository({"child": child}), CanvasInspector(), root, group="main", node_key=None,
                            version="published", at_time=None)
        globals_ = [item for item in flow["nodes"] if item.get("variable_scope") == "global"]
        self.assertEqual("ok", flow["status"])
        self.assertEqual(2, len(globals_))
        self.assertEqual({"root@root-design", "child@child-design"}, {item["scope"] for item in globals_})

    def test_selected_if_block_and_call_expansion_use_the_same_root_nodes(self):
        root = snapshot(group("main",
            node("gate", "IfCondition", condition={"Logic": "And", "Filters": [{
                "target": {"code": "enabled"}, "equalTo": "Equal", "value": {"code": "true"}}]}),
            node("call-owner", "CallAction", actionName={"value": "resolve-owner"}),
            node("end-gate", "IfEnd"), assignment("outside", GLOBAL, "unrelatedId")),
            group("resolve-owner", assignment("restore", GLOBAL, "savedId")))
        inspector = CanvasInspector()
        tree = inspector.inspect_control_flow(root["data_json"], group="main", node_key="gate", render="tree")
        flow = expand_calls(Repository(), inspector, root, group="main", node_key="gate", version="published", at_time=None)
        selected_nodes = {item["node_key"] for item in tree["graph"]["nodes"] if item["type"] == "canvas"}
        self.assertEqual({"gate", "call-owner", "end-gate"}, selected_nodes)
        self.assertEqual(selected_nodes, set(flow["selected_scope"]["groups"][0]["node_keys"]))
        self.assertTrue(any(item.get("node_key") == "restore" for item in flow["nodes"]))
        self.assertFalse(any(item.get("node_key") == "outside" for item in flow["nodes"]))
        self.assertTrue(any(edge["type"] == "calls" for edge in flow["edges"]))
        self.assertEqual("ok", flow["status"])

    def test_default_entry_action_scope_missing_node_and_limits_are_explicit(self):
        root = snapshot(group("main", assignment("main-write", GLOBAL, "newId")),
                        group("other", assignment("other-write", GLOBAL, "savedId")))
        main = expand_calls(Repository(), CanvasInspector(), root, group=None, node_key=None,
                            version="published", at_time=None)
        self.assertEqual("main", main["selected_scope"]["group"])
        self.assertEqual(["main"], [item["group_key"] for item in main["selected_scope"]["groups"]])
        action = expand_calls(Repository(), CanvasInspector(), root, group=None, node_key=None,
                              version="published", at_time=None, scope="action")
        self.assertEqual({"main", "other"}, {item["group_key"] for item in action["selected_scope"]["groups"]})
        missing = expand_calls(Repository(), CanvasInspector(), root, group="main", node_key="missing",
                               version="published", at_time=None)
        self.assertEqual("partial", missing["status"])
        self.assertEqual("entry_scope_unresolved", missing["unresolved"][0]["reason"])
        limited = expand(root, max_nodes=1)
        self.assertEqual("partial", limited["status"])
        self.assertIn("nodes", limited["limits_reached"])

    def test_dynamic_property_write_stays_unresolved_instead_of_writing_the_root(self):
        root = snapshot(group("main", assignment("dynamic", GLOBAL, "value", attributeName="labels[index]")))
        graph = CanvasInspector().inspect_control_flow(root["data_json"], group="main")["graph"]
        self.assertFalse(any(item.get("variable_scope") == "global" for item in graph["nodes"]))
        self.assertEqual("unresolved_attribute_name", graph["unresolved_variables"][0]["reason"])
        flow = expand(root)
        self.assertEqual("partial", flow["status"])
        self.assertFalse(any(item.get("variable_scope") == "global" for item in flow["nodes"]))
        self.assertTrue(any(item["reason"] == "variable_access_unresolved" for item in flow["unresolved"]))


if __name__ == "__main__":
    unittest.main()
