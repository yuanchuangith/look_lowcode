from __future__ import annotations

import json
import re
from typing import Any

from .canvas import CanvasInspector, condition_ast, evaluate_condition_ast
from .repository import GxpRepository
from .source_hints import build_source_hints
from .conversation import anchor_identifiers, conversation_context
from .evidence_guidance import guidance


STACK_FRAME = re.compile(
    r"\bat\s+(?P<namespace>[A-Za-z_][\w.]*)\.(?P<method>[A-Za-z_]\w*)"
    r"\s*\([^)]*\).*?\bline\s+(?P<line>\d+)",
    re.IGNORECASE | re.DOTALL,
)
QUOTED_IDENTIFIER = re.compile(r"[\"']([A-Za-z0-9][A-Za-z0-9_-]{5,127})[\"']")
ACTION_TOKEN = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9_-]{5,127}\b")
TABLE_TOKEN = re.compile(r"\bgxp_[A-Za-z0-9_]+\b", re.IGNORECASE)
ACTION_CODE = re.compile(r"(?<![A-Za-z0-9_-])(?:[A-Za-z0-9]{8}|[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})(?![A-Za-z0-9_-])")
EXPLICIT_ACTION_ID = re.compile(
    r"(?:动作(?:编号|编码|\s*code)?|action[_ ]?code|ref[_ ]?id|调用)\s*[：:=#]?\s*"
    r"[`“'\" ]*([A-Za-z0-9][A-Za-z0-9_-]{5,127})", re.IGNORECASE,
)
EXPLICIT_ERROR_TEXT = re.compile(r"(?:报错|错误消息|异常信息|错误提示)\s*[：:]?\s*[“\"']([^”\"'\r\n]{6,80})[”\"']")
PAGE_OPERATIONS = ("申请", "修订", "变更", "废除", "审批", "新建", "编辑", "详情", "列表")
PAGE_SEMANTICS = re.compile(
    rf"(?:页面|流程|{'|'.join(PAGE_OPERATIONS)})"
)
PAGE_NAME_PATTERN = re.compile(
    rf"(?P<name>[\u4e00-\u9fffA-Za-z0-9_-]{{2,48}}?"
    rf"(?:(?:{'|'.join(PAGE_OPERATIONS)})(?:流程|页面)?|(?:流程|页面)))"
)
PAGE_SEGMENT_SPLIT = re.compile(r"[\n\r，,。；;！!？?、：:]+")
PAGE_LEADING_CUES = re.compile(
    r"^(?:(?:当前现象|期望规则|请|需要|麻烦|帮忙|先|再|然后|并|"
    r"同时|以及|还有|和|与|在|进入|打开|检查|查看|排查|定位|"
    r"确认|针对|这个|这些|对应|目标)[\s]*)+"
)
ACTION_NAME_PREFIX = re.compile(
    r"(?:公共动作|表单动作|动作)[：:\s]*[“\"']?"
    r"(?P<name>[\u4e00-\u9fffA-Za-z0-9_-]{2,80})",
    re.IGNORECASE,
)
ACTION_NAME_STOP = re.compile(
    r"(?:没有|应该|怎么|如何|出现|这个|是否|为什么|报错|异常|问题|失败|成功|查看|排查|"
    r"(?:都|一起|分别|再)(?:复核|检查)|都看)"
)


def action_name_queries(text: str, *, include_quoted: bool = True) -> list[str]:
    candidates: list[str] = []
    separated = re.sub(r"(?:和|与|以及)(?=(?:公共|表单)?动作)", "，", text or "")
    for match in ACTION_NAME_PREFIX.finditer(separated):
        candidate = ACTION_NAME_STOP.split(match.group("name"), maxsplit=1)[0].strip()
        if len(candidate) >= 2:
            candidates.append(candidate)
    if include_quoted:
        for quoted in re.findall(r"[“\"']([^”\"']{2,80})[”\"']", text or ""):
            candidate = ACTION_NAME_STOP.split(quoted, maxsplit=1)[0].strip()
            if len(candidate) >= 2:
                candidates.append(candidate)
    return list(dict.fromkeys(candidates))


