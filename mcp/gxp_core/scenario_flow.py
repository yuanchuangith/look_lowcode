"""One ordered static walk supplies both branch evidence and path comparisons."""
from __future__ import annotations

from dataclasses import dataclass

from .canvas import _node_ref, evaluate_condition_ast
from .canvas_references import parameter_code
from .scenario_values import ScenarioValues, _identity, assignments


def _truth(state):
    return {True: "true", False: "false", None: "unknown"}[state[0]]


@dataclass
class _Frame:
    family: str
    entry: tuple
    after: tuple
    active: tuple
    remaining: tuple
    report: dict | None = None
    caught: tuple | None = None
    arm: str = ""
    has_catch: bool = False


def _stop(frames, kind, key, current, scope):
    """Propagate a transfer only through the blocks it leaves. Finally still runs."""
    destination = {"BreakLoop": "loop", "ContinueLoop": "loop", "ThrowError": "try"}.get(kind, scope)
    definite = current[0] is True and kind != "CustomCode"
    reason = {"ExitAction": f"prior_{scope}_exit", "BreakLoop": "prior_loop_break",
              "ContinueLoop": "prior_loop_continue", "ThrowError": "prior_throw"}.get(kind)
    if not definite:
        reason = "prior_exit_unresolved" if kind == "ExitAction" else "dynamic_control_unresolved"
    stopped = (False if definite else None, key, reason)
    for frame in reversed(frames):
        if frame.family == destination and destination != "action":
            if destination == "try":
                if frame.arm == "try" and frame.has_catch:
                    frame.caught = (True if definite else None, key, "exception_routed")
                    break
            else:
                break
        if frame.after[0] is not False:
            frame.after = stopped
    # No later statement in the same arm can run after an unconditional transfer,
    # even if entry into that arm (e.g. a lock or a loop iteration) is uncertain.
    frames[-1].active = stopped if kind == "CustomCode" else (False, key, reason)


def _condition(frame, branch, values, unresolved):
    key, available = branch["node_key"], frame.remaining
    values.sources = {}
    values.unknown_origin = None
    if available[0] is False:
        evaluation = {"result": "unknown", "unresolved_inputs": [], "skipped": available[2]}
        state = available
    else:
        if branch["role"] == "else":
            evaluation = {"result": "true", "unresolved_inputs": []}
        else:
            evaluation = evaluate_condition_ast(branch["condition_ast"], values.inputs, resolver=values.resolve)
        unresolved.extend(evaluation["unresolved_inputs"])
        if values.sources:
            evaluation["value_sources"] = values.sources
        truth = evaluation["result"]
        if truth == "false":
            state = (False, key, "branch_excluded")
        elif truth == "true":
            state = (True, key, "branch_selected") if available[0] else available
            frame.remaining = (False, key, "earlier_arm_selected")
        else:
            cause = values.unknown_origin or key
            state = (None, cause, "condition_unresolved")
            if available[0] is True:
                frame.remaining = state
    if frame.family == "loop" and state[0] is not False:
        state = (None, key, "iteration_requires_observation")
    frame.active = state
    if frame.report is not None:
        location = {field: branch[field] for field in ("node_key", "canvas_line", "role")}
        frame.report["branches"].append({"branch": location, "condition": branch["condition"],
                                         "result": _truth(state), "evaluation": evaluation})
        if state[0] is True:
            frame.report.update(hit_branch=location, path_result="resolved")
        elif state[0] is None:
            frame.report["path_result"] = "unknown"
    return state


