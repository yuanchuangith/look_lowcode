from __future__ import annotations

import json
import unittest

from gxp_core.canvas_budget import payload_size
from gxp_core.diagnostic_output import diagnostic_page


class DiagnosticContinuationBudgetTests(unittest.TestCase):
    def collect(self, records, envelope, section):
        def wrap(page):
            result = dict(page)
            if page.get("next_cursor"):
                result["next_read"] = {"tool": "read", "arguments": {
                    "cursor": page["next_cursor"], "binding": "b" * 5500,
                }}
            return result

        cursor, chunks = None, []
        while True:
            page = diagnostic_page(records, identity=[records, envelope], envelope=envelope,
                response_detail="full", max_output_bytes=8192, cursor=cursor, wrap_response=wrap)
            self.assertLessEqual(payload_size(page), 8192)
            value = page.get(section)
            if value:
                self.assertEqual(sum(map(len, chunks)), value["offset"])
                chunks.append(value["text"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        return json.loads("".join(chunks))

    def test_record_fragments_include_actual_wrapped_continuation_cost(self):
        record = {"body": "r" * 20000}
        self.assertEqual(record, self.collect([record], {"context": "c" * 1800}, "record_value_page"))

    def test_envelope_fragments_include_actual_wrapped_continuation_cost(self):
        envelope = {"context": "c" * 20000}
        self.assertEqual(envelope, self.collect([{"id": 1}], envelope, "envelope_value_page"))


if __name__ == "__main__":
    unittest.main()
