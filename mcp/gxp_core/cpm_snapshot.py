from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Literal

from gxp_project_context import get_context, request_context

from .cpm_config import CpmConfig, load_cpm_config
from .cpm_runner import CpmRefreshManager
from .evidence_guidance import guidance
from .evidence_binding import (CPM_KEYS, PAGE_KEYS, SCOPE_KEYS, EvidenceBinding, mismatch,
                               project_binding, text_values)


MAX_LIMIT = 100
MAX_QUERY_CHARS = 256
MAX_SCAN_FILES = 5000
MAX_SEARCH_FILE_BYTES = 1_000_000
MAX_SEARCH_READ_CHARS = 64_000
MAX_SECTION_CHARS = 20_000
MAX_TOTAL_INSPECT_CHARS = 120_000
MAX_KNOWLEDGE_CHARS = 50_000

RESOURCE_ROOTS = {
    "pages": ("pages",),
    "menus": ("menus", "navigations"),
    "components": ("pages",),
    "models": ("models",),
    "datasets": ("datasets",),
    "dictionaries": ("dictionaries",),
    "events": ("events",),
    "workflows": ("flows",),
    "interfaces": ("interfaces",),
    "public_actions": ("public-bizflows",),
}


class SnapshotError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _bounded_limit(limit: int) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise SnapshotError("INVALID_ARGUMENT", "limit 必须是正整数")
    return min(limit, MAX_LIMIT)


def _snapshot_root(config: CpmConfig) -> Path:
    root = Path(config.snapshot_dir).resolve()
    if not root.is_dir():
        raise SnapshotError("SNAPSHOT_MISSING", "CPM 快照尚未初始化")
    manifest = root / "manifest.json"
    value = _read_json(manifest, max_bytes=2_000_000) if manifest.is_file() else None
    if not isinstance(value, dict):
        raise SnapshotError("SNAPSHOT_MALFORMED", "快照 manifest.json 缺失或无效")
    missing_indexes = [
        name
        for name in ("pages.md", "model-usage.md", "component-usage.md", "event-usage.md")
        if not (root / "indexes" / name).is_file()
    ]
    if missing_indexes:
        raise SnapshotError("SNAPSHOT_INDEX_MISSING", f"快照缺少索引: {', '.join(missing_indexes)}")
    return root


def _safe_child(root: Path, *parts: str) -> Path:
    path = root.joinpath(*parts).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise SnapshotError("PATH_TRAVERSAL", "拒绝读取快照目录以外的路径") from exc
    return path


