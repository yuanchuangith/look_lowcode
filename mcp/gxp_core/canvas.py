from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Callable, Sequence
from typing import Any
from .canvas_references import (called_identity, expression_references, expression_variable_accesses,
                                node_references, select_groups, variable_access)
from .source_lex import LexedSource
from gxp_project_context.action_steps import EXCLUDED


def _compact(value: Any) -> str:
    """Only canvas display markup is HTML. A comparison or a generic type isn't."""
    text = re.sub(r"</?(?:span|a|strong|b|i|em|br|div|p)(?:\s[^<>]*)?/?>", "", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _parameter(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    for key in ("code", "label", "value"):
        candidate = value.get(key)
        if candidate not in (None, ""):
            return _compact(candidate) if key == "label" else str(candidate)
    return ""


def _model_name(input_params: dict[str, Any]) -> str:
    model = input_params.get("modelName", {})
    if isinstance(model, dict):
        return str(model.get("modelName", "") or model.get("value", ""))
    return str(model or "")


def _operand(value: Any, *, source_path: str, fallback: str = "") -> dict[str, Any]:
    """Preserve an expression operand without executing it."""
    if isinstance(value, dict):
        return {
            "kind": str(value.get("paramTypes", "") or "expression"),
            "code": str(value.get("code", "") or ""),
            "label": _compact(value.get("label")),
            "value": value.get("value"),
            "data_type": str(value.get("dataType", "") or value.get("type", "")),
            "object_attribute": str(value.get("objectAttribute", "") or ""),
            "source_path": source_path,
        }
    return {
        "kind": "field" if fallback else "literal",
        "code": fallback or ("" if value is None else str(value)),
        "label": fallback,
        "value": value if not fallback else fallback,
        "data_type": "",
        "object_attribute": "",
        "source_path": source_path,
    }


def condition_ast(
    condition: Any, *, source_path: str = "condition", runtime: str = "unknown",
) -> dict[str, Any] | None:
    """Convert both canvas and database condition shapes to one recursive AST."""
    if not isinstance(condition, dict):
        return None
    nested_where = condition.get("whereConditions")
    if isinstance(nested_where, dict) and not isinstance(condition.get("Filters"), list):
        return condition_ast(nested_where, source_path=f"{source_path}.whereConditions", runtime="sql")
    filters = condition.get("Filters")
    if isinstance(filters, list) and filters:
        children = [
            child for index, item in enumerate(filters)
            if (child := condition_ast(item, source_path=f"{source_path}.Filters[{index}]", runtime=runtime))
        ]
        if children and all(child["runtime"] == "sql" for child in children):
            runtime = "sql"
        # ConditionConfig compiles only the exact "And" token to &&. SQL filters
        # have a separate schema and keep their own default conjunction.
        logic = (str(condition.get("Logic") or "AND").upper() if runtime == "sql"
                 else "AND" if condition.get("Logic") == "And" else "OR")
        return {"type": "condition_group", "logic": logic, "children": children,
                "source_path": source_path, "runtime": runtime}
    field = str(condition.get("Field") or "")
    if field:
        runtime = "sql"
    if not field and condition.get("target") is None:
        return None
    right_key = next((key for key in ("value", "ParamInput", "source", "valueTarget")
                      if condition.get(key) is not None), "value")
    left = _operand(condition.get("target", field),
                    source_path=f"{source_path}.{'Field' if field else 'target'}", fallback=field)
    right = _operand(condition.get(right_key), source_path=f"{source_path}.{right_key}")
    return {
        "type": "predicate",
        "runtime": runtime,
        "left": left,
        "operator": str(condition.get("equalTo") or condition.get("Operator") or ""),
        "right": right,
        "data_type": str(condition.get("type") or left["data_type"] or right["data_type"]),
        "source_path": source_path,
    }


def _operand_text(operand: dict[str, Any] | None) -> str:
    operand = operand or {}
    value = operand.get("code") or operand.get("label") or operand.get("value")
    return "" if value is None else str(value)


def condition_ast_summary(ast: dict[str, Any] | None) -> str:
    if not ast:
        return ""
    if ast.get("type") == "predicate":
        return " ".join(
            part
            for part in (
                _operand_text(ast.get("left")),
                str(ast.get("operator", "")),
                _operand_text(ast.get("right")),
            )
            if part
        )
    parts = [condition_ast_summary(child) for child in ast.get("children", []) or []]
    parts = [part for part in parts if part]
    if not parts:
        return ""
    joined = f" {str(ast.get('logic', 'AND')).upper()} ".join(parts)
    return f"({joined})" if len(parts) > 1 else joined


def condition_summary(condition: Any) -> str:
    return condition_ast_summary(condition_ast(condition))


def _literal(text: Any) -> tuple[bool, Any]:
    if text is None:
        return True, None
    if isinstance(text, (bool, int, float)):
        return True, text
    value = str(text).strip()
    if not value:
        return False, None
    if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0] and (
        value[0] not in value[1:-1] and "\\" not in value
    ):
        return True, value[1:-1]
    if value.lower() == "null":
        return True, None
    if value.lower() in {"true", "false"}:
        return True, value.lower() == "true"
    if re.fullmatch(r"-?\d+(?:\.\d+)?", value):
        return True, float(value) if "." in value else int(value)
    return False, None


def _resolve_operand(operand: dict[str, Any], inputs: dict[str, Any]) -> tuple[bool, Any, str]:
    kind = str(operand.get("kind", "")).lower()
    if kind in {"custom", "literal", "dictionaryvariable"}:
        code = operand.get("code") or operand.get("value")
        if code is not None:
            resolved, value = _literal(code)
            if resolved:
                return True, value, "literal"
    candidates = []
    for key in ("code", "value", "label"):
        candidate = operand.get(key)
        if candidate not in (None, ""):
            candidates.append(str(candidate))
    for candidate in candidates:
        if candidate in inputs:
            return True, inputs[candidate], candidate
        simple = candidate.strip()
        while simple.startswith("(") and simple.endswith(")"):
            simple = simple[1:-1].strip()
        if simple in inputs:
            return True, inputs[simple], simple
        tail = re.fullmatch(r"[\w$]+(?:\[['\"]([^'\"]+)['\"]\]|\.([A-Za-z_]\w*))", simple)
        if tail:
            name = tail.group(1) or tail.group(2)
            if name in inputs:
                return True, inputs[name], name
    return False, None, ""


def _empty(value: Any, runtime: str, data_type: str) -> bool | None:
    """Native Web isEmpty, BizflowsCsharpService.IsEmpty and SQL IS NULL."""
    if runtime == "sql" or value is None:
        return value is None
    if data_type.lower() in {"date", "datetime", "guid"}:
        # The JSON value does not tell us whether conversion has already run.
        return None
    if isinstance(value, str):
        web, server = value == "", value.strip() == ""
    elif isinstance(value, (list, dict)):
        web = server = not value
    elif isinstance(value, (bool, int, float)):
        web = isinstance(value, float) and math.isnan(value)
        server = value == 0
    else:
        return None
    if runtime == "js":
        return web
    if runtime == "csharp":
        return server
    return web if web == server else None


def _equal(left: Any, right: Any, runtime: str) -> bool | None:
    """Compare scalar inputs only where the native conversions are known."""
    if left is None or right is None:
        return None if runtime == "sql" else left is right
    if isinstance(left, (dict, list)) or isinstance(right, (dict, list)):
        return None
    if type(left) == type(right) or (type(left) in {int, float} and type(right) in {int, float}):
        return left == right
    if runtime == "js":
        # For ==, booleans and decimal strings are converted to numbers.
        value, other = (left, right) if isinstance(left, str) else (right, left)
        if isinstance(value, str):
            value = value.strip() or "0"
            if not re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", value):
                return None
        try:
            return float(value) == float(other)
        except OverflowError:
            return None
    if runtime == "csharp":
        if isinstance(left, bool) or isinstance(right, bool):
            value, other = (left, right) if isinstance(left, bool) else (right, left)
            if isinstance(other, str):
                other = other.strip().lower()
                return value == (other == "true") if other in {"true", "false"} else None
            return value == (other != 0)
        if isinstance(left, int) or isinstance(right, int):
            return str(left) == str(right)
    return None


def evaluate_condition_ast(
    ast: dict[str, Any] | None, inputs: dict[str, Any]
) -> dict[str, Any]:
    """Evaluate supported, side-effect-free predicates with three-state logic."""
    if not ast:
        return {"result": "unknown", "unresolved_inputs": []}
    if ast.get("type") == "condition_group":
        evaluations = [evaluate_condition_ast(child, inputs) for child in ast.get("children", [])]
        values = [item["result"] for item in evaluations]
        logic = str(ast.get("logic", "AND")).upper()
        if not values:
            result = "unknown"
        elif logic == "OR":
            result = "true" if "true" in values else "false" if all(v == "false" for v in values) else "unknown"
        else:
            result = "false" if "false" in values else "true" if all(v == "true" for v in values) else "unknown"
        return {
            "result": result,
            "runtime": ast.get("runtime", "unknown"),
            "logic": logic,
            "children": evaluations,
            "unresolved_inputs": list(
                dict.fromkeys(
                    unresolved
                    for item in evaluations
                    for unresolved in item.get("unresolved_inputs", [])
                )
            ),
        }
    left_ok, left, left_source = _resolve_operand(ast.get("left") or {}, inputs)
    right_ok, right, right_source = _resolve_operand(ast.get("right") or {}, inputs)
    operator = str(ast.get("operator", ""))
    runtime = ast.get("runtime", "unknown")
    aliases = {"=": "equal", "==": "equal", "!=": "notequal", "<>": "notequal",
               ">": "greaterthan", ">=": "greaterthanorequal", "<": "lessthan", "<=": "lessthanorequal"}
    op = aliases.get(operator.strip(), re.sub(r"[^a-z]", "", operator.lower()))
    unary_null = op in {"equalnull", "isnull", "notequalnull", "isnotnull"}
    bare = not operator and runtime != "sql"
    matched: bool | None = None
    if left_ok and (right_ok or unary_null or bare):
        try:
            if bare:
                if isinstance(left, bool):
                    matched = left
                elif runtime == "js":
                    matched = isinstance(left, (dict, list)) or bool(left)
            elif op in {"equal", "equalto", "notequal", "notequalto"}:
                matched = _equal(left, right, runtime)
                if matched is not None and op.startswith("not"):
                    matched = not matched
            elif op == "greaterthan":
                matched = left > right
            elif op == "greaterthanorequal":
                matched = left >= right
            elif op == "lessthan":
                matched = left < right
            elif op == "lessthanorequal":
                matched = left <= right
            elif op == "contains":
                matched = right in left
            elif op == "notcontains":
                matched = right not in left
            elif unary_null:
                matched = _empty(left, runtime, ast.get("data_type", ""))
                if matched is not None and op in {"notequalnull", "isnotnull"}:
                    matched = not matched
        except (TypeError, ValueError):
            matched = None
    unresolved = []
    if not left_ok:
        unresolved.append(_operand_text(ast.get("left")) or "left_operand")
    if not right_ok and not (unary_null or bare):
        unresolved.append(_operand_text(ast.get("right")) or "right_operand")
    return {
        "result": "true" if matched is True else "false" if matched is False else "unknown",
        "operator": operator,
        "runtime": runtime,
        "left_resolved": left_ok,
        "right_resolved": right_ok or unary_null or bare,
        "left_value": left if left_ok else None,
        "right_value": right if right_ok else None,
        "left_source": left_source,
        "right_source": right_source,
        "unresolved_inputs": unresolved,
    }


def _where_filters(input_params: dict[str, Any]) -> list[dict[str, Any]]:
    select_config = input_params.get("selectDataConfig", {}) or {}
    where = (
        select_config.get("whereConditions")
        or input_params.get("whereConditions")
        or {}
    )
    result: list[dict[str, Any]] = []

    def visit(condition: Any, logic_path: list[str]) -> None:
        if not isinstance(condition, dict):
            return
        logic = str(condition.get("Logic", "") or "AND").upper()
        filters = condition.get("Filters", []) or []
        for item in filters if isinstance(filters, list) else []:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("Filters"), list):
                visit(item, [*logic_path, logic])
                continue
            field = str(item.get("Field", ""))
            if not field:
                continue
            result.append(
                {
                    "field": field,
                    "operator": str(item.get("Operator", "")),
                    "expression": _parameter(item.get("ParamInput"))
                    or str(item.get("value", "")),
                    "data_type": str(item.get("type", "")),
                    "logic_path": [*logic_path, logic],
                    "source_path": "paramsValue.inputParams.*whereConditions.Filters",
                }
            )

    visit(where, [])
    return result


