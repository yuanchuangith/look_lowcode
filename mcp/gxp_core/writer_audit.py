"""Read-only field-writer audit for the current Look project."""
from __future__ import annotations

import json
import time
from collections import defaultdict
from copy import deepcopy

from gxp_project_context import ProjectError, database_scope, request_context

from .canvas import ControlFlowAnalyzer
from .canvas_budget import payload_size
from .config import DatabaseConfig
from .db import ReadOnlyDatabase
from .evidence_guidance import evidence_scope
from .repository import GxpRepository
from .writer_evidence import IDENTIFIER, MAX_NODES, extract_writer_evidence
from .writer_index import MAX_DESIGN_BYTES, WriterDesignReader, lookup_writer_index


MAX_LIVE_BYTES = 8 * 1024 * 1024
MAX_RESULT_WRITERS = 80


def _repository(ctx):
    config = DatabaseConfig.from_dict(dict(ctx.database_configs["look"])) if ctx and ctx.managed else None
    return GxpRepository(ReadOnlyDatabase(config))


def _explicit_candidates(repository, identifiers, page_identifier, max_actions):
    if page_identifier:
        pages = repository.resolve_pages(page_identifier)
        if len(pages) != 1:
            return [], ["page_ambiguous" if pages else "page_not_found"]
        actions = repository.list_page_actions(pages[0], limit=max_actions + 1)
        return [(item, None, None) for item in actions[:max_actions]], ["action_budget"] if len(actions) > max_actions else []
    actions = repository.resolve_actions(identifiers, include_form_names=False)
    matches = defaultdict(list)
    for action in actions:
        for key in {action.get("ref_id"), action.get("action_code")} - {None, ""}:
            matches[str(key)].append(action)
    issues, selected = set(), {}
    for identifier in identifiers:
        found = matches[identifier]
        if len(found) != 1:
            issues.add("action_ambiguous" if found else "action_not_found")
        else:
            selected[str(found[0]["ref_id"])] = found[0]
    if len(selected) > max_actions:
        issues.add("action_budget")
    return [(item, None, None) for item in list(selected.values())[:max_actions]], sorted(issues)


def _locations(design, writers):
    """Reconstruct branch context only for matching groups on the live-checked copy."""
    result = []
    analyzer = ControlFlowAnalyzer()
    groups = {str(group["key"]): group for group in design["actionData"] if isinstance(group, dict) and group.get("key")}
    analyses = {}
    for item in writers:
        key = item["group_key"]
        group = groups[key]
        group_title = str(group.get("title") or "")[:120]
        if len(group["data"]) > MAX_NODES:
            result.append({**item, "group_title": group_title, "structure_status": "canvas_budget",
                           "parent_conditions": [], "parent_conditions_complete": False})
            continue
        if key not in analyses:
            analyses[key] = (analyzer.analyze_group(group), {
                str(node.get("key", "")): (number, node) for number, node in enumerate(group["data"], 1)
            })
        control, ancestors = analyses[key]
        location = control["node_control_flow"][item["canvas_line"] - 1]
        zipped = [ancestors[parent] for parent in (location.get("enclosing_path") or []) if parent in ancestors]
        branch = [{"node_key": str(node["key"])[:128], "canvas_line": number,
                   "element_key": str(node.get("elementKey", ""))[:128],
                   "condition_path": "/paramsValue/inputParams/condition"} for number, node in zipped[-6:]]
        status = location.get("structure_status", "unknown")
        definition = item.get("definition")
        if definition:
            defined_flow = control["node_control_flow"][definition["canvas_line"] - 1]
            if defined_flow.get("enclosing_path") != location.get("enclosing_path"):
                status = "dictionary_branch_unresolved"
        result.append({**item, "group_title": group_title, "structure_status": status,
                       "parent_conditions": branch, "parent_conditions_complete": len(zipped) <= 6})
    return result


def _action_identity(action):
    return {key: str(action[key])[:160] for key in ("ref_id", "action_code", "action_name", "action_type", "page_id")
            if action.get(key) is not None}


