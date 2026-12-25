from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from ncs_mcp.contracts import PLAN_NCS_EDUCATION_PATH_TOOL, QUERY_ROUTE_SCHEMA
from ncs_mcp.hrd_guide_reference import (
    hrd_guide_reference_metadata,
    match_hrd_guide_prompt_template,
)


@dataclass(frozen=True)
class RoutePattern:
    scenario: str
    tool: str
    reason: str
    signals: tuple[str, ...]
    required_params: tuple[str, ...]
    priority: int
    default_params: dict[str, Any] | None = None
    pipeline: tuple[str, ...] = ()


EDUCATION_SYSTEM = "education_system_design"
TRAINING_TRANSITION = "training_transition"
TASK_TRAINING = "task_training"
TASK_TRANSITION = "task_transition"
EVIDENCE_ANALYSIS = "evidence_analysis"
STRUCTURE_SEARCH = "structure_search"
OPERATOR_REVIEW = "operator_review"

ROUTE_CONTRACT_SCHEMA = QUERY_ROUTE_SCHEMA
ROUTE_FINGERPRINT_VERSION = "route-fingerprint-v1"
CONTEXT_ROUTE_FINGERPRINT_VERSION = "route-fingerprint-v2"
NCS_SEARCH_CONTEXT_SCHEMA = "ncs_search_context_v1"
NCS_SEARCH_CONTEXT_RESOLVER_VERSION = "ncs-classification-context-resolver-v2"
NCS_SEARCH_CONTEXT_TEXT_MAX_LENGTH = 500
NCS_SEARCH_JOB_SCOPE_MAX_LENGTH = 100
EXPLICIT_JOB_SCOPE_EXTRACTION_SCHEMA = "ncs_explicit_job_scope_v1"
ROUTE_META_SAVE_FORCED_TOOLS = {
    "recommend_training_for_task",
    "recommend_training_transition",
    PLAN_NCS_EDUCATION_PATH_TOOL,
}
ROUTE_META_COMPACT_DEFAULT_TOOLS = {
    "recommend_training_for_task",
    "recommend_training_transition",
}


ROUTE_PATTERNS: tuple[RoutePattern, ...] = (
    RoutePattern(
        scenario=EDUCATION_SYSTEM,
        tool=PLAN_NCS_EDUCATION_PATH_TOOL,
        reason="education/training-system design intent should return a plan and fit matrix",
        signals=(
            "education system",
            "training system",
            "curriculum",
            "roadmap",
            "annual operation plan",
            "operation plan",
            "course inventory",
            "training inventory",
            "investigated courses",
            "interview questionnaire",
            "internal/external",
            "ai-hr",
            "\uad50\uc721\uccb4\uacc4",
            "\uad50\uc721\ud6c8\ub828\uccb4\uacc4",
            "\ud6c8\ub828\uccb4\uacc4",
            "\uccb4\uacc4\ub3c4",
            "\uc5f0\uac04 \uc6b4\uc601\uacc4\ud68d",
            "\uc6b4\uc601\uacc4\ud68d",
            "\uc6b4\uc601\uacc4\ud68d \ucd08\uc548",
            "\uc870\uc0ac\uacb0\uacfc",
            "\uc870\uc0ac\ub41c \uad50\uc721\uacfc\uc815",
            "\ub0b4\ubd80 \uad50\uc721",
            "\uad50\uc721\uba85",
            "\ub300\uc0c1",
            "\ubaa9\uc801",
            "\uc6b4\uc601\ubc29\uc2dd",
            "\uc9c8\ubb38\uc9c0",
            "\ub0b4\ubd80/\uc678\ubd80",
            "\uad50\uc721\uc720\ud615",
            "\uae30\ucd08\u00b7\uc2e4\ubb34\u00b7\uad00\ub9ac\uc790",
            "\ub85c\ub4dc\ub9f5",
            "\uc2dc\uc81c\ud488",
        ),
        required_params=("current_query", "target_query"),
        priority=100,
        default_params={
            "plan_objective": "NCS-based AI-HR education/training-system prototype",
            "scenario": EDUCATION_SYSTEM,
            "save": False,
            "limit": 5,
        },
        pipeline=("recommend_training_transition", "get_concept_evidence", "ncs_analysis"),
    ),
    RoutePattern(
        scenario=TRAINING_TRANSITION,
        tool="recommend_training_transition",
        reason="career/task transition intent should compare current and target NCS evidence",
        signals=(
            "transition",
            "career move",
            "gap training",
            "reskilling",
            "upskilling",
            "\uc804\ud658",
            "\uc774\ub3d9",
            "\uac2d",
            "\ubd80\uc871\uc5ed\ub7c9",
            "\ub9ac\uc2a4\ud0ac",
            "\uc5c5\uc2a4\ud0ac",
        ),
        required_params=("current_query", "target_query"),
        priority=80,
        default_params={"compact": True, "save": False, "limit": 5},
        pipeline=("recommend_task_transitions", "recommend_training_for_task"),
    ),
    RoutePattern(
        scenario=TASK_TRAINING,
        tool="recommend_training_for_task",
        reason="single task or unit training intent should rank courses against KSA evidence",
        signals=(
            "task training",
            "for this task",
            "course recommendation",
            "training course",
            "course ksa",
            "course alignment",
            "ksa",
            "\uacfc\uc5c5",
            "\uc218\ud589\uc900\uac70",
            "\ub2a5\ub825\ub2e8\uc704",
            "\ud6c8\ub828\uacfc\uc815",
            "\uad50\uc721\uacfc\uc815",
            "\uc9c0\uc2dd",
            "\uae30\uc220",
            "\ud0dc\ub3c4",
            "\uc815\ub82c",
            "\ub9e4\ud551 \uae30\uc900",
            "\uc694\uad6c \uc218\uc900",
            "\ucd94\ucc9c",
        ),
        required_params=("query",),
        priority=60,
        default_params={"compact": True, "save": False, "limit": 5},
        pipeline=("get_concept_evidence", "ncs_training"),
    ),
    RoutePattern(
        scenario=TASK_TRANSITION,
        tool="recommend_task_transitions",
        reason="task similarity/transferability intent should use task-KSA similarity links",
        signals=(
            "similar task",
            "similar tasks",
            "transferability",
            "task transition",
            "\uc720\uc0ac\uacfc\uc5c5",
            "\uc720\uc0ac \uacfc\uc5c5",
            "\uc720\uc0ac\ud55c \uacfc\uc5c5",
            "\uc804\uc774",
            "\uc804\uc774\uac00\ub2a5",
            "\uacfc\uc5c5\uc804\ud658",
            "\uacfc\uc5c5 \uc804\ud658",
        ),
        required_params=("query",),
        priority=70,
        default_params={"limit": 10, "evidence_limit": 12},
        pipeline=("recommend_training_for_task",),
    ),
    RoutePattern(
        scenario=EVIDENCE_ANALYSIS,
        tool="ncs_analysis",
        reason="evidence inquiry should inspect NCS ontology, career, qualification, or job-base data",
        signals=(
            "evidence",
            "ontology",
            "qualification",
            "career path",
            "job base",
            "concept",
            "mapping evidence",
            "mapping basis",
            "classification evidence",
            "\uadfc\uac70",
            "\uc628\ud1a8\ub85c\uc9c0",
            "\uc790\uaca9",
            "\uacbd\ub825\uac1c\ubc1c",
            "\uc9c1\uc5c5\uae30\ucd08",
            "\uac1c\ub150",
            "\ub9e4\ud551\uadfc\uac70",
            "\ub9e4\ud551 \uadfc\uac70",
            "\ubd84\ub958 \uadfc\uac70",
            "\ubd84\uc11d",
        ),
        required_params=("mode",),
        priority=50,
        default_params={"mode": "ontology", "limit": 20},
    ),
    RoutePattern(
        scenario=OPERATOR_REVIEW,
        tool="get_quality_issues",
        reason="review/readiness intent belongs to the operator quality surface",
        signals=(
            "review",
            "readiness",
            "quality issue",
            "human review",
            "\uac80\ud1a0",
            "\uc900\ube44\ub3c4",
            "\ud488\uc9c8",
            "\uc0ac\ub78c\uac80\ud1a0",
        ),
        required_params=(),
        priority=40,
        default_params={"limit": 20},
    ),
    RoutePattern(
        scenario=STRUCTURE_SEARCH,
        tool="ncs_search",
        reason="general NCS lookup intent should search structure records first",
        signals=(
            "ncs",
            "search",
            "classification",
            "job classification",
            "job code",
            "job information",
            "job function",
            "duty",
            "unit",
            "element",
            "\ubd84\ub958",
            "\uac80\uc0c9",
            "\uc870\ud68c",
            "\ub2a5\ub825\ub2e8\uc704",
            "\ub2a5\ub825\ub2e8\uc704\uc694\uc18c",
            "\uc9c1\ubb34\ubd84\ub958",
            "\uc9c1\ubb34\ucf54\ub4dc",
            "\uc9c1\ubb34\uc815\ubcf4",
            "\uc9c1\ubb34\uae30\ub2a5",
            "\uc8fc\uc694\uc5c5\ubb34",
        ),
        required_params=("query",),
        priority=10,
        default_params={"scope": "all", "limit": 20},
    ),
)


SENSITIVE_CLAIM_SIGNALS = (
    "\uacf5\uc2dd \uc2b9\uc778",
    "\uc815\ubd80 \uc2b9\uc778",
    "\uc790\uaca9 \uc778\uc815",
    "\ubc95\uc801 \uc801\uaca9\uc131",
    "\uc778\uc99d",
    "official approval",
    "legal eligibility",
)

LEGACY_SCOPE_SIGNALS = (
    "sqf",
    "\ud559\uc2b5\ubaa8\ub4c8",
    "learning module",
)

LEGACY_SCOPE_OPT_OUT_SIGNALS = (
    "sqf는 쓰지",
    "sqf 쓰지",
    "sqf는 제외",
    "sqf 제외",
    "sqf 없이",
    "sqf 말고",
    "학습모듈은 쓰지",
    "학습모듈 쓰지",
    "학습모듈은 제외",
    "학습모듈 제외",
    "학습모듈 없이",
    "학습모듈 말고",
    "without sqf",
    "exclude sqf",
    "do not use sqf",
    "don't use sqf",
    "without learning module",
    "exclude learning module",
    "do not use learning module",
    "don't use learning module",
)

LEGACY_SCOPE_REQUEST_SIGNALS = (
    "sqf based",
    "sqf-based",
    "based on sqf",
    "use sqf",
    "using sqf",
    "include sqf",
    "with sqf",
    "sqf evidence",
    "sqf reference",
    "sqf path",
    "activate sqf",
    "reactivate sqf",
    "learning module based",
    "learning-module based",
    "based on learning module",
    "use learning module",
    "using learning module",
    "include learning module",
    "with learning module",
    "learning module evidence",
    "learning module reference",
    "learning module path",
    "activate learning module",
    "reactivate learning module",
    "sqf 기반",
    "sqf 사용",
    "sqf 활용",
    "sqf 포함",
    "sqf 참조",
    "sqf 근거",
    "학습모듈 기반",
    "학습모듈 사용",
    "학습모듈 활용",
    "학습모듈 포함",
    "학습모듈 참조",
    "학습모듈 근거",
)

DIRECT_STRUCTURE_SEARCH_SIGNALS = (
    "search",
    "lookup",
    "find",
    "ncs classification",
    "job classification",
    "job code",
    "\uac80\uc0c9",
    "\uc870\ud68c",
    "\uc9c1\ubb34\ubd84\ub958",
    "\uc9c1\ubb34\ucf54\ub4dc",
    "ncs \ub300\ubd84\ub958",
    "ncs \uc911\ubd84\ub958",
    "ncs \uc18c\ubd84\ub958",
    "\ubd84\ub958 \uae30\uc900",
    "찾기",
    "찾아",
    "목록",
    "알려줘",
)

STRUCTURE_ENTITY_SIGNALS = (
    "ncs",
    "classification",
    "job code",
    "job function",
    "unit",
    "element",
    "task",
    "criterion",
    "ksa",
    "분류",
    "직무",
    "직무코드",
    "직무기능",
    "주요업무",
    "능력단위",
    "능력단위요소",
    "과업",
    "수행준거",
    "지식",
    "기술",
    "태도",
)

EXPLICIT_TRAINING_INTENT_SIGNALS = (
    "training",
    "education",
    "course",
    "recommend",
    "curriculum",
    "교육",
    "훈련",
    "과정",
    "추천",
    "커리큘럼",
    "교육체계",
    "훈련체계",
)

TASK_TRAINING_CONTEXT_ONLY_SIGNALS = {
    "ksa",
    "과업",
    "수행준거",
    "능력단위",
    "지식",
    "기술",
    "태도",
    "요구 수준",
}

SEARCH_CLASSIFICATION_FILTER_FIELDS = (
    "major_code",
    "middle_code",
    "small_code",
    "sub_code",
    "major_name",
    "middle_name",
    "small_name",
    "sub_name",
)

DIRECT_TASK_TRANSITION_SIGNALS = (
    "similar task",
    "similar tasks",
    "transferability",
    "task transition",
    "\uc720\uc0ac\uacfc\uc5c5",
    "\uc720\uc0ac \uacfc\uc5c5",
    "\uc720\uc0ac\ud55c \uacfc\uc5c5",
    "\uc804\uc774\uac00\ub2a5",
    "\uacfc\uc5c5\uc804\ud658",
    "\uacfc\uc5c5 \uc804\ud658",
)

