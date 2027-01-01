"""A candidate filter must preserve the entire response and fail open on staleness."""

from __future__ import annotations

import sqlite3
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "src"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from ncs_mcp import server  # noqa: E402
from ncs_mcp.search import core  # noqa: E402
from ncs_mcp.search.prefix_index import UNIT_PREFIX_FTS, unit_prefix_state  # noqa: E402
from scripts import build_ncs_unit_search_index as builder  # noqa: E402
from tests import test_ncs_search_practitioner_phrases as fixtures  # noqa: E402


class UnitPrefixIndexTests(fixtures.PhraseFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(server, "open_db", new=self._open_db))
        with self._open_db() as conn:
            if not conn.execute("SELECT 1 FROM pragma_module_list WHERE name='fts5'").fetchone():
                self.skipTest("SQLite without FTS5 uses ordinary search")

    def test_prefix_filter_preserves_entire_response_in_all_projections(self):
        queries = (
            ("인력채용", None), ("인사조직", None), ("공고 심사", None),
            ("공고 심사", {"major_code": "15"}), ("공고 심사", {"major_name": "경영 사무"}),
            (fixtures.QUERY, None), (fixtures.TARGET, None), ("채용", None),
            ("인력 채용", None), ("인재를 선발한다", None), ("공고를 게시하고", None),
            ("금속", None), ("공", None), ("한 글 자", None), ("없는 단어", None),
            ("면접과 채용 공고", None), ("폐지", None), ("이전 단위", None),
        )

        def responses():
            return [
                server.search_ncs(query, scope="unit", limit=2, offset=offset, classification_filter=scope)
                for query, scope in queries for offset in (0, 2)
            ]

        for mode in ("legacy", "v1", "v2"):
            with self.subTest(mode=mode):
                if mode != "legacy":
                    self._create_db(mode)
                self._load({fixtures.TARGET: fixtures.HINTS, fixtures.INACTIVE: fixtures.HINTS})
                before = responses()
                summary = builder.build_index(self.db)
                self.assertEqual(summary, {"storage": mode, "visible_units": 4, "visible_hint_units": 1})
                with patch.object(core, "_unit_prefix_tiers", wraps=core._unit_prefix_tiers) as filtered:
                    self.assertEqual(responses(), before)
                    self.assertTrue(filtered.called)
                with self._open_db() as conn:
                    conn.execute("VACUUM")
                    self.assertEqual(unit_prefix_state(conn, mode), (True, 1))
                    self.assertEqual(unit_prefix_state(conn, "other"), (False, None))
                self.assertEqual(responses(), before)

    def test_unindexed_or_term_and_optional_expansion_do_not_drop_rows(self):
        with self._open_db() as conn:
            conn.executemany(
                "INSERT INTO competency_units VALUES (?, ?, ?, '3', 1)",
                [("X1", "ＡＢＣ 센서", "검사 기준"), ("X2", "접수 상담", "문의 사항")],
            )
            conn.execute("INSERT INTO ncs_query_aliases VALUES ('X1', '접수', '처리')")
            conn.execute("INSERT INTO ncs_query_aliases VALUES ('X2', '건', '확인')")
            fixtures.recall.NcsSearchRecallTests()._add_normalized_columns(conn)
        queries = ["공고 접수", "abc 센서", "처리", "심사 문의", "건 확인", "건 접수", "X1"]
        before = [server.search_ncs(q, scope="unit") for q in queries]
        self.assertEqual(before[1]["results"][0]["id"], "X1")
        builder.build_index(self.db)
        self.assertEqual([server.search_ncs(q, scope="unit") for q in queries], before)
        tiers = core._ncs_search_tier_predicates(("cu.unit_name_raw",), "가 검사", ["가", "검사"])
        filtered = core._unit_prefix_tiers(tiers, False)
        by_tier = {tier: where for tier, where, *_ in filtered}
        self.assertIn(UNIT_PREFIX_FTS, by_tier[1])
        self.assertNotIn(UNIT_PREFIX_FTS, by_tier[3])

    def test_edits_invalidate_scope_or_hint_statistics_before_rebuild(self):
        self._load({fixtures.TARGET: fixtures.HINTS})
        builder.build_index(self.db)
        with self._open_db() as conn:
            conn.execute("DELETE FROM ncs_unit_search_phrases")
            self.assertEqual(unit_prefix_state(conn, False), (True, None))
            conn.execute("UPDATE classifications SET api_usg_yn = 'Y' WHERE major_code = '99'")
            self.assertEqual(unit_prefix_state(conn, False), (False, None))
        self.assertEqual(server.search_ncs("이전 단위", scope="unit")["results"][0]["id"], fixtures.INACTIVE)
        self.assertEqual(builder.build_index(self.db)["visible_units"], 5)
        with self._open_db() as conn:
            conn.execute("INSERT INTO ncs_query_aliases VALUES (?, '중량오차', '')", (fixtures.OTHER,))
            self.assertEqual(unit_prefix_state(conn, False), (False, None))
        self.assertEqual(server.search_ncs("중량오차", scope="unit")["results"][0]["id"], fixtures.OTHER)
        builder.build_index(self.db)
        with self._open_db() as conn:
            conn.execute("UPDATE competency_units SET unit_name_raw = '새명칭' WHERE unit_code = ?", (fixtures.POST,))
            self.assertEqual(unit_prefix_state(conn, False), (False, None))
        self.assertEqual(server.search_ncs("새명칭", scope="unit")["results"][0]["id"], fixtures.POST)

    def test_rollback_on_failure_and_fallback_when_table_missing(self):
        before = server.search_ncs("공고 심사", scope="unit")
        builder.build_index(self.db)
        with patch.object(builder, "prefix_fts_document", side_effect=ValueError("injected")):
            with self.assertRaises(ValueError):
                builder.build_index(self.db)
        with self._open_db() as conn:
            self.assertEqual(unit_prefix_state(conn, False), (True, None))
        self.assertEqual(server.search_ncs("공고 심사", scope="unit"), before)
        with self._open_db() as conn:
            conn.execute(f"DROP TABLE {UNIT_PREFIX_FTS}")
            self.assertEqual(unit_prefix_state(conn, False), (False, None))
        self.assertEqual(server.search_ncs("공고 심사", scope="unit"), before)

    def test_index_refuses_canonical_copy_and_hardlinks(self):
        link = self.db.with_name("link.db")
        link.hardlink_to(self.db)
        with patch.object(builder, "CANONICAL_DB", self.db), patch.object(sqlite3, "connect") as connect:
            for path in (self.db, link):
                with self.assertRaisesRegex(ValueError, "canonical"):
                    builder.build_index(path)
            connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
