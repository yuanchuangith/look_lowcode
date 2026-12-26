"""Offline comparison of complete control-flow requests with fresh services and replayed read proofs."""
from __future__ import annotations

import argparse
import io
import json
import platform
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def measure(root):
    sys.path[:0] = [str(root / "mcp"), str(ROOT / "tests")]
    from gxp_core.diagnostic_cache import DIAGNOSTIC_CACHE
    from gxp_core.service import GxpReadonlyService
    from gxp_project_context.context import pin_context
    from test_path_comparison import assignment, node, predicate, service_for

    result = {}
    for count in (6, 250):
        nodes = []
        for i in range(count):
            nodes.extend([node(f"if{i}", "IfCondition", filters=[predicate("valid", "Equal", "true")]),
                          assignment(f"set{i}"), node(f"save{i}", "UpdateData"), node(f"end{i}", "IfEnd")])
        db = service_for(nodes).database
        keys = [f"save{i}" for i in [0, count // 2, count - 1]]
        expected = {name: {key: valid for key in keys} for name, valid in (("allow", True), ("reject", False))}

        def request():
            # The MCP entry runs services under a pinned context. Use the fixture scope
            # for both revisions instead of repeatedly looking up a developer profile.
            with pin_context(None):
                reply = GxpReadonlyService(db).inspect_control_flow(
                    "DMSADD01", group="main", scenarios={"allow": {"valid": True}, "reject": {"valid": False}},
                    expected_paths=expected, include_relations=False, render="tree", max_output_bytes=65536)
            if [case["status"] for case in reply["path_comparison"]["cases"]] != ["consistent", "consistent"]:
                raise ValueError("Expected positive and protected paths must match")
            return reply

        request()  # Load modules outside both measurements.
        cold, warm, reads = [], [], []
        for _ in range(11 if count == 6 else 3):
            DIAGNOSTIC_CACHE.clear()
            start = perf_counter()
            first = request()
            cold.append(1000 * (perf_counter() - start))
            before = db.body_reads
            start = perf_counter()
            second = request()
            warm.append(1000 * (perf_counter() - start))
            reads.append(db.body_reads - before)
            if first != second:
                raise ValueError("Repeat changed the diagnostic evidence")
        result[str(4 * count)] = {"cold_ms": median(cold), "warm_ms": median(warm), "repeat_body_reads": median(reads)}
    print(json.dumps(result))


def paired(args):
    with tempfile.TemporaryDirectory(prefix="look-static-paths-") as directory:
        archive = subprocess.run(["git", "archive", "--format=zip", args.baseline_ref, "mcp"],
                                 cwd=ROOT, check=True, capture_output=True, timeout=30)
        with zipfile.ZipFile(io.BytesIO(archive.stdout)) as package:
            package.extractall(directory)
        rounds = []
        for index in range(args.rounds):
            current = {}
            order = [("baseline", directory), ("candidate", ROOT)]
            for label, path in (order if index % 2 == 0 else reversed(order)):
                worker = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--worker", str(path)],
                                        check=True, timeout=45, stdout=subprocess.PIPE)
                current[label] = json.loads(worker.stdout)
            rounds.append(current)
    summary = {}
    for n, values in rounds[0]["baseline"].items():
        summary[n] = {}
        for key in values:
            baseline, candidate = [median(row[label][n][key] for row in rounds) for label in ("baseline", "candidate")]
            summary[n][key] = {"baseline": baseline, "candidate": candidate,
                               "change_percent": round(100 * (candidate / baseline - 1), 2) if baseline else None}
    record = {"scope": "in-memory DMS fixtures; pinned fixture context; no host profile lookup or live latency",
              "baseline": args.baseline_ref, "os": platform.system(), "python": platform.python_version(),
              "pairs_per_round": {"24": 11, "1000": 3},
              "summary": summary, "rounds": rounds}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--baseline-ref", default="4783bc1")
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--output", type=Path, default=ROOT / "output/scenario-flow.json")
    args = parser.parse_args()
    if args.rounds < 5:
        parser.error("Use at least five alternating rounds.")
    measure(args.worker) if args.worker else paired(args)

