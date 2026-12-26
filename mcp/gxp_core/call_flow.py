from __future__ import annotations

import json
from typing import Any

from .canvas import control_node_facts
from .canvas_references import called_identity, expression_variable_accesses, parameter_code, select_groups, variable_access
from gxp_project_context.action_steps import STEP_LIMIT, entry_keys, measure, project


class _Parameters:
    """Native groups declare key/title/type; older snapshots use named lists or maps."""

    def __init__(self, group, direction):
        values = group.get(direction)
        self.direction = direction
        self.available = isinstance(values, (list, dict))
        self.by_name = {}
        self.by_key = {}
        self.ambiguous = set()
        if isinstance(values, dict):
            self.by_name = {name: item if isinstance(item, dict) else {} for name, item in values.items()}
        elif isinstance(values, list):
            for item in values:
                if not isinstance(item, dict):
                    continue
                key = item.get("key")
                name = item.get("name") or item.get("paramName") or item.get("title")
                if not isinstance(name, str) or not name:
                    continue
                if name in self.by_name:
                    self.ambiguous.add(name)
                self.by_name[name] = item
                if isinstance(key, str) and key:
                    if key in self.by_key:
                        self.ambiguous.update((name, self.by_key[key]))
                    self.by_key[key] = name

    def bindings(self, params, via, unresolved):
        direction = self.direction
        is_input = direction == "inputParams"
        if is_input and not self.available:
            unresolved.append({"via": via, "reason": "parameter_declarations_unavailable"})
            return {}
        matched = {}
        for key, value in (params.get(direction) or {}).items():
            if not isinstance(value, dict) or (is_input and key in {"actionName", "isAsync"}):
                continue
            keyed = self.by_key.get(key)
            supplied = value.get("paramName")
            if is_input and not keyed and not supplied:
                continue
            name = str(supplied or keyed or key)
            declaration = self.by_name.get(name)
            if name in self.ambiguous:
                unresolved.append({"via": via, "reason": "duplicate_parameter_declaration", "parameter": name})
                continue
            if name in matched:
                matched[name] = None
                unresolved.append({"via": via, "reason": "duplicate_parameter_binding", "parameter": name})
                continue
            if (keyed and keyed != name) or (declaration and declaration.get("key") not in (None, "", key)):
                matched[name] = None
                unresolved.append({"via": via, "reason": "binding_key_difference", "parameter": name,
                                   "direction": direction, "key": key})
                continue
            if declaration is None:
                reason = "argument_not_declared" if is_input else "return_binding_unresolved"
                unresolved.append({"via": via, "reason": reason, "parameter": name})
                continue
            expected, observed = declaration.get("dataType") or declaration.get("type"), value.get("dataType")
            if expected and observed and expected != observed:
                unresolved.append({"via": via, "reason": "binding_type_difference", "direction": direction,
                                   "parameter": name, "declared_type": expected, "binding_type": observed})
            matched[name] = parameter_code(value)
        if is_input:
            missing = [name for name, item in self.by_name.items()
                       if name not in matched and item.get("required", True)
                       and not any(field in item for field in ("default", "defaultValue"))]
            if missing:
                unresolved.append({"via": via, "reason": "missing_arguments_candidate", "parameters": missing})
        return {name: value for name, value in matched.items() if value is not None}


