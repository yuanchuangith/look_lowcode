from __future__ import annotations

import unittest
import re
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = PLUGIN_ROOT / "skills" / "gxp-lowcode-debug"


class SkillContractTests(unittest.TestCase):
    def test_edit_handoff_keeps_explicit_scope_and_local_only_evidence(self):
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("references/edit-handoff.md", skill)
        reference = (SKILL_ROOT / "references/edit-handoff.md").read_text(encoding="utf-8")
        for term in ("export_edit_handoff", "read_edit_handoff", "handoff_ref", "diagnosis_source", "不继承", "不是授权", "不要求重启"):
            self.assertIn(term, skill + reference)

    def test_business_graph_requires_current_evidence_and_confirmed_only_persistence(self):
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        reference = SKILL_ROOT / "references" / "business-logic-graph.md"
        self.assertTrue(reference.is_file())
        self.assertIn("references/business-logic-graph.md", skill)
        for term in ("search_business_logic_graph", "upsert_business_logic_graph",
                     "invalidate_business_logic_graph", "只保存已确认关系",
                     "当前发布副本始终是本次运行配置的权威",
                     "继续正常只读排查", "凭据", "业务记录值", "完整参数", "完整生成 C#"):
            self.assertIn(term, skill)
        content = reference.read_text(encoding="utf-8")
        for term in ("confirmed_static", "confirmed_data", "runtime_verified",
                     "evidence_fingerprint", "relation_id", "Mermaid"):
            self.assertIn(term, content)

    def test_dropdown_routing_and_polarity_gate_are_present(self) -> None:
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for term in (
            "试卷下拉",
            "值被清空",
            "无可选值",
            "文件对应试卷",
            "岗位矩阵申请",
            "岗位培训申请",
            "DataFilter",
            "流程页面反查",
        ):
            self.assertIn(term, skill)
        self.assertIn("当前现象", skill)
        self.assertIn("期望规则", skill)
        self.assertIn("无匹配时行为", skill)
        self.assertIn("会话锚点", skill)
        self.assertIn("include_generated_csharp=false", skill)

    def test_config_scope_is_checked_in_one_pass_without_assuming_draft_semantics(self) -> None:
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        platform_map = (SKILL_ROOT / "references" / "platform-map.md").read_text(encoding="utf-8")
        manual = (PLUGIN_ROOT / "GXP低代码只读排查使用手册.md").read_text(encoding="utf-8")
        self.assertIn("一次查齐本次范围", skill)
        self.assertIn("不要把这套规则套到其他配置对象", skill)
        self.assertIn("保存本身会更新运行配置", platform_map)
        self.assertIn("在同一轮分别核对目标内容", manual)
        self.assertNotIn("草稿和发布版本永远是一致的", manual)

    def test_component_filter_reference_is_driven_by_current_user_rule(self) -> None:
        reference = (
            SKILL_ROOT / "references" / "component-filter-audit.md"
        ).read_text(encoding="utf-8")
        self.assertIn("用户本次确认的业务不变量", reference)
        self.assertIn("不得预设字段名或字段组合", reference)
        self.assertIn("全部约束字段", reference)
        self.assertIn("全部 writers", reference)
        self.assertIn("累计小于 120 KB", reference)

    def test_default_prompt_starts_with_rule_lock_and_compact_reads(self) -> None:
        prompt = (SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
        self.assertIn("锁定当前现象、期望规则和无匹配行为", prompt)
        self.assertIn("紧凑只读检查", prompt)

    def test_filter_audit_tracks_input_writes_and_async_request_origins(self) -> None:
        audit = (SKILL_ROOT / "references/component-filter-audit.md").read_text(encoding="utf-8")
        for term in ("input_assignment_candidates", "input_assignment_coverage", "assignment_target",
                     "assignment_value", "call_sites", "follow_calls=true", "writer_count"):
            self.assertIn(term, audit)
        runtime = (SKILL_ROOT / "references/runtime-browser-evidence.md").read_text(encoding="utf-8")
        for term in ("stack.parent", "callFrames", "parentId", "self.<group_key>"):
            self.assertIn(term, runtime)
        conversation = (SKILL_ROOT / "references/conversation-contract.md").read_text(encoding="utf-8")
        self.assertIn("保持原故障字段不变", conversation)
        self.assertIn("先前修改点不再是已确认根因", conversation)

    def test_editor_requires_user_confirmation_of_concrete_plan(self) -> None:
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        prompt = (SKILL_ROOT / "agents" / "openai.yaml").read_text(encoding="utf-8")
        section = re.search(r"## 只读到编辑的显式授权门禁\n(.*?)(?=\n## |\Z)", skill, re.S)
        self.assertIsNotNone(section)
        policy = section.group(1)
        # Check authorization and activation separately: confirming a plan grants
        # its scope, while the editor still requires initial explicit activation.
        for pattern in (r"用户确认.*方案前.*不得调用.*gxp-lowcode-editor",
                        r"用户明确确认.*具体修改方案后.*修改范围已获授权",
                        r"gxp-lowcode-edit.*首次显式调用",
                        r"尚未启用.*不提前调用编辑工具",
                        r"已启用.*同一对话.*无需重复调用技能",
                        r"同一方案.*不重复索要确认"):
            self.assertRegex(policy, pattern)
        for term in ("输出修改方案不构成编辑授权", "conversation_id", "不得绕过工具门禁",
                     "不发布", "不改业务数据"):
            self.assertIn(term, policy)
        for term in ("具体修改方案", "明确确认", "显式启用", "gxp-lowcode-editor", "未发布草稿", "不发布"):
            self.assertIn(term, prompt)
        self.assertNotIn("无需显式调用 `$gxp-lowcode-edit`", policy)

    def test_skill_local_reference_links_resolve(self) -> None:
        sources = [SKILL_ROOT / "SKILL.md", SKILL_ROOT / "references" / "business-logic-graph.md"]
        for source in sources:
            for target in re.findall(r"(?<!!)\[[^\]]+\]\(([^)]+)\)", source.read_text(encoding="utf-8")):
                with self.subTest(source=source.name, target=target):
                    self.assertNotRegex(target, r"^(?:https?://|file://|vscode://)")
                    resolved = (source.parent / target.split("#", 1)[0]).resolve()
                    self.assertTrue(resolved.is_relative_to(SKILL_ROOT.resolve()))
                    self.assertTrue(resolved.is_file())

    def test_source_escalation_is_hit_driven_and_bounded(self) -> None:
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        reference = (SKILL_ROOT / "references" / "source-code-evidence.md").read_text(encoding="utf-8")
        script = SKILL_ROOT / "scripts" / "search_source_evidence.py"
        for term in ("组件实现", "请求参数", "API", "Controller", "Service", "source_hints"):
            self.assertIn(term, skill)
        self.assertIn("低代码证据已足够，无需查源码", skill)
        self.assertIn(r"G:\hoyi\updateComponents\gxp2.components", reference)
        self.assertIn(r"G:\hoyi\updateWeb\gxp2.web", reference)
        self.assertIn("32 KB", reference)
        self.assertTrue(script.is_file())

    def test_cpm_snapshot_is_candidate_layer_and_knowledge_is_progressive(self) -> None:
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        reference = (SKILL_ROOT / "references" / "cpm-snapshot-routing.md").read_text(encoding="utf-8")
        for term in ("CPM 快照", "inspect_page_snapshot", "get_cpm_knowledge", "当前发布副本"):
            self.assertIn(term, skill)
        self.assertIn("快照候选，当前发布未确认", reference)
        self.assertIn("references/components/<组件名>.md", reference)

    def test_nested_control_flow_requires_visible_structure_and_scenarios(self) -> None:
        skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for term in (
            "inspect_control_flow",
            "两层及以上嵌套",
            "views.tree_text",
            "structure_status != valid",
            "结构候选/待确认",
            "不得据此判定逻辑 Bug",
            "scenario_matrix",
            "每个业务分支与空值边界",
            "三态静态实际路径",
        ):
            self.assertIn(term, skill)


if __name__ == "__main__":
    unittest.main()
