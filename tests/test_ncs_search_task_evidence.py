"""Query words that no unit name or definition contains are looked up in official task wording."""
from __future__ import annotations

import re
import sqlite3
import tempfile
import unicodedata
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from ncs_mcp import server
from ncs_mcp.db import connect, initialize_database
from ncs_mcp.search import core, task_evidence
from ncs_mcp.search.prefix_index import PREFIX_FTS_TABLES, prefix_fts_document

from test_public_mcp_payload_contracts import _insert_classification, _insert_unit

HR, SALES = "02", "03"
# code (its first eight digits must name the classification), name, definition, major, criteria, ksa
UNITS = (
    ("0201010201_24v1", "임금대장관리", "급여를 관리하는 능력이다.", HR,
     ("인사발령 내용을 대장에 반영할 수 있다.", "사회보험 취득신고를 할 수 있다."), ("사회보험 관련 법",)),
    ("0201010202_24v1", "퇴직업무지원", "퇴직 절차를 돕는 능력이다.", HR, ("퇴직 서류를 받을 수 있다.",), ("퇴직금 계산 지식",)),
    ("0201010203_24v1", "인재선발", "인재를 뽑는 능력이다.", HR, ("지원 서류를 확인할 수 있다.",), ("면접 기법",)),
    ("0201010204_24v1", "출장지원", "출장 계획을 돕는 능력이다.", HR, ("일정을 정할 수 있다.",), ("교통 지식",)),
    ("0301010301_24v1", "보험 상품 인가", "보험 상품을 인가받는 능력이다.", SALES, ("신고 서류를 낼 수 있다.",), ("보험 약관 지식",)),
    ("0301010302_24v1", "지방세 신고", "지방세를 신고하는 능력이다.", SALES, ("세액을 계산할 수 있다.",), ("세법 지식",)),
    ("0301010303_24v1", "매장 배치", "매장을 배치하는 능력이다.", SALES, ("인사발령 게시물을 붙일 수 있다.",), ("진열 지식",)),
    ("0301010304_24v1", "봉제작업", "봉제 기계로 옷을 만드는 능력이다.", SALES, ("원단을 자를 수 있다.",), ("원단 지식",)),
    ("0301010305_24v1", "장비운영", "장비를 다루는 능력이다.", SALES, ("장비를 켤 수 있다.",), ("장비 지식",)),
    ("0301010306_24v1", "구직자 발굴", "구직자를 찾는 능력이다.", SALES, ("구직자를 만날 수 있다.",), ("구직자 지식",)),
    ("0301010307_24v1", "시험 진행", "시험을 진행하는 능력이다.", SALES, ("시험장을 열 수 있다.",), ("시험 지식",)),
    ("0301010308_24v1", "인공지능 운영", "인공지능을 운영하는 능력이다.", SALES, ("모델을 돌릴 수 있다.",), ("모델 지식",)),
)


MANY_UNITS = tuple(
    (f"02010102{index:02d}_24v1", f"급여처리{index:02d}", "급여를 다루는 능력이다.", HR, ("인사발령 내용을 반영할 수 있다.",), ("급여 지식",))
    for index in range(1, 26)
)


def build(path: Path, units: tuple = UNITS) -> None:
    conn = connect(path)
    try:
        initialize_database(conn)
        classes = {
            HR: _insert_classification(conn, major_code=HR, major_name="경영 사무", sub_code="02", sub_name="인사", duty_definition="사람 일이다."),
            SALES: _insert_classification(conn, major_code=SALES, major_name="영업", sub_code="03", sub_name="영업", duty_definition="파는 일이다."),
        }
        for code, name, definition, major, criteria, ksa in units:
            element_id = _insert_unit(conn, unit_code=code, unit_name=name, classification_id=classes[major], definition=definition)[0]
            conn.executemany(
                "INSERT INTO performance_criteria(element_id, criteria_no, criteria_text_raw) VALUES (?, ?, ?)",
                [(element_id, str(i), text) for i, text in enumerate(criteria, 1)],
            )
            conn.executemany(
                "INSERT INTO ksa_items(element_id, ksa_type_code, ksa_type_name, ksa_no, ksa_text_raw) VALUES (?, '01', 'knowledge', ?, ?)",
                [(element_id, str(i), text) for i, text in enumerate(ksa, 1)],
            )
        conn.commit()
    finally:
        conn.close()


