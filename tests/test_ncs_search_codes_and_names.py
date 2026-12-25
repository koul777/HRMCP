"""Every unit code in a question is answered, and a unit named in full in a sentence comes first."""
from __future__ import annotations

import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from ncs_mcp import server
from ncs_mcp.db import connect, initialize_database

from test_public_mcp_payload_contracts import _insert_classification, _insert_unit

UNITS = (
    ("0201010103_23v4", "인력채용", "조직에 필요한 인재를 뽑는 능력이다."),
    ("0201010109_23v5", "급여지급", "임직원의 급여를 계산하고 지급하는 능력이다."),
    ("0201010110_23v4", "복리후생관리", "직원의 복리후생을 운영하는 능력이다."),
    ("0201010111_23v4", "비교 측정", "두 값을 견주어 재는 능력이다."),
    ("0201010112_23v4", "영업계획 수립", "판매 목표를 정하는 능력이다."),
    ("0201010113_23v4", "계약 업무", "거래처와 상담하고 계약을 체결하는 능력이다."),
)


class CodesAndNamesTests(unittest.TestCase):
    def setUp(self) -> None:
        db_path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ncs.db"
        conn = connect(db_path)
        try:
            initialize_database(conn)
            classification = _insert_classification(
                conn, major_code="02", major_name="경영", sub_code="01", sub_name="인사",
                duty_definition="인사이다.",
            )
            for code, name, definition in UNITS:
                _insert_unit(conn, unit_code=code, unit_name=name, classification_id=classification, definition=definition)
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

        self.enterContext(patch.object(server, "open_db", new=open_fixture))
        self.enterContext(patch.dict("os.environ", {"NCS_DB_PATH": str(db_path)}))

    def names(self, query: str) -> list[str]:
        return [row["text"] for row in server.search_ncs(query=query, scope="unit", limit=10)["results"]]

    def test_every_code_in_the_question_is_found(self) -> None:
        for query in (
            "0201010103, 0201010109", "0201010103 0201010109", "0201010103_23v4, 0201010109_23v5",
            "0201010103 0201010109 비교", "0201010103이랑 0201010109 수준 차이 알려줘",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), ["인력채용", "급여지급"])
        self.assertEqual(
            self.names("0201010103, 0201010109, 0201010110 비교"), ["인력채용", "급여지급", "복리후생관리"],
        )

    def test_a_code_set_aside_stays_out(self) -> None:
        self.assertEqual(self.names("0201010103 대신 0201010109"), ["급여지급"])

    def test_phone_numbers_are_not_codes(self) -> None:
        self.assertEqual(self.names("급여 계산 문의 0212345678 또는 0312345678")[0], "급여지급")
        self.assertEqual(self.names("문의 0212345678, 능력단위 0201010110"), ["복리후생관리"])

    def test_a_unit_named_in_full_comes_first_in_a_sentence(self) -> None:
        # More of this sentence is in 계약 업무, but the asker says which job it is.
        found = self.names("영업계획 수립 담당자가 거래처와 상담하고 계약을 체결하는 방법도 배워야 하나요?")
        self.assertEqual(found[:2], ["영업계획 수립", "계약 업무"])
        self.assertEqual(len(set(found)), len(found))


if __name__ == "__main__":
    unittest.main()
