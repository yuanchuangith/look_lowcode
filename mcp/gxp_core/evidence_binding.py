"""Non-secret identities for joining GXP evidence across tools."""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict, deque
from typing import Annotated, Literal, TypedDict

from pydantic import Field

from gxp_project_context import ProjectError, database_scope, get_context


class EvidenceBinding(TypedDict, total=False):
    database_scope: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    project_id: Annotated[str, Field(min_length=1, max_length=128)]
    environment: Annotated[str, Field(min_length=1, max_length=64)]
    profile_revision: Annotated[str, Field(min_length=1, max_length=128)]
    activation_id: Annotated[str, Field(min_length=1, max_length=128)]
    app_id: Annotated[str, Field(min_length=1, max_length=128)]
    site_out_id: Annotated[str, Field(min_length=1, max_length=128)]
    route: Annotated[str, Field(min_length=1, max_length=128)]
    page_id: Annotated[str, Field(min_length=1, max_length=128)]
    page_out_id: Annotated[str, Field(min_length=1, max_length=128)]
    source_kind: Literal["database_page", "database_design", "database_records", "cpm_snapshot", "cpm_live_draft"]
    artifact_role: Literal["published", "draft", "historical_published", "records"]
    data_version_id: Annotated[str, Field(min_length=1, max_length=128)]
    snapshot_generation: Annotated[str, Field(min_length=1, max_length=128)]
    action_ref_id: Annotated[str, Field(min_length=1, max_length=128)]
    design_id: Annotated[str, Field(min_length=1, max_length=128)]
    data_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    csharp_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    table: Annotated[str, Field(min_length=1, max_length=128)]
    record_scope_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    record_key_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


SCOPE_KEYS = {"database_scope", "project_id", "environment", "profile_revision", "activation_id"}
PAGE_KEYS = {"app_id", "site_out_id", "route", "page_id", "page_out_id"}
DESIGN_KEYS = {"design_id", "data_sha256", "csharp_sha256"}
RECORD_KEYS = {"table", "record_scope_sha256", "record_key_sha256"}
CPM_KEYS = {"artifact_role", "data_version_id", "snapshot_generation"}


def text_values(values):
    return {key: value for key, value in values.items() if isinstance(value, str) and value}


def project_binding(config=None, *, cpm_config=None):
    try:
        scope = database_scope(config) if config is not None else getattr(cpm_config, "cache_scope", "")
    except ProjectError:
        return {}
    result = text_values({"database_scope": scope})
    if not scope:
        return result
    context = get_context(role="look")
    if context is None or not context.managed or context.database_scope != scope:
        return result
    result.update(text_values({"project_id": context.project_id, "environment": context.environment,
        "profile_revision": context.profile_revision, "activation_id": context.activation_id}))
    result.update(text_values({"app_id": context.platform_binding.get("app_id"),
                               "site_out_id": context.platform_binding.get("site_out_id")}))
    return result


def page_binding(base, page, *, source_kind="database_page"):
    result = {**base, **text_values({"app_id": page.get("application_id"), "route": page.get("route"),
                                    "page_id": page.get("page_id"), "page_out_id": page.get("out_id")}),
              "source_kind": source_kind}
    if base.get("app_id") != result.get("app_id"):
        result.pop("site_out_id", None)
    return result


def mismatch(expected, actual, keys):
    if not expected:
        return None
    checked = keys.intersection(expected)
    mismatched = sorted(key for key in checked if key in actual and expected[key] != actual[key])
    unverified = sorted(checked - actual.keys())
    if not mismatched and not unverified:
        return None
    return {"ok": False, "status": "evidence_binding_mismatch", "error_code": "evidence_binding_mismatch",
            "mismatched_fields": mismatched, "unverified_fields": unverified,
            "next_step": "Re-read the target identity in the selected project and pass the current binding."}


def record_scope(table, filters):
    return hashlib.sha256(json.dumps([table, filters], sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def declared_record_key(table, filters, identity):
    fields = list(dict.fromkeys(field.strip().lower() for field in identity["key_fields"]))
    if len(fields) != len(identity["key_fields"]) or "" in fields:
        raise ValueError("record_identity requires unique, non-empty key fields")
    selected = []
    for field in fields:
        matching = [item for item in filters if item.get("field", "").strip().lower() == field]
        value = matching[0].get("value") if len(matching) == 1 else None
        if (value is None or type(value) not in {str, int, float, bool} or isinstance(value, str) and not value.strip()
                or matching[0].get("operator", "eq").lower() != "eq"):
            raise ValueError(f"record_identity key field {field} requires one non-empty equality filter")
        selected.append((field, value))
    digest = record_scope(table, [identity["entity_type"], sorted(selected)])
    return digest, fields, len(filters) == len(fields)


def _business_key(row, fields):
    values = {name.lower(): value for name, value in row.items()}
    if len(values) != len(row):
        return None
    key = []
    for field in fields:
        value = values.get(field)
        if (type(value) not in {str, int, float, bool} or isinstance(value, str) and not value.strip()
                or isinstance(value, float) and not math.isfinite(value)):
            return None
        key.append((type(value), value))
    return tuple(key)


def expected_record_keys(expected, columns):
    if not 1 <= len(expected) <= 500:
        raise ValueError("expected_keys needs 1..500 independent expected records")
    fields = [field.lower() for field in expected[0]]
    if not 1 <= len(fields) <= 8 or any(not field.strip() for field in fields):
        raise ValueError("expected_keys needs 1..8 business key fields")
    if columns and not set(fields).issubset(name.lower() for name in columns):
        raise ValueError("Include all expected_keys fields in columns")
    indices = defaultdict(deque)
    for index, row in enumerate(expected):
        key = _business_key(row, fields)
        if key is None or len(row) != len(fields):
            raise ValueError("expected_keys requires the same fields and non-empty scalar values in every key")
        indices[key].append(index)
    return fields, indices


def compare_record_keys(keys, result):
    """Compare multisets without returning duplicate business values or assuming row order."""
    fields, indices = keys
    rows = result["rows"]
    comparison = {"key_fields": fields, "status": "incomplete"}
    if result["truncated"] or result["row_count"] != len(rows):
        return comparison
    unexpected = []
    for index, row in enumerate(rows):
        key = _business_key(row, fields)
        if key is None:
            return comparison
        if indices.get(key):
            indices[key].popleft()
        else:
            unexpected.append(index)
    missing = sorted(index for bucket in indices.values() for index in bucket)
    return {**comparison, "status": "different" if missing or unexpected else "matched",
            "missing_expected_indices": missing, "unexpected_row_indices": unexpected}
