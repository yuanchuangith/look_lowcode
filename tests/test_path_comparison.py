"""Static DMS/RMS examples. Expectations are independent fixture rules, not deployment policy."""
from __future__ import annotations

from copy import deepcopy
import json
import unittest

from diagnostic_fixture import FixtureDatabase
from gxp_core.canvas_budget import payload_size
from gxp_core.service import GxpReadonlyService
from test_control_flow import block_node as node, predicate


# (action, expected consequence, combine, predicates, four independent examples).
# The first pair of inputs distinguishes a single inverted operator and AND/OR drift.
FAMILIES = [
    ("DMSADD01", "ExitAction", "And", [("draft", "Equal", "true"), ("choice", "EqualNull", None)],
     [(True, "Y", False), (True, "", True), (True, None, True), (False, "", False)]),
    ("DMSREV01", "UpdateData", "And", [("source", "Equal", "'V1'"), ("ownOrg", "Equal", "true")],
     [("V1", True, True), ("", True, False), ("V2", True, False), ("V1", False, False)]),
    ("DMSFLOW1", "UpdateData", "And", [("task", "Equal", "'last'"), ("operation", "Equal", "'approve'")],
     [("last", "approve", True), ("last", "", False), ("last", "cancel", False), ("draft", "approve", False)]),
    ("RMSTEMP1", "ExitAction", "Or", [("stale", "Equal", "true"), ("duplicate", "Equal", "true")],
     [(False, False, False), (True, True, True), (False, True, True), (True, False, True)]),
    ("RMSPAPER", "AddNewData", "And", [("copies", "GreaterThan", "0"), ("existing", "Equal", "0")],
     [(2, 0, True), (0, 0, False), (-1, 0, False), (1, 1, False)]),
    ("RMSBATCH", "UpdateData", "And", [("mainFailed", "Equal", "false"), ("inScope", "Equal", "true")],
     [(False, True, True), (True, False, False), (True, True, False), (False, False, False)]),
]


def service_for(nodes, *, action="DMSADD01", children=()):
    database = FixtureDatabase()
    database.actions[0]["action_code"] = action
    data = {"actionData": [{"key": "main", "title": "主动作", "actionType": "js", "data": nodes}, *children]}
    for row in database.versions:
        row["data"] = json.dumps(data)
    return GxpReadonlyService(database)


def inspect(nodes, inputs, expectations, *, children=(), **options):
    reply = service_for(nodes, children=children).inspect_control_flow(
        "DMSADD01", group="main", scenarios={"sample": inputs}, expected_paths={"sample": expectations},
        include_relations=False, render="tree", **options)
    return reply, reply["path_comparison"]["cases"][0]


def assignment(key, field="status"):
    return node(key, "SetVariableValue", variableName={"code": "row"}, attributeName=field,
                attributeValue={"code": "'ready'"})