def _add_writer_page(result, records, max_output_bytes):
    """Retain bounded rows plus one existing exact batch follow-up per copied action."""
    groups = {}
    records = records[:MAX_RESULT_WRITERS]
    for writer in records:
        action_key = writer["action"]["ref_id"]
        matched = deepcopy(groups.get(action_key))
        if matched is None:
            design = writer["design"]
            args = {"identifier": action_key, "version": design["version"], "design_id": design["design_id"],
                    "expected_data_sha256": design["data_sha256"], "targets": []}
            matched = {"tool": "inspect_action", "arguments": args}
        targets = matched["arguments"]["targets"]
        by_node = {(target["group_key"], target["node_key"]): target["value_paths"] for target in targets}
        locations = [(writer["node_key"], writer["value_path"])]
        if writer["definition"]:
            locations.append((writer["definition"]["node_key"], writer["definition"]["value_path"]))
        complete = True
        for node_key, pointer in locations:
            paths = by_node.get((writer["group_key"], node_key))
            if paths is None:
                if len(targets) >= 10:
                    complete = False
                    continue
                paths = []
                by_node[writer["group_key"], node_key] = paths
                targets.append({"group_key": writer["group_key"], "node_key": node_key, "value_paths": paths})
            if pointer not in paths:
                if len(paths) >= 8:
                    complete = False
                    continue
                paths.append(pointer)
        result["writers"].append(writer)
        updated = {**groups, action_key: matched}
        result["next_reads"] = list(updated.values())
        # Keep room for both scope and nested-parent gaps after paging.
        if payload_size(result) > max_output_bytes - 1152:
            result["writers"].pop()
            result["next_reads"] = list(groups.values())
            break
        groups = updated
        if not complete:
            result["coverage"]["next_reads_complete"] = False


def _writer_evidence(result):
    coverage = result["coverage"]
    gaps = []
    if not coverage["static_scope_complete"]:
        gaps.append(("writer_scope_incomplete", "all_field_writers"))
    if any(not row["parent_conditions_complete"] for row in result["writers"]):
        gaps.append(("parent_conditions_truncated", "writer_reachability"))
    facts = []
    if coverage["matches"] > 1:
        facts.append({"fact": "multiple_static_writer_candidates", "at_least": coverage["matches"]})
    result.update(evidence_scope("selected_static_writers", gaps, facts))
    return result