class FixtureCase(unittest.TestCase):
    units = UNITS

    @classmethod
    def setUpClass(cls) -> None:
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.db_path = Path(temp.name) / "ncs.db"
        build(cls.db_path, cls.units)

        @contextmanager
        def open_fixture():
            conn = connect(cls.db_path)
            try:
                yield conn
            finally:
                conn.close()

        patcher = patch.object(server, "open_db", new=open_fixture)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    def names(self, query: str, **kwargs: object) -> list[str]:
        return [row["text"] for row in server.search_ncs(query=query, scope="unit", **kwargs)["results"]]


class ManyUnitsTests(FixtureCase):
    units = MANY_UNITS

    def test_pages_reach_every_unit_found_by_task_wording(self) -> None:
        pages = [server.search_ncs(query="인사발령", scope="unit", limit=10, offset=offset) for offset in (0, 10, 20)]
        self.assertEqual([page["returned"] for page in pages], [10, 10, 5])
        self.assertEqual([page["next_offset"] for page in pages], [10, 20, None])
        self.assertEqual(len({row["id"] for page in pages for row in page["results"]}), len(MANY_UNITS))

    def test_a_word_naming_the_classification_needs_no_task_lookup(self) -> None:
        with patch.object(task_evidence, "find_units", side_effect=AssertionError("scanned")):
            response = server.search_ncs(query="인사", scope="unit", classification_filter={"major_code": HR})
        self.assertEqual(response["match_mode"], "phrase")


class OfficialWordTests(FixtureCase):
    units = UNITS + (
        ("0301010309_24v1", "폐기물 고형화", "폐기물을 굳히는 능력이다.", SALES, ("폐기물을 굳힐 수 있다.",), ("폐기물 지식",)),
        ("0201010205_24v1", "여가 지원", "노인의 여가를 돕는 능력이다.", HR, ("고령화 현황을 정리할 수 있다.",), ("여가 지식",)),
        ("0201010206_24v1", "교통 계획", "교통을 계획하는 능력이다.", HR, ("도로를 살필 수 있다.",), ("고령화 추세",)),
    )

    def test_a_word_of_official_text_is_not_a_misspelling(self) -> None:
        # 고령화 differs from 고형화 by one letter and used to be answered as that.
        found = server.search_ncs(query="고령화", scope="unit")
        self.assertEqual({row["text"] for row in found["results"]}, {"여가 지원", "교통 계획"})
        self.assertNotIn("고형화", str(found.get("unit_query_terms")))
        self.assertEqual(self.names("고헝화"), ["폐기물 고형화"])


class MixedWordTests(FixtureCase):
    """One word of the question is in unit names, the other only in criteria."""

    units = (
        ("0301010301_24v1", "지급금 관리", "보험금을 내주는 능력이다.", SALES, ("지급 내역을 남길 수 있다.",), ("약관 지식",)),
        ("0301010302_24v1", "지급 기준 수립", "보험금 기준을 세우는 능력이다.", SALES, ("기준을 세울 수 있다.",), ("약관 지식",)),
        ("0201010201_24v1", "임금관리", "임금을 정하는 능력이다.", HR, ("성과급 지급률을 산정할 수 있다.",), ("임금 지식",)),
        ("0201010202_24v1", "노사협의", "노사가 협의하는 능력이다.", HR, ("인사평가 결과의 이의신청을 도울 수 있다.",), ("협의 지식",)),
        ("0201010203_24v1", "인사평가", "직원을 평가하는 능력이다.", HR, ("이의신청을 받을 수 있다.",), ("평가 지식",)),
        ("0201010204_24v1", "인사평가 설계", "평가를 설계하는 능력이다.", HR, ("지표를 만들 수 있다.",), ("지표 지식",)),
        ("0301010303_24v1", "장비 장애 처리", "장비 장애를 고치는 능력이다.", SALES, ("장비를 고칠 수 있다.",), ("장비 지식",)),
        ("0301010304_24v1", "관제 운영", "관제를 운영하는 능력이다.", SALES, ("신규장비의 장애를 알릴 수 있다.",), ("관제 지식",)),
    )

    def test_a_criterion_with_both_words_leads(self) -> None:
        self.assertEqual(self.names("성과급 지급")[0], "임금관리")
        self.assertIn("지급금 관리", self.names("성과급 지급"))

    def test_a_unit_named_after_one_word_with_the_other_in_its_criteria_leads(self) -> None:
        self.assertEqual(self.names("인사평가 이의신청")[:2], ["인사평가", "노사협의"])
        # 재심청구 is nowhere, so nothing covers the question and the name decides.
        self.assertEqual(self.names("인사평가 이의신청 재심청구")[0], "인사평가")

    def test_a_cut_word_is_not_an_all_words_match(self) -> None:
        # 신규장비 used to be answered as 장비 장애, with every word reported as found.
        found = server.search_ncs(query="신규장비 장애", scope="unit")
        self.assertEqual(found["results"][0]["text"], "관제 운영")
        self.assertEqual(found["match_mode"], "token_or")


