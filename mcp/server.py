from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any, Literal, NotRequired, Required, TypedDict

from pydantic import Field, StrictBool

MCP_DIR = Path(__file__).resolve().parent
if str(MCP_DIR) not in sys.path:
    sys.path.insert(0, str(MCP_DIR))

from mcp.server.fastmcp import FastMCP
from gxp_project_context import request_context

from gxp_core.service import GxpReadonlyService
from gxp_core.evidence_binding import EvidenceBinding
from gxp_core.telemetry import traced_tool
from gxp_core.writer_audit import audit_writers
from gxp_core.cpm_snapshot import (
    cpm_snapshot_status,
    refresh_cpm_snapshot,
    search_platform_snapshot,
    inspect_page_snapshot,
    get_cpm_knowledge,
)
from gxp_core.schema_snapshot import (
    schema_snapshot_status,
    refresh_schema_snapshot,
    search_database_schema,
    inspect_table_schema,
    resolve_table_relation,
    reject_table_relation,
    restore_table_relation,
)
from gxp_core.source_analysis import (
    source_repository_status,
    refresh_source_index,
    inspect_component_source,
    trace_api_contract,
    trace_backend_call_chain,
    inspect_dataset_usage,
    trace_component_filter_contract,
)


def service() -> GxpReadonlyService:
    return GxpReadonlyService()


def connection_status() -> dict[str, Any]:
    """Check whether external configuration and the read-only database connection work."""
    return GxpReadonlyService.connection_status()


def database_settings(
    operation: Literal["status", "open", "update"] = "status",
    changes: dict[str, Any] | None = None,
    expected_revision: str = "",
) -> dict[str, Any]:
    """Manage local shared Look/Write database settings without initializing a database service.

    status reads non-secret local settings without connecting. open launches the
    local settings window for manual edits and hidden password entry. update
    accepts only host, port, database, look_user and write_user explicitly supplied
    by the user; pass the revision from status. It tests the candidate before
    saving and blocks a switch while editor workflows remain active. Never pass
    passwords or connection strings; this tool changes local settings, not business
    data, and is available before database configuration.
    """
    from gxp_core.connection_settings import manage_settings

    return manage_settings(operation, changes, expected_revision)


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
    """Search local historical conclusions, evidence, nodes/edges and Mermaid.

    Always reverify the current published copy. Defaults to active development
    relations. status can select a confirmation level or stale/superseded/invalidated.
    current_published_designs maps RefId to the observed current design ID;
    current_evidence_fingerprints maps evidence ID to SHA-256 (requires relation_id).
    Differences mark old local revisions stale; this performs no database reads.
    Supply only case_key, scope_id and environment for the complete latest exact-case
    snapshot, including withdrawn support states and a snapshot_token for safe replacement.
    Do not combine case_key with other filters/current-evidence maps. found=false is
    authoritative only when available=true and no incomplete status is present.
    SQL/Python work exhaustion returns status=incomplete, matched_count=null and
    matched_count_complete=false. Narrow the query; never infer case absence or islands.
    Never treat a graph neighborhood as a full case.
    """
    return GxpReadonlyService.search_business_logic_graph(
        query=query, action=action, page=page, table=table, field=field,
        status=status, environment=environment, limit=limit,
        relation_id=relation_id, current_published_designs=current_published_designs,
        current_evidence_fingerprints=current_evidence_fingerprints,
        case_key=case_key, scope_id=scope_id,
    )


