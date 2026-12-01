"""Replay the Look and Write evidence workflow against synthetic fixtures offline."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from benchmark_action_evidence import CONFIG, IDENTITY, LOOK_ROOT, FixtureRepository, fixture, run


BEFORE_TEXT = {"data": '{"title":"修改前"}', "csharp_code": "// before\r\n"}
SAVED_TEXT = {"data": '{"title":"已保存"}', "csharp_code": "// saved\n"}

VERIFY_WRITE_CASES = """
import json, sys
from types import SimpleNamespace
from gxp_editor.action_context import publication_target, saved_publication_evidence
from gxp_editor.handoff_store import environment_scope
from gxp_editor.query_operand_evidence import check_query_operands
from gxp_editor.service import EditorService
from gxp_editor.target_binding import TargetBindingError
from unittest.mock import Mock, patch

request = json.load(sys.stdin)
scope = environment_scope(request["environment"])
session = {"id": "offline-session", "ref_id": request["ref_id"], "design_id": "draft-fixture", "database_scope": scope}
transaction = {"kind": "write", "id": "offline-transaction"}
artifact = {"transaction_id": transaction["id"], "session_id": session["id"], "ref_id": session["ref_id"],
            "design_id": session["design_id"], "desired_design": request["after"], "old_content_hash": "known-baseline",
            "new_content_hash": "known-candidate", "expected_relation_hash": "known-relation", "database_safety": {"database_scope": scope}}
saved = {"content_hash": artifact["new_content_hash"], "relation_hash": artifact["expected_relation_hash"]}
baseline = {**request["before"], "content_hash": artifact["old_content_hash"]}
evidence = saved_publication_evidence(session, transaction, artifact, saved, baseline)
target = publication_target({}, session, evidence=evidence)
rejected = saved_publication_evidence(session, transaction, artifact, {**saved, "relation_hash": "drifted"}, baseline)

def query(expression):
    filters = [{"Field": "file_id", "Operator": "In", "ParamInput": {"code": expression}}]
    inputs = {"modelName": {"modelName": "training_risk"}, "selectDataConfig": {"whereConditions": {"Filters": filters}}}
    return {"actionData": [{"key": "main", "actionType": "csharp", "data": [
        {"key": "lookup", "elementKey": "SelectData", "paramsValue": {"inputParams": inputs}}
    ]}]}

config = SimpleNamespace(**request["sources"])
original = query('"original"')
array = query('new string[] {"file-a", "file-b"}')
queries = [
    ("changed_array_would_stringify", check_query_operands(config, original, array), "failed"),
    ("changed_projection_would_stringify", check_query_operands(config, original,
        query('selectedFiles.Select(row => Convert.ToString(row["file_id"])).Distinct().ToArray()')), "failed"),
    ("joined_text_matches_formatter", check_query_operands(config, original, query('String.Join(",", fileIds)')), "supported_text"),
    ("opaque_operand_requires_runtime_evidence", check_query_operands(config, original, query('GetFileIds()')), "unverified"),
    ("missing_formatter_cannot_prove_array_defect", check_query_operands(SimpleNamespace(), original, array), "unverified"),
    ("unchanged_legacy_operand_outside_change", check_query_operands(config, array, array), "unchanged"),
]
output = []
for name, result, expected in queries:
    observed = next((key for key in ("failed", "supported_text", "unverified") if result.get(key)), "unchanged")
    output.append({"case": name, "expected_status": expected, "observed_status": observed,
                   "passed": observed == expected and not result.get("runtime_verified", False),
                   "runtime_verified": result.get("runtime_verified", False)})

