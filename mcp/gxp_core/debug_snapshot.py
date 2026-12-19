"""Collect development-only execution inputs within one read-only DB snapshot."""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json

from gxp_project_context import assert_active, request_context
from .db import DatabaseExecutionError
from .evidence_binding import DESIGN_KEYS, SCOPE_KEYS, mismatch
from .repository import GxpRepository, _text
from .service import GxpReadonlyService
from .source_lex import LexedSource, string_value


class SnapshotError(ValueError):
    """A safe, value-free rejection suitable for the local tools."""


class _SnapshotDatabase:
    """Reuse the same transaction for repository metadata and business reads."""

    def __init__(self, session):
        self.active = session

    def session(self, **options):
        return nullcontext(self.active)


def _read_action(repo, session, scope, request):
    identifier = request.get("identifier")
    role = request.get("role", "published")
    purpose = request.get("purpose", "entry")
    if not isinstance(identifier, str) or not identifier.strip() or len(identifier) > 128:
        raise SnapshotError("请指定精确动作编号或 RefId。")
    if role not in {"draft", "published"} or purpose not in {"entry", "public", "page", "upstream"}:
        raise SnapshotError("请指定动作副本和联调用途。")
    matches = repo.resolve_actions([identifier], include_form_names=False)
    if len(matches) != 1 or identifier not in (matches[0]["ref_id"], matches[0]["action_code"]):
        raise SnapshotError("动作不存在或编号不唯一，请改用精确 RefId。")
    action = matches[0]
    if action.get("application_id") and action["application_id"] != scope.get("app_id"):
        raise SnapshotError("动作不属于当前应用。")
    if purpose == "public" and action["action_type"] != "public":
        raise SnapshotError("公共动作依赖并非公共动作。")
    columns = repo._columns("cpm_bizflows_design", session)
    js = repo._pick(columns, "js_code", "jsCode", required=True)
    repo._pick(columns, "csharp_code", "csharpCode", required=True)
    fields, names = repo._design_select(include_content=True)
    sql = (f"SELECT {fields}, `{js}` AS js_code FROM `cpm_bizflows_design` "
           f"WHERE `{names['ref_id']}`=%s AND `{names['is_deleted']}`=0 "
           f"AND (COALESCE(`{names['is_publish']}`,0)<>0)=%s LIMIT 2")
    rows, multiple = session.query(sql, (action["ref_id"], int(role == "published")), max_rows=2)
    if multiple or len(rows) != 1 or not rows[0].get("design_id"):
        raise SnapshotError("当前动作副本缺失或不唯一，不能自动选择版本。")
    row = repo._design_row(rows[0], include_content=True)
    js_code = _text(rows[0]["js_code"])
    result = {key:row.get(key) for key in ("ref_id", "design_id", "modified_time", "data_sha256",
                                           "csharp_sha256", "csharp_code")}
    result.update(role=role, purpose=purpose, code=action["action_code"], action_type=action["action_type"],
                  page_id=action.get("page_id"), name=action.get("action_name"), js_code=js_code,
                  js_sha256=hashlib.sha256(js_code.encode("utf-8")).hexdigest())
    binding = {**scope, **result, "artifact_role":role, "action_ref_id":result["ref_id"]}
    if mismatch(request.get("expected_binding"), binding,
                SCOPE_KEYS | DESIGN_KEYS | {"artifact_role", "action_ref_id", "app_id", "site_out_id", "js_sha256"}):
        raise SnapshotError("动作绑定已变化，请重新读取联调版本。")
    result["design"] = json.loads(row["data"])
    if not isinstance(result["design"], dict) or not isinstance(result["design"].get("actionData"), list):
        raise SnapshotError("动作画布不是有效的分组设计。")
    return result


def _compiled_public_roles(code):
    # Generated C# pins the platform flag in InvokeDynamicMethod's third
    # argument. The caller's draft/published role is not that flag.
    tokens = LexedSource(code, language="csharp").tokens
    roles = {}
    for i, token in enumerate(tokens):
        if token.value != "InvokeDynamicMethod" or i < 2 or i + 7 >= len(tokens):
            continue
        if tokens[i-2].value != "_service" or tokens[i-1].value != ".":
            continue
        args = tokens[i+1:i+8]
        if (args[1].kind == "string" and args[3].kind == "string" and string_value(args[3]) == "main"
                and [args[j].value for j in (0,2,4,6)] == ["(", ",", ",", ","]
                and args[5].value in {"true", "false"}):
            roles.setdefault(string_value(args[1]), set()).add(
                "published" if args[5].value == "true" else "draft")
    return roles


