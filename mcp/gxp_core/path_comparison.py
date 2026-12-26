"""Compare confirmed checkpoints with static paths, never with an assumed run."""
from __future__ import annotations

import re

from .canvas import node_facts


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


def _path_states(group, scenario):
    """A checkpoint is a selected IF arm or a statement on that path.

    The matrix already handles parent gates and sibling precedence. A previous
    action exit additionally precludes later statements. Locks and exceptions
    are not ordinary function returns.
    """
    branches = {}
    for block in scenario["blocks"]:
        hit = block["hit_branch"] or {}
        for arm in block["branches"]:
            key = arm["branch"]["node_key"]
            selected = hit.get("node_key")
            if block["family"] != "if":
                branches[key] = (None, key, "iteration_requires_observation")
            elif arm["result"] == "unknown":
                branches[key] = (None, key, "condition_unresolved")
            elif arm["result"] == "true":
                branches[key] = (True, key, "branch_selected")
            elif selected and hit["canvas_line"] < arm["branch"]["canvas_line"]:
                branches[key] = (False, selected, "earlier_arm_selected")
            else:
                branches[key] = (False, key, "branch_excluded")

    states, stopped = {}, None
    for node, meta in zip(group["nodes"], group["node_control_flow"]):
        key = node.get("key")
        if not key:
            continue
        state = (True, key, "on_straight_path")
        for parent in meta["enclosing_path"]:
            state = states.get(parent, (None, parent, "control_scope_unresolved"))
            if state[0] is not True:
                break
        if state[0] is True:
            if meta["role"] in {"if_root", "else_if", "else", "loop_root"}:
                state = branches.get(key, (None, key, "condition_unresolved"))
            elif meta["role"] != "statement":
                state = (None, key, "control_scope_unresolved")
        if stopped is not None and (stopped[0] is False or state[0] is not False):
            state = stopped
        states[key] = state
        if state[0] is False or stopped is not None:
            continue
        kind = node["elementKey"]
        if kind == "ExitAction" and meta.get("exit_scope") == "action":
            stopped = ((False, key, "prior_action_exit") if state[0] is True
                       else (None, key, "prior_exit_unresolved"))
        elif kind in {"ThrowError", "CustomCode"}:
            stopped = (None, key, "dynamic_control_unresolved")
    return states


def _assignment(node):
    if node.get("elementKey") == "SetVariableValue":
        inputs = (node.get("paramsValue") or {}).get("inputParams") or {}
        selector = inputs.get("variableName")
        if not isinstance(selector, dict) or not isinstance(selector.get("code"), str):
            return None
        component = re.fullmatch(r"""inbiz\(\s*(['"])([\w.-]+)\1\s*\)""", selector["code"].strip())
        if component and inputs.get("attributeName") == "value":
            return "component", component[2], ["value"]
        access = node_facts(node).get("assignment_access")
        if access and access["path_complete"]:
            return access["scope"], access["name"], access["path"]
    return None


def _last_write(group, index, states):
    node = group["nodes"][index]
    key = node["key"]
    target = _assignment(node)
    if not target:
        return None, key, "assignment_target_unresolved"
    if states[key][0] is not True:
        return states[key]
    for other in group["nodes"][index + 1:]:
        other_key = other.get("key")
        selected = states[other_key][0]
        if selected is False:
            continue
        if other.get("elementKey") in {"CallAction", "CallPublicAction", "CustomCode"}:
            return None, other_key, "later_effect_unresolved"
        if other.get("elementKey") != "SetVariableValue":
            continue
        changed = _assignment(other)
        if changed == target and selected is True:
            return False, other_key, "later_assignment"
        if not changed or changed == target or (
                changed[:2] == target[:2] and target[2][:len(changed[2])] == changed[2]):
            return None, other_key, "later_assignment_unresolved"
    return True, key, "last_direct_assignment"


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
        states = _path_states(group, scenario)
        for key in sorted(checks, key=positions.get):
            index = positions[key]
            checkpoint = _where(group, index)
            wanted = checks[key]
            actual, cause, reason = (_last_write(group, index, states) if wanted == "last_write" else states[key])
            if actual is None:
                row.update(reason=reason, unresolved_at=_where(group, positions[cause]), checkpoint=checkpoint)
                break
            if actual != (True if wanted == "last_write" else wanted):
                location = _where(group, positions[cause])
                row.update(status="diverged", first_difference={
                    "at": location, "checkpoint": checkpoint, "reason": reason,
                    "expected": wanted, "observed": actual,
                    "return_candidates": _return_sources(flow, location, root, states),
                })
                break
            row["last_match"] = checkpoint
        else:
            row["status"] = "consistent"
    return summary
