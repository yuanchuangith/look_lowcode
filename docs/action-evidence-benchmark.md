# Offline action evidence replay

From the Look checkout, run `python scripts/benchmark_action_evidence.py`. If Write is not the adjacent `write` checkout, pass `--write-root C:/path/to/write`. The script uses the two repositories' current code, a synthetic design, and a temporary directory. It does not connect to a database or a live Codex conversation, or open an approval window.

The fixture requests 32 exact values across 8 nodes. The fragmented route makes individual Look reads on both the published copy and the draft. The batch route reads the published targets once, exports their handoff with the current draft, and validates it in Write. The fixture sets different business-action and draft-row codes. The replay verifies the values in both routes, checks that the batch loads the design once, and checks that Write matches all current targets without a second Look pass or inheriting authorization or approval.

The fragmented route used 64 evidence calls and 45,600 bytes of structured JSON. The batch route used two Look calls and one local Write validation, returning 15,797 bytes. These are reductions of 95.31% in evidence calls and 65.36% in structured response bytes on this fixture. The script exits unsuccessfully if either drops below 50% reduction or evidence differs. The byte counts use indented UTF-8 JSON and exclude transport framing and candidate output.

Pass `--native-bridge C:/path/to/frontend/dist/action-design-compiler/bridge.js` to generate the first JS candidate after Write accepts the same handoff. The native compiler applies a guarded parameter update and inserts a `CustomExt` comment on that fixture. One local run took 6.97 seconds for the compile call and 7.39 seconds from the start of the Look batch to the checked candidate, including Python worker startup. This is a local timing sample, not a performance guarantee. It excludes model and network latency, the approval workflow, and runtime testing; it is not a comparison of native compile speed between routes.

## Offline workflow acceptance

From the Look checkout, run `python -B -X utf8 scripts/replay_workflow_acceptance.py`. Add `--write-root <write-checkout>` when Write is elsewhere. The runner uses the cross-repository evidence comparison above and checks the actual Write receipt producer against Look's current-version comparison. It also exercises 12 static routes for periodic-training equivalence and cross-position file risks. The fixtures include void and active training, different versions of the same file, an in-progress request with no plan, termination, no overlap, and a second risk file that remains after the common one clears. Missing inputs stay unresolved.

After one common discovery, the ready-to-run Look follow-up reads all eight nodes in one call instead of eight. The equivalent fixture uses 9,224 structured bytes across the eight individual reads, 8,356 bytes in a regular batch, and 6,228 bytes in the compact batch. The 32.48% reduction from individual reads passes the 30% target for this fixture. The runner also checks that changed design bytes invalidate the old read, and that two structural equivalence writers can be found and read in one exact batch while an opaque writer remains a coverage gap.

Six publication cases distinguish a saved draft awaiting publication, the expected saved bytes in a published copy, and synchronized copies that have lost the saved candidate. The last case models publishing from a stale page. Missing hashes or an unmatched environment are unresolved. Six Write query-operand cases use synthetic formatter source to distinguish an array or projected array converted to its type name, supported joined text, unresolved operand or source, and unchanged legacy configuration. The browser click, event entry, request and response before the signature dialog still require runtime evidence. Actual SQL parameter values and matching rows also require runtime evidence.

To add a historical baseline, pass exactly three explicit local logs in the desired output order.

```powershell
python -B -X utf8 scripts/replay_workflow_acceptance.py --threads <first.jsonl> <second.jsonl> <third.jsonl>
```

The report emits positions and aggregate metadata for those files, including the union of observed tool intervals and the remaining unattributed active time. It keeps paths, conversation content, and individual call arguments out of the report. The offline fixture measures equal evidence, calls, structured UTF-8 bytes and scenario results. The historical baseline measures observed prior activity. It cannot predict end-to-end speed after changes. Neither route connects to the platform, a database, the browser or Codex inference.

The three selected baseline conversations produced the following measurements in the supplied order.

| Input | Closed active time | Observed tool time | Tool share | Unique MCP calls |
| --- | ---: | ---: | ---: | ---: |
| 1 | 147.8 min | 13.4 min | 9.09% | 319 |
| 2 | 48.9 min | 6.2 min | 12.72% | 159 |
| 3 | 131.0 min | 16.3 min | 12.41% | 484 |
