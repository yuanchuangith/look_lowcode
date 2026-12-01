from __future__ import annotations

import re
from typing import Any

from .handoff_store import HandoffError, environment_scope


_DIGESTS = ("data_sha256", "csharp_sha256")
_SHA256 = re.compile(r"[a-f0-9]{64}")


def _match(copy: dict[str, Any] | None, expected: dict[str, str] | None) -> bool | None:
    if not copy or not expected:
        return None
    if not all(_SHA256.fullmatch(str(copy.get(key, ""))) and _SHA256.fullmatch(str(expected.get(key, "")))
               for key in _DIGESTS):
        return None
    return all(copy[key] == expected[key] for key in _DIGESTS)


def verify_publication(ref_id: str, config: Any, receipt: dict[str, Any],
                       draft: dict[str, Any] | None, published: dict[str, Any] | None) -> dict[str, Any]:
    result = {
        "status": "unknown", "runtime_verified": False,
        "evidence_scope": "data_and_csharp_utf8_sha256",
        "draft_matches_saved": None, "published_matches_saved": None,
        "draft_matches_before": None, "published_matches_before": None,
    }
    if receipt.get("schema_version") != 1 or ref_id != receipt.get("ref_id"):
        return {**result, "reason": "action_or_receipt_mismatch"}
    try:
        scope = environment_scope(config)
    except HandoffError:
        return {**result, "reason": "environment_unavailable"}
    if scope != receipt.get("environment_scope"):
        return {**result, "reason": "environment_mismatch"}
    draft_same = _match(draft, receipt.get("saved"))
    published_same = _match(published, receipt.get("saved"))
    result.update(
        draft_matches_saved=draft_same, published_matches_saved=published_same,
        draft_matches_before=_match(draft, receipt.get("before")),
        published_matches_before=_match(published, receipt.get("before")),
        current_draft_design_matches_receipt=None if not draft else draft.get("design_id") == receipt.get("draft_design_id"),
    )
    if published_same is True:
        result["status"] = "published_expected"
    elif draft_same is True and (published_same is False or published is None):
        result["status"] = "pending_publish"
    elif draft_same is False and (published_same is False or published is None):
        result["status"] = "candidate_missing"
    else:
        result["reason"] = "copy_or_fingerprint_unavailable"
    return result