def page_name_queries(text: str) -> list[str]:
    candidates: list[str] = []
    for raw_segment in PAGE_SEGMENT_SPLIT.split(text or ""):
        segment = PAGE_LEADING_CUES.sub("", raw_segment.strip())
        segment = re.sub(r"^(?:(?:必须|需要|要)得?\s*)?(?:等到|等完|等待)\s*(?:[A-Za-z0-9]{1,2}(?=岗位))?", "", segment)
        if not segment:
            continue
        for match in PAGE_NAME_PATTERN.finditer(segment):
            candidate = match.group("name").strip()
            if len(candidate) < 2:
                continue
            candidates.append(candidate)
            operation = next(
                (term for term in PAGE_OPERATIONS if candidate.endswith(term)),
                "",
            )
            if not operation:
                operation = next(
                    (
                        term
                        for term in PAGE_OPERATIONS
                        if candidate.endswith(f"{term}流程")
                        or candidate.endswith(f"{term}页面")
                    ),
                    "",
                )
            shorthand = re.match(
                rf"\s*[/／]\s*(?P<operation>{'|'.join(PAGE_OPERATIONS)})",
                segment[match.end() :],
            )
            if shorthand and operation:
                base = re.sub(r"(?:流程|页面)$", "", candidate)
                base = base[: -len(operation)]
                candidates.append(f"{base}{shorthand.group('operation')}")
    return list(dict.fromkeys(candidates))[:5]


def routing_text(text: str) -> str:
    text = re.sub(r"<skill\b[^>]*>.*?</skill>", " ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"\[([^\]\n]+)\]\([^\r\n)]*\)", lambda match: (
        " " if match[1].startswith("$") else match[1]
    ), text)
    text = re.sub(r"(?i)(?:[A-Z]:[\\/]|(?:https?|file|plugin|codex)://)[^\s`“”\"'|，。；<>]+", " ", text)
    return re.sub(r"(?i)\b(?:\.\.?[/\\])?(?:[A-Za-z0-9_.-]+[/\\])+[A-Za-z0-9_.-]+\.md\b", " ", text)


def action_identity_tokens(text: str) -> list[str]:
    explicit = EXPLICIT_ACTION_ID.findall(text)
    stripped = text.strip().strip("`")
    if ACTION_CODE.fullmatch(stripped) and not stripped.isdecimal():
        explicit.append(stripped)
    plausible = [token for token in ACTION_CODE.findall(text)
                 if not token.isdecimal() and (len(token) != 8 or not token.islower() or not token.isalpha())]
    return list(dict.fromkeys(explicit + plausible))


# Only routing syntax can exclude an identity. A negated business predicate
# after a target ("ACTION01 不是必填") does not exclude that target.
_TARGET_PREFIX = r"""\s*(?:(?:公共|表单)?动作(?:编号|编码)?|ref[_ ]?id)?[\s：:#=`“"']*"""
_NOT_TARGET = re.compile(r"(?:不是|并非|不要(?:再)?(?:查|看)|排除|之前(?:查的|看的|是)|原来(?:查的|是))" + _TARGET_PREFIX + "$", re.I)
_ONLY_TARGET = re.compile(r"(?:只(?:看|查|复核|检查)|改(?:查|看|成)|(?:说错了|写错了)[，,\s]*(?:是|应该是)?)" + _TARGET_PREFIX + "$", re.I)


def _partition_targets(text, candidates):
    """Retain a new requested list after an explicit scope change."""
    requested, excluded = [], []
    if not candidates:
        return requested, excluded
    if len(candidates) > 100:
        raise ValueError("Narrow the request to at most 100 explicit action references")
    pattern = re.compile("|".join(re.escape(item) for item in sorted(candidates, key=len, reverse=True)))
    for match in pattern.finditer(text):
        query = match.group()
        prefix = text[max(0, match.start() - 48):match.start()]
        if _ONLY_TARGET.search(prefix):
            excluded.extend(requested)
            requested.clear()
        if _NOT_TARGET.search(prefix):
            if query in requested:
                requested.remove(query)
            excluded.append(query)
        elif query not in requested:
            requested.append(query)
    return requested, [item for item in dict.fromkeys(excluded) if item not in requested]


