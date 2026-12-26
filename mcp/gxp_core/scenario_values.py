"""Ordered, non-executing scalar data flow for one static scenario and one group."""
from __future__ import annotations

import re

from .canvas import _literal, _operand, _resolve_operand
from .canvas_references import parameter_code, variable_access


_COMPONENT = re.compile(r"""inbiz\(\s*(['"])([\w.-]+)\1\s*\)(?:\.([\w$]+))?""")
_NAME = re.compile(r"[a-zA-Z_$][\w$]*")
_SIMPLE = re.compile(r"(!)?\s*([a-zA-Z_$][\w$]*(?:\.[a-zA-Z_$][\w$]*)*)\s*(?:([+-])\s*(\d+))?")
_CALLS = {"CallAction", "CallPublicAction", "CallInterface"}
_UNKNOWN = object()


def _identity(code):
    code = code.strip()
    if _NAME.fullmatch(code):
        return "local", code, ()
    component = _COMPONENT.fullmatch(code)
    if component:
        return "component", component[2], (component[3],) if component[3] else ()
    access = variable_access(code)
    if not access or not access["path_complete"]:
        return None
    scope, name, path = access["scope"], access["name"], tuple(access["path"])
    if name in {"inputParams", "outputParams"} and path:
        return name, path[0], path[1:]
    return scope, name, path


def _selector(parameter, key_for, attribute=None):
    code = parameter_code(parameter)
    if attribute:
        if not isinstance(attribute, str) or not _NAME.fullmatch(attribute):
            return None
        code += "." + attribute
    return key_for(code) if code else None


def assignments(node, key_for):
    """Extract executable destinations; display labels are never identifiers."""
    params = node.get("paramsValue") or {}
    inputs = params.get("inputParams") or {}
    outputs = params.get("outputParams") or {}
    kind = str(node.get("elementKey", ""))
    if kind == "SetVariableValue":
        yield _selector(inputs.get("variableName"), key_for, inputs.get("attributeName")), inputs.get("attributeValue")
    elif kind == "SetVariable" and outputs.get("variableName"):
        yield _selector(outputs["variableName"], key_for), inputs.get("variableValue")
    elif kind in _CALLS or kind.startswith("Select") or kind in {"GetData", "QueryData", "GetModelData", "GetDataList"}:
        for slot in outputs.values():
            if isinstance(slot, dict) and slot.get("code"):
                yield key_for(str(slot["code"])), None


def _label(target):
    scope, name, path = target
    base = str(name) if scope == "local" else f"{scope}.{name}"
    return base + "".join(f".{part}" for part in path)


def _same_base(a, b):
    return a[:2] == b[:2] and (a[2][:len(b[2])] == b[2] or b[2][:len(a[2])] == a[2])