def _read_utf8(path: Path, max_bytes: int, max_chars: int) -> tuple[str, bool]:
    try:
        if path.stat().st_size > max_bytes:
            raise SnapshotError("FILE_TOO_LARGE", f"文件超过读取上限: {path.name}")
        text = path.read_text(encoding="utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise SnapshotError("NON_UTF8_FILE", f"文件不是 UTF-8: {path.name}") from exc
    except OSError as exc:
        raise SnapshotError("FILE_READ_FAILED", f"无法读取文件: {path.name}") from exc
    return text[:max_chars], len(text) > max_chars


def _read_json(path: Path, max_bytes: int = MAX_SEARCH_FILE_BYTES) -> Any:
    text, _ = _read_utf8(path, max_bytes, max_bytes)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise SnapshotError("MALFORMED_JSON", f"JSON 损坏: {path.name}") from exc


def _refresh_context(manager: CpmRefreshManager, refresh: dict[str, Any] | None) -> dict[str, Any]:
    status = manager.snapshot_status()
    return {
        "source": "cpm_snapshot",
        "refreshed_at": (refresh or {}).get("refreshed_at") or status.get("refreshed_at"),
        "cli_version": (refresh or {}).get("cli_version") or status.get("cli_version"),
        "refresh_mode": (refresh or {}).get("refresh_mode"),
        "failures": list((refresh or {}).get("failures") or status.get("failures") or []),
        "stale": bool(status.get("stale", True)) if refresh is None else not bool(refresh.get("ok")),
        "evidence_scope": "snapshot_candidates_only",
        "refresh_job": _project_refresh_status(),
    }


def _project_refresh_status():
    project = get_context(role="look")
    if project is None or not project.managed:
        return None
    from gxp_project_context.refresh import refresh_status
    report = refresh_status(project.refresh_generation)
    cpm = report.get("resources", {}).get("cpm", {})
    if not cpm:
        return None
    status = cpm.get("status")
    if report.get("status") == "unavailable" and status in {"pending", "fetching"}:
        status = "unavailable"
    return {"job_id": project.refresh_generation, "status": status,
            "error_code": cpm.get("error_code") or report.get("error_code")}


def _prepare(refresh_if_stale: bool, page_identifier: str | None = None, *, config=None) -> tuple[CpmConfig, CpmRefreshManager, dict[str, Any]]:
    config = config or load_cpm_config()
    manager = CpmRefreshManager(config)
    try:
        project_job = _project_refresh_status() if refresh_if_stale else None
        if project_job and project_job["status"] in {"pending", "fetching"}:
            refresh = {"ok": False, "error": {"code": "CPM_REFRESH_IN_PROGRESS"}}
        else:
            refresh = manager.ensure_fresh(page_identifier) if refresh_if_stale else None
    except Exception:
        refresh = {"ok": False, "error": {"code": "REFRESH_FAILED"}}
    if refresh and not refresh.get("ok"):
        error = refresh.get("error") or {}
        # A failed refresh never replaces the previous usable snapshot. Validate
        # it before exposing it as explicitly stale navigation clues.
        _snapshot_root(config)
        context = _refresh_context(manager, None)
        context.update(stale=True, stale_reason=str(error.get("code") or "REFRESH_FAILED"),
                       current_runtime_verified=False)
        context.update(guidance("cpm_refresh_failed", "current_platform_state",
            can_continue=("stale_candidate_navigation", "current_design_analysis"),
            stop_reason="current_platform_evidence_required", attempted=("refresh", "stale_snapshot")))
        return config, manager, context
    context = _refresh_context(manager, refresh)
    if context["stale"]:
        context.update(current_runtime_verified=False, **guidance("stale_snapshot", "current_platform_state",
            can_continue=("stale_candidate_navigation",), stop_reason="current_platform_evidence_required"))
    return config, manager, context


def cpm_snapshot_status() -> dict[str, Any]:
    """Return local CPM snapshot freshness, CLI version, failures, and refresh history."""
    try:
        return {**CpmRefreshManager().snapshot_status(), "refresh_job": _project_refresh_status()}
    except Exception as exc:
        return {
            "source": "cpm_snapshot",
            "configured": False,
            "refresh_mode": None,
            "refreshed_at": None,
            "cli_version": None,
            "failures": [{"type": "CONFIG_ERROR", "reason": str(exc)[:1000]}],
            "error": {"code": "CONFIG_ERROR", "message": str(exc)[:1000]},
        }


def refresh_cpm_snapshot(force: bool = True, page_identifier: str | None = None) -> dict[str, Any]:
    """Re-pull saved form drafts now (bypass TTL by default); only the local snapshot is written."""
    try:
        if page_identifier is not None and (not isinstance(page_identifier, str) or not page_identifier.strip()):
            raise SnapshotError("INVALID_ARGUMENT", "page_identifier 不能为空")
        job = _project_refresh_status()
        if job and job["status"] in {"pending", "fetching"}:
            return {**_error_response(SnapshotError("CPM_REFRESH_IN_PROGRESS", "当前项目已在刷新 CPM 资料。")),
                    "status": "refresh_in_progress", "refresh_job": job}
        return CpmRefreshManager().refresh(force=bool(force), page_identifier=page_identifier)
    except SnapshotError as exc:
        return _error_response(exc)
    except Exception as exc:
        return _error_response(SnapshotError("REFRESH_FAILED", str(exc)[:1000]))


def _iter_files(root: Path, resource_types: Iterable[str]) -> Iterable[tuple[str, Path]]:
    seen: set[Path] = set()
    for resource_type in resource_types:
        for rel_root in RESOURCE_ROOTS[resource_type]:
            base = _safe_child(root, rel_root)
            if not base.is_dir():
                continue
            for path in base.rglob("*"):
                if not path.is_file() or path.is_symlink() or path in seen:
                    continue
                try:
                    path.resolve().relative_to(root)
                except (OSError, ValueError):
                    continue
                if resource_type == "components" and path.name not in {"components.json", "tree.md", "page-meta.json"}:
                    continue
                if resource_type == "pages" and path.name != "page-meta.json":
                    continue
                seen.add(path)
                yield resource_type, path


def search_platform_snapshot(
    query: str,
    resource_types: list[Literal["pages", "menus", "components", "models", "datasets", "dictionaries", "events",
                                 "workflows", "interfaces", "public_actions"]] | None = None,
    limit: int = 20,
    refresh_if_stale: bool = False,
) -> dict[str, Any]:
    """Search local CPM snapshot evidence. Pass refresh_if_stale=True only for an explicit legacy refresh."""
    try:
        if not isinstance(query, str) or not query.strip() or len(query) > MAX_QUERY_CHARS:
            raise SnapshotError("INVALID_ARGUMENT", f"query 必须为 1-{MAX_QUERY_CHARS} 个字符")
        actual_limit = _bounded_limit(limit)
        types = resource_types or list(RESOURCE_ROOTS)
        if not isinstance(types, list) or not types or any(item not in RESOURCE_ROOTS for item in types):
            raise SnapshotError("INVALID_RESOURCE_TYPE", f"resource_types 仅支持: {', '.join(RESOURCE_ROOTS)}")
        config, manager, context = _prepare(refresh_if_stale)
        root = _snapshot_root(config)
        needle = query.casefold()
        results: list[dict[str, Any]] = []
        read_failures: list[dict[str, str]] = []
        truncated_files: list[str] = []
        scanned_count = 0
        scan_complete = True
        stop_reasons: list[str] = []
        for resource_type, path in _iter_files(root, types):
            scanned_count += 1
            rel = path.relative_to(root).as_posix()
            haystack = rel.casefold()
            snippet = ""
            matched = needle in haystack
            if not matched:
                try:
                    text, truncated = _read_utf8(path, MAX_SEARCH_FILE_BYTES, MAX_SEARCH_READ_CHARS)
                    if truncated:
                        truncated_files.append(rel)
                    index = text.casefold().find(needle)
                    if index >= 0:
                        matched = True
                        snippet = text[max(0, index - 100) : index + len(query) + 180].replace("\n", " ")
                except SnapshotError as exc:
                    read_failures.append({"type": exc.code, "reason": str(exc), "path": rel})
            if matched:
                results.append({"resource_type": resource_type, "path": rel, "snippet": snippet[:300]})
            # Do not ask the iterator for another eligible path: it may have to
            # traverse a large tail of unrelated files to find one. At an exact
            # boundary completion remains conservatively unverified.
            if len(results) >= actual_limit or scanned_count >= MAX_SCAN_FILES:
                scan_complete = False
                stop_reasons.append("result_limit" if len(results) >= actual_limit else "scan_file_limit")
                break
        if truncated_files:
            stop_reasons.append("file_content_limit")
        if read_failures:
            stop_reasons.append("file_read_failed")
        search_complete = scan_complete and not truncated_files and not read_failures
        context["failures"].extend(read_failures[:20])
        if not search_complete:
            gap = guidance("CPM_SEARCH_INCOMPLETE", "snapshot_search_completeness",
                can_continue=("returned_snapshot_candidates",),
                stop_reason=stop_reasons[0], attempted=("bounded_snapshot_search",))
            context["evidence_gaps"] = list(context.get("evidence_gaps") or []) + gap["evidence_gaps"]
            context.setdefault("fallback", gap["fallback"])
        return {**context, "ok": True, "query": query, "resource_types": types,
                "count": len(results), "limit": actual_limit, "results": results,
                "search_complete": search_complete, "scan_complete": scan_complete,
                "scanned_count": scanned_count, "scan_file_limit": MAX_SCAN_FILES,
                "stop_reason": stop_reasons[0] if stop_reasons else "completed",
                "stop_reasons": stop_reasons,
                "truncated_file_count": len(truncated_files), "truncated_files": truncated_files[:20],
                "truncated_files_list_complete": len(truncated_files) <= 20,
                "read_failure_count": len(read_failures),
                "next_step": ("Narrow resource_types/query or inspect the returned page directly; "
                              "an incomplete search cannot establish absence.") if not search_complete else None}
    except SnapshotError as exc:
        return _error_response(exc)
    except Exception as exc:
        return _error_response(SnapshotError("SNAPSHOT_SEARCH_FAILED", str(exc)[:1000]))


def _page_metadata(root: Path) -> list[tuple[Path, dict[str, Any]]]:
    pages = _safe_child(root, "pages")
    if not pages.is_dir():
        raise SnapshotError("SNAPSHOT_MALFORMED", "快照缺少 pages 目录")
    records: list[tuple[Path, dict[str, Any]]] = []
    for path in pages.glob("*/page-meta.json"):
        if path.is_symlink() or path.parent.is_symlink():
            continue
        try:
            path.resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        value = _read_json(path)
        if not isinstance(value, dict) or any(not isinstance(value.get(key), str) for key in ("route", "id", "outId", "name", "dir")):
            raise SnapshotError("SNAPSHOT_MALFORMED", f"页面元数据无效: {path.parent.name}")
        records.append((path.parent, value))
    if not records:
        raise SnapshotError("PARTIAL_BASELINE_REQUIRED", "快照缺少 page-meta.json，请先全量刷新")
    return records


def _resolve_page(root: Path, identifier: str) -> tuple[Path, dict[str, Any]]:
    records = _page_metadata(root)
    exact = [row for row in records if identifier in {row[1]["route"], row[1]["id"], row[1]["outId"], row[1]["name"], row[0].name}]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise SnapshotError("PAGE_AMBIGUOUS", "页面标识命中多个页面，请使用 Route/Id/OutId")
    folded = identifier.casefold()
    candidates = [row for row in records if folded in row[1]["route"].casefold() or folded in row[1]["name"].casefold()]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise SnapshotError("PAGE_AMBIGUOUS", "页面名称命中多个候选，请使用精确 Route/Id/OutId")
    raise SnapshotError("PAGE_NOT_FOUND", f"快照中未找到页面: {identifier}")


def inspect_page_snapshot(
    page_identifier: str,
    sections: list[Literal["meta", "tree", "components", "bindings", "bizflows"]] | None = None,
    limit: int = 50,
    refresh_if_stale: bool = False,
    source: Literal["snapshot", "live_draft"] = "snapshot",
    expected_binding: EvidenceBinding | None = None,
) -> dict[str, Any]:
    """Read one local snapshot page. Use live_draft for a bounded exact-page draft read with the existing CPM session."""
    with request_context():
        return _inspect_page_snapshot(page_identifier, sections, limit, refresh_if_stale, source, expected_binding)


def _inspect_page_snapshot(page_identifier, sections, limit, refresh_if_stale, source, expected_binding):
    allowed = {"meta", "tree", "components", "bindings", "bizflows"}
    try:
        if not isinstance(page_identifier, str) or not page_identifier.strip() or len(page_identifier) > MAX_QUERY_CHARS:
            raise SnapshotError("INVALID_ARGUMENT", "page_identifier 无效")
        page_identifier = page_identifier.strip()
        selected = sections or ["meta", "tree", "components", "bindings", "bizflows"]
        if not isinstance(selected, list) or not selected or any(item not in allowed for item in selected):
            raise SnapshotError("INVALID_SECTION", f"sections 仅支持: {', '.join(sorted(allowed))}")
        actual_limit = _bounded_limit(limit)
        config = load_cpm_config()
        bound = project_binding(cpm_config=config)
        bound.update(text_values({"app_id": config.app_id, "site_out_id": config.site_out_id}))
        if blocked := mismatch(expected_binding, bound, SCOPE_KEYS):
            return blocked
        if source == "live_draft":
            if refresh_if_stale:
                raise SnapshotError("INVALID_ARGUMENT", "live_draft 不接受 refresh_if_stale。")
            return _inspect_live_page(config, page_identifier, selected, actual_limit, expected_binding)
        config, manager, context = _prepare(refresh_if_stale, page_identifier, config=config)
        root = _snapshot_root(config)
        page_dir, meta = _resolve_page(root, page_identifier)
        is_exact = page_identifier in (meta["route"], meta["id"], meta["outId"])
        binding = _snapshot_page_binding(config, meta, is_exact)
        if blocked := mismatch(expected_binding, binding, PAGE_KEYS | CPM_KEYS):
            return blocked
        entries: list[dict[str, Any]] = []
        budget = MAX_TOTAL_INSPECT_CHARS

        def add_file(section: str, path: Path) -> None:
            nonlocal budget
            if budget <= 0 or len(entries) >= actual_limit or not path.is_file():
                return
            text, truncated = _read_utf8(path, 2_000_000, min(MAX_SECTION_CHARS, budget))
            budget -= len(text)
            entries.append({"section": section, "path": path.relative_to(root).as_posix(), "content": text, "truncated": truncated})

        if "meta" in selected:
            entries.append({"section": "meta", "path": f"{meta['dir']}/page-meta.json", "content": meta, "truncated": False})
        if "tree" in selected:
            add_file("tree", page_dir / "tree.md")
        if "components" in selected:
            add_file("components", page_dir / "components.json")
        if "bindings" in selected:
            add_file("bindings", page_dir / "bindings.md")
        if "bizflows" in selected:
            bizflows = page_dir / "bizflows"
            if bizflows.is_dir():
                for path in sorted(bizflows.rglob("*")):
                    if path.is_file():
                        add_file("bizflows", path)
                        if len(entries) >= actual_limit or budget <= 0:
                            break
        result = {**context, "ok": True, "page": meta, "sections": selected,
                  "identity_status": "exact" if is_exact else "candidate", "count": len(entries), "limit": actual_limit, "entries": entries}
        if binding:
            result["evidence_binding"] = binding
        return result
    except SnapshotError as exc:
        return _error_response(exc)
    except Exception as exc:
        return _error_response(SnapshotError("PAGE_INSPECTION_FAILED", str(exc)[:1000]))


def _snapshot_page_binding(config, meta, is_exact):
    source = meta.get("designSource") or {}
    if (not is_exact or source.get("version") != "draft" or not source.get("dataVersionId")
            or not source.get("appId") or not source.get("siteOutId")):
        return {}
    if ((config.app_id and source["appId"] != config.app_id)
            or (config.site_out_id and source["siteOutId"] != config.site_out_id)):
        return {}
    if not meta.get("id") or not meta.get("outId") or not meta.get("route"):
        return {}
    context = get_context(role="look")
    generation = context.refresh_generation if context is not None and context.managed and config.cache_scope == context.database_scope else None
    return {**project_binding(cpm_config=config), "source_kind": "cpm_snapshot", "artifact_role": "draft",
            **text_values({"app_id": source.get("appId"), "site_out_id": source.get("siteOutId"),
                           "data_version_id": source.get("dataVersionId"), "snapshot_generation": generation,
                           "page_id": meta.get("id"), "page_out_id": meta.get("outId"), "route": meta.get("route")})}


def _inspect_live_page(config, page_identifier, sections, limit, expected_binding):
    from .service import GxpReadonlyService
    from .evidence_binding import page_binding

    with request_context() as project:
        if (project is None or not project.managed or config.cache_scope != project.database_scope
                or not config.app_id or not config.site_out_id):
            raise SnapshotError("LIVE_PAGE_SCOPE_UNAVAILABLE", "即时草稿取证需要当前项目的数据库和应用、站点绑定。")
        config = load_cpm_config(database_config=project.database_configs["look"])
        service = GxpReadonlyService()
        base = {**service._scope(), "site_out_id": config.site_out_id, "app_id": config.app_id}
        if blocked := mismatch(expected_binding, base, SCOPE_KEYS | {"app_id", "site_out_id"}):
            return blocked
        pages = service.repository.resolve_pages(page_identifier, application_id=config.app_id)
        if len(pages) != 1:
            raise SnapshotError("PAGE_AMBIGUOUS" if pages else "PAGE_NOT_FOUND", "请传当前应用的唯一 Route、Id 或 OutId。")
        page = pages[0]
        binding = {**page_binding(base, page, source_kind="cpm_live_draft"), "artifact_role": "draft"}
        if blocked := mismatch(expected_binding, binding, PAGE_KEYS | {"artifact_role"}):
            return blocked
        result = CpmRefreshManager(config).read_live_page(binding["route"], limit=limit, actions="bizflows" in sections)
        if not result.get("ok"):
            code = result.get("error_code", "LIVE_PAGE_READ_FAILED")
            return {**_error_response(SnapshotError(str(code), "即时草稿证据未取得。可继续使用本地候选，或显式刷新 CPM 登录和快照。")),
                    "source": "cpm_live_draft", "runtime_verified": False}
        if ((result.get("appId"), result.get("siteOutId"), result.get("route")) != (binding["app_id"], binding["site_out_id"], binding["route"])
                or not isinstance(result.get("dataVersionId"), str) or not result["dataVersionId"]):
            raise SnapshotError("LIVE_PAGE_SCOPE_MISMATCH", "即时草稿返回的项目、站点或路由不匹配。")
        binding["data_version_id"] = result["dataVersionId"]
        if blocked := mismatch(expected_binding, binding, {"data_version_id"}):
            return blocked
        entries = []
        for section, key in (("components", "components"), ("bizflows", "actions"), ("bindings", "mainModel")):
            if section in sections:
                entries.append({"section": section, "content": result.get(key)})
        if "meta" in sections:
            entries.insert(0, {"section": "meta", "content": page})
        return {"source": "cpm_live_draft", "ok": True, "page": page, "sections": sections,
                "evidence_binding": binding, "entries": entries, "count": len(entries), "limit": limit,
                "runtime_verified": False, "identity_status": "exact", "evidence_scope": "live_draft_page_only",
                "coverage": {"components_complete": "components" in sections and result.get("component_count", 0) <= limit,
                             "actions_complete": "bizflows" in sections and result.get("action_count", 0) <= limit,
                             "unsupported_sections": ["tree"] if "tree" in sections else []}}


def _knowledge_path(root: Path, kind: str, name: str) -> Path:
    skill_root = _safe_child(root, "skills", "cpm-platform")
    if kind == "skill" and name in {"main", "cpm-platform"}:
        return _safe_child(skill_root, "SKILL.md")
    if kind == "component":
        if not name or any(char in name for char in ("/", "\\")) or name in {".", ".."}:
            raise SnapshotError("KNOWLEDGE_NOT_ALLOWED", "组件名称必须是单个文件名")
        components = _safe_child(skill_root, "references", "components")
        matches = [path for path in components.glob("*.md") if path.stem.casefold() == name.casefold()]
        if len(matches) == 1:
            return _safe_child(components, matches[0].name)
        raise SnapshotError("KNOWLEDGE_NOT_FOUND", f"未找到组件知识: {name}")
    if kind == "reference":
        allowed = {"data-resources", "flows", "interfaces", "languages", "menus"}
        if name not in allowed:
            raise SnapshotError("KNOWLEDGE_NOT_ALLOWED", f"reference 仅支持: {', '.join(sorted(allowed))}")
        return _safe_child(skill_root, "references", f"{name}.md")
    if kind == "element":
        normalized = name.replace("\\", "/")
        parts = normalized.split("/")
        if len(parts) != 2 or any(part in {"", ".", ".."} for part in parts):
            raise SnapshotError("KNOWLEDGE_NOT_ALLOWED", "element 名称必须是 <分类>/<元件名>")
        return _safe_child(skill_root, "references", "elements", parts[0], f"{parts[1]}.md")
    raise SnapshotError("KNOWLEDGE_NOT_ALLOWED", "kind 仅支持 skill、component、reference、element")


def _knowledge_catalog(root: Path, query: str, limit: int) -> dict[str, Any]:
    skill = _safe_child(root, "skills", "cpm-platform")
    topics = [("skill", "main", skill / "SKILL.md")]
    topics.extend(("reference", name, skill / "references" / f"{name}.md") for name in ("data-resources", "flows", "interfaces", "languages", "menus"))
    topics.extend(("component", path.stem, path) for path in sorted((skill / "references" / "components").glob("*.md")))
    topics.extend(("element", path.parent.name + "/" + path.stem, path) for path in sorted((skill / "references" / "elements").glob("*/*.md")))
    variable_query = any(term in query.casefold() for term in ("变量", "数组", "赋值", "variable", "array"))
    entries = []
    for kind, name, candidate in topics:
        if not candidate.is_file():
            continue
        path = _knowledge_path(root, kind, name)
        match = not query or query.casefold() in name.casefold()
        if variable_query and name in {"DataProcessing/SetVariable", "DataProcessing/SetVariableValue", "languages"}:
            match = True
        if match:
            entries.append({"kind": kind, "name": name, "path": path.relative_to(root).as_posix(), "next_call": {"kind": kind, "name": name}})
    return {"entries": entries[:limit], "matched_count": len(entries), "truncated": len(entries) > limit, "limit": limit, "execution_context_required": ["frontend_js_or_backend_csharp", "json_default_or_expression_or_variable_selector"]}


def get_cpm_knowledge(kind: str, name: str, max_chars: int = 12000, query: str = "", limit: int = 20) -> dict[str, Any]:
    """Read an allow-listed topic, or discover existing topics with kind='catalog', query and limit."""
    try:
        if not isinstance(kind, str) or not isinstance(name, str):
            raise SnapshotError("INVALID_ARGUMENT", "kind 和 name 必须是字符串")
        if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
            raise SnapshotError("INVALID_ARGUMENT", "max_chars 必须是正整数")
        actual_max = min(max_chars, MAX_KNOWLEDGE_CHARS)
        config, manager, context = _prepare(False)
        root = _snapshot_root(config)
        if kind == "catalog":
            if not isinstance(query, str) or len(query) > 200 or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
                raise SnapshotError("INVALID_ARGUMENT", "catalog query <=200 characters, limit=1..100")
            return {**context, "ok": True, "kind": kind, **_knowledge_catalog(root, query or ("" if name == "main" else name), limit)}
        path = _knowledge_path(root, kind, name)
        if not path.is_file():
            raise SnapshotError("KNOWLEDGE_NOT_FOUND", f"知识主题不存在: {kind}/{name}")
        content, truncated = _read_utf8(path, 2_000_000, actual_max)
        return {
            **context,
            "ok": True,
            "kind": kind,
            "name": name,
            "path": path.relative_to(root).as_posix(),
            "content": content,
            "truncated": truncated,
            "max_chars": actual_max,
        }
    except SnapshotError as exc:
        result = _error_response(exc)
        result["next_call"] = {"kind": "catalog", "name": "main", "query": "", "limit": 20}
        return result
    except Exception as exc:
        return _error_response(SnapshotError("KNOWLEDGE_READ_FAILED", str(exc)[:1000]))


def _error_response(exc: SnapshotError) -> dict[str, Any]:
    return {
        "source": "cpm_snapshot",
        "ok": False,
        "refreshed_at": None,
        "cli_version": None,
        "refresh_mode": None,
        "failures": [{"type": exc.code, "reason": str(exc)}],
        "error": {"code": exc.code, "message": str(exc)},
    }