def _dependencies(items, read, platform_is_publish):
    loaded = {(item["ref_id"], item["role"]):item for item in items}
    if len(loaded) != len(items):
        raise SnapshotError("同一副本只能指定一次。")
    overrides = {a["ref_id"]:a["role"] for a in items if a["purpose"] == "public"}
    if len(overrides) != sum(a["purpose"] == "public" for a in items):
        raise SnapshotError("同一个公共动作不能显式指定两个联调版本。")
    platform = {True:"published", False:"draft", None:None}[platform_is_publish]
    used, edges, gaps = {}, [], []
    # items is a bounded work list; read each proven external version once.
    for item in items:
        roles = None
        groups = item["design"]["actionData"]
        keys = {group.get("key") for group in groups}
        for group in groups:
            for node in group.get("data") or []:
                kind = node.get("elementKey")
                if kind not in {"CallAction", "CallPublicAction"}:
                    continue
                params = (node.get("paramsValue") or {}).get("inputParams") or {}
                target = params.get("actionName") or {}
                key = target.get("id" if kind == "CallPublicAction" else "value") if isinstance(target, dict) else None
                location = {"ref_id":item["ref_id"], "design_id":item["design_id"],
                            "group_key":group.get("key"), "node_key":node.get("key")}
                if kind == "CallAction":
                    if not isinstance(key, str) or key not in keys:
                        gaps.append({**location, "reason":"local_group_unresolved"})
                    continue
                if not isinstance(key, str) or not key:
                    gaps.append({**location, "reason":"public_identity_unresolved"})
                    continue
                role = overrides.get(key)
                if not role and group.get("actionType") == "csharp":
                    if roles is None:
                        roles = _compiled_public_roles(item["csharp_code"])
                    choices = roles.get(key, set())
                    role = next(iter(choices)) if len(choices) == 1 else None
                elif not role and group.get("actionType") == "js":
                    role = platform
                if not role or used.setdefault(key, role) != role:
                    gaps.append({**location, "reason":"public_version_unresolved", "target_ref_id":key})
                    continue
                if (key, role) not in loaded:
                    if len(items) >= 24:
                        raise SnapshotError("联调依赖超出 24 个副本，不能保证完整性。")
                    dependency = read({"identifier":key, "role":role, "purpose":"public"})
                    loaded[key, role] = dependency
                    items.append(dependency)
                dependency = loaded[key, role]
                if dependency["ref_id"] != key or dependency["action_type"] != "public":
                    raise SnapshotError("公共调用的 RefId 与实际动作不一致。")
                edges.append({**location, "target_ref_id":key, "role":role,
                              "target_design_id":dependency["design_id"], "explicit":key in overrides})
    return edges, gaps


def load_debug_snapshot(actions, samples=(), *, platform_is_publish=None):
    """Internal collector. Only a delivery receipt may cross the MCP boundary."""
    with request_context() as context:
        service = GxpReadonlyService()
        scope = service._scope()
        if not scope.get("database_scope") or scope.get("environment") != "development":
            raise SnapshotError("真实调试样本仅支持已绑定的开发环境。")
        if not 1 <= len(actions) <= 24:
            raise SnapshotError("请指定 1 到 24 个精确的动作副本。")
        try:
            with service.database.session(timeout_ms=5000, consistent_snapshot=True) as session:
                repo = GxpRepository(_SnapshotDatabase(session))
                def read(action):
                    return _read_action(repo, session, scope, action)

                items = [read(action) for action in actions]
                edges, gaps = _dependencies(items, read, platform_is_publish)
                tables = {}
                if samples and not gaps:
                    from .debug_samples import collect_samples
                    tables = collect_samples(repo, samples)
        except DatabaseExecutionError:
            raise SnapshotError("只读调试快照查询未完成。请核对来源、权限和查询范围。") from None
        assert_active(context)
        return {"scope":scope, "actions":items, "dependencies":edges, "tables":tables,
                "gaps":gaps, "complete":not gaps}