class WantedWordTests(FixtureCase):
    """근로계약서 양식, 급여 지급 방법: the last word says what the reader wants, not which job."""

    units = (
        ("0301010301_24v1", "혼합 양식", "여러 물고기를 함께 기르는 능력이다.", SALES, ("먹이를 줄 수 있다.",), ("양식 어종",)),
        ("0301010302_24v1", "장례 방법 상담", "장례 방법을 안내하는 능력이다.", SALES, ("장례 절차를 안내할 수 있다.",), ("장례 절차",)),
        ("0301010303_24v1", "설계 기준 정립", "설계 기준을 세우는 능력이다.", SALES, ("기준을 세울 수 있다.",), ("설계 기준",)),
        ("0201010201_24v1", "인력채용", "인재를 뽑는 능력이다.", HR, ("근로계약서를 쓸 수 있다.", "채용공고를 게시할 수 있다."), ("채용 지식",)),
        ("0201010202_24v1", "급여지급", "급여를 주는 능력이다.", HR, ("급여를 계산할 수 있다.",), ("급여 계산 방법",)),
    )

    def test_a_form_or_a_way_is_not_looked_for_among_unit_names(self) -> None:
        for query, name in (
            ("근로계약서 양식", "인력채용"), ("근로계약서 양식 있어?", "인력채용"), ("채용공고 예시", "인력채용"),
            ("채용공고 게시 방법", "인력채용"), ("급여 지급 기준", "급여지급"), ("급여 계산 절차 알려줘", "급여지급"),
        ):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), [name])

    def test_a_unit_named_with_the_word_is_still_found_by_it(self) -> None:
        for name in ("혼합 양식", "장례 방법", "설계 기준"):
            with self.subTest(name=name):
                found = self.names(name)
                self.assertTrue(found[0].startswith(name), found)

    def test_criteria_and_ksa_are_searched_with_the_whole_question(self) -> None:
        rows = server.search_ncs(query="급여 계산 방법", scope="ksa")["results"]
        self.assertEqual([row["text"] for row in rows], ["급여 계산 방법"])

    def test_the_text_says_that_there_are_no_forms(self) -> None:
        for query, has_note in (("근로계약서 양식", True), ("혼합 양식", False), ("급여 계산 방법", False)):
            with self.subTest(query=query):
                text = server._render_ncs_search_markdown(server.search_ncs(query=query, scope="unit"))
                self.assertEqual("NCS 자료에는 양식이나 예시 문서가 없습니다" in text, has_note)