def upsert_business_logic_graph(relation: dict[str, Any], expected_case_snapshot: str | None = None) -> dict[str, Any]:
    """Persist a confirmed metadata-only conclusion locally; never writes business data.

    V3: format_version=3, case_key, conclusion, status, entities, facts, evidence;
    optional scope_id, environment (development by default), request_id.
    Entities have id/kind/key/label and explicit stable typed identity. Facts reference
    entity/evidence IDs with normalized conditions/mappings. Evidence has fingerprints,
    complete action/Schema/source dependencies and optional precise anchors.
    Delta reports new/reused/updated/pending-review counts; cases fuse by entity IDs.
    Reusing a case_key replaces that case's entire observation/support set; omitted
    facts lose this case's support. Read search_business_logic_graph(case_key=...) first,
    merge the complete snapshot with verified changes and pass its snapshot_token as
    expected_case_snapshot. Empty string guards creation of an absent case; None keeps
    legacy unguarded behavior. A conflict writes nothing: reread and merge again.
    Check support lifecycles; retained stale/invalidated facts require current evidence
    before promotion. replacement_safe=false requires resolving the pending identities.
    The following v2 input remains supported without guessing missing global identity.
    relation fields: relation_key, environment, conclusion, business_keywords, status,
    anchors, published_design_id, tables, views, fields, nodes, edges, evidence.
    Optional calls lists symbolic calls. relation_id and evidence_fingerprint are
    computed; if supplied they must match. Each anchor has id/action_code/ref_id/page/
    group_key/node_key/canvas_row/published_design_id; each evidence entry has id/type/
    fingerprint (SHA-256)/summary/anchor_ids. Edges have source/target/kind/label/evidence_ids.
    Only confirmed_static/confirmed_data/runtime_verified are accepted after current
    evidence checks. Never send credentials, records, complete parameters or C#.
    See the Skill reference business-logic-graph.md for fields and confirmation gates.
    """
    return GxpReadonlyService.upsert_business_logic_graph(relation, expected_case_snapshot=expected_case_snapshot)


def invalidate_business_logic_graph(
    relation_id: str,
    reason: str = "evidence_invalidated",
) -> dict[str, Any]:
    """Keep audit history and invalidate a local relation.

    reason: user_confirmed_incorrect, published_design_changed or evidence_invalidated.
    Only call after explicit user correction or confirmed evidence/publication change.
    """
    return GxpReadonlyService.invalidate_business_logic_graph(relation_id, reason=reason)


def get_business_graph(
    entity_ids: list[str] | None = None, query: str | None = None,
    scope_id: str | None = None, environment: str = "development",
    projection: str = "business", depth: int = 2, include_catalog: bool = False,
    request_id: str | None = None, edge_cursor: str | None = None,
) -> dict[str, Any]:
    """Query the local global graph; stable IDs, whole support bundles and Mermaid.

    business/data are projections of the same SQLite facts. Depth is 0..5,
    at most 200 nodes/400 edges/256 KiB; truncation returns a continuation frontier.
    Supplying a shared request_id enables existing-catalog-only bounded expansion:
    at most 3 lookups/1 hop/30 seconds per user request, no refresh or business rows.
    Always reverify current published evidence before reusing a historical fact.
    edge_cursor continues omitted parallel edges under the same seeds/depth; check
    graph_revision between pages and restart if it changed.
    Work-budget exhaustion returns status=incomplete and scope_complete=false.
    """
    return GxpReadonlyService.get_business_graph(
        entity_ids=entity_ids, query=query, scope_id=scope_id, environment=environment,
        projection=projection, depth=depth, include_catalog=include_catalog, request_id=request_id, edge_cursor=edge_cursor)


def trace_business_data_flow(
    start: str, target: str | None = None, direction: str = "downstream",
    max_depth: int = 8, max_paths: int = 5, scope_id: str | None = None,
    environment: str = "development",
) -> dict[str, Any]:
    """Trace confirmed directed lineage using canonical entity IDs.

    direction is upstream/downstream; optional target constrains the endpoint.
    Depth 1..20, max 5 paths. Structural edges and unbound calls never create lineage.
    Returns edge conditions/mappings/granularity and complete evidence supports.
    Static reachability does not assert actual execution; current evidence needs review.
    Work-budget exhaustion returns status=incomplete, never proof of no path.
    """
    return GxpReadonlyService.trace_business_data_flow(
        start=start, target=target, direction=direction, max_depth=max_depth,
        max_paths=max_paths, scope_id=scope_id, environment=environment)


def analyze_business_graph(
    scope_id: str | None = None, environment: str = "development",
    projection: str = "business", include_catalog: bool = True,
    entity_ids: list[str] | None = None, request_id: str | None = None,
) -> dict[str, Any]:
    """Analyze the entire declared scope for components, SCCs, boundaries and gaps.

    entity_ids selects expansion seeds, NOT an incomplete isolation-analysis subgraph.
    Incomplete budgeted adjacency never reports real islands. Isolated identities are
    valid; gaps are not bugs. Coverage denominator is only materialized known catalogs.
    Shared request_id permits bounded existing-catalog lookup, never recursive refresh.
    SQL and Python share a work budget; status=incomplete has no isolation conclusion.
    """
    return GxpReadonlyService.analyze_business_graph(
        scope_id=scope_id, environment=environment, projection=projection,
        include_catalog=include_catalog, entity_ids=entity_ids, request_id=request_id)


