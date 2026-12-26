"""Exercise real Look resolution against a fixed, in-memory action catalog."""
from __future__ import annotations

import json
import sys
from pathlib import Path


def measure(source: Path) -> dict:
    # Always use this revision's corpus, including when measuring the older service.
    sys.path[:0] = [str(source.resolve() / "mcp"), str(Path(__file__).resolve().parents[1] / "tests")]
    from diagnostic_fixture import FixtureDatabase
    from gxp_core.service import GxpReadonlyService

    db = FixtureDatabase()
    db.actions.append({**db.actions[0], "ref_id": "second", "action_code": "ACTION02",
                       "action_name": "修订动作"})
    service = GxpReadonlyService(db)
    previous = {"anchors": [{"action_code": "ACTION02", "node_key": "old", "design_id": "D1"}]}
    results = []
    for name, text, status, codes, next_id in (
        ("explicit", "ACTION02", "unique", ["ACTION02"], "second"),
        ("unknown", "ACTION03", "not_found", [], None),
        ("field_only", "刚才字段说错了，member_id 要使用", "unique", ["ACTION02"], "second"),
        ("correction", "不是 ACTION02，是 ACTION01。", "unique", ["ACTION01"], "root"),
        ("negative_missing", "不是 ACTION02，是 ACTION03。", "not_found", [], None),
        ("partial", "ACTION02 和 ACTION03 两个动作都复核一下", "partial", ["ACTION02"], None),
        ("two_targets", "ACTION01 和 ACTION02 都检查", "ambiguous", ["ACTION01", "ACTION02"], None),
    ):
        reply = service.diagnose_codex_input(text, context=previous)
        observed = {"status": reply["action_resolution_status"],
                    "codes": sorted(row["action_code"] for row in reply["resolved_actions"]),
                    "next": reply.get("next_read", {}).get("arguments", {}).get("ref_id")}
        expected = {"status": status, "codes": codes, "next": next_id}
        if name in {"negative_missing", "partial"}:
            follow = service.diagnose_codex_input("再看看", context=reply["conversation_context"]["record"])
            observed["resumed_old_action"] = bool(follow.get("resolved_actions"))
            expected["resumed_old_action"] = False
        results.append({"id": name, "expected": expected, "observed": observed, "passed": observed == expected})
    return {"measurement": "service_routing_synthetic_catalog", "passed": sum(r["passed"] for r in results),
            "total": len(results), "results": results}


if __name__ == "__main__":
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1]
    print(json.dumps(measure(root)))
