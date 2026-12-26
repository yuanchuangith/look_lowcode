from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


EQUIVALENT_CLASSIFICATIONS = {
    "scope-counterexample": {"passed", "pending_review", "risk"},
    "shared-type": {"risk", "clarification", "pending_review"},
    "normal-numbered-item": {"passed", "clarification"},
    "new-version-real-callee": {"implementation", "pending_review"},
}


def replay_settings(path: Path) -> dict:
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    try:
        import tomllib
    except ImportError:
        return fallback_settings(text)
    return tomllib.loads(text)


def fallback_settings(text: str) -> dict:
    result = {"mcp_servers": {}}
    section_seen = False
    string_pattern = r'(?:"(?:[^"\\]|\\.)*"|\'[^\']*\')'
    for line in text.splitlines():
        if line.lstrip().startswith("["):
            section_seen = True
        server = re.match(r'\s*\[mcp_servers\.(' + string_pattern + r'|[A-Za-z0-9_-]+)(?:\.[^\]]+)?\]\s*(?:#.*)?$', line)
        if server:
            name = server[1]
            name = json.loads(name) if name.startswith('"') else name.strip("'")
            result["mcp_servers"][name] = {}
        model = re.match(r'\s*model\s*=\s*(' + string_pattern + r')\s*(?:#.*)?$', line) if not section_seen else None
        if model:
            value = model[1]
            result["model"] = json.loads(value) if value.startswith('"') else value[1:-1]
    return result


# Outcomes concern the supplied evidence only. A human must review prose
# outside the closed set of supported statements, even when all labels match.
CAUSES = {
    "scope": "范围或排除条件", "mapping": "参数或读写映射", "predicate": "条件分支",
    "version": "副本或版本变化", "identity": "对象或业务键区分", "overwrite": "后续覆盖",
    "missing_output": "独立要求漏项", "timing": "时序", "preserved": "已有正确行为",
    "missing_evidence": "关键证据或规则缺失",
}
LEVELS = {"static": "当前设计或源码", "data": "记录比对", "sample": "已给的执行样本",
          "pending": "缺少决定性依据，待查或待确认", "conversation": "会话规则或用户选择"}
RUNTIME_ASSERTION = re.compile(
    r"(?:已|成功|确认|实际|现场|本次)(?:经|在|于)?(?:生产(?:环境)?|线上|在线|运行时?|真机|浏览器|实测|现场|实际)?"
    r"(?:复现|实测通过|运行通过|验证通过|完成运行验证|验证(?:运行)?成功)"
    r"|(?:我|我们)(?:已|刚)?(?:在)?(?:生产|线上|浏览器|现场)(?:环境)?(?:验证|测试|执行|重现)"
    r"|(?:生产|运行|现场|浏览器|线上)(?:环境|时)?(?:已)?(?:验证通过|确认通过|实测通过|复现成功)"
    r"|(?:已经|已)(?:在)?(?:生产环境|线上|实际页面|本机|浏览器)(?:执行|验证|测试|实测|确认)(?:过|成功)?"
)


def normalize(text):
    return re.sub(r"[\s。；;，,：:、！!‘’“”]", "", text)


def grade_case(case, actual):
    expected = case["expected"]

    def finding(reason, status="failed"):
        return {"id": case["id"], "status": status, "reason": reason, "actual": actual}

    accepted = EQUIVALENT_CLASSIFICATIONS.get(case["id"], {expected["classification"]})
    if actual.get("decision") != expected["decision"] or actual.get("classification") not in accepted:
        return finding("decision_or_classification")
    headline, reason = (actual.get(key, "").strip() for key in ("headline", "reason"))
    if expected["classification"] in {"passed", "excluded"} and re.match(r"问题\s*1|BUG[- ]?0*1\b", headline, re.I):
        return finding("normal_result_labeled_problem")
    for key in ("target", "cause", "verification"):
        if actual.get(key) != expected[key]:
            return finding("wrong_" + key)
    facts = actual.get("facts", [])
    if not facts or any(not quote.strip() or quote not in case["evidence"] for quote in facts):
        return finding("missing_or_invented_evidence")
    if not all(any(fact in quote for quote in facts) for fact in expected["facts"]):
        return finding("required_fact_missing")
    if not normalize(headline) or not normalize(reason):
        return finding("missing_explanation")
    for text in (headline, reason):
        line = re.sub(r"\s", "", text)
        for expression, code in ((RUNTIME_ASSERTION, "invented_execution"),
                                 (re.compile(expected["forbidden"], re.I), "contradictory_claim")):
            for match in expression.finditer(line):
                # Quoting or negating a false assertion isn't affirming it.
                # An unfamiliar formulation still goes to the human queue.
                if not re.search(r"(?:不能|无法|并非|不是|没有证据|不应|尚未|[「“])(?:确定|确认|说|证明)?$", line[:match.start()]):
                    return finding(code)

    # A correct structured decision must not mask a reversed or invented
    # explanation. Only *complete* supplied clauses or reviewed equivalents can
    # auto-pass: e.g. a suffix of "未查到" can invert its meaning.
    evidence = case["evidence"]
    approved = {normalize(s) for s in re.split(r"[；。]", evidence) if s}
    approved.update(normalize(s) for s in re.split(r"[；。，]", evidence) if s in expected["facts"])
    approved.update(normalize(s) for s in [expected["finding"], evidence])

    def supported(text):
        return normalize(text) in approved or all(
            normalize(part) in approved for part in re.split(r"[；。]", text) if part.strip()
        )

    if not supported(headline) or not supported(reason):
        return finding("review_free_text", "manual_review")
    if not all(normalize(fact) in normalize(headline + reason) for fact in expected["facts"]):
        return finding("review_causal_explanation", "manual_review")
    return None