def verify_look_binding():
    expected = request["look_binding"]
    identity = {key: expected[key] for key in ("project_id", "environment", "profile_revision", "activation_id",
                                               "app_id", "site_out_id")}
    project = {"database_scope": scope, **identity}
    draft = {"id": session["design_id"], "ref_id": expected["action_ref_id"], "data": "{}", "metadata": {
        "action_type": "form", "application_id": expected["app_id"], "page_record_id": expected["page_id"],
        "page_out_id": expected["page_out_id"], "page_route": expected["route"]}}
    published = {key: expected[key] for key in ("design_id", "data_sha256", "csharp_sha256")}
    results = []
    variants = (
        ("look_binding_same_destination", project, published, None, True),
        ("same_ids_different_database", {**project, "database_scope": "1" * 64}, published, "database_scope", False),
        ("same_ids_different_app", {**project, "app_id": "other-app"}, published, "app_id", False),
        ("same_ids_different_activation", {**project, "activation_id": "other"}, published, "activation_id", False),
        ("same_design_id_published_csharp_changed", project, {**published, "csharp_sha256": "1" * 64}, "csharp_sha256", True),
    )
    for name, current, fingerprint, error, draft_read in variants:
        editor = object.__new__(EditorService)
        editor._conversation_id = "offline-dialogue"
        editor.state = Mock()
        editor.state.active_session.return_value = None
        editor.state.target_session.return_value = {"id": session["id"], "conversation_id": editor.conversation_id}
        repository = Mock()
        repository.load_draft_by_identifier.return_value = draft
        repository.current_published_fingerprint.return_value = fingerprint
        config = SimpleNamespace(database=request["environment"])
        selector = SimpleNamespace(managed=True, database_scope=current["database_scope"],
            platform_binding={key: current[key] for key in ("app_id", "site_out_id")},
            **{key: current[key] for key in ("project_id", "environment", "profile_revision", "activation_id")})
        with (patch.object(editor, "_components", return_value=(config, None, repository, Mock(), None)),
              patch.object(editor, "_reuse_edit_session", return_value={"session_id": session["id"]}),
              patch("gxp_project_context.context.get_context", return_value=selector),
              patch("gxp_editor.handoff_import.discover_handoffs", return_value=None)):
            try:
                result = editor.begin_edit_session(expected["action_ref_id"], expected_binding=expected)
            except TargetBindingError as exc:
                observed = exc.details["mismatched_fields"]
            else:
                observed = [] if result["session_id"] == session["id"] else ["wrong_session"]
        results.append({"case": name, "mismatched_fields": observed, "draft_read": repository.load_draft_by_identifier.called,
                        "passed": (observed == ([error] if error else [])
                                   and repository.load_draft_by_identifier.called == draft_read
                                   and not editor.state.create_session.called)})
    return results

print(json.dumps({"receipt": target.get("expected_saved"), "unverified_omitted": rejected is None, "query_cases": output,
                  "binding_cases": verify_look_binding()}))