class NeededKnowledgeTests(FixtureCase):
    """총무 담당자에게 필요한 지식, 급여 업무 지식·기술·태도: what a job description asks of a job."""

    units = (
        ("0301010301_24v1", "지식재산 기술성 평가", "지식재산의 기술을 평가하는 능력이다.", SALES, ("기술을 평가할 수 있다.",), ("평가 지식",)),
        ("0301010302_24v1", "정보 기술 지원", "정보 기술 업무를 돕는 능력이다.", SALES, ("태도를 살필 수 있다.",), ("업무 태도",)),
        ("0201010201_24v1", "총무문서관리", "총무 문서를 다루는 능력이다.", HR, ("문서를 나눌 수 있다.",), ("문서 지식",)),
        ("0201010202_24v1", "급여지급", "급여를 주는 능력이다.", HR, ("급여를 계산할 수 있다.",), ("급여 계산 지식",)),
    )

    def test_the_job_is_searched_and_not_the_word_knowledge(self) -> None:
        for job, name in (("총무", "총무문서관리"), ("급여", "급여지급")):
            for question in (
                "{} 담당자에게 필요한 지식 알려줘", "{} 업무 지식 기술 태도", "{} 지식·기술·태도", "{} 담당자 필수 역량", "{} 쪽 업무 알려줘",
                "{} 업무 하려면 뭐 알아야 돼?", "{} 담당자가 갖춰야 할 역량이 뭐야?", "{}에 필요한 기술과 태도", "{} 지식", "{} 업무 KSA 정리해줘",
                "{} 업무를 새로 맡게 됐는데 뭐부터 봐야 해?", "다른 {} 능력단위", "{} 업무 할 때 필요한 지식", "{} 수행준거",
            ):
                with self.subTest(question=question.format(job)):
                    self.assertEqual(self.names(question.format(job)), [name])

    def test_a_job_named_with_the_word_is_still_found_by_it(self) -> None:
        for query, first in (("정보 기술", "정보 기술 지원"), ("지식재산 기술", "지식재산 기술성 평가")):
            with self.subTest(query=query):
                self.assertEqual(self.names(query)[0], first)

    def test_ksa_text_is_searched_as_it_was_typed(self) -> None:
        rows = server.search_ncs(query="급여 계산 지식", scope="ksa")["results"]
        self.assertEqual(rows[0]["text"], "급여 계산 지식")


