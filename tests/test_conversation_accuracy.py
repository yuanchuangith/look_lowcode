from __future__ import annotations

import copy
import unittest

from gxp_core.canvas import CanvasInspector, node_facts
from gxp_core.canvas_references import expression_references
from gxp_core.conversation import conversation_context
from gxp_core.diagnostics import DiagnosticEngine


def node(key, element, inputs=None, outputs=None):
    return {"key": key, "title": key, "elementKey": element, "paramsValue": {"inputParams": inputs or {}, "outputParams": outputs or {}}}


def design(nodes, key="main", title="main"):
    return {"actionData": [{"key": key, "title": title, "data": nodes}]}


class Repository:
    def resolve_action(self, identifier):
        return [{"ref_id": identifier, "action_code": identifier}]

    def resolve_actions(self, tokens):
        return [self.resolve_action(token)[0] for token in tokens if token == "ACTION02"]

    def search_actions(self, query, **kwargs):
        return []

    def search_pages(self, query, **kwargs):
        return []

    def search_design_text(self, query, **kwargs):
        return []


class ConversationAccuracyTests(unittest.TestCase):
    def test_rejected_target_never_supplies_identity_or_recheck_on_a_miss(self):
        old = {"anchors": [{"action_code": "ACTION02", "design_id": "stale", "node_key": "old"}],
               "findings": [{"id": "BUG-01", "status": "pending_review"}]}
        engine = DiagnosticEngine(Repository(), CanvasInspector())
        for text in ("不是 ACTION02，是 ACTION03。", "不是动作编号 ACTION02，改查 ACTION03",
                     "ACTION02 说错了，应该是 ACTION03", "ACTION02，今天只看 ACTION03"):
            with self.subTest(text=text):
                result = engine.diagnose_codex_input(text, context=old)
                self.assertEqual("not_found", result["action_resolution_status"])
                self.assertEqual(["ACTION03"], result["requested_targets"])
                self.assertEqual(["ACTION02"], result["excluded_targets"])
                self.assertEqual(["ACTION03"], result["unresolved_targets"])
                self.assertFalse(result["resolution_complete"])
                self.assertNotIn("next_read", result)
                record = result["conversation_context"]["record"]
                self.assertFalse(record.get("findings"))
                self.assertFalse(record["anchors"])
                self.assertFalse(engine.diagnose_codex_input("再复核", context=record)["context_anchor_reused"])
        self.assertEqual("stale", old["anchors"][0]["design_id"])

    def test_partial_and_fuzzy_hits_cannot_be_selected_or_reused_as_unique(self):
        class Catalog(Repository):
            def search_actions(self, query, **kwargs):
                if query == "岗位矩阵":
                    return [{"action_name": "岗位矩阵修订", "ref_id": "near-match"}]
                return []

        engine = DiagnosticEngine(Catalog(), CanvasInspector())
        for text, missing in (("ACTION02 和 ACTION03 两个动作都复核一下", "ACTION03"),
                              ("ACTION02 和公共动作：未收录动作名称", "未收录动作名称")):
            result = engine.diagnose_codex_input(text, context={"anchors": [{"action_code": "ACTION02"}]})
            self.assertEqual("partial", result["action_resolution_status"])
            self.assertEqual([missing], result["unresolved_targets"])
            self.assertTrue(result["requires_action_selection"])
            self.assertFalse(result["resolution_complete"])
            self.assertNotIn("next_read", result)
            self.assertNotIn("recheck_target", result)
            self.assertFalse(result["conversation_context"]["record"]["anchors"])
        result = engine.diagnose_codex_input("公共动作：岗位矩阵")
        self.assertEqual("ambiguous", result["action_resolution_status"])
        self.assertEqual(["岗位矩阵"], result["ambiguous_targets"])
        self.assertNotIn("next_read", result)
        self.assertEqual("unique", engine.diagnose_codex_input("ACTION02 不是必填")["action_resolution_status"])

    def test_context_is_stateless_and_does_not_claim_verification(self):
        context = {"anchors": [{"action_code": "ACTION01"}], "findings": [{"id": "BUG-01", "status": "reported_fixed"}], "exclusions": ["hours"]}
        original = copy.deepcopy(context)
        result = DiagnosticEngine(Repository(), CanvasInspector()).diagnose_codex_input("改了再看看", context=context)
        self.assertEqual(original, context)
        self.assertTrue(result["context_anchor_reused"])
        self.assertEqual(["compare_designs", "inspect_action"], result["next_tools"])
        self.assertEqual("none", result["conversation_context"]["persistence"])
        self.assertFalse(result["recheck_target"]["reuse_old_canvas_lines"])

    def test_explicit_new_identity_wins_and_unknown_does_not_fallback(self):
        engine = DiagnosticEngine(Repository(), CanvasInspector())
        context = {"anchors": [{"action_code": "ACTION01"}]}
        self.assertEqual("ACTION02", engine.diagnose_codex_input("ACTION02 改了", context=context)["resolved_actions"][0]["action_code"])
        self.assertEqual([], engine.diagnose_codex_input("UNKNOWN9", context=context)["resolved_actions"])
        self.assertEqual([], engine.diagnose_codex_input("ABCDEFGH", context=context)["resolved_actions"])

    def test_field_correction_reuses_anchor_and_multiple_anchors_stay_ambiguous(self):
        engine = DiagnosticEngine(Repository(), CanvasInspector())
        context = {"anchors": [{"action_code": "ACTION01"}]}
        for text in ("member_id 要用", "这个动作为什么还这样"):
            result = engine.diagnose_codex_input(text, context=context)
            self.assertTrue(result["context_anchor_reused"])
            self.assertEqual(context, result["conversation_context"]["record"])
        context["anchors"].append({"action_code": "ACTION02"})
        self.assertTrue(engine.diagnose_codex_input("再看看", context=context)["requires_action_selection"])

    def test_named_target_change_does_not_resume_old_action_on_followup(self):
        class Catalog(Repository):
            def search_actions(self, query, **kwargs):
                if query == "周期培训来源关联维护":
                    return [{"action_name": query, "ref_id": "current", "action_code": "ACTION02"}]
                return []

        engine = DiagnosticEngine(Catalog(), CanvasInspector())
        old = {"anchors": [{"action_code": "ACTION01", "node_key": "old-node", "design_id": "old-version"}],
               "exclusions": ["不改历史记录"]}
        switch = engine.diagnose_codex_input("改查公共动作：周期培训来源关联维护", context=old)
        record = switch["conversation_context"]["record"]
        self.assertEqual([{"ref_id": "current", "action_code": "ACTION02"}], record["anchors"])
        self.assertEqual(old["exclusions"], record["exclusions"])
        self.assertEqual("old-node", old["anchors"][0]["node_key"])
        again = engine.diagnose_codex_input("改了再看看", context=record)
        self.assertTrue(again["context_anchor_reused"])
        self.assertEqual("current", again["recheck_target"]["ref_id"])

        missing = engine.diagnose_codex_input("改查公共动作：另一项维护", context=old)
        again = engine.diagnose_codex_input("再看看", context=missing["conversation_context"]["record"])
        self.assertFalse(again["context_anchor_reused"])
        self.assertNotIn("next_read", again)

        same = {"anchors": [{"ref_id": "current", "node_key": "same-node"}]}
        confirmed = engine.diagnose_codex_input("公共动作：周期培训来源关联维护", context=same)
        self.assertEqual(same, confirmed["conversation_context"]["record"])

    def test_context_validation(self):
        for value in ([], {"password": "x"}, {"anchors": [{}] * 9}, {"goal": "x" * 40000}, {"anchors": [{"ref_id": 5}]}):
            with self.subTest(value_type=type(value)), self.assertRaises(ValueError):
                conversation_context(value, "review")

    def test_context_errors_explain_how_to_retry(self):
        with self.assertRaisesRegex(ValueError, "JSON object, not list"):
            conversation_context([], "review")
        with self.assertRaisesRegex(ValueError, "unsupported fields: history.*Allowed fields:.*anchors"):
            conversation_context({"history": []}, "review")
        returned = conversation_context({"exclusions": ["hours"]}, "review")
        with self.assertRaisesRegex(ValueError, "pass conversation_context.record"):
            conversation_context(returned, "review")

    def test_returned_record_can_be_reused_without_losing_constraints(self):
        context = {"anchors": [{"action_code": "ACTION01"}], "rules": ["rule"],
                   "exclusions": ["hours"], "corrections": [{"new": "corrected"}]}
        returned = conversation_context(context, "review")
        self.assertEqual(context, conversation_context(returned["record"], "review")["record"])

    def test_field_read_condition_loop_and_return(self):
        nodes = [
            node("condition", "IfCondition", {"condition": {"Filters": [{"target": {"code": "trainingType"}, "equalTo": "Equal", "value": {"code": '"initial"'}}]}}),
            node("end", "IfEnd"),
            node("define", "SetVariable", {"variableValue": {"code": 'detail["file_ver_id"]'}}, {"variableName": {"code": "version"}}),
            node("assign", "SetVariableValue", {"attributeValue": {"code": "file_ver_id"}}),
            node("return", "ExitAction", {"returnValue": {"code": "file_ver_id"}}),
        ]
        inspected = CanvasInspector().inspect(design(nodes))
        self.assertEqual(1, len(CanvasInspector.focus_fields(inspected, ["trainingType"])))
        self.assertEqual(3, len(CanvasInspector.focus_fields(inspected, ["file_ver_id"])))
        references = node_facts(node("loop", "ForEachArray", {"list": {"code": "files"}}, {"item": {"code": "file"}}))["references"]
        self.assertTrue(any(item["symbol"] == "files" and item["role"] == "loop_source" for item in references))

    def test_literals_and_similar_identifiers_do_not_match(self):
        for expression in ('"file_ver_id"', '"file_ver_id is unused"', '/* file_ver_id */ file_ver_id_suffix'):
            refs = expression_references(expression, "read", "value")
            self.assertFalse(any(item["symbol"] == "file_ver_id" for item in refs))
        inspected = CanvasInspector().inspect(design([node("mapping", "AddNewData", {"params": [{"attribute": "message", "name": {"code": '"file_ver_id is mentioned"'}}]})]))
        self.assertEqual([], CanvasInspector.focus_fields(inspected, ["file_ver_id"]))

    def test_exact_group_and_ambiguity(self):
        data = {"actionData": [{"key": key, "title": "same", "data": [node(key, "SetVariable")]} for key in ("main", "main-copy")]}
        inspector = CanvasInspector()
        self.assertEqual(["main"], [item["group_key"] for item in inspector.inspect(data, group="main")])
        self.assertEqual([], inspector.inspect(data, group="same"))
        self.assertEqual("ambiguous", inspector.inspect_control_flow(data, group="same")["group_resolution"]["status"])

    def test_local_call_identity_is_not_display_name(self):
        data = design([node("call", "CallAction", {"actionName": {"value": "target", "label": "same"}})])
        data["actionData"].append({"key": "target", "title": "same", "data": []})
        called = CanvasInspector().inspect(data, group="main")[0]["facts"]["called_action"]
        self.assertEqual("target", called["target_group_key"])
        self.assertEqual("resolved", called["resolution_status"])
        dynamic = node_facts(node("call", "CallAction", {"actionName": {"value": 'row["target"]', "label": "same"}}))["called_action"]
        self.assertEqual("", dynamic["target_group_key"])


if __name__ == "__main__":
    unittest.main()
