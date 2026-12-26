"""Small, unsigned transport guidance; never a replacement for source evidence."""
from __future__ import annotations

from copy import deepcopy


def guidance(code, affects, *, next_read=None, can_continue=(), stop_reason=None, attempted=()):
    return {
        "evidence_gaps": [{"code": code, "affects": list(affects) if isinstance(affects, (list, tuple)) else [affects],
                           "next_read": deepcopy(next_read), "can_continue": list(can_continue)}],
        "fallback": {"attempted": list(attempted), "stop_reason": stop_reason,
                     "max_additional_calls": 3, "budget_ms": 30000},
    }


def evidence_scope(scope, gaps, counterevidence):
    """Report only limitations and contrary facts observable in this result."""
    result = {"coverage_status": "partial" if gaps else "complete_in_scope",
              "coverage_scope": scope, "counterevidence": counterevidence, "evidence_gaps": []}
    for code, affects in gaps:
        item = guidance(code, affects, can_continue=(scope,), stop_reason="additional_evidence_required")
        result["evidence_gaps"].extend(item["evidence_gaps"])
        result["fallback"] = item["fallback"]
    return result


def control_flow_evidence(flow, runtime_copy):
    gaps, facts = [], []
    if flow["structure_status"] != "valid":
        gaps.append(("control_structure_unresolved", "branch_ownership"))
    if (flow["group_resolution"]["status"] not in {"unique", "all"}
            or any(row["code"] == "node_not_found" for row in flow["warnings"])):
        gaps.append(("selected_location_unresolved", "selected_control_flow"))
    if not runtime_copy:
        gaps.append(("not_current_published_copy", "current_runtime_configuration"))
    if flow["scope"]["mode"] == "summary":
        gaps.append(("summary_only", "branch_coverage"))
    if any(flow["truncation"].get(field) for field in ("nodes", "edges", "control_tree_omitted")):
        gaps.append(("graph_budget_reached", "dependency_completeness"))
    if flow["graph"].get("unresolved_variables"):
        gaps.append(("variable_binding_unresolved", "field_lineage"))
    calls = flow.get("call_flow")
    if calls and calls["status"] != "ok":
        gaps.append(("call_chain_incomplete", "cross_action_lineage"))
    if calls and flow["step_analysis"]["complete"] is False:
        gaps.append(("entry_steps_incomplete", "whole_entry_step_count"))
    unresolved = False
    rejected = 0
    for scenario in flow["scenario_matrix"]:
        unresolved |= bool(scenario["unresolved_inputs"])
        for block in scenario["blocks"]:
            for branch in block["branches"]:
                unresolved |= branch["result"] == "unknown"
                if branch["result"] == "false" and flow["structure_status"] == "valid":
                    rejected += 1
                    if len(facts) < 8:
                        facts.append({"fact": "branch_excluded_for_supplied_inputs",
                                      "scenario": scenario["name"], "group_key": block["group_key"],
                                      "node_key": branch["branch"]["node_key"]})
    if unresolved:
        gaps.append(("scenario_inputs_unresolved", "static_path"))
    if any(case.get("statically_unresolved_nodes") for case in flow["scenario_matrix"]):
        gaps.append(("execution_scope_unresolved", "static_path"))
    if any(row["status"] == "incomplete" for row in flow.get("path_comparison", {}).get("cases", [])):
        gaps.append(("checkpoint_evidence_unresolved", "first_static_difference"))
    return {**evidence_scope("selected_static_control_flow", gaps, facts),
            "excluded_branch_count": rejected, "runtime_verified": False}


def record_evidence(proof, truncated, comparison):
    gaps, facts = [], []
    status = proof["status"]
    if truncated:
        gaps.append(("record_limit_reached", "all_matching_records"))
    if status == "record_key_not_declared" and comparison is None:
        gaps.append(("record_key_not_declared", "specific_record_identity"))
    if status == "cardinality_unavailable":
        gaps.append((status, "record_count"))
    if status == "multiple_matches":
        facts.append({"fact": "multiple_records_for_declared_key", "at_least": proof["matched_at_least"]})
        gaps.append(("non_unique_record", "single_record_attribution"))
    if proof["matched_at_least"] == 0:
        facts.append({"fact": "no_match_in_supplied_filters", "scope": proof["filter_scope"]})
        if proof["filter_scope"] != "key_only":
            gaps.append(("zero_rows_not_key_absence", "business_key_absence"))
    if comparison:
        if comparison["status"] == "incomplete" and not truncated:
            gaps.append(("incomplete_key_values", "business_key_comparison"))
        if comparison["status"] == "different":
            facts.append({"fact": "business_key_multiset_differs_in_filter_scope"})
    return evidence_scope("filtered_records", gaps, facts)
