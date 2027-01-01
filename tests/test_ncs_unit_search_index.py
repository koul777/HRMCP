"""A candidate filter must preserve the entire response and fail open on staleness."""

from __future__ import annotations

import shutil
import sqlite3
import sys
import unittest
import unicodedata
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for folder in (ROOT, ROOT / "src"):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from ncs_mcp import server  # noqa: E402
from ncs_mcp.search import core, unit_evidence  # noqa: E402
from ncs_mcp.search.prefix_index import UNIT_PREFIX_FTS, UNIT_PREFIX_MAP, unit_prefix_state  # noqa: E402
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

    def test_exact_official_spellings_survive_raw_prefilter_and_scope(self):
        rows = [
            ("ALPHA", "고압ㆍ가스검사"), ("BETA", "CO₂ 측정"), ("GAMMA", "계측·교정"),
            ("DELTA", "계측/교정"), ("EPSILON", "조립(후공정) 준비"),
        ]
        with self._open_db() as conn:
            conn.executemany("INSERT INTO competency_units VALUES (?, ?, '', '4', 1)", rows)
            conn.execute(
                "UPDATE competency_units SET unit_name_raw = '사용ㆍ종료' WHERE unit_code = ?",
                (fixtures.INACTIVE,),
            )
        for indexed in (False, True):
            if indexed:
                builder.build_index(self.db)
            for code, name in rows:
                queries = [name, unicodedata.normalize("NFD", name)]
                if code not in {"GAMMA", "DELTA"}:
                    queries.extend([core.normalize_search_text(name), f"다음 업무를 찾아줘: {name}"])
                for query in queries:
                    with self.subTest(indexed=indexed, query=query):
                        result = server.search_ncs(query, scope="unit", limit=1)
                        self.assertEqual(result["results"][0]["id"], code)
                        self.assertEqual(result["match_mode"], "phrase")
                        scoped = server.search_ncs(
                            query, scope="unit", classification_filter={"major_code": "15"},
                        )
                        self.assertNotIn(code, [r["id"] for r in scoped["results"]])
            hidden = server.search_ncs("사용ㆍ종료", scope="unit")
            self.assertNotIn(fixtures.INACTIVE, [r["id"] for r in hidden["results"]])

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

    def _seed_evidence(self):
        with self._open_db() as conn:
            conn.execute("INSERT INTO competency_elements VALUES (100, '절차', ?)", (fixtures.TARGET,))
            conn.execute(
                "INSERT INTO performance_criteria VALUES (100, ?, ?, 100)",
                ("ＡＬＰＨＡ Straße", "가나·다라 신호$배관"),
            )
            conn.execute(
                "INSERT INTO ksa_items VALUES (100, 'knowledge', ?, ?, 100)",
                ("고압기기 진단—교정", "카페 cafe\u0301 ABC_123"),
            )

    def test_task_and_ksa_index_preserves_boundary_scores_and_falls_back_for_phrases(self):
        self._seed_evidence()
        source = self.db
        codes = [fixtures.TARGET, fixtures.POST]
        queries = (
            ["alpha", "strasse"], ["가나", "다라", "배관"], ["고압", "교정", "진단"],
            ["카페", "café"], ["기기", "압기", "strasse"], ["alpha strasse", "교정"],
            ["strasse 가나", "교정"], ["고압기기", "고압", "진단", "진단"],
        )

        def scores():
            output = []
            with self._open_db() as conn:
                for terms in queries:
                    joint, matches = {}, {}
                    values = core._ncs_search_unit_task_ksa_scores(
                        conn, codes, terms, joint_scores=joint, joint_matches=matches,
                    )
                    output.append((values, joint, matches))
            return output

        for mode in ("legacy", "v1", "v2"):
            with self.subTest(mode=mode):
                self.db = self.directory / f"word-index-{mode}.db"
                shutil.copyfile(source, self.db)
                with self._open_db() as conn:
                    if mode == "v1":
                        fixtures.recall.NcsSearchRecallTests()._add_normalized_columns(conn)
                    elif mode == "v2":
                        fixtures.recall.NcsSearchHybridRecallTests()._add_normalized_columns(conn)
                before = scores()
                self.assertEqual(before[4][0][fixtures.TARGET], 0)
                self.assertEqual(before[6][0][fixtures.TARGET], 0)
                self.assertGreater(before[5][0][fixtures.TARGET], 0)
                summary = builder.build_index(self.db, with_task_evidence=True)
                self.assertEqual(summary["task_evidence_documents"], 4)
                with self._open_db() as conn:
                    conn.execute("VACUUM")
                    rows = unit_evidence.indexed_words(conn, codes, ["alpha"], mode)
                    self.assertIn("strasse", rows[fixtures.TARGET][0])
                    self.assertEqual(rows[fixtures.POST], [""])
                    self.assertIsNone(unit_evidence.indexed_words(conn, codes, ["alpha strasse"], mode))
                    self.assertIsNone(unit_evidence.indexed_words(conn, codes, ["alpha"], "other"))
                    self.assertIsNone(unit_evidence.indexed_words(conn, [fixtures.INACTIVE], ["a"], mode))
                self.assertEqual(scores(), before)

    def test_stale_or_incomplete_unit_evidence_uses_source_and_rollback_restores_index(self):
        self._seed_evidence()
        builder.build_index(self.db, with_task_evidence=True)
        with self._open_db() as conn:
            def read():
                return unit_evidence.indexed_words(conn, [fixtures.TARGET], ["alpha"], False)

            before = read()
            self.assertIsNotNone(before)
            for sql in (
                "INSERT INTO performance_criteria VALUES (101, '신규 절차', NULL, 100)",
                "DELETE FROM competency_elements WHERE element_id = 100",
                "INSERT INTO ksa_items VALUES (101, 'skill', '추가 실습', NULL, 100)",
                "UPDATE classifications SET api_usg_yn = 'N' WHERE major_code = '02'",
                f"DELETE FROM {unit_evidence.EVIDENCE_WORDS}",
            ):
                conn.execute("SAVEPOINT edit")
                conn.execute(sql)
                self.assertIsNone(read())
                conn.execute("ROLLBACK TO edit")
                conn.execute("RELEASE edit")
                self.assertEqual(read(), before)
            conn.execute("INSERT INTO performance_criteria VALUES (102, '신규 실습', NULL, 100)")
            score = core._ncs_search_unit_task_ksa_scores(conn, [fixtures.TARGET], ["신규", "실습"])
            self.assertGreater(score[fixtures.TARGET], 0)
        builder.build_index(self.db, with_task_evidence=True)
        with self._open_db() as conn:
            self.assertIn("신규", unit_evidence.indexed_words(
                conn, [fixtures.TARGET], ["신규"], False,
            )[fixtures.TARGET][0])
        builder.build_index(self.db)
        with self._open_db() as conn:
            self.assertIsNone(unit_evidence.indexed_words(conn, [fixtures.TARGET], ["alpha"], False))

    def test_evidence_index_rollback_and_unreadable_data_keep_the_base_query_available(self):
        self._seed_evidence()
        builder.build_index(self.db, with_task_evidence=True)
        with patch.object(builder, "_unit_evidence_documents", side_effect=ValueError("interrupted")):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                builder.build_index(self.db, with_task_evidence=True)
        with self._open_db() as conn:
            self.assertIsNotNone(unit_evidence.indexed_words(conn, [fixtures.TARGET], ["alpha"], False))
            conn.execute(f"UPDATE {unit_evidence.EVIDENCE_STATE} SET dictionary = X'0102'")
            self.assertIsNone(unit_evidence.indexed_words(conn, [fixtures.TARGET], ["alpha"], False))
            score = core._ncs_search_unit_task_ksa_scores(conn, [fixtures.TARGET], ["alpha", "strasse"])
            self.assertGreater(score[fixtures.TARGET], 0)
            conn.execute(f"DROP TABLE {unit_evidence.EVIDENCE_WORDS}")
            self.assertIsNone(unit_evidence.indexed_words(conn, [fixtures.TARGET], ["alpha"], False))

    def test_indexed_scope_uses_the_active_path_even_with_a_stale_foreign_key(self):
        with self._open_db() as conn:
            conn.execute("UPDATE competency_units SET classification_id = 1 WHERE unit_code = ?", (fixtures.OTHER,))
            core._register_ncs_search_udfs(conn)
            self.assertFalse(core._ncs_search_has_exact_unit_name(conn, "이전 단위", {}))
            self.assertTrue(core._ncs_search_has_exact_unit_name(conn, "금속 절삭", {"major_code": "15"}))
            self.assertFalse(core._ncs_search_has_exact_unit_name(conn, "금속 절삭", {"major_code": "02"}))
            conn.execute(
                f"CREATE TABLE {UNIT_PREFIX_MAP} (unit_id INTEGER PRIMARY KEY, unit_code TEXT UNIQUE)"
            )
        def lookup():
            return [
                server.search_ncs("금속 절삭", scope=scope, classification_filter={"major_code": major})
                for scope in ("all", "unit") for major in ("02", "15")
            ]

        before = lookup()
        self.assertEqual(before[-1]["results"][0]["id"], fixtures.OTHER)
        builder.build_index(self.db)
        self.assertEqual(lookup(), before)
        with self._open_db() as conn:
            self.assertEqual(conn.execute(
                f"SELECT classification_id FROM {UNIT_PREFIX_MAP} WHERE unit_code = ?", (fixtures.OTHER,),
            ).fetchone()[0], 2)
            conn.execute(
                f"UPDATE {UNIT_PREFIX_MAP} SET classification_id = 1 WHERE unit_code = ?", (fixtures.OTHER,),
            )
            self.assertEqual(unit_prefix_state(conn, False), (False, None))
        self.assertEqual(lookup(), before)

    def test_raw_catalog_idf_equals_sql_for_repeats_substrings_and_hard_filters(self):
        with self._open_db() as conn:
            conn.executemany("INSERT INTO competency_units VALUES (?, ?, '', '4', 1)", [
                ("A", "재가공가공"), ("B", "가공 1580 검사"), ("C", "가공\0비가시"),
                ("D", "가"), ("E", "공"), ("F", "ＡＢＣ"), ("G", "A_%B"),
            ])
            core._register_ncs_search_udfs(conn)
            lexicon = core._ncs_search_unit_lexicon(conn)
            self.assertEqual(lexicon.raw_name_frequency("가공"), 3)
            self.assertEqual(lexicon.raw_name_frequency("비가시"), 0)
            for tokens in (["가공", "재가", "158", "가공", "비가시"], ["가공", "abc", "_%", "ＡＢＣ"]):
                for filters in ({}, {"major_code": "02"}, {"major_code": "15"}):
                    with self.subTest(tokens=tokens, filters=filters):
                        sql = core._ncs_search_token_idf_weights(conn, tokens, filters)
                        self.assertEqual(sql, core._ncs_search_token_idf_weights(
                            conn, tokens, filters, lexicon=lexicon,
                        ))

    def test_unit_lexicon_excludes_rolled_back_and_stale_wal_edits(self):
        with self._open_db() as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
            conn.execute("PRAGMA wal_autocheckpoint=0")
            before = core._ncs_search_unit_lexicon(conn)
            conn.execute("UPDATE competency_units SET unit_name_raw='미확정' WHERE unit_code = ?", (fixtures.POST,))
            self.assertIn("미확정", core._ncs_search_unit_lexicon(conn).literal_names)
            conn.rollback()
            self.assertNotIn("미확정", core._ncs_search_unit_lexicon(conn).literal_names)
            with self._open_db() as other:
                other.execute("UPDATE competency_units SET unit_name_raw='검사·보정' WHERE unit_code = ?", (fixtures.POST,))
            after = core._ncs_search_unit_lexicon(conn)
            self.assertIsNot(before, after)
            self.assertIn("검사 보정", after.literal_names)
            self.assertEqual(after.raw_name_frequency("보정"), 1)

    def test_three_character_prefix_never_joins_aliases_across_whitespace(self):
        with self._open_db() as conn:
            conn.execute("INSERT INTO ncs_query_aliases VALUES (?, '가나', '다라')", (fixtures.POST,))
        samples = ["가나 다라", "금속 절삭", "공고 게시", "공고게시", "절삭", "금속절", fixtures.TARGET]
        before = [server.search_ncs(q, scope="unit") for q in samples]
        self.assertEqual(before[0]["results"][0]["id"], fixtures.POST)
        builder.build_index(self.db)
        self.assertEqual(before, [server.search_ncs(q, scope="unit") for q in samples])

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