def expand_calls(repository, inspector, root_design: dict[str, Any], *, group: str | None, node_key: str | None, version: str, at_time: str | None, max_depth: int = 2, max_actions: int = 8, max_nodes: int = 120, max_edges: int = 240, start: int | None = None, end: int | None = None, scope: str = "auto", step_analysis=None, selection=None) -> dict[str, Any]:
    for value, maximum in ((max_depth, 5), (max_actions, 8), (max_nodes, 300), (max_edges, 600)):
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
            raise ValueError("call-flow limits must be positive and within depth=5/actions=8/nodes=300/edges=600")
    nodes: dict[str, Any] = {}
    edges = []
    edge_keys = set()
    unresolved = []
    designs = {}
    loaded = {}
    public_refs = {}
    resolved = set()
    visited = set()
    limits = set()

    def data(design):
        value = design["data_json"]
        return json.loads(value) if isinstance(value, str) else value

    def identity(design):
        metadata = design.get("metadata") or {}
        return str(metadata.get("ref_id") or design.get("ref_id") or "root") + "@" + str(design["design_id"])

    def add_node(key, kind, **values):
        if key not in nodes and len(nodes) >= max_nodes:
            limits.add("nodes")
            return False
        nodes.setdefault(key, {"id": key, "kind": kind, **values})
        return True

    def add_edge(source, target, kind, via, branch):
        if source not in nodes or target not in nodes:
            return
        if len(edges) >= max_edges:
            limits.add("edges")
            return
        key = (source, target, kind, via, tuple(branch))
        if key not in edge_keys:
            edge_keys.add(key)
            edges.append({"source": source, "target": target, "type": kind, "via": via,
                          "branch_path": branch, "evidence": "static_relation_not_runtime_path"})

    def add_variable(access, *, design_key, group_scope, via, reason=None):
        if reason or not access or access["name"] is None or not access["path_complete"]:
            gap = {"via": via, "reason": "variable_access_unresolved",
                   "detail": reason or (access or {}).get("unresolved_reason") or "unsupported_variable_target",
                   "expression": (access or {}).get("expression", "")}
            if gap not in unresolved:
                unresolved.append(gap)
            return None
        if access["scope"] == "global":
            key = design_key + "/global/" + json.dumps(access["name"], ensure_ascii=True)
            owner = design_key
        else:
            key = group_scope + "/variable/" + access["name"]
            owner = group_scope
        if access["path"]:
            key += "/path/" + json.dumps(access["path"], ensure_ascii=True, separators=(",", ":"))
        if not add_node(key, "variable", name=access["name"], scope=owner,
                        variable_scope=access["scope"], property_path=access["path"]):
            return None
        return key

    def visit(design, selected_group, depth, ancestry, selected_indices=None):
        design_key = identity(design)
        scope = design_key + "/" + str(selected_group["key"])
        if scope in ancestry:
            unresolved.append({"scope": scope, "reason": "recursive_call"})
            return
        if scope in visited:
            return
        visited.add(scope)
        designs[design_key] = {key: design.get(key) for key in ("design_id", "version", "data_sha256", "csharp_sha256", "modified_time")}
        designs[design_key]["ref_id"] = (design.get("metadata") or {}).get("ref_id")
        key = str(selected_group["key"])
        control = root_controls.get(key) if design is root_design else None
        if control is None:
            control = inspector.control_flow.analyze_group(selected_group)
        indices = range(control["node_count"]) if selected_indices is None else sorted(selected_indices)
        outputs = _Parameters(selected_group, "outputParams")
        # Preload only the exact, bounded public selectors in this entry. The repository
        # keeps all matches (including ambiguity and misses); bodies remain demand-loaded.
        if control["structure_status"] == "valid" and depth < max_depth and len(loaded) < max_actions:
            batch = {}
            for index in indices[:max(0, max_nodes - len(nodes))]:
                raw = control["nodes"][index]
                if raw.get("elementKey") != "CallPublicAction":
                    continue
                inputs = (raw.get("paramsValue") or {}).get("inputParams") or {}
                target = inputs.get("actionName")
                if isinstance(target, dict):
                    value = called_identity(target, "CallPublicAction")["target_action_identifier"]
                    if value and value not in resolved:
                        batch[value] = None
                if len(batch) >= max_actions - len(loaded):
                    break
            if len(batch) > 1:
                repository.resolve_actions(list(batch))
                resolved.update(batch)
        for index in indices:
            if control["structure_status"] != "valid":
                unresolved.append({"scope": scope, "reason": "invalid_control_structure"})
                return
            raw = control["nodes"][index]
            flow = control["node_control_flow"][index]
            node_key = str(raw.get("key", ""))
            location = scope + "/node/" + node_key
            if not add_node(location, "canvas", group_key=control["group_key"], node_key=node_key,
                            canvas_line=index + 1, design=design_key):
                return
            branch = flow["enclosing_path"]
            facts = control_node_facts(control, index)
            if raw.get("elementKey") == "CustomCode":
                unresolved.append({"via": location, "reason": "dynamic_code_effects_unresolved"})
            observed_references = set()
            for reference in facts.get("references", []):
                if reference.get("kind") == "field":
                    continue
                # Call outputs receive the callee's value; they are not reads by the caller.
                if facts.get("called_action") and reference["source_path"].startswith("paramsValue.outputParams."):
                    continue
                signature = reference["role"], reference["expression"], reference["source_path"]
                if signature in observed_references:
                    continue
                observed_references.add(signature)
                if reference["role"] in {"define", "write"}:
                    if reference["role"] == "write" and facts.get("assignment_target"):
                        access = facts.get("assignment_access") or variable_access(facts["assignment_target"])
                        reason = facts.get("assignment_unresolved")
                    else:
                        access, reason = variable_access(reference["expression"]), None
                    variable = add_variable(access, design_key=design_key, group_scope=scope, via=location, reason=reason)
                    if variable:
                        add_edge(location, variable, "defines", location, branch)
                else:
                    for access in expression_variable_accesses(reference["expression"]):
                        variable = add_variable(access, design_key=design_key, group_scope=scope, via=location)
                        if variable:
                            add_edge(variable, location, reference["role"], location, branch)
            for mapping in facts.get("field_mappings", []):
                target = scope + "/field/" + str(facts.get("model_or_table", "")) + "/" + mapping["field"]
                add_node(target, "field", name=mapping["field"], model=facts.get("model_or_table"))
                add_edge(location, target, "writes_field", location, branch)
            params = raw.get("paramsValue") or {}
            inputs = params.get("inputParams") or {}
            return_value = inputs.get("returnValue")
            return_name = None
            if (raw.get("elementKey") == "ExitAction" and isinstance(return_value, dict)
                    and flow.get("exit_scope") != "lock"):
                return_name = return_value.get("paramName")
                if not return_name and len(outputs.by_name) == 1:
                    return_name = next(iter(outputs.by_name))
            elif raw.get("elementKey") in {"SetVariable", "SetVariableValue"}:
                owner = inputs if raw["elementKey"] == "SetVariableValue" else params.get("outputParams") or {}
                selector = owner.get("variableName") or {}
                if isinstance(selector, dict) and selector.get("paramTypes") == "outputParam":
                    access = facts.get("assignment_access") or variable_access(parameter_code(selector))
                    if (access and access["name"] == "outputParams" and access["path_complete"]
                            and len(access["path"]) == 1):
                        return_name = access["path"][0]
            if isinstance(return_name, str) and return_name in outputs.by_name and return_name not in outputs.ambiguous:
                returned = scope + "/return/" + return_name
                add_node(returned, "return", name=return_name, scope=scope)
                relation = "returns" if raw["elementKey"] == "ExitAction" else "assigns_output"
                add_edge(location, returned, relation, location, branch)
            if facts.get("loop_source") and facts.get("loop_item"):
                target = add_variable(variable_access(facts["loop_item"]), design_key=design_key, group_scope=scope, via=location)
                for access in expression_variable_accesses(facts["loop_source"]):
                    source = add_variable(access, design_key=design_key, group_scope=scope, via=location)
                    if source and target:
                        add_edge(source, target, "query_result_to_item", location, branch)
            called = facts.get("called_action")
            if not called:
                if raw.get("elementKey") in {"CallAction", "CallPublicAction"}:
                    unresolved.append({"via": location, "reason": "call_target_missing"})
                continue
            target_design = design
            if called["kind"] == "public":
                target_identifier = called.get("target_action_identifier")
                matches = repository.resolve_action(target_identifier) if target_identifier else []
                resolved.add(target_identifier)
                if len(matches) != 1 or matches[0].get("action_type", "public") != "public":
                    unresolved.append({"via": location, "reason": "ambiguous_or_dynamic_public_target"})
                    continue
                ref_id = str(matches[0]["ref_id"])
                public_refs[target_identifier] = ref_id
                if ref_id not in loaded:
                    if depth >= max_depth or len(loaded) >= max_actions:
                        limits.add("depth" if depth >= max_depth else "actions")
                        continue
                    try:
                        loaded[ref_id] = repository.load_design(ref_id, version=version, at_time=at_time, include_deleted=bool(at_time), include_csharp=False)
                    except Exception:
                        unresolved.append({"via": location, "reason": "callee_design_unavailable"})
                        continue
                target_design = loaded[ref_id]
                target_groups, resolution = select_groups(data(target_design).get("actionData", []), "main")
            else:
                target_key = called.get("target_group_key")
                target_groups = [candidate for candidate in data(design).get("actionData", []) if target_key and candidate.get("key") == target_key]
            if len(target_groups) != 1:
                unresolved.append({"via": location, "reason": "callee_group_unresolved"})
                continue
            target_group = target_groups[0]
            target_scope = identity(target_design) + "/" + str(target_group["key"])
            add_node(target_scope, "action_group", group_key=target_group["key"], design=identity(target_design))
            add_edge(location, target_scope, "calls", location, branch)
            declared = _Parameters(target_group, "inputParams")
            for name, expression in declared.bindings(params, location, unresolved).items():
                target = target_scope + "/variable/" + name
                add_node(target, "parameter", name=name, scope=target_scope, declaration_verified=True)
                for access in expression_variable_accesses(expression):
                    source = add_variable(access, design_key=design_key, group_scope=scope, via=location)
                    if source:
                        add_edge(source, target, "argument_to_parameter", location, branch)
            returns = _Parameters(target_group, "outputParams")
            for name, expression in returns.bindings(params, location, unresolved).items():
                source = target_scope + "/return/" + name
                target = add_variable(variable_access(expression),
                                      design_key=design_key, group_scope=scope, via=location)
                add_node(source, "return", name=name, scope=target_scope)
                if target:
                    add_edge(source, target, "return_to_caller", location, branch)
            if depth >= max_depth:
                limits.add("depth")
            elif "nodes" not in limits and "edges" not in limits:
                visit(target_design, target_group, depth + 1, ancestry | {scope})

    version = str(root_design.get("version") or version)
    if root_design.get("is_deleted") and not at_time and version == "published":
        at_time = str(root_design.get("created_time") or root_design.get("modified_time") or "") or None
        if not at_time:
            raise ValueError("historical root needs an explicit at_time for call expansion")
    if at_time and version != "published":
        raise ValueError("historical call expansion accepts published snapshots only")
    root_ref = str((root_design.get("metadata") or {}).get("ref_id") or "root")
    loaded[root_ref] = root_design
    entry_group = group if group is not None or scope == "action" else "main"
    if selection is None:
        selection = inspector.control_flow.resolve_scope(data(root_design), group=entry_group,
            node_key=node_key, start=start, end=end, scope=scope)
    root_controls = {item["group_key"]: item for item in selection["analysis"]["groups"]}
    raw_groups = data(root_design).get("actionData", [])
    entry_groups = selection["selected_groups"]
    if not any((node_key, start is not None, end is not None)):
        entry_groups = [item for item in selection["groups"]
                        if selection["selected"].get(item["group_key"]) or not item["nodes"]]
    for selected_group in entry_groups:
        key = selected_group["group_key"]
        matches = [item for item in raw_groups if str(item.get("key", "")) == key]
        if len(matches) != 1:
            unresolved.append({"reason": "entry_group_ambiguous", "group_key": key})
            continue
        visit(root_design, matches[0], 0, set(), selection["selected"][key])
    if not entry_groups:
        unresolved.append({"reason": "entry_scope_unresolved", "resolution": selection["group_resolution"],
                           "warnings": selection["scope_warnings"]})
    if step_analysis is not None:
        # Reuse the exact designs from call discovery. A draft caller still
        # invokes published public actions, not their working drafts.
        public = {}
        def source(identifier):
            ref = public_refs.get(identifier, identifier)
            if ref not in loaded or ref == root_ref:
                return None
            if ref not in public:
                selected = loaded[ref]
                if selected.get("version") == "draft":
                    try:
                        selected = repository.load_design(ref, version="published", include_deleted=False, include_csharp=False)
                    except Exception:
                        public[ref] = None
                        return None
                try:
                    public[ref] = {"ref_id": ref, "design_id": selected["design_id"],
                                   "groups": project(data(selected))}
                except (KeyError, TypeError, ValueError, AttributeError):
                    public[ref] = None
            return public[ref]

        try:
            projection = project(data(root_design))
        except (KeyError, TypeError, ValueError, AttributeError):
            projection = {}
            unresolved.append({"reason": "entry_projection_invalid"})
        keys = [item["group_key"] for item in entry_groups]
        if scope == "action" and group is None and node_key is None and start is None and end is None:
            keys = entry_keys(projection)
        rows = measure(projection, source, entries=keys, max_depth=max_depth, root_ref=root_ref)
        step_analysis.update(limit=STEP_LIMIT, scope="whole_entry", entries=rows,
                             complete=bool(rows) and all(row["complete"] for row in rows),
                             public_designs={ref: item["design_id"] for ref, item in public.items() if item})
    selected_scope = {"mode": scope, "group": entry_group, "node_key": node_key,
                      "start": start, "end": end,
                      "groups": [{"group_key": item["group_key"], "node_keys": [str(item["nodes"][index].get("key", ""))
                                  for index in sorted(selection["selected"][item["group_key"]])]}
                                 for item in entry_groups]}
    return {"schema_version": "2.0", "status": "partial" if unresolved or limits else "ok", "selected_scope": selected_scope,
            "nodes": list(nodes.values()), "edges": edges, "designs": designs, "unresolved": unresolved[:40], "limits_reached": sorted(limits), "runtime_verified": False, "database_relation_verified": False}