def _contains_identifier(value: Any, identifier: str) -> bool:
    if not identifier:
        return False
    return any(reference["symbol"].casefold() == identifier.casefold() for reference in expression_references(str(value or ""), "read", "expression"))


def _has_custom_code(node: dict[str, Any]) -> bool:
    inputs = ((node.get("paramsValue") or {}).get("inputParams") or {})
    for key in ("code", "content", "script"):
        value = inputs.get(key)
        text = _parameter(value) if isinstance(value, dict) else str(value or "")
        if LexedSource(text, language="csharp").tokens:
            return True
    return False


def _filter_input_variables(where: Any) -> list[dict[str, Any]]:
    variables = []
    if not isinstance(where, dict):
        return variables
    for item in where.get("Filters", []) or []:
        if not isinstance(item, dict):
            continue
        if isinstance(item.get("Filters"), list):
            variables.extend(_filter_input_variables(item))
            continue
        operand = item.get("ParamInput")
        if not isinstance(operand, dict) or str(operand.get("paramTypes", "")).lower() in {"literal", "constant", "string", "number", "boolean", "dictionaryvariable"}:
            continue
        for access in expression_variable_accesses(_parameter(operand)):
            if access not in variables:
                variables.append(access)
    return variables


def _input_assignment_summary(candidate):
    result = {key: candidate[key] for key in ("candidate_id", "action_group", "group_key", "canvas_line", "node_key",
              "assignment_target", "assignment_attribute", "assignment_value", "write_kind")
              if key in candidate and candidate[key] is not None}
    result["assignment_access"] = {key: candidate["assignment_access"][key]
                                   for key in ("scope", "name", "path", "path_complete")}
    result["structure_status"] = (candidate.get("control_flow") or {}).get("structure_status")
    result["parent_count"] = len(candidate.get("parent_conditions", []))
    result["call_sites"] = [{**{key: site[key] for key in ("action_group", "group_key", "canvas_line", "node_key") if key in site},
                             "parent_count": len(site.get("parent_conditions", []))}
                            for site in candidate.get("call_sites", [])]
    return result