OPERATOR_REVIEW_INTENT_SIGNALS = (
    "review",
    "operator review",
    "review queue",
    "review target",
    "readiness",
    "quality issue",
    "quality",
    "human review",
    "검토 대상",
    "리뷰",
    "리뷰 대상",
    "운영자 검토",
    "검토",
    "준비도",
    "품질 이슈",
    "품질",
    "사람검토",
    "사람 검토",
)

OPERATOR_REVIEW_TARGET_SIGNALS = (
    "ksa",
    "definition",
    "ksa definition",
    "definition review",
    "concept definition",
    "training goal",
    "goal link",
    "training goal link",
    "task ksa",
    "task relation",
    "ontology concept",
    "concept link",
    "ksa link",
    "link quality",
    "quality gate",
    "release readiness",
    "review target",
    "human review target",
    "human review 대상",
    "operator",
    "operator surface",
    "review queue",
    "seedpack",
    "정의",
    "ksa 정의",
    "개념 정의",
    "검토 대상",
    "리뷰 대상",
    "운영자",
    "훈련목표",
    "목표 링크",
    "과업 ksa",
    "과업 관계",
    "온톨로지 개념",
    "개념 링크",
    "ksa 링크",
    "링크",
    "품질 게이트",
    "릴리스 준비도",
    "출시 준비도",
)

OPERATOR_REVIEW_SURFACE_SIGNALS = (
    "operator",
    "operator surface",
    "operator review",
    "review queue",
    "review target",
    "quality issue",
    "quality gate",
    "release readiness",
    "readiness",
    "검토 대상",
    "리뷰 대상",
    "운영자",
    "운영자 검토",
    "품질 이슈",
    "품질 게이트",
    "릴리스 준비도",
    "출시 준비도",
    "준비도",
)

EXPLICIT_EDUCATION_SYSTEM_DESIGN_SIGNALS = (
    "education system",
    "training system",
    "curriculum",
    "교육체계",
    "교육훈련체계",
    "훈련체계",
)
EXPLICIT_EDUCATION_SYSTEM_DESIGN_ACTIONS = (
    "design",
    "build",
    "create",
    "plan",
    "설계",
    "수립",
    "만들",
    "작성",
)


def route_ncs_query(
    query: str,
    *,
    available_tool_names: set[str] | None = None,
    classification_filter: dict[str, Any] | None = None,
    context_text: str | None = None,
    job_scope: str | None = None,
) -> dict[str, Any]:
    asked = _single_spaced(query)
    query = without_requester(asked)
    normalized = normalize_query(query)
    internal_role_request = _is_internal_role_request(normalized)
    explicit_job_request = _extract_explicit_job_scope_request(query)
    scored: list[tuple[int, int, RoutePattern]] = []
    for pattern in ROUTE_PATTERNS:
        score = _score_pattern(pattern, normalized)
        if available_tool_names is None or pattern.tool in available_tool_names or score > 0:
            scored.append((score, pattern.priority, pattern))
    if not scored:
        scored.append((0, 0, _pattern_by_scenario(STRUCTURE_SEARCH)))
    scored = sorted(
        scored,
        key=lambda item: (item[0], item[1]),
        reverse=True,
    )
    score, _, pattern = scored[0]
    if internal_role_request:
        pattern = _pattern_by_scenario(EVIDENCE_ANALYSIS)
        score = max(score, 1)
    elif explicit_job_request and not _has_explicit_training_intent(normalized):
        # A bounded ``X job/work + required competency`` request needs source
        # hierarchy evidence before downstream prose generation.  This also
        # prevents unrelated transition-like particles in a long prompt from
        # moving the request onto a planner route.
        pattern = _pattern_by_scenario(STRUCTURE_SEARCH)
        score = max(score, pattern.priority + 60)
    elif len(normalized) <= _LOOKUP_REQUEST_MAX_CHARS and not _has_operator_review_intent(normalized) and (
        _asks_for_job_document(query)
        or (
            # 교육훈련운영, 인사이동 and similar names carry training or transition
            # words; asking to find the unit is still a lookup.
            _UNIT_LOOKUP_RE.search(str(query or ""))
            and not re.search(r"추천|과정|커리큘럼|recommend|course", normalized)
        )
    ):
        # A job description or interview question set is written from units,
        # criteria, and KSA, so the first step is finding the job's NCS units.
        pattern = _pattern_by_scenario(STRUCTURE_SEARCH)
        score = max(score, pattern.priority + 60)
    elif (
        pattern.scenario in {TASK_TRAINING, EDUCATION_SYSTEM} and len(normalized) <= _LOOKUP_REQUEST_MAX_CHARS
        and _UNITS_WANTED_RE.search(normalized) and not _COURSES_WANTED_RE.search(normalized)
    ):
        pattern = _pattern_by_scenario(STRUCTURE_SEARCH)
        score = max(score, pattern.priority + 60)
    elif (
        (score <= 0 or pattern.scenario == STRUCTURE_SEARCH)
        and len(normalized) <= _LOOKUP_REQUEST_MAX_CHARS
        and not _CAREER_PATH_QUESTION_RE.search(normalized)
        and (available_tool_names is None or _pattern_by_scenario(TASK_TRAINING).tool in available_tool_names)
        and _COURSE_QUESTION_RE.search(_JOB_NAME_WITH_ROUTE_WORD_RE.sub("해당직무", normalized))
    ):
        pattern = _pattern_by_scenario(TASK_TRAINING)
        score = pattern.priority
    elif (
        (score <= 0 or pattern.scenario == STRUCTURE_SEARCH)
        and len(normalized) <= _LOOKUP_REQUEST_MAX_CHARS
        and _CAREER_PATH_QUESTION_RE.search(normalized)
    ):
        pattern = _pattern_by_scenario(EVIDENCE_ANALYSIS)
        score = pattern.priority
    if score <= 0:
        pattern = _pattern_by_scenario(STRUCTURE_SEARCH)
        score = 1

    params = _params_for_pattern(pattern, query)
    if (
        pattern.scenario == STRUCTURE_SEARCH and len(asked) <= _LOOKUP_REQUEST_MAX_CHARS
        and len(str(params.get("query") or "").split()) > _DESCRIPTION_MIN_WORDS
    ):
        # 채용 담당입니다. 면접 점수표와 ...: the search finds more with who is asking than without.
        params["query"] = asked
    required_params = list(pattern.required_params)
    if (
        pattern.scenario in {STRUCTURE_SEARCH, TASK_TRAINING, EVIDENCE_ANALYSIS}
        and params.get("mode") != "internal_role"
        and names_no_job(query, pattern.scenario)
    ):
        params["query"] = ""
        required_params = list(dict.fromkeys([*required_params, "query"]))
    explicit_job_request = explicit_job_request if pattern.tool == "ncs_search" else None
    if explicit_job_request:
        params["query"] = explicit_job_request["lexical_query"]
    normalized_classification_filter = _normalize_route_classification_filter(
        classification_filter
    )
    normalized_context_text, normalized_job_scope = normalize_search_context_inputs(
        context_text=context_text,
        job_scope=job_scope,
    )
    inferred_job_scope = (
        explicit_job_request.get("job_scope")
        if explicit_job_request and not normalized_job_scope
        else None
    )
    effective_job_scope = normalized_job_scope or inferred_job_scope
    job_scope_source = (
        "caller_supplied_context"
        if normalized_job_scope
        else "explicit_query_job_scope"
        if inferred_job_scope
        else None
    )
    context_requested = bool(
        pattern.tool == "ncs_search"
        and (normalized_context_text or effective_job_scope)
    )
    if pattern.tool == "ncs_search" and normalized_classification_filter:
        params["classification_filter"] = normalized_classification_filter
    if pattern.tool == "ncs_search" and effective_job_scope:
        # job_scope is either a short caller field or a bounded explicit-query
        # extraction. Free-form context_text is represented only by its digest.
        params["job_scope"] = effective_job_scope
    if (
        pattern.scenario == EVIDENCE_ANALYSIS
        and params.get("mode") == "internal_role"
        and "internal_role_id" not in required_params
    ):
        required_params.append("internal_role_id")
    missing = [name for name in required_params if _is_missing(params.get(name))]
    unavailable = bool(available_tool_names is not None and pattern.tool not in available_tool_names)
    matched_signals = _matched_signals(pattern, normalized)
    risk_flags = risk_flags_for_query(query)
    pipeline_tools = list(pattern.pipeline)
    if (
        pattern.scenario == EVIDENCE_ANALYSIS
        and params.get("mode") == "internal_role"
        and params.get("include_training") is True
        and "recommend_training_for_task" not in pipeline_tools
    ):
        pipeline_tools.append("recommend_training_for_task")
    pipeline = [{"tool": tool_name} for tool_name in pipeline_tools]
    allowed_tools = [pattern.tool, *[tool_name for tool_name in pipeline_tools if tool_name != pattern.tool]]
    guard_flags = _guard_flags_for_route(
        missing_params=missing,
        unavailable=unavailable,
        risk_flags=risk_flags,
        pattern=pattern,
    )
    legacy_scope_mentioned = any(flag["code"] == "legacy_sqf_or_learning_module_scope" for flag in risk_flags)
    legacy_scope_requested = legacy_scope_mentioned and _legacy_scope_requested(normalized)
    classification_context = _classification_context_contract(
        pattern,
        normalized_classification_filter,
        context_text=normalized_context_text,
        job_scope=effective_job_scope,
        source=job_scope_source,
        extraction=explicit_job_request if inferred_job_scope else None,
    )
    fingerprint_version = (
        CONTEXT_ROUTE_FINGERPRINT_VERSION
        if context_requested
        else ROUTE_FINGERPRINT_VERSION
    )
    route_contract = {
        "schema": ROUTE_CONTRACT_SCHEMA,
        "fingerprint_version": fingerprint_version,
        "route_first": True,
        "primary_tool": pattern.tool,
        "allowed_tools": allowed_tools,
        "required_params": required_params,
        "provided_params": sorted(
            key for key, value in params.items()
            if key in required_params and not _is_missing(value)
        ),
        "missing_params": missing,
        "execution_policy": {
            "meta_executable": pattern.scenario != OPERATOR_REVIEW,
            "save_forced_false": pattern.tool in ROUTE_META_SAVE_FORCED_TOOLS,
            "compact_default_true": pattern.tool in ROUTE_META_COMPACT_DEFAULT_TOOLS,
            "operator_review_requires_operator_surface": pattern.scenario == OPERATOR_REVIEW,
            "legacy_sqf_or_learning_module_inactive": True,
            "legacy_sqf_or_learning_module_mentioned": legacy_scope_mentioned,
            "legacy_sqf_or_learning_module_requested": legacy_scope_requested,
        },
        "classification_context": classification_context,
    }
    guide_prompt_template = match_hrd_guide_prompt_template(
        query,
        tool=pattern.tool,
        scenario=pattern.scenario,
    )
    guide_reference = hrd_guide_reference_metadata()
    if guide_prompt_template:
        route_contract["guide_reference"] = guide_reference
        route_contract["guide_prompt_template"] = {
            "id": guide_prompt_template.get("id"),
            "guide_stage": guide_prompt_template.get("guide_stage") or [],
            "expected_tool": guide_prompt_template.get("expected_tool"),
            "required_response_fields": guide_prompt_template.get("required_response_fields") or [],
        }
    route_fingerprint = route_fingerprint_for_payload(
        {
            "schema": ROUTE_CONTRACT_SCHEMA,
            "version": fingerprint_version,
            "query": normalized,
            "scenario": pattern.scenario,
            "tool": pattern.tool,
            "params": params,
            "required_params": required_params,
            "missing_params": missing,
            "available": not unavailable,
            "matched_signals": matched_signals,
            "pipeline": [step["tool"] for step in pipeline],
            "risk_flags": [flag["code"] for flag in risk_flags],
            "guide_reference": {
                "schema": guide_reference.get("schema"),
                "source_hash_sha256": guide_reference.get("source_hash_sha256"),
            },
            "guide_prompt_template": {
                "id": guide_prompt_template.get("id"),
                "required_response_fields": guide_prompt_template.get("required_response_fields") or [],
            }
            if guide_prompt_template
            else None,
            "classification_context": classification_context,
        }
    )
    route_contract["route_fingerprint"] = route_fingerprint
    # The fingerprinted contract keeps every pipeline tool, because discovery and
    # meta execution route with different tool sets. The chain shown to clients
    # drops follow-up tools this surface cannot call, so a model is not sent to
    # a disabled tool.
    unavailable_chain_tools = (
        []
        if available_tool_names is None
        else [tool_name for tool_name in allowed_tools[1:] if tool_name not in available_tool_names]
    )
    expected_tool_chain = [tool_name for tool_name in allowed_tools if tool_name not in unavailable_chain_tools]

    return {
        "schema": ROUTE_CONTRACT_SCHEMA,
        "query": query,
        "scenario": pattern.scenario,
        "tool": pattern.tool,
        "params": params,
        "required_params": required_params,
        "missing_params": missing,
        "available": not unavailable,
        "reason": pattern.reason,
        "score": score,
        "confidence": _route_confidence(score),
        "matched_signals": matched_signals,
        "pipeline": pipeline,
        "expected_tool_chain": expected_tool_chain,
        "unavailable_chain_tools": unavailable_chain_tools,
        "risk_flags": risk_flags,
        "guard_flags": guard_flags,
        "route_contract": route_contract,
        "route_fingerprint": route_fingerprint,
        "guide_reference": guide_reference,
        "guide_prompt_template": guide_prompt_template,
        "classification_context": classification_context,
    }


