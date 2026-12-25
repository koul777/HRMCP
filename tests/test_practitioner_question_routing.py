"""Where the questions of an HR practitioner are sent, and with which words."""
from __future__ import annotations

import random
import time
import unittest

from ncs_mcp import query_router, tool_registry
from ncs_mcp.query_router import route_ncs_query


def routed(question: str) -> tuple[str, str]:
    route = route_ncs_query(question, available_tool_names=set(tool_registry.NCS_EXECUTABLE_TOOL_NAMES))
    return route["tool"], str(route["params"].get("query") or route["params"].get("target_query"))


class PractitionerQuestionRoutingTests(unittest.TestCase):
    def test_a_word_of_the_guide_example_does_not_choose_the_tool(self) -> None:
        # The guide's sample sentences are about 인력채용 and 노무관리 and end in 알려줘 and 정리해줘.
        for question, words in (
            ("인력채용 KSA 정리해줘", "인력채용 KSA"),
            ("인력채용 능력단위 수행준거 보여줘", "인력채용 능력단위 수행준거"),
            ("인력채용 지식 기술 태도", "인력채용 지식 기술 태도"),
            ("0202020103_23v4 알려줘", "0202020103_23v4"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", words))
        self.assertEqual(routed("노무관리 직무랑 인사 직무 차이가 뭐야?")[0], "ncs_search")

    def test_a_unit_name_keeps_its_training_and_transition_words(self) -> None:
        for question, tool, words in (
            ("교육훈련운영 자격증 조회", "ncs_analysis", "교육훈련운영 자격증"),
            ("인력이동관리 능력단위 자격 알려줘", "ncs_analysis", "인력이동관리 능력단위 자격"),
            ("인력이동관리 훈련과정 추천", "recommend_training_for_task", "인력이동관리"),
            ("research planning NCS search", "ncs_search", "research planning"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), (tool, words))

    def test_a_job_document_starts_from_the_job_it_is_for(self) -> None:
        for question, job in (
            ("인력채용 직무기술서 만들어줘", "인력채용"),
            ("노사협의 담당자 직무기술서", "노사협의"),
            ("교육훈련운영 직무기술서", "교육훈련운영"),
            ("교육 담당자 직무기술서 만들어줘", "교육"),
            ("채용 담당자가 볼 직무기술서 만들어줘", "채용"),
            ("채용담당자용 직무기술서 써줘", "채용"),
            ("회계 담당자 채용 면접 질문", "회계"),
            ("우리 기관 인사팀 신입 직원 직무기술서 만들려고 해", "인사팀"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", job))
        self.assertEqual(routed("직무기술서 보고 교육과정 추천해줘")[0], "recommend_training_for_task")

    def test_a_document_named_as_the_source_is_not_the_request(self) -> None:
        for question, mode, words in (
            ("인력채용 직무기술서에 연결된 자격 알려줘", "qualification", "인력채용 자격"),
            ("인력채용 직무기술서에 연결된 직업기초능력 알려줘", "job_base", "인력채용 직업기초능력"),
        ):
            with self.subTest(question=question):
                route = route_ncs_query(question)
                self.assertEqual((route["tool"], route["params"]["mode"], route["params"]["query"]), ("ncs_analysis", mode, words))
        # Here the 자격요건 is a part of the document that is asked for.
        self.assertEqual(routed("인사 담당자 직무기술서 만들어줘. 자격요건, 주요업무 포함"), ("ncs_search", "인사"))

    def test_a_move_between_jobs_is_still_a_transition(self) -> None:
        route = route_ncs_query("인사팀에서 교육팀으로 이동하는데 필요한 교육")
        self.assertEqual(route["tool"], "recommend_training_transition")
        self.assertEqual((route["params"]["current_query"], route["params"]["target_query"]), ("인사팀", "교육팀"))


    # --- 이상한 글 ---
    def test_long_gaps_and_unbroken_words_do_not_stall_routing(self) -> None:
        started = time.perf_counter()
        for text in (
            "인력채용 직무기술서" + " " * 3000 + "연결 자격", "인사" + "\t" * 3000 + "채용", "직무기술서" + "\n" * 3000 + "보고",
            "가교육" * 3000, "담당자직무" * 3000, "인사에서 " * 1000,
        ):
            route_ncs_query(text)
        # Each further 기술 used to double the time, and the direct search passes its text on as typed.
        for text in ("인사 직무에 필요한 지식" + " 기술" * 60 + " X", "인사" + " " * 20000 + "x 인사 직무 필요한 역량"):
            query_router.strip_job_need_competency_tail(text)
        self.assertLess(time.perf_counter() - started, 3)  # took half a minute

    def test_starting_at_the_line_finds_what_a_full_search_finds(self) -> None:
        random.seed(7)
        pieces = ["가", "나", " ", "\n", "에서", "부터", "로", "까지", "전환", "->", "담당자", "가 ", "이동"]
        patterns = [item for item in query_router._TRANSITION_PATTERNS if item.pattern.startswith("(?P<current>.+?)")]
        self.assertEqual(len(patterns), 3)
        found = 0
        for _ in range(4000):
            text = "".join(random.choices(pieces, k=random.randrange(1, 12)))
            for pattern in patterns:
                expected, match = pattern.search(text), query_router._search_from_line_start(pattern, text)
                self.assertEqual(expected and expected.span(), match and match.span(), text)
                found += bool(match)
        self.assertGreater(found, 500)


    # --- 처음 묻는 말 ---
    def test_a_request_that_names_no_job_asks_for_one(self) -> None:
        for question in (
            "직무기술서 만들어줘", "직무기술서 양식 있어?", "NCS 기반 직무기술서 만들고 싶어요", "면접 질문 만들어줘", "공무직 직무기술서",
            "채용공고에 NCS 직무기술서를 붙여야 하는데 어떻게 해요?", "교육 추천해줘", "신입사원 교육 추천해줘", "신입사원이 들으면 좋은 교육 알려줘",
            "직무기술서 작성 방법 알려줘", "직무기술서를 처음 쓰려고 하는데 어떻게 해요?", "자격증 알려줘", "이걸로 뭐 할 수 있어?", "도움말", "사용법 알려줘", "KSA가 뭐야", "능력단위가 뭐예요?",
        ):
            with self.subTest(question=question):
                route = route_ncs_query(question)
                self.assertEqual(route["missing_params"], ["query"])
                self.assertFalse(route["params"].get("query"))

    def test_a_job_is_not_taken_for_a_request_word(self) -> None:
        for question, expected in (
            ("교육 업무 알려줘", "교육 업무"), ("채용 직무기술서 만들어줘", "채용"), ("교육 담당자 직무기술서", "교육"),
            ("NCS 분류체계 보여줘", "NCS 분류체계"), ("NCS가 뭐야?", "NCS가 뭐야?"), ("표준 관리 업무 알려줘", "표준 관리 업무"),
            ("직무기술서 만들어줘, 총무 담당자용", "총무"), ("직무설명회 준비 업무", "직무설명회 준비 업무"),
            ("신입사원 면접", "신입사원 면접"), ("채용공고 작성", "채용공고 작성"), ("직원 교육 알려줘", "직원 교육"),
            ("개인별 경력 경로를 설계하는 일", "개인별 경력 경로를 설계하는 일"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", expected))

    def test_the_paper_attached_to_a_job_posting_has_several_names(self) -> None:
        for paper in ("직무설명자료", "직무 설명자료", "직무설명서", "직무기술서"):
            with self.subTest(paper=paper):
                self.assertEqual(routed(f"시설관리 {paper} 만들어줘"), ("ncs_search", "시설관리"))
        self.assertEqual(routed("비서 채용공고용 직무설명"), ("ncs_search", "비서"))

    def test_the_job_being_hired_for_is_the_subject(self) -> None:
        for question, subject in (
            ("사무직 채용 직무기술서 만들어줘", "사무직"), ("사무보조 기간제 채용 직무기술서", "사무보조"), ("간호사 채용용 직무설명자료", "간호사"),
            ("전기 기술직 직무기술서", "전기"), ("인력 채용 직무기술서", "인력 채용"), ("블라인드 채용 직무기술서", "블라인드 채용"), ("채용 직무기술서", "채용"),
            # Whoever does the recruiting has it for a job; 고졸 is no job at all.
            ("장애인 채용 담당자 직무기술서", "장애인 채용"), ("사무직 채용 업무 직무기술서", "사무직 채용"), ("고졸 채용 직무기술서", "고졸 채용"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", subject))

    def test_a_question_for_courses_need_not_say_recommend(self) -> None:
        for question, words in (
            ("급여 담당자가 들을 만한 교육 있어?", "급여 담당자가 들을 만한 교육"), ("회계 교육 뭐 있어?", "회계 교육"),
            ("급여 담당자 교육 알려줘", "급여 담당자 교육"), ("비서가 받으면 좋은 교육", "비서가 받으면 좋은"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("recommend_training_for_task", words))
        # 노사관계 교육훈련 is the name of a unit, and 교육 may be the job itself.
        for question in ("노사관계 교육훈련 찾아줘", "교육 담당자 업무 알려줘", "교육훈련운영 뭐가 있어?"):
            with self.subTest(question=question):
                self.assertEqual(routed(question)[0], "ncs_search")

    def test_the_job_may_itself_be_training(self) -> None:
        for question, words in (
            ("교육훈련 담당자 교육 추천해줘", "교육훈련 담당자 교육"), ("교육 담당자 교육 추천해줘", "교육 담당자 교육"),
            ("교육훈련운영 담당자 교육 알려줘", "교육훈련운영 담당자 교육"), ("교육훈련 담당자에게 필요한 교육", "교육훈련 담당자에게 필요한"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("recommend_training_for_task", words))
        self.assertEqual(routed("교육 운영 담당자에게 필요한 교육"), ("recommend_training_for_task", "교육 운영 담당자에게 필요한"))
        for question in ("교육훈련 담당자에게 필요한 지식", "교육 운영 담당자에게 필요한 지식", "교육 평가 쪽 능력단위", "교육 담당자 능력단위", "교육훈련 업무 지식 기술 태도", "교육 분야 능력단위", "경력개발 담당자가 하는 일", "자격증 관리 업무 알려줘"):
            with self.subTest(question=question):
                self.assertEqual(routed(question)[0], "ncs_search")
        self.assertEqual(routed("훈련 담당자 자격증"), ("ncs_analysis", "훈련 담당자 자격증"))

    def test_a_career_path_question_reaches_the_career_data(self) -> None:
        for question in ("회계 직무 경력경로 알려줘", "인사 담당자 경력개발경로", "인사 경력경로 보여줘", "회계 경력 경로"):
            with self.subTest(question=question):
                route = route_ncs_query(question)
                self.assertEqual((route["tool"], route["params"]["mode"]), ("ncs_analysis", "career_path"))

    # --- 직무 이름 속의 낱말 ---
    def test_words_inside_a_job_name_do_not_choose_another_tool(self) -> None:
        # 품질, 검토, 이동, 전이, 대상, 분석 each belong to another tool, and 1,300 official unit names have them.
        for question, words in (
            ("품질관리 업무 알려줘", "품질관리 업무"), ("계약서 검토 업무 찾아줘", "계약서 검토 업무"), ("차량 이동 관리", "차량 이동 관리"),
            ("안전이 중요한 업무", "안전이 중요한 업무"), ("평가 대상 선정", "평가 대상 선정"), ("사업 운영계획 수립", "사업 운영계획 수립"),
            ("직무분석 능력단위 찾아줘", "직무분석"), ("데이터 분석 담당자 직무기술서", "데이터 분석"), ("근거리 통신 업무", "근거리 통신 업무"),
            ("전환배치 기준 알려줘", "전환배치 기준"), ("연간 교육훈련 계획 수립", "연간 교육훈련 계획 수립"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", words))

    def test_those_words_still_choose_their_tool_when_they_are_the_request(self) -> None:
        for question, tool in (
            ("KSA 정의 검토", "get_quality_issues"), ("검토 대상 보여줘", "get_quality_issues"),
            ("채용 업무 분석해줘", "ncs_analysis"), ("인사 업무 분석 요청합니다", "ncs_analysis"), ("경력개발경로 분석", "ncs_analysis"), ("인사기획 온톨로지 근거 분석", "ncs_analysis"),
            ("총무에서 인사로 직무 전환", "recommend_training_transition"), ("인사 직무로 이동하려면", "recommend_training_transition"),
            ("과업 전이 가능한 업무", "recommend_task_transitions"), ("교육 로드맵 만들어줘", "plan_ncs_education_path"),
            ("인사에서 회계로 전환하는 직원 교육 목적 정리해줘", "plan_ncs_education_path"),
        ):
            with self.subTest(question=question):
                self.assertEqual(route_ncs_query(question)["tool"], tool)

    # --- 방법을 묻는 말 ---
    def test_a_how_to_question_is_searched_by_its_job(self) -> None:
        for question, job in (
            ("인사발령 어떻게 내?", "인사발령"), ("회의록 쓰는 법", "회의록"), ("급여 계산 하는 방법", "급여 계산"),
            ("급여 계산하는 업무 알려줘", "급여 계산"), ("채용공고 올리는 업무 알려줘", "채용공고"),
        ):
            with self.subTest(question=question):
                self.assertEqual(query_router.request_subjects(question)[-1], job)

    def test_what_a_job_needs_is_asked_about_the_job(self) -> None:
        for question, job in (
            ("총무 담당자에게 필요한 지식", "총무"), ("급여 업무 지식·기술·태도", "급여"), ("인사 직무 역량 알려줘", "인사"), ("인사 쪽 업무", "인사"),
            ("급여 업무 하려면 뭐 알아야 돼?", "급여"), ("구매 업무 잘하려면 어떤 지식이 필요해?", "구매"), ("시설관리 관련 능력단위 좀", "시설관리"),
            ("노사협의회 운영 담당자가 알아야 할 것", "노사협의회 운영"), ("또 다른 채용 능력단위 있어?", "채용"),
        ):
            with self.subTest(question=question):
                self.assertEqual(query_router.request_subjects(question)[-1], job)
        # 급여 업무를 새로 맡게 됐는데 기본부터 알려줘 was searched as 기본부터.
        for question, job in (
            ("급여 업무를 새로 맡게 됐는데 기본부터 알려줘", "급여"), ("처음 인사 업무를 하게 됐는데 기초부터 배우고 싶어요", "인사"),
            ("총무팀에 새로 왔는데 기본 업무 알려줘", "총무팀"), ("이번에 회계팀으로 발령받았는데 뭐부터 공부해야 하나요?", "회계팀"),
            ("총무 일을 맡았는데 중요한 업무부터 알려줘", "총무"), ("계약직으로 입사했는데 총무 업무 알려줘", "총무"), ("새로 맡은 채용 업무 차근차근 알려줘", "채용"),
        ):
            with self.subTest(question=question):
                self.assertEqual(query_router.request_subjects(query_router.without_requester(question))[-1], job)
        for text in ("정보 기술", "협상 기술", "성실한 업무 태도", "직무 역량", "다른 사람의 의견을 수용하려는 개방적 태도", "직무 역량 평가"):
            with self.subTest(text=text):
                self.assertEqual(query_router.request_subjects(text), [])

    def test_who_is_asking_is_not_the_job(self) -> None:
        # 신입이라서 잘 모르는데 급여 계산이 뭐야 found 모르타르 벽미장.
        for question, tool, words in (
            ("저는 인사팀 신입인데 급여 업무 알려주세요", "ncs_search", "급여 업무"),
            ("신입이라서 잘 모르는데 시설관리 직무기술서 만들어줘", "ncs_search", "시설관리"),
            ("우리 부서 업무분장표 만들 건데 총무 업무 알려줘", "ncs_search", "총무 업무"),
            ("채용 담당자인데 문서작성 교육 추천해줘", "recommend_training_for_task", "문서작성 교육"),
            # Nothing else is named, so the person's own job is the one meant.
            ("인사팀 신입인데 교육 추천해줘", "recommend_training_for_task", "인사팀 신입 교육"),
            ("총무 업무를 새로 맡게 됐는데 자격증 뭐가 있어?", "ncs_analysis", "총무 업무 자격증 뭐가 있어?"),
            ("교육훈련을 새로 맡게 됐는데 뭐부터 봐야 해?", "ncs_search", "교육훈련"),
            # Five words or more are a description, which the search reads better whole.
            ("교육 업무 담당인데 연간 계획 세우는 방법 알려줘", "ncs_search", "교육 업무 담당인데 연간 계획 세우는 방법 알려줘"),
            ("총무 업무 담당하고 있는데 필요한 교육 알려줘", "recommend_training_for_task", "총무 업무 필요한 교육"),
            ("채용 업무를 하는데 필요한 교육", "recommend_training_for_task", "채용 업무를 하는데 필요한"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), (tool, words))
        self.assertEqual(route_ncs_query("신입인데 교육 추천해줘")["missing_params"], ["query"])
        moving = route_ncs_query("인사에서 노무로 이동하려는데 부족한 역량을 알려줘")["params"]
        self.assertEqual((moving["current_query"], moving["target_query"]), ("인사", "노무"))
        self.assertEqual(query_router.without_requester("회계팀에서 근무하는데 자격증 뭐가 좋아?"), "회계팀 자격증 뭐가 좋아?")

    def test_a_description_of_the_work_is_proposed_as_it_was_typed(self) -> None:
        for question in (
            "시설 담당입니다. 건물 누수 신고를 받은 뒤 업체에 맡기고 고친 결과를 확인하는 업무는 무엇을 봐야 하나요?",
            "총무 직무기술서에 우편물을 받아 부서별로 나눠 주는 업무도 넣고 싶은데 어떻게 적나요?",
            "회의실 예약을 받고 준비물을 챙기는 업무에 필요한 역량을 알려줘",
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", question))
                self.assertNotIn("job_scope", route_ncs_query(question)["params"])

    def test_from_and_to_inside_a_sentence_are_not_a_move(self) -> None:
        for question in (
            "접수부터 발송까지 문서 업무 알려줘",
            "창고에서 사무실로 물품을 옮기고 수량을 맞추는 업무는 어디에 있나요?",
            "총무팀에서 회계팀으로 옮겨 왔습니다. 전표를 정리하고 장부와 맞추는 순서가 궁금해요.",
            "거래처에서 견적서를 받고 서로 비교해 고르는 업무 알려줘",
            "총무팀에서 주로 하는 업무 알려줘", "인사팀에서 새로 맡은 업무 알려줘", "기관에서 자체적으로 이동하는 물품 관리 업무",
            "호봉제에서 연봉제로 전환하는 업무", "종이 문서를 전자 문서로 전환하는 업무 알려줘", "본사에서 지사로 전보 발령 내는 업무",
            "직원이 다른 부서로 이동할 때 인사발령 내는 업무",
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question)[0], "ncs_search")
        # 전환 used to be cut off as a word of the request.
        for question in ("기간제 근로자 정규직 전환", "호봉제에서 연봉제로 전환하는 업무"):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("ncs_search", question))
        for question, current, target in (
            ("총무에서 회계로 직무를 바꾸려면 뭐가 부족해?", "총무", "회계"),
            ("신입부터 팀장까지 교육 체계 만들어줘", "신입", "팀장"),
            # 교육 is a request word elsewhere; here the person moves there.
            ("채용에서 교육으로 직무 이동", "채용", "교육"),
            ("인사팀에서 일하다가 총무팀으로 옮기려고 하는데 필요한 교육", "인사팀", "총무팀"),
            ("총무에서 인사로 내년에 이동하려는데 필요한 교육을 추천해주세요", "총무", "인사"),
            ("회계에서 구매로 다음 달부터 자리를 옮기는데 뭘 배워야 해?", "회계", "구매"),
            ("총무에서 인사로 옮겨 왔습니다. 직무 전환에 필요한 교육을 추천해 주세요", "총무", "인사"),
        ):
            with self.subTest(question=question):
                params = route_ncs_query(question)["params"]
                self.assertEqual((params.get("current_query"), params.get("target_query")), (current, target))

    def test_units_asked_for_are_not_courses(self) -> None:
        for question, tool in (
            ("총무 담당자에게 필요한 역량 추천해줘", "ncs_search"),
            ("급여 직무 능력단위 추천해줘", "ncs_search"),
            ("총무 담당자가 들을 교육과정 추천해줘", "recommend_training_for_task"),
            ("총무 담당자 역량을 높일 교육 추천해줘", "recommend_training_for_task"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question)[0], tool)

    def test_a_clause_that_describes_the_work_is_not_an_introduction(self) -> None:
        # Whatever the question at the end looked like, the described work was dropped with who is asking.
        endings = ("무엇을 참고해야 할까요?", "어떤 식으로 하면 되나요?", "감이 안 잡혀요.", "이걸 뭐라고 부르나요?", "딱 맞는 걸 못 찾겠어요.", "어떻게 풀어 써야 할까요?")
        for work in (
            "행사장 좌석을 나누고 안내판 문구를 확정해야 하는데 ", "사무실 집기 수량을 세고 고장 난 물건을 따로 모아 버리려는데 ",
            "직원 명함을 모아 한꺼번에 주문하는 업무인데 ", "회의실 예약과 열쇠 대여를 담당하고 있는데 ",
        ):
            for ending in endings:
                with self.subTest(work=work, ending=ending):
                    for text in (work + ending, "총무 담당입니다. " + work + ending):
                        self.assertTrue(query_router.without_requester(text).startswith(work[:12]))
        for asked in ("연말정산 절차 알려줘", "차량 관리 업무 알려줘", "출장비 정산이 뭐야?", "비품 구매 직무기술서 만들어줘"):
            for who in (
                "저는 총무팀 신입인데 ", "작년에 회계팀으로 옮긴 직원인데 ", "공공기관 인사팀 직원입니다. ", "입사한 지 한 달 된 신입이라서 잘 모르는데 ",
                "얼마 전에 시설팀으로 배치됐는데 ", "중소기업에서 총무를 맡고 있는데 ",
            ):
                with self.subTest(who=who, asked=asked):
                    self.assertEqual(query_router.without_requester(who + asked), asked)
        self.assertEqual(query_router.without_requester("부서별 업무분장표를 새로 만들어 돌리려는데 총무 업무 알려줘"), "총무 업무 알려줘")

    def test_a_word_that_only_describes_the_job_is_not_its_name(self) -> None:
        # 연결할 역량 was read as the job 연결할, and everything said about the work was dropped.
        work = "회의실 예약과 열쇠 대여를 맡고 있는데 "
        for ending in ("연결할 역량을 골라 주세요.", "가까운 업무 알려줘", "참고할 능력단위 찾아줘", "새로운 교육 추천해 주세요.", "가장 맞는 직무가 궁금해요.", "연결시킬 역량을 골라 주세요.", "맡길 업무 알려줘", "평가에 쓰일 역량을 골라 주세요."):
            with self.subTest(ending=ending):
                self.assertTrue(query_router.without_requester(work + ending).startswith(work[:12]))
        said = "저는 총무팀에서 문서와 비품을 담당하고 있는데 "
        for asked in ("채용 담당자 교육 알려주세요", "채용 직무기술서 만들어줘", "채용 업무 면접 질문 뽑아줘", "연말정산 좀 찾아줘"):
            with self.subTest(asked=asked):
                self.assertEqual(query_router.without_requester(said + asked), asked)
        # So much said about the work is no introduction, even when a job is named after it.
        long_one = "부서마다 다른 장비 사용료를 모아 표로 만들고 월말에 회계팀으로 넘기려는데 총무 업무 알려줘"
        self.assertEqual(query_router.without_requester(long_one), long_one)
        for job in ("예산 관리", "건강검진", "해운", "드릴"):  # nouns that end like a verb, or in a word any job has
            with self.subTest(job=job):
                self.assertEqual(query_router.without_requester(f"업무분장표를 만들 건데 {job} 업무 알려줘"), f"{job} 업무 알려줘")
        for said in ("채용 담당이에요. ", "채용 담당예요. ", "채용 담당자에요. ", "저는 채용 실무자입니다. "):
            with self.subTest(said=said):
                self.assertEqual(query_router.requester_job(said + "지난번에 빠진 항목을 다시 확인해서 표로 정리하려고 합니다."), "채용")

    def test_two_things_asked_at_once_leave_the_job_alone(self) -> None:
        # 노무관리 능력단위와 was looked up as a job and answered with 시공관리.
        for question, job in (
            ("노무관리 능력단위와 훈련과정 알려줘", "노무관리"), ("노무관리 능력단위 및 훈련과정 추천해줘", "노무관리"),
            ("회계 업무에 필요한 역량과 교육과정 추천해줘", "회계"),
        ):
            with self.subTest(question=question):
                self.assertEqual(routed(question), ("recommend_training_for_task", job))
        for question, job in (("급여 업무 능력단위랑 수행준거 알려줘", "급여"), ("구매 업무 내용하고 수행준거", "구매"), ("시설관리 업무 및 능력단위", "시설관리")):
            with self.subTest(question=question):
                self.assertEqual(query_router.request_subjects(question)[-1], job)

    def test_the_job_named_in_an_introduction_is_known(self) -> None:
        for question, job in (
            ("급여 담당입니다. 사람마다 다른 금액을 맞게 계산했는지 다시 보는 일은 어디에 있나요?", "급여"),
            ("교육 담당으로 옮겨 왔는데 강사와 날짜를 맞추는 방법이 궁금합니다.", "교육"),
            ("신입인데 물품 수량을 맞추는 방법 알려줘", ""),
            ("물품 수량을 맞추는 방법 알려줘", ""),
        ):
            with self.subTest(question=question):
                self.assertEqual(query_router.requester_job(question), job)

    def test_only_a_request_without_a_job_is_sent_back(self) -> None:
        for question in (
            "KSA가 뭐예요?", "NCS 코드 보는 법", "능력단위랑 수행준거 차이가 뭐야?", "직무기술서 어떻게 만들어?",
            "무기계약직 직무기술서 만들기", "기간제 근로자 직무기술서", "인턴 채용 직무기술서 예시", "신입인데 직무기술서 어떻게 만들어?",
        ):
            with self.subTest(question=question):
                self.assertTrue(query_router.asks_without_a_job(question))
        for question in (
            "직무기술서 작성", "시설관리 직무기술서 어떻게 만들어?", "환경미화 공무직 직무기술서", "NCS 분류체계 보여줘", "수준 측정", "신입사원 면접", "",
        ):
            with self.subTest(question=question):
                self.assertFalse(query_router.asks_without_a_job(question))


if __name__ == "__main__":
    unittest.main()
