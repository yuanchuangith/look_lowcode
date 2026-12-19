"""Static canvas size, shared by the standalone Look and Write packages.

A group is projected once. Its contribution is multiplied by the number of
call sites reaching it; branch selection and runtime loop counts play no role.
"""
from collections import Counter
from dataclasses import dataclass, field
import re


STEP_LIMIT = 150
EXCLUDED = frozenset({"CustomExt", "breakpoint", "IfEnd", "LoopEnd", "EndTry", "SyncLockEnd"})
LOCAL_CALLS = {"CallAction", "SetTimeout"}
CALLS = LOCAL_CALLS | {"CallPublicAction"}


def _target(value):
    return value if isinstance(value, str) and re.fullmatch(r"[\w-]{1,128}", value) else ""


def project(canvas):
    """Keep only the structure needed to replay the count (no business values)."""
    groups = {}
    for group in canvas.get("actionData", []):
        key = group["key"]
        if key in groups:
            raise ValueError("动作分组标识重复，无法统计调用链。")
        calls, callbacks = [], []
        count = depth = 0
        for node in group.get("data", []):
            kind = node.get("elementKey")
            if kind in EXCLUDED:
                continue
            count += 1
            depth = max(depth, len(node.get("depth") or ()))
            inputs = (node.get("paramsValue") or {}).get("inputParams") or {}
            if kind == "ComponentEvent":
                action = inputs.get("action")
                if isinstance(action, dict) and _target(action.get("value")):
                    callbacks.append(action["value"])
            elif kind in CALLS:
                action = inputs.get("actionName")
                action = action if isinstance(action, dict) else {}
                public = kind == "CallPublicAction"
                target = (action.get("id") or action.get("code") or action.get("value")) if public else action.get("value")
                calls.append({"node_key": node["key"], "kind": kind, "target": _target(target)})
        groups[key] = {"steps": count, "depth": depth, "calls": calls, "callbacks": callbacks}
    return groups


def entry_keys(groups):
    targets = {call["target"] for group in groups.values() for call in group["calls"]
               if call["kind"] in LOCAL_CALLS}
    callbacks = {key for group in groups.values() for key in group["callbacks"]}
    roots = [key for key in groups if key == "main" or key in callbacks or key not in targets]
    # Detached recursive components must not disappear for lack of a root.
    seen = set()
    pending = list(roots)
    for key in [None, *groups]:
        if key is not None and key not in seen:
            roots.append(key)
            pending.append(key)
        while pending:
            current = pending.pop()
            if current in seen or current not in groups:
                continue
            seen.add(current)
            pending.extend(call["target"] for call in groups[current]["calls"] if call["kind"] in LOCAL_CALLS)
    return roots


@dataclass
class _Cost:
    steps: int = 0
    depth: int = 0
    control: int = 0
    visits: Counter = field(default_factory=Counter)
    gaps: set = field(default_factory=set)


def measure(groups, public, *, entries=None, max_depth=64, root_ref=""):
    """public(identifier) returns a version-bound projection, or None if unavailable."""
    sources = {"": groups}
    cache = {}
    incomplete = {}

    def visit(source, key, active):
        identity = (source, key)
        if (identity, len(active)) in incomplete:
            return incomplete[identity, len(active)]
        if identity in cache and len(active) + cache[identity].depth <= max_depth:
            return cache[identity]
        group = sources[source][key]
        result = _Cost(steps=group["steps"], control=group["depth"])
        result.visits[identity] = 1
        active.add(identity)
        for call in group["calls"]:
            target = call["target"]
            target_source = source
            reason = ""
            if not target:
                reason = "dynamic_target"
            elif len(active) > max_depth:
                reason = "depth_limit"
            elif call["kind"] == "CallPublicAction":
                other = public(target)
                if not other:
                    reason = "public_unavailable"
                else:
                    target_source = other["ref_id"]
                    sources[target_source] = other["groups"]
                    target = "main"
                    if target_source == root_ref:
                        reason = "recursive_call"
            if not reason:
                if (target_source, target) in active:
                    reason = "recursive_call"
                elif target not in sources[target_source]:
                    reason = "group_missing"
            if reason:
                result.gaps.add((source, key, call["node_key"], reason))
                continue
            child = visit(target_source, target, active)
            result.steps += child.steps
            result.depth = max(result.depth, 1 + child.depth)
            result.control = max(result.control, child.control)
            result.visits.update(child.visits)
            result.gaps.update(child.gaps)
        active.remove(identity)
        if not result.gaps:
            cache[identity] = result
        else:
            # Repeated paths into the same incomplete subtree are still
            # incomplete; never expand an exponential tree of broken calls.
            incomplete[identity, len(active)] = result
        return result

    rows = []
    for key in entry_keys(groups) if entries is None else entries:
        if key not in groups:
            continue
        incomplete.clear()
        cost = visit("", key, set())
        rows.append({
            "group_key": key, "steps": cost.steps, "complete": not cost.gaps,
            "call_depth": cost.depth, "control_depth": cost.control,
            "contributions": [
                {"ref_id": source, "group_key": group, "visits": visits,
                 "steps": visits * sources[source][group]["steps"]}
                for (source, group), visits in cost.visits.items()],
            "unresolved": [{"ref_id": ref, "group_key": group, "node_key": node, "reason": reason}
                           for ref, group, node, reason in sorted(cost.gaps)],
        })
    return rows