def aihr_plan_route_evidence(
    current_query: str,
    target_query: str,
    *,
    available_tool_names: set[str] | None = None,
    major_code: str | None = None,
    current_major_code: str | None = None,
    target_major_code: str | None = None,
    current_middle_code: str | None = None,
    target_middle_code: str | None = None,
    current_small_code: str | None = None,
    target_small_code: str | None = None,
    current_sub_code: str | None = None,
    target_sub_code: str | None = None,
) -> dict[str, Any]:
    route_query = f"{current_query}에서 {target_query}으로 교육훈련체계"
    route = route_ncs_query(route_query, available_tool_names=available_tool_names)
    scope_inputs = {
        "major_code": major_code,
        "current_major_code": current_major_code,
        "target_major_code": target_major_code,
        "current_middle_code": current_middle_code,
        "target_middle_code": target_middle_code,
        "current_small_code": current_small_code,
        "target_small_code": target_small_code,
        "current_sub_code": current_sub_code,
        "target_sub_code": target_sub_code,
    }
    scope_params = {
        key: text
        for key, value in scope_inputs.items()
        if value is not None and (text := str(value).strip())
    }
    current_filter = {
        key: value
        for key, value in {
            "major_code": scope_params.get("current_major_code")
            or scope_params.get("major_code"),
            "middle_code": scope_params.get("current_middle_code"),
            "small_code": scope_params.get("current_small_code"),
            "sub_code": scope_params.get("current_sub_code"),
        }.items()
        if value
    }
    target_filter = {
        key: value
        for key, value in {
            "major_code": scope_params.get("target_major_code")
            or scope_params.get("major_code"),
            "middle_code": scope_params.get("target_middle_code"),
            "small_code": scope_params.get("target_small_code"),
            "sub_code": scope_params.get("target_sub_code"),
        }.items()
        if value
    }
    classification_context = {
        "supported": True,
        "parameter": "current/target classification code fields",
        "mode": "explicit_current_target_filters",
        "source": "caller_supplied",
        "fields": list(scope_inputs),
        "provided": bool(scope_params),
        "filter": None,
        "shared_filter": (
            {"major_code": scope_params["major_code"]}
            if "major_code" in scope_params
            else None
        ),
        "current_filter": current_filter or None,
        "target_filter": target_filter or None,
    }
    params = dict(route.get("params") or {})
    params.update(scope_params)
    route_contract = dict(route.get("route_contract") or {})
    route_contract["classification_context"] = classification_context
    route_contract["provided_params"] = list(
        dict.fromkeys(
            [
                *(route_contract.get("provided_params") or []),
                *scope_params,
            ]
        )
    )
    route_fingerprint = route_fingerprint_for_payload(
        {
            "schema": ROUTE_CONTRACT_SCHEMA,
            "version": ROUTE_FINGERPRINT_VERSION,
            "base_route_fingerprint": route.get("route_fingerprint"),
            "classification_context": classification_context,
        }
    )
    route_contract["route_fingerprint"] = route_fingerprint
    return {
        "schema": route.get("schema"),
        "query": route.get("query"),
        "scenario": route.get("scenario"),
        "tool": route.get("tool"),
        "params": params,
        "required_params": route.get("required_params") or [],
        "missing_params": route.get("missing_params") or [],
        "available": route.get("available"),
        "confidence": route.get("confidence"),
        "expected_tool_chain": route.get("expected_tool_chain") or [],
        "guard_flags": route.get("guard_flags") or [],
        "risk_flags": route.get("risk_flags") or [],
        "route_contract": route_contract,
        "route_fingerprint": route_fingerprint,
        "classification_context": classification_context,
        "guide_reference": route.get("guide_reference") or {},
        "guide_prompt_template": route.get("guide_prompt_template") or {},
    }


def risk_flags_for_query(query: str) -> list[dict[str, str]]:
    normalized = normalize_query(query)
    flags: list[dict[str, str]] = []
    if any(signal in normalized for signal in SENSITIVE_CLAIM_SIGNALS):
        flags.append(
            {
                "code": "official_or_legal_claim_risk",
                "severity": "high",
                "message": (
                    "Do not present NCS recommendations as official approval, "
                    "qualification recognition, or legal eligibility."
                ),
            }
        )
    if any(signal in normalized for signal in LEGACY_SCOPE_SIGNALS):
        flags.append(
            {
                "code": "legacy_sqf_or_learning_module_scope",
                "severity": "medium",
                "message": (
                    "SQF and NCS learning modules are legacy/reference paths unless "
                    "the user explicitly activates them."
                ),
            }
        )
    return flags


