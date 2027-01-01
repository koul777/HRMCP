from __future__ import annotations

import io
import json
import math
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "src"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from ncs_mcp import server  # noqa: E402
from ncs_mcp.search import core, practitioner_phrases  # noqa: E402
from ncs_mcp.search.normalization import normalize_search_text  # noqa: E402
from scripts import load_unit_search_phrases as loader  # noqa: E402
from tests import test_ncs_search_recall as recall  # noqa: E402


QUERY = "신규 직원을 뽑기 위해 공고를 내고 서류 심사와 면접을 진행"
TARGET = "0202020101_26v1"
POST = "0202020102_26v1"
EXAM = "0202020103_26v1"
OTHER = "1501010101_26v1"
INACTIVE = "9901010101_26v1"
HINTS = ["신규 인원 뽑기", "면접을 잡고 공고·심사", "면접 일정 조율"]


class PhraseFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = self.directory / "phrases.jsonl"
        self._create_db("legacy")

    @contextmanager
    def _open_db(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def _create_db(self, storage: str) -> None:
        self.db = self.directory / f"{storage}.db"
        with self._open_db() as conn:
            recall.NcsSearchRecallTests._create_schema(conn)
            conn.execute("ALTER TABLE classifications ADD COLUMN api_usg_yn TEXT")
            conn.executemany(
                "INSERT INTO classifications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (1, "02", "경영·사무", "02", "인사", "02", "인사관리", "01", "인사조직", "1", "Y"),
                    (2, "15", "기계", "01", "가공", "01", "절삭", "01", "밀링", "2", "Y"),
                    (3, "99", "폐지", "01", "폐지", "01", "폐지", "01", "폐지", "3", "N"),
                ],
            )
            # Two different lexical hits select token-OR. Neither term occurs
            # anywhere in the target's official fields or alias.
            conn.executemany(
                "INSERT INTO competency_units VALUES (?, ?, ?, '4', ?)",
                [
                    (TARGET, "인력채용", "적합한 인재를 선발한다", 1),
                    (POST, "공고 게시", "", 1),
                    (EXAM, "심사 기준", "", 1),
                    (OTHER, "금속 절삭", "", 2),
                    # The official code must override a stale, active foreign key.
                    (INACTIVE, "이전 단위", "", 1),
                ],
            )
            conn.execute("INSERT INTO ncs_query_aliases VALUES (?, '채용', '인력채용')", (TARGET,))
            if storage == "v1":
                recall.NcsSearchRecallTests()._add_normalized_columns(conn)
            elif storage == "v2":
                recall.NcsSearchHybridRecallTests()._add_normalized_columns(conn)
            self.assertEqual(
                core._normalized_search_storage(conn), False if storage == "legacy" else storage,
            )

    def _write(self, *records: dict) -> None:
        self.source.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )

    def _load(self, hints: dict[str, list[str]]) -> None:
        self._write(*({"unit_code": code, "phrases": values} for code, values in hints.items()))
        loader.load_phrases(self.db, self.source)


