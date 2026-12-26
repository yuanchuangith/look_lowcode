from __future__ import annotations

import json
from typing import Any

from .canvas import CanvasInspector
from .config import ConfigurationError, DatabaseConfig, default_config_path
from .db import ReadOnlyDatabase
from .diagnostics import DiagnosticEngine, parse_dynamic_exception
from .conversation import conversation_context
from .repository import DesignNotFound, GxpRepository
from .source_hints import build_source_hints
from .canvas_references import select_groups
from .canvas_budget import batch_parameter_read, canvas_payload, node_value_page, payload_size, response_limit
from .canvas_batch import batch_version_drift, inspect_action_batch, validate_batch_request
from .canvas_evidence import scoped_csharp
from .diagnostic_output import diagnostic_page, filter_summary, exception_summary
from .canvas_match_page import action_match_page
from .diagnostic_cache import cached_control_flow, diagnostic_snapshot
from .call_flow import expand_calls
from .path_comparison import compare_paths, validate_expected_paths
from .business_logic_graph import BusinessLogicGraphError, GraphValidationError
from .business_graph_store import BusinessGraphStore as BusinessLogicGraphStore
from .edit_handoff import export_handoff, read_handoff
from .publication_evidence import verify_publication
from .evidence_binding import (DESIGN_KEYS, PAGE_KEYS, RECORD_KEYS, SCOPE_KEYS, compare_record_keys,
                               declared_record_key, expected_record_keys, mismatch, page_binding,
                               project_binding, record_scope, text_values)
from .evidence_guidance import control_flow_evidence, record_evidence
from gxp_project_context import get_context
from gxp_project_context.action_steps import EXCLUDED