class ScenarioValues:
    def __init__(self, inputs, group_key, key_for, changes):
        self.inputs, self.group_key, self.key_for = inputs, group_key, key_for
        self.changes = changes
        self.values = {}
        self.by_base = {}
        self.reads = set()
        self.sources = {}
        self.unknown_origin = None
        self.last_change = {}
        self.barriers = {}
        self.direct = {}
        self.superseded = {}
        self.loops = []

    def _lookup(self, target):
        if not target:
            return None
        if target[0] == "local":
            for names, key in reversed(self.loops):
                if target[1] in names:
                    return _UNKNOWN, key
        if target in self.values:
            return self.values[target]
        # A replaced object invalidates previously supplied descendants, even if
        # this is the first read of a descendant in the selected fragment.
        for length in range(len(target[2]) - 1, -1, -1):
            ancestor = target[0], target[1], target[2][:length]
            if ancestor in self.values:
                return _UNKNOWN, self.values[ancestor][1]
        return self.barriers.get(target[0])

    def resolve(self, operand, inputs):
        code = (operand.get("code") or str(operand.get("value") or "")).strip()
        if operand["kind"].lower() in {"literal", "custom", "dictionaryvariable"} and _literal(code)[0]:
            return _resolve_operand(operand, inputs)
        target = self.key_for(code)
        if target:
            self.reads.add(target)
            result = self._lookup(target)
            if result:
                value, origin = result
                self.sources[_label(target)] = origin
                if value is _UNKNOWN:
                    self.unknown_origin = origin
                    return False, None, origin
                return True, value, origin
        # Aliases are initial scenario inputs, not a way to revive a value killed by a write.
        if not target and any(self.values.get(self.key_for(token)) for token in _NAME.findall(code)):
            return False, None, ""
        return _resolve_operand(operand, inputs)

    def _rhs(self, raw):
        if raw is None:
            return _UNKNOWN
        code = parameter_code(raw).strip()
        if not code and isinstance(raw, dict) and type(raw.get("value")) in (bool, int, float):
            return raw["value"]
        known, value = _literal(code)
        if known:
            return value
        match = _SIMPLE.fullmatch(code)
        if match:
            operand = _operand({"code": match[2]}, source_path="")
        elif self.key_for(code):
            operand = _operand(raw, source_path="")
        else:
            return _UNKNOWN
        ok, value, _ = self.resolve(operand, self.inputs)
        if not ok or isinstance(value, (list, dict)):
            return _UNKNOWN
        if match and match[1]:
            return not value if isinstance(value, bool) and not match[3] else _UNKNOWN
        if match and match[3]:
            if type(value) is not int or len(match[4]) > 9:
                return _UNKNOWN
            result = value + int(match[4]) * (1 if match[3] == "+" else -1)
            return result if -(2 ** 31) <= result < 2 ** 31 else _UNKNOWN
        return value

    def _supersede(self, target, key, certain):
        previous = self.last_change.pop(target, None)
        if previous:
            previous.update(effective=False if certain else None, changed_by=key)
        old = self.direct.pop(target, None)
        if old:
            self.superseded[old] = ((False, key, "later_assignment") if certain
                                    else (None, key, "later_assignment_unresolved"))

    def _invalidate(self, key, scopes):
        for scope in scopes:
            self.barriers[scope] = (_UNKNOWN, key)
        for target in list(self.direct):
            if target[0] in scopes:
                self.superseded[self.direct.pop(target)] = (None, key, "later_effect_unresolved")
        for target in self.values:
            if target[0] in scopes:
                self._supersede(target, key, False)
                self.values[target] = (_UNKNOWN, key)

    def apply(self, node, targets, state, index, parents, visible):
        kind, key = node["elementKey"], str(node.get("key", ""))
        if state[0] is False:
            return
        if kind == "CustomCode" or any(not t for t, _ in targets):
            self._invalidate(key, ("local", "global", "component", "inputParams", "outputParams"))
        elif kind in _CALLS:
            self._invalidate(key, ("global", "component"))
        for target, raw in targets:
            if not target or any(target[0] == "local" and target[1] in names for names, _ in self.loops):
                continue
            self.sources = {}
            prior = self._lookup(target)
            value = _UNKNOWN
            reason = "path_unresolved"
            if state[0] is True:
                # Existing scenarios may supply an explicit receiver observation. Never reuse
                # an entry value that was read or assigned before this call.
                if (kind in _CALLS and not prior and target not in self.reads and _label(target) in self.inputs):
                    value, reason = self.inputs[_label(target)], "provided_call_observation"
                else:
                    value = self._rhs(raw)
                    reason = "dynamic_value" if value is _UNKNOWN else "direct_assignment"
            siblings = self.by_base.setdefault(target[:2], set())
            for other in siblings:
                if other != target and _same_base(other, target):
                    self._supersede(other, key, False)
                    self.values[other] = (_UNKNOWN, key)
            siblings.add(target)
            self._supersede(target, key, state[0] is True)
            if kind == "SetVariableValue" and state[0] is True:
                self.direct[target] = key
            self.values[target] = value, key
            if visible:
                record = {"group_key": self.group_key, "node_key": key, "canvas_line": index + 1,
                          "target": _label(target), "reason": reason, "path": list(parents),
                          "known": value is not _UNKNOWN}
                if value is not _UNKNOWN:
                    record["value"] = value
                if prior:
                    record["previous_node_key"] = prior[1]
                elif _label(target) in self.inputs:
                    record["initial_input"] = _label(target)
                if self.sources:
                    record["sources"] = self.sources
                record["effective"] = True if state[0] is True else None
                self.last_change[target] = record
                self.changes.append(record)

    def last_writes(self):
        return {**self.superseded, **{key: (True, key, "last_direct_assignment") for key in self.direct.values()}}