def resolve_action(identifier: str) -> dict[str, Any]:
    """Resolve an exact action code/RefId, falling back to an action-name search."""
    return service().resolve_action(identifier)


def export_edit_handoff(
    identifier: str,
    targets: list[dict[str, str]],
    change_spec: dict[str, Any],
    diagnosis_source: dict[str, str],
    record_kind: str = "edit_snapshot",
) -> dict[str, Any]:
    """Optionally retain current design evidence locally for later use.

    identifier must be an exact action code/RefId. Default edit_snapshot selects
    1-10 exact group_key/node_key targets and captures the current draft.
    diagnosis_only requires targets=[], diagnosis, no changes, and only reads the
    diagnosed copy; use it before nodes are located or when no draft exists.
    diagnosis_source requires version (draft/published),
    design_id and data_sha256 from the inspected current copy. change_spec accepts
    user_request, summary, changes, preserve, scenarios and optional diagnosis
    (issues, excluded, unresolved); see edit-handoff.md. Root cause, solution and
    changes may be absent while evidence is incomplete. The editor can work
    without a handoff, assess saved evidence and obtain missing facts itself.
    Saves only local design evidence, never business rows, credentials, generated
    JS/C# or authorization. A later editor must verify the current draft.
    """
    return service().export_edit_handoff(identifier, targets, change_spec, diagnosis_source, record_kind=record_kind)


def read_edit_handoff(
    handoff_id: str = "", identifier: str = "", sha256: str = "",
    target_index: int | None = None,
    environment_scope: str = "", cursor: str = "", limit: int = 10,
) -> dict[str, Any]:
    """Read a same-machine handoff by its hex ID, never by filesystem path.

    Without ID, page candidates by exact action code/RefId, optionally filter the
    exact environment_scope fingerprint returned by a prior record/editor result.
    limit is 1-50; follow next_read even when a scan page has no matches. Compare
    source version, diagnostic status and scope before explicitly choosing one;
    never implicitly use the newest. target_index continues oversized records.
    Reconfirm this dialogue's scope; no edit session or approval is inherited.
    """
    return GxpReadonlyService.read_edit_handoff(handoff_id, identifier, sha256, target_index=target_index, environment_scope=environment_scope, cursor=cursor, limit=limit)


def search_actions(query: str, limit: int = 20) -> dict[str, Any]:
    """Search public/form actions by business name, code or RefId."""
    return service().search_actions(query, limit=limit)


def search_pages(query: str, limit: int = 20) -> dict[str, Any]:
    """Find active GXP pages by Route/Id/OutId, localized name or bounded Chinese similarity."""
    return service().search_pages(query, limit=limit)


def list_page_actions(page_identifier: str, limit: int = 50, expected_binding: EvidenceBinding | None = None) -> dict[str, Any]:
    """List active actions for an exact page Route, Id or OutId. Reuse a page evidence_binding to verify app and page identity."""
    with request_context():
        return service().list_page_actions(page_identifier, limit=limit, **({"expected_binding": expected_binding} if expected_binding else {}))


PublicationDigest = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class PublicationFingerprints(TypedDict):
    data_sha256: PublicationDigest
    csharp_sha256: PublicationDigest


class SavedPublicationEvidence(TypedDict):
    schema_version: Literal[1]
    environment_scope: PublicationDigest
    ref_id: Annotated[str, Field(min_length=1, max_length=200)]
    draft_design_id: Annotated[str, Field(min_length=1, max_length=200)]
    saved: PublicationFingerprints
    before: NotRequired[PublicationFingerprints]


def get_design_versions(
    ref_id: str,
    include_deleted: bool = False,
    include_history: bool = False,
    expected_saved: SavedPublicationEvidence | None = None,
    expected_binding: EvidenceBinding | None = None,
) -> dict[str, Any]:
    """Return the editable draft/runtime published copies and optional published history.

    Draft and published are two copies of the same action. Saving the draft does not affect
    runtime; only publication changes the runtime published copy. Use history only when tracing
    a past runtime exception. To verify a manual publication, pass Write's
    publication receipt as expected_saved. The check compares actual data/C#
    fingerprints with the saved candidate and optionally the earlier draft.
    """
    with request_context():
        return service().get_design_versions(
            ref_id,
            include_deleted=include_deleted,
            include_history=include_history,
            **({"expected_saved": expected_saved} if expected_saved is not None else {}),
            **({"expected_binding": expected_binding} if expected_binding else {}),
        )


