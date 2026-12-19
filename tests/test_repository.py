from __future__ import annotations

import unittest
import hashlib
from contextlib import contextmanager

from gxp_core.repository import DesignNotFound, GxpRepository, RepositoryError, _page_similarity
from gxp_core.sql_guard import validate_readonly_sql


class FormattingSession:
    """Approximate PyMySQL's mapping interpolation for a query-only unit test."""

    def __init__(self) -> None:
        self.sql = ""
        self.params: dict[str, object] = {}
        self.rendered_sql = ""

    def query(self, sql, params, *, max_rows):
        self.sql = sql
        self.params = dict(params)
        escaped = {key: repr(value) for key, value in self.params.items()}
        self.rendered_sql = sql % escaped
        return [{"form_name": "培训矩阵申请流程"}], False


class QueueDatabase:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    @contextmanager
    def session(self, **kwargs):
        database = self

        class Session:
            def query(self, sql, params, *, max_rows):
                database.calls.append((sql, params, max_rows))
                return database.responses.pop(0), False

        yield Session()


class RepositoryTests(unittest.TestCase):
    @staticmethod
    def design_columns():
        return {name.lower(): name for name in (
            "id", "ref_Id", "is_publish", "isDeleted", "lastModificationTime", "creationTime", "data", "csharp_code",
        )}

    def test_resolved_code_reuses_verified_ref_metadata_when_loading_design(self):
        action = {"action_type": "public", "ref_id": "ref-1", "action_code": "code-1", "action_name": "verified"}
        database = QueueDatabase([
            [action],
            [{"design_id": "design-1", "is_publish": 1, "is_deleted": 0}],
            [{"design_id": "design-1", "is_publish": 1, "data": "{}", "csharp_code": "class A {}"}],
        ])
        repository = GxpRepository(database)
        repository._columns = lambda table: self.design_columns()
        resolved = repository.resolve_action("code-1")
        resolved[0]["action_name"] = "caller changed result"
        design = repository.load_design("ref-1")
        self.assertEqual(len(database.calls), 3)
        self.assertEqual(design["metadata"]["action_name"], "verified")
        design["metadata"]["action_name"] = "changed again"
        self.assertEqual(repository.action_metadata("ref-1")["action_name"], "verified")

    def test_metadata_index_does_not_hide_code_ref_alias_ambiguity(self):
        target = {"action_type": "public", "ref_id": "ref-1", "action_code": "code-1"}
        collision = {"action_type": "form", "ref_id": "ref-2", "action_code": "ref-1"}
        database = QueueDatabase([[target], [target, collision]])
        repository = GxpRepository(database)
        repository._load_form_name = lambda page_id, session: ""
        self.assertEqual(len(repository.resolve_action("code-1")), 1)
        self.assertEqual(len(repository.resolve_action("ref-1")), 2)
        self.assertEqual(len(database.calls), 2)

    def test_metadata_cache_does_not_survive_a_new_request_repository(self):
        original = {"action_type": "public", "ref_id": "ref-1", "action_code": "code-1", "action_name": "before"}
        changed = {**original, "action_name": "after"}
        first = GxpRepository(QueueDatabase([[original]]))
        first.resolve_action("code-1")
        second = GxpRepository(QueueDatabase([[changed]]))
        self.assertEqual(first.action_metadata("ref-1")["action_name"], "before")
        self.assertEqual(second.action_metadata("ref-1")["action_name"], "after")

    def test_active_copy_role_and_order_are_applied_before_reading_content(self):
        action = {"action_type": "public", "ref_id": "ref-1", "action_code": "ACTION01"}
        draft = {"design_id": "active-draft", "ref_id": "ref-1", "is_publish": 0, "is_deleted": 0, "data": "{}",
                 "csharp_sha256": hashlib.sha256(b"").hexdigest()}
        database = QueueDatabase([[action], [draft]])
        repository = GxpRepository(database)
        repository._columns = lambda table: self.design_columns()
        repository.resolve_action("ACTION01")
        result = repository.load_design("ref-1", version="draft", include_deleted=False, include_csharp=False)
        self.assertEqual("active-draft", result["design_id"])
        self.assertEqual(2, len(database.calls))
        sql, parameters, cap = database.calls[-1]
        self.assertEqual({"ref_id": "ref-1", "published": 0}, parameters)
        self.assertIn("ORDER BY `lastModificationTime` DESC, `creationTime` DESC, `id` ASC LIMIT 1", sql)
        self.assertEqual(1, cap)

    def test_pinned_design_does_not_fetch_the_metadata_history(self):
        action = {"action_type": "public", "ref_id": "ref-1", "action_code": "ACTION01"}
        archived = {"design_id": "old", "ref_id": "ref-1", "is_publish": 1, "is_deleted": 1,
                    "data": "{}", "csharp_code": ""}
        database = QueueDatabase([[action], [archived], [], [archived]])
        repository = GxpRepository(database)
        repository._columns = lambda table: self.design_columns()
        repository.resolve_action("ACTION01")
        result = repository.load_design("ref-1", design_id="old")
        self.assertEqual("old", result["design_id"])
        self.assertEqual(2, len(database.calls))
        sql, params, cap = database.calls[-1]
        self.assertEqual({"ref_id": "ref-1", "design_id": "old"}, params)
        self.assertIn("`ref_Id`=%(ref_id)s AND `id`=%(design_id)s", sql)
        self.assertEqual(1, cap)
        with self.assertRaises(DesignNotFound):
            repository.load_design("ref-1", design_id="old", include_deleted=False)
        self.assertIn("`isDeleted`=0", database.calls[-1][0])
        with self.assertRaises(DesignNotFound):
            repository.load_design("ref-1", design_id="OLD")

    def test_canvas_only_load_keeps_full_content_hash_without_transferring_csharp(self):
        source = '// 中文🙂\r\nclass A { string Name = "test"; }'
        checksum = hashlib.sha256(source.encode("utf-8")).hexdigest()
        action = {"action_type": "public", "ref_id": "ref-1", "action_code": "code-1"}
        version = {"design_id": "design-1", "is_publish": 1, "is_deleted": 0}
        designs = []
        for include_csharp in (True, False):
            row = {**version, "data": '{"canvas": []}'}
            row.update({"csharp_code": source} if include_csharp else {"csharp_sha256": checksum})
            database = QueueDatabase([[action], [version], [row]])
            repository = GxpRepository(database)
            repository._columns = lambda table: self.design_columns()
            repository.resolve_action("code-1")
            design = repository.load_design("ref-1", include_csharp=include_csharp)
            designs.append(design)
            sql = database.calls[-1][0]
            self.assertEqual("`csharp_code` AS `csharp_code`" in sql, include_csharp)
            if not include_csharp:
                self.assertIn("SHA2(CONVERT(IFNULL(`csharp_code`,'') USING utf8mb4),256)", sql)
                self.assertEqual(validate_readonly_sql(sql, "fixture").statement_type, "Select")
                self.assertNotIn("csharp_code", design)
            self.assertEqual(design["csharp_sha256"], checksum)
        self.assertEqual(designs[0]["data_sha256"], designs[1]["data_sha256"])
        self.assertEqual(designs[0]["data_json"], designs[1]["data_json"])

    def test_canvas_only_load_rejects_missing_fingerprint_instead_of_empty_code_hash(self):
        with self.assertRaisesRegex(RepositoryError, "fingerprint"):
            GxpRepository._design_row({"data": "{}"}, include_content=True, include_csharp=False)

    def test_get_records_rejects_missing_or_blank_filter_field(self) -> None:
        repository = object.__new__(GxpRepository)
        repository._columns = lambda table: {"id": "id"}

        for filters in ([{}], [{"field": ""}], [{"field": "   "}], [None]):
            with self.subTest(filters=filters):
                with self.assertRaisesRegex(ValueError, "non-empty 'field'"):
                    repository.get_records("items", filters=filters)

    def test_get_records_trims_valid_filter_field(self) -> None:
        class Database:
            @contextmanager
            def session(self, **kwargs):
                class Session:
                    def query(self, sql, params, *, max_rows):
                        self.sql = sql
                        self.params = params
                        return [], False

                yield Session()

        repository = GxpRepository(Database())
        repository._columns = lambda table: {"id": "id"}

        result = repository.get_records(
            "items", filters=[{"field": " id ", "value": 1}]
        )

        self.assertEqual([], result["rows"])

    def test_form_name_query_parameterizes_multilingual_like_pattern(self) -> None:
        repository = object.__new__(GxpRepository)
        session = FormattingSession()

        form_name = repository._load_form_name("peixunjuzhenshenqingliucheng", session)

        self.assertEqual("培训矩阵申请流程", form_name)
        self.assertEqual(
            "{multilingual}global.%",
            session.params["multilingual_name_pattern"],
        )
        self.assertEqual(
            "peixunjuzhenshenqingliucheng",
            session.params["page_id"],
        )
        self.assertIn("LIKE '{multilingual}global.%'", session.rendered_sql)

    def test_page_result_distinguishes_identifier_name_and_contains(self) -> None:
        row = {
            "page_id": "page-id",
            "route": "gangweipeixunshenqingliucheng",
            "out_id": "page-out-id",
            "application_id": "app-1",
            "raw_name": "raw-name",
            "display_name": "岗位培训申请流程",
        }

        by_route = GxpRepository._page_result(row, "gangweipeixunshenqingliucheng")
        by_id = GxpRepository._page_result(row, "page-id")
        by_out_id = GxpRepository._page_result(row, "page-out-id")
        by_name = GxpRepository._page_result(row, "岗位培训申请流程")
        by_contains = GxpRepository._page_result(row, "岗位培训申请")

        self.assertEqual("exact_identifier", by_route["matched_by"])
        self.assertEqual("exact_identifier", by_id["matched_by"])
        self.assertEqual("exact_identifier", by_out_id["matched_by"])
        self.assertEqual("exact_display_name", by_name["matched_by"])
        self.assertEqual("display_name_contains", by_contains["matched_by"])

    def test_fuzzy_page_search_ranks_three_golden_queries_first(self) -> None:
        pages = [
            {
                "page_id": "apply",
                "route": "peixunjuzhenshenqingliucheng",
                "out_id": "out-apply",
                "application_id": "app-1",
                "raw_name": "raw-apply",
                "display_name": "培训矩阵申请流程",
            },
            {
                "page_id": "revise",
                "route": "peixunjuzhenbiangengliucheng",
                "out_id": "out-revise",
                "application_id": "app-1",
                "raw_name": "raw-revise",
                "display_name": "培训矩阵修订流程",
            },
            {
                "page_id": "training",
                "route": "gangweipeixunshenqingliucheng",
                "out_id": "out-training",
                "application_id": "app-1",
                "raw_name": "raw-training",
                "display_name": "岗位培训申请流程",
            },
        ]
        expected = {
            "岗位矩阵申请": "peixunjuzhenshenqingliucheng",
            "岗位矩阵修订": "peixunjuzhenbiangengliucheng",
        }
        for query, route in expected.items():
            database = QueueDatabase([[], pages])
            repository = GxpRepository(database)
            result = repository.search_pages(query)
            self.assertEqual(route, result[0]["route"])
            self.assertEqual("chinese_bigram_similarity", result[0]["matched_by"])

        direct_database = QueueDatabase([[pages[2]]])
        direct = GxpRepository(direct_database).search_pages("岗位培训申请")
        self.assertEqual("gangweipeixunshenqingliucheng", direct[0]["route"])
        self.assertEqual("display_name_contains", direct[0]["matched_by"])

    def test_page_similarity_prefers_matching_business_operation(self) -> None:
        self.assertGreater(
            _page_similarity("岗位矩阵申请", "培训矩阵申请流程"),
            _page_similarity("岗位矩阵申请", "培训矩阵修订流程"),
        )
        self.assertGreater(
            _page_similarity("采购订单审批", "采购订单审批流程"),
            _page_similarity("采购订单审批", "采购订单编辑页面"),
        )

    def test_lists_active_page_actions_with_bounded_query(self) -> None:
        database = QueueDatabase(
            [[{"ref_id": "ref-1", "action_code": "PQDL0QlL", "action_name": "培训主题", "page_id": "route-1", "application_id": "app-1", "action_order": 1}]]
        )
        repository = GxpRepository(database)
        actions = repository.list_page_actions(
            {"route": "route-1", "page_id": "page-1", "out_id": "out-1"}
        )

        self.assertEqual("PQDL0QlL", actions[0]["action_code"])
        self.assertEqual("form", actions[0]["action_type"])
        sql, params, max_rows = database.calls[0]
        self.assertIn("isDeleted=0", sql)
        self.assertEqual(["route-1", "page-1", "out-1"], params)
        self.assertEqual(50, max_rows)

    def test_load_design_at_time_honors_requested_version_and_publish_time(self) -> None:
        repository = object.__new__(GxpRepository)
        repository.action_metadata = lambda ref_id: {"ref_id": ref_id}
        repository.get_design_versions = lambda ref_id, **kwargs: [
            {
                "design_id": "future-published",
                "version": "published",
                "is_deleted": False,
                "created_time": "2026-02-01 00:00:00",
                "modified_time": "2025-01-01 00:00:00",
                "data": "{}",
            },
            {
                "design_id": "past-published",
                "version": "published",
                "is_deleted": True,
                "created_time": "2026-01-01 00:00:00",
                "modified_time": "2026-03-01 00:00:00",
                "data": "{}",
            },
            {
                "design_id": "past-draft",
                "version": "draft",
                "is_deleted": True,
                "created_time": "2025-01-01 00:00:00",
                "modified_time": "2026-01-10 00:00:00",
                "data": "{}",
            },
        ]

        published = repository.load_design(
            "ref-1", version="published", at_time="2026-01-15 00:00:00"
        )
        draft = repository.load_design(
            "ref-1", version="draft", at_time="2026-01-15 00:00:00"
        )

        self.assertEqual("past-published", published["design_id"])
        self.assertEqual("past-draft", draft["design_id"])


if __name__ == "__main__":
    unittest.main()