class PractitionerPhraseSearchTests(PhraseFixture):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(server, "open_db", new=self._open_db))

    def test_missing_table_preserves_full_response_and_sees_a_later_table(self) -> None:
        with patch.object(practitioner_phrases, "has_phrase_table", return_value=False):
            baseline = server.search_ncs(QUERY, scope="unit")
        with patch.object(practitioner_phrases, "score_phrases", side_effect=AssertionError):
            result = server.search_ncs(QUERY, scope="unit")
        self.assertEqual(json.dumps(result), json.dumps(baseline))
        self.assertEqual(result["match_mode"], "token_or")
        self.assertEqual({item["id"] for item in result["results"]}, {POST, EXAM})
        self.assertNotIn("practitioner_phrases", result)
        self.assertTrue(all("practitioner_phrase_terms" not in item for item in result["results"]))

        with self._open_db() as conn:
            self.assertFalse(practitioner_phrases.has_phrase_table(conn))
            self._load({TARGET: HINTS})  # another connection creates the table
            self.assertTrue(practitioner_phrases.has_phrase_table(conn))

    def test_phrase_only_target_on_legacy_and_builder_storages(self) -> None:
        for storage in ("legacy", "v1", "v2"):
            with self.subTest(storage=storage):
                if storage != "legacy":
                    self._create_db(storage)
                self._load({TARGET: HINTS})
                result = server.search_ncs(QUERY, scope="unit", limit=3)
                self.assertEqual(result["practitioner_phrases"], {
                    "schema": "ncs_search_practitioner_phrases_v1",
                    "applied": True,
                    "matched_units": 1,
                    "added_candidates": 1,
                    "weight": 1.0,
                    "review_status": "auto_generated",
                    "note": "기계 생성 실무 표현으로 찾은 후보 힌트이며 NCS 공식 문구나 근거가 아님",
                })
                # Five distinct terms outweigh a single lexical name hit.
                target = result["results"][0]
                self.assertEqual(target["id"], TARGET)
                self.assertEqual(target["text"], "인력채용")
                self.assertEqual(target["path"]["major_code"], "02")
                self.assertEqual(target["match_mode"], "token_or")
                self.assertEqual(target["matched_tokens"], [])
                self.assertEqual(target["match_fields"], [])
                self.assertEqual(
                    target["practitioner_phrase_terms"], ["공고", "심사", "신규", "뽑기", "면접"],
                )
                for item in result["results"][1:]:
                    self.assertNotIn("practitioner_phrase_terms", item)
                for phrase in HINTS:
                    self.assertNotIn(phrase, json.dumps(result, ensure_ascii=False))

    def test_short_or_stronger_tier_and_non_unit_queries_are_unchanged(self) -> None:
        cases = [
            ("공고 심사 신규 면접", "unit"),
            ("올해 공고 게시 업무 관련", "unit"),
            ("신규 뽑기 서류 면접 진행", "unit"),
            (QUERY, "criteria"),
        ]
        before = [server.search_ncs(query, scope=scope) for query, scope in cases]
        self.assertEqual(before[0]["match_mode"], "token_or")
        self.assertEqual(before[1]["match_mode"], "token_and")
        self.assertIsNone(before[2]["match_mode"])
        self._load({TARGET: HINTS})
        with patch.object(practitioner_phrases, "has_phrase_table", side_effect=AssertionError):
            after = [server.search_ncs(query, scope=scope) for query, scope in cases]
        self.assertEqual(json.dumps(after), json.dumps(before))

    def test_repeated_single_term_and_internal_compounds_cannot_admit(self) -> None:
        self._load({TARGET: ["면접 일정", "면접일 정리", "재심사 사전공고"]})
        result = server.search_ncs(QUERY, scope="unit")
        self.assertNotIn(TARGET, [item["id"] for item in result["results"]])
        self.assertEqual(result["practitioner_phrases"]["added_candidates"], 0)

    def test_additional_hint_terms_are_bounded_and_leave_source_evidence_intact(self) -> None:
        selected = ["용접", "설비"]
        trace = {"용접이음부": "용접", "설비": "설비"}
        unresolved = ["교정기"]
        terms = core._practitioner_query_terms(
            "우리 회사에서 용접이음부 설비 교정기 가공물을 가공물 관리 업무를 합니다",
            selected, trace, unresolved,
        )
        self.assertEqual(terms, ["용접", "설비", "교정기", "가공물"])
        self.assertEqual(selected, ["용접", "설비"])
        self.assertEqual(unresolved, ["교정기"])
        words = [f"part{i}" for i in range(50)]
        limit = 2 * core._NCS_SEARCH_UNIT_TERM_LIMIT
        for phrase, evidence in ((" ".join(words), []), ("후속장비", words)):
            self.assertEqual(
                core._practitioner_query_terms(phrase, selected, trace, evidence),
                selected + words[:limit],
            )

    def test_phrase_agreement_requires_independent_source_terms_and_keeps_discount(self) -> None:
        match = practitioner_phrases.PhraseMatch(1.25, ["ＡＢＣ", "abc", "용접", "가공"])
        joint = {"abc", "용접"}
        self.assertEqual(core._corroborated_phrase_score(match, set()), 1.25)
        self.assertEqual(core._corroborated_phrase_score(match, {"abc", "설비"}), 1.25)
        self.assertEqual(
            core._corroborated_phrase_score(match, joint),
            1.25 + core._NCS_SEARCH_TASK_KSA_WEIGHT,
        )
        self.assertEqual(joint, {"abc", "용접"})
        for score in (0.0, 0.08):
            weak = match._replace(score=score)
            self.assertAlmostEqual(core._corroborated_phrase_score(weak, joint), 2 * score)

    def test_existing_candidate_receives_boost_without_duplicate_or_repeated_score(self) -> None:
        self.assertEqual(server.search_ncs(QUERY, scope="unit")["results"][0]["id"], POST)
        self._load({EXAM: ["면접 서류", "면접 일정", "면접 후속"]})
        with patch.object(
            core, "_rerank_ncs_unit_task_ksa_candidates", wraps=core._rerank_ncs_unit_task_ksa_candidates,
        ) as rerank:
            result = server.search_ncs(QUERY, scope="unit")
        self.assertAlmostEqual(
            rerank.call_args.args[1][EXAM], 1.0 + core._NCS_SEARCH_GENERIC_TOKEN_FACTOR,
        )
        self.assertEqual([item["id"] for item in result["results"]], [EXAM, POST])
        self.assertEqual(result["results"][0]["practitioner_phrase_terms"], ["서류", "면접"])
        self.assertEqual(result["practitioner_phrases"]["added_candidates"], 0)

    def test_inactive_and_filtered_units_do_not_count_or_compete(self) -> None:
        for storage in ("legacy", "v2"):
            with self.subTest(storage=storage):
                if storage != "legacy":
                    self._create_db(storage)
                self._load({TARGET: HINTS, INACTIVE: HINTS, OTHER: HINTS})
                result = server.search_ncs(QUERY, scope="unit")
                self.assertNotIn(INACTIVE, [item["id"] for item in result["results"]])
                self.assertEqual(result["practitioner_phrases"]["added_candidates"], 2)
                filtered = server.search_ncs(
                    QUERY, scope="unit", classification_filter={"major_name": "경영 사무"},
                )
                self.assertEqual({item["id"] for item in filtered["results"]}, {TARGET, EXAM, POST})
                self.assertEqual(filtered["practitioner_phrases"]["matched_units"], 1)
                self.assertEqual(filtered["practitioner_phrases"]["added_candidates"], 1)

    def test_full_lexical_window_keeps_admissions_and_task_scores_before_paging(self) -> None:
        with self._open_db() as conn:
            conn.executemany(
                "INSERT INTO competency_units VALUES (?, '공고 등록', '', '4', 1)",
                [(f"POST_{i:03}",) for i in range(60)],
            )
            conn.execute("INSERT INTO competency_elements VALUES (1, '인재 선발', ?)", (TARGET,))
            conn.execute("INSERT INTO performance_criteria VALUES (1, '신규 인원 면접', NULL, 1)")
        self._load({TARGET: ["공고 신규 인원", "면접 준비"]})
        with patch.object(
            core, "_rerank_ncs_unit_task_ksa_candidates", wraps=core._rerank_ncs_unit_task_ksa_candidates,
        ) as rerank:
            first = server.search_ncs(QUERY, scope="unit", limit=3)
        # 공고 occurs in 61 of 65 names, while 신규 and 면접 are both
        # phrase matches and independently present in the task text.
        self.assertAlmostEqual(
            rerank.call_args.args[1][TARGET],
            core._NCS_SEARCH_IDF_FLOOR + 2.0 + 2 * core._NCS_SEARCH_TASK_KSA_WEIGHT,
        )
        full = server.search_ncs(QUERY, scope="unit", limit=100)
        self.assertEqual(first["results"], full["results"][:3])
        self.assertIn(TARGET, [row["id"] for row in first["results"]])
        self.assertEqual(full["returned"], 63)
        self.assertEqual(first["next_offset"], 3)

    def test_compact_index_and_scan_agree_without_crossing_phrase_boundaries(self) -> None:
        self._write({
            "unit_code": TARGET, "phrases": [*HINTS, "물량 배정", "출고 처리", "ＡＢＣ·저장", "입고$설비"],
        })
        loader.load_phrases(self.db, self.source, compact=True)
        with self._open_db() as conn:
            def score(*terms):
                return practitioner_phrases.score_phrases(
                    conn, dict.fromkeys(terms, 1.0),
                    classification_join=core.unit_classification_join(conn),
                    scope_clause="", scope_params={},
                    escape_like=core._escape_ncs_search_like,
                    boundary_match=core._ncs_search_boundary_match_normalized,
                )

            terms = ("배정 출고", "물량 배정", "ＡＢＣ", "저장", "설비", "고 처")
            expected = ["물량 배정", "ＡＢＣ", "저장", "설비"]
            if conn.execute("SELECT 1 FROM pragma_module_list WHERE name='fts5'").fetchone():
                self.assertIn("MATCH", practitioner_phrases.prefix_filter(conn, terms)[0])
            indexed = score(*terms)
            self.assertEqual(indexed[TARGET].terms, expected)
            with patch.object(practitioner_phrases, "prefix_filter", return_value=("", {})):
                self.assertEqual(indexed, score(*terms))
            self.assertEqual(practitioner_phrases.prefix_filter(conn, ("물", "출고")), ("", {}))
            self.assertEqual(score("물", "출고")[TARGET].terms, ["물", "출고"])
        result = server.search_ncs(QUERY, scope="unit")
        self.assertEqual(result["results"][0]["id"], TARGET)

    def test_index_invalidation_and_rebuild_keep_new_hints_visible(self) -> None:
        self._load({TARGET: ["작업 지시"]})
        with self._open_db() as conn:
            if not conn.execute("SELECT 1 FROM pragma_module_list WHERE name='fts5'").fetchone():
                self.skipTest("SQLite without FTS5 uses the scan")
            self.assertIn("MATCH", practitioner_phrases.prefix_filter(conn, ["신규"])[0])
            conn.execute("UPDATE ncs_unit_search_phrases SET phrase_norm = '신규 면접'")
            self.assertEqual(practitioner_phrases.prefix_filter(conn, ["신규"]), ("", {}))
        self.assertIn(TARGET, [r["id"] for r in server.search_ncs(QUERY, scope="unit")["results"]])
        self._load({EXAM: ["심사 준비"]})
        with self._open_db() as conn:
            self.assertIn("MATCH", practitioner_phrases.prefix_filter(conn, ["신규"])[0])
            conn.execute("DELETE FROM ncs_unit_search_phrases WHERE unit_code = ?", (TARGET,))
            self.assertEqual(practitioner_phrases.prefix_filter(conn, ["신규"]), ("", {}))
        self.assertNotIn(TARGET, [r["id"] for r in server.search_ncs(QUERY, scope="unit")["results"]])

    def test_old_phrase_table_without_stable_id_stays_searchable(self) -> None:
        with self._open_db() as conn:
            conn.execute(
                "CREATE TABLE ncs_unit_search_phrases (unit_code TEXT, phrase TEXT, "
                "phrase_norm TEXT, model TEXT, prompt_version TEXT, review_status TEXT, "
                "generated_at TEXT, PRIMARY KEY (unit_code, phrase))"
            )
        self._load({TARGET: HINTS})
        with self._open_db() as conn:
            self.assertEqual(practitioner_phrases.prefix_filter(conn, ["신규"]), ("", {}))
        self.assertEqual(server.search_ncs(QUERY, scope="unit")["results"][0]["id"], TARGET)

    def test_frequency_is_per_visible_unit_and_respects_hard_scope(self) -> None:
        codes = [f"EXTRA_{i:02}" for i in range(24)]
        with self._open_db() as conn:
            conn.executemany(
                "INSERT INTO competency_units VALUES (?, '추가 단위', '', '4', 1)",
                [(code,) for code in codes],
            )
        self._load({
            **{code: ["검사 기록", "검사 일정"] for code in codes[:21]},
            **{code: ["문서 작성"] for code in codes[21:]},
            TARGET: ["검사 준비", "납품 검수"],
            INACTIVE: ["검사 결과"], OTHER: ["검사 서류"],
        })
        with self._open_db() as conn:
            matches = practitioner_phrases.score_phrases(
                conn, {"검사": 0.5, "납품": 1.0},
                classification_join=core.unit_classification_join(conn),
                scope_clause="c.major_code = :major", scope_params={"major": "02"},
                escape_like=core._escape_ncs_search_like,
                boundary_match=core._ncs_search_boundary_match_normalized,
            )
        self.assertEqual(len(matches), 22)
        self.assertEqual(matches[TARGET].terms, ["검사", "납품"])
        expected = 0.5 * math.log(25 / 22) / math.log(25 / 20)
        self.assertAlmostEqual(matches[TARGET].score, 1.0 + expected)
        self.assertAlmostEqual(matches[codes[0]].score, expected)
        self.assertNotIn(INACTIVE, matches)
        self.assertNotIn(OTHER, matches)

    def test_hint_promotion_from_lexical_tail_is_independent_of_page_size(self) -> None:
        with self._open_db() as conn:
            conn.executemany(
                "INSERT INTO competency_units VALUES (?, '공고 등록', '', '4', 1)",
                [(f"POST_{i:03}",) for i in range(75)],
            )
        promoted = "POST_074"
        self.assertNotIn(promoted, [
            row["id"] for row in server.search_ncs(QUERY, scope="unit", limit=50)["results"]
        ])
        self._load({promoted: HINTS, TARGET: HINTS})
        full = server.search_ncs(QUERY, scope="unit", limit=100)
        self.assertEqual(full["returned"], 78)
        self.assertEqual(full["practitioner_phrases"]["added_candidates"], 2)
        self.assertIn(promoted, [item["id"] for item in full["results"][:3]])
        for size in (7, 50, 51, 76):
            with self.subTest(page_size=size):
                offset = 0
                combined = []
                while offset is not None:
                    page = server.search_ncs(QUERY, scope="unit", limit=size, offset=offset)
                    self.assertTrue(page["results"])
                    self.assertEqual(page["practitioner_phrases"], full["practitioner_phrases"])
                    combined.extend(page["results"])
                    offset = page["next_offset"]
                    self.assertLessEqual(len(combined), full["returned"])
                self.assertEqual(combined, full["results"])
                self.assertEqual(len({row["id"] for row in combined}), 78)

    def test_only_best_twenty_new_units_are_admitted(self) -> None:
        codes = [f"ADDED_{i:02}" for i in range(21)]
        with self._open_db() as conn:
            conn.executemany(
                "INSERT INTO competency_units VALUES (?, '별도 단위', '', '4', 1)",
                [(code,) for code in codes],
            )
        self._load({**{code: ["신규 면접"] for code in codes}, TARGET: HINTS})
        result = server.search_ncs(QUERY, scope="unit", limit=50)
        self.assertEqual(result["practitioner_phrases"]["matched_units"], 22)
        self.assertEqual(result["practitioner_phrases"]["added_candidates"], 20)
        self.assertEqual(
            {item["id"] for item in result["results"]},
            {TARGET, POST, EXAM, *codes[:19]},
        )