class InspectActionTarget(TypedDict):
    group_key: Annotated[str, Field(min_length=1, max_length=128)]
    node_key: Annotated[str, Field(min_length=1, max_length=128)]
    value_paths: NotRequired[Annotated[list[Annotated[str, Field(min_length=12, max_length=512)]], Field(max_length=8)]]


def inspect_action(
    identifier: str,
    version: Literal["published", "draft"] = "published",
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
    max_output_bytes: Annotated[int, Field(ge=8192, le=65536, strict=True)] = 32768,
    value_path: Annotated[str | None, Field(description="JSON pointer under /paramsValue. Requires exact group and node_key; continuation requires the returned design_id.")] = None,
    value_offset: Annotated[int, Field(ge=0, strict=True, description="Unicode character offset; nonzero continuation must pin design_id.")] = 0,
    value_limit: Annotated[int, Field(ge=1, le=8192, strict=True)] = 2048,
    targets: Annotated[list[InspectActionTarget], Field(min_length=1, max_length=10)] | None = None,
    expected_data_sha256: Annotated[str | None, Field(pattern="^[a-f0-9]{64}$")] = None,
    batch_cursor: Annotated[str | None, Field(max_length=160)] = None,
    match_cursor: Annotated[str | None, Field(min_length=1, max_length=2048, description="Version-bound continuation for non-target action matches. Reuse the returned next_read arguments; never combine with targets or value_path.")] = None,
    compact_values: bool = False,
    expected_binding: EvidenceBinding | None = None,
) -> dict[str, Any]:
    """Inspect compact node facts; opt in to params/C# only after narrowing the location.

    Discovery pages keep complete node facts. match_page/next_read recover every
    match, including later groups and matches beyond max_nodes. match_cursor binds
    the selected design and original selectors; drift is rejected. An oversized
    node uses record_value_page JSON fragments, with record_location for identity.
    Do not interpret a fragment as a complete node. Exact value reads and targets
    use their own continuation contracts, never match_cursor.
    Batch mode: targets has 1-10 exact group_key/node_key pairs with up to 8 JSON
    pointers under /paramsValue each. This mode reads only the current draft or
    published copy, with no C#. Follow only needed next_read/value_cursor entries;
    reuse the original targets and pin both design_id and expected_data_sha256.
    compact_values uses minified JSON text and omits zero offsets on complete
    values. Keep this option unchanged when continuing a compact page.
    A stale pin does not fall back to the archived copy. Explain missing or partial
    evidence before concluding; use inspect_control_flow for nested branches.
    """
    with request_context():
        return service().inspect_action(
            identifier,
            version=version,
            group=group,
            terms=terms,
            node_key=node_key,
            start=start,
            end=end,
            include_params=include_params,
            csharp_line=csharp_line,
            csharp_context=csharp_context,
            design_id=design_id,
            at_time=at_time,
            focus_fields=focus_fields,
            include_generated_csharp=include_generated_csharp,
            max_nodes=max_nodes,
            max_output_bytes=max_output_bytes,
            value_path=value_path,
            value_offset=value_offset,
            value_limit=value_limit,
            targets=targets,
            expected_data_sha256=expected_data_sha256,
            batch_cursor=batch_cursor,
            **({"match_cursor": match_cursor} if match_cursor is not None else {}),
            **({"compact_values": True} if compact_values else {}),
            **({"expected_binding": expected_binding} if expected_binding else {}),
        )