def route_fingerprint_for_payload(payload: dict[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:24]


def normalize_query(query: str) -> str:
    return " ".join(str(query or "").lower().split())


def _single_spaced(query: Any) -> str:
    """One space or line break per gap: patterns that allow any gap retry a long one from every place."""
    return re.sub(r"\s+", lambda gap: "\n" if "\n" in gap.group() else " ", str(query or ""))


def _legacy_scope_opted_out(normalized_query: str) -> bool:
    return any(signal in normalized_query for signal in LEGACY_SCOPE_OPT_OUT_SIGNALS)


def _legacy_scope_requested(normalized_query: str) -> bool:
    if _legacy_scope_opted_out(normalized_query):
        return False
    return any(signal in normalized_query for signal in LEGACY_SCOPE_REQUEST_SIGNALS)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return not value
    return False


def _pattern_by_scenario(scenario: str) -> RoutePattern:
    for pattern in ROUTE_PATTERNS:
        if pattern.scenario == scenario:
            return pattern
    raise KeyError(scenario)


def _score_pattern(pattern: RoutePattern, normalized: str) -> int:
    if not normalized:
        return 0
    direct_structure_search = _has_direct_structure_search_intent(normalized)
    structure_entity = _has_structure_entity_intent(normalized)
    explicit_training = _has_explicit_training_intent(normalized)
    explicit_evidence = bool(
        _matched_signals(_pattern_by_scenario(EVIDENCE_ANALYSIS), normalized)
    )
    prefer_structure_search = (
        direct_structure_search
        and structure_entity
        and not explicit_training
        and not explicit_evidence
    )
    matched_signals = _matched_signals(pattern, normalized)
    score = pattern.priority if matched_signals else 0
    if pattern.scenario == TASK_TRAINING and matched_signals:
        actionable_signals = [
            signal
            for signal in matched_signals
            if signal not in TASK_TRAINING_CONTEXT_ONLY_SIGNALS
        ]
        if not actionable_signals and not explicit_training:
            score = 0
    operator_review_intent = _has_operator_review_intent(normalized)
    strong_operator_review_intent = _has_operator_review_surface_intent(normalized)
    explicit_education_system_design = _has_explicit_education_system_design_intent(normalized)
    if pattern.scenario == OPERATOR_REVIEW and strong_operator_review_intent:
        score += 25 if explicit_education_system_design else 90
    elif pattern.scenario == OPERATOR_REVIEW and operator_review_intent:
        score += 35
    elif strong_operator_review_intent and pattern.scenario in {
        EDUCATION_SYSTEM,
        TRAINING_TRANSITION,
        TASK_TRAINING,
        TASK_TRANSITION,
    } and not (pattern.scenario == EDUCATION_SYSTEM and explicit_education_system_design):
        score -= 35
    if pattern.scenario == STRUCTURE_SEARCH and prefer_structure_search:
        score += 60
    if pattern.scenario == TASK_TRANSITION and any(
        signal in normalized for signal in DIRECT_TASK_TRANSITION_SIGNALS
    ):
        score += 40
    guide_match = match_hrd_guide_prompt_template(
        normalized,
        tool=pattern.tool,
        scenario=pattern.scenario,
    )
    # The guide's example sentences share 인력채용, 노무관리 or 알려줘 with most HR questions, so a
    # template strengthens a route its own signals already support and never starts one.
    if guide_match and score > 0 and not (prefer_structure_search and pattern.scenario != STRUCTURE_SEARCH):
        score += 20 + min(20, int(guide_match.get("match_score") or 0))
    if pattern.scenario in {EDUCATION_SYSTEM, TRAINING_TRANSITION} and _extract_transition_terms(normalized):
        score += 15
    if pattern.scenario == EVIDENCE_ANALYSIS and "risk" in normalized:
        score += 3
    return score


def _route_confidence(score: int) -> float:
    if score <= 0:
        return 0.0
    return round(min(0.99, max(0.1, score / 120)), 2)


def _guard_flags_for_route(
    *,
    missing_params: list[str],
    unavailable: bool,
    risk_flags: list[dict[str, str]],
    pattern: RoutePattern,
) -> list[dict[str, Any]]:
    flags: list[dict[str, Any]] = []
    if missing_params:
        flags.append(
            {
                "code": "missing_required_params",
                "severity": "high",
                "params": missing_params,
                "message": "Route is not directly executable until required parameters are supplied.",
            }
        )
    if unavailable:
        flags.append(
            {
                "code": "route_tool_unavailable",
                "severity": "high",
                "tool": pattern.tool,
                "message": "The routed tool is outside the currently available MCP surface.",
            }
        )
    if pattern.scenario == OPERATOR_REVIEW:
        flags.append(
            {
                "code": "operator_review_route",
                "severity": "medium",
                "message": "Human-review routes require the operator surface and must not auto-approve data.",
            }
        )
    flags.extend(
        {
            "code": flag["code"],
            "severity": flag["severity"],
            "message": flag["message"],
        }
        for flag in risk_flags
    )
    return flags


_JOB_NAME_WITH_ROUTE_WORD_RE = re.compile(
    r"(?<![가-힣])[가-힣]*(?:교육|훈련|과정|이동|전환)(?:운영|관리|행정|기획|개발|평가|지원|상담|설계)[가-힣]*"
    r"|(?<![가-힣])(?:교육|훈련)과정\s(?:운영|관리|기획|개발|평가|설계)[가-힣]*"
    # 교육훈련 담당자에게 필요한 지식, 교육 업무 능력단위: whoever does the training has 교육 for a job.
    r"|(?<![가-힣])(?:교육훈련|교육|훈련)(?:\s?(?:운영|관리|행정|기획|개발|평가|지원|상담|설계))?\s?(?:담당자?|실무자|업무|직무|분야|쪽)(?:에게|한테|에서|에|의|이|가|은|는|을|를)?(?![가-힣])"
    # Personnel work, not somebody's change of career.
    r"|(?<![가-힣])(?:인사\s?이동|전환\s?배치|배치\s?전환|(?:정규직|무기계약직|공무직|비정규직|기간제)\s?전환)(?:을|를|은|는|이|가|의|시|에)?(?![가-힣])"
)
# 직무분석, 시장 분석 and 데이터 분석 담당자 are work; 분석해줘 and 근거 분석 ask for evidence.
_ANALYSIS_AS_WORK_RE = re.compile(
    r"근거리|개념\s?(?:설계|디자인|도(?![가-힣]))|(?<![가-힣])(?:경력개발(?:\s?제도)?|자격증?\s?관리)\s?(?:담당자?|업무|직무)|"
    r"(?:(?<![가-힣])(?!(?:근거|온톨로지|자격|경력|직업기초|개념|매핑|분류)[가-힣]*\s?분석)[가-힣]+\s?|[·ㆍ/)]\s?|(?<![가-힣])(?=분석(?!해|하)[가-힣]{2}))"
    r"분석(?!\s?(?:을\s?|좀\s?)?(?:해(?!서|석)|하고\s?싶|하려|하자|부탁|요청(?:합|드|해|할|이|입)|의뢰(?:합|드|해|할)|바랍|바라|원합|원해|필요(?:해|합|한데)))"
)


def _without_job_names(normalized: str) -> str:
    return _JOB_NAME_WITH_ROUTE_WORD_RE.sub(" ", normalized)


def _matched_signals(pattern: RoutePattern, normalized: str) -> list[str]:
    if pattern.scenario in {EDUCATION_SYSTEM, TRAINING_TRANSITION, TASK_TRAINING, TASK_TRANSITION}:
        normalized = _without_job_names(normalized)
    elif pattern.scenario == EVIDENCE_ANALYSIS:
        normalized = _ANALYSIS_AS_WORK_RE.sub(" ", normalized)
    matched = [signal for signal in pattern.signals if signal.lower() in normalized]
    if matched and _is_part_of_a_job_name(pattern.scenario, matched, normalized):
        return []
    return matched


# 계약서 검토, 품질관리, 평가 대상 선정, 시제품 제작, 차량 이동 관리: each word is in the name of a job, and
# means its route only beside the subject of that route.
_REVIEW_WORDS = {"검토", "품질"}
_PLAN_DETAIL_WORDS = {"대상", "목적", "운영방식", "조사결과", "질문지", "내부/외부"}
_PLAN_NAME_WORDS = {"운영계획", "연간 운영계획", "운영계획 초안", "로드맵", "체계도", "시제품"}
_EDUCATION_WORD_RE = re.compile(r"교육|훈련|연수|학습|커리큘럼|과정|education|training|course|curriculum|learning")
_MOVE_WORDS = {"전환", "이동", "갭"}
_CAREER_MOVE_RE = re.compile(
    r"(?:직무|직종|직군|직렬|경력|커리어|업무|보직|부서|과업)\s?(?:전환|이동|변경)|(?:으로|로)\s?(?:의\s)?(?:이동|전환)|전환\s?(?:교육|훈련|과정)|갭"
)
# 본사에서 지사로 전보 발령 내는 업무, 종이 문서를 전자 문서로 전환하는 업무 알려줘: work is asked about, nobody moves.
_ASKS_ABOUT_WORK_RE = re.compile(
    r"[가-힣]는\s(?:(?!데\s|동안\s|필요한\s|직원|사람|인원)[가-힣]+\s){0,2}(?:업무|일|작업)(?:을|를|은|는|이|가|도)?"
    r"(?:\s(?:알려|보여|찾아|설명|정리|뭐|무엇|무슨|어디|어떤|있)\S*(?:\s\S+){0,2})?[?!.~\s]*$"
)
_TASK_TRANSFER_RE = re.compile(r"(?<![가-힣])전이|(?:과업|역량|기술|직무|학습)\s?전이")


def _is_part_of_a_job_name(scenario: str, matched: list[str], normalized: str) -> bool:
    words = set(matched)
    if scenario == OPERATOR_REVIEW:
        return words <= _REVIEW_WORDS and not _has_operator_review_intent(normalized)
    if scenario == EDUCATION_SYSTEM and words <= _PLAN_DETAIL_WORDS | _PLAN_NAME_WORDS:
        return not _EDUCATION_WORD_RE.search(normalized) or (
            len(words) == 1 and words <= _PLAN_DETAIL_WORDS and not _CAREER_MOVE_RE.search(normalized)
        )
    if scenario == TRAINING_TRANSITION and words <= _MOVE_WORDS:
        return _ASKS_ABOUT_WORK_RE.search(normalized) or not _CAREER_MOVE_RE.search(normalized) and not _extract_transition_terms(normalized)
    if scenario == TASK_TRANSITION and words == {"전이"}:
        return not _TASK_TRANSFER_RE.search(normalized)
    return False


def _has_direct_structure_search_intent(normalized: str) -> bool:
    return any(signal in normalized for signal in DIRECT_STRUCTURE_SEARCH_SIGNALS)


def _has_structure_entity_intent(normalized: str) -> bool:
    return any(signal in normalized for signal in STRUCTURE_ENTITY_SIGNALS)


def _has_explicit_training_intent(normalized: str) -> bool:
    normalized = _without_job_names(normalized)
    return any(signal in normalized for signal in EXPLICIT_TRAINING_INTENT_SIGNALS)


def _without_document_source(query: str) -> str:
    """'인력채용 직무기술서에 연결된 자격' -> '인력채용 자격'."""
    document = _JOB_DOCUMENT_REQUEST_RE.search(query)
    source = _DOCUMENT_AS_SOURCE_RE.match(query, document.end()) if document else None
    return f"{query[:document.start()]} {query[source.end():]}".strip() if source else query


def _asks_for_job_document(query: Any) -> bool:
    """'교육 담당자 직무기술서' wants the document; '직무기술서로 교육과정 추천' wants the courses."""
    text = str(query or "")
    document = _JOB_DOCUMENT_REQUEST_RE.search(text)
    if not document:
        return False
    wanted = normalize_query(text[document.end():])
    if _has_explicit_training_intent(wanted):
        return False
    # 직무기술서에 연결된 자격 알려줘 asks for the 자격; 직무기술서 만들어줘. 자격요건 포함 does not.
    return not (
        _DOCUMENT_AS_SOURCE_RE.match(text, document.end())
        and _matched_signals(_pattern_by_scenario(EVIDENCE_ANALYSIS), wanted)
    )


def _has_explicit_education_system_design_intent(normalized: str) -> bool:
    return any(
        signal in normalized for signal in EXPLICIT_EDUCATION_SYSTEM_DESIGN_SIGNALS
    ) and any(action in normalized for action in EXPLICIT_EDUCATION_SYSTEM_DESIGN_ACTIONS)


def _has_operator_review_intent(normalized: str) -> bool:
    has_review_signal = any(signal in normalized for signal in OPERATOR_REVIEW_INTENT_SIGNALS)
    has_target_signal = any(signal in normalized for signal in OPERATOR_REVIEW_TARGET_SIGNALS)
    return has_review_signal and has_target_signal


def _has_operator_review_surface_intent(normalized: str) -> bool:
    return _has_operator_review_intent(normalized) and any(
        signal in normalized for signal in OPERATOR_REVIEW_SURFACE_SIGNALS
    )


def _params_for_pattern(pattern: RoutePattern, query: str) -> dict[str, Any]:
    params = dict(pattern.default_params or {})
    transition = _extract_transition_terms(query)
    if pattern.scenario in {EDUCATION_SYSTEM, TRAINING_TRANSITION}:
        params.update(transition)
        if not params.get("target_query") and query:
            params["target_query"] = _strip_route_noise(query)
        return params
    if pattern.scenario == EVIDENCE_ANALYSIS:
        params.setdefault("query", _analysis_scope_query(_without_document_source(str(query or ""))))
        params["mode"] = _analysis_mode(query)
        if params["mode"] == "internal_role":
            role_id = _extract_internal_role_id(query)
            if role_id:
                params["internal_role_id"] = role_id
            params["include_training"] = _requests_training(query)
        return params
    if pattern.scenario == OPERATOR_REVIEW:
        params.update(_operator_review_params(query))
        params.setdefault("query", _strip_route_noise(query))
        return params
    if pattern.scenario == TASK_TRANSITION:
        params.setdefault("query", _task_transition_scope_query(query))
        return params
    if pattern.scenario == STRUCTURE_SEARCH:
        params.setdefault("query", _structure_search_query(query))
        return params
    text = " ".join(str(query or "").split())
    subjects = (
        request_subjects(text, also=COURSE_REQUEST_WORD_RE) if len(text) <= _LOOKUP_REQUEST_MAX_CHARS else []
    )
    params.setdefault("query", subjects[-1] if subjects else _strip_route_noise(query))
    return params


def _normalize_route_classification_filter(
    classification_filter: dict[str, Any] | None,
) -> dict[str, str]:
    """Normalize only caller-supplied classification constraints for routing."""
    if not isinstance(classification_filter, dict):
        return {}
    normalized: dict[str, str] = {}
    for field in SEARCH_CLASSIFICATION_FILTER_FIELDS:
        value = classification_filter.get(field)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            normalized[field] = text
    return normalized


def _classification_context_contract(
    pattern: RoutePattern,
    classification_filter: dict[str, str] | None = None,
    *,
    context_text: str | None = None,
    job_scope: str | None = None,
    source: str | None = None,
    extraction: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Describe the explicit classification scope supported by structure search.

    The router never invents a classification filter.  It may extract a short
    job scope only from an explicit ``X job/work + required competency``
    request.  The server must still resolve that scope against source NCS
    hierarchy rows before any hard filter can be promoted.
    """
    supported = pattern.tool == "ncs_search"
    normalized_filter = classification_filter if supported else {}
    if supported and (context_text or job_scope):
        return {
            "schema": NCS_SEARCH_CONTEXT_SCHEMA,
            "resolver_version": NCS_SEARCH_CONTEXT_RESOLVER_VERSION,
            "supported": True,
            "parameter": "classification_filter",
            "mode": "source_resolution_pending" if extraction else "soft_prior_shadow",
            "source": source or "caller_supplied_context",
            "fields": list(SEARCH_CLASSIFICATION_FILTER_FIELDS),
            "context_fields": ["context_text", "job_scope"],
            "provided": True,
            "filter": normalized_filter or None,
            "requested": search_context_request_contract(
                context_text=context_text,
                job_scope=job_scope,
                classification_filter=normalized_filter,
            ),
            "resolution": None,
            "policy": {
                "query_inference_allowed": bool(extraction),
                "query_inference_boundary": (
                    "explicit_job_need_competency_pattern" if extraction else None
                ),
                "soft_prior_source": source or "caller_supplied_context",
                "hard_filter_source": (
                    "caller_supplied" if normalized_filter else None
                ),
                "lexical_tier_preserved": True,
                "rollout_phase": "guarded_exact_scope" if extraction else "shadow",
            },
            "prior_applied": False,
            "extraction": extraction,
        }
    return {
        "supported": supported,
        "parameter": "classification_filter" if supported else None,
        "mode": "explicit_hard_filter" if supported else "not_applicable",
        "source": "caller_supplied" if supported else None,
        "fields": list(SEARCH_CLASSIFICATION_FILTER_FIELDS) if supported else [],
        "provided": bool(normalized_filter),
        "filter": normalized_filter or None,
    }


_NCS_STANDARD_REQUEST_PREFIX_RE = re.compile(
    r"^(?:NCS|국가직무능력표준)\s*"
    r"(?:기준으로|기반으로|에\s*따라|에서|를\s*기준으로)\s+", re.IGNORECASE,
)


def _strip_ncs_standard_request_prefix(text: str) -> str:
    """Share the explicit standard-reference prefix between routing and search."""
    return _NCS_STANDARD_REQUEST_PREFIX_RE.sub("", text, count=1)


# What people put after the job they mean: 시설관리 직무, 급여 업무 담당자, 총무는 어떤 능력단위가 있어.
# A word goes only when it is nothing but framing, so 직무분석 and 교육훈련운영 stay whole.
_REQUEST_NOUN_RE = re.compile(
    r"(?:NCS|직무|업무|과업|일|담당자?|실무자|(?:기술|기능|전문|일반|공무|정규|계약)직|분야|쪽|파트|부문|능력단위|목록|종류|전부|모두|(?:주요|담당)업무|(?:직무|업무)(?:내용|분장)|직원|사원|팀원|구성원|주요|중요한|기본|(?:기본|전반)적인|내용|소개|개요|역할|관련된?|직무\s?(?:기술서|명세서))"
    r"(?:에서|에는|에게|한테|에|의|을|를|은|는|이|가|로|으로|용|부터|과|와|이랑|랑|하고)?|및",
    re.IGNORECASE,
)
REQUEST_PREDICATE_RE = re.compile(
    r"(?:[가-힣]{0,6}(?:줘요?|줄래요?|주세요|주십시오)"
    r"|뭐(?:가|야|예요|에요|지|를|부터)?|뭘|뭔가요|뭔지|무엇(?:이|을|인가요|인지|부터)?|어떤|무슨|어느|어떻게|어디서?(?:부터)?|게|것|것이|것들이?|걸|거|해(?:요|야)?|하나요|할까요?"
    r"|있(?:어|어요|나|나요|는지|을까요?|습니까)|(?:돼|되)(?:요|나요|는지)?|궁금(?:해|해요|합니다)"
    r"|필요(?:해요?|한가요?|한지|합니까|할까요?|하나요?)|싶(?:어요?|은데요?|습니다)"
    r"|하는|할|맡는|맡은|맡을|쓰는|쓸)"
)
# What has to be known or done for a job, once the end of the question is gone: 급여 업무 하려면 뭐 알아야 돼?
_HOW_TO_TELL_RE = re.compile(r"좀|(?:기본|기초|처음|용어|개념)부터|차근차근|하나씩|순서대로|자세히|자세하게|쉽게|간단히|간단하게")
_NEED_WORD_RE = re.compile(r"(?:알|배우|공부하|익히)고|(?:알아|배워|갖춰|갖추어|있어|준비해|공부해|봐|해)야|때|알면|갖출|필요한|요구되는|필수|꼭|반드시|먼저|우선|(?:잘\s?)?하려면")
# 총무 담당자에게 필요한 지식, 급여 업무 지식·기술·태도: what about the job is asked. 정보 기술 by itself is a job.
_ASPECT = r"(?:(?:직무|업무|핵심|필수|필요|전문|기본)\s?)?(?:역량|능력|지식|기술|태도|자질|소양|스킬|KSA|수행\s?준거|능력단위\s?요소)"
_ASPECT_END = r"들?(?:으로|을|를|이|가|은|는|도|의|과|와|이랑|랑|하고)?$"  # 필요한 역량과 교육과정: the end of what is left
_ASPECT_LIST = rf"{_ASPECT}(?:들?(?:과|와|이랑|랑|하고)?(?:\s?[,·ㆍ/]\s?|\s(?:및\s)?){_ASPECT})"
_NEEDED = r"(?:필요한|필요|필수적인|필수|요구되는|어떤|무슨|갖출|(?:잘\s?)?하려면(?:\s(?:어떤|무슨))?|(?:갖춰야|갖추어야|있어야|알아야|배워야)\s?(?:할|하는|될))"
_ASPECT_TAIL_RE = re.compile(
    r"(?:\s(?:담당자?|실무자|직원|직무|업무|일|분야)(?:에게|한테|에서|에는|에|의|이|가|은|는)?(?:\s(?:꼭|반드시))?"
    rf"(?:\s{_NEEDED})?|(?:에게|한테|에|가)?(?:\s(?:꼭|반드시))?\s{_NEEDED})\s(?:{_ASPECT_LIST}{{1,5}}|{_ASPECT}){_ASPECT_END}"
    rf"|\s{_ASPECT_LIST}{{1,5}}{_ASPECT_END}|\s(?:KSA|수행\s?준거|능력단위\s?요소){_ASPECT_END}",
    re.IGNORECASE,
)
_ATTRIBUTIVE_RE = re.compile(r"(?:적인|하는|되는|대한|위한|있는|있을|없는|된|및|각|등|(?<![제권기상하무시국북])한)$")
# 검색 and 추천 may also be the task itself (정보 검색), unless a command follows them.
_REQUEST_ACTION_RE = re.compile(r"알려|보여|찾아|조회|검색|확인|추천|정리|설명|안내|좀")
_REQUEST_MAX_SUBJECTS = 6
# 인사발령 어떻게 내?: whatever follows 어떻게 is not the job.
_HOW_TO_RE = re.compile(r"(?:은|는|을|를|도)?\s(?:어떻게|어떡해)(?:\s[가-힣]+){0,4}[?!.,~\s]*$")
_WAY_WORD_RE = re.compile(r"(?:방법|법|순서|절차|요령)(?:을|를|은|는|이|가|도)?")
# 급여 계산하는 업무 is 급여 계산, 채용공고 올리는 업무 is 채용공고.
_WORK_VERB_RE = re.compile(
    r"(?:(?P<work>[가-힣]{2,})하|하|올리|내|쓰|만드|세우|짜|뽑|고르|찾|보|받|주|사|잡|여|돕|다루|챙기|모으|나누|맞추|알리|보내|붙이|옮기|바꾸|고치)는"
)


def request_subjects(text: Any, *, also: re.Pattern[str] | None = None) -> list[str]:
    """Shorter and shorter subjects of a request, one framing word fewer each time.

    '인사 직무에 어떤 능력단위가 있어?' -> ['인사 직무에 어떤 능력단위가', '인사 직무에', '인사']
    """
    text = str(text or "")
    how_to = _HOW_TO_RE.search(text) if len(text) <= _LOOKUP_REQUEST_MAX_CHARS else None
    words = (text[: how_to.start()] if how_to else text).split()
    subjects: list[str] = []
    commanded = changed = bool(how_to and words)
    framed = False
    while len(words) > 1 and len(subjects) < _REQUEST_MAX_SUBJECTS:
        word = words[-1].strip("?!.,~")
        if _HOW_TO_TELL_RE.fullmatch(word):
            words.pop()
            commanded = changed = True
            continue
        aspect = _ASPECT_TAIL_RE.search(f"{' '.join(words[:-1])} {word}") if len(words) <= 20 else None
        job = " ".join(words)[: aspect.start()] if aspect else ""
        if job and len(job.split()) <= 6 and not _ATTRIBUTIVE_RE.search(job) and _job_words(job):
            if changed:
                subjects.append(" ".join(words))
            words = job.split()
            commanded = changed = True
            continue
        way = _WAY_WORD_RE.fullmatch(word)
        verb = _WORK_VERB_RE.fullmatch(words[-2] if way else word) if way or framed else None
        if verb and (verb["work"] or len(words) > (2 if way else 1)):
            words[-2 if way else -1 :] = [verb["work"]] if verb["work"] else []
            commanded, changed, framed = True, True, False
            continue
        framed = False
        if not word or REQUEST_PREDICATE_RE.fullmatch(word):
            commanded = changed = True
        else:
            if changed:
                subjects.append(" ".join(words))
            if commanded and (way or _REQUEST_ACTION_RE.fullmatch(word) or _NEED_WORD_RE.fullmatch(word)):
                pass
            elif _REQUEST_NOUN_RE.fullmatch(word) or (also and also.fullmatch(word)):
                commanded, framed = False, True
            else:
                break
            changed = True
        words.pop()
    else:
        if changed:
            subjects.append(" ".join(words))
    if subjects:
        subjects[-1] = re.sub(r"^(?:(?:또\s)?다른|(?:처음|새로|이번에)\s(?:하는|맡는|맡은|배우는))\s+(?=\S)", "", subjects[-1])  # 다른 채용 능력단위
    return subjects


# What follows the job in a question about courses. 교육 and 훈련 alone also end unit names
# (노사관계 교육훈련), so only a caller that can look the name up cuts them.
_COURSE_REQUEST_WORD = (
    r"(?:강의|강좌|연수|커리큘럼|(?:교육훈련|교육|훈련)?(?:과정|프로그램))(?:을|를|은|는|이|가|의)?"
    r"|(?:들을|받을|배울)(?:만한)?|들어야|받아야|배워야|위한|맞는|필요한|추천|만한|좋은|(?:들으|받으|배우)면|(?:듣|받|배우)고"
)
COURSE_REQUEST_WORD_RE = re.compile(_COURSE_REQUEST_WORD)
TRAINING_REQUEST_WORD_RE = re.compile(rf"{_COURSE_REQUEST_WORD}|(?:교육훈련|교육|훈련)(?:을|를|은|는|이|가|의)?")
# A question for courses that says neither 추천 nor 과정: 들을 만한 교육 있어?, 회계 교육 뭐 있어?, 급여 담당자 교육 알려줘.
# A bare 노무 교육 찾아줘 is not one of them, because units are called 노사관계 교육훈련 too.
_CAREER_PATH_QUESTION_RE = re.compile(
    r"경력\s?경로(?:을|를|은|는|이|가|도)?(?:\s?(?:좀\s?)?(?:알려|보여|찾아|정리|설명|조회|검색|확인|추천|뭐|무엇|어떻|어떤|궁금)[가-힣\s]*)?[?!.\s]*$"
)
_COURSE_QUESTION_RE = re.compile(
    r"(?:필요한|알맞은|적합한|맞는)\s(?:직무\s?)?(?:교육|훈련|강의|강좌|연수)(?:을|를|은|는|이|가)?(?![가-힣])"
    r"|(?:들을|받을|배울|수강할|(?:들으|받으|배우)면|(?:들어|받아|배워)야)\s?(?:(?:만한|좋은|할|하는)\s?)*(?:[가-힣]{1,6}\s)?[가-힣]{0,6}(?:교육|훈련|강의|강좌|연수|프로그램)"
    r"|(?:교육|훈련|강의|강좌|연수|프로그램)(?:을|를|은|는|이|가)?\s?(?:(?:뭐|무엇|어떤\s?(?:게|것|거))(?:가|이)?\s?)?(?:있(?:어|나|을까|는지|습니까)|(?:듣|받|배우)고\s?싶|(?:들어|받아|배워)야)"
    r"|[가-힣]{2,}\s?(?:담당자?|실무자)(?:를|을)?\s?(?:위한\s?)?(?:직무\s?)?(?:교육|훈련)(?:을|를)?(?:\s?(?:좀\s?)?(?:알려|보여|찾아|정리해|골라)\s?(?:줘요?|주세요|주십시오)?)?[.!?\s]*$"
)


# 관련 역량을 추천해 주세요, 어느 역량을 교육과정에 넣으면 될까요?: units are asked for, and 교육 is where they go.
_UNITS_WANTED_RE = re.compile(
    r"(?:역량|능력\s?단위|수행\s?준거)(?:들)?(?:을|를|이|가|은|는)?\s(?:[^\s.!?]+\s){0,2}(?:추천|찾|알려|골라|보여|넣|연결|참고|봐야|추려|정리)"
)
_COURSES_WANTED_RE = re.compile(
    r"(?:교육|훈련|강의|강좌|연수|과정|프로그램|커리큘럼)(?:을|를|도|이|가|은|는)?\s?(?:좀\s|몇\s?개\s)?(?:추천|찾|알려|골라|보여|있|듣|받|뭐)"
    r"|(?:들을|받을|배울|수강할)\s"
)


_EXPLICIT_JOB_SCOPE_REQUEST_RE = re.compile(
    r"(?:^|[\s,:])"
    r"(?:@?NCS\s*MCP(?:로|에서|를|에게)?\s*)?"
    r"(?P<job>[가-힣A-Za-z0-9][가-힣A-Za-z0-9·&/+.-]*"
    r"(?:\s+[가-힣A-Za-z0-9][가-힣A-Za-z0-9·&/+.-]*){0,3}?)"
    r"\s*(?P<marker>직무|업무)\s*"
    r"(?:(?:에서|에|의)\s*)?"
    r"(?:(?:필요(?:한)?|요구(?:되는)?)?\s*(?:역량|능력|KSA)"
    r"|(?:필요한|요구되는)\s*(?:지식|기술|태도))"
    r"(?:으로|을|를|의|에|과|와|은|는|이|가|로)?"
    r"(?![가-힣A-Za-z0-9])",
    flags=re.IGNORECASE,
)

_EXPLICIT_JOB_SCOPE_QUOTED_TARGET_RE = re.compile(
    r"^\s*(?:의|중|에서)?\s*['\"“‘](?P<target>[^'\"”’\r\n]{1,50})['\"”’]"
)
_JOB_NEED_COMPETENCY_TAIL_RE = re.compile(
    r"\s*(?:직무|업무)\s*"
    r"(?:(?:에서|에|의)\s*)?"
    r"(?:(?:필요(?:한)?|요구(?:되는)?)?\s*(?:역량|능력|KSA)"
    r"|(?:필요한|요구되는)\s*(?:지식|기술|태도)"
    r"(?:\s*(?:(?:과|와|및|,|·)\s*)?(?:지식|기술|태도))*)"
    r"(?:으로|을|를|의|에|과|와|은|는|이|가|로)?"
    r"(?:\s*(?:알려|보여|찾아|검색해|조회해|설명해|정리해)\s*(?:줘요?|주세요|주십시오))?"
    r"[.!?。！？\s]*$",
    flags=re.IGNORECASE,
)


def strip_job_need_competency_tail(query: Any) -> str:
    """Keep the full subject when 'X 직무에 필요한 역량' is only request framing."""
    text = unicodedata.normalize("NFKC", str(query or "")).strip()
    stripped_prefix = _strip_ncs_standard_request_prefix(_single_spaced(text))
    stripped_prefix = re.sub(
        r"^(?:@?NCS\s*MCP(?:로|에서|를|에게)?\s*)",
        "",
        stripped_prefix,
        count=1,
        flags=re.IGNORECASE,
    ).strip()
    stripped = _JOB_NEED_COMPETENCY_TAIL_RE.sub("", stripped_prefix).strip()
    stripped = re.sub(r"[\s,:]+$", "", stripped).strip()
    return stripped if len(stripped) >= 2 else text


def job_need_subject_matches_extracted_scope(query: Any, job_scope: Any) -> bool:
    """True only when the framed subject is the extracted job scope itself."""
    subject = " ".join(strip_job_need_competency_tail(query).split()).casefold()
    scope = " ".join(str(job_scope or "").strip().split()).casefold()
    return bool(subject) and subject == scope



def _extract_explicit_job_scope_request(query: Any) -> dict[str, Any] | None:
    """Extract a bounded, explicit job scope without inferring HR semantics.

    This recognizes the grammatical request shape, not a vocabulary list.  A
    value such as ``인사`` is therefore never special-cased here, and a bare
    task such as ``인사하기`` remains an unscoped lexical query.
    """
    text = _strip_ncs_standard_request_prefix(
        unicodedata.normalize("NFKC", str(query or "")).strip()
    )
    match = _EXPLICIT_JOB_SCOPE_REQUEST_RE.search(text)
    if not match:
        return None
    job_scope = " ".join(match.group("job").strip().split())
    if not (2 <= len(job_scope) <= 50) or _ATTRIBUTIVE_RE.search(job_scope) or job_scope.endswith("는"):
        return None  # 미션과 비전을 새로 정리하는 업무에 필요한 역량 describes the work and names no job
    _, normalized_scope = normalize_search_context_inputs(job_scope=job_scope)
    if not normalized_scope:
        return None
    tail = text[match.end() : match.end() + 80]
    quoted_target = _EXPLICIT_JOB_SCOPE_QUOTED_TARGET_RE.match(tail)
    lexical_query = (
        " ".join(quoted_target.group("target").strip().split())
        if quoted_target
        else normalized_scope
    )
    if not lexical_query or len(lexical_query) > 50:
        lexical_query = normalized_scope
    return {
        "schema": EXPLICIT_JOB_SCOPE_EXTRACTION_SCHEMA,
        "pattern": "job_need_competency",
        "job_scope": normalized_scope,
        "lexical_query": lexical_query,
        "job_marker": match.group("marker"),
        "quoted_target": bool(quoted_target),
    }


def normalize_search_context_inputs(
    *,
    context_text: Any = None,
    job_scope: Any = None,
) -> tuple[str | None, str | None]:
    """Canonicalize explicit context without deriving it from the search query."""

    def normalize(value: Any, *, max_length: int, field: str) -> str | None:
        if value is None:
            return None
        text = unicodedata.normalize("NFKC", str(value))
        text = " ".join(text.strip().split()).casefold()
        if not text:
            return None
        if len(text) > max_length:
            raise ValueError(f"{field} exceeds maxLength={max_length}")
        return text

    return (
        normalize(
            context_text,
            max_length=NCS_SEARCH_CONTEXT_TEXT_MAX_LENGTH,
            field="context_text",
        ),
        normalize(
            job_scope,
            max_length=NCS_SEARCH_JOB_SCOPE_MAX_LENGTH,
            field="job_scope",
        ),
    )


def search_context_request_contract(
    *,
    context_text: Any = None,
    job_scope: Any = None,
    classification_filter: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the public-safe request binding for explicit search context."""
    normalized_context, normalized_scope = normalize_search_context_inputs(
        context_text=context_text,
        job_scope=job_scope,
    )
    return {
        "context_text_present": bool(normalized_context),
        "context_text_length": len(normalized_context or ""),
        "context_text_digest": (
            hashlib.sha256(normalized_context.encode("utf-8")).hexdigest()[:16]
            if normalized_context
            else None
        ),
        "job_scope": normalized_scope,
        "classification_filter": (
            _normalize_route_classification_filter(classification_filter) or None
        ),
    }


_TRANSITION_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        "(?P<current>.+?)\\s*(?:from|\\uc5d0\\uc11c|\\ubd80\\ud130)\\s*"
        "(?P<target>.+?)\\s*(?:to|\\uc73c\\ub85c|\\ub85c|\\uae4c\\uc9c0|\\uc804\\ud658|\\uc774\\ub3d9)",
        "(?:from|\\ud604\\uc7ac|as-is|current)\\s*[:=]?\\s*(?P<current>.+?)\\s*"
        "(?:to|\\ubaa9\\ud45c|target)\\s*[:=]?\\s*(?P<target>.+)",
        "(?P<current>.+?)\\s*(?:->|=>|\\u2192)\\s*(?P<target>.+)",
        "(?P<current>.+?)\\s*\\ub2f4\\ub2f9\\uc790(?:\\uac00)?\\s+"
        "(?P<target>.+?)\\s*(?:\\uc73c\\ub85c|\\ub85c)\\s*(?:\\uc804\\ud658|\\uc774\\ub3d9)",
    )
)