class PractitionerPhraseLoaderTests(PhraseFixture):
    def _run_loader(self, *options: str) -> dict[str, int]:
        output = io.StringIO()
        with redirect_stdout(output):
            status = loader.main(["--db", str(self.db), "--phrases", str(self.source), *options])
        self.assertEqual(status, 0)
        return json.loads(output.getvalue())

    def test_canonical_database_refused_before_connect(self) -> None:
        canonical = ROOT / "data" / "processed" / ".." / "processed" / "ncs.db"
        error = io.StringIO()
        with patch.object(sqlite3, "connect") as connect, redirect_stderr(error):
            with self.assertRaises(SystemExit) as caught:
                loader.main(["--db", str(canonical), "--phrases", str(self.source), "--replace"])
        self.assertNotEqual(caught.exception.code, 0)
        self.assertIn("canonical", error.getvalue())
        connect.assert_not_called()

    def test_first_line_wins_cleaning_unknown_status_and_metadata(self) -> None:
        self._write(
            {
                "unit_code": TARGET,
                "phrases": ["  ＡＢＣ·면접  ", "ＡＢＣ·면접", "", "  ", "가" * 80, "나" * 81,
                            "외부감사人来 전에 장부 정리", "운영 전략案 작성하기", "CCTV 녹화본 점검"],
                "review_status": "untrusted",
                "model": "local",
                "prompt_version": "unit_phrases_v1",
                "generated_at": "2026-12-20T00:00:00+00:00",
            },
            {"unit_code": TARGET, "phrases": ["두 번째 작업자"]},
            {"unit_code": OTHER, "phrases": []},
            {"unit_code": "UNKNOWN", "phrases": ["없는 단위"]},
        )
        self.assertEqual(self._run_loader(), {
            "units_loaded": 1, "phrases_loaded": 3,
            "skipped_unknown_units": 1, "duplicate_unit_lines": 1,
            "dropped_foreign_script_phrases": 2,
        })
        with self._open_db() as conn:
            rows = conn.execute("SELECT * FROM ncs_unit_search_phrases").fetchall()
        self.assertEqual({row["phrase"] for row in rows}, {"ＡＢＣ·면접", "가" * 80, "CCTV 녹화본 점검"})
        for row in rows:
            self.assertEqual(row["unit_code"], TARGET)
            self.assertEqual(row["phrase_norm"], normalize_search_text(row["phrase"]))
            self.assertEqual(row["review_status"], "auto_generated")
            self.assertEqual(row["model"], "local")
            self.assertEqual(row["prompt_version"], "unit_phrases_v1")
            self.assertEqual(row["generated_at"], "2026-12-20T00:00:00+00:00")

    def test_insert_ignore_and_replacement_only_touch_hints(self) -> None:
        self._load({TARGET: ["기존 문구"], OTHER: ["다른 단위"]})
        self._write({"unit_code": TARGET, "phrases": ["기존 문구", "추가 문구"], "model": "new"})
        self.assertEqual(self._run_loader()["phrases_loaded"], 1)
        self.assertEqual(self._run_loader()["phrases_loaded"], 0)
        with self._open_db() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ncs_unit_search_phrases").fetchone()[0], 3)
            self.assertIsNone(conn.execute(
                "SELECT model FROM ncs_unit_search_phrases WHERE phrase = '기존 문구'"
            ).fetchone()[0])
        self.assertEqual(self._run_loader("--replace")["phrases_loaded"], 2)
        with self._open_db() as conn:
            rows = conn.execute("SELECT unit_code, model FROM ncs_unit_search_phrases").fetchall()
            self.assertEqual([tuple(row) for row in rows], [(TARGET, "new"), (TARGET, "new")])
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM competency_units").fetchone()[0], 5)
            self.assertEqual(conn.execute("SELECT alias_text FROM ncs_query_aliases").fetchone()[0], "채용")

    def test_compact_format_deduplicates_and_rejects_incremental_loads(self) -> None:
        self._write({"unit_code": TARGET, "phrases": ["ＡＢＣ·검사", "abc 검사", "!!!", "수량 확인"]})
        self.assertEqual(self._run_loader("--compact")["phrases_loaded"], 2)
        with self.assertRaisesRegex(ValueError, "complete set"):
            loader.load_phrases(self.db, self.source, compact=True)
        with self.assertRaisesRegex(ValueError, "format mismatch"):
            loader.load_phrases(self.db, self.source, replace=True)
        with self._open_db() as conn:
            row = conn.execute("SELECT * FROM ncs_unit_search_phrases").fetchone()
            self.assertEqual(row["phrase_norm"], "abc 검사\n수량 확인")
            self.assertEqual(row["review_status"], "auto_generated")
        self._write({"unit_code": OTHER, "phrases": ["재고 조사"]})
        self.assertEqual(self._run_loader("--compact", "--replace")["phrases_loaded"], 1)
        with self._open_db() as conn:
            self.assertEqual(conn.execute("SELECT unit_code FROM ncs_unit_search_phrases").fetchone()[0], OTHER)

    def test_index_failure_rolls_back_table_and_previous_ready_state(self) -> None:
        self._load({TARGET: ["변경 전"]})
        self._write({"unit_code": OTHER, "phrases": ["변경 후"]})
        with self._open_db() as conn:
            before = practitioner_phrases.prefix_filter(conn, ["변경"])
        with patch.object(loader, "_build_prefix_index", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                loader.load_phrases(self.db, self.source, replace=True)
        with self._open_db() as conn:
            self.assertEqual(conn.execute("SELECT phrase FROM ncs_unit_search_phrases").fetchone()[0], "변경 전")
            self.assertEqual(practitioner_phrases.prefix_filter(conn, ["변경"]), before)

    def test_failed_first_load_leaves_no_table(self) -> None:
        self.source.write_text(
            json.dumps({"unit_code": TARGET, "phrases": ["신규 면접"]}, ensure_ascii=False) + "\n{broken\n",
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            loader.load_phrases(self.db, self.source)
        with self._open_db() as conn:
            self.assertFalse(practitioner_phrases.has_phrase_table(conn))

    def test_failed_replacement_rolls_back(self) -> None:
        self._load({TARGET: ["기존 문구"]})
        self._write({"unit_code": OTHER, "phrases": ["추가 문구"]})
        with self.source.open("a", encoding="utf-8") as source:
            source.write('{"unit_code":')
        with self.assertRaises(ValueError):
            loader.load_phrases(self.db, self.source, replace=True)
        with self._open_db() as conn:
            rows = conn.execute("SELECT phrase FROM ncs_unit_search_phrases").fetchall()
            self.assertEqual([row[0] for row in rows], ["기존 문구"])


if __name__ == "__main__":
    unittest.main()
