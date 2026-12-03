"""Bounded diagnostic pages, with cursors tied to the exact source evidence."""
from __future__ import annotations

import base64
import copy
import hashlib
import json

from .canvas_budget import payload_size, response_limit
from .source_budget import bounded_payload
from .evidence_guidance import guidance


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)


def _continuation_guidance(result, tool, collection):
    if not tool or result["evidence_complete"]:
        return
    arguments = {"response_detail": result["response_detail"]}
    cursor = result["next_cursor"]
    if not cursor and result["response_detail"] == "summary":
        arguments["response_detail"] = "full"
        cursor = next((item.get("detail_cursor") for item in result.get(collection, []) if item.get("detail_cursor")), None)
    if cursor:
        arguments["cursor"] = cursor
    next_read = {"tool": tool, "arguments": arguments, "reuse_original_arguments": True} if cursor or result["response_detail"] == "summary" else None
    result.update(guidance("DIAGNOSTIC_EVIDENCE_INCOMPLETE", "diagnostic_completeness", next_read=next_read,
                           can_continue=("returned_locations_and_counts",), stop_reason="required_details_unread"))


def diagnostic_page(records, *, identity, envelope, response_detail="summary", max_output_bytes=16384,
                    cursor=None, limit=10, summarize=lambda item: item, collection="records", snapshot_fingerprint=None,
                    continuation_tool=None, wrap_response=None, max_page_records=50,
                    preserve_envelope_when_fits=False):
    response_limit(max_output_bytes)
    def output(value):
        return wrap_response(value) if wrap_response is not None else value

    def output_size(value):
        return payload_size(output(value))
    if response_detail not in {"summary", "full"} or type(limit) is not int or not 1 <= limit <= max_page_records:
        raise ValueError(f"response_detail must be summary/full; limit must be 1..{max_page_records}")
    snapshot = snapshot_fingerprint or hashlib.sha256(_json(identity).encode("utf-8")).hexdigest()

    def token(offset, part=0, detail=response_detail, envelope_part=-1):
        state = [2, snapshot, detail, offset, part, envelope_part]
        return base64.urlsafe_b64encode(json.dumps(state, separators=(",", ":")).encode()).decode()

    offset = part = 0
    envelope_part = None
    if cursor:
        try:
            state = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
            if not isinstance(state, list):
                raise ValueError("DIAGNOSTIC_CURSOR_INVALID")
            if len(state) == 5 and state[0] == 1:
                version, expected, detail, offset, part = state
            elif len(state) == 6 and state[0] == 2:
                version, expected, detail, offset, part, envelope_part = state
                if type(envelope_part) is not int or envelope_part < -1:
                    raise ValueError("DIAGNOSTIC_CURSOR_INVALID")
            else:
                raise ValueError("DIAGNOSTIC_CURSOR_INVALID")
            if expected != snapshot or detail != response_detail:
                raise ValueError("DIAGNOSTIC_CURSOR_STALE")
            if type(offset) is not int or not 0 <= offset <= len(records) or type(part) is not int or part < 0:
                raise ValueError("DIAGNOSTIC_CURSOR_INVALID")
            if offset == len(records) and part:
                raise ValueError("DIAGNOSTIC_CURSOR_INVALID")
        except (TypeError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("DIAGNOSTIC_CURSOR_STALE_OR_INVALID") from exc
    protocol = dict(response_detail=response_detail, snapshot_fingerprint=snapshot, total_count=len(records),
                    offset=offset, returned_count=0, next_cursor=None, has_more=False,
                    response_complete=False, evidence_complete=False,
                    conclusion_gate="read_required_details_and_all_relevant_pages_before_conclusion")

    def continued(value, next_offset, next_part=0, next_envelope=-1, *, complete=False):
        page = dict(value)
        more = next_offset < len(records) or next_envelope >= 0
        page.update(returned_count=len(page.get(collection, [])), has_more=more,
                    next_cursor=token(next_offset, next_part, envelope_part=next_envelope) if more else None,
                    response_complete=complete, evidence_complete=response_detail == "full" and complete)
        _continuation_guidance(page, continuation_tool, collection)
        return page

    metadata = copy.deepcopy(envelope)
    if output_size({**metadata, **protocol}) > max_output_bytes // 3:
        first_record = ([summarize(copy.deepcopy(records[offset])) if response_detail == "summary"
                         else copy.deepcopy(records[offset])] if offset < len(records) else [])
        if first_record and response_detail == "summary":
            first_record[0]["detail_cursor"] = token(offset, detail="full")
        catalog = metadata.get("input_assignment_catalog") or (metadata.get("component_filters") or {}).get("input_assignment_catalog")
        first_page = continued({**metadata, **protocol, "envelope_complete": True, collection: first_record},
                               offset + len(first_record), complete=offset + len(first_record) == len(records) and not cursor)
        if not (catalog or preserve_envelope_when_fits) or output_size(first_page) > max_output_bytes:
            metadata = bounded_payload(metadata, max_output_bytes // 4)
    if offset < len(records):
        probe_item = copy.deepcopy(records[offset]) if response_detail == "full" else summarize(copy.deepcopy(records[offset]))
        if response_detail == "summary":
            probe_item["detail_cursor"] = token(offset, detail="full")
        probe = {**protocol, collection: [], "envelope_complete": False,
                 "record_value_page": {"record_index": offset, "offset": part, "text": "{",
                                       "total_characters": len(_json(probe_item)), "encoding": "json"}}
        fixed = continued(probe, offset, part + 1, 0)
        if output_size(continued({**metadata, **probe}, offset, part + 1, 0)) > max_output_bytes:
            metadata = bounded_payload(metadata, max(0, max_output_bytes - output_size(fixed)))
            if output_size(continued({**metadata, **probe}, offset, part + 1, 0)) > max_output_bytes:
                metadata = {}
    envelope_truncated = metadata != envelope
    if envelope_part is None or envelope_truncated and envelope_part == -1:
        envelope_part = 0 if envelope_truncated else -1
    protocol["envelope_complete"] = not envelope_truncated

    # Once the records are exhausted, the same continuation recovers all omitted
    # metadata. A last fragment ends collection, not the completeness gate.
    if cursor and offset == len(records) and envelope_part >= 0:
        envelope_text = _json(envelope)
        if envelope_part >= len(envelope_text):
            raise ValueError("DIAGNOSTIC_CURSOR_STALE_OR_INVALID")
        result = {**protocol, collection: [], "response_truncated": True, "envelope_complete": False}
        chunk = envelope_text[envelope_part:envelope_part + max_output_bytes // 4]
        value_page = {"offset": envelope_part, "text": chunk, "total_characters": len(envelope_text),
                      "encoding": "json", "offset_unit": "unicode_code_points",
                      "envelope_sha256": hashlib.sha256(envelope_text.encode("utf-8")).hexdigest(),
                      "continuation_complete": False}
        result["envelope_value_page"] = value_page
        while True:
            next_envelope = envelope_part + len(chunk)
            more = next_envelope < len(envelope_text)
            value_page["continuation_complete"] = not more
            planned = continued(result, offset, next_envelope=next_envelope if more else -1)
            if output_size(planned) <= max_output_bytes:
                result = planned
                break
            if len(chunk) == 1:
                raise ValueError("DIAGNOSTIC_ENVELOPE_TOO_LARGE")
            chunk = chunk[:len(chunk) // 2]
            value_page["text"] = chunk
        if output_size(result) > max_output_bytes:
            raise ValueError("DIAGNOSTIC_ENVELOPE_TOO_LARGE")
        return output(result)

    result = {**metadata, **protocol}
    result[collection] = []
    end = min(len(records), offset + limit)
    while offset < end:
        item = copy.deepcopy(records[offset]) if response_detail == "full" else summarize(copy.deepcopy(records[offset]))
        if response_detail == "summary":
            item["detail_cursor"] = token(offset, detail="full", envelope_part=envelope_part)
        candidate = {**result, collection: result[collection] + [item]}
        planned = continued(candidate, offset + 1, next_envelope=envelope_part,
                            complete=not envelope_truncated and offset + 1 == len(records) and not cursor)
        if part == 0 and output_size(planned) <= max_output_bytes:
            result[collection].append(item)
            offset += 1
            continue
        if result[collection]:
            break
        text = _json(item)
        if part >= len(text):
            raise ValueError("DIAGNOSTIC_CURSOR_INVALID")
        size = min(len(text) - part, max_output_bytes // 4)
        chunk = text[part:part + size]
        result["record_value_page"] = {"record_index": offset, "offset": part, "text": chunk,
                                       "total_characters": len(text), "encoding": "json"}
        while True:
            next_part = part + len(chunk)
            next_offset = offset + int(next_part == len(text))
            planned = continued(result, next_offset, 0 if next_part == len(text) else next_part, envelope_part)
            if output_size(planned) <= max_output_bytes:
                break
            if len(chunk) == 1:
                raise ValueError("DIAGNOSTIC_ENVELOPE_TOO_LARGE")
            chunk = chunk[:len(chunk) // 2]
            result["record_value_page"]["text"] = chunk
        part += len(chunk)
        if part == len(text):
            offset += 1
            part = 0
        break
    more = offset < len(records) or envelope_part >= 0
    complete = not envelope_truncated and offset == len(records) and not cursor and "record_value_page" not in result
    result.update(returned_count=len(result[collection]), has_more=more,
                  next_cursor=token(offset, part, envelope_part=envelope_part) if more else None,
                  response_complete=complete,
                  evidence_complete=response_detail == "full" and complete)
    _continuation_guidance(result, continuation_tool, collection)
    if output_size(result) > max_output_bytes:
        raise ValueError("DIAGNOSTIC_ENVELOPE_TOO_LARGE")
    return output(result)


def filter_summary(item):
    result = {key: item[key] for key in ("action_group", "group_key", "node_key", "canvas_line", "canvas_row", "internal_index", "component",
              "execution_stage", "execution_order", "may_overwrite_earlier_filter", "params_read") if key in item}
    result["parent_count"] = len(item.get("parent_conditions", []))
    result["filter_count"] = len((item.get("filter_facts") or {}).get("filters", []))
    result["structure_status"] = (item.get("control_flow") or {}).get("structure_status")
    if "input_assignment_candidates" in item:
        result["input_assignment_refs"] = item["input_assignment_refs"]
        result["input_assignment_candidate_count"] = len(item["input_assignment_candidates"])
        coverage = item["input_assignment_coverage"]
        gaps = dict(
            dynamic_code_node_count=len(coverage["dynamic_code_nodes"]),
            external_or_unresolved_call_site_count=len(coverage["external_or_unresolved_call_sites"]),
            unresolved_filter_input_count=len(coverage["unresolved_filter_inputs"]),
            unresolved_assignment_target_count=len(coverage["unresolved_assignment_targets"]),
        )
        if any(gaps.values()):
            result["input_assignment_coverage"] = {key: value for key, value in gaps.items() if value}
    result["details_omitted"] = True
    return result


def exception_summary(item):
    result = {key: item[key] for key in ("action", "design_id", "version", "published_at", "runtime_snapshot_role",
              "eligible_runtime_evidence", "is_deleted", "evidence_score", "data_sha256", "csharp_sha256") if key in item}
    result["matching_canvas_nodes"] = [{key: node[key] for key in ("group_key", "node_key", "canvas_row") if key in node}
                                        for node in item.get("matching_canvas_nodes", [])[:10]]
    result["matching_node_count"] = len(item.get("matching_canvas_nodes", []))
    result["sync_status"] = (item.get("current_copy_sync") or {}).get("sync_status")
    result["called_history_count"] = len(item.get("called_action_exception_history", []))
    result["details_omitted"] = True
    return result