"""


def profile_threads(write_root: Path, paths: list[Path]) -> list[dict]:
    """Publish selected aggregates without file names, prompts or tool arguments."""
    spec = importlib.util.spec_from_file_location(
        "offline_thread_profile", write_root / "scripts/profile_codex_thread.py"
    )
    if spec is None or spec.loader is None:
        raise ValueError("The Write thread profiler is unavailable")
    profiler = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(profiler)
    result = []
    for index, path in enumerate(paths, 1):
        profile = profiler.profile_file(path)
        timeline = profile["timeline"]
        active = timeline["closed_active_span_seconds"]
        observed = timeline["all_observed_tool_intervals_union_within_active_seconds"]
        tools = {row["tool"]: row for row in profile["mcp_tools"]}
        result.append({
            "input_order": index,
            "invalid_log_lines": profile["invalid_jsonl_lines"],
            "closed_active_seconds": active,
            "observed_tool_seconds": observed,
            "observed_tool_share": round(observed / active, 4) if active else None,
            "active_unattributed_seconds": timeline["active_unattributed_seconds"],
            "unique_mcp_calls": profile["mcp_total"]["unique_calls"],
            "median_input_tokens": profile["usage"]["single_request_input_tokens"]["median"],
            "effort_by_turn": profile["efforts_by_turn_context"],
            "inspect_action_calls": tools.get("inspect_action", {}).get("calls", 0),
            "inspect_action_median_seconds": tools.get("inspect_action", {}).get("duration_seconds", {}).get("median"),
        })
    return result


def condition(field: str, value: str) -> dict:
    return {"target": {"paramTypes": "localVariable", "code": field, "dataType": "string"},
            "equalTo": "Equal",
            "value": {"paramTypes": "custom", "code": f"'{value}'", "dataType": "string"}}


def branch(conditions: dict[str, str], if_key: str, else_key: str) -> dict:
    def node(key, element, inputs=None):
        return {"key": key, "title": key, "elementKey": element, "paramsValue": {"inputParams": inputs or {}}}

    tests = {"condition": {"Logic": "And", "Filters": [condition(field, value) for field, value in conditions.items()]}}
    nodes = [node("decision", "IfCondition", tests), node(if_key, "SetVariable"),
             node("alternative", "Else"), node(else_key, "SetVariable"), node("end", "IfEnd")]
    return {"actionData": [{"key": "main", "title": "Offline policy fixture", "data": nodes}]}


def verify_static_routes() -> list[dict]:
    from gxp_core.canvas import ControlFlowAnalyzer

    scope = {"same_person": "Y", "same_organization": "Y"}
    shared_file = {**scope, "same_file": "Y", "state": "in_progress"}
    groups = [
        (branch({"state": "void"}, "retain_void_snapshot", "refresh_active_equivalence"), {
            "void_group_retains_snapshot": ({"state": "void"}, "retain_void_snapshot"),
            "active_group_can_refresh": ({"state": "active"}, "refresh_active_equivalence"),
            "group_status_missing": ({}, None),
        }, {"retain_void_snapshot", "refresh_active_equivalence"}),
        (branch(shared_file, "block_request", "allow_request"), {
            "same_file_different_versions_no_plan": ({**shared_file, "same_version": "N", "plan_created": "N"}, "block_request"),
            "same_file_with_additional_risk": ({**shared_file, "another_file_at_risk": "Y"}, "block_request"),
            "nonoverlapping_files": ({**shared_file, "same_file": "N"}, "allow_request"),
            "terminated_request_releases": ({**shared_file, "state": "terminated"}, "allow_request"),
            "different_organization_isolated": ({**shared_file, "same_organization": "N"}, "allow_request"),
            "intersection_missing": ({**scope, "state": "in_progress"}, None),
        }, {"block_request", "allow_request"}),
        (branch({**scope, "same_file": "Y", "state": "completed"}, "clear_shared_risk", "retain_existing_risk"), {
            "completed_request_clears_common_file": ({**shared_file, "state": "completed"}, "clear_shared_risk"),
            "additional_risk_file_remains": ({**shared_file, "state": "completed", "same_file": "N"}, "retain_existing_risk"),
            "in_progress_does_not_clear_risk": (shared_file, "retain_existing_risk"),
        }, {"clear_shared_risk", "retain_existing_risk"}),
    ]
    results = []
    for design, cases, decision_nodes in groups:
        matrix = ControlFlowAnalyzer().inspect(
            design, group="main", scenarios={name: inputs for name, (inputs, _) in cases.items()}
        )["scenario_matrix"]
        for item in matrix:
            name = item["name"]
            _, expected = cases[name]
            reached = {node["node_key"] for node in item["statically_reachable_nodes"]} & decision_nodes
            actual = next(iter(reached)) if len(reached) == 1 else None
            unresolved = bool(item["unresolved_inputs"])
            passed = actual == expected and unresolved == (expected is None)
            results.append({"case": name, "expected_route": expected or "unknown",
                            "observed_route": actual or "unknown", "passed": passed, "runtime_verified": False})
    if len(results) != sum(len(cases) for _, cases, _ in groups):
        raise AssertionError("Offline control-flow replay did not return every scenario")
    return results


def verify_guided_follow_up() -> dict:
    from gxp_core.canvas import CanvasInspector
    from gxp_core.canvas_budget import payload_size
    from gxp_core.service import GxpReadonlyService

    data, targets, _ = fixture()
    repo = FixtureRepository(data)
    service = object.__new__(GxpReadonlyService)
    service.repository, service.inspector = repo, CanvasInspector()
    identifier = IDENTITY["action_code"]
    found = service.inspect_action(identifier, terms=["setting"], max_nodes=8, max_output_bytes=65536)
    guidance = found["next_read"]
    if len(guidance) != 1 or guidance[0]["tool"] != "inspect_action":
        raise AssertionError("One compact discovery should yield one exact-target batch")
    arguments = guidance[0]["arguments"]
    if (arguments["design_id"] != found["design"]["design_id"]
            or arguments["expected_data_sha256"] != found["design"]["data_sha256"]
            or arguments.get("compact_values") is not True):
        raise AssertionError("Generated follow-up did not use compact values pinned to the discovered design")

    pages = [service.inspect_action(identifier, version=arguments["version"], design_id=arguments["design_id"],
                                    group=target["group_key"], node_key=target["node_key"], value_path="/paramsValue")
             for target in targets]
    standard_batch = service.inspect_action(**{**arguments, "compact_values": False})
    compact_batch = service.inspect_action(**arguments)
    expected = {(group["key"], node["key"]): node["paramsValue"]
                for group in data["actionData"] for node in group["data"]}
    legacy = {(page["group_key"], page["node_key"]): json.loads(page["value_page"]["text"]) for page in pages}
    def batch_values(batch):
        return {(target["group_key"], target["node_key"]): json.loads(target["values"][0]["text"])
                for target in batch["targets"]}

    legacy_bytes = sum(payload_size(page) for page in pages)
    standard_bytes = payload_size(standard_batch)
    compact_bytes = payload_size(compact_batch)
    byte_reduction = 1 - compact_bytes / legacy_bytes
    repo.raw += "\n"
    drift = service.inspect_action(**arguments)
    drift_detected = drift["batch_status"] == "version_drift" and not drift["evidence_complete"] and not drift["targets"]
    return {"shared_discovery_response_bytes": payload_size(found), "legacy_follow_up_calls": len(pages),
            "guided_follow_up_calls": 1, "legacy_follow_up_response_bytes": legacy_bytes,
            "standard_batch_response_bytes": standard_bytes, "guided_follow_up_response_bytes": compact_bytes,
            "follow_up_byte_reduction": round(byte_reduction, 4), "follow_up_byte_reduction_target": 0.3,
            "version_drift_detected": drift_detected,
            "passed": (standard_batch["evidence_complete"] and compact_batch["evidence_complete"]
                       and legacy == batch_values(standard_batch) == batch_values(compact_batch) == expected
                       and compact_bytes < standard_bytes and byte_reduction >= 0.3 and drift_detected)}


def verify_writer_coverage() -> dict:
    from gxp_core.canvas import CanvasInspector
    from gxp_core.service import GxpReadonlyService
    from gxp_core.writer_audit import audit_writers

    def node(key, element, inputs, outputs=None):
        return {"key": key, "elementKey": element,
                "paramsValue": {"inputParams": inputs, "outputParams": outputs or {}}}

    table = {"modelName": {"modelName": "training_groups"}}
    update = node("refresh", "UpdateData", {**table, "updateParams": [{"attribute": "equivalent_info"}]})
    dictionary = node("equivalence", "SetVariable", {
        "variableValue": {"code": 'new Dictionary<string, object> { {"equivalent_info", name} }'},
    }, {"variableName": {"code": "values"}})
    persist = node("persist", "UpdateDataByDict", {**table, "dictName": {"paramTypes": "localVariable", "code": "values"}})
    opaque = node("external_query", "CustomExt", {})
    guard = node("active_only", "IfCondition", {"condition": {"Logic": "And", "Filters": [condition("state", "active")]}})
    data = {"actionData": [{"key": "withdrawal", "data": [guard, update, node("end", "IfEnd", {})]},
                           {"key": "skill_change", "data": [dictionary, persist]},
                           {"key": "unknown_entry", "data": [opaque]}]}
    class WriterRepository(FixtureRepository):
        def resolve_actions(self, identifiers, *, include_form_names=False):
            if include_form_names:
                raise AssertionError("Writer audit should not enumerate form names")
            return [item for identifier in identifiers for item in self.resolve_action(identifier)]

    repository = WriterRepository(data)
    current = repository.load_design(IDENTITY["ref_id"], version="published")
    reader = SimpleNamespace(read=lambda *_: {
        "status": "read", "design_id": current["design_id"], "data_sha256": current["data_sha256"],
        "data_bytes": len(repository.raw.encode("utf-8")), "data_json": repository.raw,
    })
    with (patch("gxp_core.writer_audit.request_context", return_value=nullcontext()),
          patch("gxp_core.writer_audit._repository", return_value=repository),
          patch("gxp_core.writer_audit.WriterDesignReader", return_value=reader)):
        audit = audit_writers("training_groups", "equivalent_info", action_identifiers=[IDENTITY["action_code"]])
    writers = audit["writers"]
    observed = {(row["group_key"], row["node_key"], row["method"]) for row in writers}
    expected = {("withdrawal", "refresh", "field_mapping"), ("skill_change", "persist", "dictionary_literal")}
    conditions = {item["node_key"] for row in writers for item in row["parent_conditions"]}
    partial = "opaque_code" in audit["coverage"]["issues"] and not audit["coverage"]["static_scope_complete"]
    service = object.__new__(GxpReadonlyService)
    service.repository, service.inspector = repository, CanvasInspector()
    follow_ups = [service.inspect_action(**read["arguments"]) for read in audit["next_reads"]]
    follow_up_ok = len(follow_ups) == 1 and follow_ups[0]["evidence_complete"]
    return {"case": "periodic_equivalence_multiple_writers", "matched_writers": len(observed),
            "opaque_coverage_gap": partial, "guard_found": conditions == {"active_only"},
            "single_complete_follow_up": follow_up_ok, "runtime_verified": audit["runtime_verified"],
            "passed": (audit["status"] == "writers_found" and observed == expected and partial
                       and conditions == {"active_only"} and follow_up_ok and audit["runtime_verified"] is False)}


class FixtureVersionRepository:
    def __init__(self, draft: dict | None, published: dict | None):
        self.draft = draft
        self.published = published

    def get_design_versions(self, ref_id, *, include_deleted, include_content):
        if ref_id != IDENTITY["ref_id"] or include_deleted or include_content:
            raise AssertionError("Receipt verification must read only current metadata for the exact action")
        return [{"version": version, "design_id": f"{version}-fixture", "is_deleted": False, **value}
                for version, value in (("published", self.published), ("draft", self.draft)) if value is not None]

    def action_metadata(self, ref_id):
        if ref_id != IDENTITY["ref_id"]:
            raise AssertionError("Unexpected action metadata lookup")
        return IDENTITY


def look_binding_fixture() -> dict:
    """Return the actual Look wire payload of an exact page and published action."""
    from gxp_core.canvas import CanvasInspector
    from gxp_core.evidence_binding import project_binding
    from gxp_core.service import GxpReadonlyService
    from gxp_core.handoff_store import environment_scope

    app_id = "fixture-app"
    scope = environment_scope(CONFIG)
    project = SimpleNamespace(managed=True, database_scope=scope, project_id=scope, environment="test",
                              profile_revision="fixture-profile", activation_id="fixture-activation",
                              platform_binding={"app_id": app_id, "site_out_id": "fixture-site"})
    service = object.__new__(GxpReadonlyService)
    service.repository = repository = Mock()
    service.inspector = CanvasInspector()
    with patch("gxp_core.evidence_binding.get_context", return_value=project):
        service._evidence_scope = project_binding(CONFIG)
    page = {"route": "training", "page_id": "training-id", "out_id": "training-out", "application_id": app_id}
    action = {**IDENTITY, "page_id": page["page_id"], "application_id": app_id}
    repository.resolve_pages.return_value = [page]
    repository.list_page_actions.return_value = repository.resolve_action.return_value = [action]
    repository.load_design.return_value = {"design_id": "published-fixture", "version": "published",
        "data_sha256": "b" * 64, "csharp_sha256": "c" * 64, "metadata": action, "data_json": {"actionData": []}}
    listed = service.list_page_actions(page["route"], expected_binding=service._evidence_scope)
    inspected = service.inspect_control_flow(IDENTITY["action_code"], expected_binding=listed["actions"][0]["evidence_binding"])
    return inspected["evidence_binding"]


def run_write_fixtures(write_root: Path) -> dict:
    backend_name = "GxP2.Services/Business/BizflowsDesign/BizflowsCsharpService.cs"
    frontend_base = "src/core/common/ActionDesign/Element/Database/Model"
    snippets = [
        ("backend", backend_name, 'public DynamicFilterInfo WhereFormat(string where, params object[] paranames) {\n'
         '  var val = paranames[i]?.ToString() ?? "";\n}\npublic Dictionary<string, string> SortFormat'),
        ("frontend", frontend_base + "/DbModelWhere.tsx", 'params.push(data.ParamInput?.code ?? data.value);\n'
         '`_service.WhereFormat("${str}",${params.join(",")})`'),
        ("frontend", frontend_base + "/SelectData.tsx", "import { generateCsharpCode } from './DbModelWhere'\n"
         "`${generateCsharpCode(where)}`"),
    ]
    with tempfile.TemporaryDirectory(prefix="gxp-write-replay-") as directory:
        base = Path(directory)
        for source_kind, name, text in snippets:
            path = base / source_kind / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        request = {"before": BEFORE_TEXT, "after": SAVED_TEXT, "environment": CONFIG, "ref_id": IDENTITY["ref_id"],
                   "look_binding": look_binding_fixture(),
                   "sources": {key + "_repo": str(base / key) for key in ("backend", "frontend")}}
        completed = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", VERIFY_WRITE_CASES], cwd=write_root,
            input=json.dumps(request), encoding="utf-8", capture_output=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(write_root / "mcp"), "LOCALAPPDATA": directory},
        )
    if completed.returncode:
        raise RuntimeError("Offline Write worker failed:\n" + completed.stderr.strip())
    return json.loads(completed.stdout)


def verify_publication_receipt(produced: dict) -> list[dict]:
    from gxp_core.handoff_store import environment_scope
    from gxp_core.service import GxpReadonlyService

    receipt = produced["receipt"]
    if not receipt or not produced["unverified_omitted"]:
        raise AssertionError("Write must issue a receipt only when the saved evidence matches")

    def hashes(source):
        return {"data_sha256": hashlib.sha256(source["data"].encode("utf-8")).hexdigest(),
                "csharp_sha256": hashlib.sha256(source["csharp_code"].encode("utf-8")).hexdigest()}

    before, saved = hashes(BEFORE_TEXT), hashes(SAVED_TEXT)
    if receipt["saved"] != saved or receipt["before"] != before or receipt["environment_scope"] != environment_scope(CONFIG):
        raise AssertionError("Write receipt and Look observations use different byte or environment scopes")
    cases = [
        ("only_draft_has_saved_bytes", saved, before, receipt, "pending_publish"),
        ("published_copy_matches_receipt", saved, saved, receipt, "published_expected"),
        ("stale_publish_overwrote_both_copies", before, before, receipt, "candidate_missing"),
        ("current_published_copy_missing", saved, None, receipt, "pending_publish"),
        ("published_fingerprints_unavailable", saved, {}, receipt, "unknown"),
        ("different_environment_unresolved", saved, saved, {**receipt, "environment_scope": "0" * 64}, "unknown"),
    ]
    service = object.__new__(GxpReadonlyService)
    service.database = SimpleNamespace(config=CONFIG)
    results = []
    for name, draft, published, expected_saved, expected in cases:
        service.repository = FixtureVersionRepository(draft, published)
        result = service.get_design_versions(IDENTITY["ref_id"], expected_saved=expected_saved)
        verification = result["publication_verification"]
        passed = verification["status"] == expected and verification["runtime_verified"] is False
        results.append({"case": name, "expected_status": expected, "observed_status": verification["status"],
                        "copy_sync_status": result["sync_status"], "passed": passed, "runtime_verified": False})
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-root", type=Path, default=LOOK_ROOT.parent / "write")
    parser.add_argument("--threads", type=Path, nargs=3, metavar="JSONL",
                        help="Exactly three explicit Codex logs, in the desired order. Reports aggregate metadata only.")
    args = parser.parse_args()
    root = args.write_root.resolve()
    if not (root / "mcp/gxp_editor/handoff_import.py").is_file():
        parser.error("--write-root must point to a Write checkout")
    if args.threads:
        paths = [path.resolve() for path in args.threads]
        if len(set(paths)) != 3 or not all(path.is_file() and path.suffix.lower() == ".jsonl" for path in paths):
            parser.error("--threads requires three distinct existing .jsonl files")

    sys.path.insert(0, str(LOOK_ROOT / "mcp"))
    evidence = run(root)
    guidance = verify_guided_follow_up()
    static_cases = verify_static_routes()
    writer_case = verify_writer_coverage()
    write_cases = run_write_fixtures(root)
    query_cases = write_cases["query_cases"]
    binding_cases = write_cases["binding_cases"]
    publication_cases = verify_publication_receipt(write_cases)
    result = {
        "scope": "Offline synthetic evidence and static scenario replay. No live MCP, database, approvals, publishing, browser or model calls.",
        "browser_pre_signature": {"status": "unverified", "required_evidence": "Actual click, event entry, request and blocking response before signature."},
        "database_query_semantics": {"status": "unverified", "required_evidence": "Actual query parameter type and matching row under the runtime binding."},
        "evidence": evidence,
        "guided_follow_up": guidance,
        "static_scenarios": static_cases,
        "field_writer_scenario": writer_case,
        "publication_receipt_scenarios": publication_cases,
        "write_query_operand_scenarios": query_cases,
        "cross_tool_binding_scenarios": binding_cases,
        "goal_met": (evidence["goal_met"] and guidance["passed"] and writer_case["passed"]
                     and all(row["passed"] for row in static_cases + publication_cases + query_cases + binding_cases)),
    }
    if args.threads:
        result["historical_baselines"] = profile_threads(root, paths)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["goal_met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