def _exit_evidence(value: Any, runtime: str) -> dict[str, Any]:
    """Describe the native ExitAction parameter, not a deployed SDK result."""
    evidence = {"runtime": runtime, "source_path": "paramsValue.inputParams.returnValue",
                "runtime_verified": False, "value_kind": "unknown"}
    if not value:
        evidence["value_kind"] = "no_value"
        return evidence
    if not isinstance(value, dict) or not isinstance(value.get("code"), str):
        return evidence
    code = value["code"]
    evidence["expression"] = code
    if value.get("paramTypes") != "custom":
        evidence["value_kind"] = "expression"
    elif runtime == "csharp":
        evidence["value_kind"] = "string"
    elif runtime == "js":
        token = code.strip().lower()
        if token in {"true", "false"}:
            evidence.update(value_kind="boolean", boolean_value=token == "true")
        elif not token:
            evidence["value_kind"] = "no_value"
        elif re.fullmatch(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?|0x[\da-f]+|0b[01]+|0o[0-7]+", token):
            evidence["value_kind"] = "number"
        elif code.strip() not in {"Infinity", "+Infinity", "-Infinity"}:
            # JS ExitAction quotes non-numeric custom text, including params.ok.
            evidence["value_kind"] = "string"
    return evidence


def _condition_facts(inputs, runtime):
    ast = condition_ast(inputs.get("condition"), source_path="paramsValue.inputParams.condition", runtime=runtime)
    summary = condition_ast_summary(ast)
    return {"condition": summary, "condition_ast": ast} if summary else {}


def node_facts(node: dict[str, Any], *, runtime: str = "unknown") -> dict[str, Any]:
    params = node.get("paramsValue", {}) or {}
    input_params = params.get("inputParams", {}) or {}
    output_params = params.get("outputParams", {}) or {}
    facts: dict[str, Any] = {}
    component = _component_identity(node)
    if any(component.values()):
        facts["component"] = component
    model = _model_name(input_params)
    if model:
        facts["model_or_table"] = model
    element_key = str(node.get("elementKey", ""))
    if element_key == "ComponentEvent":
        action = input_params.get("action")
        facts["event_binding"] = {
            "event_name": input_params.get("eventName"),
            "target_group_key": action.get("value") if isinstance(action, dict) else None,
            "runtime_verified": False,
        }
    elif element_key == "ExitAction":
        facts["exit"] = _exit_evidence(input_params.get("returnValue"), runtime)
    elif element_key == "SyncLock":
        facts["lock_key"] = _parameter(input_params.get("lockKey"))
    elif element_key == "SetVariable":
        facts["defined_variable"] = _parameter(output_params.get("variableName"))
        facts["defined_variable_type"] = str(
            (output_params.get("variableName") or {}).get("dataType", "")
        )
        facts["variable_value"] = _parameter(input_params.get("variableValue"))
    elif element_key == "SetVariableValue":
        base = _parameter(input_params.get("variableName"))
        attribute = input_params.get("attributeName")
        target = base + "." + attribute if isinstance(attribute, str) and attribute else base
        access = variable_access(base)
        if attribute:
            if access and isinstance(attribute, str) and re.fullmatch(r"[A-Za-z_$][\w$]*", attribute):
                access = {**access, "path": [*access["path"], attribute] if access["path_complete"] else access["path"],
                          "expression": target}
            elif access:
                access = {**access, "path_complete": False, "expression": target,
                          "unresolved_reason": "unresolved_attribute_name"}
        facts["assignment_target"] = target
        facts["assignment_base"] = base
        facts["assignment_attribute"] = attribute
        facts["assignment_access"] = access
        facts["assignment_unresolved"] = (access.get("unresolved_reason") if access else "unresolved_assignment_target")
        facts["assignment_base_type"] = str(
            (input_params.get("variableName") or {}).get("dataType", "")
        )
        facts["assignment_target_type"] = facts["assignment_base_type"] if not attribute else ""
        facts["assignment_value"] = _parameter(input_params.get("attributeValue"))
    elif element_key in {"ForEachArray", "ForEachDynamicArray"}:
        facts["loop_source"] = _parameter(input_params.get("list"))
        facts["loop_item"] = _parameter(output_params.get("item"))
    facts.update(_condition_facts(input_params, runtime))
    filters = _where_filters(input_params)
    if filters:
        facts["filters"] = filters
    mapping_name = "params" if input_params.get("params") is not None else "updateParams"
    mappings = input_params.get(mapping_name) or []
    if isinstance(mappings, list):
        mapped = []
        for mapping in mappings:
            if not isinstance(mapping, dict) or not mapping.get("attribute"):
                continue
            mapped.append(
                {
                    "field": str(mapping.get("attribute")),
                    "expression": _parameter(mapping.get("name")),
                    "data_type": str(
                        (mapping.get("modelAttribute") or {}).get("DataType", "")
                        or mapping.get("dataType", "")
                    ),
                    "map_type": str(
                        (mapping.get("modelAttribute") or {}).get("MapType", "")
                    ),
                    "source_path": f"paramsValue.inputParams.{mapping_name}",
                }
            )
        if mapped:
            facts["field_mappings"] = mapped
    outputs = []
    output_parameters = []
    if isinstance(output_params, dict):
        for output_key, output in output_params.items():
            value = _parameter(output)
            if value:
                outputs.append(value)
                output_parameters.append(
                    {
                        "name": value,
                        "data_type": str((output or {}).get("dataType", "")),
                        "source_path": f"paramsValue.outputParams.{output_key}",
                    }
                )
    if outputs:
        facts["output_variables"] = list(dict.fromkeys(outputs))
        facts["output_parameters"] = output_parameters
    action_name = input_params.get("actionName", {})
    if isinstance(action_name, dict) and any(action_name.get(k) for k in ("code", "id", "name", "label", "value")):
        facts["called_action"] = {
            "code": str(action_name.get("code", "")),
            "id": str(action_name.get("id", "")),
            "name": str(action_name.get("name", "") or action_name.get("label", "")),
            **called_identity(action_name, element_key),
        }
        call_params = []
        for parameter_key, value in input_params.items():
            if isinstance(value, dict) and value.get("paramName"):
                call_params.append(
                    {
                        "name": str(value.get("paramName")),
                        "expression": _parameter(value),
                        "data_type": str(value.get("dataType", "")),
                        "source_path": f"paramsValue.inputParams.{parameter_key}",
                    }
                )
        if call_params:
            facts["call_parameters"] = call_params
    api_routes: list[str] = []
    service_symbols: list[str] = []

    def collect_source_signals(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for nested_key, nested_value in value.items():
                collect_source_signals(nested_value, str(nested_key))
            return
        if isinstance(value, list):
            for nested_value in value:
                collect_source_signals(nested_value, key)
            return
        normalized_key = key.lower().replace("_", "")
        route = normalized_key in {"url", "requesturl", "apiurl", "endpoint", "route", "path"}
        if not route and normalized_key not in {
            "service", "servicename", "controller", "controllername", "classname", "methodname"
        }:
            return
        candidate = _compact(value)
        if not candidate or len(candidate) > 200:
            return
        if route:
            if candidate.startswith("/") or "/api/" in candidate.lower():
                api_routes.append(candidate)
        elif re.search(r"(?:Service|ServiceBase|Controller)(?:\.[A-Za-z_]\w*)?$", candidate):
            service_symbols.append(candidate)

    collect_source_signals(input_params)
    if api_routes:
        facts["api_routes"] = list(dict.fromkeys(api_routes))[:8]
    if service_symbols:
        facts["service_symbols"] = list(dict.fromkeys(service_symbols))[:8]
    facts["references"] = node_references(node)
    return {key: value for key, value in facts.items() if value not in (None, "", [], {})}


def _node_ref(index: int, node: dict[str, Any]) -> dict[str, Any]:
    return {
        "canvas_line": index + 1,
        "internal_index": index,
        "node_key": str(node.get("key", "")),
        "node_name": str(node.get("title", "")),
        "node_type": str(node.get("elementKey", "")),
    }


def _component_identity(node: dict[str, Any]) -> dict[str, str]:
    params = node.get("paramsValue", {}) or {}
    input_params = params.get("inputParams", {}) or {}
    name = input_params.get("name", {}) or {}
    if not isinstance(name, dict):
        name = {"value": name}
    return {
        "component_key": _compact(name.get("value") or name.get("code")),
        "label": _compact(name.get("label")),
        "component_type": _compact(
            name.get("componentType") or input_params.get("componentType")
            or (name.get("dataType") if name.get("paramTypes") == "componentsVariable" else "")
        ),
        "model_key": _compact(name.get("modelkey") or name.get("modelKey")),
    }


def _execution_stage(group_title: str) -> tuple[int, str]:
    title = (group_title or "").lower()
    if any(term in title for term in ("变更", "变化", "change", "onchange")):
        return 40, "field_change"
    if any(term in title for term in ("选择事件", "点击事件", "component event")):
        return 50, "component_event"
    if any(term in title for term in ("事件绑定", "event binding")):
        return 30, "event_binding"
    if any(term in title for term in ("默认值", "default")):
        return 20, "default_value"
    if any(term in title for term in ("主动作", "初始化", "initial")):
        return 10, "initialization"
    return 90, "other"


class ControlFlowAnalyzer:
    """Replay ActionDesign block markers into an auditable control-flow model."""

    IF_BRANCHES = {"ElseIf", "ElseIfCondition", "Else"}
    LOOP_OPENERS = {
        "WhileLoop",
        "ForLoop",
        "ForEachArray",
        "ForEachDynamicArray",
        "ForEachObject",
    }
    TRY_BRANCHES = {"Catch", "Finally"}
    END_FAMILY = {"IfEnd": "if", "LoopEnd": "loop", "EndTry": "try", "SyncLockEnd": "lock"}
    READ_NODES = {
        "SelectData",
        "SelectModelData",
        "SelectOrgData",
        "SelectProcessFinalApprover",
        "QueryData",
    }
    WRITE_NODES = {
        "AddNewData",
        "AddNewDataByDict",
        "UpdateData",
        "UpdateDataByDict",
        "DeleteData",
    }

    @classmethod
    def _opener_family(cls, element: str) -> str | None:
        if element in cls.LOOP_OPENERS or element.startswith("ForEach"):
            return "loop"
        if element == "Try":
            return "try"
        if element == "SyncLock":
            return "lock"
        if element in cls.IF_BRANCHES or element in cls.END_FAMILY:
            return None
        if element in {
            "IfCondition",
            "NullCondition",
            "FlowIsComplate",
            "FlowTaskIsComplate",
            "CurrentTaskIsComplate",
        } or (element.startswith("Flow") and element.endswith(("Condition", "Complate"))):
            return "if"
        return None

    @staticmethod
    def _has_marker(node: dict[str, Any], marker: str) -> bool:
        for container in (node, node.get("config"), node.get("props"), node.get("meta")):
            if isinstance(container, dict) and container.get(marker) is True:
                return True
        return False

    @staticmethod
    def _warning(
        code: str,
        message: str,
        index: int | None = None,
        node: dict[str, Any] | None = None,
        *,
        severity: str = "error",
    ) -> dict[str, Any]:
        result: dict[str, Any] = {"code": code, "severity": severity, "message": message}
        if index is not None:
            result["canvas_line"] = index + 1
            result["internal_index"] = index
        if node is not None:
            result["node_key"] = str(node.get("key", ""))
            result["node_type"] = str(node.get("elementKey", ""))
        return result

    @staticmethod
    def _role(element: str, family: str | None = None) -> str:
        return {
            "ElseIf": "else_if",
            "ElseIfCondition": "else_if",
            "Else": "else",
            "IfEnd": "if_end",
            "LoopEnd": "loop_end",
            "Try": "try",
            "Catch": "catch",
            "Finally": "finally",
            "EndTry": "end_try",
            "SyncLockEnd": "lock_end",
        }.get(element, f"{family}_root" if family else "statement")

    def analyze_group(self, group: dict[str, Any], group_index: int = 0) -> dict[str, Any]:
        nodes = list(group.get("data", []) or [])
        group_key = str(group.get("key", ""))
        group_title = str(group.get("title", ""))
        runtime = group.get("actionType") or "unknown"
        warnings: list[dict[str, Any]] = []
        metadata: list[dict[str, Any]] = []
        blocks: list[dict[str, Any]] = []
        stack: list[dict[str, Any]] = []
        key_counts: dict[str, int] = {}
        by_root: dict[str, list[dict]] = {}
        repeated: dict[str, list[dict]] = {}
        block_by_id: dict[str, dict[str, Any]] = {}

        for node in nodes:
            key = str(node.get("key", ""))
            if key:
                key_counts[key] = key_counts.get(key, 0) + 1
        for key, count in key_counts.items():
            if count > 1:
                warnings.append(
                    self._warning(
                        "duplicate_node_key",
                        f"Node key {key!r} occurs {count} times in the group.",
                    )
                )

        for index, node in enumerate(nodes):
            element = str(node.get("elementKey", ""))
            key = str(node.get("key", ""))
            expected_depth = [str(frame["active"]["node_key"]) for frame in stack]
            if "depth" in node:
                stored_depth = [str(item) for item in (node.get("depth") or [])]
                if stored_depth != expected_depth:
                    warnings.append(
                        self._warning(
                            "depth_drift",
                            f"Stored depth {stored_depth!r} differs from replayed depth {expected_depth!r}.",
                            index,
                            node,
                        )
                    )

            opener_family = self._opener_family(element)
            current_frame = stack[-1] if stack else None
            meta: dict[str, Any] = {
                "structure_status": "valid",
                "role": self._role(element, opener_family),
                "nesting_level": len(stack),
                "root_block": current_frame["root"] if current_frame else None,
                "active_branch": current_frame["active"] if current_frame else None,
                "matched_branch": None,
                "matched_end": None,
                "enclosing_path": list(expected_depth),
            }

            if element == "ExitAction":
                lock = next((frame for frame in reversed(stack) if frame["family"] == "lock"), None)
                meta["exit_scope"] = "lock" if lock else "action"
                if lock:
                    meta["lock_block_key"] = lock["root"]["node_key"]
            if opener_family:
                facts = _condition_facts((node.get("paramsValue") or {}).get("inputParams") or {}, runtime)
                root = _node_ref(index, node)
                block_id = f"block:{group_key or group_index}:{key or index}"
                block = {
                    "block_id": block_id,
                    "family": opener_family,
                    "root": root,
                    "branches": [
                        {
                            **root,
                            "role": self._role(element, opener_family),
                            "condition": (facts.get("condition") or ""),
                            "condition_ast": facts.get("condition_ast"),
                            "body_start": index + 1,
                            "body_end": None,
                        }
                    ],
                    "end": None,
                    "span": {"start": index, "end": None},
                    "nesting_level": len(stack),
                    "parent_block": stack[-1]["block"]["block_id"] if stack else None,
                    "children": [],
                }
                if stack:
                    stack[-1]["block"]["children"].append(block_id)
                blocks.append(block)
                block_by_id[block_id] = block
                meta.update({"root_block": root, "active_branch": root})
                stack.append({"family": opener_family, "root": root, "active": root, "block": block})
            elif element in self.IF_BRANCHES or element in self.TRY_BRANCHES:
                expected_family = "if" if element in self.IF_BRANCHES else "try"
                if not stack or stack[-1]["family"] != expected_family:
                    warnings.append(
                        self._warning(
                            "orphan_branch",
                            f"{element} has no open {expected_family} block to attach to.",
                            index,
                            node,
                        )
                    )
                    meta["role"] = self._role(element)
                else:
                    frame = stack[-1]
                    if element == "Else" and any(
                        branch.get("role") == "else" for branch in frame["block"]["branches"]
                    ):
                        warnings.append(
                            self._warning(
                                "duplicate_else",
                                "An IF chain contains more than one Else branch.",
                                index,
                                node,
                            )
                        )
                    if frame["block"]["branches"]:
                        frame["block"]["branches"][-1]["body_end"] = index - 1
                    branch = _node_ref(index, node)
                    facts = _condition_facts((node.get("paramsValue") or {}).get("inputParams") or {}, runtime)
                    frame["block"]["branches"].append(
                        {
                            **branch,
                            "role": self._role(element),
                            "condition": facts.get("condition", ""),
                            "condition_ast": facts.get("condition_ast"),
                            "body_start": index + 1,
                            "body_end": None,
                        }
                    )
                    meta.update(
                        {
                            "role": self._role(element),
                            "nesting_level": max(0, len(stack) - 1),
                            "root_block": frame["root"],
                            "active_branch": branch,
                            "matched_branch": frame["active"],
                            "enclosing_path": expected_depth[:-1],
                        }
                    )
                    frame["active"] = branch
            elif element in self.END_FAMILY:
                expected_family = self.END_FAMILY[element]
                if not stack:
                    warnings.append(
                        self._warning(
                            "orphan_end",
                            f"{element} has no open block to close.",
                            index,
                            node,
                        )
                    )
                elif stack[-1]["family"] != expected_family:
                    warnings.append(
                        self._warning(
                            "mismatched_end",
                            f"{element} cannot close the open {stack[-1]['family']} block.",
                            index,
                            node,
                        )
                    )
                else:
                    frame = stack.pop()
                    end_ref = _node_ref(index, node)
                    block = frame["block"]
                    block["end"] = end_ref
                    block["span"]["end"] = index
                    block["branches"][-1]["body_end"] = index - 1
                    meta.update(
                        {
                            "role": self._role(element),
                            "nesting_level": len(stack),
                            "root_block": frame["root"],
                            "active_branch": frame["active"],
                            "matched_branch": frame["active"],
                            "matched_end": end_ref,
                            "enclosing_path": expected_depth,
                        }
                    )
                    # Only direct members close here. Preserve candidate pairings
                    # even in a malformed group with missing or repeated keys.
                    for prior in by_root.get(frame["root"]["node_key"], ()):
                        prior["matched_end"] = end_ref
                    for branch in block["branches"]:
                        for prior in repeated.get(branch["node_key"], ()):
                            prior["matched_end"] = end_ref
            elif (self._has_marker(node, "levelMarker") or self._has_marker(node, "endMarker")):
                warnings.append(
                    self._warning(
                        "unknown_plugin_block",
                        f"Unknown block marker element {element!r}; pairing is only a candidate.",
                        index,
                        node,
                        severity="warning",
                    )
                )
            by_root.setdefault((meta["root_block"] or {}).get("node_key", ""), []).append(meta)
            if not key or key_counts[key] > 1:
                repeated.setdefault(key, []).append(meta)
            metadata.append(meta)

        for frame in stack:
            block = frame["block"]
            block["branches"][-1]["body_end"] = len(nodes) - 1
            warnings.append(
                self._warning(
                    "missing_end",
                    f"Open {frame['family']} block is missing its closing marker.",
                    int(block["root"]["internal_index"]),
                    nodes[int(block["root"]["internal_index"])],
                )
            )

        status = (
            "invalid"
            if any(item.get("severity") == "error" for item in warnings)
            else "partial"
            if warnings
            else "valid"
        )
        for item in metadata:
            item["structure_status"] = status
            item["pairing_definitive"] = status == "valid"
            item["pairing_kind"] = "definitive" if status == "valid" else "candidate"
        for block in blocks:
            block["structure_status"] = status
            block["pairing_definitive"] = status == "valid"
            block["pairing_kind"] = "definitive" if status == "valid" else "candidate"
        return {
            "group_key": group_key,
            "group_title": group_title,
            "action_type": runtime,
            "group_index": group_index,
            "structure_status": status,
            "node_count": len(nodes),
            "nodes": nodes,
            "node_control_flow": metadata,
            "blocks": blocks,
            "warnings": warnings,
        }

    def analyze(self, data: dict[str, Any] | str) -> dict[str, Any]:
        if isinstance(data, str):
            data = json.loads(data)
        groups = [
            self.analyze_group(group, index)
            for index, group in enumerate(data.get("actionData", []) or [])
        ]
        statuses = [group["structure_status"] for group in groups]
        status = "invalid" if "invalid" in statuses else "partial" if "partial" in statuses else "valid"
        return {
            "schema_version": "1.0",
            "structure_status": status,
            "groups": groups,
            "warnings": [warning for group in groups for warning in group["warnings"]],
        }

    @staticmethod
    def _safe_id(value: str) -> str:
        return "n_" + hashlib.sha1(value.encode("utf-8")).hexdigest()[:14]

    @staticmethod
    def _label(value: Any, limit: int = 80) -> str:
        text = _compact(value).replace("\\", "\\\\").replace('"', "'")
        text = text.replace("[", "(").replace("]", ")").replace("\n", " ")
        return text[:limit] + ("…" if len(text) > limit else "")

    @staticmethod
    def _scenario_items(scenarios: Any) -> list[tuple[str, dict[str, Any]]]:
        if scenarios is None:
            return []
        if isinstance(scenarios, dict):
            items = [(str(name), values) for name, values in scenarios.items()]
        elif isinstance(scenarios, list):
            items = [
                (str(item.get("name", f"scenario_{index + 1}")), item.get("inputs") or {})
                for index, item in enumerate(scenarios)
                if isinstance(item, dict)
            ]
        else:
            raise ValueError("scenarios must be an object or a list of named input objects")
        if len(items) > 20:
            raise ValueError("scenarios accepts at most 20 named inputs")
        if any(not isinstance(values, dict) for _, values in items):
            raise ValueError("each scenario value must be an input object")
        return items

    def _evaluate_scenarios(
        self,
        groups: list[dict[str, Any]],
        scenarios: Any,
        selected: dict[str, set[int]] | None = None,
    ) -> list[dict[str, Any]]:
        result = []
        for name, inputs in self._scenario_items(scenarios):
            block_results = []
            reachable: list[dict[str, Any]] = []
            unresolved: list[str] = []
            for group in groups:
                nodes = group["nodes"]
                active_branch_results: dict[str, str] = {}
                for block in group["blocks"]:
                    selected_indices = (selected or {}).get(group["group_key"])
                    block_end = block["span"].get("end")
                    block_end = int(block_end) if block_end is not None else len(nodes) - 1
                    if selected_indices is not None and (
                        int(block["span"]["start"]) not in selected_indices
                        or block_end not in selected_indices
                    ):
                        continue
                    if block["family"] not in {"if", "loop"}:
                        continue
                    root_index = int(block["root"]["internal_index"])
                    ancestor_path = group["node_control_flow"][root_index].get("enclosing_path", [])
                    ancestor_states = [
                        active_branch_results.get(str(key), "unknown") for key in ancestor_path
                    ]
                    block_activation = (
                        "false"
                        if "false" in ancestor_states
                        else "unknown"
                        if "unknown" in ancestor_states
                        else "true"
                    )
                    prior_no_match = "true"
                    branch_results = []
                    for branch in block["branches"]:
                        ast = branch.get("condition_ast")
                        if branch.get("role") == "else":
                            branch_result = prior_no_match
                            evaluation = {"result": branch_result, "unresolved_inputs": []}
                        else:
                            evaluation = evaluate_condition_ast(ast, inputs)
                            condition_result = evaluation["result"]
                            if prior_no_match == "false" or condition_result == "false":
                                branch_result = "false"
                            elif prior_no_match == "true":
                                branch_result = condition_result
                            else:
                                branch_result = "unknown"
                            if prior_no_match == "true":
                                prior_no_match = (
                                    "false" if condition_result == "true" else "true" if condition_result == "false" else "unknown"
                                )
                            elif prior_no_match == "unknown" and condition_result == "true":
                                prior_no_match = "false"
                        if block_activation == "false":
                            branch_result = "false"
                        elif block_activation == "unknown" and branch_result == "true":
                            branch_result = "unknown"
                        active_branch_results[str(branch.get("node_key", ""))] = branch_result
                        unresolved.extend(evaluation.get("unresolved_inputs", []))
                        branch_results.append(
                            {
                                "branch": {key: branch.get(key) for key in ("node_key", "canvas_line", "role")},
                                "condition": branch.get("condition", ""),
                                "result": branch_result,
                                "evaluation": evaluation,
                            }
                        )
                        if branch_result == "true":
                            start = max(0, int(branch.get("body_start", 0)))
                            end = int(branch.get("body_end", start - 1))
                            branch_key = str(branch.get("node_key", ""))
                            reachable.extend(
                                _node_ref(index, nodes[index])
                                for index in range(start, end + 1)
                                if (group["node_control_flow"][index].get("enclosing_path") or [None])[-1]
                                == branch_key
                            )
                    hits = [item["branch"] for item in branch_results if item["result"] == "true"]
                    block_results.append(
                        {
                            "group_key": group["group_key"],
                            "block_id": block["block_id"],
                            "family": block["family"],
                            "branches": branch_results,
                            "hit_branch": hits[0] if len(hits) == 1 else None,
                            "path_result": "resolved" if len(hits) == 1 else "unknown",
                        }
                    )
            result.append(
                {
                    "name": name,
                    "inputs": inputs,
                    "blocks": block_results,
                    "unresolved_inputs": list(dict.fromkeys(unresolved)),
                    "statically_reachable_nodes": reachable,
                    "execution_claim": "static_three_state_evaluation_only",
                }
            )
        return result

    def _tree_text(self, groups: list[dict[str, Any]], selected: dict[str, set[int]]) -> str:
        lines: list[str] = []
        for group in groups:
            indices = selected.get(group["group_key"], set())
            if not indices:
                continue
            lines.append(f"group {group['group_title'] or group['group_key']} {{")
            conditions = {branch["internal_index"]: branch["condition"]
                          for block in group["blocks"] for branch in block["branches"]}
            for index in sorted(indices):
                node = group["nodes"][index]
                meta = group["node_control_flow"][index]
                role = meta["role"]
                facts = (node_facts(node, runtime=group["action_type"])
                         if node.get("elementKey") in {"SyncLock", "ComponentEvent", "ExitAction"} else {})
                condition = conditions.get(index)
                if condition is None and role == "else_if":  # Orphan branches still carry diagnostic evidence.
                    inputs = (node.get("paramsValue") or {}).get("inputParams") or {}
                    condition = _condition_facts(inputs, group["action_type"]).get("condition")
                indent = "  " * (int(meta["nesting_level"]) + 1)
                suffix = f" // line {index + 1}, {str(node.get('key', ''))}"
                if role in {"if_root", "loop_root"}:
                    keyword = "if" if role == "if_root" else "loop"
                    lines.append(f"{indent}{keyword} ({condition or '?'}) {{{suffix}")
                elif role == "else_if":
                    lines.append(f"{indent}}} else if ({condition or '?'}) {{{suffix}")
                elif role == "else":
                    lines.append(f"{indent}}} else {{{suffix}")
                elif role == "try":
                    lines.append(f"{indent}try {{{suffix}")
                elif role == "lock_root":
                    lines.append(f"{indent}lock ({facts.get('lock_key') or '?'}) {{{suffix}")
                elif role in {"catch", "finally"}:
                    lines.append(f"{indent}}} {role} {{{suffix}")
                elif role in {"if_end", "loop_end", "end_try", "lock_end"}:
                    lines.append(f"{indent}}}{suffix}")
                elif "event_binding" in facts:
                    binding = facts["event_binding"]
                    component = facts.get("component", {}).get("component_key") or "?"
                    lines.append(f"{indent}bind {component}.{binding['event_name']} -> {binding['target_group_key']};{suffix}")
                elif "exit" in facts:
                    result = facts["exit"]
                    value = result.get("expression", "")
                    if result["value_kind"] == "string":
                        value = json.dumps(value, ensure_ascii=False)
                    kind = "return (lock)" if meta["exit_scope"] == "lock" else "return"
                    lines.append(f"{indent}{kind}{' ' + value if value else ''};{suffix}")
                else:
                    title = self._label(node.get("title") or node.get("elementKey"), 60)
                    lines.append(f"{indent}{title};{suffix}")
            lines.append("}")
        return "\n".join(lines)

    def _build_graph(
        self,
        groups: list[dict[str, Any]],
        selected: dict[str, set[int]],
        *,
        include_relations: bool,
        relation_types: list[str] | None,
        max_nodes: int,
        max_edges: int,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        allowed = set(relation_types or [])
        nodes_by_id: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        control_ids: set[str] = set()
        variable_gaps: list[dict[str, Any]] = []

        def add_node(identifier: str, kind: str, label: str, **extra: Any) -> None:
            nodes_by_id.setdefault(identifier, {"id": identifier, "type": kind, "label": self._label(label), **extra})

        def add_edge(source: str, target: str, relation: str, **extra: Any) -> None:
            if allowed and relation not in allowed:
                return
            edge_id = f"{relation}:{source}:{target}:{len(edges)}"
            edges.append({"id": edge_id, "source": source, "target": target, "type": relation, **extra})

        def add_variable(expression: str, group_key: str, canvas_id: str, *, access=None, unresolved=None) -> str | None:
            access = access or variable_access(expression)
            if unresolved or not access or not access["path_complete"] or access["name"] is None:
                variable_gaps.append({"via": canvas_id, "expression": expression,
                    "reason": unresolved or (access or {}).get("unresolved_reason") or "variable_target_unresolved"})
                return None
            if access["scope"] == "global":
                identifier = "variable:global:" + json.dumps(access["name"], ensure_ascii=True)
            else:
                identifier = f"variable:{group_key}:{access['name']}"
            if access["path"]:
                identifier += ":path:" + json.dumps(access["path"], ensure_ascii=True, separators=(",", ":"))
            add_node(identifier, "variable", expression, variable_scope=access["scope"], name=access["name"],
                     property_path=access["path"])
            return identifier

        for group in groups:
            indices = selected.get(group["group_key"], set())
            if not indices:
                continue
            canvas_ids: dict[int, str] = {}
            for index in sorted(indices):
                node = group["nodes"][index]
                canvas_id = f"canvas:{group['group_key']}:{str(node.get('key', '')) or index}"
                canvas_ids[index] = canvas_id
                control_ids.add(canvas_id)
                add_node(
                    canvas_id,
                    "canvas",
                    f"{index + 1}. {node.get('title') or node.get('elementKey')}",
                    group_key=group["group_key"],
                    canvas_line=index + 1,
                    node_key=str(node.get("key", "")),
                    node_type=str(node.get("elementKey", "")),
                )
            ordered = sorted(canvas_ids)
            for left, right in zip(ordered, ordered[1:]):
                if right == left + 1:
                    add_edge(canvas_ids[left], canvas_ids[right], "sequence")
            # Preserve the original selection order (and hence edge IDs), even
            # for sparse sets, without a full-group scan for each block.
            rank = {index: i for i, index in enumerate(indices)}
            for block in group["blocks"]:
                span_start = int(block["span"]["start"])
                span_end = block["span"].get("end")
                span_end = int(span_end) if span_end is not None else len(group["nodes"]) - 1
                if span_start not in indices or span_end not in indices:
                    continue
                block_id = block["block_id"]
                control_ids.add(block_id)
                add_node(block_id, "block", f"{block['family']} block line {span_start + 1}", family=block["family"])
                contained = (i for i in range(span_start, span_end + 1) if i in indices)
                for index in sorted(contained, key=rank.__getitem__):
                    add_edge(block_id, canvas_ids[index], "contains")
                for branch in block["branches"]:
                    index = int(branch["internal_index"])
                    if index in canvas_ids:
                        add_edge(canvas_ids[index], block_id, "branch_of", role=branch["role"])
                if block.get("end"):
                    index = int(block["end"]["internal_index"])
                    if index in canvas_ids:
                        add_edge(canvas_ids[index], block_id, "closes")

            if include_relations:
                for index, canvas_id in canvas_ids.items():
                    node = group["nodes"][index]
                    element = str(node.get("elementKey", ""))
                    facts = node_facts(node, runtime=group["action_type"])
                    binding = facts.get("event_binding")
                    if binding and binding.get("target_group_key"):
                        key = binding["target_group_key"]
                        target = f"action:{key}"
                        add_node(target, "action", key)
                        add_edge(canvas_id, target, "binds_event", event_name=binding["event_name"],
                                 component=facts.get("component"))
                    called = facts.get("called_action") or {}
                    if called:
                        identity = str(called.get("target_group_key") or called.get("target_action_identifier") or f"unresolved:{group['group_key']}:{index}")
                        target = f"action:{identity}"
                        add_node(target, "action", identity)
                        add_edge(canvas_id, target, "calls")
                    model = str(facts.get("model_or_table", ""))
                    if model:
                        target = f"model:{model}"
                        add_node(target, "model", model)
                        if element in self.WRITE_NODES:
                            add_edge(canvas_id, target, "writes")
                        elif element in self.READ_NODES or element.startswith("Select"):
                            add_edge(canvas_id, target, "reads")
                    component = facts.get("component") or {}
                    component_key = str(component.get("component_key") or component.get("model_key") or "")
                    if element == "DataFilter" and component_key:
                        target = f"component:{component_key}"
                        add_node(target, "component", component.get("label") or component_key)
                        add_edge(canvas_id, target, "filters")
                    for mapping in facts.get("field_mappings", []) or []:
                        field = str(mapping.get("field", ""))
                        if not field:
                            continue
                        target = f"field:{model}:{field}" if model else f"field:{field}"
                        add_node(target, "field", f"{model + '.' if model else ''}{field}")
                        add_edge(canvas_id, target, "maps_field")
                    defined = str(facts.get("defined_variable", ""))
                    if defined:
                        target = add_variable(defined, group["group_key"], canvas_id)
                        if target:
                            add_edge(canvas_id, target, "defines")
                    assigned = str(facts.get("assignment_target", ""))
                    if assigned:
                        target = add_variable(assigned, group["group_key"], canvas_id,
                            access=facts.get("assignment_access"), unresolved=facts.get("assignment_unresolved"))
                        if target:
                            add_edge(canvas_id, target, "assigns")

        all_nodes = list(nodes_by_id.values())
        control_nodes = [item for item in all_nodes if item["id"] in control_ids]
        truncated = {"nodes": False, "edges": False, "control_tree_omitted": False}
        if len(control_nodes) > max_nodes:
            return {"nodes": [], "edges": [], "unresolved_variables": variable_gaps}, {
                "nodes": True,
                "edges": bool(edges),
                "control_tree_omitted": True,
                "reason": "control scope exceeds max_nodes; narrow to one group or block",
            }
        kept_nodes = control_nodes + [item for item in all_nodes if item["id"] not in control_ids][: max_nodes - len(control_nodes)]
        kept_ids = {item["id"] for item in kept_nodes}
        candidate_edges = [edge for edge in edges if edge["source"] in kept_ids and edge["target"] in kept_ids]
        control_edges = [edge for edge in candidate_edges if edge["type"] in {"sequence", "contains", "branch_of", "closes"}]
        other_edges = [edge for edge in candidate_edges if edge["type"] not in {"sequence", "contains", "branch_of", "closes"}]
        if len(control_edges) > max_edges:
            return {"nodes": [], "edges": [], "unresolved_variables": variable_gaps}, {
                "nodes": len(all_nodes) > max_nodes,
                "edges": True,
                "control_tree_omitted": True,
                "reason": "control scope exceeds max_edges; narrow to one group or block",
            }
        kept_edges = control_edges + other_edges[: max_edges - len(control_edges)]
        truncated["nodes"] = len(kept_nodes) < len(all_nodes)
        truncated["edges"] = len(kept_edges) < len(candidate_edges) or len(candidate_edges) < len(edges)
        return {"nodes": kept_nodes, "edges": kept_edges, "unresolved_variables": variable_gaps}, truncated

    def _mermaid(self, graph: dict[str, Any], relations: set[str]) -> str:
        lines = ["flowchart TD"]
        matching_edges = [
            edge for edge in graph.get("edges", []) if edge.get("type") in relations
        ]
        included_ids = {
            str(endpoint)
            for edge in matching_edges
            for endpoint in (edge.get("source"), edge.get("target"))
        }
        if relations <= {"sequence", "contains", "branch_of", "closes"}:
            included_ids.update(
                str(node.get("id"))
                for node in graph.get("nodes", [])
                if node.get("type") in {"canvas", "block"}
            )
        for node in graph.get("nodes", []):
            if str(node.get("id")) not in included_ids:
                continue
            node_id = self._safe_id(str(node["id"]))
            lines.append(f'  {node_id}["{self._label(node.get("label", ""))}"]')
        for edge in matching_edges:
            source = self._safe_id(str(edge["source"]))
            target = self._safe_id(str(edge["target"]))
            lines.append(f'  {source} -->|{self._label(edge.get("type", ""), 24)}| {target}')
        return "\n".join(lines)

    def resolve_scope(
        self,
        data: dict[str, Any] | str,
        *,
        group: str | None = None,
        node_key: str | None = None,
        start: int | None = None,
        end: int | None = None,
        scope: str = "auto",
    ) -> dict[str, Any]:
        """Select complete control blocks once for trees and call expansion."""
        if scope not in {"auto", "group", "action"}:
            raise ValueError("scope must be auto, group or action")
        analysis = self.analyze(data)
        identities = [{"key": item["group_key"], "title": item["group_title"]} for item in analysis["groups"]]
        selected_identities, group_resolution = select_groups(identities, group)
        selected_keys = {item["key"] for item in selected_identities}
        groups = [item for item in analysis["groups"] if item["group_key"] in selected_keys]
        summary_only = scope == "auto" and not any((group, node_key, start is not None, end is not None))
        selected: dict[str, set[int]] = {}
        if not summary_only:
            for item in groups:
                count = len(item["nodes"])
                if scope == "action" or (group and node_key is None and start is None and end is None):
                    selected[item["group_key"]] = set(range(count))
                    continue
                targets = {
                    index
                    for index, node in enumerate(item["nodes"])
                    if (not node_key or str(node.get("key", "")) == node_key)
                    and (start is None or index >= start)
                    and (end is None or index <= end)
                }
                chosen: set[int] = set()
                # The stack replay already identified the innermost enclosing
                # block, including the opener, branches and closing marker.
                spans = {block["span"]["start"]: block["span"]["end"] for block in item["blocks"]}
                expanded = set()
                for target in targets:
                    root = item["node_control_flow"][target]["root_block"]
                    if root is None:
                        chosen.add(target)
                        continue
                    first = root["internal_index"]
                    if first not in expanded:
                        expanded.add(first)
                        last = spans[first]
                        chosen.update(range(first, count if last is None else last + 1))
                selected[item["group_key"]] = chosen
        selected_groups = [item for item in groups if selected.get(item["group_key"])]
        scope_warnings: list[dict[str, Any]] = []
        if group and not groups:
            scope_warnings.append(
                {
                    "code": "group_not_found",
                    "severity": "warning",
                    "message": f"No action group matched {group!r}.",
                }
            )
        elif node_key and not selected_groups:
            scope_warnings.append(
                {
                    "code": "node_not_found",
                    "severity": "warning",
                    "message": f"No canvas node matched {node_key!r} in the selected groups.",
                }
            )
        return {
            "analysis": analysis,
            "groups": groups,
            "selected": selected,
            "selected_groups": selected_groups,
            "group_resolution": group_resolution,
            "summary_only": summary_only,
            "scope_warnings": scope_warnings,
        }

    def inspect(
        self,
        data: dict[str, Any] | str,
        *,
        group: str | None = None,
        node_key: str | None = None,
        start: int | None = None,
        end: int | None = None,
        scope: str = "auto",
        include_relations: bool = True,
        relation_types: list[str] | None = None,
        render: str | list[str] | None = None,
        scenarios: Any = None,
        max_nodes: int = 120,
        max_edges: int = 240,
        selection: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        max_nodes = max(1, min(int(max_nodes), 300))
        max_edges = max(1, min(int(max_edges), 600))
        if selection is None:
            selection = self.resolve_scope(data, group=group, node_key=node_key, start=start, end=end, scope=scope)
        analysis, groups = selection["analysis"], selection["groups"]
        selected, selected_groups = selection["selected"], selection["selected_groups"]
        group_resolution = selection["group_resolution"]
        summary_only, scope_warnings = selection["summary_only"], selection["scope_warnings"]
        summaries = [
            {
                key: item[key]
                for key in ("group_key", "group_title", "group_index", "structure_status", "node_count")
            }
            | {"block_count": len(item["blocks"]), "warning_count": len(item["warnings"]),
               "local_steps": sum(node.get("elementKey") not in EXCLUDED for node in item["nodes"])}
            for item in groups
        ]
        graph, truncation = self._build_graph(
            selected_groups,
            selected,
            include_relations=include_relations,
            relation_types=relation_types,
            max_nodes=max_nodes,
            max_edges=max_edges,
        ) if not summary_only else ({"nodes": [], "edges": []}, {"nodes": False, "edges": False, "control_tree_omitted": False})
        selected_statuses = [item["structure_status"] for item in selected_groups or groups]
        status = "invalid" if "invalid" in selected_statuses else "partial" if "partial" in selected_statuses else "valid"
        control_relations = {"sequence", "contains", "branch_of", "closes"}
        dependency_relations = {"calls", "binds_event", "reads", "writes", "filters", "maps_field", "defines", "assigns"}
        requested = {"tree_text", "control_mermaid", "dependency_mermaid"}
        if render:
            requested = {render} if isinstance(render, str) else set(render)
            aliases = {"tree": "tree_text", "control": "control_mermaid", "dependency": "dependency_mermaid"}
            requested = {aliases.get(item, item) for item in requested}
        views = {}
        omitted = truncation.get("control_tree_omitted")
        if "tree_text" in requested:
            views["tree_text"] = "" if omitted else self._tree_text(selected_groups, selected)
        if "control_mermaid" in requested:
            views["control_mermaid"] = "" if omitted else self._mermaid(graph, control_relations)
        if "dependency_mermaid" in requested:
            views["dependency_mermaid"] = self._mermaid(graph, dependency_relations)
        return {
            "schema_version": analysis["schema_version"],
            "graph_schema_version": "2.0",
            "group_resolution": group_resolution,
            "structure_status": status,
            "scope": {
                "mode": "summary" if summary_only else scope,
                "group": group,
                "node_key": node_key,
                "start": start,
                "end": end,
            },
            "group_summaries": summaries,
            "blocks": [
                block
                for item in selected_groups
                for block in item["blocks"]
                if int(block["span"]["start"]) in selected.get(item["group_key"], set())
                and int(
                    block["span"].get("end")
                    if block["span"].get("end") is not None
                    else len(item["nodes"]) - 1
                ) in selected.get(item["group_key"], set())
            ],
            "graph": graph,
            "views": views,
            "scenario_matrix": self._evaluate_scenarios(selected_groups, scenarios, selected),
            "warnings": [warning for item in groups for warning in item["warnings"]] + scope_warnings + ([{
                "code": "scope_required",
                "severity": "info",
                "message": "Specify group/node/range, or scope='action', to generate an action graph.",
            }] if summary_only else []),
            "truncation": truncation | {"max_nodes": max_nodes, "max_edges": max_edges},
        }


class _NodeMatches(Sequence):
    """Request-local, order-preserving view; page reads only materialize requested nodes."""

    def __init__(self, size: int, read: Callable[[int], dict[str, Any]]) -> None:
        self._size = size
        self._read = read
        self._cache: dict[int, dict[str, Any]] = {}

    def __len__(self):
        return self._size

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(self._size))]
        if index < 0:
            index += self._size
        if not 0 <= index < self._size:
            raise IndexError(index)
        if index not in self._cache:
            self._cache[index] = self._read(index)
        return self._cache[index]

    def project(self, transform):
        return _NodeMatches(self._size, lambda i: transform(self[i]))


class CanvasInspector:
    def __init__(self) -> None:
        self.control_flow = ControlFlowAnalyzer()

    def inspect(
        self,
        data: dict[str, Any] | str,
        *,
        group: str | None = None,
        terms: list[str] | None = None,
        node_key: str | None = None,
        start: int | None = None,
        end: int | None = None,
        include_params: bool = False,
    ) -> list[dict[str, Any]]:
        return list(self.match_nodes(
            data, group=group, terms=terms, node_key=node_key, start=start, end=end,
            include_params=include_params,
        ))

    def match_nodes(
        self,
        data: dict[str, Any] | str,
        *,
        group: str | None = None,
        terms: list[str] | None = None,
        node_key: str | None = None,
        start: int | None = None,
        end: int | None = None,
        include_params: bool = False,
    ) -> _NodeMatches:
        if isinstance(data, str):
            data = json.loads(data)
        terms = [term.lower() for term in (terms or []) if term]
        positions = []
        selected_groups, _ = select_groups(data.get("actionData", []) or [], group)
        for group_index, action_group in enumerate(selected_groups):
            nodes = action_group.get("data", []) or []
            control = self.control_flow.analyze_group(action_group, group_index)
            locations = {
                str(node.get("key")): (index, node)
                for index, node in enumerate(nodes)
                if node.get("key")
            }
            for index, node in enumerate(nodes):
                if start is not None and index < start:
                    continue
                if end is not None and index > end:
                    continue
                if node_key and str(node.get("key")) != node_key:
                    continue
                if terms:
                    blob = json.dumps(node, ensure_ascii=False).lower()
                    if not any(term in blob for term in terms):
                        continue
                positions.append((control, locations, index))

        def read(position):
            control, locations, index = positions[position]
            group_title, group_key = control["group_title"], control["group_key"]
            nodes = control["nodes"]
            node = nodes[index]
            parents = []
            for parent_key in node.get("depth", []) or []:
                location = locations.get(str(parent_key))
                parents.append(
                    _node_ref(*location)
                    if location
                    else {"node_key": str(parent_key), "unresolved": True}
                )
            item = {
                "action_group": group_title,
                "group_key": group_key,
                **_node_ref(index, node),
                "description": _compact(node.get("description")),
                "parent_path": parents,
                "previous_node": _node_ref(index - 1, nodes[index - 1]) if index else None,
                "next_node": _node_ref(index + 1, nodes[index + 1])
                if index + 1 < len(nodes)
                else None,
                "facts": node_facts(node, runtime=control["action_type"]),
                "control_flow": control["node_control_flow"][index],
            }
            if include_params:
                item["paramsValue"] = node.get("paramsValue", {})
            called = item["facts"].get("called_action")
            if called and called.get("kind") == "local":
                targets = [candidate for candidate in data.get("actionData", []) if candidate.get("key") == called.get("target_group_key")]
                called["resolution_status"] = "resolved" if len(targets) == 1 else "ambiguous" if targets else "unresolved"
            event = item["facts"].get("event_binding")
            if event:
                key = event.get("target_group_key")
                targets = [candidate for candidate in data.get("actionData", []) if key and candidate.get("key") == key]
                event["resolution_status"] = "resolved" if len(targets) == 1 else "ambiguous" if targets else "unresolved"
                if len(targets) == 1:
                    event["group_title"] = targets[0].get("title")
                    event["action_type"] = targets[0].get("actionType")
            for reference in item["facts"].get("references", []):
                reference["scope"] = group_key
            return item

        return _NodeMatches(len(positions), read)

    def inspect_control_flow(
        self,
        data: dict[str, Any] | str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.control_flow.inspect(data, **kwargs)

    def inspect_component_filters(
        self,
        data: dict[str, Any] | str,
        component: str,
        *,
        include_params: bool = False,
    ) -> dict[str, Any]:
        if isinstance(data, str):
            data = json.loads(data)
        component = (component or "").strip()
        if not component or len(component) > 200:
            raise ValueError("Component identifier must be 1-200 characters")

        all_writers: list[dict[str, Any]] = []
        assignments, unresolved_assignments, dynamic_nodes, external_calls = [], [], [], []
        call_sites: dict[str, list[dict[str, Any]]] = {}
        for group_index, action_group in enumerate(data.get("actionData", []) or []):
            group_title = str(action_group.get("title", ""))
            group_key = str(action_group.get("key", ""))
            stage_order, stage = _execution_stage(group_title)
            nodes = action_group.get("data", []) or []
            control = self.control_flow.analyze_group(action_group, group_index)
            locations = {
                str(node.get("key")): (index, node)
                for index, node in enumerate(nodes)
                if node.get("key")
            }
            for index, node in enumerate(nodes):
                element = str(node.get("elementKey", ""))
                if element not in {"DataFilter", "SetVariableValue", "CallAction", "CallPublicAction", "CustomCode"}:
                    continue
                parents = []
                flow = control["node_control_flow"][index]
                for parent_key in flow.get("enclosing_path", []) or []:
                    location = locations.get(str(parent_key))
                    if not location:
                        parents.append({"node_key": str(parent_key), "unresolved": True})
                        continue
                    parent_index, parent_node = location
                    parent_type = str(parent_node.get("elementKey", ""))
                    parent_facts = node_facts(parent_node, runtime=control["action_type"])
                    parent = _node_ref(parent_index, parent_node)
                    parent["branch"] = {
                        "IfCondition": "if",
                        "NullCondition": "if",
                        "ElseIf": "else_if",
                        "ElseIfCondition": "else_if",
                        "Else": "else",
                    }.get(parent_type, "parent")
                    if parent_facts.get("condition"):
                        parent["condition"] = parent_facts["condition"]
                        parent["condition_ast"] = parent_facts.get("condition_ast")
                    parent["structure_status"] = flow.get("structure_status")
                    parent["pairing_definitive"] = flow.get("pairing_definitive")
                    parents.append(parent)
                location = {
                    "action_group": group_title, "group_key": group_key,
                    **_node_ref(index, node), "parent_conditions": parents,
                }
                if element == "SetVariableValue":
                    facts = node_facts(node)
                    access = facts.get("assignment_access")
                    if access and access["name"] is not None and access["path_complete"]:
                        assignments.append({**location, "assignment_access": access,
                            "assignment_target": facts["assignment_target"],
                            "assignment_attribute": facts.get("assignment_attribute"),
                            "assignment_value": facts.get("assignment_value", ""),
                            "control_flow": flow})
                    else:
                        unresolved_assignments.append({**location,
                            "assignment_target": facts.get("assignment_target"),
                            "assignment_attribute": facts.get("assignment_attribute"),
                            "reason": facts.get("assignment_unresolved") or "unresolved_assignment_target"})
                    continue
                if element in {"CallAction", "CallPublicAction"}:
                    called = node_facts(node).get("called_action") or {}
                    target = called.get("target_group_key")
                    target_count = sum(str(group.get("key", "")) == target for group in data.get("actionData", []) or []) if target else 0
                    if element == "CallAction" and target_count == 1:
                        call_sites.setdefault(target, []).append({**location, "target_group_key": target})
                    else:
                        external_calls.append(location)
                    continue
                if element == "CustomCode":
                    if _has_custom_code(node):
                        dynamic_nodes.append(location)
                    continue
                identity = _component_identity(node)
                input_params = ((node.get("paramsValue") or {}).get("inputParams") or {})
                where = (
                    (input_params.get("selectDataConfig") or {}).get("whereConditions")
                    or input_params.get("whereConditions")
                    or {}
                )
                writer = {
                    "action_group": group_title,
                    "group_key": group_key,
                    "group_index": group_index,
                    "execution_stage": stage,
                    "stage_order": stage_order,
                    **_node_ref(index, node),
                    "component": identity,
                    "filter_facts": {
                        "logic": str(where.get("Logic", "") or "AND").upper()
                        if isinstance(where, dict)
                        else "",
                        "summary": condition_summary(where),
                        "filters": _where_filters(input_params),
                    },
                    "_input_variables": _filter_input_variables(where),
                    "parent_conditions": parents,
                    "control_flow": flow,
                    "previous_node": _node_ref(index - 1, nodes[index - 1])
                    if index
                    else None,
                    "next_node": _node_ref(index + 1, nodes[index + 1])
                    if index + 1 < len(nodes)
                    else None,
                }
                if include_params:
                    writer["paramsValue"] = node.get("paramsValue", {})
                all_writers.append(writer)

        query = component.lower()
        exact_by_key = [
            item
            for item in all_writers
            if query == item["component"]["component_key"].lower()
        ]
        exact_by_model = [
            item
            for item in all_writers
            if query == item["component"]["model_key"].lower()
        ]
        exact_by_label = [
            item
            for item in all_writers
            if query == item["component"]["label"].lower()
        ]
        if exact_by_key:
            matching = exact_by_key
            match_mode = "exact_component_key"
        elif exact_by_model:
            matching = exact_by_model
            match_mode = "exact_model_key"
        elif exact_by_label:
            matching = exact_by_label
            match_mode = "exact_label"
        else:
            matching = [
                item
                for item in all_writers
                if any(
                    query in value.lower()
                    for value in item["component"].values()
                    if value
                )
            ]
            match_mode = "component_contains" if matching else "not_found"

        candidate_map: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in matching:
            identity = item["component"]
            signature = (
                identity["component_key"],
                identity["model_key"],
                identity["label"],
            )
            candidate = candidate_map.setdefault(
                signature, {**identity, "writer_count": 0}
            )
            candidate["writer_count"] += 1
        candidates = list(candidate_map.values())

        identity_field = {
            "exact_component_key": "component_key",
            "exact_model_key": "model_key",
        }.get(match_mode)
        if identity_field:
            identities = {
                item["component"][identity_field].lower() for item in matching
            }
        else:
            identities = {
                (
                    item["component"]["component_key"].lower(),
                    item["component"]["model_key"].lower(),
                )
                for item in matching
            }
        ambiguous = len(identities) > 1
        if ambiguous:
            return {
                "component_query": component,
                "resolution_status": "ambiguous",
                "match_mode": match_mode,
                "component_candidates": candidates,
                "writer_count": 0,
                "writers": [],
                "next_step": "Retry with one exact component key or model key.",
            }

        matching.sort(
            key=lambda item: (
                item["stage_order"],
                item["group_index"],
                item["internal_index"],
            )
        )
        catalog = {}
        for execution_order, item in enumerate(matching, start=1):
            item["execution_order"] = execution_order
            item["may_overwrite_earlier_filter"] = execution_order > 1
            variables = item.pop("_input_variables")
            candidates = []
            for assignment in assignments:
                access = assignment["assignment_access"]
                scope, name = access["scope"], access["name"]
                if scope == "local" and assignment["group_key"] != item["group_key"]:
                    continue
                matching_inputs = [variable for variable in variables
                    if variable["scope"] == scope and variable["name"] == name and variable["path_complete"]
                    and (variable["path"][:len(access["path"])] == access["path"]
                         or access["path"][:len(variable["path"])] == variable["path"])]
                if not matching_inputs:
                    continue
                candidate = dict(assignment)
                candidate["candidate_id"] = assignment["group_key"] + "/" + assignment["node_key"]
                candidate["input_variable"] = {"scope": scope, "name": name}
                if scope == "local":
                    candidate["input_variable"]["group_key"] = item["group_key"]
                candidate["call_sites"] = call_sites.get(assignment["group_key"], [])
                candidate["write_kind"] = "whole_variable" if not access["path"] else "property"
                candidates.append(candidate)
                catalog.setdefault(candidate["candidate_id"], candidate)
            item["input_assignment_candidates"] = candidates
            item["input_assignment_refs"] = [candidate["candidate_id"] for candidate in candidates]
            item["input_assignment_coverage"] = {
                "scope": "selected_action_design",
                "evidence_kind": "static_assignment_candidates_not_execution_order",
                "supported_assignment_node_types": ["SetVariableValue"],
                "runtime_verified": False,
                "unresolved_filter_inputs": [variable for variable in variables if not variable["path_complete"]],
                "unresolved_assignment_targets": unresolved_assignments if variables else [],
                "dynamic_code_unresolved": bool(variables and dynamic_nodes),
                "dynamic_code_nodes": dynamic_nodes if variables else [],
                "external_or_unresolved_call_sites": external_calls if variables else [],
            }
        stages = list(dict.fromkeys(item["execution_stage"] for item in matching))
        return {
            "component_query": component,
            "resolution_status": "unique" if matching else "not_found",
            "match_mode": match_mode,
            "component": matching[0]["component"] if matching else None,
            "component_candidates": candidates,
            "writer_count": len(matching),
            "execution_stages": stages,
            "writers": matching,
            "input_assignment_catalog": [_input_assignment_summary(candidate) for candidate in catalog.values()],
            "overwrite_warning": (
                "A later DataFilter writer can replace an earlier filter when its branch/event executes; "
                "evaluate every writer and parent condition before deciding the final dropdown scope."
                if len(matching) > 1
                else ""
            ),
        }

    @staticmethod
    def csharp_context(csharp: str, line: int, context: int = 3) -> dict[str, Any]:
        lines = (csharp or "").splitlines()
        if line < 1:
            raise ValueError("Generated C# line must be 1 or greater")
        if line > len(lines):
            return {"requested_line": line, "line_count": len(lines), "lines": []}
        radius = max(0, min(int(context), 20))
        start = max(1, line - radius)
        end = min(len(lines), line + radius)
        return {
            "requested_line": line,
            "line_count": len(lines),
            "lines": [CanvasInspector._csharp_line(lines[number - 1], number, line)
                      for number in range(start, end + 1)],
        }

    @staticmethod
    def _csharp_line(text: str, number: int, target: int) -> dict[str, Any]:
        max_length = 500
        item = {
            "line": number,
            "text": text if len(text) <= max_length else text[:max_length] + "...",
            "target": number == target,
        }
        if len(text) > max_length:
            item["text_truncated"] = True
            item["original_length"] = len(text)
        return item

    @staticmethod
    def search_csharp(
        csharp: str,
        terms: list[str],
        context: int = 2,
        max_matches: int = 20,
    ) -> list[dict[str, Any]]:
        return CanvasInspector.search_csharp_with_metadata(
            csharp, terms, context=context, max_matches=max_matches
        )["matches"]

    @staticmethod
    def search_csharp_with_metadata(
        csharp: str,
        terms: list[str],
        context: int = 2,
        max_matches: int = 20,
    ) -> dict[str, Any]:
        normalized: list[tuple[str, str]] = []
        seen: set[str] = set()
        for term in terms:
            original = str(term or "").strip()
            lowered = original.lower()
            if not original or lowered in seen:
                continue
            seen.add(lowered)
            normalized.append((original, lowered))
        lines = (csharp or "").splitlines()
        matches = []
        matched_line_count = 0
        safe_limit = max(1, min(int(max_matches), 20))
        for index, line in enumerate(lines):
            matched_terms = [
                original
                for original, lowered in normalized
                if lowered in line.lower()
            ]
            if not matched_terms:
                continue
            matched_line_count += 1
            if len(matches) < safe_limit:
                item = CanvasInspector.csharp_context(csharp, index + 1, context)
                item["matched_terms"] = matched_terms
                matches.append(item)
        return {
            "matches": matches,
            "matched_line_count": matched_line_count,
            "matches_truncated": matched_line_count > len(matches),
            "max_matches": safe_limit,
        }

    @staticmethod
    def focus_fields(nodes: Sequence[dict[str, Any]], fields: list[str]) -> list[dict[str, Any]]:
        requested = {field.strip().lower() for field in fields if field and field.strip()}
        if not requested:
            return []
        evidence = []
        for node in nodes:
            facts = node.get("facts") or {}
            matches: dict[str, Any] = {}
            references = [reference for reference in facts.get("references", []) if reference["symbol"].casefold() in requested]
            if references:
                matches["references"] = references
            for fact_name in ("field_mappings", "filters", "call_parameters"):
                fact_items = facts.get(fact_name) or []
                selected = []
                for item in fact_items:
                    identity = str(
                        item.get("field", item.get("name", ""))
                    ).strip().lower()
                    if identity in requested:
                        selected.append(item)
                if selected:
                    matches[fact_name] = selected
                expression_matches = [
                    item
                    for item in fact_items
                    if any(
                        _contains_identifier(item.get("expression"), field)
                        for field in requested
                    )
                ]
                if expression_matches:
                    matches[f"{fact_name}_expression_references"] = expression_matches
            for fact_name in (
                "defined_variable",
                "assignment_target",
                "output_variables",
            ):
                value = facts.get(fact_name)
                values = value if isinstance(value, list) else [value]
                if any(str(item).strip().lower() in requested for item in values if item):
                    matches[fact_name] = value
            if matches:
                evidence.append(
                    {
                        "action_group": node.get("action_group"),
                        "group_key": node.get("group_key"),
                        "canvas_line": node.get("canvas_line"),
                        "internal_index": node.get("internal_index"),
                        "node_key": node.get("node_key"),
                        "node_name": node.get("node_name"),
                        "node_type": node.get("node_type"),
                        "matches": matches,
                    }
                )
        return evidence

    @staticmethod
    def node_csharp_terms(
        nodes: list[dict[str, Any]], focus_fields: list[str] | None = None
    ) -> list[str]:
        requested = {
            field.strip().lower()
            for field in (focus_fields or [])
            if field and field.strip()
        }
        terms: list[str] = []
        for node in nodes:
            facts = node.get("facts") or {}
            field_items = [
                *(facts.get("field_mappings") or []),
                *(facts.get("filters") or []),
                *(facts.get("call_parameters") or []),
            ]
            for item in field_items:
                field = str(item.get("field", item.get("name", "")))
                expression = str(item.get("expression", ""))
                matches_focus = not requested or field.lower() in requested or any(
                    _contains_identifier(expression, requested_field)
                    for requested_field in requested
                )
                if not matches_focus:
                    continue
                if field:
                    terms.extend((field, f'Add("{field}"'))
            for requested_field in requested:
                if any(
                    _contains_identifier(item.get("expression"), requested_field)
                    or str(item.get("field", item.get("name", ""))).lower()
                    == requested_field
                    for item in field_items
                ):
                    terms.append(requested_field)
            called = facts.get("called_action") or {}
            if not requested:
                terms.extend(
                    str(called.get(key, ""))
                    for key in ("id", "code")
                    if called.get(key)
                )
            model = str(facts.get("model_or_table", ""))
            if model and not requested:
                terms.append(model)
            for value_name in ("variable_value", "assignment_value"):
                value = str(facts.get(value_name, ""))
                for literal in re.findall(r'"([^"\\]{4,120})"', value):
                    terms.append(literal)
        return list(dict.fromkeys(term for term in terms if term))[:20]

    @staticmethod
    def generated_csharp_node_evidence(
        nodes: list[dict[str, Any]],
        csharp: str,
        *,
        focus_fields: list[str] | None = None,
        context: int = 2,
        max_nodes: int = 20,
    ) -> list[dict[str, Any]]:
        evidence = []
        for node in nodes[: max(1, min(int(max_nodes), 50))]:
            terms = CanvasInspector.node_csharp_terms([node], focus_fields)
            matches = CanvasInspector.search_csharp(
                csharp, terms, context=context, max_matches=10
            )
            if not matches:
                continue
            evidence.append(
                {
                    "action_group": node.get("action_group"),
                    "group_key": node.get("group_key"),
                    "canvas_line": node.get("canvas_line"),
                    "internal_index": node.get("internal_index"),
                    "node_key": node.get("node_key"),
                    "node_name": node.get("node_name"),
                    "node_type": node.get("node_type"),
                    "search_terms": terms,
                    "matches": matches,
                    "evidence_kind": "generated_csharp_term_match_candidate",
                    "exact_source_map": False,
                }
            )
        return evidence

    @staticmethod
    def compare(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
        def flatten(value: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
            result = {}
            for group in value.get("actionData", []) or []:
                group_key = str(group.get("key", ""))
                group_title = str(group.get("title", ""))
                for index, node in enumerate(group.get("data", []) or []):
                    result[(group_key, str(node.get("key", "")))] = {
                        "group_title": group_title,
                        "action_type": group.get("actionType") or "unknown",
                        "index": index,
                        "node": node,
                    }
            return result

        def locator(item: dict[str, Any]) -> dict[str, Any]:
            node = item["node"]
            return {
                "group_key": str(node.get("groupKey", "")) or None,
                "group_title": item["group_title"],
                "canvas_line": item["index"] + 1,
                "internal_index": item["index"],
                "node_key": str(node.get("key", "")),
                "node_name": str(node.get("title", "")),
                "node_type": str(node.get("elementKey", "")),
            }

        left_nodes = flatten(left)
        right_nodes = flatten(right)
        analyzer = ControlFlowAnalyzer()
        left_flow = analyzer.analyze(left)
        right_flow = analyzer.analyze(right)

        def flow_map(analysis: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
            result: dict[tuple[str, str], dict[str, Any]] = {}
            for action_group in analysis.get("groups", []):
                for index, node in enumerate(action_group.get("nodes", [])):
                    result[(action_group["group_key"], str(node.get("key", "")))] = (
                        action_group["node_control_flow"][index]
                    )
            return result

        left_flow_nodes = flow_map(left_flow)
        right_flow_nodes = flow_map(right_flow)
        added = sorted(set(right_nodes) - set(left_nodes))
        removed = sorted(set(left_nodes) - set(right_nodes))
        changed = []
        for key in sorted(set(left_nodes) & set(right_nodes)):
            left_node = left_nodes[key]["node"]
            right_node = right_nodes[key]["node"]
            left_json = json.dumps(left_node, ensure_ascii=False, sort_keys=True)
            right_json = json.dumps(right_node, ensure_ascii=False, sort_keys=True)
            if left_json != right_json:
                relevant_sections = (
                    "title",
                    "elementKey",
                    "depth",
                    "paramsValue",
                    "description",
                )
                changed.append(
                    {
                        "group_key": key[0],
                        "group_title": right_nodes[key]["group_title"]
                        or left_nodes[key]["group_title"],
                        "node_key": key[1],
                        "published_locator": {
                            **locator(left_nodes[key]),
                            "group_key": key[0],
                        },
                        "draft_locator": {
                            **locator(right_nodes[key]),
                            "group_key": key[0],
                        },
                        "changed_sections": [
                            section
                            for section in relevant_sections
                            if left_node.get(section) != right_node.get(section)
                        ],
                    }
                )
        left_raw = json.dumps(left, ensure_ascii=False, sort_keys=True)
        right_raw = json.dumps(right, ensure_ascii=False, sort_keys=True)
        common_keys = sorted(set(left_nodes) & set(right_nodes))

        def ref_key(value: Any) -> str | None:
            return str((value or {}).get("node_key", "")) or None

        condition_changes = []
        branch_changes = []
        pairing_changes = []
        for key in common_keys:
            left_facts = node_facts(left_nodes[key]["node"], runtime=left_nodes[key]["action_type"])
            right_facts = node_facts(right_nodes[key]["node"], runtime=right_nodes[key]["action_type"])
            if left_facts.get("condition_ast") != right_facts.get("condition_ast"):
                condition_changes.append(
                    {
                        "group_key": key[0],
                        "node_key": key[1],
                        "published": left_facts.get("condition_ast"),
                        "draft": right_facts.get("condition_ast"),
                    }
                )
            left_meta = left_flow_nodes.get(key, {})
            right_meta = right_flow_nodes.get(key, {})
            left_branch = (
                ref_key(left_meta.get("root_block")),
                ref_key(left_meta.get("active_branch")),
            )
            right_branch = (
                ref_key(right_meta.get("root_block")),
                ref_key(right_meta.get("active_branch")),
            )
            if left_branch != right_branch:
                branch_changes.append(
                    {
                        "group_key": key[0],
                        "node_key": key[1],
                        "published_root_block": left_branch[0],
                        "published_active_branch": left_branch[1],
                        "draft_root_block": right_branch[0],
                        "draft_active_branch": right_branch[1],
                    }
                )
            left_pair = (ref_key(left_meta.get("matched_branch")), ref_key(left_meta.get("matched_end")))
            right_pair = (ref_key(right_meta.get("matched_branch")), ref_key(right_meta.get("matched_end")))
            if left_pair != right_pair:
                pairing_changes.append(
                    {
                        "group_key": key[0],
                        "node_key": key[1],
                        "published_matched_branch": left_pair[0],
                        "published_matched_end": left_pair[1],
                        "draft_matched_branch": right_pair[0],
                        "draft_matched_end": right_pair[1],
                    }
                )
        return {
            "same": left_raw == right_raw,
            "left_sha256": hashlib.sha256(left_raw.encode()).hexdigest(),
            "right_sha256": hashlib.sha256(right_raw.encode()).hexdigest(),
            "added": [
                {
                    **locator(right_nodes[item]),
                    "group_key": item[0],
                }
                for item in added
            ],
            "removed": [
                {
                    **locator(left_nodes[item]),
                    "group_key": item[0],
                }
                for item in removed
            ],
            "changed": changed,
            "semantic": {
                "published_structure_status": left_flow["structure_status"],
                "draft_structure_status": right_flow["structure_status"],
                "structure_status_changed": left_flow["structure_status"] != right_flow["structure_status"],
                "condition_changes": condition_changes,
                "node_branch_changes": branch_changes,
                "pairing_changes": pairing_changes,
            },
        }