def inspect_control_flow(
    identifier: str,
    version: Literal["published", "draft"] = "published",
    group: str | None = None,
    node_key: str | None = None,
    start: int | None = None,
    end: int | None = None,
    scope: Literal["auto", "group", "action"] = "auto",
    include_relations: bool = True,
    relation_types: list[str] | None = None,
    render: str | list[str] | None = None,
    scenarios: dict[str, dict[str, Any]] | None = None,
    design_id: str | None = None,
    at_time: str | None = None,
    max_nodes: int = 120,
    max_edges: int = 240,
    follow_calls: bool = False,
    max_call_depth: int = 2,
    max_actions: int = 8,
    max_output_bytes: int = 32768,
    expected_binding: EvidenceBinding | None = None,
    expected_paths: dict[str, dict[str, StrictBool | Literal["last_write"]]] | None = None,
) -> dict[str, Any]:
    """Reconstruct control blocks, dependencies and static scenario paths.

    Inspect coverage_status, evidence_gaps and counterevidence before attribution.
    A branch excluded by supplied inputs is a static fact, not runtime evidence.
    For one complete group, expected_paths maps scenario names to node keys:
    true/false checks path selection; "last_write" checks a final direct assignment.
    scenario_matrix tracks ordered variable_changes, statically reachable, excluded and
    unresolved statements. Read path_comparison for the first mismatch and value_sources.
    Inputs seed the selected group; direct writes supersede those inputs. Never interpret
    a static result as an actual return, committed record, or successful runtime test.
    """
    with request_context():
        return service().inspect_control_flow(
            identifier,
            version=version,
            group=group,
            node_key=node_key,
            start=start,
            end=end,
            scope=scope,
            include_relations=include_relations,
            relation_types=relation_types,
            render=render,
            scenarios=scenarios,
            design_id=design_id,
            at_time=at_time,
            max_nodes=max_nodes,
            max_edges=max_edges,
            follow_calls=follow_calls,
            **({"expected_paths": expected_paths} if expected_paths is not None else {}),
            max_call_depth=max_call_depth,
            max_actions=max_actions,
            max_output_bytes=max_output_bytes,
            **({"expected_binding": expected_binding} if expected_binding else {}),
        )


def inspect_component_filters(
    identifier: str,
    component: str,
    version: Literal["published", "draft"] = "published",
    include_params: bool = False,
    design_id: str | None = None,
    at_time: str | None = None,
    response_detail: Literal["summary", "full"] = "summary",
    max_output_bytes: Annotated[int, Field(ge=8192, le=65536, strict=True)] = 16384,
    cursor: str | None = None,
    limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 10,
) -> dict[str, Any]:
    """Count all DataFilter writers; return bounded summary/full pages, without C#.

    Summary uses input_assignment_catalog once and input_assignment_refs per
    writer to locate shared globals, local writes and child-group call sites.
    Full records keep input_assignment_candidates. These are static candidates,
    not executed order; writer_count still counts DataFilters.
    summary is the default. full expands the current page, still within 8..64 KiB.
    Reuse the same arguments and next_cursor; source changes reject the cursor.
    A summary detail_cursor selects full detail for that record. Oversized records
    use record_value_page text with character offsets; follow next_cursor to assemble.
    After record pages, next_cursor recovers clipped metadata as envelope_value_page JSON text.
    Check snapshot_fingerprint, contiguous offsets/total_characters and record pages;
    has_more=false alone is not completeness. Clipped envelopes always keep
    response_complete/evidence_complete=false; truncation/omissions require review.
    Read exact node parameters through inspect_action.value_path, pinned to design_id.
    All relevant writers/conditions must be checked before asserting the final filter.
    """
    return service().inspect_component_filters(
        identifier,
        component,
        version=version,
        include_params=include_params,
        design_id=design_id,
        at_time=at_time,
        response_detail=response_detail, max_output_bytes=max_output_bytes, cursor=cursor, limit=limit,
    )


def compare_designs(ref_id: str) -> dict[str, Any]:
    """Check whether the editable draft has unpublished changes versus the runtime copy."""
    return service().compare_designs(ref_id)


def trace_dynamic_exception(
    text: str, at_time: str | None = None, context_lines: int = 4,
    response_detail: Literal["summary", "full"] = "summary",
    max_output_bytes: Annotated[int, Field(ge=8192, le=65536, strict=True)] = 16384,
    cursor: str | None = None, limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 10,
) -> dict[str, Any]:
    """Trace an exception to version-bound bounded summary/full candidate pages.

    Default summary: identities, counts and detail_cursor, no duplicated candidate aliases.
    full retains candidate evidence for the selected page; budget is 8..64 KiB.
    Continue with identical query arguments and next_cursor. Changed evidence rejects
    continuation. record_value_page contains an oversized record's JSON text fragment.
    After record pages, next_cursor covers clipped metadata as envelope_value_page JSON fragments;
    assemble matching snapshot_fingerprint/offsets through total_characters before parsing.
    Metadata continuation_complete does not complete unread records. Clipped envelopes
    keep response_complete/evidence_complete=false; has_more=false alone does not prove completeness.
    evidence_gaps/fallback provide unsigned bounded-read guidance, not a completeness override.
    A partial page never proves absent calls, conditions or historical candidates.
    """
    return service().trace_dynamic_exception(
        text, at_time=at_time, context_lines=context_lines,
        response_detail=response_detail, max_output_bytes=max_output_bytes, cursor=cursor, limit=limit,
    )


