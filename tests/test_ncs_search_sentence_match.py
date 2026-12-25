"""A question written as a sentence is ranked by the whole sentence, not by the few words kept of it."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from ncs_mcp import server
from ncs_mcp.db import connect, initialize_database
from ncs_mcp.search import core, practitioner_phrases, sentence_match

from test_public_mcp_payload_contracts import _insert_classification, _insert_unit

# (major, name, units: (name, definition, element, criterion))
JOBS = (
    ("02", "총무", (
        ("비품관리", "사무용품을 사고 나누어 주는 능력이다.", "비품 구매하기", "부서별 신청 수량에 따라 비품을 살 수 있다."),
        ("차량운영관리", "업무용 자동차를 배정하고 정비하는 능력이다.", "차량 배정하기", "자동차 보험의 만기를 확인할 수 있다."),
    )),
    ("08", "공연", (
        ("공연장 안내", "관객에게 좌석을 알려 주는 능력이다.", "객석 안내하기", "늦게 온 관객을 쉬는 시간에 들여보낼 수 있다."),
        ("무대 준비", "공연에 쓸 무대를 준비하는 능력이다.", "무대 세우기", "무대 도면에 따라 세트를 세울 수 있다."),
    )),
    ("21", "제과", (
        ("반죽 발효", "온도와 습도를 맞추어 반죽을 부풀리는 능력이다.", "발효하기", "반죽의 상태를 보고 발효 시간을 조절할 수 있다."),
        ("빵 굽기", "오븐에서 빵을 굽는 능력이다.", "굽기", "오븐의 온도를 조절할 수 있다."),
    )),
)
ASKED = "공연이 시작된 뒤에 늦게 온 관객을 언제 어떻게 자리로 데려갈지 정하는 사람을 뽑습니다. 무슨 능력을 봐야 하나요?"


class SentenceSearchTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db_path = directory / "ncs.db"
        conn = connect(self.db_path)
        try:
            initialize_database(conn)
            for major, job, units in JOBS:
                classification = _insert_classification(
                    conn, major_code=major, major_name=job, sub_code="01", sub_name=job, duty_definition=f"{job}이다.",
                )
                for index, (name, definition, element, criterion) in enumerate(units, 1):
                    code = f"{major}0101010{index}_24v1"
                    _insert_unit(conn, unit_code=code, unit_name=name, classification_id=classification, definition=definition)
                    element_id = conn.execute(
                        "INSERT INTO competency_elements (unit_code, element_no, element_code_raw, element_name_raw, element_level_raw)"
                        " VALUES (?, '1', '1', ?, '4')",
                        (code, element),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO performance_criteria (element_id, criteria_no, criteria_text_raw) VALUES (?, '1', ?)",
                        (element_id, criterion),
                    )
            conn.commit()
        finally:
            conn.close()

        @contextmanager
        def open_fixture():
            fixture = connect(self.db_path)
            try:
                yield fixture
            finally:
                fixture.close()

        self.enterContext(patch.object(server, "open_db", new=open_fixture))
        self.enterContext(patch.dict("os.environ", {"NCS_DB_PATH": str(self.db_path)}))

    def search(self, query: str, **options):
        return server.search_ncs(query=query, scope="unit", **{"limit": 10, **options})

    def names(self, query: str, **options) -> list[str]:
        return [row["text"] for row in self.search(query, **options)["results"]]

    def test_every_part_of_the_sentence_counts(self) -> None:
        result = self.search(ASKED)
        self.assertTrue(result["unit_sentence_match"])
        self.assertEqual(result["match_mode"], "token_or")
        self.assertEqual(result["results"][0]["text"], "공연장 안내")
        self.assertEqual(self.names("오븐이 너무 뜨거워서 겉만 타는 빵을 살피는 일은 어디에 있나요?")[0], "빵 굽기")

    def test_words_that_only_ask_do_not_pick_a_unit(self) -> None:
        asking = "직무기술서를 쓰려는데 어떤 능력단위를 참고해야 하나요"
        self.assertEqual(sentence_match.question_pieces(f"반죽 발효 {asking}")[:4], [" 반죽", "반죽", " 발효", "발효"])
        self.assertNotIn("능력", sentence_match.question_pieces(f"반죽 발효 {asking}"))
        # A question of nothing but such words still says what it has.
        self.assertTrue(sentence_match.question_pieces("어떤 능력을 봐야 하나요"))

    def test_a_short_query_and_an_exact_name_keep_their_own_order(self) -> None:
        for query in ("공연장 안내", "빵 굽기", "비품관리 업무를 알려주세요", "차량운영관리 직무에 필요한 역량이 무엇인가요"):
            with self.subTest(query=query):
                with patch.object(core, "_ncs_search_sentence_order", side_effect=AssertionError):
                    self.assertTrue(self.names(query))

    def test_a_few_words_also_use_elements_and_criteria(self) -> None:
        # No unit has all three words: 자동차 보험 is a criterion of 차량운영관리, 확인 is anywhere.
        self.assertEqual(self.names("자동차 보험 연장하기")[0], "차량운영관리")
        # The start of a word has to agree: 출입 is inside 수출입 but does not begin it.
        index = sentence_match.SentenceIndex([("A", [(1, "수출입계약")]), ("B", [(1, "출입 통제")])])
        self.assertEqual(list(index.scores(sentence_match.pieces("출입 계약 작성"))), ["B"])

    def test_one_known_word_does_not_answer_for_the_whole_sentence(self) -> None:
        # 세금계산서 in any sentence gave 부가가치세 신고 alone, as 만기 gives 차량운영관리 here.
        sentence = "공연 당일 늦게 온 관객을 쉬는 시간에 들여보내고 좌석 이용권의 만기를 확인하는 일"
        with patch.object(core, "_NCS_SEARCH_QUERY_INTENT_EQUIVALENTS", {"만기": ("차량운영관리",)}):
            found = server.search_ncs(sentence, scope="unit", limit=10)["results"]
            short = server.search_ncs("만기 확인", scope="unit", limit=10)["results"]
        self.assertEqual([item["text"] for item in found[:2]], ["공연장 안내", "차량운영관리"])
        self.assertEqual(len({item["id"] for item in found}), len(found))
        self.assertEqual([item["text"] for item in short], ["차량운영관리"])

    def test_two_orders_make_one(self) -> None:
        self.assertEqual(sentence_match.fused(["A", "B", "C"], ["B", "D"]), ["B", "A", "D", "C"])
        self.assertEqual(sentence_match.fused(["A", "B"], []), ["A", "B"])

    def test_evidence_rows_come_from_the_units_found(self) -> None:
        # 반죽의 상태를 보고 shares 보고 with nothing asked here; read from every unit it used to be listed.
        rows = server.search_ncs(query=ASKED, scope="all", limit=20)["results"]
        found = [row["id"] for row in rows if row["type"] == "unit"][:core._SENTENCE_EVIDENCE_UNITS]
        evidence = [row for row in rows if row["type"] != "unit"]
        self.assertIn("늦게 온 관객을 쉬는 시간에 들여보낼 수 있다.", [row["text"] for row in evidence])
        self.assertTrue(all(row["path"]["unit_code"] in found for row in evidence))
        # A criterion pasted whole is still found, whatever units the sentence order prefers.
        pasted = "오븐의 온도를 조절할 수 있다."
        rows = server.search_ncs(query=f"{pasted}", scope="all", limit=20)["results"]
        self.assertIn(pasted, [row["text"] for row in rows])

    def test_a_classification_holds_and_pages_join_up(self) -> None:
        inside = self.search(ASKED, classification_filter={"major_code": "21"})
        self.assertTrue(all(row["id"].startswith("21") for row in inside["results"]))
        whole = self.names(ASKED)
        paged = [name for offset in range(len(whole)) for name in self.names(ASKED, limit=1, offset=offset)]
        self.assertEqual(paged, whole)
        self.assertEqual(len(set(whole)), len(whole))
        self.assertIsNone(self.search(ASKED)["next_offset"])

    def test_a_unit_that_shares_next_to_nothing_is_left_out(self) -> None:
        index = sentence_match.SentenceIndex([("A", [(1, "반죽을 부풀리는 능력")]), ("B", [(1, "무대를 세우는 능력")])])
        asked = sentence_match.pieces("반죽을 부풀리는 능력")
        self.assertEqual(list(index.scores(asked)), ["A"])
        self.assertEqual(list(index.scores(asked, within={"B"})), ["B"])
        self.assertEqual(sentence_match.SentenceIndex([]).scores(asked), {})

    def test_a_replaced_database_is_read_again(self) -> None:
        self.assertEqual(self.names(ASKED)[0], "공연장 안내")
        read_at = self.db_path.stat().st_mtime_ns
        with sqlite3.connect(self.db_path) as conn:
            classification = conn.execute("SELECT classification_id FROM classifications WHERE major_code = '08'").fetchone()[0]
            conn.execute(
                "UPDATE competency_units SET unit_name_raw = '늦은 관객 자리 안내', classification_id = ?,"
                " api_definition = '공연이 시작된 뒤에 늦게 온 관객을 자리로 데려가는 능력이다.' WHERE unit_code = '0801010102_24v1'",
                (classification,),
            )
        conn.close()
        self.assertNotEqual(self.db_path.stat().st_mtime_ns, read_at)
        self.assertEqual(self.names(ASKED)[0], "늦은 관객 자리 안내")

    def test_machine_written_phrases_are_hints_when_the_table_is_there(self) -> None:
        asked = "사람들이 오기 전에 밀가루 덩어리를 두 배로 키워 두는 일을 배우고 싶어요"
        self.assertNotEqual(self.names(asked)[:1], ["반죽 발효"])
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(f"CREATE TABLE {practitioner_phrases.TABLE} (unit_code TEXT, phrase TEXT, phrase_norm TEXT)")
            conn.execute(
                f"INSERT INTO {practitioner_phrases.TABLE} VALUES ('2101010101_24v1', ?, ?)",
                ("밀가루 덩어리 두 배로 키우기", "밀가루 덩어리 두 배로 키우기"),
            )
        conn.close()
        result = self.search(asked)
        self.assertEqual(result["results"][0]["text"], "반죽 발효")
        self.assertEqual(result["practitioner_phrases"]["review_status"], "auto_generated")
        self.assertNotIn("밀가루 덩어리", str(result["results"]))

    def test_the_answer_says_how_it_was_found(self) -> None:
        def text(query: str) -> str:
            return str(server._payload_markdown(server.ncs_search(query, scope="unit")))

        self.assertIn("문장 전체를", text(ASKED))
        self.assertNotIn("문장 전체를", text("빵 굽기"))


if __name__ == "__main__":
    unittest.main()
