from contextlib import nullcontext
from decimal import Decimal
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gxp_core.debug_samples import collect_samples
from gxp_core.debug_snapshot import load_debug_snapshot, SnapshotError
from gxp_core.debug_transfer import Receiver, send_snapshot, TransferError
from gxp_core.repository import GxpRepository


class SnapshotTests(unittest.TestCase):
    def collect(self, flag, *, expected=None, duplicate=False, platform=None):
        session = Mock()
        database = Mock()
        database.session.return_value = nullcontext(session)
        scope = {"environment":"development", "database_scope":"dev"}

        def query(sql, params=None, **kwargs):
            if sql.startswith("DESCRIBE"):
                return [{"Field":f} for f in ("id", "ref_Id", "is_publish", "isDeleted",
                                             "data", "csharp_code", "js_code")], False
            if "UNION ALL" in sql:
                return [{"action_type":"public", "ref_id":params[0], "action_code":params[0]}], False
            ref, published = params
            calls = [{"key":"caller", "elementKey":"CallPublicAction",
                      "paramsValue":{"inputParams":{"actionName":{"id":"child"}}}}] if ref == "parent" else []
            group = {"key":"main", "actionType":"js" if flag is None else "csharp", "data":calls}
            code = f'await _service.InvokeDynamicMethod("child","main",{flag},csharpDto);'
            row = {"ref_id":ref, "design_id":ref + str(published), "is_publish":published, "js_code":"generated-js",
                   "csharp_code":code, "data":json.dumps({"actionData":[group]})}
            return [row] * (2 if duplicate else 1), False

        session.query.side_effect = query
        service = SimpleNamespace(database=database, _scope=lambda:scope)
        with patch("gxp_core.debug_snapshot.request_context", return_value=nullcontext()), \
                patch("gxp_core.debug_snapshot.assert_active"), \
                patch("gxp_core.debug_snapshot.GxpReadonlyService", return_value=service):
            result = load_debug_snapshot([{"identifier":"parent","role":"draft","expected_binding":expected}],
                                         platform_is_publish=platform)
        database.session.assert_called_once_with(timeout_ms=5000, consistent_snapshot=True)
        return result

    def test_dependencies_follow_compiled_flag_not_root_role(self):
        for flag, role in (("true","published"), ("false","draft")):
            result = self.collect(flag)
            self.assertEqual(["draft", role], [a["role"] for a in result["actions"]])
            self.assertEqual("generated-js", result["actions"][0]["js_code"])
            self.assertTrue(result["complete"])
        self.assertFalse(self.collect("isDebug")["complete"])
        self.assertFalse(self.collect(None)["complete"])
        self.assertEqual("published", self.collect(None, platform=True)["actions"][1]["role"])

    def test_current_design_must_be_unique_and_match_expected(self):
        with self.assertRaises(SnapshotError):
            self.collect("true", expected={"design_id":"stale"})
        with self.assertRaises(SnapshotError):
            self.collect("true", duplicate=True)

    def test_record_limit_preserves_driver_truncation(self):
        session = Mock()
        session.query.return_value = ([{"Id":i} for i in range(500)], True)
        repo = GxpRepository(SimpleNamespace(session=lambda **kwargs:nullcontext(session)))
        repo._column_cache["Orders"] = {"id":"Id"}
        result = repo.get_records("Orders", filters=[{"field":"Id","value":1}], limit=500)
        self.assertTrue(result["truncated"])


def sample():
    return {"table":"Orders", "organization_field":"OrgId", "organization_value":"A", "columns":["Amount"],
            "filters":[{"field":"Stage", "value":"pending"}],
            "related":[{"table":"Items", "columns":["Amount"], "organization_field":"OrgId",
                        "source_columns":["Id"], "target_columns":["Parent"]}]}


class SampleTests(unittest.TestCase):
    def setUp(self):
        self.repo = Mock()
        self.repo.describe_table.return_value = {
            "truncated":False, "indexes":[{"Key_name":"PRIMARY", "Column_name":"Id", "Seq_in_index":1,"Non_unique":0}],
            "columns":[{"Field":field,"Type":"varchar(40)","Null":"NO"}
                       for field in ("Id","OrgId","Stage","Parent","Amount")]}

    def test_root_is_not_broader_filter_and_child_pages_are_complete(self):
        self.repo.get_records.side_effect = [
            {"rows":[{"Id":7,"OrgId":"A","Stage":"pending","Amount":Decimal("1.230")}],"truncated":True},
            {"rows":[{"Id":i,"OrgId":"A","Parent":7} for i in range(500)],"truncated":True},
            {"rows":[{"Id":500,"OrgId":"A","Parent":7}],"truncated":False}]
        tables = collect_samples(self.repo,[sample()])
        root = tables["Orders"]
        self.assertEqual(3, self.repo.get_records.call_args_list[0].kwargs["limit"])
        self.assertEqual("1.230", root["rows"][0]["Amount"])
        self.assertEqual(["OrgId","Id"],[f["field"] for f in root["scope"]["coverage"][0]])
        self.assertEqual(501,len(tables["Items"]["rows"]))
        self.assertEqual(["OrgId","Parent"],[f["field"] for f in tables["Items"]["scope"]["coverage"][0]])
        self.assertEqual({"field":"Id","operator":"gt","value":499},self.repo.get_records.call_args.kwargs["filters"][-1])

    def test_missing_organization_mixed_scope_secret_and_wrong_row_stop(self):
        for change in ({"organization_field":"Id"}, {"columns":["access_token"]}, {"filters":[]},
                       {"filters":[{"field":"Id", "operator":"ne", "value":7}]}):
            with self.assertRaises(ValueError):
                collect_samples(self.repo,[{**sample(), **change}])
        with self.assertRaises(ValueError):
            collect_samples(self.repo,[sample(), {**sample(),"organization_value":"B"}])
        self.repo.get_records.assert_not_called()
        self.repo.get_records.return_value = {"rows":[{"Id":1,"OrgId":"B"}],"truncated":False}
        with self.assertRaises(ValueError):
            collect_samples(self.repo,[sample()])
        self.repo.get_records.return_value = {"rows":[{"Id":1,"OrgId":"A","Stage":"PENDING"}],"truncated":False}
        with self.assertRaises(ValueError):
            collect_samples(self.repo,[sample()])


@unittest.skipUnless(os.name == "nt", "Windows local pipe")
class TransferTests(unittest.TestCase):
    def test_single_use_source_bound_and_json_only(self):
        receiver = Receiver("look")
        self.addCleanup(receiver.close)
        collector = Mock(return_value={"rows":[{"value":"x" * 100000}]})
        for ticket, role in ((receiver.ticket,"write"), ("not-a-ticket","look")):
            with self.assertRaises(TransferError):
                send_snapshot(ticket, role, collector)
        collector.assert_not_called()
        with self.assertRaises(TimeoutError):
            receiver.receive(timeout=0)
        send_snapshot(receiver.ticket,"look",collector)
        self.assertEqual(collector.return_value,receiver.receive(timeout=2))
        with self.assertRaises(TransferError):
            receiver.receive()
        with self.assertRaises(TransferError):
            send_snapshot(receiver.ticket,"look",collector)
        collector.assert_called_once()