ConversationInput = Annotated[
    dict[str, Any],
    Field(json_schema_extra={
        "additionalProperties": False,
        "properties": {
            "goal": {"description": "Current diagnostic goal."},
            "anchors": {
                "type": "array", "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {key: {"type": "string"} for key in (
                        "action_code", "ref_id", "page", "group_key", "node_key", "design_id"
                    )},
                },
            },
            "rules": {"description": "Business rules stated by the user."},
            "exclusions": {"description": "Items explicitly excluded by the user."},
            "field_meanings": {"description": "User-confirmed field meanings."},
            "chosen_approach": {"description": "Implementation approach selected by the user."},
            "findings": {"description": "Stable finding IDs and their review status."},
            "corrections": {"description": "Latest user corrections to previous claims."},
        },
    }),
]


def diagnose_codex_input(
    text: str, at_time: str | None = None, context: ConversationInput | None = None,
    context_lines: int = 4, response_detail: Literal["summary", "full"] = "summary",
    max_output_bytes: Annotated[int, Field(ge=8192, le=65536, strict=True)] = 16384,
    cursor: str | None = None, limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 10,
) -> dict[str, Any]:
    """Accept raw natural-language or stack-trace input and route the diagnosis.

    Put the current request in text. Optional context is a JSON object (at most 32 KiB)
    using only goal, anchors, rules, exclusions, field_meanings, chosen_approach,
    findings and corrections. Omit context on a first call. For follow-ups, pass
    the previous conversation_context.record, not the whole response or messages.
    When switching targets, include the new action code or explicit catalog name
    in text. The returned anchors no longer point to the superseded action.
    Example context: {"anchors": [{"action_code": "ACTION01"}]}.
    Dynamic exceptions use bounded summary/full pages and the same verified cache
    as trace_dynamic_exception. Follow diagnosis.next_cursor/detail_cursor with
    unchanged text/at_time/context/context_lines and matching response_detail.
    Natural language filters paths and document identifiers before identity
    lookup. Compare requested_targets, excluded_targets and unresolved_targets.
    Partial or ambiguous results never select one action. Follow next_read for a
    unique action only when resolution_complete is true. Generated-text fallback is
    limited to an explicitly quoted error message with no matching action or page.
    """
    return service().diagnose_codex_input(text, at_time=at_time, context=context,
        context_lines=context_lines, response_detail=response_detail,
        max_output_bytes=max_output_bytes, cursor=cursor, limit=limit)


def describe_table(table: str) -> dict[str, Any]:
    """Return columns and indexes before querying a business table."""
    return service().describe_table(table)


RecordOperator = Literal[
    "eq",
    "ne",
    "lt",
    "lte",
    "gt",
    "gte",
    "like",
    "in",
    "not_in",
    "is_null",
    "not_null",
]


class RecordFilter(TypedDict, total=False):
    """A single narrow condition accepted by :func:`get_records`."""

    field: Required[str]
    operator: NotRequired[RecordOperator]
    value: NotRequired[Any]