def parse_dynamic_exception(text: str) -> dict[str, Any]:
    text = text or ""
    matches = list(STACK_FRAME.finditer(text))
    first_line = text.strip().splitlines()[0] if text.strip() else ""
    message = re.sub(r"^[\w.]+:\s*", "", first_line).strip()
    if not matches:
        return {"matched": False, "message": message}
    repeated_class_frames = []
    for candidate in matches:
        parts = candidate.group("namespace").split(".")
        if len(parts) >= 2 and parts[-1] == parts[-2]:
            repeated_class_frames.append(candidate)
    match = repeated_class_frames[-1] if repeated_class_frames else matches[-1]
    namespace = match.group("namespace")
    components = namespace.split(".")
    generated_class = components[-1]
    return {
        "matched": True,
        "message": message,
        "namespace": namespace,
        "generated_class": generated_class,
        "method": match.group("method"),
        "generated_csharp_line": int(match.group("line")),
    }


class DiagnosticEngine:
    def __init__(self, repository: GxpRepository, inspector: CanvasInspector):
        self.repository = repository
        self.inspector = inspector

    def _candidate_actions(self, generated_class: str) -> list[dict[str, Any]]:
        direct = self.repository.resolve_action(generated_class)
        if direct:
            return direct
        seen = {str(item.get("ref_id")) for item in direct}
        for item in self.repository.find_designs_by_generated_class(generated_class):
            ref_id = str(item.get("ref_id", ""))
            if not ref_id or ref_id in seen:
                continue
            metadata = item.get("metadata") or self.repository.action_metadata(ref_id)
            direct.append(metadata)
            seen.add(ref_id)
        return direct

    @staticmethod
    def _published_at(version: dict[str, Any]) -> str:
        return str(
            version.get("created_time")
            or version.get("modified_time")
            or ""
        )

    def _runtime_published_versions(
        self,
        ref_id: str,
        *,
        at_time: str | None,
        exact_at_time: bool,
    ) -> list[dict[str, Any]]:
        versions = [
            item
            for item in self.repository.get_design_versions(
                ref_id, include_deleted=True, include_content=True
            )
            if item.get("version") == "published"
        ]
        versions.sort(key=self._published_at, reverse=True)
        cutoff = at_time.replace("T", " ") if at_time else None
        if cutoff:
            versions = [
                item
                for item in versions
                if not self._published_at(item) or self._published_at(item) <= cutoff
            ]
            if exact_at_time:
                versions = versions[:1]
        for index, item in enumerate(versions):
            item["published_at"] = self._published_at(item)
            item["runtime_snapshot_role"] = (
                "runtime_snapshot_at_exception_time"
                if cutoff and index == 0
                else "current_runtime_copy"
                if not bool(item.get("is_deleted"))
                else "superseded_published_snapshot"
            )
            item["eligible_runtime_evidence"] = True
        return versions

    def _current_copy_sync(self, ref_id: str) -> dict[str, Any]:
        """Compare only the two active copies, independently of exception history."""
        current_versions = self.repository.get_design_versions(
            ref_id, include_deleted=False, include_content=True
        )
        current_published = next(
            (
                item
                for item in current_versions
                if item.get("version") == "published"
                and not bool(item.get("is_deleted"))
            ),
            None,
        )
        current_draft = next(
            (
                item
                for item in current_versions
                if item.get("version") == "draft"
                and not bool(item.get("is_deleted"))
            ),
            None,
        )
        if not current_published or not current_draft:
            return {
                "available": False,
                "reason": "Active published or draft copy is missing",
                "comparison_purpose": "detect_unpublished_changes",
                "runtime_copy": "published",
                "editable_copy": "draft",
                "draft_edits_affect_runtime": False,
            }
        try:
            data = self.inspector.compare(
                json.loads(str(current_published.get("data") or "{}")),
                json.loads(str(current_draft.get("data") or "{}")),
            )
        except json.JSONDecodeError as exc:
            return {
                "available": False,
                "reason": str(exc),
                "comparison_purpose": "detect_unpublished_changes",
                "runtime_copy": "published",
                "editable_copy": "draft",
                "draft_edits_affect_runtime": False,
            }
        csharp_same = (
            current_published.get("csharp_sha256")
            == current_draft.get("csharp_sha256")
        )
        has_unpublished_changes = not bool(data.get("same") and csharp_same)

        def summary(item: dict[str, Any], copy_role: str) -> dict[str, Any]:
            return {
                "design_id": item.get("design_id"),
                "version": item.get("version"),
                "created_time": item.get("created_time"),
                "modified_time": item.get("modified_time"),
                "data_sha256": item.get("data_sha256"),
                "csharp_sha256": item.get("csharp_sha256"),
                "copy_role": copy_role,
            }

        return {
            "available": True,
            "comparison_purpose": "detect_unpublished_changes",
            "sync_status": (
                "unpublished_draft_changes"
                if has_unpublished_changes
                else "synchronized"
            ),
            "sync_status_label": (
                "存在未发布草稿改动"
                if has_unpublished_changes
                else "已同步"
            ),
            "has_unpublished_changes": has_unpublished_changes,
            "data": data,
            "csharp_same": csharp_same,
            "runtime_copy": "published",
            "runtime_copy_label": "发布副本",
            "editable_copy": "draft",
            "draft_edits_affect_runtime": False,
            "current_published": summary(
                current_published, "runtime_published_copy"
            ),
            "current_draft": summary(current_draft, "editable_draft_copy"),
        }

    @staticmethod
    def _line_tokens(context: dict[str, Any]) -> list[str]:
        text = "\n".join(str(item.get("text", "")) for item in context.get("lines", []))
        quoted = QUOTED_IDENTIFIER.findall(text)
        generic = ACTION_TOKEN.findall(text) if not quoted else []
        ignored = {
            "Dictionary",
            "Exception",
            "CallPublicAction",
            "CallAction",
            "IsSuccess",
            "System",
            "String",
            "Object",
            "Params",
        }
        return [
            token
            for token in dict.fromkeys([*quoted, *generic])
            if token not in ignored and not token.startswith("gxp_")
        ][:12]

    def _called_action_history(
        self,
        called_actions: list[dict[str, Any]],
        *,
        message: str,
        at_time: str | None,
    ) -> list[dict[str, Any]]:
        results = []
        seen_ref_ids: set[str] = set()
        for action in called_actions:
            ref_id = str(action.get("ref_id", ""))
            if not ref_id or ref_id in seen_ref_ids:
                continue
            seen_ref_ids.add(ref_id)
            versions = self._runtime_published_versions(
                ref_id,
                at_time=at_time,
                exact_at_time=bool(at_time),
            )
            evidence = []
            seen_hashes: set[tuple[str, str]] = set()
            for version in versions:
                csharp = str(version.get("csharp_code", ""))
                data_text = str(version.get("data", ""))
                if message and message not in csharp and message not in data_text:
                    continue
                signature = (
                    str(version.get("data_sha256", "")),
                    str(version.get("csharp_sha256", "")),
                )
                if signature in seen_hashes:
                    continue
                seen_hashes.add(signature)
                try:
                    data = json.loads(data_text or "{}")
                except json.JSONDecodeError:
                    data = {}
                exception_nodes = self.inspector.inspect(data, terms=[message]) if message else []
                nearby_nodes = []
                for exception_node in exception_nodes:
                    index = int(exception_node.get("internal_index", 0))
                    group = str(exception_node.get("group_key", ""))
                    nearby_nodes.extend(
                        self.inspector.inspect(
                            data,
                            group=group,
                            start=max(0, index - 3),
                            end=index + 1,
                            include_params=False,
                        )
                    )
                predicate_nodes = [
                    node
                    for node in nearby_nodes
                    if (node.get("facts") or {}).get("filters")
                    or (node.get("facts") or {}).get("condition")
                ]
                contexts = self.inspector.search_csharp(csharp, [message], context=4)
                exception_blocks = [
                    self.inspector.inspect_control_flow(
                        data,
                        group=str(node.get("group_key", "")),
                        node_key=str(node.get("node_key", "")),
                        scope="auto",
                        include_relations=False,
                        render="tree_text",
                    )
                    for node in exception_nodes[:10]
                ]
                evidence.append(
                    {
                        "design_id": version.get("design_id"),
                        "version": version.get("version"),
                        "published_at": version.get("published_at"),
                        "runtime_snapshot_role": version.get("runtime_snapshot_role"),
                        "is_deleted": bool(version.get("is_deleted")),
                        "modified_time": version.get("modified_time"),
                        "data_sha256": version.get("data_sha256"),
                        "csharp_sha256": version.get("csharp_sha256"),
                        "exception_nodes": exception_nodes,
                        "exception_control_flow_blocks": exception_blocks,
                        "predicate_nodes_before_exception": predicate_nodes,
                        "generated_csharp_matches": contexts,
                    }
                )
            evidence.sort(
                key=lambda item: (
                    not bool(item.get("is_deleted")),
                    str(item.get("modified_time", "")),
                ),
                reverse=True,
            )
            results.append(
                {
                    "action": action,
                    "exception_history": evidence[:10],
                    "history_count_after_deduplication": len(evidence),
                }
            )
        return results

    def trace_dynamic_exception(
        self,
        text: str,
        *,
        at_time: str | None = None,
        context_lines: int = 4,
    ) -> dict[str, Any]:
        parsed = parse_dynamic_exception(text)
        if not parsed.get("matched"):
            return {
                "parsed": parsed,
                "error": "No generated C# stack frame with a line number was found",
            }
        generated_class = str(parsed["generated_class"])
        line_number = int(parsed["generated_csharp_line"])
        message = str(parsed.get("message", ""))
        actions = self._candidate_actions(generated_class)
        action_results: list[dict[str, Any]] = []
        for action in actions:
            ref_id = str(action.get("ref_id", ""))
            if not ref_id:
                continue
            versions = self._runtime_published_versions(
                ref_id,
                at_time=at_time,
                exact_at_time=bool(at_time),
            )
            version_results = []
            all_resolved_calls: list[dict[str, Any]] = []
            for version in versions:
                csharp = str(version.get("csharp_code", ""))
                context = self.inspector.csharp_context(
                    csharp, line_number, context=context_lines
                )
                if not context.get("lines"):
                    continue
                target_text = next(
                    (
                        str(item.get("text", ""))
                        for item in context["lines"]
                        if item.get("target")
                    ),
                    "",
                )
                tokens = self._line_tokens(context)
                resolved_calls = self.repository.resolve_actions(tokens)
                all_resolved_calls.extend(resolved_calls)
                try:
                    data = json.loads(str(version.get("data", "{}")))
                except json.JSONDecodeError:
                    data = {}
                call_codes = {
                    str(item.get("action_code", ""))
                    for item in resolved_calls
                    if item.get("action_code")
                }
                call_ids = {
                    str(item.get("ref_id", ""))
                    for item in resolved_calls
                    if item.get("ref_id")
                }
                canvas_nodes = []
                for node in self.inspector.inspect(data):
                    called = (node.get("facts") or {}).get("called_action") or {}
                    if (
                        str(called.get("code", "")) in call_codes
                        or str(called.get("id", "")) in call_ids
                    ):
                        canvas_nodes.append(node)
                score = 0
                if generated_class in csharp:
                    score += 2
                if message and message in csharp:
                    score += 5
                if resolved_calls:
                    score += 4
                if canvas_nodes:
                    score += 4
                if target_text:
                    score += 1
                if not bool(version.get("is_deleted")):
                    score += 2
                version_results.append(
                    {
                        "design_id": version.get("design_id"),
                        "version": version.get("version"),
                        "published_at": version.get("published_at"),
                        "runtime_snapshot_role": version.get("runtime_snapshot_role"),
                        "eligible_runtime_evidence": True,
                        "is_deleted": bool(version.get("is_deleted")),
                        "modified_time": version.get("modified_time"),
                        "data_sha256": version.get("data_sha256"),
                        "csharp_sha256": version.get("csharp_sha256"),
                        "generated_csharp": context,
                        "resolved_called_actions": resolved_calls,
                        "matching_canvas_nodes": canvas_nodes,
                        "matching_control_flow_blocks": [
                            self.inspector.inspect_control_flow(
                                data,
                                group=str(node.get("group_key", "")),
                                node_key=str(node.get("node_key", "")),
                                scope="auto",
                                include_relations=False,
                                render="tree_text",
                            )
                            for node in canvas_nodes[:10]
                        ],
                        "exception_text_present": bool(message and message in csharp),
                        "evidence_score": score,
                    }
                )
            version_results.sort(
                key=lambda item: (item.get("evidence_score", 0), str(item.get("modified_time", ""))),
                reverse=True,
            )
            # This comparison must not reuse `versions`: with at_time those are
            # historical runtime snapshots, not the current published copy.
            current_compare = self._current_copy_sync(ref_id)
            action_results.append(
                {
                    "action": action,
                    "runtime_published_candidates": version_results,
                    "candidate_versions": version_results,
                    "called_action_exception_history": self._called_action_history(
                        all_resolved_calls,
                        message=message,
                        at_time=at_time,
                    ),
                    "current_copy_sync": current_compare,
                    "current_published_vs_draft": current_compare,
                }
            )
        result = {
            "parsed": parsed,
            "at_time": at_time,
            "actions": action_results,
            "selection_rule": (
                "Only published snapshots are runtime candidates. When an exception time is "
                "supplied, select the latest published snapshot at or before that time. "
                "The editable draft is comparison-only and never runtime evidence."
            ),
            "draft_edits_affect_runtime": False,
        }
        hint_action = action_results[0].get("action") if len(action_results) == 1 else None
        hint_design = None
        hint_nodes: list[dict[str, Any]] = []
        if len(action_results) == 1:
            candidates = action_results[0].get("runtime_published_candidates") or []
            if candidates:
                candidate = candidates[0]
                hint_design = {
                    "design_id": candidate.get("design_id"),
                    "version": candidate.get("version"),
                }
                hint_nodes = list(candidate.get("matching_canvas_nodes") or [])[:20]
        result["source_hints"] = build_source_hints(
            action=hint_action,
            design=hint_design,
            nodes=hint_nodes,
            text=text,
        )
        return result

    def diagnose_codex_input(self, text: str, *, at_time: str | None = None, context: dict[str, Any] | None = None) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise ValueError("Codex input cannot be empty")
        context_state = conversation_context(context, text)
        parsed = parse_dynamic_exception(text)
        if parsed.get("matched"):
            diagnosis = self.trace_dynamic_exception(text, at_time=at_time)
            return {
                "input_kind": "dynamic_exception",
                "diagnosis": diagnosis,
                "source_hints": diagnosis.get("source_hints", build_source_hints(text=text)),
                "next_tools": [
                    "inspect_action",
                    "get_records",
                    "evaluate_node_predicate",
                ],
            }
        query_text = routing_text(text)
        identifiers = action_identity_tokens(query_text)
        include_quoted = not identifiers and not EXPLICIT_ERROR_TEXT.search(query_text)
        names = [name for name in action_name_queries(query_text, include_quoted=include_quoted)
                 if not any(name.removeprefix("编号").removeprefix("编码").startswith(token) for token in identifiers)
                 and name not in {"编号", "编码", "code"}]
        requested, excluded = _partition_targets(query_text, identifiers + names)
        # "公共动作 X，调用 Y 后失败" describes a caller for a specific failed
        # call. Do not infer a second requested target from this context alone.
        caller_names = [name for name in names if name in requested and identifiers
                        and re.search(re.escape(name) + r"[，,\s]+调用\s*[\w-]+\s*[后时](?:失败|报错|异常)", query_text)]
        requested = [name for name in requested if name not in caller_names]
        tokens = [item for item in requested if item in identifiers][:30]
        rows = self.repository.resolve_actions(tokens) if tokens else []
        token_matches = [
            {
                "query": token,
                "matches": [
                    item
                    for item in rows
                    if token
                    in {
                        str(item.get("ref_id", "")),
                        str(item.get("action_code", "")),
                    }
                ],
            }
            for token in tokens
        ]
        ambiguous_tokens = [
            item["query"] for item in token_matches if len(item["matches"]) > 1
        ]
        matches = {item["query"]: item["matches"] for item in token_matches}
        for item in rows:
            if item.get("action_name") in names and item["action_name"] in requested:
                matches.setdefault(item["action_name"], []).append(item)
        name_queries = [name for name in names if name in requested and name not in matches][:5]
        for query in name_queries:
            hits = self.repository.search_actions(query, limit=20)
            matches[query] = [{**item, "matched_query": query} for item in hits if item.get("ref_id")]
        actions = [item for hits in matches.values() for item in hits]
        reused_context = False
        page_queries = page_name_queries(query_text) if not actions and not excluded and PAGE_SEMANTICS.search(query_text) else []
        if not requested and not excluded and not page_queries:
            requested = anchor_identifiers(context_state)
            for anchor in requested:
                matches[anchor] = self.repository.resolve_action(anchor)
                actions.extend(matches[anchor])
            reused_context = bool(actions)
        by_ref = {}
        for action in actions:
            if action.get("ref_id"):
                by_ref.setdefault(action["ref_id"], action)
        actions = list(by_ref.values())
        unresolved = [query for query in requested if not matches.get(query)]
        uncertain = [query for query in requested if matches.get(query) and (
            len(matches[query]) != 1 or not matches[query][0].get("ref_id")
            or (query in name_queries and query not in {
                matches[query][0].get(key) for key in ("action_name", "action_code", "ref_id")
            })
        )]
        complete = bool(requested and not unresolved and not uncertain)
        status = ("not_found" if not actions else "partial" if unresolved else
                  "ambiguous" if uncertain or len(actions) > 1 else "unique")
        page_candidates = []
        seen_pages: set[str] = set()
        if not actions and hasattr(self.repository, "search_pages"):
            for query in page_queries:
                for item in self.repository.search_pages(query, limit=5):
                    page_key = str(
                        item.get("page_id") or item.get("route") or item.get("out_id") or ""
                    )
                    if not page_key or page_key in seen_pages:
                        continue
                    item["matched_query"] = query
                    page_candidates.append(item)
                    seen_pages.add(page_key)
            page_candidates = page_candidates[:10]
        tables = list(dict.fromkeys(TABLE_TOKEN.findall(query_text)))[:20]
        design_text_matches = []
        design_text_status = "not_searched"
        error_match = EXPLICIT_ERROR_TEXT.search(query_text)
        if error_match and not actions and not page_candidates:
            try:
                design_text_matches = self.repository.search_design_text(
                    error_match[1], max_rows=20
                )
                design_text_status = "searched"
            except Exception:
                design_text_status = "unavailable"
        result = {
            "input_kind": "natural_language",
            "resolved_actions": actions,
            "requested_targets": requested,
            "excluded_targets": excluded,
            "caller_context_names": caller_names,
            "unresolved_targets": unresolved,
            "ambiguous_targets": uncertain,
            "resolution_complete": complete,
            "mentioned_tables": tables,
            "design_text_matches": design_text_matches,
            "design_text_search_status": design_text_status,
            "recognized_action_tokens": tokens,
            "action_token_matches": token_matches,
            "ambiguous_action_tokens": ambiguous_tokens,
            "recognized_action_name_queries": name_queries,
            "recognized_page_queries": page_queries,
            "page_candidates": page_candidates,
            "page_resolution_status": (
                "not_applicable"
                if not page_queries
                else "not_found"
                if not page_candidates
                else "unique"
                if len(page_candidates) == 1
                else "candidates"
            ),
            "action_resolution_status": status,
            "requires_action_selection": status in {"partial", "ambiguous"},
            "next_tools": [
                "inspect_action"
                if status == "unique"
                else "list_page_actions"
                if page_candidates
                else "resolve_action",
                "describe_table" if tables else "get_design_versions",
                "readonly_sql only when structured tools are insufficient",
            ],
            "page_next_step": (
                "Select one page Route/Id/OutId, then call list_page_actions to locate its "
                "form/subform actions."
                if page_candidates
                else ""
            ),
        }
        result["source_hints"] = build_source_hints(
            action=actions[0] if status == "unique" else None,
            text=text,
        )
        if unresolved or uncertain:
            result.update(guidance("target_resolution_incomplete", "action_identity",
                                   can_continue=("independently_resolved_targets",),
                                   stop_reason="resolve_missing_or_ambiguous_targets"))
        if status == "unique":
            result["next_read"] = {"tool": "get_design_versions", "arguments": {"ref_id": actions[0]["ref_id"]}}
        if context_state is not None:
            record = context_state["record"]
            explicit_target = requested or excluded or page_queries
            if not reused_context and explicit_target and (record.get("anchors") or record.get("findings")):
                # The record is passed back on the next follow-up. Keep an old node/design
                # only for the same action; never carry it across an explicit target change.
                old_anchors = record.get("anchors", [])
                record["anchors"] = []
                if status == "unique":
                    action = actions[0]
                    identity = {key: action[key] for key in ("ref_id", "action_code") if action.get(key)}
                    for anchor in old_anchors:
                        key = "ref_id" if anchor.get("ref_id") else "action_code"
                        if key in identity and anchor.get(key) == identity[key]:
                            record["anchors"].append(anchor)
                if not record["anchors"] or len(record["anchors"]) != len(old_anchors):
                    record.pop("findings", None)
                if status == "unique" and not record["anchors"]:
                    record["anchors"] = [identity]
            result["conversation_context"] = context_state
            result["context_anchor_reused"] = reused_context
            if status == "unique" and context_state["refresh_required"]:
                result["next_tools"] = ["compare_designs", "inspect_action"]
                result["recheck_target"] = {"ref_id": actions[0].get("ref_id"), "use_current_design": True, "reuse_old_canvas_lines": False}
        return result

    def evaluate_node_predicate(
        self,
        *,
        ref_id: str,
        group: str,
        node_key: str,
        record: dict[str, Any],
        version: str = "published",
    ) -> dict[str, Any]:
        design = self.repository.load_design(ref_id, version=version)
        nodes = self.inspector.inspect(
            design["data_json"], group=group, node_key=node_key, include_params=True
        )
        if not nodes:
            raise ValueError("The requested group/node was not found")
        node = nodes[0]
        filters = (node.get("facts") or {}).get("filters") or []
        params = node.get("paramsValue") or {}
        input_params = params.get("inputParams") or {}
        ast = (node.get("facts") or {}).get("condition_ast")
        if not ast:
            where = (
                (input_params.get("selectDataConfig") or {}).get("whereConditions")
                or input_params.get("whereConditions")
                or {}
            )
            ast = condition_ast(
                where,
                source_path="paramsValue.inputParams.whereConditions",
            )
        ast_evaluation = evaluate_condition_ast(ast, record)

        def predicate_pairs(
            ast_node: dict[str, Any] | None,
            evaluation_node: dict[str, Any] | None,
        ) -> list[tuple[dict[str, Any], dict[str, Any]]]:
            if not ast_node:
                return []
            if ast_node.get("type") == "predicate":
                return [(ast_node, evaluation_node or {})]
            pairs = []
            eval_children = (evaluation_node or {}).get("children", []) or []
            for index, child in enumerate(ast_node.get("children", []) or []):
                child_eval = eval_children[index] if index < len(eval_children) else {}
                pairs.extend(predicate_pairs(child, child_eval))
            return pairs

        evaluations = []
        for index, (predicate, evaluation) in enumerate(predicate_pairs(ast, ast_evaluation)):
            legacy = filters[index] if index < len(filters) else {}
            result = evaluation.get("result", "unknown")
            evaluations.append(
                {
                    **legacy,
                    "condition_ast": predicate,
                    "record_value": evaluation.get("left_value"),
                    "literal_resolved": bool(evaluation.get("right_resolved")),
                    "matched": True if result == "true" else False if result == "false" else None,
                    "tri_state": result,
                    "unresolved_inputs": evaluation.get("unresolved_inputs", []),
                }
            )
        definite = [item["matched"] for item in evaluations if item["matched"] is not None]
        match = ast_evaluation.get("result", "unknown")
        return {
            "action": design.get("metadata"),
            "version": version,
            "node": node,
            "evaluations": evaluations,
            "all_definite_filters_match": all(definite) if definite else None,
            "condition_ast": ast,
            "tri_state_result": match,
            "coverage_status": "partial" if match == "unknown" else "complete_in_scope",
            "coverage_scope": "supplied_predicate_inputs",
            "counterevidence": [{"fact": "predicate_false_for_supplied_inputs", "node_key": node_key}]
                               if match == "false" else [],
            **(guidance("predicate_unresolved", "predicate_result") if match == "unknown" else {"evidence_gaps": []}),
            "unresolved_inputs": ast_evaluation.get("unresolved_inputs", []),
            "note": "Static three-state evaluation only; expressions and missing inputs remain unknown.",
        }