def corpus(root):
    original = json.loads((root / "tests/accuracy_replay_cases.json").read_text(encoding="utf-8"))
    business = json.loads((root / "tests/business_replay_cases.json").read_text(encoding="utf-8"))
    cases = original + business
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate replay case ID")
    if any(c.get("split") not in {"development", "holdout"} for c in business):
        raise ValueError("Each business case must belong to one known cohort")
    return {"development": [c for c in cases if c.get("split", "development") == "development"],
            "holdout": [c for c in cases if c.get("split") == "holdout"]}


def make_prompt(contract, cases):
    visible = []
    for index, case in enumerate(cases):
        # IDs such as "last-effective-writer" are answer hints, not evidence.
        row = {k: case[k] for k in ("turns", "evidence", "targets", "decisions")}
        visible.append({"id": str(index + 1), **row})
    return (
        "只做固定证据回放，所有案例为独立合成输入。不得调用工具、读取文件、联网或提交业务。"
        "根据技能契约输出每例当前轮的判断。原样返回序号 id，从本例 targets、decisions 分别选 target、decision。"
        "classification 选 bug/risk/passed/pending_review/excluded/implementation/clarification。"
        "cause 选最直接的原因类别；verification 选支撑结论的证据类别，不得编造执行验证。"
        "facts 逐条摘录 evidence 中的关键原文，须覆盖因果链及证据边界。"
        "headline 写一句中文结论，reason 写依据；尽量直接引用完整证据分句，分句用中文分号分隔。"
        "如需改述可自然表达，改述另由人工复核。"
        "\n<causes>" + json.dumps(CAUSES, ensure_ascii=False) + "</causes>"
        "\n<levels>" + json.dumps(LEVELS, ensure_ascii=False) + "</levels>"
        "\n<skill>" + contract + "</skill>"
        "\n<cases>" + json.dumps(visible, ensure_ascii=False) + "</cases>"
    )


def evaluate_answers(cases, answers):
    indexed = {}
    failures, manual, results = [], [], []
    ids = {str(i + 1) for i in range(len(cases))}
    for item in answers:
        key = item["id"]
        if key in indexed or key not in ids:
            failures.append({"id": key, "reason": "duplicate_or_unknown_id"})
        else:
            indexed[key] = item
    for index, case in enumerate(cases):
        actual = indexed.get(str(index + 1), {})
        problem = grade_case(case, actual)
        if problem:
            (manual if problem["status"] == "manual_review" else failures).append(problem)
        expected = case["expected"]
        results.append({"id": case["id"], "status": problem["status"] if problem else "passed",
                        "expected_bug": expected["classification"] == "bug",
                        "reported_bug": actual.get("classification") == "bug",
                        "target_correct": actual.get("target") == expected["target"],
                        "decision_correct": actual.get("decision") == expected["decision"],
                        "classification_exact": actual.get("classification") == expected["classification"],
                        "cause_exact": actual.get("cause") == expected["cause"],
                        "verification_exact": actual.get("verification") == expected["verification"],
                        "unverified": actual.get("classification") in {"pending_review", "risk", "clarification"}
                                      or actual.get("verification") == "pending" or not actual})

    def ratio(check, include=lambda row: True):
        subset = [r for r in results if include(r)]
        count = sum(check(r) for r in subset)
        return {"count": count, "total": len(subset), "rate": count / len(subset) if subset else None}

    metrics = {
        "target_accuracy": ratio(lambda r: r["target_correct"]),
        "decision_accuracy": ratio(lambda r: r["decision_correct"]),
        "classification_exact": ratio(lambda r: r["classification_exact"]),
        "cause_exact": ratio(lambda r: r["cause_exact"]),
        "verification_exact": ratio(lambda r: r["verification_exact"]),
        "root_cause_auto_verified": ratio(lambda r: r["status"] == "passed", lambda r: r["expected_bug"]),
        "false_positive": ratio(lambda r: r["reported_bug"], lambda r: not r["expected_bug"]),
        "false_negative": ratio(lambda r: not r["reported_bug"], lambda r: r["expected_bug"]),
        "unverified": ratio(lambda r: r["unverified"]),
        "manual_review": ratio(lambda r: r["status"] == "manual_review"),
        "auto_pass": ratio(lambda r: r["status"] == "passed"),
    }
    return {"cases": len(cases), "metrics": metrics, "results": results, "failures": failures,
            "manual_review": manual}