def _search_from_line_start(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    """re.search for a pattern that opens with .+?: a match further along a line also starts at its beginning."""
    position = 0
    while True:
        match = pattern.match(text, position)
        position = text.find("\n", position) + 1
        if match or not position:
            return match


# 에서, 부터 ... 로, 까지 join any two things of a sentence: 받을지 여러 업체로, 거래처에서 견적서를 받고 서로.
_NOT_A_JOB_NAME_RE = re.compile(r"[.!?]|(?:니다|[어아예]요|[는은인]데|지만|면서|하고|해서|거나|[을할]지|려고|[가-힣]{2}[을를])(?=[\s,]|$)")
_SENTENCE_PART_END_RE = re.compile(r"(?:[.!?]|(?:니다|[어아예]요|[는은인]데|지만|다가)[,.]?)\s+")
# 총무팀에서 주로 하는 업무, 인사팀에서 새로 맡은 업무, 기관에서 자체적으로 하는 교육
_ADVERB_STEM_RE = re.compile(r"(?:^|\s)(?:새|주|서|바|따|별|앞|별도|실제|추가|수시|자동|[가-힣]+적)$")
# 창고에서 사무실로 물품을 옮기고 moves a thing; a person goes there or moves the 직무 or 부서 itself.
_GOES_THERE_RE = re.compile(
    r"[\s?!.,~]*$|\s?(?:의\s)?(?:(?:내년|내달|올해|이번|다음|상반기|하반기|\d+(?:년|월|개월)|곧|조만간|갑자기|바로|다시|새로|완전히|달|주|해|초|말|중|뒤|후)(?:에|에는|부터)?\s){0,3}"
    r"(?:(?:직무|업무|부서|자리|보직|직종|직렬|진로|직장|커리어|경력)(?:을|를)?\s?)?"
    r"(?:이동|전환|이직|전직|전보|순환|옮|바꾸|바꿔|바꿀|변경하|가려|가고|가는|가면|가기|갈\s|넘어|발령|재?배치|승진|되려|되고|되는|되면|되기|성장|육성|커리어|경력|로드맵|(?:교육|훈련|교육\s?훈련)\s?(?:체계|경로)|(?:역량\s?)?(?:차이|갭|격차|비교))"
)
# 신입부터 팀장까지 교육 체계 is about people growing; 목표부터 일정까지 잡는 업무 is one job.
_GROWTH_RE = re.compile(r"\s*(?:의\s)?(?:단계별\s)?(?:교육|훈련|경력|커리어|성장|육성|전환|이동|이직|승진|로드맵|가려|가는|되려|옮기)")
_ALREADY_MOVED_RE = re.compile(r"\s?(?:왔|(?:옮겨|이동해|넘어)\s?왔|오게|옮겼|옮기게|이동했|이동하게|넘어오게|발령)\S*\s*")


def _joins_two_jobs(match: re.Match[str], current: str, target: str) -> bool:
    if any(len(term.split()) > 4 or _NOT_A_JOB_NAME_RE.search(term) for term in (current, target)):
        return False
    text, rest = match.string, match.string[match.end() :]
    joined, end = text[match.end("current") : match.start("target")], text[match.end("target") : match.end()].strip()
    if "부터" in joined or end == "까지":
        return bool(_GROWTH_RE.match(rest))
    # 사업부에서 회계로 옮겨 왔습니다. 장부 마감을 마친 뒤 ...: the move is over, what follows is asked.
    moved = _ALREADY_MOVED_RE.match(rest)
    if moved:
        asked = rest[moved.end() :]
        return len(asked.split()) <= 4 or bool(_CAREER_MOVE_RE.search(asked))
    return end not in ("로", "으로") or bool(_GOES_THERE_RE.match(rest) and not _ADVERB_STEM_RE.search(target))


def _extract_transition_terms(query: str) -> dict[str, str]:
    # The patterns try every pair of places, so time grows with the square of
    # the length; a pasted job description took seconds. A request fits here.
    text = _single_spaced(query).strip()[:_TRANSITION_TEXT_MAX_CHARS]
    if _ASKS_ABOUT_WORK_RE.search(text):
        return {}
    for pattern in _TRANSITION_PATTERNS:
        match = (
            _search_from_line_start(pattern, text) if pattern.pattern.startswith("(?P<current>.+?)") else pattern.search(text)
        )
        if not match:
            continue
        current, target = match.group("current"), match.group("target")
        named = pattern is _TRANSITION_PATTERNS[0]
        if named:
            current, target = (_SENTENCE_PART_END_RE.split(term)[-1] for term in (current, target))
            if not _joins_two_jobs(match, current, target):
                continue
        # 채용에서 교육으로 직무 이동: 교육 is a request word elsewhere, and here the person goes there.
        current, target = (_clean_term(term) or (term.strip(" :;,.") if named else "") for term in (current, target))
        if current and target:
            return {"current_query": current, "target_query": target}
    return {}


def _analysis_mode(query: str) -> str:
    normalized = normalize_query(query)
    if any(
        signal in normalized
        for signal in ("internal role", "enterprise role", "사내 직무", "내부 직무")
    ):
        return "internal_role"
    if any(signal in normalized for signal in ("semantic", "vector", "시맨틱", "벡터")):
        return "semantic"
    if any(signal in normalized for signal in ("qualification", "\uc790\uaca9")):
        return "qualification"
    if any(signal in normalized for signal in ("career path", "\uacbd\ub825\uac1c\ubc1c", "경력경로", "경력 경로")):
        return "career_path"
    if any(signal in normalized for signal in ("job base", "\uc9c1\uc5c5\uae30\ucd08")):
        return "job_base"
    return "ontology"


def _is_internal_role_request(normalized: str) -> bool:
    """Give explicit internal-role context precedence over generic training terms."""
    role_language = any(signal in normalized for signal in (
        "internal role", "enterprise role",
        "\uc0ac\ub0b4 \uc9c1\ubb34", "\ub0b4\ubd80 \uc9c1\ubb34",
    ))
    return bool(role_language or _extract_internal_role_id(normalized))


def _requests_training(query: str) -> bool:
    normalized = normalize_query(query)
    return any(
        signal in normalized
        for signal in (
            "training",
            "course",
            "recommend",
            "\uad50\uc721",
            "\ud6c8\ub828",
            "\ucd94\ucc9c",
        )
    )


def _extract_internal_role_id(query: str) -> str | None:
    """Extract only an explicit role identifier; never infer one from a title."""

    text = str(query or "")
    patterns = (
        r"\bncs:internal_job_role:[A-Za-z0-9:_-]+\b",
        r"ijr[_-][A-Za-z0-9_-]+",
        r"\b(?:internal_role_id|role_id)\s*[:=]\s*([A-Za-z0-9:_-]+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return match.group(1) if match.lastindex else match.group(0)
    return None


def _operator_review_params(query: str) -> dict[str, Any]:
    normalized = normalize_query(query)
    params: dict[str, Any] = {}
    if any(
        signal in normalized
        for signal in (
            "training goal",
            "goal link",
            "training goal link",
            "\ud6c8\ub828\ubaa9\ud45c",
            "\ubaa9\ud45c \ub9c1\ud06c",
        )
    ):
        params["target_type"] = "training_goal_concept_link"
    elif any(
        signal in normalized
        for signal in (
            "task ksa",
            "task relation",
            "\uacfc\uc5c5 ksa",
            "\uacfc\uc5c5 \uad00\uacc4",
        )
    ):
        params["target_type"] = "task_ksa_concept_relation"
    elif any(
        signal in normalized
        for signal in (
            "ontology concept",
            "concept",
            "ksa",
            "definition",
            "ksa definition",
            "concept definition",
            "정의",
            "ksa 정의",
            "개념 정의",
            "\uc628\ud1a8\ub85c\uc9c0 \uac1c\ub150",
            "\uac1c\ub150",
        )
    ):
        params["target_type"] = "ontology_concept"
    if any(
        signal in normalized
        for signal in (
            "human review",
            "사람검토",
            "\uc0ac\ub78c \uac80\ud1a0",
        )
    ):
        params.setdefault("issue_type", "human_review_required")
    return params


def _clean_term(term: str) -> str:
    cleaned = _strip_route_noise(term)
    cleaned = re.sub(r"^(current|target|as-is|to|from)\s*[:=]\s*", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip(" :;,.")


def _analysis_scope_query(query: str) -> str:
    text = str(query or "").strip()
    suffixes = (
        "ontology evidence analysis",
        "qualification evidence analysis",
        "career path evidence analysis",
        "job base evidence analysis",
        "evidence analysis",
        "\uc628\ud1a8\ub85c\uc9c0 \uadfc\uac70 \ubd84\uc11d",
        "\uc790\uaca9 \uadfc\uac70 \ubd84\uc11d",
        "\uacbd\ub825\uac1c\ubc1c \uadfc\uac70 \ubd84\uc11d",
        "\uc9c1\uc5c5\uae30\ucd08 \uadfc\uac70 \ubd84\uc11d",
        "\uadfc\uac70 \ubd84\uc11d",
    )
    for suffix in suffixes:
        text = re.sub(
            rf"(?:^|\s+){re.escape(suffix)}\s*$",
            " ",
            text,
            flags=re.IGNORECASE,
        )
    return _strip_route_noise(text)


def _task_transition_scope_query(query: str) -> str:
    text = str(query or "").strip()
    match = re.search(
        r"^(?P<scope>.+?)(?:(?:\uacfc|\uc640)\s+|\s+)"
        r"(?:\uc720\uc0ac\ud55c|\uc720\uc0ac)\s*\uacfc\uc5c5(?:\s|$)",
        text,
    )
    if match:
        return _clean_term(match.group("scope"))
    return _strip_route_noise(text)


# Longer text is pasted material, not a one-line request; matching request
# endings against all of it only costs time.
_LOOKUP_REQUEST_MAX_CHARS = 300
_TRANSITION_TEXT_MAX_CHARS = 1_000
_JOB_DOCUMENT_REQUEST_RE = re.compile(
    r"(?:직무\s*(?:기술서|명세서|소개서|설명(?:서|\s*자료))|직무설명(?=\s*(?:$|만들|작성|써|양식|예시))|직무수행계획서"
    r"|(?:구조화\s*|역량\s*|직무\s*|실무\s*|경험\s*|상황\s*)?면접\s*(?:질문|문항|평가표)"
    r"|job\s+description|interview\s+question)",
    re.IGNORECASE,
)
_DOCUMENT_AS_SOURCE_RE = re.compile(
    r"\s*(?:에서?\s*(?:연결된|맞는|맞춘|나온|나오는|적힌|있는|필요한|들어갈|쓸|넣을)|(?:을|를)?\s*(?:보고|바탕으로|기준으로|토대로|참고)|의\s)"
)
# 용 and 의 go only with such a word (담당자용): they are also the end of 인력채용 and 노사협의.
_JOB_TITLE_SUFFIX_RE = re.compile(r"\s*(?:담당자?|직원|실무자|직무|업무)(?:의|용)?$")
_HIRED_FOR_RE = re.compile(r"(담당자?|직원|사원|공무직|인턴|실무자)\s*채용(?:용|을|의)?$")
# 사무직 채용 직무기술서 is about 사무직; 인력 채용 and 블라인드 채용 are about recruiting itself.
_RECRUITING_WORD_RE = re.compile(r"채용(?:을|용|의|시|시에)?")
_RECRUITING_KIND_RE = re.compile(
    r"인력|인재|공개|블라인드|수시|정기|상시|특별|외부|내부|일반|우수|경쟁|제한|공정|온라인|직접|공공기관"
    r"|장애인|고졸|대졸|청년|고령자|여성|보훈|지역인재|신입|경력|경력직|기간제|상반기|하반기"
)
_DOCUMENT_REQUEST_WORD_RE = re.compile(
    r"(?:볼|쓸|낼|넣을|붙일|올릴|제출할|첨부할|사용할|필요한|위한|신입|경력|신규|공무직|정규직|기간제|계약직|인턴)(?:의|용)?"
    r"|채용\s?공고문?(?:에|용|의)?"
    r"|(?:신입|경력|신규|공무직|정규직|기간제|계약직)?\s?(?:직원|사원)(?:의|용)?"
)
# Words that say what is wanted, on which paper or for whom, but never which job.
_ASKING_WORD_RE = re.compile(
    r"(?:NCS|KSA|MCP|국가직무능력표준|능력단위요소|수행준거|지식|기술|태도|기반|기준|표준|채용공고문?(?=에|용)|채용용"
    r"|도움말|(?:사용|이용|작성|활용|검색|조회)?방법|사용법|작성법|법|기능|양식|서식|예시|예|샘플|견본|이걸|이것|이거|여기|도구|질문|문항"
    r"|신입|경력|신규|공무직|정규직|기간제|계약직|인턴|직원|(?:신입|신규|경력)?(?:사원|직원)|경력직|우리|저희|기관|회사|부서|팀"
    r"|근로자|노동자|(?:무기계약|비정규|임시|일용|파견|촉탁|위촉)직|임기제|시간제|단시간|체험형|채용형|(?:청년|체험형|채용형)인턴)"
    r"(?:에서|에는|에게|한테|에|의|을|를|은|는|이|가|로|으로|용|란|이란|도)?"
    r"|다른|다르게|새로|잘|제대로|쉽게|간단히|[을를은는이가의에]|수|거|거야|건가요?|뭘|처음|요령|(?:쓰|만드|작성하|시작하|사용하|이용하)는|(?:만들|쓰|작성하|사용하|추천받|알)고"
    r"|(?:만들|쓰|작성하|시작하|하)려(?:고|면|는데)|(?:써|만들어|작성해|붙여|넣어)야|(?:물어)?볼|하는데|해야|해요?|하나요|help|usage",
    re.IGNORECASE,
)
# How a paper or a term is asked about: 어떻게 만들어?, 초안 좀 써 줘, 꼭 들어가야 하는 항목, 무슨 뜻이야?
_WRITING_WORD_RE = re.compile(
    r"(?:작성|만들기|제작|준비|초안|항목|순서|절차|틀|템플릿|목차|구성|차이|뜻|의미|정의|개념|정도|도움|법)(?:을|를|은|는|이|가|의|에|도)?(?:요|야|이야|이에요|예요|인가요|이란|란)?"
    r"|(?:만들|쓰|써|적어|작성하|작성해|준비하|준비해|시작하|시작해|채우|채워|들어가|넣|고르|골라|구하|구해|도와|찾|봐)"
    r"(?:어|아)?(?:요|야|서|도|지|고|는|는지|는데|까|면|려면|려고|죠|줄|기)?"
    r"|보는|읽는|하나|꼭|뭐부터|무엇부터|먼저|어디서|어디에|언제|왜|혹시|지금|줄|거|란|이란|에는?|이랑|랑|하고"
    r"|[가-힣]{0,5}(?:요|니다|습니까)"
)
# 능력단위가 뭐야?, KSA란?, 수행준거 뜻: about the data itself, so no job is missing.
_NCS_TERM_RE = re.compile(
    r"(?<![0-9A-Za-z가-힣])(?:NCS\s?)?(?:능력단위\s?(?:요소|코드|번호)?|수행\s?준거|KSA|[대중소세]분류|분류\s?(?:체계|코드)|코드|(?:능력단위\s|직무\s|\d\s?)?수준)"
    r"(?:이랑|랑|하고|와|과|이란|란|이|가|은|는|의|을|를)?(?![0-9A-Za-z가-힣])",
    re.IGNORECASE,
)
_TERM_QUESTION_RE = re.compile(r"뭐|뭔|무엇|무슨|뜻|의미|정의|개념|차이|어디|어떻게|왜|(?:보|고르|찾|쓰|읽)는|란[?!.\s]*$")
_QUESTION_WORD_RE = re.compile(
    r"(?:뭐|뭔|무엇|무슨|어떤|어떻게|어디|언제|왜|몇)[가-힣]*|(?:뜻|의미|정의|개념|차이)[가-힣]*|[가-힣]{0,6}(?:줘요?|줄래요?|주세요|주십시오)"
    r"|있(?:어|어요|나|나요|는지|을까요?|습니까)|필요(?:해요?|한가요?|한데요?|합니다)|싶(?:어요?|은데요?|습니다)|[가-힣]{1,4}야\s?(?:해|하|돼|되)[가-힣]*"
    r"|(?:만들|쓰|써|작성하|고르|찾|보|봐)(?:어|아)?(?:야|는|려면|려고)|법"
)
_EVIDENCE_REQUEST_WORD_RE = re.compile(r"(?:자격증?|자격요건|직업기초능력|경력(?:개발)?경로)(?:을|를|은|는|이|가|의|란|이란)?")


def _job_words(text: str, *, also: re.Pattern[str] | None = None) -> list[str]:
    """What is left of a request once every word that only asks is gone: 직무기술서 양식 있어? -> []."""
    asking = [_ASKING_WORD_RE, _REQUEST_NOUN_RE, REQUEST_PREDICATE_RE, _REQUEST_ACTION_RE, _DOCUMENT_REQUEST_WORD_RE]
    asking.extend([also] if also else [])
    words = [word.strip("?!.,~:'\"") for word in _JOB_DOCUMENT_REQUEST_RE.sub(" ", text).split()]
    return [
        word
        for index, word in enumerate(words)
        if word and not any(
            # 교육 추천해줘 names no job; in 교육 담당자 교육 추천해줘 the first 교육 is the job.
            pattern.fullmatch(word) and not (pattern is also and re.match(r"담당|실무자|업무|직무|분야|쪽", "".join(words[index + 1 : index + 2])))
            for pattern in asking
        )
    ]


def names_no_job(query: Any, scenario: str) -> bool:
    """직무기술서 만들어줘, 신입사원 교육 추천해줘, 이걸로 뭐 할 수 있어?: nothing to look up yet."""
    text = without_requester(" ".join(str(query or "").split()))
    if not text or len(text) > _LOOKUP_REQUEST_MAX_CHARS or _NCS_OVERVIEW_RE.match(text):
        return False
    also = {TASK_TRAINING: TRAINING_REQUEST_WORD_RE, EVIDENCE_ANALYSIS: _EVIDENCE_REQUEST_WORD_RE}.get(scenario)
    if scenario == STRUCTURE_SEARCH:
        document = _JOB_DOCUMENT_REQUEST_RE.search(text)
        if document:
            also = _WRITING_WORD_RE
            # 인턴 채용 직무기술서: who is hired, not what for.
            text = _HIRED_FOR_RE.sub(r"\1", text[: document.start()].strip()) + " " + text[document.start() :]
        elif asks_about_ncs_terms(text):
            return True
    return not _job_words(text, also=also)


def _is_question(text: str) -> bool:
    return "?" in text or any(_QUESTION_WORD_RE.fullmatch(word.strip("?!.,~")) for word in text.split())


def asks_about_ncs_terms(query: Any) -> bool:
    """능력단위가 뭐야?, KSA란?, 능력단위코드는 어디서 봐?: a term of the data and no job."""
    text = " ".join(str(query or "").split())
    if not text or len(text) > _LOOKUP_REQUEST_MAX_CHARS or not _NCS_TERM_RE.search(text) or _NCS_OVERVIEW_RE.match(text):
        return False
    if not _TERM_QUESTION_RE.search(text):
        return False  # 분류체계 보여줘 asks for the list itself
    return not _job_words(_NCS_TERM_RE.sub(" ", text), also=_WRITING_WORD_RE)


def asks_without_a_job(query: Any) -> bool:
    """A question or request that names no job. 직무기술서 작성 stays a search: official text has those words."""
    text = without_requester(" ".join(str(query or "").split()))
    if " " not in text or not names_no_job(text, STRUCTURE_SEARCH):
        return False
    document = _JOB_DOCUMENT_REQUEST_RE.search(text)
    # 무기계약직 직무기술서 만들기 is a request too: it says for whom, and no text is about that.
    return _is_question(text) or bool(document and text[: document.start()].strip())


# NCS가 뭐야?, NCS 목록 보여줘: the search answers these with the classification list.
_NCS_OVERVIEW_RE = re.compile(
    r"(?:NCS|국가직무능력표준)(?:란|이란|이|가|을|를|은|는|의)?(?:\s(?:뭐|무엇|목록|전부|모두|전체|알려|보여|찾아|검색|조회|설명|좀)[가-힣]*)*[?!.\s]*$", re.IGNORECASE
)


_REQUESTER_PREFIX_RE = re.compile(r"^(?:우리|저희)\s*(?:기관|회사|부서|재단|공단|공사|학교|병원)?(?:의|에서|는)?\s+")
_REQUESTER_CLAUSE_END_RE = re.compile(
    r"(?:(?:인데|는데|은데|건데|라서)요?"
    r"|(?:담당자?|실무자|신입|초보|직원|사원|팀|부서|기관|회사|공무원|사람|년\s?차)(?:입니다|이에요|이?예요|에요)"
    r"|(?:일|근무|담당)(?:합니다|해요|하고\s?있(?:습니다|어요))|맡고\s?있(?:습니다|어요))[,.]?\s+(?=\S)"
)
# 채용 업무를 하는데 필요한 교육, 인사팀인데 교육팀으로 이동하려면: the clause is part of what is asked.
_CLAUSE_IS_ASKED_ABOUT_RE = re.compile(
    r"(?:필요|도움|쓰|쓸|사용|활용|요구|맞는|맞춰|적합|관련|다음|이제|앞으로|더|또|이직|승진)|.*(?:으로|로)\s?(?:이동|전환|옮기)"
)
# 교육 업무 담당인데 연간 계획 세우는 방법: what follows could belong to any job, so the clause names it.
_ANY_JOB_WORD_RE = re.compile(
    r"좋.*|(?:기본|기초|처음|중요한?|필수|주요|핵심|참고할?|공부|준비|흐름|개념|용어|순서|절차|항목|할일|차근차근|하나씩|순서대로|자세히|연간|월간|주간|분기|상반기|하반기|올해|내년|이번|계획서?|기획안?|수립|관리|운영|자료|서류|문서|보고서?|평가|점검|결과|목표|일정|방안|개선|부족|역량|능력)"
    r"(?:부터|을|를|은|는|이|가|의|에|도|한|할|하는)?"
)
# 인사팀인데 교육 추천해줘: the person's own job is the one meant.
_REQUESTER_COPULA_RE = re.compile(
    r"(?<=[가-힣])(?:(?:을|를)?(?:\s(?:처음|새로|이번에|갑자기))*\s?(?:맡게\s?(?:됐|되었)|맡았|하게\s?(?:됐|되었)|시작했)는데|(?:에|으로|로)?(?:\s(?:처음|새로|이번에|갑자기))*\s?(?:들어왔|왔|입사했|옮겼|발령\s?(?:났|받았)|배치\s?(?:됐|되었|받았))는데|에서\s?(?:일하|근무하)(?:고\s?있)?는데|(?:을|를)?\s?(?:맡고|담당하고|하고)\s?있는데|(?:을|를)?\s?(?:맡|담당하)는데"
    r"|인데|이라서|(?<=[당자입원팀차])(?:입니다|이에요|이?예요|에요))요?[,.]?(?=\s)"
)


# 신입인데, 급여를 맡게 됐는데, 총무팀에서 일하는데: who is asking. 좌석을 나누려는데, 달력에 적고 있는데: the work itself.
_SAYS_WHO_RE = re.compile(
    r"(?:(?:담당|실무|책임|관리|입사|근로|종사)자|담당|신입|초보|직원|사원|인턴|막내|서무|총괄|주무관|공무원|직장인|경력직?|계약직|정규직|공무직|기간제|초년생|대리|[가-힣]장|팀원?|부서|기관|회사|공단|공사|재단|센터|학교|병원|사람|처음"
    r"|(?:년|월|주)\s?차|개월|(?<!거래)(?<!접수)처|(?<![일장내외여전])부|(?<![결효성통경])과|(?<!회의)(?<!강의)(?<!사무)(?<!자료)(?<!휴게)(?<!교)실)(?:인데|이라서|라서|이라)요?[,.]?\s*$"
    r"|몰라서\s*$"
    r"|(?:맡게\s?(?:됐|되었)|맡았|맡고\s?있|하게\s?(?:됐|되었)|담당하(?:고\s?있)?|(?:근무|일)하(?:고\s?있)?|입사했|모르"
    r"|(?:으로|로|에)\s?(?:(?:새로|이번에|처음|갑자기|막|갓)\s)?(?:옮겼|(?:옮겨\s?)?왔|들어왔|오게\s?(?:됐|되었)|발령\s?(?:났|받았|됐)|배치\s?(?:됐|되었|받았))"
    r"|(?:업무|일)(?:을|를)\s?(?:(?:처음|새로)\s)?시작했)[는은]데요?[,.]?\s*$"
)
_NAMES_ITS_JOB_RE = re.compile(r"((?:\S+\s)?\S+)\s(?:직무\s?(?:기술|명세|소개|설명)서|면접\s?(?:질문|문항)|업무|직무|담당자?|실무자|능력\s?단위|직종|역량|KSA|수행\s?준거|지식|기술|자격증?|교육|훈련)(?![가-힣]{3})|((?:\S+\s)?(?!좀\s)\S+)\s(?:좀\s)?(?:알려|보여|찾아|설명|궁금)")
# 연결할 역량, 가까운 업무, 새로 맡긴 일: a verb or an adjective before the noun. 역할, 권한, 해운, 승진, 스케줄 are nouns.
_VERB_BEFORE_NOUN_RE = re.compile(
    r"[가-힣]*(?:(?<![역분관])할|(?<![권기제시무북상하])한|[된될는던낼낸쓸쓴힐힌]|적인|(?<![금수보])은|[시지]킬|[시지]킨|만들|만든|힘든|드문|나눌|나눈|살필|살핀|[가바][꿀꾼]|바[뀔뀐]|꾸[밀민]"
    r"|[다이겨]룰|[다이겨]룬|[갖낮맞늦]출|[갖낮맞늦]춘|[고마합바거놓미끼펼]칠|[고마합바거놓미끼펼]친|[내늘돌버빌살알올추흘울걸풀열팔물밀실잘갈]릴|[내느늘돌버빌살알올추흘걸풀열팔물밀실잘갈]린|[맡남옮챙생넘즐당매]길|[맡남옮챙생넘즐당매]긴"
    r"|[붙보높줄쌓모들직쓰섞꼬녹속]일|[붙보높줄쌓모들직쓰섞꼬녹속]인|[가따만던빠어아해라려져워]질|[가따빠어아해라려져워]진|[배채세키지비외끼띄싸로려쉬까벼도]울|[배채세키지비외끼띄싸로러거려쉬까벼도]운"
    r"|[고다부누모이바빠푸따오]른|[고부누모오]를|[해아어려겨워펴와][볼본줄준둘둔갈간]"
    r"|(?:찾|넣|받|맡|적|담|묶|뽑|얻|읽|맞|잡|좁|닫|놓|쌓|잇|짓|막|갚|깎|섞|엮|닦|겪|듬|물|들|잊|많|좋|같|짧|작|넓)을)"
    r"|[볼본줄준둘둔갈알뺄뺀댈댄걸건큰긴푼]"
)
# 총무 담당인데 무엇을 참고해야 할까요?: a question that names no work.
_NAMES_NO_WORK_RE = re.compile(
    _VERB_BEFORE_NOUN_RE.pattern + r"|[가-힣]{2,6}야|[가-힣]{0,4}(?:하|보|되|으|려|가|알|쓰|고르)면|[가-힣]{0,4}(?:할|될|볼|쓸|알|는|은|을|인)지|안|못|잘|좀|수|만한|이|그|저|이런|그런|이럴|저런"
    r"|(?:무엇|뭐|뭘|어디|어느|어떤|무슨|언제|얼마|몇)\S{0,4}|(?:비슷|적당|적절|적합|알맞|맞|좋|마땅|해당|관련|정확)(?:한|은|는|하는|되는|된)?"
    r"|(?:실무|심화|입문|초급|중급|고급|온라인|오프라인|무료|단기|장기|사내|외부|전문|신규|코드|번호|수준|감|식|부분|단위|기준|항목|조언|추천|부탁|도움|참고|참조|사례|예시|예|방식|방향|범위|근거|정보|이름|명칭|표현|말|답|쪽|곳|데|경우)"
    r"(?:으로|로|에서|에|을|를|이|가|은|는|의|도|부터|만|이라도)?"
    r"|세부|하위|상위|대표|전체|모든|여러|각|공식|정식|유사|동일|가장|제일|딱|바로|직접|추가|별도|나머지|일반|함께|같이|우선"
)


# 작년에 회계팀으로 옮긴 직원인데: when and how somebody came to the job.
_CAME_TO_THE_JOB_RE = re.compile(
    r"저는|제가|전|나는|내가|(?:이번|작년|올해|지난달|지난주|얼마\s?전|최근|어제|오늘|며칠\s?전)(?:에|부터)?|\d+\s?(?:년|개월|달|주)\S{0,3}|갑자기|처음|새로|지금|현재|아직|막|갓|잘|지|된|온"
    r"|(?:옮긴|옮겨|입사한|들어온|발령\s?받은|발령\s?난|배치\s?받은|배치된|근무하는|일하는|맡은|맡게|된지|지는)|얼마|며칠|전에|(?:공공)?기관|회사|(?:중소|대)?기업|공단|공사|재단|학교|병원"
    r"|[가-힣]{0,8}(?:입니다|이에요|예요|합니다|해요|습니다|어요)"
)


def _leaves_a_question(clause: str, rest: str) -> bool:
    """Whether the clause may go: it only tells who is asking, or the rest names a job by itself.

    우리 부서 업무분장표 만들 건데 총무 업무 알려줘 asks about 총무. 좌석을 나누려는데 무엇을 참고해야 할까요 asks about the seats.
    """
    who = _SAYS_WHO_RE.search(clause)
    told = [word for word in _job_words(clause[: who.start()] if who else clause) if not _CAME_TO_THE_JOB_RE.fullmatch(word)]
    if who or not re.search(r"(?:데|라서)요?[,.]?\s*$", clause):
        # 총무팀 신입인데 is about the person; 회의실 예약과 열쇠 대여를 담당하고 있는데 already says the work.
        if len(told) <= 2:
            return True
    elif re.search(r"인데요?[,.]?\s*$", clause):
        return False  # 채용 면접인데 평가표를 어떻게 만들까요?: the subject, which the rest does not repeat
    if len(told) > 4:
        return False  # this much is a description of the work, whatever the rest names
    for named in _NAMES_ITS_JOB_RE.finditer(rest):
        # 예산 관리 업무 is named by 예산, 채용 담당자 교육 by 채용. In 할 평가 업무 the word before only describes it.
        for word in reversed((named[1] or named[2]).split()):
            if _NAMES_NO_WORK_RE.fullmatch(word):
                break
            if _job_words(word, also=_WRITING_WORD_RE) and not _ANY_JOB_WORD_RE.fullmatch(word):
                return True
    return False


def without_requester(text: str) -> str:
    """'저는 인사팀 신입인데 급여 업무 알려주세요' -> '급여 업무 알려주세요': who is asking is not what is asked."""
    text = _REQUESTER_PREFIX_RE.sub("", text)
    if len(text) > _LOOKUP_REQUEST_MAX_CHARS or _extract_transition_terms(text):
        return text
    clauses = list(_REQUESTER_CLAUSE_END_RE.finditer(text))
    for index, clause in reversed(list(enumerate(clauses))):
        said, rest = text[clauses[index - 1].end() if index else 0 : clause.end()], text[clause.end() :]
        # 회계팀에서 근무하는데 자격증 뭐가 좋아? leaves no job of its own.
        how_to = request_subjects(rest)
        asked = any(
            not any(pattern.fullmatch(word) for pattern in (TRAINING_REQUEST_WORD_RE, _EVIDENCE_REQUEST_WORD_RE, _ANY_JOB_WORD_RE))
            for word in _job_words(how_to[-1] if how_to else rest, also=_WRITING_WORD_RE)
            if not _NEED_WORD_RE.fullmatch(word) and not _NAMES_NO_WORK_RE.fullmatch(word)
        )
        if asked and not _CLAUSE_IS_ASKED_ABOUT_RE.match(rest) and _leaves_a_question(said, rest):
            return rest
    return re.sub(r"^(?:(?:저는|제가|전|나는|내가|처음|새로|이번에)\s+)+", "", _REQUESTER_COPULA_RE.sub("", text)) if _REQUESTER_COPULA_RE.search(text) else text


_REQUESTER_ROLE_RE = re.compile(
    r"(?:담당(?:자|으로)?|실무자|책임자|총괄|팀(?:장|원)?|신입|초보|직원|사원|막내|서무)(?:으로|에서|에|로|입니다|이에요|이예요|예요|에요|이고요?|이라|임)?$"
)
_REQUESTER_FILLER_RE = re.compile(r"저는|제가|전|나는|내가|이번에|갑자기|처음|새로|옮겨|발령받아|배치받아|맡아|막|갓|올해|최근에?|현재|지금|쓰는데|작성하는데|만드는데")


def requester_job(text: Any) -> str:
    """'교육 담당으로 옮겨 왔는데 ...' -> '교육': what the clause without_requester drops says about the job."""
    text = " ".join(str(text or "").split())
    rest = without_requester(text)
    if rest == text or not text.endswith(rest):
        return ""
    said = _REQUESTER_COPULA_RE.sub("", text[: len(text) - len(rest)])
    jobs = (_REQUESTER_ROLE_RE.sub("", word) for word in _job_words(said) if not _REQUESTER_FILLER_RE.fullmatch(word))
    document = _JOB_DOCUMENT_REQUEST_RE.search(said)
    # 직무기술서를 처음 쓰는데 ... 어떻게 뽑아내면 될까요?: writing one is the job asked about.
    return " ".join(job for job in jobs if len(job) > 1) or (document.group().strip() if document else "")


_SEARCH_COMMAND_RE = re.compile(
    r"\s*(?:ncs\s+(?:search|lookup|find)|search|lookup|검색|조회|만들어|보여|찾아|알려)"
    r"(?:\s?(?:해\s?주세요|해\s?줘|주세요|줘))?[.!?\s]*$",
    re.IGNORECASE,
)


_UNIT_LOOKUP_RE = re.compile(
    r"\s*(?:관련\s*|관련된\s*)?(?:NCS\s*)?능력단위(?:를|을)?\s*(?:코드(?:를|을)?\s*)?"
    r"(?:검색|조회|찾|알려|보여|목록)[^\s.!?]{0,6}(?:\s(?:해\s?주세요|해\s?줘|주세요|줘|싶어요|싶어))?[.!?\s]*$",
    re.IGNORECASE,
)


# The search reads up to four words as a name and more as a description, which it cuts better than the router can.
_DESCRIPTION_MIN_WORDS = 4


def _structure_search_query(query: str) -> str:
    """Keep the job words of a lookup and drop only what asks for the lookup.

    The general noise list also removes 교육 and 훈련, which are part of unit
    names such as 교육훈련운영.
    """
    text = " ".join(str(query or "").split())
    if len(text) > _LOOKUP_REQUEST_MAX_CHARS:
        return _strip_route_noise(query) or query
    document = _JOB_DOCUMENT_REQUEST_RE.search(text)
    if document and len(_job_words(text[document.end() :], also=_WRITING_WORD_RE)) > _DESCRIPTION_MIN_WORDS:
        # 총무 직무기술서에 공용차 교체 시기를 판단하고 처분하는 업무도 넣으려는데 ...: more than the document is described.
        return text
    if document:
        subject = text[: document.start()].strip()
        while True:
            shorter = _JOB_TITLE_SUFFIX_RE.sub("", subject).strip()
            if shorter == subject or len(shorter) < 2:
                break
            subject = shorter
        # '우리 기관 인사팀 신입 직원', '채용 담당자가 볼': the job comes first, who reads or fills it follows.
        subject = _HIRED_FOR_RE.sub(r"\1", subject)
        subjects = request_subjects(f"{subject} 직무기술서", also=_DOCUMENT_REQUEST_WORD_RE)
        subject = _REQUESTER_PREFIX_RE.sub("", subjects[-1] if subjects else subject)
        words = subject.split()
        # 장애인 채용 담당자, 사무직 채용 업무: whoever does the recruiting has 채용 for a job.
        recruiter = re.search(r"채용\s?(?:담당|실무|업무|직무)", text[: document.start()])
        if len(words) > 1 and _RECRUITING_WORD_RE.fullmatch(words[-1]) and not recruiter:
            hired = _job_words(" ".join(words[:-1]))
            if hired and not any(_RECRUITING_KIND_RE.fullmatch(word) for word in hired):
                subject = " ".join(hired)
        if len(subject) < 2 or not _job_words(subject):
            # 직무기술서 만들어줘, 총무 담당자용
            subject = " ".join(_job_words(text[document.end() :], also=_WRITING_WORD_RE)[:4])
        if len(subject) >= 2:
            return subject
    lookup = _UNIT_LOOKUP_RE.search(text)
    if lookup and len(text[: lookup.start()].strip()) >= 2:
        return text[: lookup.start()].strip()
    how_to = _HOW_TO_RE.search(text)
    if how_to and how_to.start() >= 2:
        return text[: how_to.start()]
    # 교육훈련 계획 수립 is one task; the noise list would leave 계획 수립.
    if re.search(r"(?<![가-힣])(?:교육훈련|(?:교육|훈련)과정|교육|훈련|이동|전환)\s(?!추천|검색|조회|알려|보여|찾아|과정|좀|뭐|어떤)[가-힣]", text):
        shorter = _SEARCH_COMMAND_RE.sub("", text).strip()
        ways = request_subjects(shorter) if _WAY_WORD_RE.fullmatch(shorter.split()[-1] if shorter else "") else []
        return (ways[-1] if ways else shorter) or text
    if re.search(r"전환|이동", text) or (_SEARCH_COMMAND_RE.search(text) and re.search(r"교육|훈련", text)):
        shorter = _SEARCH_COMMAND_RE.sub("", text).strip()
        if len(shorter) >= 2:
            return shorter
    stripped = _strip_route_noise(text)
    subject = "" if _job_words(stripped, also=_NEED_WORD_RE) else " ".join(request_subjects(text)[-1:])
    # 교육훈련 뭐부터 봐야 해?: the noise list took the job itself.
    return subject if _job_words(subject) else stripped or text


_ROUTE_NOISE_ENGLISH = (
    "training course recommendation|course recommendation|training course|recommend|ncs search|ncs lookup|ncs find"
    "|education system|training system|curriculum|roadmap|release readiness|training|course|search|lookup|find"
)
_ROUTE_NOISE_KOREAN = (
    "(?:훈련과정|교육과정|과정) 추천|교육훈련체계|교육체계|훈련체계|교육훈련|훈련과정|교육과정|추천|검색|조회|훈련|교육"
    "|릴리스 준비도|출시 준비도|전환|이동"
)
# Whole words only: 교육훈련운영, 인력이동관리, 직무전환 and research are names, not request words.
_ROUTE_NOISE_RE = re.compile(
    rf"(?<![0-9a-z가-힣])(?:(?:{_ROUTE_NOISE_ENGLISH})(?![0-9a-z])"
    rf"|(?!(?:교육훈련|교육|훈련)(?:\s?(?:운영|관리|행정|기획|개발|평가|지원|상담|설계))?\s?(?:담당|실무자|업무|직무|분야|쪽))(?:{_ROUTE_NOISE_KOREAN})(?:을|를|은|는|이|가|의|에|으로|로|하는|하기|할)?(?:\s?해\s?(?:줘요?|주세요|주십시오))?(?![0-9a-z가-힣])"
    r"|검증용으로|(?<![0-9a-z가-힣])[가-힣]{0,6}\s?(?:줘요?|주세요|주십시오)(?![0-9a-z가-힣]))",
    re.IGNORECASE,
)


def _strip_route_noise(query: str) -> str:
    return " ".join(_ROUTE_NOISE_RE.sub(" ", str(query or "")).split()).strip()
