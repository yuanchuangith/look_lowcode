from __future__ import annotations

import json
import re
from typing import Any

from .source_budget import bounded_payload
from .evidence_guidance import guidance


def response_limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 8192 <= value <= 65536:
        raise ValueError("max_output_bytes must be 8192..65536")
    return value


def payload_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))


def _indent_bytes(value, indent=0):
    """Exact json.dumps(indent=2) whitespace beyond separators (',', ': ')."""
    if not value:
        return 0
    if isinstance(value, dict):
        children = value.values()
    elif isinstance(value, (list, tuple)):
        children = value
    else:
        return 0
    size = len(value) * (indent + 3) + indent + 1
    for child in children:
        if isinstance(child, (dict, list, tuple)):
            size += _indent_bytes(child, indent + 2)
    return size


def _fits_canvas(response, limit):
    # The compact C encoder is a cheap lower bound even for thousand-node flows.
    size = len(json.dumps(response, ensure_ascii=False, separators=(",", ": ")).encode("utf-8"))
    return size <= limit and size + _indent_bytes(response) <= limit


def batch_parameter_read(identifier, design, nodes, field_evidence=()):
    design_id = design.get("design_id")
    data_sha256 = design.get("data_sha256")
    version = design.get("version")
    if (not design_id or not re.fullmatch(r"[a-f0-9]{64}", str(data_sha256))
            or version not in {"draft", "published"} or design.get("is_deleted")):
        return None
    by_target = {}
    for evidence in field_evidence:
        paths = []
        for items in evidence.get("matches", {}).values():
            if not isinstance(items, list):
                continue
            for item in items:
                path = item.get("source_path", "") if isinstance(item, dict) else ""
                if re.fullmatch(r"paramsValue(?:\.[A-Za-z_][\w]*|\[\d+\])+", path):
                    pointer = "/" + re.sub(r"\[(\d+)\]", r".\1", path).replace(".", "/")
                    if pointer not in paths and len(pointer) <= 512:
                        paths.append(pointer)
        by_target[evidence.get("group_key"), evidence.get("node_key")] = paths[:8]
    targets = []
    coordinates = set()
    for node in nodes:
        coordinate = node.get("group_key"), node.get("node_key")
        if coordinate in coordinates or not all(isinstance(key, str) and 1 <= len(key) <= 128 for key in coordinate):
            continue
        coordinates.add(coordinate)
        targets.append({"group_key": coordinate[0], "node_key": coordinate[1],
                        "value_paths": by_target.get(coordinate) or ["/paramsValue"]})
        if len(targets) == 8:
            break
    if not targets:
        return None
    return {"tool": "inspect_action", "arguments": {
        "identifier": identifier, "version": version, "design_id": design_id,
        "expected_data_sha256": data_sha256, "targets": targets, "max_output_bytes": 16384, "compact_values": True,
    }}


