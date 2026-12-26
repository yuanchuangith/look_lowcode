"""Compare confirmed checkpoints with static paths, never with an assumed run."""
from __future__ import annotations


def validate_expected_paths(expected, scenarios, group, node_key, start, end):
    if not group or node_key is not None or start is not None or end is not None:
        raise ValueError("expected_paths requires one complete group without node_key/start/end")
    if (not isinstance(expected, dict) or not expected or not isinstance(scenarios, dict)
            or not expected.keys() <= scenarios.keys() or len(expected) > 20):
        raise ValueError("expected_paths must name 1..20 supplied scenarios")
    for checks in expected.values():
        if not isinstance(checks, dict) or not 1 <= len(checks) <= 30:
            raise ValueError("expected_paths requires 1..30 node keys per scenario")
        for key, value in checks.items():
            if (not isinstance(key, str) or not key.strip()
                    or (type(value) is not bool and value != "last_write")):
                raise ValueError("Each expected_paths node key requires true, false or 'last_write'")


def _where(group, index):
    node = group["nodes"][index]
    return {"group_key": group["group_key"], "node_key": node["key"], "canvas_line": index + 1,
            "node_type": node["elementKey"]}


def _return_sources(flow, location, root, states):
    """A binding is a clue, not proof that the returned value reached this IF."""
    calls = flow.get("call_flow")
    if not calls or calls["status"] != "ok":
        return []
    nodes = {n["id"]: n for n in calls["nodes"]}
    edges = calls["edges"]
    conditions = {e["source"] for e in edges if e["type"] == "condition"
                  and nodes[e["target"]].get("design") == root
                  and nodes[e["target"]].get("group_key") == location["group_key"]
                  and nodes[e["target"]].get("node_key") == location["node_key"]}
    result = []
    for edge in edges:
        if edge["type"] != "return_to_caller" or edge["target"] not in conditions:
            continue
        via = nodes[edge["via"]]
        if (via["design"] != root or via["group_key"] != location["group_key"]
                or via["canvas_line"] >= location["canvas_line"] or states[via["node_key"]][0] is False):
            continue
        for source in edges:
            if source["target"] == edge["source"] and source["type"] in {"returns", "assigns_output"}:
                origin = nodes[source["source"]]
                result.append({"call_key": via["node_key"], "receiver": nodes[edge["target"]]["name"],
                               "relation": source["type"], "design": origin["design"],
                               "group_key": origin["group_key"], "node_key": origin["node_key"]})
    return result


def compare_paths(flow, selection, action, design_id, expectations):
    """Keep the first difference *among checked locations* in canvas order."""
    groups = selection["selected_groups"]
    group = groups[0] if len(groups) == 1 else None
    summary = {"action_code": action.get("action_code"), "ref_id": action.get("ref_id"),
               "scope": "selected_group_static_checkpoints", "runtime_verified": False, "cases": []}
    available = (group and group["structure_status"] == "valid"
                 and flow["group_resolution"]["match_kind"] in {"exact_key", "exact_title"}
                 and all(node.get("key") for node in group["nodes"]))
    positions = {node["key"]: i for i, node in enumerate(group["nodes"])} if available else {}
    root = str(action["ref_id"]) + "@" + str(design_id)
    for scenario in flow["scenario_matrix"]:
        name = scenario["name"]
        if name not in expectations:
            continue
        checks = expectations[name]
        row = {"scenario": name, "status": "incomplete", "last_match": None, "first_difference": None}
        summary["cases"].append(row)
        if not available:
            row["reason"] = "group_or_structure_unresolved"
            continue
        missing = sorted(checks.keys() - positions.keys())
        if missing:
            row.update(reason="checkpoint_not_found", missing=missing)
            continue
        trace = selection["scenario_traces"][name]
        states = trace["states"]
        for key in sorted(checks, key=positions.get):
            index = positions[key]
            checkpoint = _where(group, index)
            wanted = checks[key]
            actual, cause, reason = states[key]
            if wanted == "last_write" and actual is True:
                actual, cause, reason = trace["last_writes"].get(key, (None, key, "assignment_target_unresolved"))
            if actual is None:
                row.update(reason=reason, unresolved_at=_where(group, positions[cause]), checkpoint=checkpoint)
                break
            if actual != (True if wanted == "last_write" else wanted):
                location = _where(group, positions[cause])
                row.update(status="diverged", first_difference={
                    "at": location, "checkpoint": checkpoint, "reason": reason,
                    "expected": wanted, "observed": actual,
                    "value_sources": trace["sources"].get(cause, {}),
                    "return_candidates": _return_sources(flow, location, root, states),
                })
                break
            row["last_match"] = checkpoint
        else:
            row["status"] = "consistent"
    return summary