class ScenarioProgram:
    """Compile static identities once per selected group, not once per sample."""
    def __init__(self, group, selected):
        self.group, self.selected = group, selected
        self.identities, self.starts, self.arms = {}, {}, {}
        for block in group["blocks"]:
            self.starts[block["span"]["start"]] = block
            for branch in block["branches"]:
                self.arms[branch["internal_index"]] = branch
        self.targets = {i: rows for i, node in enumerate(group["nodes"])
                        if (rows := list(assignments(node, self.key_for)))}

    def key_for(self, code):
        if code not in self.identities:
            self.identities[code] = _identity(code)
        return self.identities[code]

    def run(self, row):
        group, selected = self.group, self.selected
        values = ScenarioValues(row["inputs"], group["group_key"], self.key_for, row["variable_changes"])
        root = (True, "", "on_straight_path")
        if group["structure_status"] != "valid":
            root = (None, "", "control_scope_unresolved")
        frames = [_Frame("action", root, root, root, root)]
        states, sources = {}, {}
        # Read the prefix so a range never forgets a preceding assignment or exit.
        last = max(selected)
        for index, (node, meta) in enumerate(zip(group["nodes"], group["node_control_flow"])):
            if index > last:
                break
            key, kind = str(node.get("key", "")), str(node.get("elementKey", ""))
            visible = index in selected
            frame = frames[-1]
            state = frame.active
            if index in self.starts:
                block = self.starts[index]
                family, span = block["family"], block["span"]
                frame = _Frame(family, state, state, state, state)
                frames.append(frame)
                if family in {"if", "loop"} and visible and span["end"] in selected:
                    frame.report = {"group_key": group["group_key"], "block_id": block["block_id"],
                                    "family": family, "branches": [], "hit_branch": None, "path_result": "excluded"}
                    row["blocks"].append(frame.report)
                if family == "lock" and state[0] is not False:
                    state = frame.active = (None, key, "lock_entry_unresolved")
                elif family == "try":
                    frame.arm = "try"
                    frame.has_catch = any(arm["role"] == "catch" for arm in block["branches"])
                elif family == "loop":
                    outputs = (node.get("paramsValue") or {}).get("outputParams") or {}
                    values.loops.append(({parameter_code(v) for v in outputs.values()}, key))
            if index in self.arms and frame.family in {"if", "loop"}:
                state = _condition(frame, self.arms[index], values, row["unresolved_inputs"])
                if values.sources:
                    sources[key] = values.sources
            elif meta["role"] in {"catch", "finally"} and frame.family == "try":
                frame.arm = meta["role"]
                if frame.arm == "catch":
                    state = frame.entry if frame.entry[0] is False else (
                        frame.caught or (None, key, "exception_requires_observation"))
                else:
                    state = frame.entry
                frame.active = state
            elif meta["role"] in {"if_end", "loop_end", "end_try", "lock_end"} and len(frames) > 1:
                closed = frames.pop()
                if closed.family == "loop":
                    values.loops.pop()
                frames[-1].active = closed.after
                state = (None, key, "control_scope_unresolved")
            elif meta["role"] == "statement":
                if visible:
                    if state[0] is True:
                        row["statically_reachable_nodes"].append({"group_key": group["group_key"], **_node_ref(index, node)})
                    else:
                        field = "statically_excluded_nodes" if state[0] is False else "statically_unresolved_nodes"
                        row[field].append({"group_key": group["group_key"], "node_key": key, "canvas_line": index + 1,
                                           "cause": state[1] or key, "reason": state[2]})
                if index in self.targets or kind in {"CallAction", "CallPublicAction", "CallInterface", "CustomCode"}:
                    values.apply(node, self.targets.get(index, ()), state, index, meta["enclosing_path"], visible)
                if state[0] is not False and kind in {"ExitAction", "BreakLoop", "ContinueLoop", "ThrowError", "CustomCode"}:
                    _stop(frames, kind, key, state, meta.get("exit_scope", "action"))
            if key:
                states[key] = state if state[1] else (state[0], key, state[2])
        if last < group["node_count"] - 1:
            for item in values.last_change.values():
                item["effective"] = None
        return {"states": states, "sources": sources, "last_writes": values.last_writes()}


def evaluate_scenarios(groups, cases, selected, traces):
    if not cases:
        return []
    programs = [ScenarioProgram(group, selected[group["group_key"]]) for group in groups]
    result = []
    for name, inputs in cases:
        row = {"name": name, "inputs": inputs, "blocks": [], "statically_reachable_nodes": [],
               "statically_excluded_nodes": [], "statically_unresolved_nodes": [],
               "unresolved_inputs": [], "variable_changes": [], "execution_claim": "static_three_state_evaluation_only"}
        for program in programs:
            trace = program.run(row)
            if traces is not None:
                traces[name] = trace
        row["unresolved_inputs"] = list(dict.fromkeys(row["unresolved_inputs"]))
        result.append(row)
    return result