class RecordIdentity(TypedDict):
    entity_type: Annotated[str, Field(min_length=1, max_length=128)]
    key_fields: Annotated[list[Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")]], Field(min_length=1, max_length=8)]


def get_records(
    table: str,
    filters: list[RecordFilter],
    columns: list[str] | None = None,
    order_by: str | None = None,
    descending: bool = False,
    limit: int = 50,
    expected_binding: EvidenceBinding | None = None,
    record_identity: RecordIdentity | None = None,
    expected_keys: Annotated[list[dict[str, Any]], Field(min_length=1, max_length=500)] | None = None,
) -> dict[str, Any]:
    """Read narrowly filtered business records with structured operators and a hard limit.

    Each filter must include a non-empty ``field`` containing a column name. Supported
    operators are ``eq``, ``ne``, ``lt``, ``lte``, ``gt``, ``gte``, ``like``, ``in``,
    ``not_in``, ``is_null`` and ``not_null``. Call ``describe_table`` first to obtain
    valid column names; never send an empty ``field``.
    For an exact-entity claim, provide record_identity with the entity type and
    key fields (including a version where relevant). Each field must have one exact eq filter.
    Check record_identity_status for zero, one, or multiple matching rows. Its
    filter_scope distinguishes no_declared_key, key_only and key_with_additional_filters.
    Zero rows exclude the specified filters; only a verified key_only lookup establishes
    absence for that business key in the queried table and environment.
    Optional expected_keys compares an independently sourced multiset of business keys
    against filtered rows without changing the query. Include all 1..8 key columns.
    key_comparison reports zero-based missing_expected_indices / unexpected_row_indices;
    incomplete means no reliable comparison. Check coverage_status and evidence_gaps.
    """
    with request_context():
        return service().get_records(
            table,
            filters=filters,
            columns=columns,
            order_by=order_by,
            descending=descending,
            limit=limit,
            **({"expected_binding": expected_binding} if expected_binding else {}),
            **({"record_identity": record_identity} if record_identity else {}),
            **({"expected_keys": expected_keys} if expected_keys is not None else {}),
        )


def evaluate_node_predicate(
    ref_id: str,
    group: str,
    node_key: str,
    record: dict[str, Any],
    version: str = "published",
) -> dict[str, Any]:
    """Evaluate literal parts of one canvas node predicate against a supplied record."""
    return service().evaluate_node_predicate(
        ref_id=ref_id,
        group=group,
        node_key=node_key,
        record=record,
        version=version,
    )


class DebugBinding(EvidenceBinding, total=False):
    js_sha256: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class DebugAction(TypedDict):
    identifier: str
    role: Literal["published", "draft"]
    purpose: NotRequired[Literal["entry", "public", "page", "upstream"]]
    expected_binding: NotRequired[DebugBinding]


class DebugFilter(TypedDict):
    field: str
    value: str | int
    operator: NotRequired[Literal["eq"]]


class DebugRelated(TypedDict):
    table: str
    columns: list[str]
    source_columns: list[str]
    target_columns: list[str]
    organization_field: str


class DebugSample(TypedDict):
    table: str
    columns: list[str]
    filters: list[DebugFilter]
    organization_field: str
    organization_value: str | int
    related: NotRequired[list[DebugRelated]]


def export_debug_snapshot(
    transfer_ticket: str,
    actions: list[DebugAction],
    samples: list[DebugSample] | None = None,
    platform_is_publish: bool | None = None,
) -> dict[str, Any]:
    """Transfer exact active action copies and optional scoped development samples to local Debug.

    Use a one-time Look ticket, explicit roles and only confirmed organization/business keys.
    At most three roots per sample; collect related rows by explicit key mapping. Public calls
    follow actual compiled roles or an explicit public selection. No rows or code in the receipt.
    """
    from gxp_core.debug_transfer import send_snapshot
    from gxp_core.debug_snapshot import load_debug_snapshot

    result = send_snapshot(transfer_ticket, "look", lambda: load_debug_snapshot(
        actions, samples or (), platform_is_publish=platform_is_publish))
    return {"transferred":True, "complete":result["complete"],
            "actions":[{key:item[key] for key in ("ref_id", "design_id", "role", "purpose")}
                       for item in result["actions"]],
            "sample_counts":{name:len(spec["rows"]) for name,spec in result["tables"].items()},
            "gaps":result["gaps"][:20], "gap_count":len(result["gaps"]), "runtime_verified":False}


def readonly_sql(
    reason: str,
    sql: str,
    params: dict[str, Any] | None = None,
    max_rows: int = 200,
    timeout_ms: int = 5000,
) -> dict[str, Any]:
    """Run one AST-validated read-only SQL statement when structured tools are insufficient."""
    return service().readonly_sql(
        reason=reason,
        sql=sql,
        params=params,
        max_rows=max_rows,
        timeout_ms=timeout_ms,
    )


MCP_TOOLS = (
    connection_status,
    resolve_action,
    search_actions,
    search_pages,
    list_page_actions,
    get_design_versions,
    inspect_action,
    inspect_control_flow,
    inspect_component_filters,
    compare_designs,
    trace_dynamic_exception,
    diagnose_codex_input,
    describe_table,
    get_records,
    evaluate_node_predicate,
    readonly_sql,
)

LOCAL_CPM_TOOLS = (
    cpm_snapshot_status,
    refresh_cpm_snapshot,
    search_platform_snapshot,
    inspect_page_snapshot,
    get_cpm_knowledge,
)

LOCAL_SCHEMA_TOOLS = (
    schema_snapshot_status,
    refresh_schema_snapshot,
    search_database_schema,
    inspect_table_schema,
    resolve_table_relation,
    reject_table_relation,
    restore_table_relation,
)

def audit_action_writers(
    table: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")],
    field: Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")],
    action_identifiers: Annotated[list[Annotated[str, Field(min_length=1, max_length=128)]], Field(min_length=1, max_length=40)] | None = None,
    page_identifier: Annotated[str, Field(min_length=1, max_length=200)] | None = None,
    version: Literal["published", "draft"] = "published",
    max_actions: Annotated[int, Field(ge=1, le=40, strict=True)] = 12,
    max_output_bytes: Annotated[int, Field(ge=8192, le=65536, strict=True)] = 16384,
) -> dict[str, Any]:
    """Find structural writers for an exact table field and return version-pinned canvas locations.

    Omit scope to discover independent published actions using the active project's
    last refreshed writer index. Pass exact action codes/RefIds or one page Route/Id/OutId
    to read a known scope directly. Draft requires explicit scope. Index coverage is as of
    refresh, and live matches are fingerprint-checked. Inspect evidence gaps before drawing
    conclusions about missing writers or execution. Reuse the returned exact batch reads.
    """
    return audit_writers(table, field, action_identifiers=action_identifiers, page_identifier=page_identifier,
                         version=version, max_actions=max_actions, max_output_bytes=max_output_bytes)


LOCAL_SOURCE_TOOLS = (
    source_repository_status,
    refresh_source_index,
    inspect_component_source,
    trace_api_contract,
    trace_backend_call_chain,
    inspect_dataset_usage,
    trace_component_filter_contract,
    audit_action_writers,
)

LOCAL_GRAPH_TOOLS = (
    search_business_logic_graph,
    upsert_business_logic_graph,
    invalidate_business_logic_graph,
    get_business_graph,
    trace_business_data_flow,
    analyze_business_graph,
)

LOCAL_HANDOFF_TOOLS = (export_edit_handoff, read_edit_handoff)
LOCAL_SETTINGS_TOOLS = (database_settings,)


def create_mcp(
    *,
    include_local_cpm: bool = True,
    include_local_schema: bool = True,
    include_local_source: bool = True,
    include_local_graph: bool = True,
    include_local_handoff: bool = True,
    include_local_settings: bool = True,
    **settings: Any,
) -> FastMCP:
    """Create one transport-specific MCP instance over the shared read-only tools."""
    app = FastMCP(
        "gxp-lowcode-readonly",
        instructions=(
            "Read-only GXP low-code diagnosis. Use structured tools before readonly_sql. "
            "Never request or expose database credentials. Draft and published are two copies "
            "of the same action: draft edits do not affect runtime; only the published copy runs. "
            "Lock the current/expected/no-match business rule before judging correctness. Start "
            "with compact facts; opt in to full params or generated C# only after narrowing."
        ),
        **settings,
    )
    for tool in MCP_TOOLS:
        app.tool()(traced_tool(tool))
    if include_local_cpm:
        for tool in LOCAL_CPM_TOOLS:
            app.tool()(traced_tool(tool))
    if include_local_schema:
        for tool in LOCAL_SCHEMA_TOOLS:
            app.tool()(traced_tool(tool))
    if include_local_source:
        for tool in LOCAL_SOURCE_TOOLS:
            app.tool()(traced_tool(tool))
    if include_local_graph:
        for tool in LOCAL_GRAPH_TOOLS:
            app.tool()(traced_tool(tool))
    if include_local_handoff:
        for tool in LOCAL_HANDOFF_TOOLS:
            app.tool()(traced_tool(tool))
        app.tool()(traced_tool(export_debug_snapshot))
    if include_local_settings:
        for tool in LOCAL_SETTINGS_TOOLS:
            app.tool()(traced_tool(tool))
    return app


# Backward-compatible stdio object used by existing Claude/Codex registrations.
mcp = create_mcp()


if __name__ == "__main__":
    try:
        mcp.run(transport="stdio")
    except Exception as exc:
        from gxp_core.incidents import process_error
        process_error("mcp_stdio", exc)
        raise