class TaskEvidenceSearchTests(FixtureCase):
    # --- 이름·정의에 없는 말 ---
    def test_word_found_only_in_criteria_returns_its_units(self) -> None:
        rows = server.search_ncs(query="인사발령", scope="unit")["results"]
        self.assertEqual({row["text"] for row in rows}, {"임금대장관리", "매장 배치"})
        self.assertTrue(all(row["task_evidence_words"] == ["인사발령"] for row in rows))

    def test_a_piece_of_the_word_does_not_outrank_the_whole_word(self) -> None:
        # 보험 names an insurance unit; 사회보험 occurs only in the payroll unit's tasks.
        self.assertEqual(self.names("사회보험 취득신고")[0], "임금대장관리")

    def test_known_words_keep_the_lexical_order_without_a_scan(self) -> None:
        with patch.object(task_evidence, "find_units", side_effect=AssertionError("scanned")):
            self.assertEqual(self.names("보험")[0], "보험 상품 인가")
            self.assertEqual(self.names("보험 신고")[0], "보험 상품 인가")

    def test_a_named_subject_stays_first_when_no_unit_has_both_words(self) -> None:
        self.assertEqual(self.names("인재 인사발령")[0], "인재선발")

    def test_classification_scope_reads_only_its_own_units(self) -> None:
        scope = {"major_code": HR}
        self.assertEqual(self.names("인사발령", classification_filter=scope), ["임금대장관리"])
        # 퇴직 names a unit in this scope, so that unit stays first and the other follows.
        self.assertEqual(self.names("퇴직 인사발령", classification_filter=scope)[:2], ["퇴직업무지원", "임금대장관리"])

    def test_paging_returns_every_unit_once(self) -> None:
        whole = self.names("사회보험 취득신고", limit=10)
        paged = [name for offset in range(0, len(whole), 2) for name in self.names("사회보험 취득신고", limit=2, offset=offset)]
        self.assertEqual(paged, whole)
        self.assertEqual(len(set(whole)), len(whole))

    def test_prefix_index_returns_the_same_units_as_the_full_scan(self) -> None:
        conn = connect(self.db_path)
        try:
            memory = sqlite3.connect(":memory:")
            memory.row_factory = conn.row_factory
            conn.backup(memory)
        finally:
            conn.close()
        self.addCleanup(memory.close)
        for table, (source, key, column) in {
            PREFIX_FTS_TABLES["criteria"]: ("performance_criteria", "criteria_id", "criteria_text_raw"),
            PREFIX_FTS_TABLES["ksa"]: ("ksa_items", "ksa_id", "ksa_text_raw"),
        }.items():
            memory.execute(f"CREATE VIRTUAL TABLE {table} USING fts5(search_prefixes, content='', detail='none', columnsize=0, tokenize='ascii')")
            for row_id, text in memory.execute(f"SELECT {key}, {column} FROM {source}").fetchall():
                memory.execute(f"INSERT INTO {table}(rowid, search_prefixes) VALUES (?, ?)", (row_id, prefix_fts_document(core.normalize_search_text(text))))
        results = [
            task_evidence.find_units(
                memory, {"인사발령을": ["인사발령을", "인사발령"], "사회보험": ["사회보험"]}, {},
                unit_total=len(UNITS), column_for=lambda column: column, boundary_match=core._ncs_search_boundary_match,
                prefix_indexed=indexed, classification_join="", scope_clause="", scope_params={},
            )
            for indexed in (False, True)
        ]
        self.assertEqual(results[0], results[1])
        self.assertEqual(set(results[0][0]), {"0201010201_24v1", "0301010303_24v1"})

    # --- 세 글자 말 ---
    def test_three_syllable_words_are_not_cut_to_another_word(self) -> None:
        self.assertEqual(self.names("출장비")[0], "출장지원")
        self.assertNotIn("장비운영", self.names("출장비 정산"))
        self.assertNotIn("봉제작업", self.names("연봉제"))
        self.assertNotIn("봉제작업", self.names("호봉제 도입"))
        self.assertEqual(self.names("퇴직자")[0], "퇴직업무지원")
        self.assertNotIn("구직자 발굴", self.names("휴직자"))

    def test_a_prefix_still_leaves_its_head_noun(self) -> None:
        self.assertEqual(self.names("재시험")[0], "시험 진행")

    def test_a_leading_piece_must_be_a_word_of_its_own(self) -> None:
        self.assertNotIn("인공지능 운영", self.names("인공광"))

    # --- 화면 ---
    def test_text_names_the_words_and_suggests_a_scope(self) -> None:
        text = server._render_ncs_search_markdown(server.search_ncs(query="인사발령", scope="unit"))
        self.assertIn("수행준거·KSA에 있는 말", text)
        self.assertIn("classification_filter", text)
        plain = server._render_ncs_search_markdown(server.search_ncs(query="보험", scope="unit"))
        self.assertNotIn("수행준거·KSA에 있는 말", plain)


    # --- 속도 ---
    def test_a_code_alone_reads_no_criterion_or_ksa(self) -> None:
        opened, statements = server.open_db, []

        @contextmanager
        def traced(*args, **kwargs):
            with opened(*args, **kwargs) as conn:
                conn.set_trace_callback(statements.append)
                yield conn

        for query in ("0201010201_24v1", "0201010201", "02010102", "020101"):
            with self.subTest(query=query), patch.object(server, "open_db", new=traced):
                statements.clear()
                found = server.search_ncs(query=query, scope="all")["results"]
                self.assertEqual(found[0]["id"][:len(query)], query)
                self.assertFalse([s for s in statements if re.search(r"FROM (?:ksa_items|performance_criteria)\b", s)])

    def test_text_folding_treats_every_character_as_before(self) -> None:
        def reference(value: object) -> str:
            text = unicodedata.normalize("NFKC", str(value or "")).strip()
            if re.fullmatch(r"[A-Za-z0-9]+_[A-Za-z0-9]+", text):
                return text
            kept = [" " if c.isspace() or unicodedata.category(c).startswith("P") else c for c in text]
            return re.sub(r"\s+", " ", "".join(kept)).strip()

        for code in range(0x110000):
            if code >= 0x30000 or 0x3400 <= code < 0xA000 or 0xAC00 <= code < 0xD000 or 0xD800 <= code < 0xE000:
                continue  # Han, most Hangul syllables, and surrogates hold no separators
            sample = f"가{chr(code)}나"
            if core._normalize_ncs_search_text(sample) != reference(sample):
                self.fail(f"U+{code:04X}")
        for sample in (None, "", " ", "0202020103_23v4", " a_b ", "인사·노무(기초)", "a_b c"):
            self.assertEqual(core._normalize_ncs_search_text(sample), reference(sample))


if __name__ == "__main__":
    unittest.main()