class GxpReadonlyService:
    def __init__(self, database: ReadOnlyDatabase | None = None):
        if database is None:
            context = get_context(role="look")
            config = DatabaseConfig.from_dict(dict(context.database_configs["look"])) if context and context.managed else None
            database = ReadOnlyDatabase(config)
        self.database = database
        self.repository = GxpRepository(self.database)
        self.inspector = CanvasInspector()
        self.diagnostics = DiagnosticEngine(self.repository, self.inspector)
        self._evidence_scope = project_binding(getattr(self.database, "config", None))

    def _scope(self):
        return getattr(self, "_evidence_scope", {})

    def _bind_action(self, action, expected):
        bound = {**self._scope(), "source_kind": "database_design", "action_ref_id": str(action["ref_id"])}
        actual_app = action.get("application_id")
        bound.update(text_values({"app_id": actual_app}))
        if actual_app != self._scope().get("app_id"):
            bound.pop("site_out_id", None)
        if not actual_app:
            bound.pop("app_id", None)
        expected = expected or {}
        locator = next((expected[key] for key in ("page_id", "route", "page_out_id") if key in expected), None)
        if locator:
            app_id = expected.get("app_id") or actual_app
            pages = self.repository.resolve_pages(locator, **({"application_id": app_id} if app_id else {}))
            if len(pages) == 1 and actual_app and pages[0].get("application_id") == actual_app:
                page = pages[0]
                if action.get("page_id") in {page.get("page_id"), page.get("route"), page.get("out_id")}:
                    bound = page_binding(bound, page, source_kind="database_design")
        return bound, mismatch(expected, bound, PAGE_KEYS | {"action_ref_id"})

    @staticmethod
    def _bind_design(binding, design, expected, at_time):
        version = design.get("version")
        role = "historical_published" if version == "published" and (at_time or design.get("is_deleted")) else version
        bound = {**binding, **text_values({"artifact_role": role,
                  **{key: design.get(key) for key in ("design_id", "data_sha256", "csharp_sha256")}})}
        checks_design_role = expected and (DESIGN_KEYS.intersection(expected) or (
            "artifact_role" in expected and not expected.get("source_kind", "").startswith("cpm_")))
        keys = DESIGN_KEYS | ({"artifact_role"} if checks_design_role else set())
        return bound, mismatch(expected, bound, keys)

    def export_edit_handoff(self, identifier: str, targets: list[dict[str, str]], change_spec: dict[str, Any], diagnosis_source: dict[str, str], *, record_kind: str = "edit_snapshot") -> dict[str, Any]:
        return export_handoff(self, identifier, targets, change_spec, diagnosis_source, record_kind=record_kind)

    @staticmethod
    def read_edit_handoff(handoff_id: str = "", identifier: str = "", sha256: str = "", *, target_index: int | None = None, environment_scope: str = "", cursor: str = "", limit: int = 10) -> dict[str, Any]:
        return read_handoff(handoff_id, identifier, sha256, target_index=target_index, environment_scope=environment_scope, cursor=cursor, limit=limit)

    @staticmethod
    def _graph_unavailable(exc: Exception) -> dict[str, Any]:
        return {
            "available": False,
            "cache_error": str(exc) if isinstance(exc, (BusinessLogicGraphError, GraphValidationError)) else "GRAPH_IO_ERROR",
            "results": [],
            "relations": [],
            "count": 0,
            "must_reverify_current_published_copy": True,
            "next_step": "Continue the normal read-only diagnosis; the local relation cache is unavailable.",
        }

    @staticmethod
    def search_business_logic_graph(
        query: str | None = None,
        action: str | None = None,
        page: str | None = None,
        table: str | None = None,
        field: str | None = None,
        status: str | None = None,
        environment: str = "development",
        limit: int = 20,
        relation_id: str | None = None,
        current_published_designs: dict[str, str] | None = None,
        current_evidence_fingerprints: dict[str, str] | None = None,
        case_key: str | None = None,
        scope_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            exact_options = {key: value for key, value in (("case_key", case_key), ("scope_id", scope_id)) if value is not None}
            result = BusinessLogicGraphStore().search(
                query=query, action=action, page=page, table=table,
                field=field, status=status, environment=environment, limit=limit,
                relation_id=relation_id,
                current_published_designs=current_published_designs,
                current_evidence_fingerprints=current_evidence_fingerprints,
                **exact_options,
            )
            result["available"] = True
            return result
        except (BusinessLogicGraphError, ValueError, OSError, TypeError) as exc:
            return GxpReadonlyService._graph_unavailable(exc)

    @staticmethod
    def upsert_business_logic_graph(relation: dict[str, Any], expected_case_snapshot: str | None = None) -> dict[str, Any]:
        try:
            result = BusinessLogicGraphStore().upsert(relation, expected_case_snapshot=expected_case_snapshot)
            return {"available": True, **result}
        except (BusinessLogicGraphError, ValueError, OSError, TypeError) as exc:
            if isinstance(exc, GraphValidationError) and str(exc) == "GRAPH_CASE_SNAPSHOT_CHANGED":
                return {"available": True, "written": False, "conflict": True,
                        "cache_error": "GRAPH_CASE_SNAPSHOT_CHANGED",
                        "next_step": "Read the exact case_key snapshot again, merge and reverify retained facts, then retry with its snapshot_token."}
            return {**GxpReadonlyService._graph_unavailable(exc), "written": False}

    @staticmethod
    def invalidate_business_logic_graph(
        relation_id: str,
        reason: str = "evidence_invalidated",
    ) -> dict[str, Any]:
        try:
            return {"available": True, **BusinessLogicGraphStore().invalidate(relation_id, reason=reason)}
        except (BusinessLogicGraphError, ValueError, OSError, TypeError) as exc:
            return {**GxpReadonlyService._graph_unavailable(exc), "changed": 0}

    @staticmethod
    def get_business_graph(**options) -> dict[str, Any]:
        try:
            return BusinessLogicGraphStore().get_graph(**options)
        except (BusinessLogicGraphError, ValueError, OSError, TypeError) as exc:
            return GxpReadonlyService._graph_unavailable(exc)

    @staticmethod
    def trace_business_data_flow(**options) -> dict[str, Any]:
        try:
            return BusinessLogicGraphStore().trace(**options)
        except (BusinessLogicGraphError, ValueError, OSError, TypeError) as exc:
            return GxpReadonlyService._graph_unavailable(exc)

    @staticmethod
    def analyze_business_graph(**options) -> dict[str, Any]:
        try:
            return BusinessLogicGraphStore().analyze(**options)
        except (BusinessLogicGraphError, ValueError, OSError, TypeError) as exc:
            return GxpReadonlyService._graph_unavailable(exc)

    @classmethod
    def connection_status(cls) -> dict[str, Any]:
        try:
            return cls().database.status()
        except ConfigurationError as exc:
            return {
                "configured": False,
                "config_path": str(default_config_path()),
                "error": str(exc),
            }
        except Exception as exc:
            return {
                "configured": True,
                "reachable": False,
                "config_path": str(default_config_path()),
                "error": str(exc),
            }

    def resolve_action(self, identifier: str) -> dict[str, Any]:
        matches = self.repository.resolve_action(identifier)
        resolution_mode = "exact_identifier"
        if not matches:
            matches = self.repository.search_actions(identifier)
            resolution_mode = "catalog_name_search"
        return {
            "identifier": identifier,
            "resolution_mode": resolution_mode,
            "matches": matches,
            "count": len(matches),
        }

    def search_actions(self, query: str, *, limit: int = 20) -> dict[str, Any]:
        matches = self.repository.search_actions(query, limit=limit)
        return {
            "query": query,
            "matches": matches,
            "count": len(matches),
            "selection_rule": (
                "Prefer an exact action code or RefId. For name matches, confirm action type, "
                "action code, RefId and form page before inspecting the design."
            ),
        }

    def search_pages(self, query: str, *, limit: int = 20) -> dict[str, Any]:
        matches = self.repository.search_pages(query, limit=limit)
        return {
            "query": query,
            "matches": matches,
            "count": len(matches),
            "evidence_binding": self._scope(),
            "selection_rule": (
                "Prefer an exact Route, Id or OutId. Otherwise confirm the localized display "
                "name before calling list_page_actions. Chinese fuzzy results are bounded and "
                "ranked by bigram similarity."
            ),
        }

    def list_page_actions(
        self, page_identifier: str, *, limit: int = 50, expected_binding: dict | None = None
    ) -> dict[str, Any]:
        if blocked := mismatch(expected_binding, self._scope(), SCOPE_KEYS):
            return blocked
        expected = expected_binding or {}
        app_id = expected.get("app_id")
        pages = self.repository.resolve_pages(page_identifier, **({"application_id": app_id} if app_id else {}))
        if len(pages) != 1:
            if expected_binding and PAGE_KEYS.intersection(expected_binding):
                return mismatch(expected_binding, self._scope(), PAGE_KEYS) or {
                    "ok": False, "status": "evidence_binding_mismatch", "error_code": "evidence_binding_mismatch",
                    "mismatched_fields": [], "unverified_fields": ["page_id"],
                }
            candidates = (
                self.repository.search_pages(page_identifier, limit=min(limit, 20))
                if not pages
                else pages
            )
            return {
                "page_identifier": page_identifier,
                "resolution_status": "not_found" if not candidates else "ambiguous",
                "page_candidates": candidates,
                "actions": [],
                "count": 0,
                "next_step": (
                    "Select one page Route, Id or OutId from page_candidates and retry "
                    "list_page_actions."
                ),
            }
        page = pages[0]
        binding = page_binding(self._scope(), page)
        if blocked := mismatch(expected_binding, binding, PAGE_KEYS):
            return blocked
        actions = self.repository.list_page_actions(page, limit=limit, **({"strict_application": True} if expected_binding and binding.get("app_id") else {}))
        actions = [{**action, "evidence_binding": {**binding, "action_ref_id": action["ref_id"]}}
                   if action.get("ref_id") and action.get("application_id") == binding.get("app_id") else action for action in actions]
        return {
            "page_identifier": page_identifier,
            "resolution_status": "unique",
            "page": page,
            "actions": actions,
            "count": len(actions),
            "evidence_binding": binding,
            "selection_rule": (
                "Use the action display name together with its code and RefId; do not infer a "
                "subform action from the page name alone."
            ),
        }

    @staticmethod
    def _copy_summary(design: dict[str, Any], role: str) -> dict[str, Any]:
        runtime = role == "published"
        return {
            key: design.get(key)
            for key in (
                "design_id",
                "version",
                "is_publish",
                "is_deleted",
                "created_time",
                "modified_time",
                "data_length",
                "data_sha256",
                "csharp_length",
                "csharp_sha256",
            )
        } | {
            "copy_role": "runtime_published_copy" if runtime else "editable_draft_copy",
            "used_by_runtime": runtime,
            "editing_affects_runtime": False,
        }

    @staticmethod
    def _version_semantics() -> dict[str, Any]:
        return {
            "model": "same_action_two_copies",
            "published": "runtime copy; changes only when the action is published",
            "draft": "editable copy of the action; editing or saving it does not affect runtime",
            "runtime_copy": "published",
            "draft_edits_affect_runtime": False,
            "comparison_purpose": "detect unpublished draft changes, not logical correctness",
            "publish_effect": "publishing copies the editable design into the runtime copy",
        }

    def get_design_versions(
        self,
        ref_id: str,
        *,
        include_deleted: bool = False,
        include_history: bool = False,
        expected_saved: dict[str, Any] | None = None,
        expected_binding: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if blocked := mismatch(expected_binding, self._scope(), SCOPE_KEYS):
            return blocked
        if blocked := mismatch(expected_binding, {"action_ref_id": ref_id}, {"action_ref_id"}):
            return blocked
        action = self.repository.action_metadata(ref_id)
        binding, blocked = self._bind_action(action, expected_binding)
        if blocked:
            return blocked
        include_history = bool(include_history or include_deleted)
        versions = self.repository.get_design_versions(
            ref_id, include_deleted=include_history, include_content=False
        )
        current_published = next(
            (
                item
                for item in versions
                if item.get("version") == "published"
                and not bool(item.get("is_deleted"))
            ),
            None,
        )
        current_draft = next(
            (
                item
                for item in versions
                if item.get("version") == "draft"
                and not bool(item.get("is_deleted"))
            ),
            None,
        )
        current = [item for item in (current_published, current_draft) if item]
        if expected_binding and DESIGN_KEYS.intersection(expected_binding):
            expected_role = expected_binding.get("artifact_role", "published")
            copy = next((item for item in current if item.get("version") == expected_role), {})
            _, blocked = self._bind_design(binding, copy, expected_binding, None)
            if blocked:
                return blocked
        history = [item for item in versions if item not in current]
        for item in current:
            role = str(item.get("version"))
            item.update(self._copy_summary(item, role))
            item["snapshot_status"] = "current_copy"
            item["evidence_binding"] = self._bind_design(binding, item, None, None)[0]
        for item in history:
            item["copy_role"] = (
                "superseded_published_snapshot"
                if item.get("version") == "published"
                else "historical_draft_copy"
            )
            item["used_by_runtime"] = False
            item["editing_affects_runtime"] = False
            item["snapshot_status"] = "historical"
        hashes_match = bool(
            current_published
            and current_draft
            and current_published.get("data_sha256") == current_draft.get("data_sha256")
            and current_published.get("csharp_sha256")
            == current_draft.get("csharp_sha256")
        )
        sync_status = (
            "synchronized"
            if hashes_match
            else "unpublished_draft_changes"
            if current_published and current_draft
            else "missing_current_copy"
        )
        status_labels = {
            "synchronized": "已同步",
            "unpublished_draft_changes": "存在未发布草稿改动",
            "missing_current_copy": "当前副本缺失",
        }
        return {
            "action": action,
            "evidence_binding": binding,
            "version_semantics": self._version_semantics(),
            "current_published": current_published,
            "current_draft": current_draft,
            "sync_status": sync_status,
            "sync_status_label": status_labels[sync_status],
            "has_unpublished_changes": bool(
                current_published and current_draft and not hashes_match
            ),
            "runtime_copy": "published",
            "runtime_copy_label": "发布副本",
            "draft_edits_affect_runtime": False,
            "sync_check_scope": "copy_content_only_not_logical_correctness_or_runtime_success",
            "versions": current + (history if include_history else []),
            "history": history if include_history else [],
            "count": len(current) + (len(history) if include_history else 0),
            "history_included": include_history,
            "history_count": len(history) if include_history else None,
            **({"publication_verification": verify_publication(
                ref_id, getattr(self.database, "config", None), expected_saved, current_draft, current_published,
            )} if expected_saved is not None else {}),
        }

    def inspect_action(
        self,
        identifier: str,
        *,
        version: str = "published",
        group: str | None = None,
        terms: list[str] | None = None,
        node_key: str | None = None,
        start: int | None = None,
        end: int | None = None,
        include_params: bool = False,
        csharp_line: int | None = None,
        csharp_context: int = 3,
        design_id: str | None = None,
        at_time: str | None = None,
        focus_fields: list[str] | None = None,
        include_generated_csharp: bool = False,
        max_nodes: int = 20,
        max_output_bytes: int = 32768,
        value_path: str | None = None,
        value_offset: int = 0,
        value_limit: int = 2048,
        targets: list[dict[str, Any]] | None = None,
        expected_data_sha256: str | None = None,
        batch_cursor: str | None = None,
        match_cursor: str | None = None,
        compact_values: bool = False,
        expected_binding: dict | None = None,
    ) -> dict[str, Any]:
        response_limit(max_output_bytes)
        if match_cursor is not None:
            if not isinstance(match_cursor, str) or not match_cursor or len(match_cursor) > 2048:
                raise ValueError("match_cursor must be a nonempty action-match continuation token")
            if targets is not None or value_path is not None:
                raise ValueError("match_cursor cannot be combined with targets or value_path")
        if compact_values and targets is None:
            raise ValueError("compact_values requires targets")
        validate_batch_request(
            identifier, targets, design_id=design_id, expected_data_sha256=expected_data_sha256, batch_cursor=batch_cursor,
            legacy_selectors=(any(selector is not None for selector in (
                group, terms, node_key, start, end, csharp_line, at_time, focus_fields, value_path,
            )) or include_params or include_generated_csharp or bool(value_offset)),
        )
        if blocked := mismatch(expected_binding, self._scope(), SCOPE_KEYS):
            return blocked
        matches = self.repository.resolve_action(identifier)
        if not matches and targets is None:
            matches = self.repository.search_actions(identifier)
        if len(matches) != 1:
            return canvas_payload({
                "identifier": identifier,
                "resolution_status": "not_found" if not matches else "ambiguous",
                "matches": matches,
                "count": len(matches),
                "next_step": (
                    "Call search_actions and select one exact action code or RefId before inspection."
                ),
            }, max_output_bytes, identifier=identifier, tool="inspect_action")
        ref_id = str(matches[0]["ref_id"])
        binding, blocked = self._bind_action(matches[0], expected_binding)
        if blocked:
            return blocked
        if targets is not None:
            # Do not select a historical row by its ID. A pin must still designate the active copy.
            try:
                design = self.repository.load_design(ref_id, version=version, include_deleted=False, include_csharp=False)
            except DesignNotFound:
                if design_id is None:
                    raise
                return batch_version_drift(target_count=len(targets), action={"ref_id": ref_id})
            if design_id is not None and (design.get("design_id"), design.get("data_sha256")) != (design_id, expected_data_sha256):
                identity = {key: design.get(key) for key in ("design_id", "version", "data_sha256")}
                return batch_version_drift(target_count=len(targets), design=identity, action={"ref_id": ref_id})
            binding, blocked = self._bind_design(binding, design, expected_binding, None)
            if blocked:
                return blocked
            return inspect_action_batch(
                design, identifier=identifier, version=version, expected_design_id=design_id,
                expected_data_sha256=expected_data_sha256, targets=targets, batch_cursor=batch_cursor,
                max_output_bytes=max_output_bytes, value_limit=value_limit, compact_values=compact_values,
                evidence_binding=binding,
            )
        current_binding = bool(expected_binding and expected_binding.get("artifact_role") in {"published", "draft"}
                               and DESIGN_KEYS.intersection(expected_binding) and not at_time)
        design = self.repository.load_design(
            ref_id,
            version=version,
            design_id=None if current_binding else design_id,
            at_time=at_time,
            include_deleted=bool((design_id and not current_binding) or at_time),
            include_csharp=bool(include_generated_csharp or csharp_line),
        )
        if current_binding and design_id and design.get("design_id") != design_id:
            return mismatch({"design_id": design_id}, design, {"design_id"})
        binding, blocked = self._bind_design(binding, design, expected_binding, at_time)
        if blocked:
            return blocked
        if value_path is not None:
            if not node_key or not group or value_offset and not design_id:
                raise ValueError("value paging requires exact group/node; continuation requires design_id")
            selected = self.inspector.inspect(design["data_json"], group=group, node_key=node_key, include_params=True)
            if len(selected) != 1:
                raise ValueError("value paging requires one unambiguous node")
            continuation_binding = dict(binding)
            if design_id and not current_binding:
                # Explicit snapshot reads keep their selected ID, including on later pages.
                continuation_binding.pop("artifact_role", None)
            count = value_limit
            while True:
                page = node_value_page(selected[0], value_path, value_offset, count)
                result = {
                    "action": design.get("metadata"),
                    "design": {key: design.get(key) for key in ("design_id", "version", "data_sha256", "csharp_sha256")},
                    "group_key": selected[0]["group_key"], "node_key": node_key,
                    "value_page": page, "runtime_verified": False,
                    "evidence_binding": binding,
                    "next_read": {"identifier": identifier, "group": selected[0]["group_key"], "node_key": node_key,
                                  "design_id": design["design_id"], "version": design["version"], "value_path": value_path,
                                  "value_offset": page["next_offset"], "value_limit": value_limit,
                                  "expected_binding": continuation_binding} if not page["complete"] else None,
                }
                if payload_size(result) <= max_output_bytes:
                    return result
                if count == 1:
                    raise ValueError("Action value metadata exceeds max_output_bytes; increase the response budget")
                count = max(1, count // 2)
        data_json = design["data_json"]
        if isinstance(data_json, str):
            data_json = json.loads(data_json)
        nodes = self.inspector.match_nodes(
            data_json,
            group=group,
            terms=terms,
            node_key=node_key,
            start=start,
            end=end,
            include_params=include_params,
        )
        published = design.get("version") == "published"
        current_runtime_copy = published and not bool(design.get("is_deleted"))
        field_evidence = self.inspector.focus_fields(nodes, focus_fields or [])
        selected_groups, group_resolution = select_groups(data_json.get("actionData", []), group)
        reported_nodes = nodes
        if focus_fields and not terms and not node_key:
            focused_locations = {
                (
                    item.get("group_key"),
                    item.get("node_key"),
                    item.get("internal_index"),
                )
                for item in field_evidence
            }
            reported_nodes = [
                node
                for node in nodes
                if (
                    node.get("group_key"),
                    node.get("node_key"),
                    node.get("internal_index"),
                )
                in focused_locations
            ]
        matched_node_count = len(reported_nodes)
        too_broad_for_params = bool(include_params and matched_node_count > 10)
        if too_broad_for_params and not focus_fields:
            reported_nodes = nodes.project(lambda node: {
                key: value for key, value in node.items() if key != "paramsValue"
            })
        elif too_broad_for_params:
            for node in reported_nodes:
                node.pop("paramsValue", None)

        safe_max_nodes = max(1, min(int(max_nodes), 100))
        limited_nodes = reported_nodes[:safe_max_nodes]
        result = {
            "evidence_binding": binding,
            "action": design.get("metadata"),
            "design": {
                key: design.get(key)
                for key in (
                    "design_id",
                    "version",
                    "is_deleted",
                    "modified_time",
                    "data_sha256",
                    "csharp_sha256",
                )
            }
            | {
                "copy_role": (
                    "runtime_published_copy"
                    if current_runtime_copy
                    else "historical_published_snapshot"
                    if published
                    else "editable_draft_copy"
                ),
                "used_by_runtime": current_runtime_copy,
                "used_by_runtime_now": current_runtime_copy,
                "eligible_as_historical_runtime_evidence": bool(
                    published and (design_id or at_time)
                ),
                "editing_affects_runtime": False,
            },
            "version_semantics": self._version_semantics(),
            "nodes": reported_nodes,
            "matched_node_count": matched_node_count,
            "node_count": len(limited_nodes),
            "nodes_truncated": matched_node_count > len(limited_nodes),
            "max_nodes": safe_max_nodes,
            "scanned_node_count": len(nodes),
            "too_broad_for_params": too_broad_for_params,
            "group_resolution": group_resolution,
            "reference_coverage": {"mode": "structural_and_bounded_lexical", "complex_expressions": "partial", "zero_matches_prove_unused": False},
        }
        if group and len(selected_groups) == 1:
            result["group_local_steps"] = sum(n.get("elementKey") not in EXCLUDED
                                              for n in selected_groups[0].get("data", ()))
        if too_broad_for_params:
            result["params_omitted"] = True
            result["params_next_step"] = (
                "Narrow by group, node_key or start/end until 10 or fewer nodes match, then "
                "retry include_params=true."
            )
        if result["nodes_truncated"]:
            result["nodes_next_step"] = (
                "Follow the match_cursor request in next_read to recover the remaining matched nodes."
            )
        if focus_fields:
            result["requested_focus_fields"] = focus_fields
            result["field_evidence"] = field_evidence
            result["field_match_count"] = len(field_evidence)
            result["field_evidence_truncated"] = len(field_evidence) > safe_max_nodes
        result["source_hints"] = build_source_hints(
            action=design.get("metadata"),
            design=design,
            nodes=limited_nodes,
        )
        csharp = str(design.get("csharp_code", ""))
        if include_generated_csharp and limited_nodes:
            csharp, csharp_scope = scoped_csharp(csharp, limited_nodes, str(design.get("design_id") or ""))
            result["generated_csharp_scope"] = csharp_scope
        if csharp_line:
            result["generated_csharp"] = self.inspector.csharp_context(
                str(design.get("csharp_code", "")), csharp_line, csharp_context
            )
        elif include_generated_csharp and terms:
            csharp_result = self.inspector.search_csharp_with_metadata(
                csharp,
                terms,
                csharp_context,
                max_matches=20,
            )
            result["generated_csharp_matches"] = csharp_result["matches"]
            result["generated_csharp_match_count"] = csharp_result[
                "matched_line_count"
            ]
            result["generated_csharp_matches_truncated"] = csharp_result[
                "matches_truncated"
            ]
        elif include_generated_csharp and limited_nodes:
            generated_terms = self.inspector.node_csharp_terms(
                limited_nodes, focus_fields
            )
            result["generated_csharp_search_terms"] = generated_terms
            csharp_result = self.inspector.search_csharp_with_metadata(
                csharp,
                generated_terms,
                csharp_context,
                max_matches=20,
            )
            result["generated_csharp_matches"] = csharp_result["matches"]
            result["generated_csharp_match_count"] = csharp_result[
                "matched_line_count"
            ]
            result["generated_csharp_matches_truncated"] = csharp_result[
                "matches_truncated"
            ]
            result[
                "generated_csharp_evidence_kind"
            ] = "term_match_candidate_not_exact_source_map"
            result["node_generated_csharp_evidence"] = (
                self.inspector.generated_csharp_node_evidence(
                    limited_nodes,
                    csharp,
                    focus_fields=focus_fields,
                    context=csharp_context,
                    max_nodes=min(10, safe_max_nodes),
                )
            )
        if not focus_fields:
            def compact_node(node):
                facts = {key: value for key, value in node["facts"].items() if key != "references"}
                facts["reference_count"] = len(node["facts"].get("references", []))
                return {**node, "facts": facts}

            result["nodes"] = reported_nodes.project(compact_node)
        current_query = bool(not at_time and not design.get("is_deleted")
                             and binding.get("artifact_role") in {"published", "draft"})
        if current_query and (too_broad_for_params or (not include_params and (focus_fields or terms or node_key))):
            next_read = batch_parameter_read(identifier, design, limited_nodes, field_evidence)
            if next_read:
                next_read["arguments"]["expected_binding"] = binding
                result["next_read"] = [next_read]
        request = {
            "identifier": identifier, "version": version, "group": group, "terms": terms,
            "node_key": node_key, "start": start, "end": end, "include_params": include_params,
            "csharp_line": csharp_line, "csharp_context": csharp_context, "design_id": design_id,
            "at_time": at_time, "focus_fields": focus_fields, "include_generated_csharp": include_generated_csharp,
            "max_nodes": safe_max_nodes, "max_output_bytes": max_output_bytes,
        }
        return action_match_page(result, design=design, request=request, max_nodes=safe_max_nodes,
                                 max_output_bytes=max_output_bytes, match_cursor=match_cursor)

    @cached_control_flow
    def inspect_control_flow(
        self,
        identifier: str,
        *,
        version: str = "published",
        group: str | None = None,
        node_key: str | None = None,
        start: int | None = None,
        end: int | None = None,
        scope: str = "auto",
        include_relations: bool = True,
        relation_types: list[str] | None = None,
        render: str | list[str] | None = None,
        scenarios: Any = None,
        design_id: str | None = None,
        at_time: str | None = None,
        max_nodes: int = 120,
        max_edges: int = 240,
        follow_calls: bool = False,
        max_call_depth: int = 2,
        max_actions: int = 8,
        max_output_bytes: int = 32768,
        expected_binding: dict | None = None,
        expected_paths: dict | None = None,
    ) -> dict[str, Any]:
        response_limit(max_output_bytes)
        if expected_paths is not None:
            validate_expected_paths(expected_paths, scenarios, group, node_key, start, end)
        if blocked := mismatch(expected_binding, self._scope(), SCOPE_KEYS):
            return blocked
        matches = self.repository.resolve_action(identifier)
        if not matches:
            matches = self.repository.search_actions(identifier)
        if len(matches) != 1:
            return canvas_payload({
                "identifier": identifier,
                "resolution_status": "not_found" if not matches else "ambiguous",
                "matches": matches,
                "count": len(matches),
                "next_step": "Select one exact action code or RefId before control-flow inspection.",
            }, max_output_bytes, identifier=identifier, tool="inspect_control_flow")
        ref_id = str(matches[0]["ref_id"])
        binding, blocked = self._bind_action(matches[0], expected_binding)
        if blocked:
            return blocked
        current_binding = bool(expected_binding and expected_binding.get("artifact_role") in {"published", "draft"}
                               and DESIGN_KEYS.intersection(expected_binding) and not at_time)
        design = self.repository.load_design(
            ref_id,
            version=version,
            design_id=None if current_binding else design_id,
            at_time=at_time,
            include_deleted=bool((design_id and not current_binding) or at_time),
            include_csharp=False,
        )
        if current_binding and design_id and design.get("design_id") != design_id:
            return mismatch({"design_id": design_id}, design, {"design_id"})
        binding, blocked = self._bind_design(binding, design, expected_binding, at_time)
        if blocked:
            return blocked
        # Reuse the closed-block selection when both views have the same
        # entry; an unscoped summary and the default main entry are distinct.
        selection = None
        if expected_paths is not None or (follow_calls and (group is not None or scope == "action")):
            selection = self.inspector.control_flow.resolve_scope(
                design["data_json"], group=group, node_key=node_key, start=start, end=end, scope=scope,
            )
        if follow_calls and include_relations and selection:
            for selected in selection["selected_groups"]:
                selected["_node_facts"] = {}
        if expected_paths is not None:
            selection["scenario_traces"] = {}
        flow = self.inspector.inspect_control_flow(
            design["data_json"],
            selection=selection,
            group=group,
            node_key=node_key,
            start=start,
            end=end,
            scope=scope,
            include_relations=include_relations,
            relation_types=relation_types,
            render=render,
            scenarios=scenarios,
            max_nodes=max_nodes,
            max_edges=max_edges,
        )
        published = design.get("version") == "published"
        current_runtime_copy = published and not bool(design.get("is_deleted"))
        if follow_calls:
            flow["step_analysis"] = {}
            flow["call_flow"] = expand_calls(
                self.repository, self.inspector, design, group=group, node_key=node_key, version=version,
                at_time=at_time, max_depth=max_call_depth, max_actions=max_actions, max_nodes=max_nodes,
                max_edges=max_edges, start=start, end=end, scope=scope, step_analysis=flow["step_analysis"],
                selection=selection,
            )
        if expected_paths is not None:
            flow["path_comparison"] = compare_paths(flow, selection, matches[0], design["design_id"], expected_paths)
        result = {
            "evidence_binding": binding,
            "action": design.get("metadata"),
            "design": {
                key: design.get(key)
                for key in (
                    "design_id",
                    "version",
                    "is_deleted",
                    "modified_time",
                    "data_sha256",
                    "csharp_sha256",
                )
            }
            | {
                "copy_role": (
                    "runtime_published_copy"
                    if current_runtime_copy
                    else "historical_published_snapshot"
                    if published
                    else "editable_draft_copy"
                ),
                "used_by_runtime": current_runtime_copy,
            },
            "version_semantics": self._version_semantics(),
            **flow,
            **control_flow_evidence(flow, current_runtime_copy),
        }
        return canvas_payload(result, max_output_bytes, identifier=identifier, tool="inspect_control_flow")

    def inspect_component_filters(
        self,
        identifier: str,
        component: str,
        *,
        version: str = "published",
        include_params: bool = False,
        design_id: str | None = None,
        at_time: str | None = None,
        response_detail: str = "summary",
        max_output_bytes: int = 16384,
        cursor: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        arguments = {"identifier": identifier, "component": component, "version": version,
                     "include_params": include_params, "design_id": design_id, "at_time": at_time}
        records, envelope, identity, fingerprint = diagnostic_snapshot(
            self.repository, "inspect_component_filters", arguments,
            lambda: self._component_filter_diagnostic(**arguments))
        return diagnostic_page(records, identity=identity, envelope=envelope,
            response_detail=response_detail, max_output_bytes=max_output_bytes, cursor=cursor, limit=limit,
            summarize=filter_summary, collection="writers", snapshot_fingerprint=fingerprint,
            continuation_tool="inspect_component_filters")

    def _component_filter_diagnostic(self, identifier, component, *, version, include_params, design_id, at_time):
        matches = self.repository.resolve_action(identifier)
        if not matches:
            matches = self.repository.search_actions(identifier)
        if len(matches) != 1:
            return [], {
                "identifier": identifier,
                "component_query": component,
                "resolution_status": "not_found" if not matches else "ambiguous",
                "matches": matches,
                "count": len(matches),
                "next_step": (
                    "Select one exact action code or RefId before inspecting component filters."
                ),
            }, [identifier, component, matches]
        ref_id = str(matches[0]["ref_id"])
        design = self.repository.load_design(
            ref_id,
            version=version,
            design_id=design_id,
            at_time=at_time,
            include_deleted=bool(design_id or at_time),
            include_csharp=False,
        )
        filters = self.inspector.inspect_component_filters(
            design["data_json"], component, include_params=False
        )
        too_broad_for_params = bool(
            include_params and int(filters.get("writer_count", 0)) > 10
        )
        if include_params and not too_broad_for_params:
            filters = self.inspector.inspect_component_filters(
                design["data_json"], component, include_params=True
            )
        published = design.get("version") == "published"
        current_runtime_copy = published and not bool(design.get("is_deleted"))
        result = {
            "action": design.get("metadata"),
            "design": {
                key: design.get(key)
                for key in (
                    "design_id",
                    "version",
                    "is_deleted",
                    "modified_time",
                    "data_sha256",
                )
            }
            | {
                "copy_role": (
                    "runtime_published_copy"
                    if current_runtime_copy
                    else "historical_published_snapshot"
                    if published
                    else "editable_draft_copy"
                ),
                "used_by_runtime": current_runtime_copy,
            },
            "component_filters": filters,
            "too_broad_for_params": too_broad_for_params,
            "params_omitted": too_broad_for_params,
            "params_next_step": (
                "Retry with the exact component key; params are omitted when more than 10 "
                "writers match."
                if too_broad_for_params
                else ""
            ),
            "generated_csharp_included": False,
        }
        result["source_hints"] = build_source_hints(
            action=design.get("metadata"),
            design=design,
            component_filters=filters,
        )
        writers = filters.pop("writers", [])
        if "input_assignment_catalog" in filters:
            result["input_assignment_catalog"] = filters.pop("input_assignment_catalog")
        for writer in writers:
            writer["params_read"] = {"tool": "inspect_action", "arguments": {"identifier": identifier,
                "version": design.get("version", version), "design_id": design.get("design_id"),
                "group": writer.get("group_key"), "node_key": writer.get("node_key"),
                "value_path": "/paramsValue", "value_offset": 0, "value_limit": 2048}}
        return writers, result, [identifier, component, version, design_id, at_time, include_params, result, writers]

    def compare_designs(self, ref_id: str) -> dict[str, Any]:
        published = self.repository.load_design(
            ref_id, version="published", include_deleted=False
        )
        draft = self.repository.load_design(ref_id, version="draft", include_deleted=False)
        data = self.inspector.compare(published["data_json"], draft["data_json"])
        csharp_same = published.get("csharp_sha256") == draft.get("csharp_sha256")
        has_unpublished_changes = not bool(data.get("same") and csharp_same)
        sync_status = (
            "unpublished_draft_changes"
            if has_unpublished_changes
            else "synchronized"
        )
        return {
            "action": published.get("metadata"),
            "version_semantics": self._version_semantics(),
            "comparison_purpose": "detect_unpublished_changes",
            "sync_status": sync_status,
            "sync_status_label": (
                "存在未发布草稿改动"
                if has_unpublished_changes
                else "已同步"
            ),
            "has_unpublished_changes": has_unpublished_changes,
            "draft_edits_affect_runtime": False,
            "runtime_copy": "published",
            "editable_copy": "draft",
            "runtime_copy_label": "发布副本",
            "sync_check_scope": "copy_content_only_not_logical_correctness_or_runtime_success",
            "data": data,
            "csharp_same": csharp_same,
            "published": self._copy_summary(published, "published"),
            "draft": self._copy_summary(draft, "draft"),
        }

    def trace_dynamic_exception(
        self, text: str, *, at_time: str | None = None, context_lines: int = 4,
        response_detail: str = "summary", max_output_bytes: int = 16384,
        cursor: str | None = None, limit: int = 10,
    ) -> dict[str, Any]:
        arguments = {"text": text, "at_time": at_time, "context_lines": context_lines}
        records, envelope, identity, fingerprint = self._exception_snapshot(arguments)
        return diagnostic_page(records, identity=identity, envelope=envelope,
            response_detail=response_detail, max_output_bytes=max_output_bytes, cursor=cursor, limit=limit,
            summarize=exception_summary, collection="runtime_published_candidates", snapshot_fingerprint=fingerprint,
            continuation_tool="trace_dynamic_exception")

    def _exception_snapshot(self, arguments):
        return diagnostic_snapshot(
            getattr(self, "repository", None), "trace_dynamic_exception", arguments,
            lambda: self._exception_diagnostic(**arguments))

    def _exception_diagnostic(self, text, *, at_time, context_lines):
        result = self.diagnostics.trace_dynamic_exception(
            text, at_time=at_time, context_lines=context_lines
        )
        records = []
        for action in result.pop("actions", []):
            for candidate in action.get("runtime_published_candidates", []):
                records.append({"action": action["action"], **candidate,
                    "current_copy_sync": action.get("current_copy_sync"),
                    "called_action_exception_history": action.get("called_action_exception_history", [])})
            if not action.get("runtime_published_candidates"):
                records.append({"action": action["action"], "runtime_published_candidates": [],
                                "current_copy_sync": action.get("current_copy_sync")})
        return records, result, [text, at_time, context_lines, result, records]

    def diagnose_codex_input(
        self, text: str, *, at_time: str | None = None, context: dict[str, Any] | None = None,
        context_lines: int = 4, response_detail: str = "summary", max_output_bytes: int = 16384,
        cursor: str | None = None, limit: int = 10,
    ) -> dict[str, Any]:
        text = (text or "").strip()
        if not parse_dynamic_exception(text).get("matched"):
            if cursor:
                raise ValueError("DIAGNOSTIC_CURSOR_REQUIRES_DYNAMIC_EXCEPTION")
            return self.diagnostics.diagnose_codex_input(text, at_time=at_time, context=context)
        context_state = conversation_context(context, text)
        records, envelope, identity, fingerprint = self._exception_snapshot(
            {"text": text, "at_time": at_time, "context_lines": context_lines})
        # Context is transport metadata, never a database dependency. Bind it to
        # this route's cursor and keep the full value recoverable via envelope
        # pages when a user-supplied context exceeds the response budget.
        envelope = dict(envelope)
        if context_state is not None:
            envelope["conversation_context"] = context_state

        def wrap(page):
            diagnosis = {key: value for key, value in page.items() if key != "conversation_context"}
            if "evidence_gaps" in diagnosis:
                diagnosis["evidence_gaps"] = [
                    {**gap, "next_read": {**gap["next_read"], "inherit_arguments":
                        ["text", "at_time", "context", "context_lines", "max_output_bytes", "limit"]}}
                    if gap.get("next_read") else gap for gap in diagnosis["evidence_gaps"]]
            result = {"input_kind": "dynamic_exception", "diagnosis": diagnosis,
                      "source_hints": page.get("source_hints", {}),
                      "next_tools": ["inspect_action", "get_records", "evaluate_node_predicate"]}
            if "conversation_context" in page:
                result["conversation_context"] = page["conversation_context"]
            return result

        return diagnostic_page(records, identity=["diagnose_codex_input", fingerprint or identity, context_state],
            envelope=envelope, response_detail=response_detail, max_output_bytes=max_output_bytes,
            cursor=cursor, limit=limit, summarize=exception_summary, collection="runtime_published_candidates",
            continuation_tool="diagnose_codex_input", wrap_response=wrap)

    def describe_table(self, table: str) -> dict[str, Any]:
        return self.repository.describe_table(table)

    def get_records(
        self,
        table: str,
        *,
        filters: list[dict[str, Any]],
        columns: list[str] | None = None,
        order_by: str | None = None,
        descending: bool = False,
        limit: int = 50,
        expected_binding: dict | None = None,
        record_identity: dict | None = None,
        expected_keys: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        binding = {**self._scope(), "table": table, "source_kind": "database_records", "artifact_role": "records",
                   "record_scope_sha256": record_scope(table, filters)}
        if record_identity:
            digest, key_fields, key_only = declared_record_key(table, filters, record_identity)
            binding["record_key_sha256"] = digest
        if blocked := mismatch(expected_binding, binding, SCOPE_KEYS | RECORD_KEYS | {"app_id", "site_out_id"}):
            return blocked
        keys = expected_record_keys(expected_keys, columns) if expected_keys is not None else None
        result = self.repository.get_records(
            table,
            filters=filters,
            columns=columns,
            order_by=order_by,
            descending=descending,
            limit=limit,
        )
        row_count, truncated = result.get("row_count"), result.get("truncated", False)
        status = "record_key_not_declared"
        if record_identity:
            if not isinstance(row_count, int):
                status = "cardinality_unavailable"
            elif row_count == 0:
                status = "no_match"
            elif truncated or row_count > 1:
                status = "multiple_matches"
            else:
                status = "single_match_for_key" if key_only else "single_match_with_additional_filters"
        proof = {"status": status, "filter_scope": "no_declared_key",
                 "matched_at_least": row_count + int(bool(truncated)) if isinstance(row_count, int) else None}
        if record_identity:
            proof.update(entity_type=record_identity["entity_type"], key_fields=key_fields,
                         filter_scope="key_only" if key_only else "key_with_additional_filters")
        comparison = compare_record_keys(keys, result) if keys else None
        return {**result, "evidence_binding": binding, "record_identity_status": proof,
                **({"key_comparison": comparison} if comparison else {}),
                **record_evidence(proof, truncated, comparison)}

    def evaluate_node_predicate(
        self,
        *,
        ref_id: str,
        group: str,
        node_key: str,
        record: dict[str, Any],
        version: str = "published",
    ) -> dict[str, Any]:
        return self.diagnostics.evaluate_node_predicate(
            ref_id=ref_id,
            group=group,
            node_key=node_key,
            record=record,
            version=version,
        )

    def readonly_sql(
        self,
        *,
        reason: str,
        sql: str,
        params: dict[str, Any] | None = None,
        max_rows: int = 200,
        timeout_ms: int = 5000,
    ) -> dict[str, Any]:
        return self.database.raw_query(
            reason=reason,
            sql=sql,
            params=params,
            max_rows=max_rows,
            timeout_ms=timeout_ms,
        )
