"""Bounded, organization-scoped business rows. Coverage describes proven rows only."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
import re
import time

from .sql_guard import validate_identifier


_SENSITIVE = re.compile(
    r"password|passwd|secret|token|authorization|credential|connectionstring|cookie|privatekey|apikey",
    re.IGNORECASE,
)
_ORG = {"orgid", "orgcode", "organizationid", "organizationcode", "companyid", "companycode"}
_ROW_BUDGET = 5000


def _field(name):
    name = validate_identifier(name)
    if _SENSITIVE.search(name.replace("_", "")):
        raise ValueError("凭据类字段不能用于调试取样。")
    return name


def _scalar(value):
    if type(value) not in (int, str) or isinstance(value, str) and (not value.strip() or len(value) > 512):
        raise ValueError("组织和业务键必须是明确的非空字符串或整数。")
    return value


def _eq(field, value):
    return {"field":_field(field), "operator":"eq", "value":_scalar(value)}


def _schema(repo, request, extra, kind, organization):
    table = _field(request["table"])
    if table.lower().startswith(("cpm_", "mysql", "sys_", "information_schema", "performance_schema")):
        raise ValueError("只允许明确的业务表；平台配置和系统表不可作为调试样本。")
    org = _field(request["organization_field"])
    if org.replace("_", "").lower() not in _ORG:
        raise ValueError("缺少可识别的机构字段，不能扩大取样范围。")
    if not 1 <= len(request["columns"]) <= 100:
        raise ValueError("请明确指定调试必需的 1–100 个业务列。")
    meta = repo.describe_table(table)
    if meta["truncated"]:
        raise ValueError("表结构证据不完整，停止取样。")
    definitions = {row["Field"]:row for row in meta["columns"]}
    indexes = defaultdict(list)
    for row in meta["indexes"]:
        if not int(row["Non_unique"]):
            if not row.get("Column_name") or row.get("Sub_part") is not None:
                raise ValueError("无法完整还原表达式或前缀唯一索引。")
            indexes[row["Key_name"]].append((int(row["Seq_in_index"]), row["Column_name"]))
    keys = {name:[field for _, field in sorted(parts)] for name, parts in indexes.items()}
    pk = keys.pop("PRIMARY", [])
    if not pk:
        raise ValueError("缺少可核实的业务主键。")
    needed = dict.fromkeys([*request["columns"], *pk, org, *extra])
    columns = {}
    for name in needed:
        field = definitions.get(_field(name))
        if not field or re.search(r"binary|blob|geometry", field["Type"], re.I):
            raise ValueError("调试列名或列类型无法核实，请核对 describe_table。")
        columns[name] = {"type":field["Type"], "nullable":field["Null"] == "YES",
                         "auto_increment":"auto_increment" in str(field.get("Extra", "")),
                         "default":field.get("Default")}
    return {"columns":columns, "pk":pk, "unique":list(keys.values()), "rows":[], "complete":True,
            "scope":{"kind":kind, "organization_field":org, "organization_value":organization, "coverage":[]}}


def collect_samples(repo, samples):
    if not 1 <= len(samples) <= 12:
        raise ValueError("每次仅允许 1–12 个明确的业务样本范围。")
    organization = _scalar(samples[0]["organization_value"])
    if any(_scalar(item["organization_value"]) != organization for item in samples):
        raise ValueError("同一次联调不能跨机构取样。")
    tables, seen = {}, defaultdict(set)
    deadline = time.monotonic() + 30
    remaining = _ROW_BUDGET

    def register(request, extra, kind):
        spec = _schema(repo, request, extra, kind, organization)
        existing = tables.setdefault(request["table"], spec)
        if (existing["columns"] != spec["columns"] or
                existing["scope"]["organization_field"] != request["organization_field"]):
            raise ValueError("同一张表的各类样本必须使用相同的列和机构键。")
        return existing

    def read(request, spec, filters, *, roots=False):
        nonlocal remaining
        table, org = request["table"], request["organization_field"]
        pk = spec["pk"]
        selected = []
        scope = [_eq(org, organization), *filters]
        cursor = []
        while True:
            if time.monotonic() >= deadline or remaining < 1:
                raise ValueError("关联范围未取全，已停止；请缩小根记录范围。")
            page = repo.get_records(table, columns=list(spec["columns"]), order_by=pk[0],
                                    filters=scope + cursor, limit=min(3 if roots else 500, remaining))
            for row in page["rows"]:
                if row.get(org) != organization:
                    raise ValueError("记录机构与指定范围不符，已停止。")
                # MySQL can coerce numeric-looking identifiers or ignore case.
                # Such rows cannot prove the requested exact business scope.
                if any(row.get(f["field"]) != f["value"] for f in filters):
                    raise ValueError("业务键与请求不完全一致，请核对字段类型和取值。")
                identity = tuple(_scalar(row[key]) for key in pk)
                row = {k:str(v) if isinstance(v, Decimal) else v for k,v in row.items()}
                selected.append(row)
                if identity not in seen[table]:
                    spec["rows"].append(row)
                    seen[table].add(identity)
                    remaining -= 1
            if roots or not page["truncated"]:
                break
            if len(pk) != 1 or not page["rows"]:
                raise ValueError("关联范围被截断，无法安全续读复合主键。")
            last_key = page["rows"][-1][pk[0]]
            if cursor and last_key == cursor[0]["value"]:
                raise ValueError("关联范围分页无法推进，未取全。")
            cursor = [{"field":pk[0], "operator":"gt", "value":last_key}]
        if roots and selected:
            # A three-row sample never proves coverage of the original broader filter.
            spec["scope"]["coverage"].extend(
                [_eq(org, organization), *[_eq(key, row[key]) for key in pk if key != org]]
                for row in selected)
        else:
            spec["scope"]["coverage"].append(scope)
        return selected

    for item in samples:
        related = item.get("related") or []
        if not 1 <= len(item["filters"]) <= 12 or len(related) > 8:
            raise ValueError("请指定 1–12 个业务等值条件，每类最多 8 个关联范围。")
        if any(f.get("operator", "eq") != "eq" for f in item["filters"]):
            raise ValueError("根记录只允许业务等值条件。")
        filters = [_eq(f["field"], f["value"]) for f in item["filters"]]
        fields = [f["field"] for f in filters]
        if item["organization_field"] in fields or len(set(fields)) != len(fields):
            raise ValueError("请单列机构条件，业务筛选字段不可重复。")
        links = [field for link in related for field in link["source_columns"]]
        root = register(item, fields + links, "root")
        rows = read(item, root, filters, roots=True)
        for link in related:
            source, target = link["source_columns"], link["target_columns"]
            if (not 1 <= len(source) == len(target) <= 8 or len(set(target)) != len(target)
                    or item["organization_field"] in source or link["organization_field"] in target):
                raise ValueError("需明确同机构内的关联业务键，不允许仅按机构扩读。")
            child = register(link, target, "related")
            keys = dict.fromkeys(tuple(_scalar(row[k]) for k in source) for row in rows)
            for values in keys:
                read(link, child, [_eq(k, v) for k,v in zip(target, values)])
    return tables