def canvas_payload(result: dict[str, Any], limit: int, *, identifier: str, tool: str,
                   allow_current_batch: bool = False) -> dict[str, Any]:
    response_limit(limit)
    if _fits_canvas(result, limit):
        return result
    bounded = bounded_payload(result, max(4096, limit // 2), already_oversized=True)
    envelope = {key: result[key] for key in ("action", "design", "evidence_binding", "version_semantics", "structure_status", "group_resolution", "generated_csharp_scope", "reference_coverage") if key in result}
    if payload_size(envelope) < limit // 3:
        bounded.update(envelope)
    if "generated_csharp" in result and payload_size(result["generated_csharp"]) < limit // 4:
        bounded["generated_csharp"] = result["generated_csharp"]
    reads = result.get("next_read") if isinstance(result.get("next_read"), list) else []
    if not reads and allow_current_batch:
        read = batch_parameter_read(identifier, result.get("design") or {}, result.get("nodes") or [])
        if read:
            if result.get("evidence_binding"):
                read["arguments"]["expected_binding"] = result["evidence_binding"]
            reads = [read]
    if not reads:
        for node in result.get("nodes", [])[:8]:
            reads.append({"tool": "inspect_action", "arguments": {
                "identifier": identifier, "design_id": (result.get("design") or {}).get("design_id"),
                "version": (result.get("design") or {}).get("version", "published"),
                "group": node.get("group_key"), "node_key": node.get("node_key"),
                "value_path": "/paramsValue", "value_offset": 0, "value_limit": 2048,
                **({"expected_binding": result["evidence_binding"]} if result.get("evidence_binding") else {}),
            }})
    bounded["next_read"] = reads or [{"tool": tool, "arguments": {"identifier": identifier, "design_id": (result.get("design") or {}).get("design_id")}, "instruction": "Narrow to an exact group and node, then read its paramsValue with inspect_action.value_path."}]
    bounded["evidence_complete"] = False
    if "coverage_status" in result:
        bounded["coverage_status"] = "partial"
    bounded.update(guidance("canvas_evidence_omitted", "canvas_conclusions", next_read=bounded["next_read"],
                           can_continue=("confirmed_canvas_facts",)))
    bounded["response_complete"] = False
    bounded["response_truncated"] = True
    bounded["conclusion_gate"] = "candidate_only_until_omitted_evidence_is_read"
    bounded["response_budget"] = {"bytes": limit, "encoding": "utf-8", "serialization": "json_indent_2"}
    if isinstance(bounded.get("nodes"), list):
        bounded["node_count"] = len(bounded["nodes"])
        bounded["nodes_truncated"] = len(bounded["nodes"]) < len(result.get("nodes", [])) or result.get("nodes_truncated", False)
    if payload_size(bounded) > limit:
        bounded = bounded_payload(bounded, limit)
    if "group_local_steps" in result:
        with_steps = {**bounded, "group_local_steps": result["group_local_steps"]}
        if payload_size(with_steps) <= limit:
            bounded = with_steps
    comparison = result.get("path_comparison")
    if comparison:
        # Never retain a clipped first difference without its scope/checkpoint.
        bounded.pop("path_comparison", None)
        with_checks = {**bounded, "path_comparison": comparison}
        if payload_size(with_checks) <= limit:
            bounded = with_checks
        else:
            compact = {key: result[key] for key in ("evidence_binding", "design") if key in result}
            compact.update(response_complete=False, response_truncated=True, coverage_status="partial", status="partial",
                           runtime_verified=False, evidence_complete=False,
                           conclusion_gate="candidate_only_until_omitted_evidence_is_read",
                           omitted=[{"path": "$", "count": len(result) - len(compact) - 1, "reason": "object_fields"}],
                           next_step="Repeat with fewer scenarios or a larger byte budget.")
            compact.update(guidance("canvas_evidence_omitted", "canvas_conclusions"))
            compact["path_comparison"] = comparison
            if payload_size(compact) > limit:
                compact["path_comparison"] = {"status": "incomplete", "reason": "comparison_budget_reached"}
            if payload_size(compact) <= limit:
                bounded = compact
    analysis = result.get("step_analysis")
    if analysis:
        # Keep the count and its coverage together, even when the graph and
        # per-group contributions cannot fit in a single response.
        bounded.pop("step_analysis", None)
        rows = analysis["entries"]
        compact = {key: analysis[key] for key in ("scope", "limit", "complete")}
        compact.update(entry_count=len(rows), details_omitted=True, entries=[
            {key: row[key] for key in ("group_key", "steps", "complete", "call_depth", "control_depth")}
            for row in rows[:5]])
        for detail in (analysis, compact):
            with_steps = {**bounded, "step_analysis": detail}
            if payload_size(with_steps) <= limit:
                bounded = with_steps
                break
    return bounded


class NodeValueNotFound(ValueError):
    """A valid parameter path does not exist in the selected node."""


def node_value_page(node: dict[str, Any], path: str, offset: int, count: int, *, compact: bool = False) -> dict[str, Any]:
    if not path.startswith("/paramsValue") or path.split("/")[1] != "paramsValue":
        raise ValueError("value_path must be a JSON pointer within this node's /paramsValue")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0 or isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 8192:
        raise ValueError("value_offset must be nonnegative and value_limit must be 1..8192")
    value: Any = node
    for part in path.split("/")[1:]:
        part = part.replace("~1", "/").replace("~0", "~")
        try:
            value = value[int(part)] if isinstance(value, list) and part.isdecimal() else value[part]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise NodeValueNotFound("value_path was not found in the selected node") from exc
    if isinstance(value, str):
        text = value
    elif compact:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2)
    if offset > len(text):
        raise ValueError("value_offset exceeds the value length")
    chunk = text[offset:offset + count]
    while payload_size(chunk) > 4096 and len(chunk) > 1:
        chunk = chunk[:len(chunk) // 2]
    next_offset = offset + len(chunk)
    return {"value_path": path, "value_offset": offset, "text": chunk, "total_characters": len(text), "encoding": "text" if isinstance(value, str) else "json", "complete": next_offset == len(text), "next_offset": next_offset if next_offset < len(text) else None}