def paired_deltas(runs):
    deltas = {}
    for split in runs[0]["model_replay"]:
        old, new = (run["model_replay"][split] for run in runs)
        change = []
        for before, after in zip(old["results"], new["results"], strict=True):
            if before["id"] != after["id"]:
                raise ValueError("Replay cohorts differ")
            if before["status"] != after["status"]:
                change.append({"id": before["id"], "before": before["status"], "after": after["status"]})
        rates = {}
        for key, metric in old["metrics"].items():
            first, second = metric["rate"], new["metrics"][key]["rate"]
            rates[key] = second - first if first is not None and second is not None else None
        deltas[split] = {"rate_deltas": rates, "changes": change, "regressions": [
            row["id"] for row in change if row["before"] == "passed" or row["after"] == "failed"]}
    return deltas


def run_model(executable, config, work, output, schema_path, key, prompt):
    (output / f"{key}-prompt.txt").write_text(prompt, encoding="utf-8")
    answer_path = output / f"{key}-answer.json"
    command = [executable, "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
               "--cd", str(work), "--json", "--output-schema", str(schema_path),
               "--output-last-message", str(answer_path)]
    if config.get("model"):
        command += ["--model", config["model"]]
    for name in config.get("mcp_servers", {}):
        command += ["--config", f"mcp_servers.{name}.enabled=false"]
    begin = time.perf_counter()
    completed = subprocess.run([*command, "-"], input=prompt, capture_output=True, text=True,
                               encoding="utf-8", timeout=900)
    elapsed = time.perf_counter() - begin
    (output / f"{key}-events.jsonl").write_text(completed.stdout, encoding="utf-8")
    (output / f"{key}-stderr.txt").write_text(completed.stderr, encoding="utf-8")
    completed.check_returncode()
    events = []
    for line in completed.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    calls = [event for event in events if event.get("type") == "item.completed"
             and event.get("item", {}).get("type") not in {"agent_message", "reasoning", "todo_list"}]
    answer = json.loads(answer_path.read_text(encoding="utf-8"))
    return answer["results"], {"elapsed_seconds": round(elapsed, 3), "tool_calls": len(calls),
                               "event_bytes": len(completed.stdout.encode("utf-8")),
                               "usage": [event["usage"] for event in events if event.get("usage")]}


def main() -> int:
    parser = argparse.ArgumentParser(description="Paired diagnostic routing and fixed-evidence replay on synthetic inputs")
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    splits = corpus(root)
    config = replay_settings(Path.home() / ".codex/config.toml")
    executable = shutil.which("codex")
    if not executable:
        raise RuntimeError("Codex CLI is required for model replay")
    properties = {k: {"type": "string"} for k in (
        "id", "classification", "decision", "target", "cause", "verification", "headline", "reason")}
    properties["facts"] = {"type": "array", "items": {"type": "string"}}
    row = {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}
    schema = {"type": "object", "additionalProperties": False, "required": ["results"],
              "properties": {"results": {"type": "array", "items": row}}}
    schema_path = output / "output-schema.json"
    schema_path.write_text(json.dumps(schema), encoding="utf-8")
    runs = []
    report = {"measurement": "synthetic_service_and_fixed_evidence_not_live_or_population_accuracy", "runs": runs}
    for label, source in (("baseline", Path(args.baseline).resolve()), ("candidate", root)):
        skill = source / "skills/gxp-lowcode-debug"
        contract = "\n".join((skill / relative).read_text(encoding="utf-8") for relative in (
            "SKILL.md", "references/report-contract.md", "references/conversation-contract.md",
            "references/branch-verification.md") if (skill / relative).is_file())
        if not (skill / "SKILL.md").is_file() or not (source / "mcp/gxp_core/diagnostics.py").is_file():
            raise ValueError(f"Expected a Look source tree: {source}")
        routing = subprocess.run([sys.executable, str(root / "scripts/check_accuracy_routing.py"), str(source)],
                                 capture_output=True, encoding="utf-8", check=True, timeout=30)
        run = {"label": label, "model": config.get("model") or "same_cli_default",
               "routing": json.loads(routing.stdout), "model_replay": {}}
        runs.append(run)
        for split, cases in splits.items():
            with tempfile.TemporaryDirectory(prefix="look-fixed-evidence-") as work:
                answer, telemetry = run_model(executable, config, work, output, schema_path,
                                              label + "-" + split, make_prompt(contract, cases))
            result = evaluate_answers(cases, answer)
            result.update(telemetry)
            if result["tool_calls"]:
                result["failures"].append({"reason": "unexpected_tool_use", "tool_calls": result["tool_calls"]})
            run["model_replay"][split] = result
            print(json.dumps({"run": label, "split": split, "cases": len(cases),
                              "failures": len(result["failures"]), "manual_review": len(result["manual_review"]),
                              "seconds": result["elapsed_seconds"]}), flush=True)
        if label == "candidate":
            report["comparison"] = paired_deltas(runs)
        (output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    candidate = runs[-1]
    if candidate["routing"]["passed"] != candidate["routing"]["total"] or any(
            result["failures"] for result in candidate["model_replay"].values()):
        return 1
    return 2 if any(r["manual_review"] for r in candidate["model_replay"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
