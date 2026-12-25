"""The words around a job name (시설관리 직무, 급여 업무 담당자) are not what is searched."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from ncs_mcp import server
from ncs_mcp.db import connect, initialize_database
from ncs_mcp.query_router import request_subjects, route_ncs_query
from ncs_mcp.search import core

from test_public_mcp_payload_contracts import _insert_classification, _insert_unit


class RequestSubjectTests(unittest.TestCase):
    def test_framing_is_peeled_one_word_at_a_time(self) -> None:
        for text, expected in (
            ("시설관리 직무", ["시설관리"]),
            ("급여 업무 담당자", ["급여 업무", "급여"]),
            ("인사 직무에 어떤 능력단위가 있어?", ["인사 직무에 어떤 능력단위가", "인사 직무에", "인사"]),
            ("직무 분석 해줘", ["직무 분석"]),
            ("와인 추천 해줘", ["와인 추천", "와인"]),
        ):
            with self.subTest(text=text):
                self.assertEqual(request_subjects(text), expected)

    def test_a_job_name_without_framing_is_left_alone(self) -> None:
        for text in ("직무분석", "직무 분석", "정보 검색", "직무", "", None):
            with self.subTest(text=text):
                self.assertEqual(request_subjects(text), [])

    def test_repeated_framing_stays_bounded(self) -> None:
        self.assertLess(len(request_subjects("업무 " * 4_000)), 10)

    def test_course_requests_keep_the_whole_unit_name(self) -> None:
        for text, expected in (
            ("교육훈련운영 담당자 교육 추천해줘", "교육훈련운영 담당자 교육"),
            ("신입 인사 담당자가 들을 교육과정 추천해줘", "신입 인사"),
            ("회계 결산 훈련과정 추천", "회계 결산"),
        ):
            with self.subTest(text=text):
                self.assertEqual(route_ncs_query(text)["params"]["query"], expected)


class SearchRequestFramingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp_dir.cleanup)
        db_path = Path(cls.temp_dir.name) / "ncs.db"
        conn = connect(db_path)
        try:
            initialize_database(conn)
            for major, name, units in (
                ("14", "시설", (("시설관리", "건물을 돌보는 능력이다."), ("냉난방 점검", "설비를 살피는 능력이다."))),
                ("04", "직무분석", (("직무분석 설계", "직무를 나누는 능력이다."), ("직무분석 실행", "직무를 살피는 능력이다."))),
                ("12", "항공", (("출국 업무", "승객의 출국을 돕는 능력이다."), ("출국장 안내", "출국장 길을 알리는 능력이다."))),
                ("02", "총무", (
                    ("비품", "총무 부서에서 비품을 사는 능력이다."), ("총무문서관리", "문서를 다루는 능력이다."),
                    ("급여지급", "급여를 계산해 주는 능력이다."), ("교육훈련", "교육의 효과를 높이는 능력이다."),
                    ("노사협의 지원", "노사협의를 돕는 능력이다."), ("노사협력", "노사가 협력하는 능력이다."),
                )),
                ("11", "환경미화", (("청소계획수립", "청소할 곳을 정하는 능력이다."), ("청소활동수행", "청소하는 능력이다."))),
                ("13", "보안", (
                    ("경비고객관계관리", "경비원으로서 고객을 응대하는 능력이다."), ("경비 계획", "경비 근무를 짜는 능력이다."),
                    ("행사 지원", "총무가 맡은 행사를 돕는 능력이다."),
                )),
                ("22", "인사", (("퇴직업무지원", "퇴직 절차를 돕는 능력이다."), ("조직관리", "조직을 다루는 능력이다."))),
                ("23", "환경", (("온실가스 명세서 작성", "명세서를 쓰는 능력이다."), ("자기 탐상 검사", "자석으로 흠을 찾는 능력이다."))),
                ("24", "축산", (("젖소사료 급여관리", "젖소에게 사료를 주는 능력이다."),)),
                ("15", "잠수", (("잠수팀 운영", "잠수 작업을 이끄는 능력이다."),)),
                ("18", "악기", (("악기 조율", "소리를 들어 음을 고르는 능력이다."),)),
                ("16", "재료", (("강도 계산", "강도를 계산하는 능력이다."), ("재료 측정", "재료의 강도와 효과를 재는 능력이다."))),
                ("17", "행사", (
                    ("현장 배치", "안내팀을 짜서 자리를 나누는 능력이다."), ("행사 정산", "행사 비용을 맞추는 능력이다."),
                    ("참가 신청 접수", "신청을 받는 능력이다."), ("참가자 응대", "참가한 사람의 신청을 돕는 능력이다."),
                )),
            ):
                classification = _insert_classification(
                    conn, major_code=major, major_name=name, sub_code="01", sub_name=name, duty_definition=f"{name}이다.",
                )
                for index, (unit_name, definition) in enumerate(units):
                    _insert_unit(
                        conn, unit_code=f"{major}0101010{index + 1}_24v1", unit_name=unit_name,
                        classification_id=classification, definition=definition,
                    )
            conn.commit()
        finally:
            conn.close()

        @contextmanager
        def open_fixture():
            fixture = connect(db_path)
            try:
                yield fixture
            finally:
                fixture.close()

        for patcher in (
            patch.object(server, "open_db", new=open_fixture),
            patch.dict("os.environ", {"NCS_DB_PATH": str(db_path)}),
        ):
            patcher.start()
            cls.addClassCleanup(patcher.stop)

    def names(self, query: str) -> list[str]:
        return [row["text"] for row in server.search_ncs(query=query, scope="unit", limit=10)["results"]]

    def test_the_word_for_job_does_not_bring_job_analysis_units(self) -> None:
        for query in ("시설관리 직무", "시설관리 업무 담당자", "시설관리 직무 능력단위 목록 보여줘", "시설관리 담당자가 하는 일"):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), self.names("시설관리"))
        self.assertEqual(set(self.names("직무 분석")), {"직무분석 설계", "직무분석 실행"})

    def test_an_official_name_that_ends_like_framing_is_not_cut(self) -> None:
        for query in ("출국 업무", "출국 업무 담당자"):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), ["출국 업무"])

    def test_a_unit_code_inside_a_sentence_finds_that_unit(self) -> None:
        for query in ("1401010101 능력단위 내용", "1401010101_24v1 자세히"):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), ["시설관리"])

    def test_a_particle_does_not_hide_the_word_before_it(self) -> None:
        # 급여의 is in no unit text; 교육의 is, but only in a definition.
        self.assertEqual(self.names("급여의 계산")[0], "급여지급")
        self.assertEqual(self.names("교육의 효과")[0], "교육훈련")
        self.assertEqual(self.names("노사협의 준비")[0], "노사협의 지원")

    def test_an_official_name_is_found_without_its_spaces(self) -> None:
        # 노사협의지원 and 강도계산 are in no unit text as one word.
        for query, name in (("노사협의지원", "노사협의 지원"), ("강도계산", "강도 계산"), ("노사협의지원 담당자", "노사협의 지원")):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), [name])
        # 직무분석설계 and 직무분석 are official spellings of different length.
        self.assertEqual(self.names("직무분석설계"), ["직무분석 설계"])
        self.assertEqual(set(self.names("직무분석")), {"직무분석 설계", "직무분석 실행"})

    def test_a_job_with_its_framing_written_on_is_read_as_the_job(self) -> None:
        for query in ("총무업무", "총무담당자", "총무업무담당자", "총무팀 주요업무", "총무 주요 업무 내용"):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), self.names("총무"))

    def test_a_job_title_is_read_as_its_work(self) -> None:
        for title, work in (
            ("경비원", "경비"), ("시설관리직", "시설관리"), ("시설관리자", "시설관리"), ("총무보조원", "총무"), ("총무 기간제 사무직", "총무 기간제 사무"),
            ("환경미화원", "환경미화"), ("미화원", "환경미화"), ("경비원 채용", "경비원 채용"),
        ):
            with self.subTest(title=title):
                self.assertTrue(self.names(title))
                self.assertEqual(self.names(title), self.names(work))
        self.assertEqual(set(self.names("환경미화원")), {"청소계획수립", "청소활동수행"})
        self.assertEqual(self.names("시설경비원"), self.names("경비"))
        self.assertEqual(self.names("총무사원"), self.names("총무"))
        self.assertIn("경비 계획", self.names("경비원"))

    def test_support_is_not_a_person(self) -> None:
        # 재정지원 ends in 원 like 경비원 and has 정지 inside.
        lexicon = core._NcsUnitLexicon([("바닥 정지 작업", ""), ("업무 지원", ""), ("경비 계획", "")])
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE classifications(small_name TEXT, sub_name TEXT)")
        self.assertIsNone(core._ncs_search_titled_job(conn, lexicon, "재정지원", alone=True))
        self.assertEqual(core._ncs_search_titled_job(conn, lexicon, "시설경비원", alone=True), "경비")

    def test_the_one_who_does_the_job_may_carry_a_particle(self) -> None:
        # 총무가 stands in one definition, which used to be the only answer.
        self.assertEqual(self.names("총무가 하는 일"), self.names("총무"))
        self.assertEqual(self.names("급여담당자가"), self.names("급여"))

    def test_a_managed_job_is_found_under_the_name_of_the_job(self) -> None:
        # No unit is named 퇴직관리; it used to be corrected to 조직관리.
        self.assertEqual(self.names("퇴직관리"), ["퇴직업무지원"])
        self.assertEqual(self.names("노사협의운영"), ["노사협의 지원"])
        self.assertEqual(self.names("조직관리"), ["조직관리"])
        self.assertNotIn("자기 탐상 검사", self.names("자기관리"))

    def test_a_name_from_another_field_does_not_hide_the_job(self) -> None:
        found = server.search_ncs(query="급여관리", scope="unit", limit=10)
        self.assertEqual([row["text"] for row in found["results"]], ["젖소사료 급여관리"])
        self.assertEqual([(row["text"], row["matched_tokens"]) for row in server.partial_unit_matches(found)], [("급여지급", ["급여"])])
        # The next page may hold more units with the whole word: they are not partial matches.
        self.assertEqual(server.partial_unit_matches({**found, "has_more_by_type": {"unit": True}}), [])

    def test_an_unknown_joined_word_is_read_as_its_two_words(self) -> None:
        # 급여명세서 is in no unit; its last half alone led to 온실가스 명세서 작성.
        names = self.names("급여명세서")
        self.assertEqual(names[0], "급여지급")
        self.assertIn("온실가스 명세서 작성", names)

    def test_training_for_the_staff_of_a_job_is_about_the_job(self) -> None:
        for query in ("급여 담당자 교육", "급여 업무 담당자 교육 추천", "급여담당자가 들을 만한 교육과정"):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), self.names("급여"))
        self.assertEqual(self.names("교육훈련"), ["교육훈련"])

    def test_one_full_match_does_not_hide_the_partial_ones(self) -> None:
        found = server.search_ncs(query="재료 강도 효과", scope="unit", limit=10)
        self.assertEqual([row["text"] for row in found["results"]], ["재료 측정"])
        partial = [row["text"] for row in server.partial_unit_matches(found)]
        self.assertIn("강도 계산", partial)
        self.assertNotIn("재료 측정", partial)
        self.assertLessEqual(len(partial), 4)
        for query in ("급여지급", "총무", "없는말 재료"):  # one word, many full matches, no full match
            with self.subTest(query=query):
                self.assertEqual(server.partial_unit_matches(server.search_ncs(query=query, scope="unit")), [])

    def test_a_classification_is_counted_once_per_word(self) -> None:
        asked: list[str] = []
        count = core._ncs_search_scoped_term_counts

        def watched(conn, terms, *args, **kwargs):
            asked.extend(terms)
            return count(conn, terms, *args, **kwargs)

        with patch.object(core, "_ncs_search_scoped_term_counts", new=watched):
            found = server.search_ncs(query="재료 강도", scope="unit", classification_filter={"major_code": "16"})
        self.assertEqual({row["text"] for row in found["results"]}, {"재료 측정", "강도 계산"})
        self.assertTrue(asked)
        self.assertCountEqual(asked, set(asked))

    def test_long_unknown_words_inside_a_classification_are_an_empty_answer(self) -> None:
        # Each was cut into pieces that made one SELECT of more than 2,000 columns.
        for query in (" ".join(chr(0xAC00 + index) * 29 for index in range(100)), "가나다라마바사" * 420):
            with self.subTest(query=query[:20]):
                self.assertEqual(server.search_ncs(query=query, classification_filter={"major_code": "16"})["results"], [])
        with server.open_db() as conn:
            core._register_ncs_search_udfs(conn)
            total, names, anywhere = core._ncs_search_unit_term_counts(
                conn, [*(f"T{index}" for index in range(1_001)), "강도"], {"major_code": "16"}, normalized=False,
            )
        self.assertEqual((total, names["강도"], anywhere["강도"], names["T1000"], len(names)), (2, 1, 2, 0, 1_002))

    def test_a_department_name_ranks_like_its_job(self) -> None:
        self.assertEqual(self.names("총무팀"), self.names("총무"))
        self.assertEqual(self.names("총무팀")[0], "총무문서관리")
        # 시설관리팀 and 시설관리본부 used to find nothing at all.
        for department in (
            "시설관리팀", "시설관리팀장", "시설관리팀 업무", "시설관리팀에서 하는 일", "시설관리팀 직원", "우리 기관 시설관리팀 신입",
            "시설관리본부", "시설관리본부장", "시설관리실", "시설관리과", "시설관리처", "시설관리센터", "시설관리팀 신입 교육",
        ):
            with self.subTest(department=department):
                self.assertEqual(self.names(department), ["시설관리"])
        # The answer tells which word it looked for.
        self.assertEqual(server.search_ncs(query="시설관리팀", scope="unit")["normalized_query"], "시설관리")

    def test_a_long_question_keeps_the_job_of_the_person_asking(self) -> None:
        # The work is described without its name; only the introduction has it.
        described = "사람마다 다른 금액을 맞게 계산했는지 다시 확인하는 일은 어디에 있나요?"
        self.assertNotIn("급여지급", self.names(described)[:1])
        self.assertEqual(self.names(f"급여 담당입니다. {described}")[0], "급여지급")

    def test_a_described_job_before_the_question_is_what_is_searched(self) -> None:
        for question in ("오는 사람마다 앉을 자리를 나누려는데 무엇을 참고해야 할까요?", "총무 담당입니다. 사람마다 앉을 자리를 나누려는데 딱 맞는 걸 못 찾겠어요."):
            with self.subTest(question=question):
                self.assertIn("현장 배치", self.names(question))

    def test_a_verb_is_not_cut_down_to_a_noun(self) -> None:
        # 들어간 비용 was searched as 들어, which took the place of a word that says something.
        found = self.names("행사에 들어간 비용을 다시 맞추고 빠진 신청을 찾아낸 뒤 알려야 합니다")
        self.assertEqual(found[0], "행사 정산")
        self.assertNotIn("악기 조율", found[:3])  # a long question also lists what shares little with it, last

    def test_a_joined_word_is_also_read_as_its_two_words(self) -> None:
        # 참가 신청 stands side by side in one name only; the other unit is about both words.
        self.assertEqual(set(self.names("참가신청 정산")), {"참가 신청 접수", "참가자 응대", "행사 정산"})
        self.assertEqual(self.names("참가신청"), ["참가 신청 접수"])
        # 행사비용 is in no text and no unit is named 비용, so the word used to count for nothing.
        self.assertIn("행사 정산", self.names("행사비용 신청"))

    def test_an_empty_answer_offers_a_word_the_units_have(self) -> None:
        scope = {"major_code": "02"}
        self.assertEqual(core.shorter_query("급여테이블 개편", scope), "급여")
        self.assertEqual(core.shorter_query("냉난방 점검", scope), "")
        self.assertEqual(core.shorter_query("급여", scope), "")  # that is the search that found nothing
        for query in ("", None, "zzz 123", "가" * 50):
            with self.subTest(query=query):
                self.assertEqual(core.shorter_query(query, scope), "")
        with patch.object(core, "_ncs_search_unit_term_counts", side_effect=RuntimeError("busy")):
            self.assertEqual(core.shorter_query("급여테이블 개편", scope), "")

    def test_only_a_known_job_is_read_out_of_a_department(self) -> None:
        with server.open_db() as conn:
            for phrase, expected in (
                ("잠수팀 운영", "잠수팀 운영"),  # a unit is named after the team
                ("고압스팀", "고압스팀"), ("없는말팀", "없는말팀"),
                ("총무과 비품", "총무과 비품"), ("냉난방 접합부", "냉난방 접합부"),  # 과 and 부 only as the whole question
                ("총무과", "총무"), ("총무부", "총무"), ("강도결과", "강도결과"),
                ("안내팀", "안내"), ("안내팀 편성과 자리 나누기를 함께 정하는 일", "안내팀 편성과 자리 나누기를 함께 정하는 일"),
            ):
                with self.subTest(phrase=phrase):
                    self.assertEqual(core.job_of_department(conn, phrase), expected)


class SeveralCodesTests(unittest.TestCase):
    def test_every_code_in_a_list_is_kept(self) -> None:
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE competency_units (unit_code TEXT)")
        conn.executemany("INSERT INTO competency_units VALUES (?)", [("0202020103_23v4",), ("0202020109_23v5",)])
        for text in (
            "0202020103, 0202020109", "0202020103 0202020109", "0202020103 0202020109 비교",
            "0202020103 0202020109 문의 0212345678",
        ):
            with self.subTest(text=text):
                self.assertEqual(core._ncs_search_unframed_phrase(conn, text), "0202020103 0202020109")


if __name__ == "__main__":
    unittest.main()