def audit_writers(table, field, *, action_identifiers=None, page_identifier=None, version="published",
                  max_actions=12, max_output_bytes=16384):
    if not isinstance(table, str) or not isinstance(field, str) or not IDENTIFIER.fullmatch(table) or not IDENTIFIER.fullmatch(field):
        raise ValueError("table and field must be exact database identifiers")
    if action_identifiers is not None and page_identifier is not None:
        raise ValueError("Specify exact action_identifiers or page_identifier, one scope at a time")
    if action_identifiers:
        action_identifiers = list(dict.fromkeys(identifier.strip() for identifier in action_identifiers))
        if "" in action_identifiers:
            raise ValueError("Action identifiers cannot be empty")
    if page_identifier is not None and not page_identifier.strip():
        raise ValueError("Page identifier cannot be empty")
    if page_identifier:
        page_identifier = page_identifier.strip()
    scope = "exact_actions" if action_identifiers else "exact_page" if page_identifier else "project_published_index"
    with request_context() as context:
        result = {"table": table, "field": field, "version": version, "scope": scope, "runtime_verified": False,
                  "source": None, "writers": [], "next_reads": [], "coverage": {"static_scope_complete": False,
                  "as_of_refresh": None, "candidates": 0, "current_copies_read": 0, "matches": 0, "issues": [],
                  "response_truncated": False, "next_reads_complete": True}, "status": "scope_incomplete"}
        coverage = result["coverage"]
        deadline = time.monotonic() + 8
        if scope == "project_published_index":
            if version == "draft" or context is None or not context.managed:
                coverage["issues"] = ["exact_scope_required_for_draft" if version == "draft" else "project_index_not_available"]
                result["next_step"] = "Pass exact action identifiers or one exact page. Project-wide published lookup uses an explicitly refreshed project."
                return _writer_evidence(result)
            snapshot = lookup_writer_index(context, table, field, max_actions)
            if snapshot["status"] != "read":
                coverage["issues"] = [snapshot["status"]]
                result["next_step"] = "Refresh project action resources or pass exact action identifiers or one exact page."
                return _writer_evidence(result)
            result["source"] = "project_writer_index_and_live_target_checks"
            candidates = snapshot["candidates"]
            coverage["as_of_refresh"] = snapshot["completed_at"]
            coverage["catalog"] = snapshot["coverage"]
            issues = set(snapshot["unresolved"])
            if snapshot["has_more"]:
                issues.add("action_budget")
            if not snapshot["coverage"]["scan_complete"]:
                issues.add("index_scan_incomplete")
            # Live checks cover the matched heads only; a new writer after this refresh may be absent.
            issues.add("catalog_is_point_in_time")
        else:
            result["source"] = "live_explicit_scope"
            repository = _repository(context)
            candidates, explicit_issues = _explicit_candidates(repository, action_identifiers, page_identifier, max_actions)
            issues = set(explicit_issues)
        coverage["candidates"] = len(candidates)
        if context is not None:
            result["project"] = {"database_scope": context.database_scope, "environment": context.environment,
                                 "refresh_generation": context.refresh_generation}
        records, bytes_left = [], MAX_LIVE_BYTES
        if candidates:
            repository = _repository(context) if scope == "project_published_index" else repository
            if context and database_scope(repository.database.config) != context.database_scope:
                raise ProjectError("PROJECT_BINDING_MISMATCH", "当前数据库与动作写入点取证项目不一致。")
            if scope == "project_published_index":
                live_actions = repository.resolve_actions([action["ref_id"] for action, _, _ in candidates], include_form_names=False)
                active = defaultdict(list)
                for item in live_actions:
                    active[item["ref_id"]].append(item)
                verified = []
                for action, design_id, digest in candidates:
                    current_actions = active[action["ref_id"]]
                    if len(current_actions) != 1 or current_actions[0].get("action_type") != action.get("action_type"):
                        issues.add("action_catalog_drift")
                        continue
                    verified.append((current_actions[0], design_id, digest))
                candidates = verified
            reader = WriterDesignReader(repository)
            for action, design_id, digest in candidates:
                if time.monotonic() + 0.1 >= deadline or bytes_left <= 0:
                    issues.add("live_read_budget")
                    break
                try:
                    current = reader.read(action["ref_id"], version, deadline, min(bytes_left, MAX_DESIGN_BYTES))
                    bytes_left -= current.get("data_bytes", 0)
                    if current["status"] != "read":
                        issues.add(current["status"])
                        continue
                    if design_id and (current["design_id"], current["data_sha256"]) != (design_id, digest):
                        issues.add("version_drift")
                        continue
                    coverage["current_copies_read"] += 1
                    design = json.loads(current["data_json"])
                    writers, gaps = extract_writer_evidence(design, target=(table, field))
                    issues.update(reason for name, reason in gaps if not name or name == table)
                    for writer in _locations(design, writers[:MAX_RESULT_WRITERS + 1 - len(records)]):
                        record = {**writer, "action": _action_identity(action),
                                  "design": {"version": version, "design_id": current["design_id"], "data_sha256": current["data_sha256"]}}
                        if writer["structure_status"] != "valid":
                            issues.add("control_structure_unresolved")
                            record["evidence_strength"] = "candidate"
                        else:
                            record["evidence_strength"] = "structural"
                        records.append(record)
                        if len(records) > MAX_RESULT_WRITERS:
                            break
                    if len(records) > MAX_RESULT_WRITERS:
                        issues.add("result_budget")
                        break
                except (ValueError, RuntimeError, TimeoutError, RecursionError, KeyError, IndexError, TypeError):
                    issues.add("live_design_unavailable")
        coverage["matches"] = len(records)
        coverage["issues"] = sorted(issues)
        _add_writer_page(result, records, max_output_bytes)
        if len(result["writers"]) < len(records):
            coverage["response_truncated"] = True
            coverage["issues"] = sorted({*issues, "result_budget"})
        coverage["static_scope_complete"] = not coverage["issues"]
        if any(writer["evidence_strength"] == "structural" for writer in result["writers"]):
            result["status"] = "writers_found"
        elif not coverage["issues"] or result["writers"]:
            result["status"] = "no_confirmed_writers_in_scope"
        return _writer_evidence(result)
