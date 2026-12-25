"""What an HR practitioner's client receives as text, not what the payload holds."""
from __future__ import annotations

import ast
import asyncio
import re
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

from ncs_mcp import server, training_recommendation
from ncs_mcp.db import connect, initialize_database
from ncs_mcp.search import core

from test_public_mcp_payload_contracts import (
    EXACT_UNIT,
    _insert_classification,
    _insert_unit,
    _seed_public_contract_fixture,
)

UNIT = "0901010903_23v4"
LONG_UNIT = "0901010950_24v1"


def wire(tool: str, **arguments: object) -> str:
    result = asyncio.run(server.mcp.call_tool(tool, arguments))
    content = result[0] if isinstance(result, tuple) else result
    return "\n".join(item.text for item in content)


def next_calls(text: str) -> list[tuple[str, dict[str, object]]]:
    """The calls a client can copy from the 다음 단계 lines."""
    calls = []
    for tool, arguments in re.findall(r"^- `(\w+)`\((.*)\): ", text, re.MULTILINE):
        call = ast.parse(f"f({arguments})", mode="eval").body
        calls.append((tool, {item.arg: ast.literal_eval(item.value) for item in call.keywords}))
    return calls


class PractitionerWireOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp_dir.cleanup)
        db_path = Path(cls.temp_dir.name) / "ncs.db"
        conn = connect(db_path)
        try:
            initialize_database(conn)
            cls.seed = _seed_public_contract_fixture(conn)
            classification = _insert_classification(
                conn, major_code="09", major_name="경영 사무", sub_code="09",
                sub_name="인력 확보", duty_definition="사람을 뽑는 일이다.",
            )
            for code in (UNIT, "0901010910_19v2", "0901010910_25v3"):
                _insert_unit(
                    conn, unit_code=code, unit_name=f"인력채용 {code}", classification_id=classification,
                    definition="인재를 확보하는 능력이다.", element_count=2, evidence_rows_per_element=3,
                )
            for index in range(25):
                _insert_unit(
                    conn, unit_code=f"09010109{index + 20}_24v1", unit_name=f"물품구매{index:02d}",
                    classification_id=classification, definition="물품을 사는 능력이다.",
                )
            _insert_unit(
                conn, unit_code=LONG_UNIT, unit_name="문서작성", classification_id=classification,
                definition="문서를 쓰는 능력이다.", element_count=5, evidence_rows_per_element=30,
            )
            for index in range(30):
                conn.execute(
                    "INSERT INTO ncs_qualification_items(jm_cd, jm_nm, source_payload, api_fetched_at) "
                    "VALUES (?, ?, '{}', 'now')",
                    (f"L{index:02d}", f"문서자격{index:02d}"),
                )
                conn.execute(
                    """
                    INSERT INTO ncs_unit_qualification_links(
                        unit_code, jm_cd, organ_std_ver_cd, compe_unit_name, ablt_unit_typ_cd,
                        ablt_unit_typ_nm, link_method, confidence_score, source_payload, api_fetched_at,
                        review_status, created_at, updated_at
                    ) VALUES (?, ?, 'v1', '문서작성', 'MAND', '필수', 'test', 1.0, '{}', 'now', 'auto_linked', 'now', 'now')
                    """,
                    (LONG_UNIT, f"L{index:02d}"),
                )
            for code, name in (("Q01", "굴착기운전기능사"), ("Q02", "전기공사산업기사"), ("Q03", "전기기능사"), ("Q04", "해물품질관리사")):
                conn.execute(
                    "INSERT INTO ncs_qualification_items(jm_cd, jm_nm, source_payload, api_fetched_at) "
                    "VALUES (?, ?, '{}', 'now')",
                    (code, name),
                )
                for unit in ("0901010920_24v1", "0901010921_24v1") if code != "Q04" else (LONG_UNIT,):
                    conn.execute(
                        """
                        INSERT INTO ncs_unit_qualification_links(
                            unit_code, jm_cd, organ_std_ver_cd, compe_unit_name, ablt_unit_typ_cd,
                            ablt_unit_typ_nm, link_method, confidence_score, source_payload, api_fetched_at,
                            review_status, created_at, updated_at
                        ) VALUES (?, ?, 'v1', '물품구매', 'CHOICE', '선택', 'test', 1.0, '{}', 'now', 'auto_linked', 'now', 'now')
                        """,
                        (unit, code),
                    )
            for name, goal in (
                ("시공관리", "현장 회의록작성을 배운다."),  # The one course with hours, level and methods below.
                ("품질관리", "회의록작성을 돕는다."),
                ("회의록 작성 실무", "회의 내용을 남긴다."),
            ):
                conn.execute(
                    "INSERT INTO ncs_training_courses(ncs_cl_cd, compe_unit_name, train_goal, source_payload, "
                    "api_fetched_at) VALUES (?, ?, ?, '{}', 'now')",
                    (LONG_UNIT, name, goal),
                )
            conn.execute(
                "UPDATE ncs_training_courses SET train_time = '24', compe_unit_level = '3', meth_name = '집체훈련현장실습' "
                "WHERE compe_unit_name = '시공관리'"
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

    # --- 능력단위 상세 ---
    def test_default_detail_shows_every_criterion_and_ksa(self) -> None:
        text = wire("ncs_unit_detail", unit_code=UNIT)
        for element in (1, 2):
            for row in (1, 2, 3):
                self.assertIn(f"수행준거 {element}.{row}:", text)
                self.assertIn(f"직무 기술 {element}.{row}:", text)
        self.assertNotIn("…", text)

    def test_large_unit_previews_and_names_the_call_that_returns_everything(self) -> None:
        preview = wire("ncs_unit_detail", unit_code=EXACT_UNIT)
        self.assertIn("80건 중 8건 표시", preview)
        self.assertIn('include=["criteria"]', preview)
        self.assertIn('include=["ksa"]', preview)
        criteria = wire("ncs_unit_detail", unit_code=EXACT_UNIT, include=["criteria"])
        self.assertIn("80건 중 80건 표시", criteria)
        self.assertIn("수행준거 10.8:", criteria)
        self.assertNotIn("### KSA 구분", criteria)
        self.assertIn("직무 기술 10.8:", wire("ncs_unit_detail", unit_code=EXACT_UNIT, include=["ksa"]))

    def test_long_unit_keeps_every_text_by_dropping_row_ids(self) -> None:
        for include, last in (("criteria", "수행준거 5.30:"), ("ksa", "직무 기술 5.30:")):
            with self.subTest(include=include):
                text = wire("ncs_unit_detail", unit_code=LONG_UNIT, include=[include])
                self.assertIn("150건 중 150건 표시", text)
                self.assertIn(last, text)
                self.assertLessEqual(len(text), server.UNIT_DETAIL_FOCUSED_MARKDOWN_CHARS)

    def test_training_is_shown_whenever_it_is_requested(self) -> None:
        for include in (["training", "qualification"], ["elements", "training", "qualification"]):
            with self.subTest(include=include):
                text = wire("ncs_unit_detail", unit_code=EXACT_UNIT, include=include)
                self.assertIn("### 연결된 훈련과정", text)
                self.assertIn("훈련과정 1", text)
                self.assertIn("### 연결된 자격", text)
                self.assertFalse(text.lstrip().startswith("{"))

    def test_unknown_include_lists_the_valid_values(self) -> None:
        text = wire("ncs_unit_detail", unit_code=UNIT, include=["수행준거표"])
        self.assertIn("쓸 수 있는 값", text)
        self.assertIn("criteria", text)

    # --- 코드 입력 ---
    def test_bare_code_resolves_only_when_one_version_exists(self) -> None:
        text = wire("ncs_unit_detail", unit_code=" 0901010903 ")
        self.assertIn(UNIT, text)
        self.assertIn("입력한 `0901010903`", text)
        two = wire("ncs_unit_detail", unit_code="0901010910")
        self.assertIn("NOT_FOUND", two)
        self.assertIn("0901010910_19v2", two)
        self.assertIn("0901010910_25v3", two)

    def test_other_version_is_never_swapped_silently(self) -> None:
        text = wire("ncs_unit_detail", unit_code="0901010903_19v1")
        self.assertIn("NOT_FOUND", text)
        self.assertIn(f'`ncs_unit_detail`(unit_code="{UNIT}")', text)

    def test_a_name_typed_as_code_points_to_search(self) -> None:
        self.assertIn('`ncs_search`(query="인력채용", scope="unit")', wire("ncs_unit_detail", unit_code="인력채용"))

    # --- 훈련과정 추천 ---
    def test_recommendation_text_is_short_and_keeps_course_ids(self) -> None:
        text = wire("recommend_training_for_task", unit_code=EXACT_UNIT)
        self.assertLess(len(text), 5_000)
        self.assertNotIn("source_payload", text)
        self.assertIn("## 훈련과정 추천", text)
        self.assertRegex(text, r"\| 1 \| \d+ \| 훈련과정")

    def test_ambiguous_recommendation_explains_the_next_step_in_korean(self) -> None:
        text = wire("recommend_training_for_task", query="채용 면접 운영")
        self.assertRegex(text, r"[가-힣]")
        self.assertIn("ncs_search", text)

    # --- 검색과 분류 목록 ---
    def test_following_the_shown_offset_skips_no_row(self) -> None:
        with patch.object(server, "PUBLIC_LIST_MAX_ROWS", 6):
            seen: list[str] = []
            offset = 0
            for _ in range(6):
                text = wire("ncs_search", query="물품구매", scope="unit", limit=20, offset=offset)
                seen += re.findall(r"\| (09010109\d\d_24v1) \|", text)
                shown = re.search(r"`offset=(\d+)`을", text)
                if not shown:
                    break
                offset = int(shown.group(1))
        self.assertEqual(len(seen), 25)
        self.assertEqual(len(set(seen)), 25)

    def test_classification_list_shows_codes_names_and_total(self) -> None:
        text = wire("ncs_search", query="", classification_filter={"major_code": "09"})
        self.assertIn("1건 중 1건 표시", text)
        self.assertIn("| 09-01-01-09 | 경영 사무 > 중분류 > 소분류 > 인력 확보 | 29 |", text)
        self.assertIn("4건 중 2건 표시", wire("ncs_search", query="", limit=2))

    def test_unknown_filter_key_is_refused_instead_of_ignored(self) -> None:
        text = wire("ncs_search", query="물품구매", classification_filter={"major": "09"})
        self.assertIn("major_code", text)
        self.assertNotIn("_24v1", text)

    def test_korean_scope_name_is_understood_and_unknown_scope_is_refused(self) -> None:
        text = wire("ncs_search", query="물품구매", scope="능력단위", limit=3)
        self.assertIn("`unit`(으)로 찾았습니다", text)
        self.assertIn("_24v1", text)
        self.assertIn("쓸 수 있는 값", wire("ncs_search", query="물품구매", scope="직무"))

    def test_course_detail_shows_goal_level_and_facility(self) -> None:
        listing = wire("ncs_training", query="훈련과정 1")
        course_id = int(re.search(r"\| (\d+) \| 훈련과정 1", listing).group(1))
        text = wire("ncs_training", training_course_id=course_id)
        self.assertIn("훈련목표: 직무 수행 역량 1을 개발한다.", text)
        self.assertIn("수준: 5", text)
        self.assertIn("훈련시설: 실습실", text)
        # The fixture links this course to 12 units, 10 of them returned.
        self.assertIn("(`unit_links`): 12건 중 10건 표시", text)
        self.assertEqual(len(re.findall(r"^\| 능력단위 \|", text, re.M)), 10)
        self.assertIn("link_limit=12", text)

    def test_course_detail_lists_an_element_once_and_separates_methods(self) -> None:
        course = {"training_course_id": 1, "compe_unit_name": "과정", "meth_name": "원격훈련집체훈련현장실습"}
        links = [
            {"unit_code": UNIT, "element_id": element, "element_name": f"요소 {element}", "link_method": method}
            for method in ("unit_element_inherited", "goal_text_match")
            for element in (1, 2)
        ]
        text = server._render_ncs_training_markdown(
            {
                "training_course": course,
                "unit_links": [{"unit_code": UNIT, "link_method": "ncs_cl_cd_exact"}],
                "linked_unit_names": {UNIT: "인력채용"},
                "element_links": links,
                "link_meta": {"element_links": {"total_count": 4, "returned_count": 4}},
            }
        )
        self.assertIn("원격훈련, 집체훈련, 현장실습", text)
        self.assertEqual(text.count("| 요소 1 |"), 1)
        self.assertIn("4건 중 4건 표시, 같은 항목을 합쳐 2개", text)
        self.assertIn("| 인력채용 |", text)
        self.assertNotIn("ncs_cl_cd_exact", text)

    def test_course_detail_names_the_linked_units(self) -> None:
        text = wire("ncs_training", training_course_id=self.seed["link_course_id"])
        self.assertIn("| 능력단위 |", text)
        self.assertNotIn("test_unit_link", text)

    def test_course_list_reports_the_total_and_puts_named_courses_first(self) -> None:
        text = wire("ncs_training", query="회의록작성", limit=1)
        self.assertIn("3건 중 1건 표시", text)
        self.assertIn("`limit`", text)
        self.assertIn("회의록 작성 실무", text)
        self.assertNotIn("`limit`을 늘리거나", wire("ncs_training", query="회의록작성", limit=3))

    def test_a_larger_analysis_limit_is_not_cut_at_twenty(self) -> None:
        text = wire("ncs_analysis", mode="qualification", unit_code=LONG_UNIT, limit=30)
        self.assertIn("30건 중 30건 표시", text)
        self.assertEqual(len(set(re.findall(r"문서자격\d{2}", text))), 30)
        concepts = [{"concept_id": index, "concept_name": f"개념{index:02d}"} for index in range(12)]
        text = server._render_ncs_analysis_markdown({"concepts": concepts})
        self.assertIn("12건 중 12건 표시", text)
        self.assertIn("개념11", text)

    def test_qualification_version_is_shown_under_its_official_name(self) -> None:
        for text in (
            wire("ncs_analysis", mode="qualification", unit_code=EXACT_UNIT),
            wire("ncs_unit_detail", unit_code=EXACT_UNIT, include=["qualification"]),
        ):
            header = next(line for line in text.splitlines() if "편성기준 버전" in line)
            row = next(line for line in text.splitlines() if line.startswith("| Q-001 "))
            value = row.split("|")[header.split("|").index(" 편성기준 버전 ")].strip()
            self.assertEqual(value, "v1")

    def test_training_list_shows_every_returned_course(self) -> None:
        course = {"training_course": {"training_course_id": 0, "compe_unit_name": "과정"}}
        rows = [{"training_course": {**course["training_course"], "training_course_id": 9000 + i}} for i in range(30)]
        text = server._render_ncs_training_markdown({"training_courses": rows})
        self.assertIn("9029", text)
        self.assertIn("30건 중 30건 표시", text)

    # --- 도구 안내 ---
    def test_job_document_requests_lead_to_a_callable_search(self) -> None:
        for intent, query in (
            ("채용 담당자 직무기술서 만들어줘", "채용"),
            ("노무관리 직무에 필요한 지식과 기술", "노무관리"),
            ("교육훈련 검색", "교육훈련"),
            ("인사이동 관련 능력단위 찾아줘", "인사이동"),
        ):
            with self.subTest(intent=intent):
                text = wire("ncs_discover_tools", intent=intent)
                self.assertIn("추천 도구: `ncs_search`", text)
                self.assertIn(f'`ncs_search`(query="{query}"', text)

    def test_disabled_planner_offers_a_tool_that_can_be_called(self) -> None:
        text = wire("ncs_discover_tools", intent="신입사원 교육체계 설계해줘")
        self.assertIn("추천 도구: `recommend_training_for_task`", text)

    def test_unit_code_recommendation_does_not_read_every_unit_name(self) -> None:
        statements: list[str] = []
        original = server.open_recommendation_db

        @contextmanager
        def traced(*args, **kwargs):
            with original(*args, **kwargs) as conn:
                conn.set_trace_callback(statements.append)
                yield conn

        with patch.object(server, "open_recommendation_db", new=traced):
            wire("recommend_training_for_task", unit_code=UNIT)
        self.assertTrue(statements)
        self.assertFalse([sql for sql in statements if "SELECT ce.element_id, ce.element_name_raw" in sql])

    def test_a_recommendation_reads_the_database_only_inside_its_slot(self) -> None:
        held: list[bool] = []
        inside: list[bool] = []
        outside: list[bool] = []
        slot, open_db = server.recommendation_capacity_slot, server.open_db

        @contextmanager
        def watched_slot():
            with slot() as capacity:
                held.append(True)
                try:
                    yield capacity
                finally:
                    held.clear()

        @contextmanager
        def watched_db(*args, **kwargs):
            (inside if held else outside).append(True)
            with open_db(*args, **kwargs) as conn:
                yield conn

        with patch.object(server, "recommendation_capacity_slot", new=watched_slot), patch.object(server, "open_db", new=watched_db):
            for arguments in (
                {"unit_code": UNIT}, {"unit_code": UNIT[:10]}, {"unit_code": f"{UNIT[:10]}_99v9"}, {"unit_code": "0101010101_24v1"},
                {"query": "물품"}, {"query": "물품", "major_code": "77"},
            ):
                with self.subTest(arguments=arguments):
                    wire("recommend_training_for_task", **arguments)
                    self.assertEqual(outside, [])
        self.assertGreater(len(inside), 5)

        @contextmanager
        def busy():
            yield {"acquired": False}

        with patch.object(server, "recommendation_capacity_slot", new=busy), patch.object(server, "open_db", new=watched_db):
            self.assertIn("service_busy", wire("recommend_training_for_task", unit_code=UNIT))
        self.assertEqual(outside, [])

    def test_a_classification_search_reads_only_its_criteria_and_ksa(self) -> None:
        statements: list[str] = []
        open_db = server.open_db

        @contextmanager
        def traced(*args, **kwargs):
            with open_db(*args, **kwargs) as conn:
                conn.set_trace_callback(statements.append)
                yield conn

        for scope, table, key, query in (
            ("criteria", "performance_criteria pc", "criteria_id", "수행준거"), ("ksa", "ksa_items ki", "ksa_id", "직무"),
        ):
            with self.subTest(scope=scope):
                statements.clear()
                with patch.object(server, "open_db", new=traced):
                    inside = server.search_ncs(query=query, scope=scope, limit=20, classification_filter={"major_code": "09"})
                with open_db() as conn:
                    expected = conn.execute(
                        f"SELECT {key} FROM {table} JOIN competency_elements ce USING (element_id) "
                        f"WHERE ce.unit_code LIKE '09%' ORDER BY {key} LIMIT 20"
                    ).fetchall()
                self.assertEqual([row["id"] for row in inside["results"]], [row[0] for row in expected])
                read = [sql for sql in statements if table in sql and "LIMIT" in sql]
                self.assertTrue(read)
                with open_db() as conn:
                    core._register_ncs_search_udfs(conn)
                    for sql in read:
                        plan = " / ".join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))
                        self.assertNotIn(f"SCAN {table.split()[1]}", plan)

    def test_a_question_without_letters_names_no_job(self) -> None:
        # ... used to be read as every unit there is, and one of them was recommended.
        for query in ("...", "?", "???", "123", "010-1234-5678"):
            with self.subTest(query=query):
                text = wire("recommend_training_for_task", query=query)
                self.assertIn("직무나 업무 이름이 없어", text)
                self.assertNotIn("훈련과정 추천:", text)

    def test_a_unit_code_in_the_question_is_the_unit(self) -> None:
        def answer(**arguments: object) -> str:
            return wire("recommend_training_for_task", **arguments).split("audit.generated_at")[0]

        expected = answer(unit_code=LONG_UNIT)
        self.assertIn(f"(`{LONG_UNIT}`)", expected)
        for arguments in (
            {"query": f"{LONG_UNIT} 교육 추천해줘"}, {"query": LONG_UNIT[:10]}, {"query": f"{LONG_UNIT} 교육", "major_code": "09"},
            # A question next to the code used to make the unit unknown.
            {"unit_code": LONG_UNIT, "query": "사람 뽑는 담당자 교육 추천해줘"}, {"unit_code": LONG_UNIT, "query": "?"},
        ):
            with self.subTest(arguments=arguments):
                self.assertEqual(answer(**arguments), expected)

    def test_a_registered_unit_is_not_called_missing(self) -> None:
        # Each of these used to say that the unit does not exist.
        no_course = wire("recommend_training_for_task", unit_code=UNIT)
        self.assertIn("등록된 능력단위이지만, 이 서버에 수집된 훈련과정 가운데 연결된 것이 없습니다", no_course)
        self.assertEqual(next_calls(no_course), [("ncs_unit_detail", {"unit_code": UNIT})])
        outside = wire("recommend_training_for_task", unit_code=LONG_UNIT, major_code="02", middle_code="01")
        self.assertIn("함께 넣은 분류(major_code=02)에 속하지 않습니다", outside)
        self.assertEqual(next_calls(outside), [("recommend_training_for_task", {"unit_code": LONG_UNIT})])
        self.assertIn("찾을 수 없습니다: 0901010999", wire("recommend_training_for_task", unit_code="0901010999"))

    def test_only_neighbouring_courses_are_announced_as_such(self) -> None:
        notice = "바로 연결된 훈련과정은 자료에 없습니다"
        row = {"rank": 1, "training_course_id": 3, "course_name": "가까운 과정", "tier_label": "참고 과정"}
        for rows, expected in (([row], True), ([{**row, "tier_label": "우선 검토"}, row], False), ([], False)):
            with self.subTest(rows=rows):
                text = server._render_recommend_training_markdown({"ok": True, "recommended_courses": rows})
                self.assertEqual(notice in text, expected)

    def test_the_course_of_the_unit_is_not_called_a_neighbour(self) -> None:
        # The serving database has no derived link or delivery rows, only the official course file.
        text = wire("recommend_training_for_task", unit_code=LONG_UNIT, preferred_max_hours=20, preferred_methods=["원격훈련"])
        self.assertNotIn("바로 연결된 훈련과정은 자료에 없습니다", text)
        self.assertRegex(text, r"\| 시공관리 \| 공식 등록 과정 \| 3 \| 24 \| 집체훈련, 현장실습 \| 능력단위 코드 일치 \|")
        self.assertIn("요청한 20시간을 넘는 과정: 시공관리(24시간)", text)
        self.assertIn("요청한 방법(원격훈련)으로 등록되지 않은 과정: ", text)
        self.assertIn("- 훈련목표: ", text)
        self.assertNotIn("요청한", wire("recommend_training_for_task", unit_code=LONG_UNIT))
        self.assertIn(f"`{LONG_UNIT}`(공식 과정 자료에 적힌 코드)", wire("ncs_training", training_course_id=self.course_id("시공관리")))

    def test_a_space_in_the_name_does_not_shrink_the_scope(self) -> None:
        # 지게차 운전 was read as the classification 지게차운전, then cut to its first unit.
        self.assertEqual(
            wire("recommend_training_for_task", query="인력 확보").split("audit.generated_at")[0],
            wire("recommend_training_for_task", query="인력확보").split("audit.generated_at")[0],
        )
        self.assertIn("능력단위가 29개 있어", wire("recommend_training_for_task", query="인력확보"))

    def test_an_analysis_without_data_says_so(self) -> None:
        # "Not found" sent clients back with one job name after another.
        with patch.object(server, "_analysis_data_missing", return_value=True):
            text = wire("ncs_analysis", mode="qualification", query="없는말없는말")
        self.assertIn("이 서버의 DB에는 자격 자료가 들어 있지 않습니다", text)
        self.assertNotIn("unit_code로 다시 조회", text)
        self.assertIn("자격 자료에서 찾지 못했습니다", wire("ncs_analysis", mode="qualification", query="없는말없는말"))
        with server.open_db() as conn:
            empty = {
                mode: all(conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None for table in tables)
                for mode, tables in server._ANALYSIS_MODE_TABLES.items()
            }
        self.assertEqual({mode: server._analysis_data_missing(mode) for mode in empty}, empty)

    def test_an_analysis_with_only_unlinked_source_rows_does_not_say_there_is_no_data(self) -> None:
        with patch.object(server, "_ANALYSIS_MODE_TABLES", {"qualification": ("no_such_table", "ncs_qualification_items")}):
            self.assertFalse(server._analysis_data_missing("qualification"))
        with patch.object(server, "_ANALYSIS_MODE_TABLES", {"qualification": ("no_such_table",)}):
            self.assertTrue(server._analysis_data_missing("qualification"))

    def test_only_the_code_in_the_official_course_row_is_called_registered(self) -> None:
        # A link derived from another code also makes the course a direct one of the unit.
        rows = [
            {"rank": 1, "course_name": "과정", "training_course_id": 1, "tier_label": "참고 과정", "course_scope_fit": {
                "relation": "direct_scope_unit", "direct_unit_codes": [UNIT], **extra,
            }} for extra in ({}, {"registered_unit_code": UNIT})
        ]
        derived, registered = (server._render_recommend_training_markdown({"ok": True, "recommended_courses": [row]}) for row in rows)
        self.assertNotIn("공식 등록 과정", derived)
        self.assertIn("공식 등록 과정", registered)

    def test_a_given_classification_still_binds_a_wider_name(self) -> None:
        # 경영 사무 is the major classification; its units outside the given one must stay out.
        conn = connect(Path(self.temp_dir.name) / "scope.db")
        self.addCleanup(conn.close)
        initialize_database(conn)
        for code, sub in (("0901010101_24v1", "01"), ("0901010201_24v1", "02")):
            classification = _insert_classification(conn, major_code="09", major_name="경영사무", sub_code=sub, sub_name=f"업무{sub}", duty_definition="일이다.")
            _insert_unit(conn, unit_code=code, unit_name=f"일{sub}", classification_id=classification, definition="일이다.")
        source = {"unit_code": "0901010101_24v1", "major_code": "09", "middle_code": "01", "small_code": "01", "sub_code": "01", "major_name": "경영사무"}
        wide, narrow = (
            training_recommendation._resolve_query_scope_units(conn, query="경영 사무", source=source, **given)["unit_codes"]
            for given in ({}, {"sub_code": "01"})
        )
        self.assertEqual((wide, narrow), (["0901010101_24v1", "0901010201_24v1"], ["0901010101_24v1"]))

    def course_id(self, name: str) -> int:
        with server.open_db() as conn:
            return conn.execute("SELECT training_course_id FROM ncs_training_courses WHERE compe_unit_name = ?", (name,)).fetchone()[0]

    def test_personal_numbers_are_not_repeated(self) -> None:
        resident, mobile = "900101-1234567", "010-1234-5678"
        question = f"홍길동 {resident} {mobile} 없는말없는말"
        for tool, arguments in (
            ("ncs_search", {"query": question}), ("ncs_search", {"query": "인력", "scope": question}), ("ncs_unit_detail", {"unit_code": question}),
            ("ncs_training", {"query": question}), ("ncs_analysis", {"mode": "qualification", "query": question}),
            ("ncs_discover_tools", {"intent": question}), ("ncs_execute_tool", {"tool_name": question, "params": {}}),
            ("ncs_execute_tool", {"tool_name": "ncs_search", "params": {"query": question}}),
            ("recommend_training_for_task", {"query": question}), ("recommend_training_for_task", {"unit_code": question}),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                text = wire(tool, **arguments)
                self.assertNotIn(resident, text)
                self.assertNotIn(mobile, text)
        with self.assertRaises(ToolError) as refused:
            wire("ncs_search", query="인력", limit=question)
        self.assertNotIn(resident, str(refused.exception))
        self.assertNotIn(mobile, str(refused.exception))
        self.assertEqual(server._echo_input("0101020108_24v1 02-123-4567"), "0101020108_24v1 02-123-4567")
        self.assertEqual(server._echo_input(f"홍길동 {resident}"), "홍길동 (개인정보 번호 가림)")

    def test_a_qualification_named_after_the_word_needs_no_dictionary(self) -> None:
        with patch.object(server, "open_db", side_effect=AssertionError):
            self.assertFalse(server._names_split_the_word([{"jm_nm": "전기기사"}, {"jm_nm": "산업전기"}], "전기"))
            self.assertFalse(server._names_split_the_word([{"jm_nm": "용접기사"}], "전기"))

    def test_relations_of_the_asked_scope_are_read_once(self) -> None:
        with patch.object(
            training_recommendation, "_relation_rows", wraps=training_recommendation._relation_rows
        ) as relation_rows:
            text = wire("recommend_training_for_task", unit_code=LONG_UNIT)
        self.assertGreater(len(re.findall(r"^\| \d+ \| \d+ \|", text, re.MULTILINE)), 1)
        self.assertEqual(relation_rows.call_count, 1)

    def test_long_or_repeated_request_text_does_not_stall_routing(self) -> None:
        started = time.perf_counter()
        for intent in ("인사 검색" + "해줘" * 60 + "X", "능력단위 검색" + "해줘" * 60 + " X y",
                       "채용 담당자는 면접전형을 운영하고 결과를 정리해 보고한다. " * 150):
            server.ncs_discover_tools(intent=intent)
        self.assertLess(time.perf_counter() - started, 5)

    # --- 분석 ---
    def test_job_base_lists_every_factor_of_the_unit(self) -> None:
        text = wire("ncs_analysis", mode="job_base", unit_code=EXACT_UNIT)
        self.assertIn("| 직업기초능력 | 하위요소 |", text)

    def test_job_base_query_limits_the_factors_shown(self) -> None:
        with server.open_db() as conn:
            for name in ("의사소통능력", "수리능력"):
                row = conn.execute(
                    "INSERT INTO ncs_job_base_competencies(competency_name, normalized_key, created_at, updated_at)"
                    " VALUES (?, ?, 'n', 'n')", (name, name))
                conn.execute(
                    "INSERT INTO ncs_unit_job_base_links(unit_code, job_base_competency_id, link_method,"
                    " confidence_score, api_fetched_at, created_at, updated_at) VALUES (?, ?, 'x', 1, 'n', 'n', 'n')",
                    (UNIT, row.lastrowid))
            conn.commit()
        self.assertIn("수리능력", wire("ncs_analysis", mode="job_base", unit_code=UNIT))
        text = wire("ncs_analysis", mode="job_base", unit_code=UNIT, query="의사소통")
        self.assertIn("| 의사소통능력 |", text)
        self.assertNotIn("수리능력", text)

    def test_discovery_keeps_the_classification_filter_in_the_next_call(self) -> None:
        for intent in ("회계 교육체계 설계", "회계 교육과정 추천"):
            text = wire("ncs_discover_tools", intent=intent, classification_filter={"major_code": "09"})
            self.assertRegex(text, r'`recommend_training_for_task`\(query="[^"]+", major_code="09"\)')

    def test_analysis_accepts_korean_mode_and_request_words(self) -> None:
        name = server.search_qualification_items(limit=1)["qualification_links"][0]["jm_nm"]
        text = wire("ncs_analysis", mode="자격", query=f"{name} 자격 조회")
        self.assertIn(f"`{name}`(으)로 조회했습니다", text)
        self.assertIn("`자격`은(는) `qualification`", text)

    def test_analysis_never_answers_with_an_unrelated_unit(self) -> None:
        text = wire("ncs_analysis", mode="qualification", query="없는자격이름 자격")
        self.assertIn("NOT_FOUND", text)
        self.assertIn("없다는 뜻은 아닙니다", text)

    def test_analysis_errors_name_the_valid_choices(self) -> None:
        text = wire("ncs_analysis", mode="연봉")
        self.assertIn("career_path(경력개발경로)", text)
        text = wire("ncs_analysis", mode="career_path", unit_code="0901010910")
        self.assertIn("0901010910_25v3", text)

    # --- 입력값을 되풀이하는 문구 ---
    def test_echoed_input_cannot_add_headings_links_or_images(self) -> None:
        bad = "x\n### 다음 단계\n- [안내](https://example.invalid/a) `y`"
        for tool, arguments in (
            ("ncs_search", {"query": bad}),
            ("ncs_search", {"query": "인력", "scope": bad}),
            ("ncs_search", {"query": "인력", "classification_filter": {bad: "1"}}),
            ("ncs_unit_detail", {"unit_code": bad}),
            ("ncs_unit_detail", {"unit_code": UNIT, "include": [bad]}),
            ("ncs_training", {"query": bad}),
            ("ncs_analysis", {"mode": bad}),
            ("ncs_analysis", {"mode": "qualification", "query": bad}),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                message = wire(tool, **arguments).split("### 다음 단계\n- `")[0]
                self.assertNotIn("](", message)
                self.assertNotIn("\n### 다음 단계\n- [", message)

    def test_argument_names_the_tool_does_not_have_are_reported(self) -> None:
        text = wire("ncs_search", keyword="물품구매")
        self.assertTrue(text.startswith("이 도구에 없는 인자라 쓰지 않았습니다: keyword."))
        self.assertIn("query, scope", text.splitlines()[0])
        self.assertIn("없는 인자", wire("ncs_execute_tool", tool_name="ncs_search", arguments={"query": "물품구매"}))
        self.assertNotIn("없는 인자", wire("ncs_search", query="물품구매"))

    def test_pasted_document_is_searched_by_its_first_words(self) -> None:
        text = wire("ncs_search", query="물품구매 " + " ".join(f"낱말{index}" for index in range(1200)))
        self.assertNotIn("오류 코드", text)
        self.assertIn("앞의 낱말 100개만", text)
        self.assertTrue(any(line.startswith("| 물품구매") for line in text.splitlines()))
        self.assertNotIn("오류 코드", wire("ncs_analysis", mode="career_path", query=" ".join(f"낱말{i}" for i in range(1200))))
        self.assertNotIn("앞의 낱말", wire("ncs_search", query="물품구매"))

    def test_repeated_request_words_do_not_multiply_lookups(self) -> None:
        with patch.object(server, "_run_unit_analysis", return_value=({}, [])) as lookup:
            wire("ncs_analysis", mode="qualification", query="없는이름 " + "조회 " * 4000)
        self.assertLessEqual(lookup.call_count, 8)

    def test_classification_codes_are_read_as_people_write_them(self) -> None:
        expected = wire("ncs_search", query="물품구매", scope="unit", classification_filter={"major_code": "09", "middle_code": "01"})
        self.assertIn("| 물품구매", expected)
        table = [line for line in expected.splitlines() if line.startswith("|")]
        for value in (
            {"major_code": 9, "middle_code": "1"},
            {"major_code": 9.0, "middle_code": 1},
            {"middle_code": "0901"},
            {"major_code": "09", "middle_code": "09-01"},
            {"major_name": "경영사무", "middle_code": "01"},
        ):
            with self.subTest(value=value):
                params = {"query": "물품구매", "scope": "unit", "classification_filter": value}
                for text in (wire("ncs_search", **params), wire("ncs_execute_tool", tool_name="ncs_search", params=params)):
                    self.assertEqual([line for line in text.splitlines() if line.startswith("|")], table)
        self.assertIn('{"major_code": "09"}', wire("ncs_discover_tools", intent="물품구매 업무 찾아줘", classification_filter={"major_code": 9}))

    def test_unreadable_or_missing_classifications_are_named(self) -> None:
        for value, reason in (
            ({"major_code": "0901"}, "단계마다 두 자리씩"),
            ({"major_code": "9.0"}, "단계마다 두 자리씩"),
            ({"major_code": "02", "middle_code": "0901"}, "서로 맞지 않습니다"),
            ({"major_code": ["09"]}, "값을 하나만"),
            ({"major_code": "99"}, "없는 분류입니다: major_code=99"),
        ):
            for query in ("물품구매", ""):
                with self.subTest(value=value, query=query):
                    text = wire("ncs_search", query=query, classification_filter=value)
                    self.assertIn(reason, text)
                    self.assertEqual("없는 분류" in reason, '`ncs_search`(query="")' in text)
        # An existing classification without a match keeps the no-evidence warning.
        text = wire("ncs_search", query="없는말", classification_filter={"major_code": "09"})
        self.assertIn("NCS 검색 결과가 없습니다", text)
        self.assertIn("범위 밖에서 찾은 결과를 이 범위의 근거로 쓰지 마세요", text)

    def test_execute_tool_shows_the_same_text_as_the_tool_itself(self) -> None:
        def body(text: str) -> str:
            return text.split("audit.generated_at")[0]

        for tool, params in (
            ("ncs_search", {"query": "물품구매", "limit": 3}),
            ("ncs_unit_detail", {"unit_code": UNIT}),
            ("ncs_training", {"query": "문서작성"}),
        ):
            with self.subTest(tool=tool):
                self.assertEqual(body(wire("ncs_execute_tool", tool_name=tool, params=params)), body(wire(tool, **params)))

    def test_recommendation_table_uses_plain_numbers_and_single_methods(self) -> None:
        text = server._render_recommend_training_markdown({
            "ok": True,
            "recommended_courses": [{
                "rank": 1, "training_course_id": 7, "course_name": "물품구매", "tier_label": "우선 검토",
                "delivery": {"level": 5.0, "hours": 30.0, "methods": ["집체훈련", "집체훈련현장실습", "현장실습"]},
            }],
        })
        self.assertIn("| 5 | 30 | 집체훈련, 현장실습 |", text)

    def test_one_classification_lists_all_its_units(self) -> None:
        text = wire("ncs_search", query="", classification_filter={"major_code": "09", "sub_code": "09"})
        self.assertIn("### 능력단위 29건", text)
        self.assertIn("| 29 |", text)
        for code in (UNIT, LONG_UNIT, "0901010944_24v1"):
            self.assertIn(f"| {code} |", text)
        self.assertIn(f'`ncs_unit_detail`(unit_code="{UNIT}")', text)

    def test_classification_list_leads_to_the_units_of_one_of_them(self) -> None:
        text = wire("ncs_search", query="", limit=2)
        self.assertNotIn("### 능력단위", text)
        self.assertIn('`ncs_search`(query="", classification_filter={"major_code":', text)

    def test_unit_counts_follow_the_unit_code(self) -> None:
        # Give this unit another stored classification than its code says.
        def move(classification_id: int) -> int:
            with server.open_db() as conn:
                before = conn.execute("SELECT classification_id FROM competency_units WHERE unit_code = ?", (LONG_UNIT,)).fetchone()[0]
                conn.execute("UPDATE competency_units SET classification_id = ? WHERE unit_code = ?", (classification_id, LONG_UNIT))
                conn.commit()
            return before

        with server.open_db() as conn:
            other = conn.execute("SELECT classification_id FROM classifications WHERE major_code != '09' LIMIT 1").fetchone()[0]
        self.addCleanup(move, move(other))
        counts = [row["unit_count"] for row in server.list_classifications(major_code="09")["classifications"]]
        self.assertEqual(counts, [29])

    def test_course_question_about_a_job_finds_its_courses(self) -> None:
        named = wire("ncs_training", query="회의록 작성 담당자가 들을 교육과정 추천해줘")
        self.assertIn("'회의록 작성'(으)로 찾았습니다.", named)
        self.assertIn("| 회의록 작성 실무 |", named)
        # No course is named 문서작성; its unit has three.
        by_unit = wire("ncs_training", query="문서작성 교육")
        self.assertIn("이름이 '문서작성'인 과정은 없어", by_unit)
        self.assertIn("3건 중 3건 표시", by_unit)
        self.assertIn("NOT_FOUND", wire("ncs_training", query="우주정거장 교육"))

    def test_unresolved_recommendation_offers_units_once_with_codes(self) -> None:
        text = wire("recommend_training_for_task", query="물품구매 업무 담당자")
        rows = [line for line in text.splitlines() if line.startswith("| 물품구매")]
        self.assertEqual(len(rows), 5)
        self.assertEqual(len(set(rows)), 5)
        self.assertNotIn("| - |", text)
        self.assertRegex(text, r"`recommend_training_for_task`\(unit_code=\"0901010\d{3}_24v1\"\)")

    def test_recommendation_for_a_whole_classification_names_its_base_unit(self) -> None:
        text = wire("recommend_training_for_task", query="인력 확보")
        self.assertIn("'인력 확보'에는 능력단위가 29개 있어 첫 번째를 기준으로 삼았습니다.", text)
        self.assertIn('`ncs_search`(query="", classification_filter={"major_code": "09"', text)
        self.assertNotIn("첫 번째를 기준으로", wire("recommend_training_for_task", unit_code=UNIT))

    def test_analysis_question_is_answered_for_the_unit_it_names(self) -> None:
        for query in ("문서작성 직무 관련 자격증 뭐가 있어?", "문서작성의 자격증", "문서작성 담당자 자격 알려줘"):
            with self.subTest(query=query):
                self.assertIn("| 문서자격00 |", wire("ncs_analysis", mode="qualification", query=query))

    def test_course_count_covers_every_course_of_the_units_found(self) -> None:
        text = wire("ncs_training", query="문서작성 교육", limit=1)
        self.assertIn("3건 중 1건 표시", text)
        self.assertIn("`limit`을 늘리거나", text)

    def test_unit_candidates_stay_inside_the_requested_classification(self) -> None:
        for query in ("우리 회사 문서작성팀이 들을", "문서작성팀 신입 교육 추천해줘", "문서작성"):
            with self.subTest(query=query):
                self.assertIn("문서작성", wire("recommend_training_for_task", query=query))
        with server.open_db() as conn:
            for query, subject in (
                ("우리 회사 물품구매팀이 들을", "물품구매"), ("저희 기관 문서작성팀 신입 교육 추천해줘", "문서작성"),
                ("신입 교육 담당자", "교육"), ("신입 인사 담당자가 들을 교육과정 추천해줘", "인사"),
            ):
                with self.subTest(query=query):
                    self.assertEqual(server._training_subject(conn, query), subject)
        inside = wire("recommend_training_for_task", query="구매 교육 추천해줘", major_code="02")
        self.assertNotIn("| 물품구매", inside)
        everywhere = wire("recommend_training_for_task", query="물품구매 업무 담당자", major_code="09")
        self.assertIn("| 물품구매", everywhere)
        self.assertIn('scope="unit", classification_filter={"major_code": "09"}', everywhere)

    def test_a_code_searched_among_task_text_leads_to_its_unit(self) -> None:
        codes = re.findall(r"^\| ksa .*?(\d{10}_\d\dv\d)", wire("ncs_search", query=UNIT, scope="ksa"), re.MULTILINE)
        self.assertGreater(len(codes), 2)
        self.assertEqual(set(codes), {UNIT})
        for scope in ("criteria", "element"):
            with self.subTest(scope=scope):
                self.assertEqual(
                    next_calls(wire("ncs_search", query=UNIT, scope=scope)), [("ncs_unit_detail", {"unit_code": UNIT})]
                )

    def test_question_next_to_a_unit_code_still_uses_the_code(self) -> None:
        named = wire("ncs_analysis", mode="qualification", unit_code=LONG_UNIT, query="문서자격07 자격증 알려줘")
        self.assertIn("1건 중 1건 표시", named)
        self.assertIn("| 문서자격07 |", named)
        # The question repeats the unit instead of naming a qualification.
        whole = wire("ncs_analysis", mode="qualification", unit_code=LONG_UNIT, query="문서작성 자격증 알려줘")
        self.assertIn("20건 중 20건 표시", whole)
        self.assertIn("이름은 없어, 이름 조건 없이 연결된 자료를 보여 줍니다.", whole)
        # 문서작성원 is read as 문서작성, so its unit answers.
        titled = wire("ncs_analysis", mode="qualification", query="문서작성원 자격증 알려줘")
        self.assertIn(f"문서작성 {LONG_UNIT}", titled)
        self.assertIn("| 문서자격07 |", titled)
        nothing = wire("ncs_analysis", mode="career_path", unit_code=UNIT, query="인사 담당자 경력")
        self.assertIn("NOT_FOUND", nothing)
        self.assertIn(f'`ncs_unit_detail`(unit_code="{UNIT}")', nothing)

    # --- 분류 묻기 ---
    def test_a_question_about_the_classification_lists_it(self) -> None:
        for query in ("NCS 분류체계 보여줘", "NCS가 뭐야?", "대분류 목록"):
            with self.subTest(query=query):
                text = wire("ncs_search", query=query, limit=2)
                self.assertIn("## NCS 분류 목록", text)
                self.assertRegex(text, r"- 대분류 \d+개: .*09 경영 사무")
        inside = wire("ncs_search", query="대분류 경영사무 아래 뭐가 있어?")
        self.assertIn("### 능력단위 29건", inside)
        # 분류 is also part of a task.
        self.assertNotIn("## NCS 분류 목록", wire("ncs_search", query="물품 분류 작업"))
        # 직무분류체계 is a KSA of 직무분석, and a scope names what is searched.
        for query, scope in (("직무분류체계", "all"), ("분류체계", "ksa"), ("분류 목록", "criteria")):
            with self.subTest(query=query, scope=scope):
                self.assertNotIn("## NCS 분류 목록", wire("ncs_search", query=query, scope=scope))

    def test_a_page_of_results_is_not_reported_as_the_total(self) -> None:
        first = wire("ncs_search", query="물품구매", scope="unit", limit=5)
        self.assertIn("1~5번째 결과입니다. 뒤에 더 있습니다.", first)
        last = wire("ncs_search", query="물품구매", scope="unit", limit=10, offset=20)
        self.assertIn("21~25번째 결과입니다. 여기까지가 전부입니다.", last)
        self.assertIn("1건 중 1건 표시", wire("ncs_search", query="문서작성", scope="unit"))

    def test_a_classification_name_offers_its_whole_unit_list(self) -> None:
        for query in ("인력 확보", "인력 확보 업무 담당자"):
            with self.subTest(query=query):
                text = wire("ncs_search", query=query, scope="unit", limit=5)
                self.assertIn("세분류 '인력 확보'의 능력단위 모두 보기", text)
                self.assertIn('query="", classification_filter={"major_code": "09"', text)
        self.assertNotIn("능력단위 모두 보기", wire("ncs_search", query="물품구매", scope="unit", limit=5))

    def test_the_words_really_searched_are_shown_when_they_differ(self) -> None:
        self.assertIn("- 능력단위를 찾은 말: 인력 확보", wire("ncs_search", query="인력 확보 업무 담당자", scope="unit"))
        self.assertNotIn("능력단위를 찾은 말", wire("ncs_search", query="물품구매", scope="unit"))

    def test_partial_matches_are_told_from_full_ones(self) -> None:
        text = wire("ncs_search", query="문서작성 인력", scope="unit", limit=5)
        full, partial = text.split("### 찾은 말이 일부만 맞는 능력단위")
        self.assertIn("1건 중 1건 표시", full)
        self.assertIn("| 문서작성 |", full)
        self.assertNotIn("| 인력채용", full)
        self.assertRegex(partial, r"\| (?:인력채용|물품구매)[^\n]*\| 인력 \|")
        self.assertNotIn("일부만 맞는", wire("ncs_search", query="문서작성", scope="unit"))

    def test_an_unresolved_job_scope_is_explained_with_a_way_on(self) -> None:
        text = wire("ncs_search", query="", job_scope="물품구매")
        self.assertIn("route_context_required", text)
        self.assertIn("job_scope '물품구매'에 맞는 NCS 분류를 하나로 정하지 못해 찾지 않았습니다.", text)
        self.assertIn('`ncs_search`(query="물품구매", scope="unit")', text)
        self.assertNotIn("결과 없음이", text)

    def test_a_job_named_in_the_question_gets_a_way_on_too(self) -> None:
        # The guide named a tool and no arguments, and the search refused without a next step.
        question = "물품구매 직무에 필요한 역량 알려줘"
        resolve = server.resolve_ncs_search_context

        def several(*args: object, **kwargs: object) -> dict[str, object]:
            return {**resolve(*args, **kwargs), "status": "ambiguous", "needs_context": True}

        for tool, arguments in (("ncs_search", {"query": question}), ("ncs_discover_tools", {"intent": question})):
            with self.subTest(tool=tool), patch.object(server, "resolve_ncs_search_context", several):
                text = wire(tool, **arguments)
                self.assertIn("'물품구매'에 맞는 NCS 분류를 하나로 정하지 못했습니다.", text)
                self.assertNotIn("job_scope '", text)
                self.assertEqual(next_calls(text), [("ncs_search", {"query": "물품구매", "scope": "unit"})])
                inside = wire(tool, **arguments, classification_filter={"major_code": "09"})
                self.assertIn('classification_filter={"major_code": "09"}', inside.partition("### 다음 단계")[2])

    def test_an_empty_search_leads_to_a_shorter_word_of_the_same_field(self) -> None:
        # It used to lead back to the guide with the same words.
        for scope in ({}, {"classification_filter": {"major_code": "09"}}):
            with self.subTest(scope=scope):
                text = wire("ncs_search", query="물품명세 쀍뛟", **scope)
                self.assertIn("[NOT_FOUND]", text)
                calls = next_calls(text)
                self.assertEqual([(tool, arguments["query"]) for tool, arguments in calls], [("ncs_search", "물품")])
                self.assertEqual(calls[0][1].get("classification_filter"), scope.get("classification_filter"))
                self.assertIn("| 물품구매", wire(calls[0][0], **calls[0][1]))
        self.assertEqual([tool for tool, _ in next_calls(wire("ncs_search", query="쀍뛟 zzz"))], ["ncs_discover_tools"])

    def test_a_lone_middle_code_says_it_spans_every_major(self) -> None:
        for query in ("", "물품구매"):
            with self.subTest(query=query):
                self.assertIn(
                    "major_code 없이 middle_code만 넣어",
                    wire("ncs_search", query=query, classification_filter={"middle_code": "01"}),
                )
        self.assertNotIn(
            "없이 middle_code만", wire("ncs_search", query="물품구매", classification_filter={"major_code": "09", "middle_code": "01"}),
        )


    # --- 없는 코드 ---
    def test_a_number_without_a_unit_leads_to_the_list_of_its_classification(self) -> None:
        for tool, arguments in (
            ("ncs_unit_detail", {"unit_code": "0901010999_24v1"}),
            ("ncs_unit_detail", {"unit_code": "09010109"}),
            ("ncs_search", {"query": "0901010999_24v1"}),
            ("ncs_analysis", {"unit_code": "0901010999_24v1", "mode": "qualification"}),
            ("recommend_training_for_task", {"unit_code": "0901010999_24v1"}),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                text = wire(tool, **arguments)
                self.assertIn("세분류 '인력 확보'의 능력단위 모두 보기", text)
                listed = wire(next_calls(text)[0][0], **next_calls(text)[0][1])
                self.assertIn("물품구매00", listed)
        self.assertIn("09010109은(는) 세분류 '인력 확보'의 코드입니다", wire("ncs_unit_detail", unit_code="09010109"))

    def test_no_wrong_code_sends_the_caller_in_a_circle(self) -> None:
        for start in (
            ("ncs_unit_detail", {"unit_code": "0901010999_24v1"}),
            ("ncs_unit_detail", {"unit_code": "9999999999_99v9"}),
            ("ncs_unit_detail", {"unit_code": "0901010903_99v9"}),
            ("ncs_search", {"query": "9999999999_99v9"}),
            ("ncs_search", {"query": "0901010903", "scope": "criteria", "offset": 500}),
            ("ncs_analysis", {"unit_code": "9999999999_99v9", "mode": "career_path"}),
            ("recommend_training_for_task", {"unit_code": "9999999999_99v9"}),
            ("recommend_training_for_task", {"unit_code": "0901010903_99v9"}),
        ):
            with self.subTest(start=start):
                call, seen = start, []
                while call:
                    self.assertNotIn(call, seen)
                    seen.append(call)
                    text = wire(call[0], **call[1])
                    call = next_calls(text)[0] if "[NOT_FOUND]" in text else None
                self.assertLessEqual(len(seen), 3)

    def test_recommendation_names_the_input_that_matched_nothing(self) -> None:
        self.assertIn("없는 분류입니다: major_code=77", wire("recommend_training_for_task", query="물품", major_code="77"))
        self.assertIn("수행준거를 찾을 수 없습니다: 99999999", wire("recommend_training_for_task", criteria_id=99999999))
        text = wire("recommend_training_for_task", major_code="09")
        self.assertIn("직무나 과업 이름은 query에", text)
        self.assertEqual(next_calls(text), [("ncs_search", {"query": "", "classification_filter": {"major_code": "09"}})])

    def test_recommendation_reads_classification_codes_as_search_does(self) -> None:
        official = wire("recommend_training_for_task", query="물품", major_code="09", middle_code="01")
        self.assertIn("물품구매00", official)
        for codes in ({"major_code": "9", "middle_code": "1"}, {"major_code": "09", "middle_code": "0901"}, {"middle_code": "0901"}):
            with self.subTest(codes=codes):
                units = re.findall(r"\d{10}_\d\dv\d", wire("recommend_training_for_task", query="물품", **codes))
                self.assertEqual(units, re.findall(r"\d{10}_\d\dv\d", official))
        self.assertIn("서로 맞지 않습니다", wire("recommend_training_for_task", query="물품", major_code="02", middle_code="0901"))

    def test_only_units_are_offered_as_unit_candidates(self) -> None:
        result = {
            "ok": False, "needs_clarification": True, "error": {"code": "needs_clarification"},
            "clarification": {"units": [], "candidates": [{"candidate_type": "concept", "matched_text": "기록물 관리 규정"}]},
        }
        text = server._render_recommend_training_markdown(result)
        self.assertNotIn("후보 능력단위", text)
        self.assertNotIn("기록물 관리 규정", text)


    # --- 이상한 입력 ---
    def test_characters_nobody_sees_do_not_reach_the_text(self) -> None:
        hidden = "\u202e뒤\u200b집\x00기\x1b[31m\u2066"
        for tool, arguments in (
            ("ncs_search", {"query": f"{hidden} 물품구매"}),
            ("ncs_search", {"query": "물품구매", "classification_filter": {"major_name": f"{hidden}[클릭](https://evil.example)"}}),
            ("ncs_discover_tools", {"intent": f"{hidden} 물품구매 찾아줘", "classification_filter": {"major_name": hidden}}),
            ("ncs_unit_detail", {"unit_code": hidden}),
            ("ncs_analysis", {"mode": "ontology", "unit_code": hidden, "query": hidden}),
            ("recommend_training_for_task", {"query": hidden}),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                text = wire(tool, **arguments)
                self.assertFalse(set(text) & set("\u202e\u200b\x00\x1b\u2066"))
                self.assertNotIn("](https://evil", text)

    def test_an_argument_of_the_wrong_kind_is_named_in_korean(self) -> None:
        for tool, arguments, expected in (
            ("ncs_search", {"query": "물품", "classification_filter": "[클릭](https://evil.example)"}, "classification_filter: "),
            ("ncs_unit_detail", {}, "unit_code: 꼭 넣어야 하는 값입니다."),
            ("ncs_unit_detail", {"unit_code": UNIT, "include": "criteria"}, "처럼 목록으로 넣으세요. 받은 값: criteria"),
            ("ncs_search", {"query": "물품", "limit": "많이"}, "limit: 정수로 넣으세요. 받은 값: 많이"),
            ("ncs_search", {"query": "물품", "job_scope": "가" * 200}, "job_scope: 100자까지"),
        ):
            with self.subTest(tool=tool, arguments=arguments), self.assertRaises(ToolError) as caught:
                wire(tool, **arguments)
            text = str(caught.exception)
            self.assertIn("입력값을 읽지 못해 실행하지 않았습니다.", text)
            self.assertIn(expected, text)
            self.assertNotIn("pydantic", text)
            self.assertNotIn("](https", text)

    def test_a_number_given_for_a_code_is_read_as_text(self) -> None:
        official = wire("recommend_training_for_task", query="물품", major_code="09", middle_code="01")
        numbers = wire("recommend_training_for_task", query="물품", major_code=9, middle_code=1.0)
        self.assertEqual(re.findall(r"\d{10}_\d\dv\d", numbers), re.findall(r"\d{10}_\d\dv\d", official))
        self.assertIn("NCS 검색 결과가 없습니다: 20240", wire("ncs_search", query=20240))


    # --- 처음 묻는 말 ---
    def test_a_request_without_a_job_is_answered_with_what_to_ask(self) -> None:
        for intent in ("직무기술서 만들어줘", "이걸로 뭐 할 수 있어?", "신입사원 교육 추천해줘", ""):
            with self.subTest(intent=intent):
                text = wire("ncs_discover_tools", intent=intent)
                self.assertIn("어느 직무인지 사용자에게 물어보세요", text)
                self.assertNotIn("바로 호출", text)
                [(tool, arguments)] = next_calls(text)
                self.assertIn("## NCS 분류 목록", wire(tool, **arguments))
        [(tool, arguments)] = next_calls(
            wire("ncs_discover_tools", intent="교육 추천해줘", classification_filter={"major_code": "09"})
        )
        self.assertEqual(arguments["classification_filter"], {"major_code": "09"})
        self.assertIn("물품구매00", wire(tool, **arguments))

    def test_a_direct_call_that_names_no_job_says_what_to_ask(self) -> None:
        # These answered with whatever unit shared the word 신입사원 or 직업기초능력.
        for tool, arguments in (
            ("recommend_training_for_task", {"query": "신입사원 교육 추천해줘"}),
            ("ncs_analysis", {"mode": "qualification", "query": "자격증 알려줘"}),
            ("ncs_analysis", {"mode": "job_base", "query": "직업기초능력"}),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                text = wire(tool, **arguments)
                self.assertIn("어느 직무인지 사용자에게 물어보세요", text)
                self.assertNotIn("| --- |", text)

    def test_a_question_about_the_data_itself_is_explained(self) -> None:
        for question in ("KSA가 뭐예요?", "능력단위코드는 어디서 봐?"):
            for tool, argument in (("ncs_discover_tools", "intent"), ("ncs_search", "query")):
                with self.subTest(tool=tool, question=question):
                    text = wire(tool, **{argument: question})
                    self.assertIn("KSA(지식·기술·태도)", text)
                    self.assertNotIn("추가 입력 필요", text)
                    self.assertNotIn("물어보세요", text)
                    self.assertEqual(next_calls(text), [("ncs_search", {"query": ""})])

    def test_a_search_that_names_no_job_asks_instead_of_guessing(self) -> None:
        # 만들기 and 필요 found 약밥 만들기 and 목공예 for these.
        for question in (
            "무기계약직 직무기술서 만들기", "채용공고에 넣을 직무기술서가 필요해", "직무기술서 어떻게 만들어?", "경력직 직무기술서 어떻게 다르게 써?", "인력채용 말고 다른 능력단위 보여줘",
        ):
            with self.subTest(question=question):
                text = wire("ncs_search", query=question)
                self.assertIn("어느 직무인지 사용자에게 물어보세요", text)
                self.assertNotIn("| --- |", text)
        # A classification names the job, so its units are the answer.
        text = wire("ncs_search", query="직무기술서 어떻게 만들어?", classification_filter={"major_code": "09"})
        self.assertIn("### 능력단위 29건", text)

    def test_the_job_of_the_person_asking_does_not_decide(self) -> None:
        text = wire("recommend_training_for_task", query="인력채용 담당자인데 문서작성 교육 추천해줘")
        self.assertIn(f"문서작성 (`{LONG_UNIT}`)", text)
        self.assertIn("| 전기기능사 |", wire("ncs_analysis", mode="qualification", query="전기 자격증 뭐가 좋아?"))

    def test_a_code_the_question_sets_aside_is_not_the_unit(self) -> None:
        for query in (f"{UNIT} 말고 문서작성 교육 추천해줘", f"{UNIT} 빼고 문서작성 교육"):
            with self.subTest(query=query):
                text = wire("recommend_training_for_task", query=query)
                self.assertIn(LONG_UNIT, text)
                self.assertNotIn(UNIT, text.split("audit.")[0])
        for query in (f"{UNIT} 말고 문서작성", f"{UNIT} 빼고 문서작성", "인력채용 말고 문서작성"):
            with self.subTest(query=query):
                found = re.findall(r"\d{10}_\w+", wire("ncs_search", query=query, scope="unit").partition("| --- |")[2])
                self.assertEqual(set(found), {LONG_UNIT})
        # A code beside another job does not decide for it; beside its own name it does.
        self.assertIn(f"문서작성 (`{LONG_UNIT}`)", wire("recommend_training_for_task", query=f"{UNIT} 담당자인데 문서작성 교육"))
        self.assertIn(f"문서작성 (`{LONG_UNIT}`)", wire("recommend_training_for_task", query=f"{LONG_UNIT} 문서작성 교육"))

    def test_qualifications_that_open_with_the_word_come_first(self) -> None:
        text = wire("ncs_analysis", mode="qualification", query="전기 담당자가 따야 할 자격증")
        names = re.findall(r"^\| Q\d\d \| (\S+)", text, re.MULTILINE)
        self.assertEqual(names[:2], ["전기공사산업기사", "전기기능사"])
        self.assertEqual(names[-2:], ["굴착기운전기능사", "굴착기운전기능사"])

    def test_a_word_made_by_two_others_is_not_an_answer(self) -> None:
        # 해물품질 holds the letters 물품 but is about 해물 and 품질.
        text = wire("ncs_analysis", mode="qualification", query="물품 담당자 자격증")
        self.assertNotIn("해물품질관리사", text)
        self.assertIn("전기기능사", text)
        self.assertIn("물품구매00", text)

    def test_a_name_that_may_only_share_letters_is_marked(self) -> None:
        # 사산 stands in 전기공사산업기사 by accident; 유통 in 패션제품유통 does not, so the rows stay and the reader is told.
        text = wire("ncs_analysis", mode="qualification", query="사산")
        self.assertIn("전기공사산업기사", text)
        self.assertIn("'사산'이(가) 다른 말의 일부로 들어 있을 수 있습니다", text)
        self.assertNotIn("다른 말의 일부", wire("ncs_analysis", mode="qualification", query="전기"))

    def test_a_qualification_that_is_not_collected_leads_to_the_unit_search(self) -> None:
        text = wire("ncs_analysis", mode="qualification", query="회의 담당자에게 필요한 자격증")
        self.assertIn("NOT_FOUND", text)
        self.assertEqual(next_calls(text), [("ncs_search", {"query": "회의", "scope": "unit"})])


if __name__ == "__main__":
    unittest.main()
