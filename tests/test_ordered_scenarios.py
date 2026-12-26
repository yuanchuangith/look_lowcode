"""Regression probes for path/value agreement. Every design is a synthetic fixture."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from gxp_core.canvas_budget import _fits_canvas, payload_size
from gxp_core.diagnostic_cache import DIAGNOSTIC_CACHE
from gxp_core.service import GxpReadonlyService
from test_path_comparison import inspect, node, predicate, service_for


def gate(key, field="state", expected="'draft'"):
    return node(key, "IfCondition", filters=[predicate(field, "Equal", expected)])


def write(key, field, expression, attribute=None):
    return node(key, "SetVariableValue", variableName={"code": field},
                attributeName=attribute, attributeValue={"code": expression})


def reachable(reply):
    return [n["node_key"] for n in reply["scenario_matrix"][0]["statically_reachable_nodes"]]


class OrderedScenarioTests(unittest.TestCase):
    def test_assignment_changes_later_guard_and_is_a_traceable_cause(self):
        nodes = [gate("first"), node("insert", "AddNewData"), write("mark", "state", "'done'"),
                 node("end", "IfEnd"), gate("second"), node("duplicate", "AddNewData"), node("end2", "IfEnd")]
        reply, case = inspect(nodes, {"state": "draft"}, {"insert": True, "duplicate": False})
        self.assertEqual("consistent", case["status"])
        self.assertEqual(["insert", "mark"], reachable(reply))
        matrix = reply["scenario_matrix"][0]
        self.assertEqual("draft", matrix["blocks"][0]["branches"][0]["evaluation"]["children"][0]["left_value"])
        self.assertEqual("done", matrix["blocks"][1]["branches"][0]["evaluation"]["children"][0]["left_value"])
        self.assertEqual("state", matrix["variable_changes"][0]["initial_input"])
        self.assertEqual(["first"], matrix["variable_changes"][0]["path"])
        changed = inspect(nodes, {"state": "draft"}, {"duplicate": True})[1]["first_difference"]
        self.assertEqual("second", changed["at"]["node_key"])
        self.assertEqual({"state": "mark"}, changed["value_sources"])
        fragment = service_for(nodes).inspect_control_flow("DMSADD01", group="main", node_key="duplicate",
                                                            scenarios={"test": {"state": "draft"}})
        self.assertEqual([], reachable(fragment))
        self.assertEqual(1, len(fragment["scenario_matrix"][0]["blocks"]))

    def test_unknown_conditional_and_opaque_assignments_do_not_reuse_the_entry_value(self):
        nodes = [gate("maybe", "flag", "true"), write("set", "state", "'done'"), node("end", "IfEnd"),
                 gate("guard"), node("save", "AddNewData"), node("end2", "IfEnd")]
        for flag, expected in [({"flag": False}, "consistent"), ({"flag": True}, "diverged"), ({}, "incomplete")]:
            case = inspect(nodes, {"state": "draft", **flag}, {"save": True})[1]
            self.assertEqual(expected, case["status"])
        for prefix in [[write("dynamic", "state", "nextState()")],
                       [write("read", "state", "'draft'"), node("dynamic", "CallAction")],
                       [node("dynamic", "SelectData")]]:
            prefix[-1]["paramsValue"]["outputParams"] = {"p": {"code": "state"}}
            case = inspect(prefix + nodes[3:], {"state": "draft"}, {"save": True})[1]
            self.assertEqual("incomplete", case["status"])
            self.assertEqual("dynamic", case["unresolved_at"]["node_key"])

    def test_scopes_scalar_transfer_and_loop_shadow_are_distinct(self):
        identity = 'inbiz("state")'
        nodes = [write("component", identity, "'done'", "value"), write("global", "globalVariables.state", "'done'"),
                 write("output", "outputParams", "'done'", "state"), write("copy", "n", "count + 1"),
                 write("next", "counter", "n"), gate("check", "counter", "3"), node("hit", "UpdateData"),
                 node("end", "IfEnd"), gate("local"), node("keep", "UpdateData"), node("end2", "IfEnd"),
                 gate("page", "inbiz('state').value"), node("pageWrite", "UpdateData"), node("end3", "IfEnd")]
        _, row = inspect(nodes, {"state": "draft", "count": 2}, {"hit": True, "keep": True, "pageWrite": False})
        self.assertEqual("consistent", row["status"])
        loop = node("loop", "ForEachArray")
        loop["paramsValue"]["outputParams"] = {"item": {"code": "state"}}
        _, row = inspect([loop, write("shadow", "state", "'done'"), node("loopEnd", "LoopEnd"), *nodes[8:11]],
                         {"state": "draft"}, {"keep": True})
        self.assertEqual("consistent", row["status"])

    def test_parent_replacement_invalidates_input_and_change_history_explains_an_overwrite(self):
        nodes = [write("set", "row", "'draft'", "state"), write("overwrite", "row", "'done'", "state"),
                 gate("guard", "row.state"), node("create", "AddNewData"), node("end", "IfEnd")]
        reply, row = inspect(nodes, {"row.state": "draft"}, {"create": False})
        self.assertEqual("consistent", row["status"])
        first, second = reply["scenario_matrix"][0]["variable_changes"]
        self.assertEqual((False, "overwrite", True), (first["effective"], first["changed_by"], second["effective"]))
        replaced = [write("replace", "row", "fetchRow()"), *nodes[2:]]
        row = inspect(replaced, {"row.state": "draft"}, {"create": True})[1]
        self.assertEqual(("incomplete", "replace"), (row["status"], row["unresolved_at"]["node_key"]))

    def test_exit_suppresses_later_true_condition_but_not_the_other_input(self):
        nodes = [gate("reject", "bad", "true"), node("exit", "ExitAction"), node("end", "IfEnd"),
                 gate("guard"), node("save", "UpdateData"), node("end2", "IfEnd")]
        for flag, allowed in [(True, False), (False, True)]:
            reply, row = inspect(nodes, {"state": "draft", "bad": flag}, {"save": allowed})
            self.assertEqual("consistent", row["status"])
            self.assertEqual(allowed, "save" in reachable(reply))
            self.assertEqual(allowed, bool(reply["scenario_matrix"][0]["blocks"][-1]["hit_branch"]))
        self.assertEqual("incomplete", inspect(nodes, {"state": "draft"}, {"save": False})[1]["status"])

    def test_end_of_inner_scope_does_not_stop_outer_path(self):
        for opener, transfer, close in [("SyncLock", "ExitAction", "SyncLockEnd"),
                                        ("ForEachArray", "ContinueLoop", "LoopEnd"),
                                        ("WhileLoop", "BreakLoop", "LoopEnd")]:
            nodes = [node("open", opener), node("skip", transfer), node("inner", "AddNewData"),
                     node("close", close), node("after", "UpdateData")]
            self.assertEqual("consistent", inspect(nodes, {}, {"inner": False, "after": True})[1]["status"])

    def test_finally_runs_after_return_and_after_caught_throw(self):
        nodes = [node("try", "Try"), node("exit", "ExitAction"), node("later", "UpdateData"),
                 node("finally", "Finally"), node("cleanup", "UpdateData"), node("end", "EndTry"),
                 node("after", "UpdateData")]
        self.assertEqual("consistent", inspect(nodes, {}, {"later": False, "cleanup": True, "after": False})[1]["status"])
        nodes[1:2] = [node("throw", "ThrowError")]
        self.assertEqual("consistent", inspect(nodes, {}, {"cleanup": True, "after": False})[1]["status"])
        nodes[3:3] = [node("catch", "Catch"), node("log", "UpdateData")]
        self.assertEqual("consistent", inspect(nodes, {}, {"later": False, "log": True, "cleanup": True,
                                                          "after": True})[1]["status"])

    def test_graph_and_call_expansion_share_facts_and_one_bounded_public_lookup(self):
        from gxp_core.canvas import node_facts
        service = service_for([node("a", "CallPublicAction", actionName={"code": "MISS01"}),
                               node("b", "CallPublicAction", actionName={"code": "MISS02"}),
                               node("c", "CallPublicAction", actionName={"code": "MISS01"})])
        with patch("gxp_core.canvas.node_facts", wraps=node_facts) as parse:
            reply = service.inspect_control_flow("DMSADD01", group="main", follow_calls=True)
        self.assertEqual(3, parse.call_count)
        lookups = [args for sql, args, _ in service.database.queries if "FROM cpm_public_flows" in sql]
        self.assertEqual(2, len(lookups))  # one root, one batch
        self.assertEqual({"MISS01", "MISS02"}, set(lookups[-1]))
        self.assertEqual(3, sum(item["reason"] == "ambiguous_or_dynamic_public_target"
                                for item in reply["call_flow"]["unresolved"]))

    def test_replay_still_checks_permission_contents_and_scenario_order(self):
        DIAGNOSTIC_CACHE.clear()
        self.addCleanup(DIAGNOSTIC_CACHE.clear)
        database = service_for([gate("if"), node("save", "AddNewData"), node("end", "IfEnd")]).database

        def run(reverse=False):
            samples = [("first", {"state": "draft"}), ("second", {"state": "done"})]
            return GxpReadonlyService(database).inspect_control_flow(
                "DMSADD01", group="main", scenarios=dict(reversed(samples) if reverse else samples))

        first = run()
        before = database.body_reads
        first["scenario_matrix"].clear()
        self.assertIn("save", reachable(run()))
        self.assertEqual(before, database.body_reads)
        self.assertEqual("second", run(True)["scenario_matrix"][0]["name"])
        database.denied = True
        with self.assertRaises(PermissionError):
            run()
        database.denied = False
        run()
        database.versions[-2]["data"] = database.versions[-2]["data"].replace("'draft'", "'done'")
        self.assertNotIn("save", reachable(run()))

    def test_indented_budget_includes_empty_containers_and_multibyte_text(self):
        for reply in [{"items": [[], 1, None, "换行\n😀", False, {"a": [1, 2]}]},
                      {"items": [{"open": {"value": "a" * 100}, "close": {}} for _ in range(50)]}]:
            size = payload_size(reply)
            self.assertTrue(_fits_canvas(reply, size))
            self.assertFalse(_fits_canvas(reply, size - 1))

