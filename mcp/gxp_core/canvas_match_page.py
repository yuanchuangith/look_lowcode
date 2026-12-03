"""Lossless, version-bound pages of action matches and their node facts."""
from __future__ import annotations

from typing import Any

from .diagnostic_output import diagnostic_page
from .canvas_budget import batch_parameter_read


def _location(node: dict[str, Any]) -> tuple[Any, Any, Any]:
    return node.get("group_key"), node.get("node_key"), node.get("internal_index")


def action_match_page(
    result: dict[str, Any],
    *,
    design: dict[str, Any],
    request: dict[str, Any],
    max_nodes: int,
    max_output_bytes: int,
    match_cursor: str | None,
) -> dict[str, Any]:
    """Page whole nodes; an oversized node is recoverable JSON, never clipped facts."""
    records = result["nodes"]
    field_evidence = result.get("field_evidence", [])
    envelope = {key: value for key, value in result.items() if key not in {
        "nodes", "field_evidence", "node_count", "nodes_truncated", "field_evidence_truncated", "next_read",
    }}
    selection = {key: value for key, value in request.items() if key not in {
        "design_id", "expected_binding", "max_output_bytes", "match_cursor",
    }}
    identity = ["inspect_action_matches_v1", selection, {
        "design_id": design.get("design_id"), "version": design.get("version"),
        "data_sha256": design.get("data_sha256"), "csharp_sha256": design.get("csharp_sha256"),
        "is_deleted": bool(design.get("is_deleted")),
    }]
    pinned_request = {**request, "design_id": design.get("design_id"),
                      "expected_binding": result.get("evidence_binding")}
    pinned_request.pop("match_cursor", None)
    detail_reads = result.get("next_read", [])

    def wrap(page):
        output = {key: value for key, value in page.items() if key not in {
            "response_detail", "total_count", "offset", "returned_count", "next_cursor", "has_more",
        }}
        omitted_metadata = []
        for key, value in envelope.items():
            if key not in page or page[key] != value:
                output.pop(key, None)
                omitted_metadata.append(key)
        for key in ("action", "design", "evidence_binding", "reference_coverage", "group_resolution"):
            if key in result and (key in {"action", "design", "evidence_binding"} or key not in omitted_metadata):
                output[key] = result[key]
                if key in omitted_metadata:
                    omitted_metadata.remove(key)
        for key, value in envelope.items():
            if isinstance(value, (bool, int, float)) or value is None:
                output[key] = value
                if key in omitted_metadata:
                    omitted_metadata.remove(key)
        if omitted_metadata:
            output["omitted_metadata_fields"] = omitted_metadata
        nodes = output.get("nodes", [])
        locations = {_location(node) for node in nodes}
        output.update(
            matched_node_count=len(records),
            scanned_node_count=result["scanned_node_count"],
            max_nodes=max_nodes,
            node_count=len(nodes),
            nodes_truncated=bool(page.get("has_more") or page.get("offset") or "record_value_page" in page),
        )
        if "field_evidence" in result:
            output["field_evidence"] = [item for item in field_evidence if _location(item) in locations]
            output["field_match_count"] = len(field_evidence)
            output["field_evidence_truncated"] = len(output["field_evidence"]) < len(field_evidence)
        output["match_page"] = {
            "offset": page.get("offset", 0), "returned_count": len(nodes), "total_count": len(records),
            "next_cursor": page.get("next_cursor"), "has_more": bool(page.get("has_more")),
        }
        output["query_scope"] = {key: request.get(key) for key in (
            "group", "node_key", "start", "end", "terms", "focus_fields",
        )}
        if "record_value_page" in page:
            index = page["record_value_page"]["record_index"]
            output["record_location"] = {key: records[index][key] for key in (
                "group_key", "node_key", "canvas_line", "internal_index",
            ) if key in records[index]}
        reads = []
        if page.get("next_cursor"):
            reads.append({"tool": "inspect_action", "arguments": {
                **pinned_request, "match_cursor": page["next_cursor"],
            }})
        if detail_reads and nodes:
            detail = batch_parameter_read(request["identifier"], design, nodes, output.get("field_evidence", []))
            if detail:
                detail["arguments"]["expected_binding"] = result.get("evidence_binding")
                reads.append(detail)
        if reads:
            output["next_read"] = reads
        if output.get("params_omitted") or output.get("generated_csharp_matches_truncated"):
            output["evidence_complete"] = False
        return output

    try:
        return diagnostic_page(
            records, identity=identity, envelope=envelope, response_detail="full",
            max_output_bytes=max_output_bytes, cursor=match_cursor, limit=max_nodes,
            collection="nodes", wrap_response=wrap, max_page_records=100,
            preserve_envelope_when_fits=True,
        )
    except ValueError as exc:
        if match_cursor is not None and str(exc).startswith("DIAGNOSTIC_CURSOR"):
            raise ValueError("INSPECT_ACTION_MATCH_CURSOR_STALE_OR_INVALID") from exc
        raise