class PathComparisonTests(unittest.TestCase):
    def test_six_families_24_examples_and_12_faults(self):
        for code, kind, logic, predicates, examples in FAMILIES:
            branch = node("gate", "IfCondition", filters=[predicate(*p) for p in predicates])
            branch["paramsValue"]["inputParams"]["condition"]["Logic"] = logic
            cases = {str(i): {predicates[0][0]: a, predicates[1][0]: b} for i, (a, b, _) in enumerate(examples)}
            expectations = {str(i): {"effect": expected, "entry": True}
                            for i, (_, _, expected) in enumerate(examples)}
            for mutation in ("original", "operand", "connective"):
                with self.subTest(code=code, mutation=mutation):
                    changed = deepcopy(branch)
                    tree = changed["paramsValue"]["inputParams"]["condition"]
                    if mutation == "operand":
                        first = tree["Filters"][0]
                        first["equalTo"] = "LessThan" if first["equalTo"] == "GreaterThan" else "NotEqual"
                    if mutation == "connective":
                        tree["Logic"] = "Or" if logic == "And" else "And"
                    nodes = [node("entry", "SetVariable"), changed, node("effect", kind), node("end", "IfEnd")]
                    service = service_for(nodes, action=code)
                    options = dict(group="main", scenarios=cases, render="tree", include_relations=False,
                                   max_output_bytes=65536)
                    prior = service.inspect_control_flow(code, **options)
                    result = service.inspect_control_flow(code, **options, expected_paths=expectations)
                    self.assertNotIn("path_comparison", prior)
                    self.assertEqual(prior["scenario_matrix"], result["scenario_matrix"])
                    report = result["path_comparison"]
                    self.assertEqual((code, "root", False), (report["action_code"], report["ref_id"], report["runtime_verified"]))
                    self.assertEqual(4, len(report["cases"]))
                    mismatches = [c for c in report["cases"] if c["status"] == "diverged"]
                    self.assertEqual(bool(mismatches), mutation != "original")
                    self.assertFalse(any(c["status"] == "incomplete" for c in report["cases"]))
                    for row in mismatches:
                        item = row["first_difference"]
                        self.assertEqual("entry", row["last_match"]["node_key"])
                        self.assertEqual(("main", "gate", 2), tuple(item["at"][k] for k in ("group_key", "node_key", "canvas_line")))
                        self.assertEqual("effect", item["checkpoint"]["node_key"])
                        self.assertEqual("branch_excluded" if item["expected"] else "branch_selected", item["reason"])

    def test_unknown_is_not_false_or_a_later_known_defect(self):
        nodes = [node("only", "IfCondition", filters=[predicate("orgId", "Equal", "'A'")]),
                 node("write", "UpdateData"), node("end", "IfEnd"), node("later", "SetVariable")]
        result, row = inspect(nodes, {}, {"later": False, "write": False})
        self.assertEqual("incomplete", row["status"])
        self.assertEqual("only", row["unresolved_at"]["node_key"])
        self.assertIsNone(row["first_difference"])
        self.assertIn("checkpoint_evidence_unresolved", [g["code"] for g in result["evidence_gaps"]])
        self.assertEqual("checkpoint_not_found", inspect(nodes, {}, {"oldKey": False})[1]["reason"])
        self.assertEqual("group_or_structure_unresolved", inspect(nodes[:2], {"orgId": "A"}, {"write": False})[1]["reason"])

    def test_prior_exit_and_sibling_arm_are_not_false_predicates(self):
        nodes = [node("gate", "IfCondition", filters=[predicate("cancel", "Equal", "true")]),
                 node("exit", "ExitAction"), node("other", "Else"), node("approve", "UpdateData"),
                 node("end", "IfEnd"), node("complete", "UpdateData")]
        row = inspect(nodes, {"cancel": True}, {"complete": True})[1]
        self.assertEqual("prior_action_exit", row["first_difference"]["reason"])
        self.assertEqual("exit", row["first_difference"]["at"]["node_key"])
        del nodes[1]
        row = inspect(nodes, {"cancel": True}, {"approve": True})[1]
        self.assertEqual("earlier_arm_selected", row["first_difference"]["reason"])
        self.assertEqual("gate", row["first_difference"]["at"]["node_key"])

    def test_last_write_is_scoped_and_does_not_claim_actual_data(self):
        nodes = [assignment("ready"), assignment("other", "other"),
                 node("onFailure", "IfCondition", filters=[predicate("failed", "Equal", "true")]),
                 assignment("clear"), node("end", "IfEnd")]
        checks = {"ready": "last_write"}
        self.assertEqual("consistent", inspect(nodes, {"failed": False}, checks)[1]["status"])
        diff = inspect(nodes, {"failed": True}, checks)[1]["first_difference"]
        self.assertEqual(("clear", "later_assignment"), (diff["at"]["node_key"], diff["reason"]))
        self.assertEqual("later_assignment_unresolved", inspect(nodes, {}, checks)[1]["reason"])
        self.assertEqual("incomplete", inspect([assignment("set"), node("run", "CustomCode")], {},
                                               {"set": "last_write"})[1]["status"])

    def test_page_fields_use_executable_identity_and_skip_hidden_writes_after_exit(self):
        def write(key, code):
            return node(key, "SetVariableValue", variableName={"code": code, "label": "相同显示名"}, attributeName="value")
        first = write("ready", 'inbiz("status")')
        edits = [first, write("other", 'inbiz("unrelated")'), node("end", "ExitAction"), write("late", "inbiz('status')")]
        self.assertEqual("consistent", inspect(edits, {}, {"ready": "last_write"})[1]["status"])
        edits.pop(2)
        diff = inspect(edits, {}, {"ready": "last_write"})[1]["first_difference"]
        self.assertEqual("late", diff["at"]["node_key"])
        self.assertEqual("incomplete", inspect([write("x", "inbiz(dynamic)")], {}, {"x": "last_write"})[1]["status"])

    def test_lock_exit_is_not_a_return_from_the_whole_group(self):
        nodes = [node("lock", "SyncLock"), node("exit", "ExitAction"), node("release", "SyncLockEnd"),
                 node("after", "UpdateData")]
        self.assertEqual("consistent", inspect(nodes, {}, {"after": True})[1]["status"])
        self.assertEqual("incomplete", inspect(nodes, {}, {"exit": True})[1]["status"])

    def test_static_call_candidates_are_not_the_actual_return(self):
        call = node("validate", "CallAction", actionName={"value": "child"})
        call["paramsValue"]["outputParams"] = {"p": {"paramName": "validationMessage", "code": "rowChoiceMessage"}}
        nodes = [call, node("guard", "IfCondition", filters=[predicate("rowChoiceMessage", "EqualNull")]),
                 node("stop", "ExitAction"), node("end", "IfEnd")]
        child = {"key": "child", "actionType": "csharp", "inputParams": [], "outputParams": [
            {"key": "p", "title": "validationMessage", "type": "string"}], "data": [
            node("message", "SetVariableValue", variableName={"paramTypes": "outputParam", "code": "outputParams"},
                 attributeName="validationMessage", attributeValue={"code": '"missing"'})]}
        result, row = inspect(nodes, {"rowChoiceMessage": "missing"}, {"stop": True}, children=[child],
                              follow_calls=True, max_output_bytes=65536)
        self.assertEqual("ok", result["call_flow"]["status"])
        source, = row["first_difference"]["return_candidates"]
        self.assertEqual(("validate", "child", "message"), (source["call_key"], source["group_key"], source["node_key"]))
        self.assertFalse(result["runtime_verified"])

    def test_compact_budget_and_input_contract(self):
        nodes = [node("check", "IfCondition", filters=[predicate("ok", "Equal", "true")]),
                 *[node(f"save_{i}", "UpdateData") for i in range(90)], node("end", "IfEnd")]
        result, row = inspect(nodes, {"ok": False}, {"save_88": True}, max_output_bytes=8192)
        self.assertLessEqual(payload_size(result), 8192)
        self.assertFalse(result["response_complete"])
        self.assertEqual("check", row["first_difference"]["at"]["node_key"])
        service = service_for(nodes)
        for expected in ({}, {"sample": {}}, {"other": {"save": True}},
                         {"sample": {"save": 1}}, {"sample": {"save": "true"}}):
            with self.assertRaises(ValueError):
                service.inspect_control_flow("DMSADD01", group="main", scenarios={"sample": {}}, expected_paths=expected)
        with self.assertRaises(ValueError):
            service.inspect_control_flow("DMSADD01", group="main", node_key="save_88", scenarios={"sample": {}},
                                         expected_paths={"sample": {"save_88": True}})
