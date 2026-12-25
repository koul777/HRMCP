from __future__ import annotations

import argparse
import ipaddress
import inspect
import json
import os
import re
import sqlite3
import threading
import unicodedata
import time
from functools import wraps
from importlib.metadata import PackageNotFoundError, version as package_version

if __package__ in {None, ""}:  # pragma: no cover - direct script support
    import sys
    from pathlib import Path

    sys.path.append(str(Path(__file__).resolve().parents[1]))

from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Callable

import mcp.server.fastmcp.utilities.func_metadata as fastmcp_func_metadata
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import TextContent
from pydantic import Field, ValidationError
from starlette.responses import JSONResponse

from ncs_mcp.config import load_settings
from ncs_mcp.classification_identity import unit_classification_join
from ncs_mcp.compact_postings import (
    concept_criteria_ids,
    has_compact_criteria_postings,
    has_compact_ontology_postings,
    ontology_relation_rows,
    sqlite_object_exists,
)
from ncs_mcp.career_path import (
    career_path_summary as ncs_career_path_summary,
    import_career_paths_csv as ncs_import_career_paths_csv,
)
from ncs_mcp.db import (
    clamp_limit,
    connect,
    initialize_database,
    normalize_concept_key,
    now_utc,
    recommend_task_transitions as db_recommend_task_transitions,
    row_to_dict,
    rows_to_dicts,
)
from ncs_mcp.error_codes import error_metadata
from ncs_mcp.helpers import DISCLAIMER, mask_sensitive_payload, not_found_response
from ncs_mcp.job_base_api import (
    count_job_base_links as job_base_count_links,
    fetch_job_base_page as job_base_fetch_page,
    search_job_base_links as job_base_search_links,
)
from ncs_mcp.ontology import MVP_JOB_NAME, MVP_MAJOR_CODE, ONTOLOGY_SCHEMA, query_sqf_duties, sqf_summary
from ncs_mcp.qualification_api import (
    fetch_qualification_page as qualification_fetch_page,
    qualification_error_report as qualification_cached_error_report,
    qualification_summary as qualification_cached_summary,
    retry_qualification_error_units as qualification_retry_error_units,
    search_qualification_links as qualification_search_links,
)
from ncs_mcp.contracts import PLAN_NCS_EDUCATION_PATH_TOOL, QUERY_ROUTE_SCHEMA
from ncs_mcp.query_router import (
    CONTEXT_ROUTE_FINGERPRINT_VERSION,
    EVIDENCE_ANALYSIS,
    NCS_SEARCH_CONTEXT_SCHEMA,
    STRUCTURE_SEARCH,
    TASK_TRAINING,
    aihr_plan_route_evidence,
    asks_about_ncs_terms,
    asks_without_a_job,
    names_no_job,
    normalize_search_context_inputs,
    REQUEST_PREDICATE_RE,
    TRAINING_REQUEST_WORD_RE,
    request_subjects,
    without_requester,
    route_fingerprint_for_payload,
    route_ncs_query,
    strip_job_need_competency_tail,
    job_need_subject_matches_extracted_scope,
)
from ncs_mcp.review_safety import (
    REVIEW_PACKET_EXTENSIONS,
    normalize_source_decision_packet_ref,
    resolve_repo_reports_artifact,
    review_packet_sha256 as shared_review_packet_sha256,
)
from ncs_mcp.runtime_readiness import (
    READINESS_CORE_TABLES,
    READINESS_EXTRA_TABLES_ENV,
    READINESS_PUBLIC_TOOL_TABLES,
    database_readiness_metadata as shared_database_readiness_metadata,
    runtime_health_metadata as shared_runtime_health_metadata,
)
from ncs_mcp.server_legacy_facade import search_ncs_reference_chunks_payload as legacy_search_ncs_reference_chunks_payload
from ncs_mcp.server_legacy_wrappers import (
    build_legacy_operation_handlers,
    build_read_only_legacy_handlers,
)
from ncs_mcp.training_recommendation import (
    DEFAULT_COURSE_LINK_LIMIT,
    build_training_course_ontology_links as training_build_course_links,
    compact_ncs_education_plan_response as training_compact_education_plan_response,
    compact_training_task_response as training_compact_task_response,
    compact_training_transition_response as training_compact_transition_response,
    count_training_courses as training_count_courses,
    get_training_course as training_get_course,
    recommend_training_for_task as training_recommend_for_task,
    recommend_training_transition as training_recommend_transition,
    resolve_ncs_query_scope as training_resolve_ncs_query_scope,
    search_training_courses as training_search_courses,
    _split_training_methods as split_training_methods,
)
from ncs_mcp import tool_registry


_BUILD_IDENTIFIER_RE = re.compile(r"[^0-9A-Za-z.-]+")


def _package_release_version() -> str:
    try:
        return package_version("ncs-mcp")
    except PackageNotFoundError:  # pragma: no cover - direct source execution
        from ncs_mcp import __version__

        return __version__


def _compact_snapshot_identifier() -> str | None:
    manifest_path = (
        Path(__file__).resolve().parents[2]
        / "api"
        / "ncs_ontology_compact.manifest.json"
    )
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    digest = str(payload.get("sqlite_sha256") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", digest):
        return digest[:12]
    return None


def resolve_mcp_server_version() -> str:
    """Return a client-visible release identifier for initialize responses."""

    release = _package_release_version()
    candidates = (
        ("git", os.getenv("NCS_MCP_BUILD_ID")),
        ("git", os.getenv("VERCEL_GIT_COMMIT_SHA")),
        ("deploy", os.getenv("VERCEL_DEPLOYMENT_ID")),
    )
    for label, raw_value in candidates:
        value = _BUILD_IDENTIFIER_RE.sub("-", (raw_value or "").strip()).strip(".-")
        if value:
            return f"{release}+{label}.{value[:64]}"
    snapshot_id = _compact_snapshot_identifier()
    if snapshot_id:
        return f"{release}+snapshot.{snapshot_id}"
    return f"{release}+source.local"


MCP_SERVER_VERSION = resolve_mcp_server_version()


MCP_INSTRUCTIONS = """
HRMCP는 국가직무능력표준(NCS)의 분류, 능력단위, 능력단위요소, 수행준거,
지식·기술·태도(KSA), 훈련과정과 온톨로지 근거를 조회하는 읽기 중심 서버입니다.
- 업무에 맞는 능력단위, 분류 목록, 수행준거 문장 찾기: ncs_search
- 능력단위코드 하나의 요소, 수행준거, KSA: ncs_unit_detail
- 업무나 능력단위에 맞는 교육 추천: recommend_training_for_task
- 과정 이름으로 훈련과정 찾기, 과정 ID 조회: ncs_training
- 자격증, 경력개발경로, 직업기초능력: ncs_analysis의 mode
- 위에서 고를 수 없을 때만 ncs_discover_tools를 부릅니다.
결과는 HR 담당자가 검토할 초안과 근거이며 공식 NCS 정의, 자격 인정 또는 채용 판정이 아닙니다.
""".strip()


_ARGUMENT_TYPE_GUIDES = {
    "missing": "꼭 넣어야 하는 값입니다.",
    "string_type": "글자로 넣으세요.",
    "string_too_long": "{max_length}자까지 넣을 수 있습니다.",
    "int_type": "정수로 넣으세요.",
    "int_parsing": "정수로 넣으세요.",
    "int_from_float": "정수로 넣으세요.",
    "float_type": "숫자로 넣으세요.",
    "float_parsing": "숫자로 넣으세요.",
    "bool_type": "true나 false로 넣으세요.",
    "bool_parsing": "true나 false로 넣으세요.",
    "list_type": '["값1", "값2"]처럼 목록으로 넣으세요.',
    "dict_type": '{{"major_code": "02"}}처럼 항목과 값을 짝지어 넣으세요.',
}


def _argument_problems(error: ValidationError) -> str:
    """The arguments a tool could not read, in the words of a person filling them in."""
    lines = []
    for item in error.errors(include_url=False)[:5]:
        guide = _ARGUMENT_TYPE_GUIDES.get(item["type"])
        guide = guide.format(**item.get("ctx") or {}) if guide else _echo_input(item["msg"])
        given = "" if item["type"] == "missing" else f" 받은 값: {_echo_input(item['input'], max_chars=40)}"
        lines.append(f"- {_echo_input('.'.join(map(str, item['loc'])))}: {guide}{given}")
    return "\n".join(["입력값을 읽지 못해 실행하지 않았습니다.", *lines])


def _numbers_as_text(arguments: dict[str, Any], error: ValidationError) -> dict[str, Any] | None:
    """The same arguments with 2 as "2", when a number in place of text is all that is wrong."""
    fixed = dict(arguments)
    for item in error.errors(include_url=False):
        value = item["input"]
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if item["type"] != "string_type" or len(item["loc"]) != 1 or type(value) is not int:
            return None
        fixed[str(item["loc"][0])] = str(value)
    return fixed


class _NcsFastMCP(FastMCP):
    """FastMCP drops argument names a tool does not have; say so instead of looking obeyed."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            result = await super().call_tool(name, arguments)
        except ToolError as error:
            problem = error.__cause__
            if not isinstance(problem, ValidationError):
                raise
            fixed = _numbers_as_text(arguments, problem)
            if fixed is None:
                raise ToolError(_argument_problems(problem)) from problem
            result = await super().call_tool(name, fixed)
        tool = self._tool_manager.get_tool(name)
        accepted = list(tool.fn_metadata.arg_model.model_fields) if tool else []
        unused = [str(key) for key in arguments or {} if key not in accepted]
        content = result[0] if isinstance(result, tuple) else result
        if accepted and unused and isinstance(content, list) and content and isinstance(content[0], TextContent):
            notice = (
                f"이 도구에 없는 인자라 쓰지 않았습니다: {_echo_input(', '.join(unused))}. "
                f"쓸 수 있는 인자: {', '.join(accepted)}"
            )
            content[0] = content[0].model_copy(update={"text": f"{notice}\n\n{content[0].text}"})
        return result


mcp = _NcsFastMCP("ncs-mcp", instructions=MCP_INSTRUCTIONS)
# FastMCP 1.26 does not expose the low-level server's version parameter.  Set
# its public initialization field explicitly so clients can distinguish code
# and snapshot deployments without changing any endpoint or tool contract.
mcp._mcp_server.version = MCP_SERVER_VERSION

CURRENT_TRANSPORT = "stdio"
PUBLIC_UNIT_DETAIL_MAX_CHARS = 7_200
PUBLIC_UNIT_ELEMENT_FIELDS = (
    "element_id",
    "element_no",
    "element_code",
    "element_name",
    "element_level",
)
PUBLIC_CRITERIA_FIELDS = ("criteria_id", "criteria_no", "text")
PUBLIC_KSA_FIELDS = ("ksa_id", "ksa_type", "ksa_no", "text")
PUBLIC_JOB_BASE_LINK_LIMIT = 3
PUBLIC_JOB_BASE_LINK_FIELDS = (
    "unit_code",
    "unit_name",
    "competency_name",
    "factor_name",
    "link_method",
    "confidence_score",
)
PUBLIC_SOURCE_FOOTER = "출처: 한국산업인력공단 NCS (공공데이터포털). 표준 원문: ncs.go.kr"
PUBLIC_UNIT_DETAIL_INCLUDES = ("elements", "criteria", "ksa", "training", "qualification")
# Clients of ncs_unit_detail read only the markdown. Most units fit the first
# budget in full; larger ones fall back to a preview that names the focused call
# (criteria-only or ksa-only), which uses the second budget.
UNIT_DETAIL_FULL_MARKDOWN_CHARS = 6_000
# Clients cannot reach rows that a list leaves out, so lists show every returned
# row up to this many instead of a fixed five.
PUBLIC_LIST_MAX_ROWS = 20
PUBLIC_ANALYSIS_MAX_ROWS = 50
PUBLIC_UNIT_QUALIFICATION_ROWS = 5
TRAINING_DETAIL_MARKDOWN_CHARS = 3_000
PUBLIC_LIST_MAX_CLASSIFICATIONS = 40
UNIT_DETAIL_FOCUSED_MARKDOWN_CHARS = 16_000
_RENDERED_MARKDOWN_ATTR = "_mcp_markdown"
_RENDER_SOURCE_ATTR = "_mcp_render_source"
_GOLD_MCP_FACADE: Any | None = None
_GOLD_MCP_FACADE_LOCK = threading.Lock()


def _get_gold_mcp_facade():
    """Return the process-local optional Gold facade without eager I/O."""

    global _GOLD_MCP_FACADE
    if _GOLD_MCP_FACADE is not None:
        return _GOLD_MCP_FACADE
    with _GOLD_MCP_FACADE_LOCK:
        if _GOLD_MCP_FACADE is None:
            # Keep Neo4j, torch, and sentence-transformers out of the default
            # SQLite/Vercel import path.  The facade itself stays lazy.
            from ncs_mcp.gold_mcp import GoldMCPFacade

            _GOLD_MCP_FACADE = GoldMCPFacade()
    return _GOLD_MCP_FACADE


class RenderedToolPayload(dict[str, Any]):
    """Dict payload that also carries wire-only markdown for MCP text content."""

    def __init__(
        self,
        *args: Any,
        markdown: str | None = None,
        render_source: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        setattr(self, _RENDERED_MARKDOWN_ATTR, markdown)
        # Untrimmed rows for the markdown renderer; never part of the JSON payload.
        setattr(self, _RENDER_SOURCE_ATTR, render_source)


def _payload_markdown(result: Any) -> str | None:
    return getattr(result, _RENDERED_MARKDOWN_ATTR, None)


def _content_text_from_payload(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    content = result.get("content")
    if not isinstance(content, list):
        return None
    text_parts = [
        str(item.get("text", "")).strip()
        for item in content
        if isinstance(item, dict) and item.get("type") == "text"
    ]
    joined = "\n\n".join(part for part in text_parts if part)
    return joined or None


_CURRENT_FASTMCP_CONVERT_TO_CONTENT = fastmcp_func_metadata._convert_to_content
_ORIGINAL_FASTMCP_CONVERT_TO_CONTENT = getattr(
    _CURRENT_FASTMCP_CONVERT_TO_CONTENT,
    "_ncs_mcp_original_converter",
    _CURRENT_FASTMCP_CONVERT_TO_CONTENT,
)


def _convert_to_content_with_markdown(result: Any):
    markdown = _payload_markdown(result)
    if markdown:
        return [TextContent(type="text", text=markdown)]
    return _ORIGINAL_FASTMCP_CONVERT_TO_CONTENT(result)


setattr(
    _convert_to_content_with_markdown,
    "_ncs_mcp_original_converter",
    _ORIGINAL_FASTMCP_CONVERT_TO_CONTENT,
)
fastmcp_func_metadata._convert_to_content = _convert_to_content_with_markdown

_RECOMMENDATION_LIMITER_LOCK = threading.Lock()
_RECOMMENDATION_LIMITERS: dict[int, threading.BoundedSemaphore] = {}


def _recommendation_limiter(limit: int) -> threading.BoundedSemaphore:
    with _RECOMMENDATION_LIMITER_LOCK:
        return _RECOMMENDATION_LIMITERS.setdefault(
            limit, threading.BoundedSemaphore(limit)
        )


@contextmanager
def recommendation_capacity_slot():
    settings = load_settings()
    limit = max(
        1,
        min(32, int(getattr(settings, "max_concurrent_recommendations", 2))),
    )
    timeout = max(
        0.1,
        min(
            300.0,
            float(getattr(settings, "recommendation_queue_timeout_seconds", 30.0)),
        ),
    )
    limiter = _recommendation_limiter(limit)
    started = time.monotonic()
    acquired = limiter.acquire(timeout=timeout)
    slot = {
        "acquired": acquired,
        "limit": limit,
        "queue_timeout_seconds": timeout,
        "queue_wait_ms": round((time.monotonic() - started) * 1000, 3),
    }
    try:
        yield slot
    finally:
        if acquired:
            limiter.release()


def recommendation_capacity_error(slot: dict[str, Any]) -> dict[str, Any]:
    response = error_response(
        "service_busy",
        message="Recommendation capacity is busy. Retry after a short delay.",
        retry_after_seconds=1,
        capacity=slot,
    )
    response["capacity"] = slot
    return response


def recommendation_execution_error(
    tool_name: str,
    exc: Exception,
    capacity: dict[str, Any] | None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "tool_name": tool_name,
        "message": "Recommendation workflow failed during execution.",
        "exception_type": type(exc).__name__,
    }
    if capacity is not None:
        fields["capacity"] = capacity
    response = error_response("tool_execution_failed", **fields)
    if capacity is not None:
        response["capacity"] = capacity
    return response


def execute_capacity_bound_recommendation(
    tool_name: str,
    operation: Callable[[Any], dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any] | None]:
    capacity: dict[str, Any] = {
        "acquired": False,
        "status": "capacity_not_initialized",
    }
    try:
        with recommendation_capacity_slot() as capacity:
            if not capacity["acquired"]:
                return None, capacity, recommendation_capacity_error(capacity)
            with open_recommendation_db() as conn:
                return operation(conn), capacity, None
    except Exception as exc:
        return None, capacity, recommendation_execution_error(
            tool_name,
            exc,
            capacity,
        )


@mcp.custom_route("/health", methods=["GET"], include_in_schema=False)
async def health_check(_request: Any) -> JSONResponse:
    surface = current_mcp_tool_surface()
    runtime = runtime_health_metadata()
    transport = current_transport_metadata()
    return JSONResponse(
        {
            "status": (
                "ok"
                if runtime["database"]["ready"]
                and runtime["database"].get("public_tools_ready", False)
                else "degraded"
            ),
            "name": "ncs-mcp",
            "transport": transport["transport"],
            "endpoint": transport["endpoint"],
            "tools": {
                "exposed": len(surface["all_tools"]),
                "user": len(surface["user_tools"]),
                "operator": len(surface["operator_tools"]),
                "legacy_present": len(surface["legacy_tools_present"]),
                "unexpected": len(surface["unexpected_tools"]),
            },
            "runtime": runtime,
        }
    )


@mcp.custom_route("/ready", methods=["GET"], include_in_schema=False)
async def readiness_check(_request: Any) -> JSONResponse:
    runtime = runtime_health_metadata()
    ready = bool(runtime["database"]["ready"])
    return JSONResponse(
        {
            "status": "ready" if ready else "not_ready",
            "name": "ncs-mcp",
            "runtime": runtime,
        },
        status_code=200 if ready else 503,
    )


def db():
    """Open the prepared serving snapshot; only Builder may initialize or write it."""
    settings = load_settings()
    return connect(settings.db_path, read_only=True)


def runtime_health_metadata() -> dict[str, Any]:
    return shared_runtime_health_metadata()


def current_transport_metadata() -> dict[str, str | None]:
    if CURRENT_TRANSPORT == "streamable-http":
        endpoint = mcp.settings.streamable_http_path
    elif CURRENT_TRANSPORT == "sse":
        endpoint = mcp.settings.sse_path
    else:
        endpoint = None
    return {"transport": CURRENT_TRANSPORT, "endpoint": endpoint}


def database_readiness_metadata(db_path) -> dict[str, Any]:
    return shared_database_readiness_metadata(db_path)


@contextmanager
def open_recommendation_db():
    """Serve recommendations from a prepared database without initializing it."""
    settings = load_settings()
    conn = connect(settings.db_path, read_only=True)
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def open_db():
    conn = db()
    try:
        yield conn
    finally:
        conn.close()


def text_value(raw: str | None, refined: str | None, version: str) -> str | dict[str, str | None]:
    if version == "both":
        return {"raw": raw, "refined": refined}
    if version == "refined":
        return refined or raw or ""
    return raw or ""


def _display_element_level(value: Any) -> Any:
    """Render upstream zero placeholders as an explicit missing value."""
    if value is None or str(value).strip() in {"", "0"}:
        return "-"
    return value


def like_filter(clauses: list[str], params: list[Any], column: str, value: str | None) -> None:
    if value:
        clauses.append(f"{column} LIKE ?")
        params.append(f"%{value}%")


def exact_filter(clauses: list[str], params: list[Any], column: str, value: str | None) -> None:
    if value:
        clauses.append(f"{column} = ?")
        params.append(value)


# Characters nobody sees: they reorder or hide the text around them, or end it early.
_UNSEEN_CHARACTERS_RE = re.compile(
    "[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb\U000e0000-\U000e007f]"
)


def _clean_markdown_text(value: Any) -> str:
    text = _UNSEEN_CHARACTERS_RE.sub("", "" if value is None else str(value))
    return re.sub(r"\s+", " ", text).strip()


def _markdown_cell(value: Any) -> str:
    text = _clean_markdown_text(value)
    if not text:
        return "-"
    return text.replace("|", "\\|")


def _short_markdown_text(value: Any, *, max_chars: int = 40) -> str:
    text = _clean_markdown_text(value)
    if len(text) <= max_chars:
        return text
    return f"{text[: max_chars - 1]}…"


def _echo_input(value: Any, *, max_chars: int = 80) -> str:
    """Repeat a caller's value on one line so it cannot pass for our own headings or links."""
    text = _PERSONAL_NUMBER.sub(_PERSONAL_NUMBER_MASK, _clean_markdown_text(value))
    return _short_markdown_text(text, max_chars=max_chars).translate(_ECHO_INPUT_TABLE)


# Resident registration and mobile numbers, only as written with hyphens: 0101020108 is a unit number.
_PERSONAL_NUMBER = re.compile(r"(?<![\d-])(?:\d{6}-[1-8]\d{6}|01[016-9]-\d{3,4}-\d{4})(?![\d-])")
_PERSONAL_NUMBER_MASK = "(개인정보 번호 가림)"
_ECHO_INPUT_TABLE = str.maketrans({"[": "［", "]": "］", "`": "'", "<": "＜", ">": "＞"})


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_markdown_cell(cell) for cell in row) + " |")
    return "\n".join(lines)


def _returned_total_line(total_count: int | None, returned_count: int | None = None) -> str | None:
    if total_count is None and returned_count is None:
        return None
    if total_count is None:
        total_count = returned_count
    if returned_count is None:
        returned_count = total_count
    return f"{int(total_count)}건 중 {int(returned_count)}건 표시"


def _markdown_footer_lines(audit: dict[str, Any] | None) -> list[str]:
    generated_at = audit.get("generated_at") if isinstance(audit, dict) else None
    lines = [""]
    if generated_at:
        lines.append(f"audit.generated_at: `{generated_at}`")
    lines.append(PUBLIC_SOURCE_FOOTER)
    return lines


def _append_markdown_footer(lines: list[str], audit: dict[str, Any] | None) -> str:
    lines.extend(_markdown_footer_lines(audit))
    return "\n".join(line for line in lines if line is not None)


MAX_PUBLIC_NEXT_ACTIONS = 3


_DISCOVER_ACTION_PARAMS = {
    "ncs_search": ("query", "classification_filter", "job_scope"),
    "ncs_analysis": ("mode", "query"),
    "recommend_training_for_task": ("query",),
}


def _next_action(tool: str, purpose: str, **arguments: Any) -> dict[str, Any]:
    return {"tool": tool, "arguments": arguments, "purpose": purpose}


def _search_result_unit_codes(rows: Any) -> list[str]:
    codes: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        path = row.get("path") if isinstance(row.get("path"), dict) else {}
        code = row.get("id") if row.get("type") == "unit" else path.get("unit_code")
        if isinstance(code, str) and code and code not in codes:
            codes.append(code)
    return codes


_FORM_REQUEST_RE = re.compile(r"(?:양식|서식|예시|샘플|템플릿)$")


def _searched_words(result: dict[str, Any]) -> str | None:
    """The words the units were searched with, when they are not simply the query."""
    unit_terms = result.get("unit_query_terms") or {}
    words = str(result.get("unit_query") or result.get("normalized_query") or "").split()
    if unit_terms.get("terms") and len(words) <= 4:
        searched = [str(unit_terms["resolved_from"].get(word, word)) for word in words]
    else:
        searched = [str(term) for term in unit_terms.get("terms") or [" ".join(words)]]
    asked = _clean_markdown_text(result.get("query")).casefold()
    if not any(searched) or " ".join(searched).casefold() == asked:
        return None
    return _echo_input(", ".join(searched[:8]))


def _named_classification(result: dict[str, Any]) -> dict[str, Any] | None:
    """The 세분류 the query names (인사, 노무관리), when a unit of it was found."""
    resolved = (result.get("unit_query_terms") or {}).get("resolved_from") or {}
    words = str(result.get("normalized_query") or "").split()
    subject = re.sub(r"\W", "", "".join(str(resolved.get(word, word)) for word in words)).casefold()
    # 인사업무 and 인사담당자 are the 세분류 인사 too.
    subjects = {subject, re.sub(r"(?:업무|직무|담당자?|실무자?|부서|팀)+$", "", subject)} - {""}
    for row in result.get("results") or []:
        path = row.get("path") if isinstance(row, dict) and row.get("type") == "unit" else None
        name = (path.get("sub") or path.get("sub_name")) if isinstance(path, dict) else None
        code = str(row.get("id") or "") if name else ""
        if re.fullmatch(r"\d{10}(?:_\w+)?", code) and re.sub(r"\W", "", str(name)).casefold() in subjects:
            levels = ("major_code", "middle_code", "small_code", "sub_code")
            return {"name": name, "codes": {level: code[2 * i: 2 * i + 2] for i, level in enumerate(levels)}}
    return None


def _search_retry_scope(arguments: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The hard scope of a search, so a suggested retry cannot widen it."""
    scope: dict[str, Any] = {}
    effective_filter = result.get("classification_filter") or arguments.get("classification_filter")
    if isinstance(effective_filter, dict) and effective_filter:
        scope["classification_filter"] = effective_filter
    for key in ("job_scope", "context_text"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            scope[key] = value
    return scope


def _missing_unit_actions(tool_name: str, error: dict[str, Any], typed: str) -> list[dict[str, Any]]:
    """Where a unit code without a result leads; never back to a lookup of the same code."""
    if error.get("outside_classification"):
        return [_next_action(tool_name, "분류 없이 이 능력단위로 추천 받기", unit_code=error["registered_unit_code"])]
    if error.get("registered_unit_code"):
        return [_next_action("ncs_unit_detail", "능력단위요소·수행준거·KSA 확인", unit_code=error["registered_unit_code"])]
    versions = error.get("unit_code_candidates") or []
    if versions:
        retry = tool_name if tool_name == "recommend_training_for_task" else "ncs_unit_detail"
        return [_next_action(retry, "등록된 버전으로 조회", unit_code=code) for code in versions]
    classification = error.get("unit_classification")
    if classification:
        return [
            _next_action(
                "ncs_search", f"세분류 '{classification['name']}'의 능력단위 모두 보기", query="",
                classification_filter=classification["codes"],
            )
        ]
    if re.fullmatch(r"\d{4,}(?:_\w*)?", typed):
        return [_next_action("ncs_search", "분류 목록에서 코드와 이름 확인", query="")]
    return [_next_action("ncs_search", "이름이나 업무 표현으로 능력단위 찾기", query=typed, scope="unit")] if typed else []


def _public_next_actions(
    tool_name: str,
    arguments: dict[str, Any],
    result: dict[str, Any],
) -> list[dict[str, Any]]:
    """Suggest up to three follow-up calls so weaker tool-calling models keep chaining.

    Every suggestion names a public tool and only parameters that tool accepts
    (checked by scripts/mcp_surface_gate.py).
    """
    error = result.get("error") if isinstance(result.get("error"), dict) else {}
    ok = result.get("ok", True) is not False and not error
    actions: list[dict[str, Any]] = []
    if tool_name == "ncs_search":
        query = _clean_markdown_text(arguments.get("query"))
        classifications = result.get("classifications")
        if ok and isinstance(classifications, list) and classifications:
            units = result.get("units")
            if units:
                actions = [
                    _next_action("ncs_unit_detail", "능력단위요소·수행준거·KSA 확인", unit_code=units[0]["unit_code"])
                ]
            else:
                codes = {
                    key: classifications[0][key]
                    for key in ("major_code", "middle_code", "small_code", "sub_code") if classifications[0].get(key)
                }
                if codes:
                    actions = [
                        _next_action("ncs_search", "세분류 하나의 능력단위 모두 보기", query="", classification_filter=codes)
                    ]
        elif ok:
            codes = _search_result_unit_codes(result.get("results"))
            whole = _named_classification(result)
            actions = [
                _next_action("ncs_unit_detail", "능력단위요소·수행준거·KSA 확인", unit_code=code)
                for code in codes[: 1 if whole else 2]
            ]
            if whole:
                actions.append(
                    _next_action(
                        "ncs_search", f"세분류 '{whole['name']}'의 능력단위 모두 보기", query="",
                        classification_filter=whole["codes"],
                    )
                )
            if codes:
                actions.append(
                    _next_action("recommend_training_for_task", "이 능력단위 과업에 맞는 훈련과정 후보 확인", unit_code=codes[0])
                )
        elif error.get("unknown_classification"):
            actions = [_next_action("ncs_search", "분류 목록에서 코드와 이름 확인", query="")]
        elif error.get("code") == "missing_task_locator":
            actions = [_next_action("ncs_search", "직무 이름을 모르면 분류 목록에서 고르기", query="")]
        elif error.get("code") == "route_context_required" and error.get("job_name") and not (query and arguments.get("job_scope")):
            scope = _effective_ncs_scope_filter(arguments.get("classification_filter"))
            actions = [_next_action(
                "ncs_search", "이름으로 찾아 맞는 분류 고르기", query=_clean_markdown_text(error["job_name"]), scope="unit",
                **({"classification_filter": scope} if scope else {}),
            )]
        elif str(error.get("code") or "").upper() == "NOT_FOUND" and query:
            # A retry must stay inside the caller's hard scope; never suggest an unscoped route.
            scope = _search_retry_scope(arguments, result)
            if not scope and _UNIT_CODE_RE.match(query):
                actions = _missing_unit_actions(tool_name, error, query)
            elif error.get("shorter_query"):
                actions = [_next_action(
                    "ncs_search", "능력단위에 있는 짧은 말로 다시 찾기", query=error["shorter_query"], scope="unit", **scope
                )]
            else:
                purpose = "같은 분류 범위에서 도구와 질의 다시 확인" if scope else "질의에 맞는 도구와 분류 범위 다시 확인"
                actions = [_next_action("ncs_discover_tools", purpose, intent=query, **scope)]
    elif tool_name == "ncs_unit_detail" and ok:
        unit = result.get("unit")
        unit_code = (unit.get("unit_code") if isinstance(unit, dict) else None) or arguments.get("unit_code")
        include = set(arguments.get("include") or ["elements", "criteria", "ksa"])
        if isinstance(unit_code, str) and unit_code:
            if not {"training", "qualification"} <= include:
                actions.append(
                    _next_action(
                        "ncs_unit_detail",
                        "연결된 훈련과정·자격 확인",
                        unit_code=unit_code,
                        include=["training", "qualification"],
                    )
                )
            actions.append(_next_action("recommend_training_for_task", "과업 근거 기반 훈련과정 추천", unit_code=unit_code))
            actions.append(_next_action("ncs_analysis", "경력개발경로 확인", mode="career_path", unit_code=unit_code))
    elif tool_name == "ncs_discover_tools" and ok:
        route = result.get("query_route") or {}
        alternative = result.get("available_alternative")
        search_context = route.get("search_context") or {}
        scope = _effective_ncs_scope_filter(arguments.get("classification_filter"))
        if alternative:
            if alternative["arguments"]:
                actions = [_next_action(alternative["tool"], "직무나 과업 이름으로 훈련과정 후보 확인", **alternative["arguments"], **scope)]
        elif route.get("available") and "query" in (route.get("missing_params") or []):
            actions = [_next_action(
                "ncs_search", "직무 이름을 모르면 분류 목록에서 고르기", query="", **({"classification_filter": scope} if scope else {})
            )]
        elif route.get("available") and search_context.get("needs_context") and (route.get("params") or {}).get("job_scope"):
            actions = [_next_action(
                "ncs_search", "이름으로 찾아 맞는 분류 고르기", query=_clean_markdown_text(route["params"]["job_scope"]), scope="unit",
                **({"classification_filter": scope} if scope else {}),
            )]
        elif route.get("available") and not route.get("missing_params") and not search_context.get("needs_context"):
            allowed = _DISCOVER_ACTION_PARAMS.get(str(route.get("tool")), ())
            params = {
                key: value
                for key, value in (route.get("params") or {}).items()
                if key in allowed and value not in (None, "", {}, [])
            }
            if params.get("classification_filter"):
                params.pop("job_scope", None)  # already resolved into the filter
            if params:
                if route["tool"] == "recommend_training_for_task":
                    params.update(scope)
                actions = [_next_action(str(route["tool"]), "바로 호출", **params)]
    elif tool_name == "recommend_training_for_task":
        query = _clean_markdown_text(arguments.get("query"))
        codes = {
            key: arguments[key]
            for key in ("major_code", "middle_code", "small_code", "sub_code") if arguments.get(key)
        }
        if error.get("unknown_classification"):
            actions = [_next_action("ncs_search", "분류 목록에서 코드와 이름 확인", query="")]
        elif error.get("code") == "NOT_FOUND" and (arguments.get("unit_code") or error.get("registered_unit_code")):
            actions = _missing_unit_actions(tool_name, error, _clean_markdown_text(arguments.get("unit_code")))
        elif error.get("code") == "missing_task_locator":
            actions = [
                _next_action(
                    "ncs_search", "목록에서 능력단위를 골라 코드 확인", query="",
                    **({"classification_filter": codes} if codes else {}),
                )
            ]
        elif ok:
            courses = result.get("recommended_courses") or result.get("recommendations") or []
            top = courses[0] if courses and isinstance(courses[0], dict) else {}
            course_id = top.get("training_course_id") or (top.get("training_course") or {}).get("training_course_id")
            if course_id is not None:
                actions = [_next_action("ncs_training", "1순위 과정 상세와 연결 능력단위 확인", training_course_id=course_id)]
            family = _clean_markdown_text((top.get("training_course") or {}).get("ncs_subd_cdnm"))
            if family and len(courses) < 3:
                actions.append(_next_action("ncs_training", f"세분류 '{family}'의 다른 과정과 훈련시간 보기", query=family))
            scope = result.get("resolved_scope") or {}
            if len(scope.get("unit_codes") or []) > 1 and scope.get("sub_code"):
                codes = {key: scope[key] for key in ("major_code", "middle_code", "small_code", "sub_code")}
                actions.append(_next_action("ncs_search", "이 세분류의 능력단위 모두 보기", query="", classification_filter=codes))
        elif result.get("needs_clarification") and query:
            subject = re.sub(r"\s+", "", str((result.get("query_resolution") or {}).get("query") or query))
            actions = [
                _next_action(tool_name, f"'{unit['unit_name']}' 기준으로 추천 받기", unit_code=unit["unit_code"])
                for unit in ((result.get("clarification") or {}).get("units") or [])[:1]
                if subject in re.sub(r"\s+", "", str(unit["unit_name"]))
            ]
            actions.append(
                _next_action(
                    "ncs_search", "능력단위를 골라 코드 확인", query=query, scope="unit",
                    **({"classification_filter": codes} if codes else {}),
                )
            )
    elif tool_name in {"ncs_unit_detail", "ncs_analysis"} and arguments.get("unit_code") and str(error.get("code") or "").upper() == "NOT_FOUND":
        actions = _missing_unit_actions(tool_name, error, _clean_markdown_text(arguments.get("unit_code")))
    elif tool_name == "ncs_training" and ok and arguments.get("training_course_id") is None:
        for row in result.get("training_courses") or []:
            course = row.get("training_course") if isinstance(row, dict) else None
            course_id = course.get("training_course_id") if isinstance(course, dict) else None
            if course_id is not None:
                actions.append(
                    _next_action("ncs_training", "과정 상세와 연결 능력단위 확인", training_course_id=course_id)
                )
                break
    elif tool_name == "ncs_analysis" and ok:
        unit_code = arguments.get("unit_code")
        if isinstance(unit_code, str) and unit_code:
            actions.append(_next_action("ncs_unit_detail", "능력단위요소·수행준거·KSA 확인", unit_code=unit_code))
    elif tool_name == "ncs_analysis" and error.get("code") == "NOT_FOUND" and arguments.get("query") and not arguments.get("unit_code"):
        subject = (_analysis_subjects(arguments["query"]) or [_clean_markdown_text(arguments["query"])])[-1]
        why = "업무에 맞는 능력단위 보기" if error.get("data_missing") else "능력단위코드를 찾아 unit_code로 다시 조회"
        actions = [_next_action("ncs_search", why, query=subject, scope="unit")]
    return actions[:MAX_PUBLIC_NEXT_ACTIONS]


def _plain_argument(value: Any) -> Any:
    """A caller's own text inside a suggested call, without links or characters nobody sees."""
    if isinstance(value, dict):
        return {_plain_argument(key): _plain_argument(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain_argument(item) for item in value]
    if not isinstance(value, str):
        return value
    text = _UNSEEN_CHARACTERS_RE.sub("", value).translate(_ECHO_INPUT_TABLE)
    # Nothing is found by a personal number, so the suggested call leaves it out.
    return " ".join(_PERSONAL_NUMBER.sub(" ", text).split()) if _PERSONAL_NUMBER.search(text) else text


def _next_actions_markdown(result: dict[str, Any], renderer: str | None) -> list[str]:
    actions = result.get("next_actions")
    if not isinstance(actions, list) or not actions:
        return []
    lines = ["### 다음 단계"]
    if result.get("ok") is False and renderer == "ncs_search" and not (result.get("error") or {}).get("unknown_classification"):
        scoped = any("classification_filter" in (action.get("arguments") or {}) or "job_scope" in (action.get("arguments") or {})
                     for action in actions)
        if (result.get("error") or {}).get("code") == "route_context_required" or result["error"].get("unknown_unit_code"):
            pass  # nothing was searched yet, or other words do not help a wrong number
        elif scoped:
            lines.append("이 분류 범위 안에서 결과가 없습니다. 같은 범위에서 핵심어를 바꿔 다시 찾고, "
                         "범위 밖에서 찾은 결과를 이 범위의 근거로 쓰지 마세요.")
        else:
            lines.append("결과 없음이 자료가 없다는 뜻은 아닙니다. 핵심어를 줄이거나 다른 표현으로 다시 검색하세요.")
    for action in actions:
        arguments = ", ".join(
            f"{key}={json.dumps(_plain_argument(value), ensure_ascii=False)}"
            for key, value in (action.get("arguments") or {}).items()
        )
        lines.append(f"- `{action.get('tool')}`({arguments}): {action.get('purpose')}")
    return lines


def _with_next_steps(markdown: str | None, result: dict[str, Any], renderer: str | None) -> str | None:
    section = _next_actions_markdown(result, renderer)
    if not markdown or not section:
        return markdown
    footer = "\n".join(_markdown_footer_lines(result.get("audit")))
    body = "\n".join(section)
    if markdown.endswith(footer):
        return f"{markdown[: -len(footer)]}\n{body}\n{footer}"
    return f"{markdown}\n\n{body}"


_PUBLIC_MARKDOWN_RENDERERS: dict[
    str,
    Callable[[dict[str, Any]], str | None],
] = {}


def _classification_path_text(path: dict[str, Any] | None) -> str:
    if not isinstance(path, dict):
        return "-"
    values = [
        path.get(level) or path.get(f"{level}_name")
        for level in ("major", "middle", "small", "sub")
    ]
    parts = [
        _clean_markdown_text(value)
        for value in values
        if _clean_markdown_text(value)
    ]
    return " > ".join(parts) or "-"


def _render_ncs_search_markdown(result: dict[str, Any]) -> str | None:
    rows = result.get("results")
    query = _clean_markdown_text(result.get("query")) or "(분류 목록)"
    classifications = result.get("classifications")
    if isinstance(classifications, list) and classifications:
        visible = classifications[:PUBLIC_LIST_MAX_CLASSIFICATIONS]
        total = max(int(result.get("total_count") or 0), len(classifications))
        lines = [
            "## NCS 분류 목록",
            _returned_total_line(total, len(visible)) or "",
        ]
        if result.get("filter_note"):
            lines.append(f"- {result['filter_note']}")
        divisions = result.get("divisions")
        if isinstance(divisions, dict):
            names = ", ".join(f"{item['code']} {item['name']}" for item in divisions["items"])
            lines.append(f"- {divisions['label']} {len(divisions['items'])}개: {names}")
        if len(visible) < total:
            lines.append(
                '- 범위를 좁히려면 `classification_filter={"major_code": "02", "middle_code": "02"}`처럼 '
                "분류코드를 지정하세요."
            )
        lines.append("")
        lines.append(
            _markdown_table(
                ["분류코드", "분류경로", "능력단위 수"],
                [
                    [
                        "-".join(
                            str(row.get(f"{level}_code") or "")
                            for level in ("major", "middle", "small", "sub")
                        ),
                        _classification_path_text(row),
                        row.get("unit_count"),
                    ]
                    for row in visible
                ],
            )
        )
        units = result.get("units")
        if isinstance(units, list) and units:
            lines.extend(["", f"### 능력단위 {len(units)}건", ""])
            lines.append(
                _markdown_table(
                    ["능력단위명", "수준", "능력단위코드"],
                    [[row.get("unit_name"), row.get("unit_level"), row.get("unit_code")] for row in units],
                )
            )
        return _append_markdown_footer(lines, result.get("audit"))
    if not isinstance(rows, list) or not rows:
        return None
    visible = rows[:PUBLIC_LIST_MAX_ROWS]
    returned = int(result.get("returned") or len(rows))
    offset = int(result.get("offset") or 0)
    # Point at the first row not shown; the payload's own next_offset would skip
    # the rows that were returned but left out of this table.
    next_offset = (
        offset + len(visible) if len(visible) < len(rows) else result.get("next_offset")
    )
    counts_by_type = result.get("counts_by_type")
    table_rows: list[list[Any]] = []
    other_rows: list[list[Any]] = []
    for row in visible:
        if row.get("type") != "unit":
            path = row.get("path") if isinstance(row.get("path"), dict) else {}
            other_rows.append(
                [
                    row.get("type"),
                    _short_markdown_text(row.get("text"), max_chars=42),
                    path.get("unit_code"),
                    path.get("element_id"),
                    row.get("id"),
                ]
            )
        else:
            table_rows.append(
                [
                    row.get("text"),
                    row.get("unit_level"),
                    _classification_path_text(row.get("path")),
                    row.get("id"),
                    ", ".join(row.get("task_evidence_words") or []),
                ]
            )
    headers = ["능력단위명", "수준", "분류경로", "능력단위코드", "수행준거·KSA에 있는 말"]
    if not any(row[-1] for row in table_rows):
        headers, table_rows = headers[:-1], [row[:-1] for row in table_rows]
    lines = [f"## NCS 검색 결과: {_echo_input(query)}"]
    lines.extend(f"- {result[key]}" for key in ("scope_note", "filter_note") if result.get(key))
    # The search does not count past this page, so '5건 중 5건' would read as the whole answer.
    lines.append(
        f"{offset + 1}~{offset + len(visible)}번째 결과입니다. 뒤에 더 있습니다."
        if next_offset is not None
        else f"{offset + 1}~{offset + len(visible)}번째 결과입니다. 여기까지가 전부입니다."
        if offset
        else _returned_total_line(returned, len(visible))
    )
    if isinstance(counts_by_type, dict):
        type_summary = ", ".join(
            f"{item_type} {int(count)}건"
            for item_type, count in counts_by_type.items()
            if int(count) > 0
        )
        if type_summary:
            lines.append(f"- 유형별 반환: {type_summary}")
    lines.append(f"- 현재 페이지: `offset={offset}`")
    if next_offset is not None:
        lines.append(
            f"- 다음 페이지: 같은 질의와 범위에 `offset={int(next_offset)}`을 지정하세요."
        )
    if len(str(result.get("query") or "").split()) > NCS_SEARCH_MAX_QUERY_WORDS:
        lines.append(
            f"- 질문이 길어 앞의 낱말 {NCS_SEARCH_MAX_QUERY_WORDS}개만 썼습니다. "
            "찾을 업무를 하나씩 나눠 찾으면 더 정확합니다."
        )
    if table_rows:
        searched = _searched_words(result)
        if result.get("unit_sentence_match"):
            lines.append(
                "- 질문이 길어 문장 전체를 능력단위의 이름, 정의, 요소, 수행준거와 견주었습니다. "
                "맞는 것이 없거나 업무가 여럿이면 업무마다 한두 낱말로 다시 찾으세요. 예: 원천징수"
            )
        elif searched:
            lines.append(f"- 능력단위를 찾은 말: {searched}")
        if result.get("unit_query") and _FORM_REQUEST_RE.search(str(result.get("normalized_query"))):
            lines.append("- NCS 자료에는 양식이나 예시 문서가 없습니다. 그 일을 하는 능력단위를 찾았습니다.")
    if (result.get("search_context") or {}).get("needs_context"):
        lines.append(
            "- 여러 분야가 섞여 있습니다. 찾는 업무의 분야를 알면 좁혀서 다시 찾으세요. 예: 총무·인사는 "
            '`classification_filter={"major_code": "02", "middle_code": "02"}`'
            "(능력단위코드 앞 두 자리가 대분류, 다음 두 자리가 중분류)"
        )
    lines.append("")
    if table_rows:
        lines.append(
            _markdown_table(headers, table_rows)
        )
    partial = result.get("partial_unit_matches")
    if partial:
        lines.extend(["", "### 찾은 말이 일부만 맞는 능력단위", ""])
        lines.append(
            _markdown_table(
                ["능력단위명", "수준", "분류경로", "능력단위코드", "맞은 말"],
                [
                    [
                        row.get("text"), row.get("unit_level"), _classification_path_text(row.get("path")),
                        row.get("id"), ", ".join(row.get("matched_tokens") or row.get("task_evidence_words") or []),
                    ]
                    for row in partial
                ],
            )
        )
    if other_rows:
        if table_rows:
            lines.extend(["", "### 기타 근거", ""])
        lines.append(
            _markdown_table(
                ["유형", "내용", "능력단위코드", "요소ID", "식별자"],
                other_rows,
            )
        )
    return _append_markdown_footer(lines, result.get("audit"))


_PUBLIC_MARKDOWN_RENDERERS["ncs_search"] = _render_ncs_search_markdown


_JOB_NAME_MISSING = "직무나 업무 이름이 없어 아직 조회할 수 없습니다. 어느 직무인지 사용자에게 물어보세요. 예: 급여 계산, 시설관리, 홍보"
_CAN_DO = (
    "- 할 수 있는 일: 직무·능력단위 찾기(`ncs_search`), 직무기술서에 쓸 수행준거·지식·기술·태도(`ncs_unit_detail`), "
    "훈련과정 추천(`recommend_training_for_task`), 자격·경력개발경로·직업기초능력(`ncs_analysis`)"
)
_JOB_NAME_GUIDE = (f"- {_JOB_NAME_MISSING}", _CAN_DO)
_NCS_TERM_GUIDE = (
    "- 자료 구조: 대분류, 중분류, 소분류, 세분류 아래에 능력단위가 있습니다. 능력단위마다 코드(예: 0202020103_23v4), "
    "수준(1~8), 능력단위요소가 있고, 요소마다 수행준거(할 수 있어야 하는 일)와 KSA(지식·기술·태도)가 있습니다.",
    _CAN_DO,
)


def _no_job_response(query: Any) -> dict[str, Any]:
    """What to ask or explain when a question names no job, instead of units that share its 양식 or 방법."""
    text = "\n".join(_NCS_TERM_GUIDE if asks_about_ncs_terms(query) else _JOB_NAME_GUIDE)
    code = "missing_task_locator"
    return tool_response(
        {"error": {"code": code, **error_metadata(code), "message": text}, "content": [{"type": "text", "text": text}]},
        data={},
        ok=False,
    )


def _render_ncs_discover_tools_markdown(result: dict[str, Any]) -> str | None:
    route = result.get("query_route")
    if not isinstance(route, dict):
        return None
    alternative = result.get("available_alternative")
    alternative = alternative if isinstance(alternative, dict) else None
    lines = ["## NCS 도구 라우팅"]
    intent = _clean_markdown_text(result.get("intent"))
    if intent:
        lines.append(f"- 질의: {_PERSONAL_NUMBER.sub(_PERSONAL_NUMBER_MASK, intent)}")
    lines.extend(
        [
            f"- 추천 도구: `{(alternative or route).get('tool') or '-'}`",
            f"- 시나리오: `{route.get('scenario') or '-'}`",
            f"- 신뢰도: `{route.get('confidence')}`",
        ]
    )
    if alternative:
        lines.append(f"- `{route.get('tool')}`는 이 서버에서 꺼져 있어 대신 쓸 도구를 안내합니다.")
        return "\n".join(lines)
    context = route.get("search_context") or {}
    named_job = (route.get("params") or {}).get("job_scope")
    if context.get("needs_context") and named_job:
        lines.append(f"- 확인 필요: {_unresolved_scope_text(named_job, context, from_question=True)}")
    missing = route.get("missing_params")
    if missing == ["query"] and asks_about_ncs_terms(result.get("intent")):
        lines.extend(_NCS_TERM_GUIDE)
    elif isinstance(missing, list) and missing:
        lines.append(
            "- 추가 입력 필요: "
            + ", ".join(f"`{_clean_markdown_text(item)}`" for item in missing)
        )
        if "query" in missing:
            lines.extend(_JOB_NAME_GUIDE)
    chain = route.get("expected_tool_chain")
    if isinstance(chain, list) and chain:
        lines.append(
            "- 권장 호출 순서: "
            + " → ".join(f"`{_clean_markdown_text(item)}`" for item in chain[:4])
        )
    return "\n".join(lines)


_PUBLIC_MARKDOWN_RENDERERS["ncs_discover_tools"] = _render_ncs_discover_tools_markdown


def _unit_detail_evidence_sections(
    elements: list[dict[str, Any]],
    *,
    criteria_requested: bool,
    ksa_requested: bool,
    layout: str,
) -> list[str]:
    """Criteria and KSA: rows with ids, every text grouped by element, or a preview that says so."""

    preview = layout == "preview"
    lines: list[str] = []
    if layout == "grouped":
        for requested, key, title in (
            (criteria_requested, "performance_criteria", "### 요소별 수행준거"),
            (ksa_requested, "ksa", "### KSA 구분"),
        ):
            if not requested:
                continue
            total = sum(len(element.get(key) or []) for element in elements)
            lines.extend(["", title, _returned_total_line(total, total) or "", ""])
            for element in elements:
                groups: dict[str, list[str]] = {}
                for item in element.get(key) or []:
                    groups.setdefault(str(item.get("ksa_type") or ""), []).append(
                        f"  - {_clean_markdown_text(item.get('text'))}"
                    )
                for group, texts in groups.items():
                    lines.extend([f"- 요소 {element.get('element_id')} {group}".rstrip(), *texts])
        return lines
    if criteria_requested:
        rows = [
            [
                element.get("element_id"),
                item.get("criteria_id"),
                _short_markdown_text(item.get("text"), max_chars=46)
                if preview
                else item.get("text"),
            ]
            for element in (elements[:8] if preview else elements)
            for item in (element.get("performance_criteria") or [])[: 1 if preview else None]
        ]
        total = sum(len(element.get("performance_criteria") or []) for element in elements)
        lines.extend(["", "### 요소별 수행준거", _returned_total_line(total, len(rows)) or "", ""])
        lines.append(_markdown_table(["요소ID", "수행준거ID", "수행준거"], rows))
        if len(rows) < total:
            lines.append('\n나머지 수행준거는 같은 코드에 `include=["criteria"]`를 지정하면 모두 나옵니다.')
    if ksa_requested:
        rows = [
            [
                element.get("element_id"),
                item.get("ksa_type"),
                item.get("ksa_id"),
                _short_markdown_text(item.get("text"), max_chars=40)
                if preview
                else item.get("text"),
            ]
            for element in elements
            for item in element.get("ksa") or []
        ]
        total = len(rows)
        if preview:
            rows = rows[:8]
        lines.extend(["", "### KSA 구분", _returned_total_line(total, len(rows)) or "", ""])
        lines.append(_markdown_table(["요소ID", "KSA 유형", "KSA ID", "내용"], rows))
        if len(rows) < total:
            lines.append('\n나머지 KSA는 같은 코드에 `include=["ksa"]`를 지정하면 모두 나옵니다.')
    return lines


def _unit_detail_link_sections(result: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    courses = result.get("training_courses")
    if isinstance(courses, list):
        lines.extend(["", "### 연결된 훈련과정", ""])
        if courses:
            rows = [_training_course_row(item) for item in courses]
            lines.append(
                _markdown_table(
                    ["과정ID", "과정명", "훈련시간", "훈련방법"],
                    [
                        [
                            row.get("training_course_id"),
                            _short_markdown_text(row.get("compe_unit_name"), max_chars=42),
                            row.get("train_time"),
                            _training_methods_text(row.get("meth_name")),
                        ]
                        for row in rows
                    ],
                )
            )
        else:
            lines.append("이 자료에 연결된 훈련과정이 없습니다.")
    links = result.get("qualification_links")
    if isinstance(links, list):
        lines.extend(["", "### 연결된 자격", ""])
        if links:
            lines.append(
                _markdown_table(
                    ["자격코드", "자격명", "편성기준 버전", "필수·선택", "최소시간"],
                    [
                        [
                            row.get("jm_cd"),
                            _short_markdown_text(row.get("jm_nm"), max_chars=42),
                            row.get("organ_std_ver_cd"),
                            row.get("ablt_unit_typ_nm"),
                            row.get("min_edu_trng_tm"),
                        ]
                        for row in links
                    ],
                )
            )
            if result.get("more_qualifications"):
                code = (result.get("unit") or {}).get("unit_code")
                lines.append(
                    f'\n더 있습니다. 전체는 `ncs_analysis`(mode="qualification", unit_code="{code}", limit=50)로 확인하세요.'
                )
        else:
            lines.append(
                "이 자료에 연결된 자격이 없습니다. 자격 자료는 일부 능력단위만 수집되어 있어 "
                "자격이 없다고 단정할 수 없습니다."
            )
    return lines


def _render_ncs_unit_detail_markdown(result: dict[str, Any]) -> str | None:
    unit = result.get("unit")
    if not isinstance(unit, dict):
        return None
    elements = result.get("elements")
    elements = elements if isinstance(elements, list) else []
    lines = [
        f"## 능력단위 상세: {_short_markdown_text(unit.get('unit_name'), max_chars=64)}"
    ]
    resolution = result.get("query_resolution")
    if isinstance(resolution, dict):
        lines.append(
            f"입력한 `{resolution.get('input_unit_code')}`에 해당하는 "
            f"`{resolution.get('resolved_unit_code')}`를 조회했습니다."
        )
    lines.append("")
    lines.append(
        _markdown_table(
            ["능력단위코드", "수준", "분류경로"],
            [
                [
                    unit.get("unit_code"),
                    unit.get("unit_level"),
                    _classification_path_text(unit.get("classification")),
                ]
            ],
        )
    )
    if unit.get("api_definition"):
        lines.extend(["", f"정의: {_short_markdown_text(unit.get('api_definition'), max_chars=300)}"])
    criteria_requested = any("performance_criteria" in element for element in elements)
    ksa_requested = any("ksa" in element for element in elements)
    if elements:
        headers = ["요소ID", "요소명", "수준"]
        if criteria_requested:
            headers.append("수행준거 수")
        if ksa_requested:
            headers.append("KSA 수")
        rows: list[list[Any]] = []
        for element in elements:
            row = [element.get("element_id"), element.get("element_name"), element.get("element_level")]
            if criteria_requested:
                row.append(len(element.get("performance_criteria") or []))
            if ksa_requested:
                row.append(len(element.get("ksa") or []))
            rows.append(row)
        lines.extend(["", "### 능력단위요소", _returned_total_line(len(rows), len(rows)) or "", ""])
        lines.append(_markdown_table(headers, rows))
    links = _unit_detail_link_sections(result)
    budget = (
        UNIT_DETAIL_FOCUSED_MARKDOWN_CHARS
        if result.get("evidence_focus")
        else UNIT_DETAIL_FULL_MARKDOWN_CHARS
    )
    body = ""
    for layout in ("rows", "grouped", "preview"):
        evidence = _unit_detail_evidence_sections(
            elements,
            criteria_requested=criteria_requested,
            ksa_requested=ksa_requested,
            layout=layout,
        )
        body = _append_markdown_footer([*lines, *evidence, *links], result.get("audit"))
        if len(body) <= budget:
            break
    return body


_PUBLIC_MARKDOWN_RENDERERS["ncs_unit_detail"] = _render_ncs_unit_detail_markdown


def _training_course_row(item: dict[str, Any]) -> dict[str, Any]:
    course = item.get("training_course")
    if isinstance(course, dict):
        return course
    return item


def _training_methods_text(value: Any) -> str:
    """'집체훈련현장실습' in the source is two methods without a separator."""
    return ", ".join(split_training_methods(value))


def _render_ncs_training_markdown(result: dict[str, Any]) -> str | None:
    training_courses = result.get("training_courses")
    if isinstance(training_courses, list):
        lines = ["## NCS 훈련과정"]
        total = max(int(result.get("total_count") or 0), len(training_courses))
        count_line = _returned_total_line(total, len(training_courses))
        if count_line:
            lines.append(count_line)
        if total > len(training_courses):
            lines.append("나머지는 `limit`을 늘리거나(최대 100) 과정명을 더 구체적으로 적어 찾으세요.")
        resolution = result.get("query_resolution")
        if isinstance(resolution, dict):
            typed, used = (_echo_input(resolution.get(key)) for key in ("input_query", "resolved_query"))
            lines.append(
                f"이름이 '{used}'인 과정은 없어, ncs_search로 찾은 능력단위의 과정을 보여 줍니다."
                if resolution.get("method") == "units_found_by_search"
                else f"'{typed}' 대신 '{used}'(으)로 찾았습니다."
            )
        lines.append("")
        rows = []
        for item in training_courses:
            course = _training_course_row(item)
            rows.append(
                [
                    course.get("training_course_id"),
                    _short_markdown_text(course.get("compe_unit_name"), max_chars=42),
                    course.get("ncs_subd_cdnm"),
                    course.get("train_time"),
                    _training_methods_text(course.get("meth_name")),
                ]
            )
        lines.append(
            _markdown_table(
                ["과정ID", "과정명", "세분류", "훈련시간", "훈련방법"],
                rows,
            )
        )
        return _append_markdown_footer(lines, result.get("audit"))
    course = result.get("training_course")
    if not isinstance(course, dict):
        return None
    lines = [
        f"## 훈련과정 상세: {_short_markdown_text(course.get('compe_unit_name'), max_chars=60)}",
        "",
    ]
    lines.append(
        _markdown_table(
            ["과정ID", "과정명", "훈련시간", "훈련방법"],
            [[
                course.get("training_course_id"),
                course.get("compe_unit_name"),
                course.get("train_time"),
                _training_methods_text(course.get("meth_name")),
            ]],
        )
    )
    lines.append("")
    for key, label in (
        ("train_goal", "훈련목표"),
        ("compe_unit_level", "수준"),
        ("fac_name", "훈련시설"),
    ):
        if course.get(key):
            lines.append(f"- {label}: {_short_markdown_text(course.get(key), max_chars=400)}")
    if course.get("ncs_cl_cd") and not result.get("unit_links"):
        lines.append(f"- 능력단위: `{_clean_markdown_text(course.get('ncs_cl_cd'))}`(공식 과정 자료에 적힌 코드)")
    link_meta = result.get("link_meta")
    link_meta = link_meta if isinstance(link_meta, dict) else {}
    body = ""
    for concept_rows in (None, 3):
        # Units and elements are always listed in full; concepts shrink first.
        sections = _training_link_sections(result, link_meta, concept_rows=concept_rows)
        body = _append_markdown_footer([*lines, *sections], result.get("audit"))
        if len(body) <= TRAINING_DETAIL_MARKDOWN_CHARS:
            break
    return body


def _training_link_sections(
    result: dict[str, Any], link_meta: dict[str, Any], *, concept_rows: int | None
) -> list[str]:
    summary: list[str] = []
    table: list[list[Any]] = []
    unit_names = result.get("linked_unit_names") or {}
    for key, label, limit in (
        ("unit_links", "능력단위", None),
        ("element_links", "능력단위요소", None),
        ("concept_links", "온톨로지 개념", concept_rows),
        ("goal_concept_links", "훈련목표 개념", concept_rows),
    ):
        rows = result.get(key)
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        shown = rows[:limit]
        meta = link_meta.get(key)
        total = meta.get("total_count") if isinstance(meta, dict) else len(rows)
        unique = {
            (row.get("unit_code"), row.get("element_id"), row.get("concept_id")): row for row in reversed(shown)
        }
        if total:
            merged = f", 같은 항목을 합쳐 {len(unique)}개" if len(unique) < len(shown) else ""
            more = f", 전부 보려면 `link_limit={min(total, 100)}`" if limit is None and total > len(rows) else ""
            summary.append(f"- {label}(`{key}`): {_returned_total_line(total, len(shown))}{merged}{more}")
        shown = list(reversed(unique.values()))
        for row in shown:
            table.append(
                [
                    label,
                    row.get("unit_code"),
                    row.get("element_id"),
                    row.get("concept_id"),
                    _short_markdown_text(
                        row.get("element_name")
                        or row.get("concept_name")
                        or unit_names.get(row.get("unit_code"))
                        or row.get("link_method"),
                        max_chars=34,
                    ),
                ]
            )
    lines: list[str] = []
    if summary:
        lines.extend(["", "### 연결 요약", "", *summary])
    if table:
        lines.extend(["", "### 연결 식별자", ""])
        lines.append(_markdown_table(["연결", "능력단위코드", "요소ID", "개념ID", "근거"], table))
    return lines


_PUBLIC_MARKDOWN_RENDERERS["ncs_training"] = _render_ncs_training_markdown


def _analysis_note_lines(result: dict[str, Any]) -> list[str]:
    lines = [result["mode_note"]] if result.get("mode_note") else []
    lines.extend(result[key] for key in ("limit_note", "match_note") if result.get(key))
    resolution = result.get("query_resolution")
    if isinstance(resolution, dict) and resolution.get("method") == "unit_code_only":
        lines.append(
            f"이 능력단위에 `{_echo_input(resolution.get('input_query'))}`(이)라는 이름은 없어, 이름 조건 없이 연결된 자료를 보여 줍니다."
        )
    elif isinstance(resolution, dict):
        target = resolution.get("resolved_query") or " ".join(
            str(resolution[key]) for key in ("resolved_unit_name", "resolved_unit_code") if resolution.get(key)
        )
        lines.append(f"질의 보정: `{_echo_input(resolution.get('input_query'))}` 대신 `{target}`(으)로 조회했습니다.")
    return lines


def _render_ncs_analysis_markdown(result: dict[str, Any]) -> str | None:
    if result.get("operation") == "internal_role_context":
        context = result.get("context")
        rows = context.get("rows") if isinstance(context, dict) else None
        if not isinstance(rows, list):
            return None
        lines = ["## Gold 사내직무→NCS→KSA 맥락"]
        count_line = _returned_total_line(len(rows), min(len(rows), 5))
        if count_line:
            lines.append(count_line)
        lines.extend(
            [
                "",
                _markdown_table(
                    ["사내직무", "NCS 직무", "KSA 유형", "KSA", "근거 수"],
                    [
                        [
                            _short_markdown_text(
                                row.get("internal_job_role_name")
                                or row.get("internal_job_role_id"),
                                max_chars=22,
                            ),
                            _short_markdown_text(
                                row.get("ncs_job_name") or row.get("ncs_job_id"),
                                max_chars=22,
                            ),
                            row.get("ksa_concept_type"),
                            _short_markdown_text(
                                row.get("ksa_concept_name") or row.get("ksa_concept_id"),
                                max_chars=30,
                            ),
                            row.get("source_link_count"),
                        ]
                        for row in rows[:5]
                        if isinstance(row, dict)
                    ],
                ),
            ]
        )
        nested_audit = context.get("audit") if isinstance(context, dict) else None
        return _append_markdown_footer(
            lines,
            nested_audit if isinstance(nested_audit, dict) else result.get("audit"),
        )
    if result.get("operation") == "semantic_context":
        context = result.get("context")
        rows = context.get("rows") if isinstance(context, dict) else None
        if not isinstance(rows, list):
            return None

        def first_ksa(row: dict[str, Any], key: str) -> str:
            values = row.get(key)
            if not isinstance(values, list):
                return ""
            value = next((str(item).strip() for item in values if str(item).strip()), "")
            return _short_markdown_text(value, max_chars=18)

        lines = ["## Gold 시맨틱 직무·역량 분석"]
        count_line = _returned_total_line(len(rows), min(len(rows), 5))
        if count_line:
            lines.append(count_line)
        table_rows: list[list[Any]] = []
        for raw_row in rows[:5]:
            if not isinstance(raw_row, dict):
                continue
            ksa = " / ".join(
                part
                for part in (
                    f"K:{first_ksa(raw_row, 'required_knowledge')}",
                    f"S:{first_ksa(raw_row, 'required_skills')}",
                    f"A:{first_ksa(raw_row, 'required_attitudes')}",
                )
                if not part.endswith(":")
            )
            score = raw_row.get("score")
            table_rows.append(
                [
                    f"{score:.4f}" if isinstance(score, (int, float)) else score,
                    _short_markdown_text(raw_row.get("ncs_job_name"), max_chars=20),
                    _short_markdown_text(
                        " ".join(
                            str(value).strip()
                            for value in (
                                raw_row.get("competency_unit_code"),
                                raw_row.get("competency_unit_name"),
                            )
                            if value
                        ),
                        max_chars=28,
                    ),
                    _short_markdown_text(
                        " ".join(
                            str(value).strip()
                            for value in (
                                raw_row.get("performance_criterion_id"),
                                raw_row.get("performance_criterion_text"),
                            )
                            if value
                        ),
                        max_chars=42,
                    ),
                    _short_markdown_text(ksa, max_chars=62),
                ]
            )
        lines.extend(
            [
                "",
                _markdown_table(
                    ["점수", "NCS 직무", "능력단위", "수행준거", "K/S/A"],
                    table_rows,
                ),
            ]
        )
        nested_audit = context.get("audit") if isinstance(context, dict) else None
        return _append_markdown_footer(
            lines,
            nested_audit if isinstance(nested_audit, dict) else result.get("audit"),
        )
    if isinstance(result.get("career_paths"), list):
        rows = result["career_paths"]
        lines = ["## 경력개발경로 분석"]
        count_line = _returned_total_line(len(rows), min(len(rows), PUBLIC_ANALYSIS_MAX_ROWS))
        if count_line:
            lines.append(count_line)
        lines.extend(_analysis_note_lines(result))
        lines.extend(
            [
                "",
                _markdown_table(
                    ["경로ID", "직무명", "능력명", "직위", "능력단위코드"],
                    [
                        [
                            row.get("career_path_id"),
                            _short_markdown_text(row.get("job_name"), max_chars=28),
                            _short_markdown_text(row.get("competency_name"), max_chars=30),
                            _short_markdown_text(row.get("position_name"), max_chars=24),
                            row.get("matched_unit_code"),
                        ]
                        for row in rows[:PUBLIC_ANALYSIS_MAX_ROWS]
                    ],
                ),
            ]
        )
        return _append_markdown_footer(lines, result.get("audit"))
    if isinstance(result.get("qualification_links"), list):
        rows = result["qualification_links"]
        lines = ["## 자격 연계 분석"]
        count_line = _returned_total_line(len(rows), min(len(rows), PUBLIC_ANALYSIS_MAX_ROWS))
        if count_line:
            lines.append(count_line)
        lines.extend(_analysis_note_lines(result))
        lines.extend(
            [
                "",
                _markdown_table(
                    ["자격코드", "자격명", "편성기준 버전", "능력단위코드", "필수·선택", "최소시간"],
                    [
                        [
                            row.get("jm_cd"),
                            _short_markdown_text(row.get("jm_nm"), max_chars=32),
                            row.get("organ_std_ver_cd"),
                            row.get("unit_code"),
                            row.get("ablt_unit_typ_nm"),
                            row.get("min_edu_trng_tm"),
                        ]
                        for row in rows[:PUBLIC_ANALYSIS_MAX_ROWS]
                    ],
                ),
            ]
        )
        return _append_markdown_footer(lines, result.get("audit"))
    if isinstance(result.get("job_base_links"), list):
        rows = result["job_base_links"]
        summary = result.get("summary")
        lines = ["## 직업기초능력 분석"]
        factors = result.get("competency_factors")
        if isinstance(factors, dict) and factors:
            total = sum(max(len(values), 1) for values in factors.values())
            lines.append(_returned_total_line(total, total) or "")
            lines.append(f"능력단위: `{rows[0].get('unit_code')}`")
            lines.extend(_analysis_note_lines(result))
            table = [[name, ", ".join(values)] for name, values in factors.items()]
            lines.extend(["", _markdown_table(["직업기초능력", "하위요소"], table)])
            return _append_markdown_footer(lines, result.get("audit"))
        if isinstance(summary, dict):
            count_line = _returned_total_line(summary.get("total_count"), summary.get("returned_count"))
            if count_line:
                lines.append(count_line)
        lines.extend(
            [
                "",
                _markdown_table(
                    ["능력단위코드", "직업기초능력", "하위요소", "신뢰도"],
                    [
                        [
                            row.get("unit_code"),
                            _short_markdown_text(row.get("competency_name"), max_chars=30),
                            _short_markdown_text(row.get("factor_name"), max_chars=30),
                            row.get("confidence_score"),
                        ]
                        for row in rows[:3]
                    ],
                ),
            ]
        )
        lines.extend(_analysis_note_lines(result))
        return _append_markdown_footer(lines, result.get("audit"))
    if isinstance(result.get("concepts"), list):
        rows = result["concepts"]
        lines = ["## 온톨로지 분석"]
        count_line = _returned_total_line(len(rows), min(len(rows), PUBLIC_ANALYSIS_MAX_ROWS))
        if count_line:
            lines.append(count_line)
        lines.extend(
            [
                "",
                _markdown_table(
                    ["개념ID", "개념명", "유형", "관계 수", "수행준거 링크 수"],
                    [
                        [
                            row.get("concept_id"),
                            _short_markdown_text(row.get("concept_name"), max_chars=36),
                            row.get("concept_type"),
                            row.get("relation_count"),
                            row.get("criteria_link_count"),
                        ]
                        for row in rows[:PUBLIC_ANALYSIS_MAX_ROWS]
                    ],
                ),
            ]
        )
        return _append_markdown_footer(lines, result.get("audit"))
    return None


_PUBLIC_MARKDOWN_RENDERERS["ncs_analysis"] = _render_ncs_analysis_markdown


def _unique_text(values: Any) -> str:
    items = values if isinstance(values, list) else []
    return ", ".join(dict.fromkeys(_clean_markdown_text(item) for item in items if item))


def _plain_number_text(value: Any) -> Any:
    """30.0 hours reads as 30."""
    return f"{value:g}" if isinstance(value, float) else value


def _training_condition_lines(requested: Any, courses: list[dict[str, Any]]) -> list[str]:
    """Say which courses miss the hours or methods that were asked for."""
    requested = requested if isinstance(requested, dict) else {}
    fits = [(_clean_markdown_text(row.get("course_name")), row.get("delivery") or {}, " ".join(row.get("fit_summary") or [])) for row in courses]
    lines = []
    over = [f"{name}({_plain_number_text(delivery.get('hours'))}시간)" for name, delivery, fit in fits if "시간 조건 초과" in fit]
    if over:
        lines.append(f"요청한 {_plain_number_text(requested.get('preferred_max_hours'))}시간을 넘는 과정: {', '.join(over)}")
    other = [name for name, _delivery, fit in fits if "훈련방식 불일치" in fit]
    if other:
        methods = ", ".join(_echo_input(method) for method in requested.get("preferred_methods") or [])
        lines.append(f"요청한 방법({methods})으로 등록되지 않은 과정: {', '.join(other)}")
    return lines


def _render_recommend_training_markdown(result: dict[str, Any]) -> str | None:
    """Course candidates as a short table; the full evidence stays in the JSON payload."""
    if result.get("needs_clarification"):
        clarification = result.get("clarification")
        clarification = clarification if isinstance(clarification, dict) else {}
        # The other candidates are KSA and element wording, not units to choose from.
        candidates = clarification.get("units") or []
        lines = [
            "입력한 표현만으로는 NCS 직무 범위를 하나로 정할 수 없어 훈련과정을 추천하지 않았습니다. "
            + (
                "아래에서 맞는 능력단위를 골라 unit_code로 다시 요청하세요."
                if clarification.get("units")
                else "ncs_search로 능력단위를 고른 뒤 unit_code로 다시 요청하세요."
            )
        ]
        if candidates:
            lines.extend(["", "### 후보 능력단위", ""])
            lines.append(
                _markdown_table(
                    ["능력단위명", "분류경로", "능력단위코드"],
                    [
                        [
                            row.get("unit_name"),
                            " > ".join(
                                str(row[key])
                                for key in ("major_name", "middle_name", "small_name", "sub_name")
                                if row.get(key)
                            ),
                            row.get("unit_code"),
                        ]
                        for row in candidates[:5]
                    ],
                )
            )
        return _append_markdown_footer(lines, result.get("audit"))
    if result.get("ok") is False:
        return None
    if isinstance(result.get("recommendations"), list):
        result = training_compact_task_response(
            result, recommendation_limit=max(1, len(result["recommendations"]))
        )
    courses = result.get("recommended_courses")
    if not isinstance(courses, list):
        return None
    scope = result.get("scope_interpretation")
    scope = scope if isinstance(scope, dict) else {}
    lines = [f"## 훈련과정 추천: {_clean_markdown_text(scope.get('match_text')) or '-'}"]
    task = result.get("source_task")
    if isinstance(task, dict) and task.get("unit_code"):
        lines.append(
            f"기준 능력단위: {_clean_markdown_text(task.get('unit_name'))} (`{task.get('unit_code')}`)"
        )
        if int(scope.get("unit_count") or 0) > 1:
            lines.append(
                f"'{_echo_input(scope.get('match_text'))}'에는 능력단위가 {scope['unit_count']}개 있어 첫 번째를 기준으로 삼았습니다. "
                "다른 능력단위를 기준으로 하려면 그 unit_code로 다시 요청하세요."
            )
    if not courses:
        lines.append("추천할 훈련과정을 찾지 못했습니다.")
        return _append_markdown_footer(lines, result.get("audit"))
    # The official course file names one unit per course, so this match needs no KSA link.
    registered = [
        row.get("tier_label") == "참고 과정"
        and isinstance(row.get("course_scope_fit"), dict)
        and bool(row["course_scope_fit"].get("registered_unit_code"))
        for row in courses
    ]
    if not any(registered) and all(row.get("tier_label") == "참고 과정" for row in courses):
        lines.append("이 능력단위에 바로 연결된 훈련과정은 자료에 없습니다. 아래는 가까운 분류의 과정이니 내용이 맞는지 확인하세요.")
    lines.extend(_training_condition_lines(result.get("requested"), courses))
    table: list[list[Any]] = []
    for row, same_unit in zip(courses, registered):
        delivery = row.get("delivery") if isinstance(row.get("delivery"), dict) else {}
        strength = row.get("evidence_strength_summary")
        table.append(
            [
                row.get("rank"),
                row.get("training_course_id"),
                row.get("course_name"),
                "공식 등록 과정" if same_unit else row.get("tier_label"),
                _plain_number_text(delivery.get("level")),
                _plain_number_text(delivery.get("hours")),
                ", ".join(dict.fromkeys(
                    method for value in delivery.get("methods") or [] for method in split_training_methods(value)
                )),
                "능력단위 코드 일치" if same_unit else strength.get("label") if isinstance(strength, dict) else None,
            ]
        )
    lines.extend(["", _markdown_table(
        ["순위", "과정ID", "과정명", "구분", "수준", "시간", "방법", "근거 정도"], table
    )])
    top = courses[0]
    evidence = top.get("evidence_highlights")
    evidence = evidence if isinstance(evidence, dict) else {}
    lines.extend(["", f"### 1순위 근거: {_clean_markdown_text(top.get('course_name'))}"])
    if registered[0]:
        lines.append(f"- 이유: 공식 훈련과정 자료에 능력단위 '{_clean_markdown_text(top.get('course_name'))}'의 과정으로 등록되어 있습니다.")
        if not any((top.get("coverage_counts") or {}).values()):
            lines.append("- 확인하지 못한 것: 과정과 KSA를 하나씩 이은 자료가 없어, 어떤 지식·기술을 다루는지는 훈련목표로만 알 수 있습니다.")
    elif top.get("rationale"):
        lines.append(f"- 이유: {_clean_markdown_text(top.get('rationale'))}")
    if top.get("course_goal"):
        lines.append(f"- 훈련목표: {_short_markdown_text(top.get('course_goal'), max_chars=200)}")
    for key, label in (
        ("covered_elements", "다루는 능력단위요소"),
        ("source_ksa", "관련 KSA(일부)"),
        ("qualifications", "연결된 자격"),
    ):
        text = _unique_text(evidence.get(key))
        if text:
            lines.append(f"- {label}: {text}")
    if result.get("disclaimer"):
        lines.extend(["", _clean_markdown_text(result.get("disclaimer"))])
    return _append_markdown_footer(lines, result.get("audit"))


_PUBLIC_MARKDOWN_RENDERERS["recommend_training_for_task"] = _render_recommend_training_markdown


_ERROR_GUIDES = {
    "tool_not_executable_via_meta": (
        "이 이름의 도구는 실행할 수 없습니다. ncs_discover_tools에 하려는 일을 적어 도구를 고르거나, "
        "ncs_search로 직무와 능력단위를 먼저 찾으세요."
    ),
    "tool_disabled": (
        "이 서버에서는 꺼져 있는 도구입니다. 훈련과정 추천은 recommend_training_for_task, "
        "직무와 능력단위 찾기는 ncs_search를 쓰세요."
    ),
    "meta_tool_recursion_blocked": "이 도구는 ncs_execute_tool로 부르지 않고 직접 호출합니다.",
    "invalid_training_limit": "training_limit에는 1부터 5까지의 정수를 넣으세요.",
}


def _render_tool_response_markdown(
    result: dict[str, Any],
    *,
    renderer: str | None = None,
) -> str | None:
    return _with_next_steps(_render_tool_body_markdown(result, renderer=renderer), result, renderer)


def _render_tool_body_markdown(
    result: dict[str, Any],
    *,
    renderer: str | None = None,
) -> str | None:
    if renderer == "recommend_training_for_task" and result.get("needs_clarification"):
        return _render_recommend_training_markdown(result)
    existing = _content_text_from_payload(result)
    if existing:
        return _append_markdown_footer([existing], result.get("audit"))
    if result.get("ok") is False:
        error = result.get("error")
        if isinstance(error, dict):
            lines = [f"오류 코드: `{error.get('code')}`"]
            message = error.get("message") or _ERROR_GUIDES.get(str(error.get("code")))
            if message:
                lines.append(_clean_markdown_text(message))
            return _append_markdown_footer(lines, result.get("audit"))
        return None
    render_func = _PUBLIC_MARKDOWN_RENDERERS.get(renderer or "")
    if render_func is not None:
        rendered = render_func(result)
        if rendered:
            return rendered
    return None


def tool_response(
    payload: dict[str, Any],
    *,
    data: Any | None = None,
    audit: dict[str, Any] | None = None,
    ok: bool | None = None,
    include_data_alias: bool = True,
    renderer: str | None = None,
    render_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Add the v1 MCP ok/data/error/audit envelope without removing legacy keys."""
    result = dict(payload)
    raw_error = result.get("error")
    if isinstance(raw_error, str):
        result["error"] = {"code": raw_error}
    elif raw_error is None:
        result["error"] = None
    if ok is None:
        ok = raw_error is None and result.get("ok", True) is not False
    result["ok"] = bool(ok)
    if not result["ok"] and result["error"] is None:
        result["error"] = {"code": "TOOL_ERROR"}
    if include_data_alias:
        if data is None:
            data = result.get(
                "data",
                {
                    key: value
                    for key, value in result.items()
                    if key not in {"ok", "data", "error", "audit"}
                },
            )
        result["data"] = data
    else:
        result.pop("data", None)
    result["audit"] = audit or result.get(
        "audit",
        {
            "data_sources": ["SQLite NCS/SQF knowledge base"],
            "generated_at": now_utc(),
        },
    )
    return RenderedToolPayload(
        result,
        markdown=_render_tool_response_markdown(
            {**result, **(render_source or {})}, renderer=renderer
        ),
        render_source=render_source,
    )


def _missing_aihr_plan_query_route_fields(route: Any) -> list[str]:
    if not isinstance(route, dict):
        return ["query_route"]
    missing: list[str] = []
    if route.get("schema") != QUERY_ROUTE_SCHEMA:
        missing.append("query_route.schema")
    if route.get("scenario") != "education_system_design":
        missing.append(f"query_route.scenario:{route.get('scenario')}")
    if route.get("tool") != PLAN_NCS_EDUCATION_PATH_TOOL:
        missing.append(f"query_route.tool:{route.get('tool')}")
    if route.get("available") is not True:
        missing.append(f"query_route.available:{route.get('available')}")
    if not route.get("route_fingerprint"):
        missing.append("query_route.route_fingerprint")
    if "guard_flags" not in route or not isinstance(route.get("guard_flags"), list):
        missing.append("query_route.guard_flags")
    expected_chain = route.get("expected_tool_chain")
    if not isinstance(expected_chain, list) or PLAN_NCS_EDUCATION_PATH_TOOL not in expected_chain:
        missing.append(f"query_route.expected_tool_chain.{PLAN_NCS_EDUCATION_PATH_TOOL}")
    if not isinstance(expected_chain, list) or "recommend_training_transition" not in expected_chain:
        missing.append("query_route.expected_tool_chain.recommend_training_transition")
    route_contract = route.get("route_contract")
    if not isinstance(route_contract, dict):
        missing.append("query_route.route_contract")
    else:
        if route_contract.get("schema") != QUERY_ROUTE_SCHEMA:
            missing.append("query_route.route_contract.schema")
        if route_contract.get("route_first") is not True:
            missing.append("query_route.route_contract.route_first")
        if route_contract.get("primary_tool") != route.get("tool"):
            missing.append("query_route.route_contract.primary_tool")
        if route_contract.get("route_fingerprint") != route.get("route_fingerprint"):
            missing.append("query_route.route_contract.route_fingerprint")
    return missing


def error_response(code: str, **fields: Any) -> dict[str, Any]:
    safe_fields = mask_sensitive_payload(fields)
    metadata = error_metadata(code)
    reserved = {"code", "category", "retryable", "known", "severity", "description"}
    structured_fields = {key: value for key, value in safe_fields.items() if key not in reserved}
    if "not_found" in code.lower() or code.upper() == "NOT_FOUND":
        detail = ", ".join(f"{key}={value}" for key, value in safe_fields.items())
        message = code if not detail else f"{code}: {detail}"
        response = not_found_response(message)
        suggestions = response.get("error", {}).get("suggestions", [])
        not_found_fields = {
            key: value
            for key, value in structured_fields.items()
            if key not in {"message", "suggestions"}
        }
        response["error"] = {
            "code": code,
            **metadata,
            "message": message,
            "suggestions": suggestions,
            **not_found_fields,
        }
        if len(not_found_fields) != len(safe_fields):
            response["error"]["details"] = safe_fields
        response["data"] = {**response.get("data", {}), **safe_fields}
        return response
    error_payload = {"code": code, **metadata, **structured_fields}
    if len(structured_fields) != len(safe_fields):
        error_payload["details"] = safe_fields
    return tool_response(
        {"error": error_payload},
        data={},
        audit={"data_sources": ["SQLite NCS/SQF knowledge base"], "generated_at": now_utc()},
        ok=False,
    )


def guard_public_tool(func):
    """Convert unexpected public-tool failures into sanitized MCP errors."""

    signature = inspect.signature(func)

    @wraps(func)
    def guarded(*args, **kwargs):
        try:
            response = func(*args, **kwargs)
            if isinstance(response, dict):
                render_source = getattr(response, _RENDER_SOURCE_ATTR, None)
                arguments = signature.bind_partial(*args, **kwargs).arguments
                next_actions = _public_next_actions(func.__name__, arguments, response)
                if next_actions:
                    response = RenderedToolPayload({**response, "next_actions": next_actions})
                # The meta tool hands back another tool's answer: show it as that tool does.
                executed = arguments.get("tool_name") if func.__name__ == "ncs_execute_tool" else None
                return tool_response(
                    response,
                    include_data_alias="data" in response,
                    renderer=executed if executed in _PUBLIC_MARKDOWN_RENDERERS else func.__name__,
                    render_source=render_source,
                )
            return response
        except Exception:
            response = error_response(
                "tool_execution_failed",
                tool_name=func.__name__,
                message="The tool failed while reading its configured NCS data.",
            )
            return tool_response(
                response,
                include_data_alias="data" in response,
                renderer=func.__name__,
            )

    return guarded


def quality_for(conn, target_type: str, target_id: str | int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT issue_id, issue_type, severity, issue_detail, suggested_action, detected_at
        FROM quality_issues
        WHERE target_type = ? AND target_id = ?
        ORDER BY issue_id
        """,
        (target_type, str(target_id)),
    ).fetchall()
    return rows_to_dicts(rows)


def builder_only_operation(func):
    """Keep legacy/operator signatures while denying writes before any side effect."""
    @wraps(func)
    def blocked(*args, **kwargs):
        return error_response(
            "builder_only_operation",
            tool_name=func.__name__,
            message="This operation is available only in Builder; MCP is read-only.",
        )
    return blocked


def read_only_legacy_recommendation(func):
    """Serve the private compatibility reader without creating recommendation audits."""
    blocked = builder_only_operation(func)

    @wraps(func)
    def read_only(*args, **kwargs):
        # Retain the fail-closed legacy-operation behavior when called without
        # the query that identifies a compatibility read.
        if not args and "query" not in kwargs:
            return blocked(*args, **kwargs)
        # This legacy endpoint is intentionally not registered as a public MCP tool.
        # Ignore its historical save=True default because serving connections are
        # query-only and recommendation audit persistence belongs to Builder.
        kwargs["save"] = False
        return func(*args, **kwargs)
    return read_only


READ_ONLY_LEGACY_HANDLERS = build_read_only_legacy_handlers(
    open_db=open_db,
    quality_for=quality_for,
    tool_response=tool_response,
    error_response=error_response,
    now_utc=now_utc,
    db_path_getter=lambda: load_settings().db_path,
)

# The legacy SQF summary initializes its DB internally despite its read-like name.
READ_ONLY_LEGACY_HANDLERS.get_sqf_ontology_summary = builder_only_operation(
    READ_ONLY_LEGACY_HANDLERS.get_sqf_ontology_summary
)

LEGACY_OPERATION_HANDLERS = build_legacy_operation_handlers(
    open_db=open_db,
    tool_response=tool_response,
    error_response=error_response,
    now_utc=now_utc,
    db_path_getter=lambda: load_settings().db_path,
)

for _operation_name, _operation in vars(LEGACY_OPERATION_HANDLERS).items():
    # These compatibility readers are private to the Python surface. They force
    # save=False and remain absent from the public MCP registry.
    if _operation_name == "recommend_learning_modules_by_ncs":
        continue
    if _operation_name == "recommend_education_for_duty":
        setattr(
            LEGACY_OPERATION_HANDLERS,
            _operation_name,
            read_only_legacy_recommendation(_operation),
        )
        continue
    setattr(LEGACY_OPERATION_HANDLERS, _operation_name, builder_only_operation(_operation))

_legacy_build_sqf_ncs_mapping_candidates = LEGACY_OPERATION_HANDLERS.build_sqf_ncs_mapping_candidates
_legacy_map_sqf_to_ncs = LEGACY_OPERATION_HANDLERS.map_sqf_to_ncs
_legacy_prepare_ontology_review_queue = LEGACY_OPERATION_HANDLERS.prepare_ontology_review_queue
_legacy_collect_qualification_items = LEGACY_OPERATION_HANDLERS.collect_qualification_items
_legacy_collect_job_base_competencies = LEGACY_OPERATION_HANDLERS.collect_job_base_competencies
_legacy_recommend_education_for_duty = LEGACY_OPERATION_HANDLERS.recommend_education_for_duty
_legacy_import_ncs_reference_html = LEGACY_OPERATION_HANDLERS.import_ncs_reference_html
_legacy_import_ncs_reference_docx = LEGACY_OPERATION_HANDLERS.import_ncs_reference_docx
_legacy_extract_ncs_reference_entities = LEGACY_OPERATION_HANDLERS.extract_ncs_reference_entities
_legacy_link_reference_entities_to_ncs = LEGACY_OPERATION_HANDLERS.link_reference_entities_to_ncs
_legacy_recommend_learning_modules_by_ncs = LEGACY_OPERATION_HANDLERS.recommend_learning_modules_by_ncs
_legacy_review_exact_learning_module_name_links = (
    LEGACY_OPERATION_HANDLERS.review_exact_learning_module_name_links
)
_legacy_build_ncs_derived_learning_plans = LEGACY_OPERATION_HANDLERS.build_ncs_derived_learning_plans
_legacy_build_report_training_courses = LEGACY_OPERATION_HANDLERS.build_report_training_courses
_legacy_recommend_education_by_concepts = LEGACY_OPERATION_HANDLERS.recommend_education_by_concepts
_legacy_review_sqf_ncs_match = LEGACY_OPERATION_HANDLERS.review_sqf_ncs_match


def unit_path(row, *, include_duty_definition: bool = False) -> dict[str, Any]:
    path = {
        "major_code": row["major_code"],
        "major": row["major_name"],
        "middle_code": row["middle_code"],
        "middle": row["middle_name"],
        "small_code": row["small_code"],
        "small": row["small_name"],
        "sub_code": row["sub_code"],
        "sub": row["sub_name"],
        "duty_order": row["duty_order"],
    }
    if include_duty_definition:
        path["duty_definition"] = row["duty_def_api"]
    return path


def _project_public_unit_detail(
    result: dict[str, Any],
    *,
    max_chars: int = PUBLIC_UNIT_DETAIL_MAX_CHARS,
) -> dict[str, Any]:
    """Keep public unit detail useful while enforcing a bounded JSON response."""

    source_elements = result.get("elements")
    if not isinstance(source_elements, list):
        return result

    projected_elements: list[dict[str, Any]] = []
    for source_element in source_elements:
        element = {
            field: source_element.get(field)
            for field in PUBLIC_UNIT_ELEMENT_FIELDS
        }
        if "performance_criteria" in source_element:
            element["performance_criteria"] = [
                {field: row.get(field) for field in PUBLIC_CRITERIA_FIELDS}
                for row in source_element.get("performance_criteria", [])
            ]
        if "ksa" in source_element:
            element["ksa"] = [
                {field: row.get(field) for field in PUBLIC_KSA_FIELDS}
                for row in source_element.get("ksa", [])
            ]
        projected_elements.append(element)

    projected = {**result, "elements": projected_elements}
    projected["detail_meta"] = {"projection": "compact", "truncated": False}
    if len(json.dumps(projected, ensure_ascii=False)) <= max_chars:
        return projected

    list_keys = ("training_courses", "qualification_links")
    source_lists = {
        key: list(projected.get(key, []))
        for key in list_keys
        if isinstance(projected.get(key), list)
    }
    compact = {
        key: value
        for key, value in projected.items()
        if key != "elements" and key not in source_lists
    }
    compact["elements"] = []
    for key in source_lists:
        compact[key] = []

    total_criteria = sum(
        len(element.get("performance_criteria", []))
        for element in projected_elements
    )
    total_ksa = sum(len(element.get("ksa", [])) for element in projected_elements)
    counts: dict[str, dict[str, Any]] = {
        "elements": {
            "total_count": len(projected_elements),
            "returned_count": 0,
            "truncated": bool(projected_elements),
        },
        "performance_criteria": {
            "total_count": total_criteria,
            "returned_count": 0,
            "truncated": bool(total_criteria),
        },
        "ksa": {
            "total_count": total_ksa,
            "returned_count": 0,
            "truncated": bool(total_ksa),
        },
    }
    for key, rows in source_lists.items():
        counts[key] = {
            "total_count": len(rows),
            "returned_count": 0,
            "truncated": bool(rows),
        }
    compact["detail_meta"] = {
        "projection": "compact",
        "max_serialized_chars": max_chars,
        "counts": counts,
        "truncated": True,
    }

    included_sources: list[dict[str, Any]] = []
    for source_element in projected_elements:
        header = {
            key: value
            for key, value in source_element.items()
            if key not in {"performance_criteria", "ksa"}
        }
        if "performance_criteria" in source_element:
            header["performance_criteria"] = []
        if "ksa" in source_element:
            header["ksa"] = []
        compact["elements"].append(header)
        counts["elements"]["returned_count"] += 1
        counts["elements"]["truncated"] = (
            counts["elements"]["returned_count"] < counts["elements"]["total_count"]
        )
        if len(json.dumps(compact, ensure_ascii=False)) > max_chars:
            compact["elements"].pop()
            counts["elements"]["returned_count"] -= 1
            counts["elements"]["truncated"] = True
            break
        included_sources.append(source_element)

    streams: list[tuple[list[dict[str, Any]], list[dict[str, Any]], str]] = []
    for key, rows in source_lists.items():
        streams.append((compact[key], rows, key))
    for target_element, source_element in zip(compact["elements"], included_sources):
        for source_key, count_key in (
            ("performance_criteria", "performance_criteria"),
            ("ksa", "ksa"),
        ):
            if source_key in target_element:
                streams.append(
                    (
                        target_element[source_key],
                        source_element.get(source_key, []),
                        count_key,
                    )
                )

    positions = [0] * len(streams)
    active = [True] * len(streams)
    while any(active):
        progressed = False
        for stream_index, (target, source, count_key) in enumerate(streams):
            if not active[stream_index]:
                continue
            position = positions[stream_index]
            if position >= len(source):
                active[stream_index] = False
                continue
            target.append(source[position])
            counts[count_key]["returned_count"] += 1
            counts[count_key]["truncated"] = (
                counts[count_key]["returned_count"] < counts[count_key]["total_count"]
            )
            if len(json.dumps(compact, ensure_ascii=False)) > max_chars:
                target.pop()
                counts[count_key]["returned_count"] -= 1
                counts[count_key]["truncated"] = True
                active[stream_index] = False
                continue
            positions[stream_index] += 1
            progressed = True
        if not progressed:
            break

    compact["detail_meta"]["truncated"] = any(
        item["truncated"] for item in counts.values()
    )
    return compact


def has_not_found_error(result: dict[str, Any]) -> bool:
    error = result.get("error")
    code = ""
    if isinstance(error, dict):
        code = str(error.get("code", ""))
    elif error:
        code = str(error)
    return code.upper() == "NOT_FOUND" or "not_found" in code.lower()


_NCS_SCOPE_FILTER_FIELDS = (
    "major_code",
    "major_name",
    "middle_code",
    "middle_name",
    "small_code",
    "small_name",
    "sub_code",
    "sub_name",
)


_SEARCH_SCOPE_ALIASES = {
    "all": "all", "전체": "all",
    "unit": "unit", "능력단위": "unit",
    "element": "element", "능력단위요소": "element",
    "criteria": "criteria", "수행준거": "criteria",
    "ksa": "ksa", "지식기술태도": "ksa",
}


def _effective_ncs_scope_filter(value: Any) -> dict[str, str]:
    """Keep only non-empty classification constraints understood by NCS search."""
    if not isinstance(value, dict):
        return {}
    effective: dict[str, str] = {}
    for field in _NCS_SCOPE_FILTER_FIELDS:
        raw = value.get(field)
        if raw is None:
            continue
        text = str(raw).strip()
        if text:
            effective[field] = text
    return effective


def _classification_filter_input(value: Any) -> tuple[Any, str | None]:
    """Read the spellings people use: 2, "2", the cumulative middle code "0202", 경영회계사무.

    Returns the filter with official codes and names, or the reason it cannot be read.
    """
    if not isinstance(value, dict):
        return value, None
    cleaned = dict(value)
    levels = ("major", "middle", "small", "sub")
    for key, raw in value.items():
        if isinstance(raw, (list, tuple, dict, bool)):
            return value, f"classification_filter의 {key}에는 값을 하나만 넣으세요. 분류가 여러 개면 나눠서 찾으세요."
    for depth, level in enumerate(levels, 1):
        key = f"{level}_code"
        raw = cleaned.get(key)
        text = "" if raw is None else str(int(raw) if isinstance(raw, float) and raw.is_integer() else raw).strip()
        if not text:
            continue
        if len(text) <= 2:
            cleaned[key] = text.zfill(2)
            continue
        code = re.sub(r"[\s.\-]", "", text) if re.fullmatch(r"\d\d(?:[\s.\-]?\d\d)+", text) else ""
        if len(code) != 2 * depth:
            return value, (
                f"{key}에 넣을 수 없는 값입니다: {_echo_input(str(raw))}. 단계마다 두 자리씩 넣으세요. "
                '예: {"major_code": "02", "middle_code": "02"}'
            )
        for index, upper in enumerate(levels[:depth]):
            part = code[2 * index: 2 * index + 2]
            given = cleaned.get(f"{upper}_code")
            if upper != level and given not in (None, "", part):
                return value, f"{key} {code}와 {upper}_code {_echo_input(str(given))}가 서로 맞지 않습니다."
            cleaned[f"{upper}_code"] = part
    # Only a name typed as one word needs the official spelling; the search ignores the marks in 경영·회계·사무.
    names = [
        key for key in cleaned
        if key in _NCS_SCOPE_FILTER_FIELDS and key.endswith("_name") and re.fullmatch(r"\w+", str(cleaned[key] or ""))
    ]
    if names:
        with open_db() as conn:
            for key in names:
                official = [
                    str(row[0])
                    for row in conn.execute(f"SELECT DISTINCT {key} FROM classifications")
                    if re.sub(r"\W", "", str(row[0] or "")) == cleaned[key]
                ]
                if len(official) == 1:
                    cleaned[key] = official[0]
    return cleaned, None


_CLASSIFICATION_LEVELS = (("major", "대분류"), ("middle", "중분류"), ("small", "소분류"), ("sub", "세분류"))
_CLASSIFICATION_LISTING_WORD_RE = re.compile(
    r"(?:NCS|국가직무능력표준|직무|능력단위|전체|모든|전부|목록|아래|하위|안|속)(?:의|에|에는|를|을|은|는|이|가)?"
    r"|(?:직무)?(?:대|중|소|세)?분류(?:체계|표|코드|목록)?(?:의|에|에는|를|을|은|는|이|가|별)?",
    re.IGNORECASE,
)


def _classification_listing_request(query: Any) -> dict[str, str] | None:
    """The filter behind 'NCS 분류체계 보여줘' ({}) and '대분류 경영회계사무 아래 뭐가 있어?'; None for a search."""
    text = " ".join(str(query or "").split())
    named_ncs = re.search(r"^(?:NCS|국가직무능력표준)(?![0-9A-Za-z])", text, re.IGNORECASE)
    if len(text) > 60 or not (named_ncs or "분류" in text):
        return None
    if not named_ncs and re.search(r"직무\s?분류", text):
        # 직무분류체계 is also what 직무분석 units are about.
        return None
    words = [word for word in (part.strip("?!.,~") for part in text.split()) if word]
    named = [
        word for word in words
        if not REQUEST_PREDICATE_RE.fullmatch(word) and not _CLASSIFICATION_LISTING_WORD_RE.fullmatch(word)
    ]
    if not named:
        return {}
    depth = next(
        (depth for depth, (_, label) in enumerate(_CLASSIFICATION_LEVELS, 1) if any(word.startswith(label) for word in words)),
        0,
    )
    if not depth:
        return None
    codes = [f"{level}_code" for level, _ in _CLASSIFICATION_LEVELS[:depth]]
    name = re.sub(r"\W", "", "".join(named)).casefold()
    with open_db() as conn:
        found = [
            row for row in conn.execute(
                f"SELECT DISTINCT {', '.join(codes)}, {_CLASSIFICATION_LEVELS[depth - 1][0]}_name AS name FROM classifications"
            )
            if re.sub(r"\W", "", str(row["name"] or "")).casefold() == name
        ]
    return {code: str(found[0][code]) for code in codes} if len(found) == 1 else None


def _classification_divisions(conn: sqlite3.Connection, classification_filter: Any) -> dict[str, Any] | None:
    """What to choose next when a classification list is too long: the 24 대분류, or the 중분류 of one."""
    wanted = _effective_ncs_scope_filter(classification_filter)
    chosen = next(
        (
            (level, label) for level, label in _CLASSIFICATION_LEVELS
            if not (wanted.get(f"{level}_code") or wanted.get(f"{level}_name"))
        ),
        None,
    )
    if chosen is None:
        return None
    level, label = chosen
    clauses: list[str] = []
    params: list[Any] = []
    for field, value in wanted.items():
        (exact_filter if field.endswith("_code") else like_filter)(clauses, params, field, value)
    rows = conn.execute(
        f"SELECT DISTINCT {level}_code AS code, {level}_name AS name FROM classifications "
        f"{'WHERE ' + ' AND '.join(clauses) if clauses else ''} ORDER BY 1, 2",
        params,
    ).fetchall()
    return {"level": level, "label": label, "items": [{"code": row["code"], "name": row["name"]} for row in rows]}


def _loose_code_note(classification_filter: Any) -> str | None:
    """A 중분류 number without its 대분류 matches the same number everywhere."""
    wanted = _effective_ncs_scope_filter(classification_filter)
    for (upper, upper_label), (level, label) in zip(_CLASSIFICATION_LEVELS, _CLASSIFICATION_LEVELS[1:]):
        code = wanted.get(f"{level}_code")
        if code and not (wanted.get(f"{upper}_code") or wanted.get(f"{upper}_name")):
            return (
                f"{upper}_code 없이 {level}_code만 넣어, 번호가 {_echo_input(code)}인 {label}를 여러 {upper_label}에서 "
                f"모두 찾았습니다. 한 곳만 보려면 {upper}_code도 함께 넣으세요."
            )
    return None


def _unresolved_scope_text(job_scope: Any, search_context: dict[str, Any], *, from_question: bool = False) -> str:
    candidates = [
        f"{candidate.get('path_label')}"
        f"({'-'.join(str(candidate[f'{level}_code']) for level, _ in _CLASSIFICATION_LEVELS if candidate.get(f'{level}_code'))})"
        for candidate in search_context.get("alternative_candidates") or []
        if isinstance(candidate, dict)
    ]
    similar = f"비슷한 분류: {'; '.join(candidates)}. " if candidates else ""
    if from_question:  # 시설관리 직무에 필요한 역량: the question names the job, nobody typed a job_scope
        return (
            f"'{_echo_input(job_scope)}'에 맞는 NCS 분류를 하나로 정하지 못했습니다. {similar}"
            "업무 이름으로 능력단위를 찾아 맞는 것을 고르거나, 분류를 알면 classification_filter에 코드를 넣으세요."
        )
    return (
        f"job_scope '{_echo_input(job_scope)}'에 맞는 NCS 분류를 하나로 정하지 못해 찾지 않았습니다. "
        + similar
        + "분류를 알면 classification_filter에 코드를 넣고, 모르면 job_scope를 빼고 업무 이름을 query에 넣어 찾으세요."
    )


def _classification_units(conn: sqlite3.Connection, classification: dict[str, Any]) -> list[dict[str, Any]]:
    """Every unit of one 세분류: the list a job description starts from."""
    return rows_to_dicts(
        conn.execute(
            f"""
            SELECT cu.unit_code, cu.unit_name_raw AS unit_name, cu.unit_level_raw AS unit_level
            FROM competency_units cu
            {unit_classification_join(conn)}
            WHERE c.classification_id = ?
            ORDER BY cu.unit_code
            """,
            (classification["classification_id"],),
        ).fetchall()
    )


def _unknown_classification_text(classification_filter: dict[str, Any] | None) -> str | None:
    """An empty result inside a classification that does not exist says nothing about the query."""
    wanted = _effective_ncs_scope_filter(classification_filter)
    if not wanted:
        return None
    with open_db() as conn:
        for row in conn.execute(f"SELECT DISTINCT {', '.join(wanted)} FROM classifications"):
            if all(
                str(value or "").strip().casefold() == wanted[key].casefold()
                if key.endswith("_code")
                else _ncs_search_boundary_match(value, wanted[key])
                for key, value in zip(wanted, row)
            ):
                return None
    return "없는 분류입니다: " + _echo_input(", ".join(f"{key}={value}" for key, value in wanted.items()))


def _direct_job_scope_filter(search_context: dict[str, Any]) -> dict[str, str] | None:
    """Build a hard filter for a resolved explicit direct-call job scope."""
    promoted = _source_backed_context_filter(search_context)
    if promoted:
        return promoted
    # Context text can reduce an otherwise exact source-backed job match's
    # confidence, but it must not turn a unique exact scope into a shadow-only
    # result. The resolver has already enforced its threshold and margin.
    if (
        search_context.get("status") != "resolved"
        or search_context.get("needs_context")
    ):
        return None
    selected = search_context.get("selected_candidate")
    if not isinstance(selected, dict):
        return None
    if not any(
        str(basis).startswith("job_scope_exact_")
        and str(basis).endswith("_name")
        for basis in selected.get("match_basis") or []
    ):
        return None
    codes = {
        f"{level}_code": str(selected[f"{level}_code"]).strip()
        for level in ("major", "middle", "small", "sub")
        if selected.get(f"{level}_code") is not None
        and str(selected[f"{level}_code"]).strip()
    }
    return codes or None


def _inferred_unresolved_job_scope_is_lexical(
    *,
    inferred_from_query: bool,
    search_context: dict[str, Any],
    supplied_filter: dict[str, Any] | None = None,
) -> bool:
    """Treat inferred 'X 직무에 필요한 역량' as framing when X is not a classification."""
    if not inferred_from_query or supplied_filter:
        return False
    return str(search_context.get("status") or "") == "unresolved"


def _ksa_results_for_units(
    unit_codes: list[str],
    *,
    limit: int,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Return source KSA rows belonging to the given competency units."""
    codes = [str(code) for code in unit_codes if code]
    if not codes or limit <= 0:
        return []
    placeholders = ",".join("?" for _ in codes)
    order_cases = " ".join(
        f"WHEN ce.unit_code = ? THEN {index}" for index in range(len(codes))
    )
    with open_db() as conn:
        classification_join = unit_classification_join(conn)
        rows = conn.execute(
            f"""
            SELECT ki.ksa_id, ki.ksa_type_name, ki.ksa_text_raw,
                   ce.element_id, ce.element_name_raw, ce.unit_code, cu.unit_name_raw,
                   c.major_code, c.major_name, c.middle_code, c.middle_name,
                   c.small_code, c.small_name, c.sub_code, c.sub_name, c.duty_order
            FROM ksa_items ki
            JOIN competency_elements ce ON ce.element_id = ki.element_id
            JOIN competency_units cu ON cu.unit_code = ce.unit_code
            {classification_join}
            WHERE ce.unit_code IN ({placeholders})
            ORDER BY CASE {order_cases} ELSE 99 END, ki.ksa_id
            LIMIT ? OFFSET ?
            """,
            (*codes, *codes, int(limit), max(int(offset), 0)),
        ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        path = unit_path(row)
        path.update(
            {
                "unit_code": row["unit_code"],
                "unit_name": row["unit_name_raw"],
                "element_id": row["element_id"],
                "element_name": row["element_name_raw"],
            }
        )
        results.append(
            {
                "type": "ksa",
                "id": row["ksa_id"],
                "text": row["ksa_text_raw"],
                "ksa_type": row["ksa_type_name"],
                "path": path,
                "match_mode": "unit_anchored",
            }
        )
    return results


def _prefer_unit_anchored_ksa(
    *,
    query: str,
    limit: int,
    offset: int,
    classification_filter: dict[str, Any] | None,
    lexical_result: dict[str, Any],
) -> dict[str, Any]:
    """Prefer KSA that belong to the units the same prompt already identified."""
    unit_result = search_ncs(
        query=query,
        scope="unit",
        limit=3,
        classification_filter=classification_filter,
    )
    unit_codes = [
        str(row.get("id"))
        for row in (unit_result.get("results") or [])
        if isinstance(row, dict) and row.get("type") == "unit" and row.get("id")
    ]
    if not unit_codes:
        return lexical_result
    anchored = _ksa_results_for_units(unit_codes, limit=limit, offset=offset)
    if not anchored:
        return lexical_result
    payload = dict(lexical_result)
    payload["results"] = anchored
    payload["returned"] = len(anchored)
    payload["match_mode"] = "unit_anchored"
    payload["match_mode_by_type"] = {"ksa": "unit_anchored"}
    payload["anchor_units"] = unit_codes
    return payload


def _merge_ncs_scope_filters(
    resolved_filter: dict[str, str],
    caller_filter: dict[str, str],
) -> dict[str, str]:
    """Keep the resolved path while retaining compatible caller constraints."""
    merged = dict(resolved_filter)
    for field, value in caller_filter.items():
        # A resolved code is authoritative for the explicit job scope. The
        # resolver has already checked that a duplicate caller constraint is
        # compatible, so retaining the resolved value prevents weakening it.
        merged.setdefault(field, value)
    return merged


def _ncs_scope_path_for_result(row: Any) -> dict[str, Any] | None:
    """Return structured classification path data without parsing display text."""
    if not isinstance(row, dict):
        return None
    path = row.get("path")
    if isinstance(path, dict):
        return path
    # Classification listing rows expose the path fields at the row root.
    if any(field in row for field in _NCS_SCOPE_FILTER_FIELDS):
        return row
    return None


def _ncs_scope_value_matches(field: str, expected: str, actual: Any) -> bool:
    if actual is None:
        return False
    expected_text = " ".join(str(expected).split()).casefold()
    actual_text = " ".join(str(actual).split()).casefold()
    if field.endswith("_name"):
        # Share the search boundary semantics (NFKC/casefold plus left lexical
        # boundary) so a name occurring inside another compound cannot pass.
        return _ncs_search_boundary_match(actual, expected) == 1
    return actual_text == expected_text


def _validate_ncs_search_scope_payload(
    result: dict[str, Any],
    classification_filter: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Reject handler payloads that cannot prove classification containment."""
    effective_filter = _effective_ncs_scope_filter(classification_filter)
    if not effective_filter:
        return None
    rows: list[Any] = []
    for key in ("results", "classifications"):
        value = result.get(key)
        if isinstance(value, list):
            rows.extend(value)
    violations: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        path = _ncs_scope_path_for_result(row)
        if path is None:
            violations.append({"index": index, "reason": "missing_structured_path"})
            continue
        mismatches = [
            field
            for field, expected in effective_filter.items()
            if not _ncs_scope_value_matches(
                field,
                expected,
                path.get(field)
                if field in path
                else path.get(field.removesuffix("_name")),
            )
        ]
        if mismatches:
            violations.append({"index": index, "fields": mismatches})
    if not violations:
        return None
    return {
        "schema": "ncs_scope_containment_v1",
        "status": "rejected",
        "classification_filter": effective_filter,
        "violations": violations,
        "checked_result_count": len(rows),
    }


def _annotate_filtered_ncs_no_evidence(
    response: dict[str, Any],
    classification_filter: dict[str, Any] | None,
    source_result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Make a filtered no-match explicit as non-evidence for downstream claims."""
    effective_filter = _effective_ncs_scope_filter(classification_filter)
    if not effective_filter:
        return response
    evidence_status = {
        "schema": "ncs_evidence_status_v1",
        "status": "filtered_no_match",
        "source_backed": False,
        "usable_as_evidence": False,
        "classification_filter": effective_filter,
    }
    response["evidence_status"] = evidence_status
    data = response.get("data")
    if isinstance(data, dict):
        data["evidence_status"] = evidence_status
        data["classification_filter"] = effective_filter
    response["classification_filter"] = effective_filter
    response["classification_filter_applied"] = True
    if isinstance(source_result, dict) and isinstance(
        source_result.get("classification_scope_invariant"), dict
    ):
        response["classification_scope_invariant"] = source_result[
            "classification_scope_invariant"
        ]
        if isinstance(data, dict):
            data["classification_scope_invariant"] = source_result[
                "classification_scope_invariant"
            ]
    response["ncs_evidence_guidance"] = (
        "Filtered NOT_FOUND means no source-backed NCS match was returned; "
        "do not use it as evidence for a downstream NCS-backed claim."
    )
    return response


@mcp.resource("ontology://schema")
def ontology_schema() -> str:
    """Return the NCS-SQF ontology schema and MVP modeling principles."""
    return json.dumps(ONTOLOGY_SCHEMA, ensure_ascii=False, indent=2)


@mcp.resource("ontology://gold/schema")
def gold_ontology_schema() -> str:
    """Return the active NCS Gold LPG vocabulary and serving guardrails."""

    from ncs_mcp.gold_lpg import (
        ALLOWED_NODE_IMPORT_GROUPS,
        ALLOWED_RELATIONSHIP_TYPES,
        GOLD_LPG_SCHEMA,
    )

    return json.dumps(
        {
            "schema": GOLD_LPG_SCHEMA,
            "node_groups": dict(sorted(ALLOWED_NODE_IMPORT_GROUPS.items())),
            "relationship_types": sorted(ALLOWED_RELATIONSHIP_TYPES),
            "authority": "SQLite source of truth; Neo4j Gold is an optional serving projection",
            "default_profile": "serving_core",
            "deep_evidence": "bounded on-demand",
            "human_approval_claim": False,
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.resource("ncs://gold/status")
def gold_runtime_status() -> str:
    """Return secret-free Gold/embedding readiness without backend I/O."""

    return json.dumps(_get_gold_mcp_facade().status(), ensure_ascii=False, indent=2)


@mcp.resource("sqf://mvp/management-support")
def management_support_mvp() -> str:
    """Return the first NCS-SQF ontology MVP scope: SQF management support duties."""
    with open_db() as conn:
        duties = query_sqf_duties(conn, mvp_only=True, limit=100)
    return json.dumps(
        {
            "mvp": ONTOLOGY_SCHEMA["mvp"],
            "sqf_duties": [sqf_summary(row) for row in duties],
            "note": (
                "경영지원 MVP는 SQF 02 경영·회계·사무 > 경영관리 > 경영지원과 "
                "NCS 02 경영·회계·사무를 먼저 연결한다."
            ),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.prompt()
def sqf_gap_report_prompt(
    target_job_name: str = MVP_JOB_NAME,
    target_level: str = "",
) -> str:
    """Create a Korean report prompt for NCS-SQF gap analysis."""
    level_text = target_level or "전체 관련 수준"
    return f"""
사용자의 보유 NCS 능력단위와 목표 SQF 직무수준을 비교해 역량 갭 분석 보고서를 작성하라.

목표 SQF 직무: {target_job_name}
목표 SQF 수준: {level_text}

보고서에는 다음을 포함하라:
1. 매칭된 SQF 직무수준과 직무정의
2. 충족한 NCS 능력단위
3. 부족한 NCS 능력단위와 우선순위
4. SQF 교육훈련, 자격, 경력 직접 근거
5. SQF 직접 근거가 없을 때 NCS 능력단위/KSA를 학습목표로 전환한 보완 추천
6. 매핑 confidence, review_status, evidence_text
7. 문서/OCR/HWP 청크 근거가 있으면 보고서 제목과 페이지 범위

주의: 이 결과는 공식 인정 판정이 아니라 근거 기반 추천/갭분석 보조 결과로 작성한다.
""".strip()


@mcp.tool(structured_output=False)
@guard_public_tool
def ncs_search(
    query: Annotated[str, Field(description="업무 이름이나 하는 일. 예: 급여, 시설 점검. 비우면 분류 목록")] = "",
    scope: Annotated[str, Field(description="unit(능력단위), element(요소), criteria(수행준거), ksa(지식·기술·태도), all")] = "all",
    limit: Annotated[int, Field(description="받을 개수")] = 20,
    offset: Annotated[int, Field(description="건너뛸 개수. 다음 쪽을 볼 때")] = 0,
    classification_filter: Annotated[dict[str, Any] | None, Field(
        description='이 분류 안에서만 찾기. 번호를 모르면 이름으로. 예: {"major_name": "정보통신"}, {"major_code": "02", "middle_code": "02"}'
    )] = None,
    context_text: Annotated[str | None, Field(max_length=500, description="부서나 상황 설명. 분류를 고를 때만 참고")] = None,
    job_scope: Annotated[str | None, Field(
        max_length=100, description="공식 분류나 능력단위 이름과 같은 직무 이름. 모르면 비우기"
    )] = None,
) -> dict[str, Any]:
    """업무에 맞는 NCS 능력단위와 코드를 찾습니다. 직무기술서, 채용, 업무 정리의 첫 조회입니다. Search NCS units.

    업무가 여럿이면 하나씩 나눠 부르고, 찾은 코드는 ncs_unit_detail로 엽니다.
    "대분류 02 안에서만"처럼 범위를 정한 요청은 classification_filter에 넣습니다.
    결과의 뜻은 함께 나온 분류경로 안에서만 씁니다. 분류 안에서 결과가 없는 것은 근거가 되지 않습니다.
    """
    scope_text = str(scope or "all").strip()
    normalized_scope = _SEARCH_SCOPE_ALIASES.get(scope_text.lower())
    if normalized_scope is None:
        return error_response(
            "invalid_tool_parameters",
            tool_name="ncs_search",
            message=f"scope에 넣을 수 없는 값입니다: {_echo_input(scope_text)}. 쓸 수 있는 값: all, unit, element, criteria, ksa",
            allowed=["all", "unit", "element", "criteria", "ksa"],
        )
    unknown_filters = sorted(
        str(key) for key in (classification_filter or {}) if key not in _NCS_SCOPE_FILTER_FIELDS
    )
    if unknown_filters:
        # Dropping an unknown key would search every major while looking filtered.
        return error_response(
            "invalid_tool_parameters",
            tool_name="ncs_search",
            message=(
                f"classification_filter에 없는 항목입니다: {_echo_input(', '.join(unknown_filters))}. "
                f"쓸 수 있는 항목: {', '.join(_NCS_SCOPE_FILTER_FIELDS)}"
            ),
            allowed=list(_NCS_SCOPE_FILTER_FIELDS),
        )
    classification_filter, filter_problem = _classification_filter_input(classification_filter)
    if filter_problem:
        return error_response("invalid_tool_parameters", tool_name="ncs_search", message=filter_problem)
    normalized_context, normalized_job_scope = normalize_search_context_inputs(
        context_text=context_text,
        job_scope=job_scope,
    )
    if (
        query and normalized_scope in ("all", "unit")
        and not normalized_job_scope and not _effective_ncs_scope_filter(classification_filter)
    ):
        listing = _classification_listing_request(query)
        if listing is not None:
            query, classification_filter = "", listing
    if query and normalized_scope in ("all", "unit") and not normalized_job_scope and asks_without_a_job(_NCS_SEARCH_SET_ASIDE.sub("", query)):
        if not _effective_ncs_scope_filter(classification_filter):
            return _no_job_response(query)
        query = ""  # the classification is the job: list its units
    filter_note = _loose_code_note(classification_filter)
    inferred_query_job_scope = False
    original_query = query
    if query and not normalized_job_scope:
        # Direct calls may omit discovery. Reuse only the bounded grammatical
        # extraction used by the router; bare lexical tasks remain unscoped.
        inferred_route = route_ncs_query(
            query,
            available_tool_names=tool_registry.NCS_EXECUTABLE_TOOL_NAMES,
        )
        inferred_context = inferred_route.get("classification_context") or {}
        if (
            inferred_route.get("tool") == "ncs_search"
            and inferred_context.get("source") == "explicit_query_job_scope"
        ):
            inferred_params = inferred_route.get("params") or {}
            inferred_scope = inferred_params.get("job_scope")
            _, normalized_job_scope = normalize_search_context_inputs(
                job_scope=inferred_scope,
            )
            if normalized_job_scope:
                stripped_subject = strip_job_need_competency_tail(original_query)
                if job_need_subject_matches_extracted_scope(
                    original_query, normalized_job_scope
                ):
                    query = stripped_subject
                    inferred_query_job_scope = True
                    # Preserve query-derived provenance when the direct facade
                    # re-enters search_ncs.  The promoted filter remains the hard
                    # boundary, while search_context can still report that the
                    # scope came from the explicit natural-language request.
                    job_scope = normalized_job_scope
                else:
                    # The 4-token extractor captured a suffix of a longer
                    # subject. Search the full framed subject; do not promote
                    # that suffix as a classification filter.
                    query = stripped_subject
                    inferred_query_job_scope = False
                    job_scope = None
                    normalized_job_scope = None
    supplied_filter = _effective_ncs_scope_filter(classification_filter)
    lexical_inferred_scope = False
    if normalized_job_scope:
        # Direct calls do not carry a discovery fingerprint. Resolve the same
        # source-backed exact scope used by the route layer, promote it to a
        # hard filter, and fail closed for ambiguity/conflict. Query-inferred
        # "X 직무에 필요한 역량" is request framing: if X is not an exact
        # classification or unit name, search X lexically instead of returning
        # empty. Caller-supplied scopes still fail closed.
        with open_db() as conn:
            direct_context = resolve_ncs_search_context(
                conn,
                context_text=normalized_context,
                job_scope=normalized_job_scope,
                classification_filter=supplied_filter or None,
            )
        promoted_filter = _direct_job_scope_filter(direct_context)
        if direct_context.get("needs_context") or not promoted_filter:
            if _inferred_unresolved_job_scope_is_lexical(
                inferred_from_query=inferred_query_job_scope,
                search_context=direct_context,
                supplied_filter=supplied_filter,
            ):
                lexical_inferred_scope = True
                query = strip_job_need_competency_tail(original_query)
                normalized_job_scope = None
                job_scope = None
                classification_filter = supplied_filter or None
            else:
                refusal = error_response(
                    "route_context_required",
                    message=_unresolved_scope_text(
                        normalized_job_scope, direct_context, from_question=inferred_query_job_scope
                    ),
                    search_context=direct_context,
                )
                refusal["error"]["job_name"] = normalized_job_scope
                return refusal
        else:
            classification_filter = _merge_ncs_scope_filters(
                promoted_filter,
                supplied_filter,
            )
    if not query:
        filter_kwargs = {
            key: value
            for key, value in (classification_filter or {}).items()
            if key in {
                "major_code",
                "major_name",
                "middle_code",
                "middle_name",
                "small_code",
                "small_name",
                "sub_code",
                "sub_name",
            }
        }
        result = list_classifications(limit=limit, **filter_kwargs)
        rows = result.get("classifications", [])
        if not rows:
            unknown_classification = _unknown_classification_text(classification_filter)
            response = not_found_response(unknown_classification or "NCS 분류 목록을 찾을 수 없습니다.")
            if unknown_classification:
                response["error"]["unknown_classification"] = True
            with open_db() as conn:
                response["search_context"] = resolve_ncs_search_context(
                    conn,
                    context_text=context_text,
                    job_scope=job_scope,
                    classification_filter=classification_filter,
                )
            return _annotate_filtered_ncs_no_evidence(response, classification_filter)
        containment = _validate_ncs_search_scope_payload(result, classification_filter)
        if containment is not None:
            return error_response(
                "search_scope_containment_violation",
                message="NCS classification results did not satisfy the effective filter.",
                scope_containment=containment,
            )
        with open_db() as conn:
            search_context = resolve_ncs_search_context(
                conn,
                context_text=context_text,
                job_scope=job_scope,
                classification_filter=classification_filter,
            )
            units = _classification_units(conn, rows[0]) if result.get("total_count") == 1 else []
            divisions = (
                _classification_divisions(conn, classification_filter)
                if int(result.get("total_count") or 0) > len(rows) else None
            )
        return tool_response(
            {
                "query": query,
                "scope": "classification",
                "classifications": rows,
                "total_count": result.get("total_count", len(rows)),
                **({"units": units} if units else {}),
                **({"divisions": divisions} if divisions else {}),
                **({"filter_note": filter_note} if filter_note else {}),
                "search_context": search_context,
            },
            audit={
                "data_sources": ["classifications", "competency_units"],
                "returned": len(rows),
                "generated_at": now_utc(),
            },
            include_data_alias=False,
        )
    result = search_ncs(
        query=query,
        scope=normalized_scope,
        limit=limit,
        offset=offset,
        classification_filter=classification_filter,
        context_text=context_text,
        job_scope=job_scope,
    )
    if normalized_scope == "ksa":
        result = _prefer_unit_anchored_ksa(
            query=query,
            limit=limit,
            offset=offset,
            classification_filter=classification_filter,
            lexical_result=result,
        )
    if inferred_query_job_scope:
        # The hard filter was resolved from the explicit query before this
        # handler re-entered the lower-level search function.  Restore that
        # provenance in the public context instead of presenting the promoted
        # filter as if it had been supplied independently by the caller.
        search_context = result.get("search_context")
        if isinstance(search_context, dict):
            policy = dict(search_context.get("policy") or {})
            policy.update(
                query_inference_allowed=True,
                query_inference_boundary="explicit_job_need_competency_pattern",
                soft_prior_source="explicit_query_job_scope",
                hard_filter_source=(
                    None
                    if lexical_inferred_scope
                    else "source_backed_exact_job_scope"
                ),
                rollout_phase=(
                    "lexical_subject_fallback"
                    if lexical_inferred_scope
                    else "guarded_exact_scope"
                ),
            )
            search_context["policy"] = policy
    if scope_text.lower() != normalized_scope:
        result["scope_note"] = (
            f"scope `{_echo_input(scope_text)}`은(는) `{normalized_scope}`(으)로 찾았습니다. "
            "쓸 수 있는 값: all, unit, element, criteria, ksa"
        )
    if filter_note:
        result["filter_note"] = filter_note
    partial = partial_unit_matches(result, classification_filter) if normalized_scope in ("all", "unit") else []
    if partial:
        fields = ("type", "id", "text", "unit_level", "path", "matched_tokens", "task_evidence_words")
        result["partial_unit_matches"] = [{key: row[key] for key in fields if row.get(key)} for row in partial]
    rows = result.get("results", [])
    invariant = result.get("classification_scope_invariant")
    if isinstance(invariant, dict) and invariant.get("ok") is False:
        return error_response(
            "search_scope_containment_violation",
            message="NCS search failed its post-query classification scope invariant.",
            scope_containment=invariant,
        )
    if not rows:
        resolved = (result.get("search_context") or {}).get("status") == "resolved"
        unknown_classification = None if resolved else _unknown_classification_text(classification_filter)
        response = not_found_response(
            unknown_classification or f"NCS 검색 결과가 없습니다: {_echo_input(query)}"
        )
        if unknown_classification:
            response["error"]["unknown_classification"] = True
        elif not classification_filter and _UNIT_CODE_RE.match(str(query).strip()):
            response["error"].update(_unit_code_hint(query), unknown_unit_code=True)
        elif shorter := shorter_query(query, classification_filter):
            response["error"]["shorter_query"] = shorter
        response["search_context"] = result.get("search_context")
        return _annotate_filtered_ncs_no_evidence(
            response, classification_filter, source_result=result
        )
    containment = _validate_ncs_search_scope_payload(result, classification_filter)
    if containment is not None:
        return error_response(
            "search_scope_containment_violation",
            message="NCS search results did not satisfy the effective filter.",
            scope_containment=containment,
        )
    return tool_response(
        result,
        audit={
            "data_sources": [
                "classifications",
                "competency_units",
                "competency_elements",
                "performance_criteria",
                "ksa_items",
            ],
            "returned": len(rows),
            "classification_filter_applied": bool(
                result.get("classification_filter_applied")
            ),
            "generated_at": now_utc(),
        },
        include_data_alias=False,
    )


_UNIT_CODE_RE = re.compile(r"^(\d{10})(?:_[0-9A-Za-z]+)?$")


def _resolve_unit_code_input(unit_code: Any) -> tuple[str, list[str]]:
    """Return the stored code for a user-typed one, plus same-number versions.

    A bare 10-digit code resolves only when exactly one version exists. A code
    that names another version is never swapped silently; its stored versions are
    returned as candidates instead.
    """
    text = unicodedata.normalize("NFKC", str(unit_code or "")).strip()
    with open_db() as conn:
        if conn.execute(
            "SELECT 1 FROM competency_units WHERE unit_code = ?", (text,)
        ).fetchone():
            return text, []
        match = _UNIT_CODE_RE.match(text)
        if not match:
            return text, []
        base = match.group(1)
        versions = [
            str(row["unit_code"])
            for row in conn.execute(
                "SELECT unit_code FROM competency_units "
                "WHERE unit_code >= ? AND unit_code < ? ORDER BY unit_code",
                (f"{base}_", f"{base}`"),
            )
        ]
    if text == base and len(versions) == 1:
        return versions[0], []
    return text, versions


def _unit_code_hint(unit_code: Any) -> dict[str, Any]:
    """What a code without a result does name: a served unit, its stored versions, or its 세분류."""
    code, versions = _resolve_unit_code_input(unit_code)
    if versions:
        return {"unit_code_candidates": versions}
    levels = re.match(r"(\d\d)(\d\d)(\d\d)(\d\d)(?=\d\d(?!\d)|\D|$)", code)
    if not levels:
        return {}
    prefix = "".join(levels.groups())
    with open_db() as conn:
        units = f"SELECT c.sub_name FROM competency_units cu {unit_classification_join(conn)} WHERE "
        if conn.execute(units + "cu.unit_code = ?", (code,)).fetchone():
            return {"registered_unit_code": code}
        row = conn.execute(units + "cu.unit_code >= ? AND cu.unit_code < ? LIMIT 1", (prefix, f"{prefix}:")).fetchone()
    if row is None:
        return {}
    codes = dict(zip(("major_code", "middle_code", "small_code", "sub_code"), levels.groups()))
    return {"unit_classification": {"name": str(row[0]), "codes": codes}}


def _unit_not_found_response(unit_code: Any, versions: list[str]) -> dict[str, Any]:
    text = _echo_input(unit_code)
    classification = None if versions else _unit_code_hint(unit_code).get("unit_classification")
    if versions:
        message = (
            f"NCS 능력단위를 찾을 수 없습니다: {text}. "
            f"같은 번호로 등록된 코드: {', '.join(versions)}"
        )
    elif not text:
        message = "능력단위코드가 비어 있습니다. ncs_search로 능력단위를 찾아 코드를 넣으세요."
    elif classification and re.fullmatch(r"\d{8}", text):
        message = f"{text}은(는) 세분류 '{classification['name']}'의 코드입니다. 이 세분류의 능력단위에서 하나를 고르세요."
    elif classification:
        message = (
            f"NCS 능력단위를 찾을 수 없습니다: {text}. "
            f"세분류 '{classification['name']}'에 이 번호의 능력단위가 없습니다."
        )
    else:
        message = (
            f"NCS 능력단위를 찾을 수 없습니다: {text}. "
            "능력단위 이름이나 업무 표현은 ncs_search로 먼저 찾아 코드를 확인하세요."
        )
    response = not_found_response(message)
    response["error"]["unit_code_candidates"] = versions
    if classification:
        response["error"]["unit_classification"] = classification
    return response


@mcp.tool(structured_output=False)
@guard_public_tool
def ncs_unit_detail(
    unit_code: Annotated[str, Field(description="능력단위코드. 예: 0202020103_23v4 또는 0202020103")],
    include: Annotated[list[str] | None, Field(description='예: ["criteria"]. 비우면 요소, 수행준거, KSA')] = None,
    text_version: Annotated[str, Field(description="raw(원문), refined(다듬은 글), both")] = "raw",
) -> dict[str, Any]:
    """능력단위 하나의 수행준거·KSA·훈련·자격 근거를 조회합니다. Return one NCS unit in detail.

    include: elements, criteria, ksa, training, qualification 중 골라 넣습니다.
    수행준거 전체는 include=["criteria"], KSA 전체는 include=["ksa"]로 받습니다.
    """
    include_set = set(include or ["elements", "criteria", "ksa"])
    unknown_includes = sorted(include_set - set(PUBLIC_UNIT_DETAIL_INCLUDES))
    if unknown_includes:
        return error_response(
            "invalid_tool_parameters",
            tool_name="ncs_unit_detail",
            message=(
                f"include에 넣을 수 없는 값입니다: {_echo_input(', '.join(map(str, unknown_includes)))}. "
                f"쓸 수 있는 값: {', '.join(PUBLIC_UNIT_DETAIL_INCLUDES)}"
            ),
            allowed=list(PUBLIC_UNIT_DETAIL_INCLUDES),
        )
    requested_unit_code = unit_code
    unit_code, versions = _resolve_unit_code_input(unit_code)
    result = get_unit_structure(unit_code, text_version=text_version)
    if has_not_found_error(result):
        return _unit_not_found_response(requested_unit_code, versions)
    if unit_code != str(requested_unit_code).strip():
        result["query_resolution"] = {
            "input_unit_code": str(requested_unit_code).strip(),
            "resolved_unit_code": unit_code,
        }
    # criteria and ksa live under elements, so asking for either keeps the elements.
    if not include_set & {"elements", "criteria", "ksa"}:
        result.pop("elements", None)
    elif result.get("elements"):
        for element in result["elements"]:
            if "criteria" not in include_set:
                element.pop("performance_criteria", None)
            if "ksa" not in include_set:
                element.pop("ksa", None)
    with open_db() as conn:
        if "training" in include_set:
            result["training_courses"] = training_search_courses(
                conn,
                unit_code=unit_code,
                limit=3,
                compact=True,
            )
        if "qualification" in include_set:
            qualification_links = qualification_search_links(
                conn, unit_code=unit_code, limit=PUBLIC_UNIT_QUALIFICATION_ROWS + 1
            )
            more_qualifications = len(qualification_links) > PUBLIC_UNIT_QUALIFICATION_ROWS
            qualification_links = qualification_links[:PUBLIC_UNIT_QUALIFICATION_ROWS]
            qualification_fields = (
                "unit_code",
                "jm_cd",
                "jm_nm",
                "exam_insti_nm",
                "compe_unit_name",
                "organ_std_ver_cd",
                "ablt_unit_typ_cd",
                "ablt_unit_typ_nm",
                "min_edu_trng_tm",
                "confidence_score",
                "review_status",
            )
            result["qualification_links"] = [
                {field: row.get(field) for field in qualification_fields}
                for row in qualification_links
            ]
    render_source = {
        **result,
        "more_qualifications": "qualification" in include_set and more_qualifications,
        "evidence_focus": "elements" not in include_set and not {"criteria", "ksa"} <= include_set,
    }
    result = _project_public_unit_detail(result)
    return tool_response(
        result,
        render_source=render_source,
        audit={
            "data_sources": [
                "competency_units",
                "competency_elements",
                "performance_criteria",
                "ksa_items",
                "ncs_training_courses",
                "ncs_qualification_items",
            ],
            "generated_at": now_utc(),
        },
        include_data_alias=False,
    )


def _training_subject(conn: Any, query: Any) -> str:
    """'신입 인사 담당자가 들을 교육과정 추천해줘' -> '인사'"""
    text = _clean_markdown_text(query)
    if len(text) > 300:
        return text
    text = re.sub(r"^(?:신입|초보)\s+", "", without_requester(text))
    return job_of_department(conn, requested_subject(conn, text, also=TRAINING_REQUEST_WORD_RE))


def _training_courses_for_job(query: str, *, limit: int, link_limit: int) -> dict[str, Any] | None:
    """Courses for a phrase no course is named after: 채용 교육, 면접관 교육."""
    with open_db() as conn:
        subject = _training_subject(conn, query)
    if subject != _clean_markdown_text(query):
        result = search_training_courses(query=subject, limit=limit, link_limit=link_limit)
        if result.get("training_courses"):
            result["query_resolution"] = {"input_query": query, "resolved_query": subject}
            return result
    units = search_ncs(query=subject, scope="unit", limit=20).get("results", [])
    codes = [str(row["id"]) for row in units if row.get("type") == "unit"]
    if not codes:
        return None
    result = search_training_courses(unit_codes=codes, limit=limit, link_limit=link_limit)
    if not result.get("training_courses"):
        return None
    result["query"] = query
    result["query_resolution"] = {"input_query": query, "resolved_query": subject, "method": "units_found_by_search"}
    return result


@mcp.tool(structured_output=False)
@guard_public_tool
def ncs_training(
    query: Annotated[str | None, Field(description="과정 이름에 들어 있는 말")] = None,
    training_course_id: Annotated[int | None, Field(description="과정 ID. 넣으면 그 과정 하나만")] = None,
    limit: Annotated[int, Field(description="받을 개수")] = 20,
    link_limit: Annotated[int, Field(description="과정마다 보일 능력단위 수")] = DEFAULT_COURSE_LINK_LIMIT,
) -> dict[str, Any]:
    """과정 이름으로 NCS 훈련과정을 찾거나 과정 ID로 상세를 조회합니다. Search NCS training courses.

    업무에 맞는 교육을 골라 달라는 요청에는 recommend_training_for_task를 씁니다.
    """
    if training_course_id is not None:
        result = get_training_course(training_course_id, link_limit=link_limit)
        if has_not_found_error(result):
            return not_found_response(f"훈련과정을 찾을 수 없습니다: {training_course_id}. 과정ID는 ncs_training(query=과정명)으로 찾으세요.")
        return result
    result = search_training_courses(query=query, limit=limit, link_limit=link_limit)
    rows = result.get("training_courses") or result.get("data", {}).get("training_courses", [])
    if not rows and query:
        found = _training_courses_for_job(query, limit=limit, link_limit=link_limit)
        if found:
            return found
    if not rows:
        return not_found_response(f"훈련과정 검색 결과가 없습니다: {_echo_input(query)}".strip())
    return result


_ANALYSIS_MODE_LABELS = {
    "career_path": "경력개발경로",
    "qualification": "자격",
    "job_base": "직업기초능력",
    "ontology": "온톨로지 개념",
}
_ANALYSIS_MODE_TABLES = {
    "career_path": ("ncs_career_paths",),
    "qualification": ("ncs_unit_qualification_links", "ncs_qualification_items"),
    "job_base": ("ncs_unit_job_base_links", "ncs_job_base_competencies"),
    "ontology": ("ontology_concepts",),
}


def _analysis_data_missing(mode: Any) -> bool:
    """This database holds no row of the kind at all, so no other question will find one."""
    tables = _ANALYSIS_MODE_TABLES.get(mode, ())
    with open_db() as conn:
        for table in tables:
            try:
                if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return False
            except sqlite3.OperationalError:  # A compact database may leave the table out.
                continue
    return bool(tables)


_ANALYSIS_MODE_ALIASES = {
    "경력개발경로": "career_path",
    "경력경로": "career_path",
    "자격": "qualification",
    "자격증": "qualification",
    "직업기초능력": "job_base",
    "온톨로지": "ontology",
    "개념": "ontology",
}
_UNIT_ANALYSIS_MODES = {
    "career_path": "career_paths",
    "qualification": "qualification_links",
    "job_base": "job_base_links",
}
_ANALYSIS_REQUEST_WORD_RE = re.compile(
    r"(?:(?:과정평가형|국가기술)?자격(?:증|정보)?|과정평가형|직업기초능력|경력개발경로|경력경로|연계|정보)(?:을|를|은|는|이|가|의)?"
    r"|(?:조회|검색|확인)(?:하기)?|알려|보여|찾아"
    r"|(?:뭐|무엇|뭘|어떤)(?:가|이|을|를)?|좋(?:아|을까|은지|나)요?|필수|필요|필요한|요구되는|유리한|좋은|맞는|관련|(?:따|취득해|있어)야|(?:따|있으|취득하)면|딸|취득할"
)


def _analysis_subjects(query: Any) -> list[str]:
    """Drop request words from the end one at a time, longest name first.

    '정보처리기사 자격 조회' -> ['정보처리기사 자격', '정보처리기사']
    """
    text = without_requester(_clean_markdown_text(query))
    subjects = request_subjects(text, also=_ANALYSIS_REQUEST_WORD_RE)
    # 인력채용의 직업기초능력
    owner = re.sub(r"(?<=[가-힣]{2})의$", "", subjects[-1] if subjects else text)
    return subjects if owner in (*subjects, text) else [*subjects, owner]


def _run_unit_analysis(
    mode: str, *, query: str | None, unit_code: str | None, limit: int
) -> tuple[dict[str, Any], list[Any]]:
    if mode == "career_path":
        result = search_career_paths(query=query, unit_code=unit_code, limit=limit)
    elif mode == "qualification":
        result = search_qualification_items(unit_code=unit_code, qualification_name=query, limit=limit)
    elif mode == "job_base":
        result = search_job_base_competencies(unit_code=unit_code, competency_name=query, limit=limit)
    else:
        return {}, []
    key = _UNIT_ANALYSIS_MODES[mode]
    return result, result.get(key) or result.get("data", {}).get(key, [])


def _names_split_the_word(items: list[Any], word: str | None) -> bool:
    """True when no qualification name has the word itself: 전산 is not in 설비보전산업기사, 회계 is in 전산회계운용사."""
    word = _clean_markdown_text(word)
    if not word or not re.fullmatch(r"[가-힣]{2,3}", word):
        return False
    names = {str(row.get("jm_nm") or "") for row in items if isinstance(row, dict)}
    fronts = {re.search(r"[0-9A-Za-z가-힣]*$", name[: hit.start()]).group() for name in names for hit in re.finditer(word, name)}
    if not fronts or "" in fronts:
        return False
    with open_db() as conn:
        lexicon = _ncs_search_unit_lexicon(conn)
    return not any(len(front) > 1 and lexicon.has_word(front) for front in fronts)


def _retry_unit_analysis(
    mode: str, *, query: str, unit_code: str | None, limit: int, fallback: dict[str, Any]
) -> tuple[dict[str, Any], list[Any]]:
    """Retry an empty lookup with the bare name, then with the unit it is about."""
    subjects = _analysis_subjects(query)
    subject = subjects[-1] if subjects else _clean_markdown_text(query)
    for candidate in subjects:
        result, items = _run_unit_analysis(mode, query=candidate, unit_code=unit_code, limit=limit)
        if items and not (mode == "qualification" and _names_split_the_word(items, candidate)):
            result["query_resolution"] = {
                "input_query": query,
                "resolved_query": candidate,
                "method": "request_words_removed",
            }
            return result, items
    if unit_code:
        # The question often repeats the unit (인력채용 자격증); its code already answers it.
        result, items = _run_unit_analysis(mode, query=None, unit_code=unit_code, limit=limit)
        if items:
            result["query_resolution"] = {"input_query": query, "method": "unit_code_only"}
        return (result, items) if items else (fallback, [])
    found = search_ncs(query=subject, scope="unit", limit=1)
    match = next((row for row in found.get("results", []) if row.get("type") == "unit" and row.get("id")), None)
    if match is None:
        return fallback, []
    name = str(match.get("text") or "")
    # Only job_base always had this fallback; for the others a loosely related
    # unit would answer a question nobody asked.
    read_as = (found.get("unit_query_terms") or {}).get("terms") or []
    path = match.get("path") if isinstance(match.get("path"), dict) else {}
    about = {re.sub(r"\s+", "", word) for word in (subject, *(read_as if len(read_as) == 1 else ()))}  # 경비원 was read as 경비
    named = [re.sub(r"\s+", "", str(text or "")) for text in (name, path.get("sub_name"))]
    if mode != "job_base" and not any(word in text for word in about for text in named):
        return fallback, []
    result, items = _run_unit_analysis(mode, query=None, unit_code=str(match["id"]), limit=limit)
    if items:
        result["query_resolution"] = {
            "input_query": query,
            "resolved_unit_code": str(match["id"]),
            "method": "ncs_unit_name_fallback",
        }
        if mode != "job_base":
            result["query_resolution"]["resolved_unit_name"] = name
    return result, items


def _job_base_factors_for_unit(unit_code: str, *, competency_name: str | None = None) -> dict[str, list[str]]:
    with open_db() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT c.competency_name, f.factor_name
            FROM ncs_unit_job_base_links l
            JOIN ncs_job_base_competencies c ON c.job_base_competency_id = l.job_base_competency_id
            LEFT JOIN ncs_job_base_factors f ON f.job_base_factor_id = l.job_base_factor_id
            WHERE l.unit_code = ? AND c.competency_name LIKE ?
            ORDER BY c.competency_name, f.factor_name
            """,
            (unit_code, f"%{competency_name or ''}%"),
        ).fetchall()
    factors: dict[str, list[str]] = {}
    for row in rows:
        factors.setdefault(str(row["competency_name"]), []).extend(
            [str(row["factor_name"])] if row["factor_name"] else []
        )
    return factors


@mcp.tool(structured_output=False)
@guard_public_tool
def ncs_analysis(
    mode: Annotated[str, Field(description=(
        "qualification(자격증), career_path(경력개발경로), job_base(직업기초능력), ontology(KSA 개념), "
        "internal_role(사내 직무), semantic(업무 문장)"
    ))],
    query: Annotated[str | None, Field(description="업무 이름. 예: 급여")] = None,
    unit_code: Annotated[str | None, Field(description="능력단위코드. query 대신")] = None,
    concept_type: Annotated[str | None, Field(description="ontology: knowledge, skill, attitude")] = None,
    limit: Annotated[int, Field(description="받을 개수")] = 20,
    internal_role_id: Annotated[str | None, Field(description="internal_role: 사내 직무 ID")] = None,
    summary: Annotated[bool, Field(description="internal_role: 요약만")] = True,
    entity_kind: Annotated[str, Field(description="semantic: 찾을 자료 종류")] = "performance_criterion",
    top_k: Annotated[int, Field(description="semantic: 후보 수")] = 5,
    include_training: Annotated[bool, Field(description="internal_role: 교육도 함께")] = False,
    training_limit: Annotated[int, Field(description="internal_role: 교육 수, 1~5")] = 3,
) -> dict[str, Any]:
    """업무나 능력단위에 이어진 자격증, 경력개발경로, 직업기초능력을 조회합니다. Qualifications, career paths, job-base.

    분류 목록이나 능력단위 찾기는 ncs_search입니다.
    """
    mode_text = _echo_input(mode)
    mode = _ANALYSIS_MODE_ALIASES.get(re.sub(r"\s+", "", str(mode or "")).lower(), mode)
    requested_unit_code = unit_code
    if unit_code is not None and mode in _UNIT_ANALYSIS_MODES:
        unit_code, versions = _resolve_unit_code_input(unit_code)
        if versions or not unit_code:
            return _unit_not_found_response(requested_unit_code, versions)
    if (
        # 자격증 알려줘 and 직업기초능력 name no job; 경력 by itself may be the 경력지도 job.
        mode in _UNIT_ANALYSIS_MODES and query and not unit_code and names_no_job(query, EVIDENCE_ANALYSIS)
        and (" " in str(query).strip() or not names_no_job(query, STRUCTURE_SEARCH))
    ):
        return error_response("missing_task_locator", message=_JOB_NAME_MISSING)
    result, items = _run_unit_analysis(mode, query=query, unit_code=unit_code, limit=limit)
    if mode in _UNIT_ANALYSIS_MODES:
        split = bool(query and items) and mode == "qualification" and _names_split_the_word(items, query)
        if query and (not items or split):
            retried, found = _retry_unit_analysis(mode, query=query, unit_code=unit_code, limit=limit, fallback=result)
            result, items = (retried, found) if found else (result, items)
            if split and not found:
                # 계장 in 기계장치제어 is an accident and 유통 in 패션제품유통 is not: the reader has to look.
                result["match_note"] = (
                    f"자격명에 '{_echo_input(query)}'이(가) 다른 말의 일부로 들어 있을 수 있습니다. 찾는 자격이 맞는지 이름을 확인하세요."
                )
        if items:
            codes = {str(row.get("unit_code")) for row in items if row.get("unit_code")}
            if mode == "job_base" and len(codes) == 1 and (unit_code or result.get("query_resolution")):
                resolution = result.get("query_resolution")
                name = resolution.get("resolved_query") if isinstance(resolution, dict) else query if unit_code else None
                result["competency_factors"] = _job_base_factors_for_unit(next(iter(codes)), competency_name=name)
            if mode != "job_base" and len(items) >= clamp_limit(limit, default=20, maximum=200):
                result["limit_note"] = f"limit {len(items)}건까지만 조회했습니다. 더 있을 수 있으니 limit을 늘리거나 이름을 좁히세요."
            if mode_text != mode:
                result["mode_note"] = f"`{mode_text}`은(는) `{mode}`(으)로 조회했습니다."
    elif mode == "ontology":
        result = search_ontology_concepts(
            query=query,
            concept_type=concept_type,
            limit=limit,
        )
        items = result.get("concepts") or result.get("data", {}).get("concepts", [])
    elif mode == "internal_role":
        context = _get_gold_mcp_facade().internal_role_context(
            internal_role_id or "",
            summary=summary,
            limit=limit,
        )
        chain: dict[str, Any] = {
            "status": "not_requested",
            "source": "internal_role_context",
            "next_tool": "recommend_training_for_task",
            "planning_tool": "plan_ncs_education_path",
            "read_only": True,
            "save": False,
            "results": [],
        }
        if include_training:
            try:
                if isinstance(training_limit, bool):
                    raise ValueError
                bounded_training_limit = int(training_limit)
                if not 1 <= bounded_training_limit <= 5:
                    raise ValueError
            except (TypeError, ValueError):
                return error_response(
                    "invalid_training_limit",
                    training_limit=training_limit,
                    allowed_range=[1, 5],
                )
            if context.get("status") != "ok":
                chain.update(
                    status="unavailable",
                    fallback="Gold role context unavailable; no NCS/KSA or course was inferred.",
                )
            else:
                rows_container = context.get("context")
                rows = (
                    rows_container.get("rows", [])
                    if isinstance(rows_container, dict)
                    else []
                )
                targets: list[dict[str, str]] = []
                seen_targets: set[tuple[str, str]] = set()
                for row in rows if isinstance(rows, list) else []:
                    if not isinstance(row, dict):
                        continue
                    unit = str(row.get("competency_unit_code") or "").strip()
                    job = str(row.get("ncs_job_name") or "").strip()
                    target = {"unit_code": unit} if unit else {"query": job} if job else None
                    if target is None:
                        continue
                    key = next(iter(target.items()))
                    if key in seen_targets:
                        continue
                    seen_targets.add(key)
                    targets.append(target)
                    if len(targets) >= 3:
                        break
                if not targets:
                    chain.update(
                        status="no_alignment_evidence",
                        fallback="No aligned NCS job or unit was available for training lookup.",
                    )
                else:
                    for target in targets:
                        invocation = {
                            **target,
                            "limit": bounded_training_limit,
                            "save": False,
                            "compact": True,
                        }
                        chain["results"].append(
                            {
                                "target": target,
                                "result": recommend_training_for_task(**invocation),
                            }
                        )
                    chain.update(
                        status="executed",
                        target_count=len(targets),
                        recommendation_limit=bounded_training_limit,
                    )
        context["training_recommendation_chain"] = chain
        return context
    elif mode == "semantic":
        return _get_gold_mcp_facade().semantic_context(
            query or "",
            entity_kind=entity_kind,
            top_k=top_k,
            limit=limit,
        )
    else:
        return error_response(
            "unsupported_analysis_mode",
            mode=mode_text,
            message=(
                f"mode에 넣을 수 없는 값입니다: {mode_text or '(빈 값)'}. 쓸 수 있는 값: career_path(경력개발경로), "
                "qualification(자격), job_base(직업기초능력), ontology(개념), internal_role(사내 직무), "
                "semantic(업무 문장)"
            ),
            allowed=[
                "career_path",
                "qualification",
                "job_base",
                "ontology",
                "internal_role",
                "semantic",
            ],
        )
    if not items:
        subject = _echo_input(requested_unit_code or query)
        label = _ANALYSIS_MODE_LABELS.get(mode, mode)
        missing = _analysis_data_missing(mode)
        response = not_found_response(
            f"이 서버의 DB에는 {label} 자료가 들어 있지 않습니다. 다른 말로 다시 찾아도 나오지 않으니 NCS 누리집(ncs.go.kr)에서 확인하세요."
            if missing else
            f"{label} 자료에서 찾지 못했습니다: {subject or '(조건 없음)'}. "
            "이 서버에는 수집된 자료만 있어서, 결과가 없다고 해당 자료가 없다는 뜻은 아닙니다."
        )
        if missing:
            response["error"]["data_missing"] = True
        if unit_code and mode in _UNIT_ANALYSIS_MODES:
            hint = _unit_code_hint(unit_code)
            if "registered_unit_code" not in hint:
                return _unit_not_found_response(requested_unit_code, [])
            response["error"].update(hint)
        return response
    # Preserve the established public envelope, including the legacy ``data``
    # alias.  ``structured_output=False`` removes FastMCP's wire-level
    # ``structuredContent`` duplicate without changing this tool's JSON shape.
    return result


def _search_context_binding_payload(search_context: Any) -> dict[str, Any]:
    """Return the raw-context-free resolver fields used for route binding."""
    def candidate_contract(candidate: Any) -> dict[str, Any] | None:
        if not isinstance(candidate, dict):
            return None
        return {
            **{
                f"{level}_code": candidate.get(f"{level}_code")
                for level in ("major", "middle", "small", "sub")
            },
            "confidence": candidate.get("confidence"),
        }

    context = search_context if isinstance(search_context, dict) else {}
    return {
        "schema": context.get("schema"),
        "resolver_version": context.get("resolver_version"),
        "requested": context.get("requested"),
        "policy": context.get("policy"),
        "status": context.get("status"),
        "selected_candidate": candidate_contract(
            context.get("selected_candidate")
        ),
        "alternative_candidates": [
            candidate
            for item in context.get("alternative_candidates") or []
            if (candidate := candidate_contract(item)) is not None
        ],
        "resolution_margin": context.get("resolution_margin"),
        "prior_applied": context.get("prior_applied"),
        "hard_filter_applied": context.get("hard_filter_applied"),
        "needs_context": context.get("needs_context"),
    }


def _search_context_binding_hash(search_context: Any) -> str:
    return route_fingerprint_for_payload(
        {
            "schema": "ncs_search_context_binding_v1",
            "search_context": _search_context_binding_payload(search_context),
        }
    )


def _search_context_fingerprint_payload(
    route: dict[str, Any],
    search_context: dict[str, Any],
) -> dict[str, Any]:
    """Bind effective context resolution without binding ignored input keys."""
    return {
        "schema": "ncs_query_route_v1",
        "version": CONTEXT_ROUTE_FINGERPRINT_VERSION,
        "base_route_fingerprint": route.get("route_fingerprint"),
        "search_context": _search_context_binding_payload(search_context),
    }


def _source_backed_context_filter(
    search_context: dict[str, Any],
) -> dict[str, str] | None:
    """Return exact, unique NCS hierarchy codes eligible for auto scoping."""
    if (
        search_context.get("status") != "resolved"
        or search_context.get("needs_context")
    ):
        return None
    selected = search_context.get("selected_candidate")
    if not isinstance(selected, dict):
        return None
    confidence = float(selected.get("confidence") or 0.0)
    match_basis = selected.get("match_basis") or []
    if confidence < 0.95 or not any(
        str(basis).startswith("job_scope_exact_")
        and str(basis).endswith("_name")
        for basis in match_basis
    ):
        return None
    resolved = {
        f"{level}_code": str(selected[f"{level}_code"]).strip()
        for level in ("major", "middle", "small", "sub")
        if selected.get(f"{level}_code") is not None
        and str(selected[f"{level}_code"]).strip()
    }
    return resolved or None


def _append_context_guard(
    route: dict[str, Any],
    search_context: dict[str, Any],
) -> None:
    """Make unresolved query-derived scope visible and non-executable."""
    if not search_context.get("needs_context"):
        return
    guard_flags = list(route.get("guard_flags") or [])
    if not any(flag.get("code") == "classification_context_needs_context" for flag in guard_flags):
        guard_flags.append(
            {
                "code": "classification_context_needs_context",
                "severity": "high",
                "status": search_context.get("status"),
                "message": (
                    "The explicit job scope could not be safely bound to one exact "
                    "NCS classification. Clarify the scope before execution."
                ),
            }
        )
    route["guard_flags"] = guard_flags


def _route_with_execution_scope(
    query: str,
    *,
    available_tool_names: set[str],
    classification_filter: dict[str, Any] | None = None,
    context_text: Annotated[str | None, Field(max_length=500)] = None,
    job_scope: Annotated[str | None, Field(max_length=100)] = None,
    execution_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind discovery and meta execution to the same effective planner scope."""
    route = route_ncs_query(
        query,
        available_tool_names=available_tool_names,
        classification_filter=classification_filter,
        context_text=context_text,
        job_scope=job_scope,
    )
    normalized_context, caller_job_scope = normalize_search_context_inputs(
        context_text=context_text,
        job_scope=job_scope,
    )
    route_params = dict(route.get("params") or {})
    _, routed_job_scope = normalize_search_context_inputs(
        job_scope=route_params.get("job_scope"),
    )
    normalized_job_scope = caller_job_scope or routed_job_scope
    classification_context = dict(route.get("classification_context") or {})
    if (
        not caller_job_scope
        and routed_job_scope
        and classification_context.get("source") == "explicit_query_job_scope"
        and not job_need_subject_matches_extracted_scope(query, routed_job_scope)
    ):
        routed_job_scope = None
        normalized_job_scope = None
        route_params.pop("job_scope", None)
        route_params["query"] = strip_job_need_competency_tail(query)
    if route.get("tool") == "ncs_search" and (
        normalized_context or normalized_job_scope
    ):
        scope_source = classification_context.get("source")
        caller_filter = route_params.get("classification_filter")
        caller_filter = caller_filter if isinstance(caller_filter, dict) else {}
        resolver_filter = (
            classification_filter
            if isinstance(classification_filter, dict)
            else caller_filter
        )
        with open_db() as conn:
            search_context = resolve_ncs_search_context(
                conn,
                context_text=normalized_context,
                job_scope=normalized_job_scope,
                classification_filter=resolver_filter,
            )
            promoted_filter = None
            if normalized_job_scope:
                # Caller and query-derived job scopes share the direct-call
                # contract: an exact, unique source path is mandatory. Keep
                # compatible caller constraints, but never let a broad parent
                # filter weaken the resolved path.
                promoted_filter = _direct_job_scope_filter(search_context)
                if promoted_filter:
                    effective_scope_filter = _merge_ncs_scope_filters(
                        promoted_filter,
                        caller_filter,
                    )
                    initial_warnings = list(search_context.get("warnings") or [])
                    search_context = resolve_ncs_search_context(
                        conn,
                        context_text=normalized_context,
                        job_scope=normalized_job_scope,
                        classification_filter=effective_scope_filter,
                    )
                    if initial_warnings:
                        warnings = list(search_context.get("warnings") or [])
                        for warning in initial_warnings:
                            if warning not in warnings:
                                warnings.append(warning)
                        search_context["warnings"] = warnings
                else:
                    search_context = dict(search_context)
                    if _inferred_unresolved_job_scope_is_lexical(
                        inferred_from_query=scope_source == "explicit_query_job_scope",
                        search_context=search_context,
                        supplied_filter=caller_filter,
                    ):
                        search_context["needs_context"] = False
                        search_context["promotion_status"] = "lexical_subject_fallback"
                        warnings = list(search_context.get("warnings") or [])
                        warnings.append("inferred_job_scope_unresolved_lexical_fallback")
                        search_context["warnings"] = warnings
                        normalized_job_scope = None
                        route_params.pop("job_scope", None)
                        route_params["query"] = strip_job_need_competency_tail(query)
                    else:
                        search_context["needs_context"] = True
                        search_context["promotion_status"] = (
                            "rejected_not_exact_unique_high_confidence"
                        )
                        warnings = list(search_context.get("warnings") or [])
                        if "explicit_job_scope_not_safely_promotable" not in warnings:
                            warnings.append("explicit_job_scope_not_safely_promotable")
                        search_context["warnings"] = warnings
        effective_filter = (
            _merge_ncs_scope_filters(promoted_filter, caller_filter)
            if promoted_filter
            else caller_filter
        )
        if effective_filter:
            route_params["classification_filter"] = effective_filter
        if normalized_job_scope:
            route_params["job_scope"] = normalized_job_scope
        binding_route = route
        if normalized_job_scope and promoted_filter:
            # The effective full path is part of the route binding. Rebuild
            # the base route with that canonical filter so discovery using a
            # broad caller filter and execution echoing the promoted filter
            # produce the same v2 fingerprint.
            binding_route = route_ncs_query(
                query,
                available_tool_names=available_tool_names,
                classification_filter=effective_filter or None,
                context_text=normalized_context,
                job_scope=normalized_job_scope,
            )
        fingerprint = route_fingerprint_for_payload(
            _search_context_fingerprint_payload(binding_route, search_context)
        )
        search_context_hash = _search_context_binding_hash(search_context)
        selected_candidate = search_context.get("selected_candidate") or {}
        classification_context.update(
            schema=NCS_SEARCH_CONTEXT_SCHEMA,
            resolver_version=search_context.get("resolver_version"),
            mode=(
                "source_backed_hard_filter"
                if promoted_filter
                else "explicit_hard_filter_with_context"
                if caller_filter
                else "source_resolution_needs_context"
                if search_context.get("needs_context")
                else "soft_prior"
            ),
            source=scope_source or "caller_supplied_context",
            provided=bool(effective_filter),
            filter=effective_filter or None,
            requested=search_context.get("requested"),
        )
        classification_context["resolution"] = {
            "status": search_context.get("status"),
            "selected_codes": [
                selected_candidate.get(f"{level}_code")
                for level in ("major", "middle", "small", "sub")
                if selected_candidate.get(f"{level}_code") is not None
            ],
            "selected_filter": promoted_filter,
            "resolution_margin": search_context.get("resolution_margin"),
            "needs_context": bool(search_context.get("needs_context")),
        }
        context_policy = dict(classification_context.get("policy") or {})
        context_policy.update(
            hard_filter_source=(
                "caller_supplied"
                if caller_filter
                else "source_backed_exact_job_scope"
                if promoted_filter
                else None
            ),
            promotion_requires_exact_match=True,
            promotion_requires_unique_resolution=True,
        )
        classification_context["policy"] = context_policy
        contract = dict(route.get("route_contract") or {})
        execution_policy = dict(contract.get("execution_policy") or {})
        execution_policy.update(
            classification_context_required=bool(normalized_job_scope),
            classification_context_satisfied=not bool(search_context.get("needs_context")),
        )
        if normalized_job_scope and search_context.get("needs_context"):
            execution_policy["meta_executable"] = False
        # The public route already carries the full redacted classification
        # context. Keep the contract binding self-describing, but avoid
        # serializing the sensitive-input digest and the same hierarchy field
        # lists a second time; this keeps discovery under its 8k payload floor.
        contract_classification_context = {
            key: value
            for key, value in classification_context.items()
            if key not in {"fields", "context_fields", "requested"}
        }
        contract.update(
            fingerprint_version=CONTEXT_ROUTE_FINGERPRINT_VERSION,
            classification_context=contract_classification_context,
            execution_policy=execution_policy,
            search_context_binding_schema="ncs_search_context_binding_v1",
            search_context_hash=search_context_hash,
            route_fingerprint=fingerprint,
        )
        route.update(
            params=route_params,
            classification_context=classification_context,
            search_context=search_context,
            route_contract=contract,
            route_fingerprint=fingerprint,
        )
        _append_context_guard(route, search_context)
        return route
    if route.get("tool") != "plan_ncs_education_path":
        return route
    filters = {} if classification_filter is None else classification_filter
    if not isinstance(filters, dict):
        raise ValueError("Planner classification_filter must be an object.")
    if any(filters.get(f"{level}_name") for level in ("major", "middle", "small", "sub")):
        raise ValueError("Planner classification_filter requires classification codes, not names.")
    explicit = execution_params or {}
    scope = {}
    for side in ("current", "target"):
        for level in ("major", "middle", "small", "sub"):
            field = f"{side}_{level}_code"
            values = [explicit.get(field)]
            if level == "major":
                values.append(explicit.get("major_code"))
            values.extend((filters.get(field), filters.get(f"{level}_code")))
            value = next(
                (str(item).strip() for item in values if item is not None and str(item).strip()),
                None,
            )
            if value is not None:
                scope[field] = value
    params = dict(route.get("params") or {})
    for key in ("current_query", "target_query"):
        if not _route_value_missing(explicit.get(key)):
            params[key] = explicit[key]
    scope_route = aihr_plan_route_evidence(
        params.get("current_query", ""),
        params.get("target_query", ""),
        available_tool_names=available_tool_names,
        **scope,
    )
    params.update(scope)
    context = scope_route["classification_context"]
    fingerprint = route_fingerprint_for_payload({
        "base_route_fingerprint": route["route_fingerprint"],
        "classification_context": context,
        "current_query": params.get("current_query"),
        "target_query": params.get("target_query"),
    })
    contract = dict(route["route_contract"])
    contract.update(
        classification_context=context,
        provided_params=sorted(key for key, value in params.items() if not _route_value_missing(value)),
        route_fingerprint=fingerprint,
    )
    route.update(
        params=params,
        classification_context=context,
        route_contract=contract,
        route_fingerprint=fingerprint,
    )
    return route


def _available_route_alternative(query_route: dict[str, Any]) -> dict[str, Any] | None:
    """A callable first step when the matching planner is disabled on this server."""
    if query_route.get("available", True) or query_route.get("scenario") not in {
        "education_system_design",
        "training_transition",
        "task_transition",
    }:
        return None
    params = query_route.get("params") or {}
    query = _clean_markdown_text(params.get("target_query") or params.get("query"))
    return {"tool": "recommend_training_for_task", "arguments": {"query": query} if query else {}}


@mcp.tool()
@guard_public_tool
def ncs_discover_tools(
    intent: Annotated[str, Field(description="사용자의 요청 그대로")] = "",
    classification_filter: Annotated[dict[str, Any] | None, Field(description='예: {"major_code": "02"}')] = None,
    context_text: Annotated[str | None, Field(max_length=500, description="부서나 상황 설명")] = None,
    job_scope: Annotated[str | None, Field(max_length=100, description="공식 분류나 능력단위 이름과 같은 직무 이름")] = None,
) -> dict[str, Any]:
    """어느 도구를 쓸지 정할 수 없을 때만 부릅니다. 요청에 맞는 도구, 인자, 호출 순서를 알려 줍니다.

    능력단위 찾기, 교육 추천, 자격 조회처럼 할 일이 정해진 요청은 그 도구를 바로 부르세요.
    """
    classification_filter, filter_problem = _classification_filter_input(classification_filter)
    if filter_problem:
        return error_response("invalid_tool_parameters", tool_name="ncs_discover_tools", message=filter_problem)
    surface = current_mcp_tool_surface()
    query_route = _route_with_execution_scope(
        intent,
        available_tool_names=set(surface["all_tools"]),
        classification_filter=classification_filter,
        context_text=context_text,
        job_scope=job_scope,
    )
    matches = tool_registry.discover_tools_for_intent(
        intent,
        executable_tool_names=tool_registry.NCS_EXECUTABLE_TOOL_NAMES,
        available_tool_names=set(surface["all_tools"]),
    )
    response_payload = {
            "response_schema_version": "ncs_discover_tools_v2",
            "intent": intent,
            "classification_filter": (
                query_route.get("classification_context", {}).get("filter")
                or {
                    key: value for key, value in query_route.get("params", {}).items()
                    if key.endswith("_code")
                }
                or {}
            ),
            "query_route": query_route,
            "matched_categories": matches,
            "exposed_tool_count": len(surface["all_tools"]),
            "execution_note": (
                "Run read-only tools with ncs_execute_tool; operator tools must be called directly."
            ),
            "hidden_operator_note": (
                "Operator tools are hidden unless NCS_MCP_ENABLE_OPERATOR_TOOLS=1."
            ),
            "hidden_advanced_note": (
                "Advanced tools are hidden unless NCS_MCP_ENABLE_ADVANCED_TOOLS=1."
            ),
            "hidden_legacy_note": "SQF and learning-module tools are not used.",
        }
    alternative = _available_route_alternative(query_route)
    if alternative:
        response_payload["available_alternative"] = alternative
    return tool_response(
        response_payload,
        audit={
            "data_sources": ["NCS MCP tool registry"],
            "generated_at": now_utc(),
        },
        include_data_alias=False,
    )


def _route_value_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, set, dict)):
        return not value
    return False


def _route_allowed_tools(query_route: dict[str, Any] | None) -> list[str]:
    if not isinstance(query_route, dict):
        return []
    chain = query_route.get("expected_tool_chain")
    if isinstance(chain, list):
        tools = [str(item) for item in chain if item]
    else:
        tools = []
    route_tool = query_route.get("tool")
    if route_tool and str(route_tool) not in tools:
        tools.insert(0, str(route_tool))
    return tools


def _route_missing_required_params(query_route: dict[str, Any], tool_params: dict[str, Any]) -> list[str]:
    route_params = query_route.get("params") if isinstance(query_route.get("params"), dict) else {}
    required = query_route.get("required_params") or query_route.get("missing_params") or []
    missing: list[str] = []
    for name in required:
        key = str(name)
        if _route_value_missing(tool_params.get(key)) and _route_value_missing(route_params.get(key)):
            missing.append(key)
    return missing


def _route_execution_metadata(
    *,
    tool_name: str,
    query_route: dict[str, Any] | None,
    params: dict[str, Any] | None,
) -> dict[str, Any]:
    route_tool = query_route.get("tool") if isinstance(query_route, dict) else None
    allowed_tools = _route_allowed_tools(query_route)
    return {
        "tool_name": tool_name,
        "save_forced_false": tool_name in tool_registry.NCS_META_READ_ONLY_SAVE_FORCED_TOOLS,
        "compact_defaulted": (
            tool_name in tool_registry.NCS_META_COMPACT_DEFAULT_TOOLS
            and "compact" not in (params or {})
        ),
        "query_route": query_route,
        "route_contract_schema": (
            query_route.get("schema") if isinstance(query_route, dict) else None
        ),
        "route_fingerprint": (
            query_route.get("route_fingerprint") if isinstance(query_route, dict) else None
        ),
        "route_allowed_tools": allowed_tools,
        "route_tool_allowed": bool(not query_route or tool_name in allowed_tools),
        "route_tool_mismatch": bool(query_route and route_tool != tool_name),
        "route_guard_flags": (
            query_route.get("guard_flags") if isinstance(query_route, dict) else []
        ),
    }


@mcp.tool()
@guard_public_tool
def ncs_execute_tool(
    tool_name: Annotated[str, Field(description="ncs_discover_tools가 알려 준 도구 이름")],
    params: Annotated[dict[str, Any] | None, Field(description="그 도구의 인자")] = None,
) -> dict[str, Any]:
    """ncs_discover_tools가 알려 준 읽기 전용 도구를 이름으로 실행합니다. 목록에 있는 도구는 바로 부르세요."""
    if tool_name in {"ncs_discover_tools", "ncs_execute_tool"}:
        return error_response("meta_tool_recursion_blocked", tool_name=tool_name)
    advanced_enabled = bool(getattr(load_settings(), "advanced_tools_enabled", False))
    executable_tools = tool_registry.executable_tool_names_for_mode(
        advanced_tools_enabled=advanced_enabled
    )
    if tool_name not in executable_tools:
        if tool_name in tool_registry.ADVANCED_MCP_TOOLS:
            return error_response(
                "tool_disabled",
                tool_name=tool_name,
                executable_tools=sorted(executable_tools),
                note=(
                    "Advanced ontology/education-integration tools are disabled on this "
                    "deployment. Set NCS_MCP_ENABLE_ADVANCED_TOOLS=1 to enable them."
                ),
            )
        return error_response(
            "tool_not_executable_via_meta",
            tool_name=tool_name,
            executable_tools=sorted(executable_tools),
            note="Operator/review tools and hidden legacy tools are blocked from ncs_execute_tool.",
        )
    tool_params = dict(params or {})
    if tool_name == "ncs_search" and "classification_filter" in tool_params:
        # The scope checks below compare with this filter, so read it as the tool does.
        tool_params["classification_filter"], _ = _classification_filter_input(tool_params["classification_filter"])
    route_query = tool_params.pop("_route_query", None)
    route_fingerprint = tool_params.pop("_route_fingerprint", None)
    normalized_context, normalized_job_scope = normalize_search_context_inputs(
        context_text=tool_params.get("context_text"),
        job_scope=tool_params.get("job_scope"),
    )
    if tool_name == "ncs_search" and (
        normalized_context or normalized_job_scope
    ) and (not route_query or not route_fingerprint):
        return error_response(
            "context_route_binding_required",
            tool_name=tool_name,
            message=(
                "Context-aware meta execution requires both _route_query and "
                "_route_fingerprint from ncs_discover_tools."
            ),
        )
    query_route = None
    if route_query:
        route_query_text = str(route_query)
        base_query_route = route_ncs_query(
            route_query_text,
            available_tool_names=tool_registry.NCS_EXECUTABLE_TOOL_NAMES,
        )
        query_derived_scope = (
            (base_query_route.get("classification_context") or {}).get("source")
            == "explicit_query_job_scope"
        )
        route_inputs: list[tuple[Any, Any]] = [
            (
                tool_params.get("classification_filter"),
                tool_params.get("job_scope"),
            )
        ]
        if query_derived_scope:
            # Discovered query-derived params look caller-supplied when echoed
            # back to the meta executor.  Recompute all bounded provenance
            # interpretations and accept only the one bound by the fingerprint.
            route_inputs = [
                (None, None),
                (tool_params.get("classification_filter"), None),
                (None, tool_params.get("job_scope")),
                (
                    tool_params.get("classification_filter"),
                    tool_params.get("job_scope"),
                ),
            ]
        route_options: list[dict[str, Any]] = []
        seen_route_fingerprints: set[str] = set()
        for candidate_filter, candidate_scope in route_inputs:
            candidate_route = _route_with_execution_scope(
                route_query_text,
                available_tool_names=tool_registry.NCS_EXECUTABLE_TOOL_NAMES,
                classification_filter=candidate_filter,
                context_text=tool_params.get("context_text"),
                job_scope=candidate_scope,
                execution_params=tool_params,
            )
            candidate_fingerprint = str(
                candidate_route.get("route_fingerprint") or ""
            )
            if candidate_fingerprint in seen_route_fingerprints:
                continue
            seen_route_fingerprints.add(candidate_fingerprint)
            route_options.append(candidate_route)
            if route_fingerprint and candidate_fingerprint == str(
                route_fingerprint
            ):
                break
        if route_fingerprint:
            query_route = next(
                (
                    candidate
                    for candidate in route_options
                    if str(candidate.get("route_fingerprint"))
                    == str(route_fingerprint)
                ),
                route_options[0] if route_options else None,
            )
        else:
            query_route = route_options[0] if route_options else None
        if query_derived_scope and not route_fingerprint:
            return error_response(
                "context_route_binding_required",
                tool_name=tool_name,
                message=(
                    "Query-derived job scope requires _route_fingerprint from "
                    "ncs_discover_tools."
                ),
            )
    if route_fingerprint and not query_route:
        return error_response(
            "route_query_required_for_fingerprint",
            tool_name=tool_name,
            route_fingerprint=route_fingerprint,
            message="_route_fingerprint requires _route_query so the route can be recomputed.",
        )
    if query_route:
        expected_fingerprint = query_route.get("route_fingerprint")
        if route_fingerprint and str(route_fingerprint) != str(expected_fingerprint):
            return error_response(
                "route_fingerprint_mismatch",
                tool_name=tool_name,
                expected_route_fingerprint=expected_fingerprint,
                received_route_fingerprint=route_fingerprint,
                route_query=route_query,
            )
        if tool_name == "ncs_search":
            routed_params = (
                query_route.get("params")
                if isinstance(query_route.get("params"), dict)
                else {}
            )
            supplied_filter = tool_params.get("classification_filter")
            routed_filter = routed_params.get("classification_filter")
            if supplied_filter is not None and supplied_filter != routed_filter:
                return error_response(
                    "route_fingerprint_mismatch",
                    tool_name=tool_name,
                    route_fingerprint=expected_fingerprint,
                    message="classification_filter differs from the discovered route.",
                )
            supplied_scope = tool_params.get("job_scope")
            if supplied_scope is not None:
                _, supplied_scope = normalize_search_context_inputs(
                    job_scope=supplied_scope
                )
                _, routed_scope = normalize_search_context_inputs(
                    job_scope=routed_params.get("job_scope")
                )
                if supplied_scope != routed_scope:
                    return error_response(
                        "route_fingerprint_mismatch",
                        tool_name=tool_name,
                        route_fingerprint=expected_fingerprint,
                        message="job_scope differs from the discovered route.",
                    )
        allowed_tools = _route_allowed_tools(query_route)
        if tool_name not in allowed_tools:
            return error_response(
                "route_tool_mismatch",
                tool_name=tool_name,
                routed_tool=query_route.get("tool"),
                allowed_tools=allowed_tools,
                route_fingerprint=expected_fingerprint,
                message="The requested tool is not in the routed primary tool or expected tool chain.",
            )
        if not query_route.get("available", True):
            return error_response(
                "routed_tool_unavailable",
                tool_name=tool_name,
                routed_tool=query_route.get("tool"),
                route_fingerprint=expected_fingerprint,
            )
        if (
            tool_name == "ncs_search"
            and isinstance(query_route.get("search_context"), dict)
            and query_route["search_context"].get("needs_context")
        ):
            return error_response(
                "route_context_required",
                tool_name=tool_name,
                route_fingerprint=expected_fingerprint,
                context_status=query_route["search_context"].get("status"),
                alternatives=query_route["search_context"].get(
                    "alternative_candidates"
                )
                or [],
                message=(
                    "The explicit job scope is unresolved, ambiguous, or conflicts "
                    "with the caller filter. Clarify the scope and rediscover the route."
                ),
            )
        if tool_name == query_route.get("tool"):
            route_params = query_route.get("params") if isinstance(query_route.get("params"), dict) else {}
            for key, value in route_params.items():
                if tool_name == "plan_ncs_education_path" and (
                    key in {"current_query", "target_query"} or key.endswith("_code")
                ):
                    tool_params[key] = value
                else:
                    tool_params.setdefault(key, value)
            if tool_name == "plan_ncs_education_path":
                tool_params.pop("classification_filter", None)
            elif tool_name == "ncs_search":
                normalized_context, normalized_job_scope = (
                    normalize_search_context_inputs(
                        context_text=tool_params.get("context_text"),
                        job_scope=tool_params.get("job_scope"),
                    )
                )
        missing_required = _route_missing_required_params(query_route, tool_params)
        if missing_required:
            return error_response(
                "route_required_params_missing",
                tool_name=tool_name,
                missing_params=missing_required,
                route_fingerprint=expected_fingerprint,
            )
    if tool_name in tool_registry.NCS_META_READ_ONLY_SAVE_FORCED_TOOLS:
        tool_params["save"] = False
    if tool_name in tool_registry.NCS_META_COMPACT_DEFAULT_TOOLS:
        tool_params.setdefault("compact", True)
    handler = NCS_EXECUTABLE_TOOL_HANDLERS[tool_name]
    try:
        inspect.signature(handler).bind(**tool_params)
    except TypeError as exc:
        return error_response(
            "invalid_tool_parameters",
            tool_name=tool_name,
            message=str(exc),
        )
    try:
        result = handler(**tool_params)
    except Exception as exc:
        return error_response(
            "tool_execution_failed",
            tool_name=tool_name,
            message=str(exc),
        )
    if isinstance(result, dict):
        if tool_name == "ncs_search":
            effective_filter = _effective_ncs_scope_filter(
                tool_params.get("classification_filter")
            )
            invariant = result.get("classification_scope_invariant")
            if isinstance(invariant, dict) and invariant.get("ok") is False:
                response = error_response(
                    "search_scope_containment_violation",
                    tool_name=tool_name,
                    message="NCS search failed its post-query classification scope invariant.",
                    scope_containment=invariant,
                )
                response["meta_execution"] = _route_execution_metadata(
                    tool_name=tool_name,
                    query_route=query_route,
                    params=params,
                )
                response["meta_execution"]["scope_containment_verified"] = False
                return response
            containment = _validate_ncs_search_scope_payload(
                result, effective_filter
            )
            if containment is not None:
                response = error_response(
                    "search_scope_containment_violation",
                    tool_name=tool_name,
                    message=(
                        "The search handler returned a row outside the effective "
                        "classification filter or without a verifiable path."
                    ),
                    scope_containment=containment,
                )
                response["meta_execution"] = _route_execution_metadata(
                    tool_name=tool_name,
                    query_route=query_route,
                    params=params,
                )
                response["meta_execution"]["scope_containment_verified"] = False
                return response
            if has_not_found_error(result):
                _annotate_filtered_ncs_no_evidence(result, effective_filter)
        context_binding_meta: dict[str, Any] = {}
        if tool_name == "ncs_search" and query_route and (
            normalized_context or normalized_job_scope
        ):
            expected_context = query_route.get("search_context")
            actual_context = result.get("search_context")
            if actual_context is None and isinstance(result.get("error"), dict):
                actual_context = result["error"].get("search_context")
            if actual_context is None and isinstance(result.get("data"), dict):
                actual_context = result["data"].get("search_context")
            expected_binding = _search_context_binding_payload(expected_context)
            actual_binding = _search_context_binding_payload(actual_context)
            expected_hash = _search_context_binding_hash(expected_context)
            actual_hash = _search_context_binding_hash(actual_context)
            contract_hash = (query_route.get("route_contract") or {}).get(
                "search_context_hash"
            )
            if (
                expected_binding.get("schema") != NCS_SEARCH_CONTEXT_SCHEMA
                or actual_binding.get("schema") != NCS_SEARCH_CONTEXT_SCHEMA
                or contract_hash != expected_hash
                or expected_binding != actual_binding
            ):
                response = error_response(
                    "context_route_resolution_mismatch",
                    tool_name=tool_name,
                    route_fingerprint=query_route.get("route_fingerprint"),
                    expected_search_context_hash=expected_hash,
                    actual_search_context_hash=actual_hash,
                    expected_search_context_status=expected_binding.get("status"),
                    actual_search_context_status=actual_binding.get("status"),
                    message=(
                        "Search context changed after route verification. "
                        "Run ncs_discover_tools again and retry with the new fingerprint."
                    ),
                )
                response["meta_execution"] = _route_execution_metadata(
                    tool_name=tool_name,
                    query_route=query_route,
                    params=params,
                )
                response["meta_execution"].update(
                    search_context_binding_schema="ncs_search_context_binding_v1",
                    search_context_binding_verified=False,
                    expected_search_context_hash=expected_hash,
                    actual_search_context_hash=actual_hash,
                )
                return response
            context_binding_meta = {
                "search_context_binding_schema": "ncs_search_context_binding_v1",
                "search_context_binding_verified": True,
                "search_context_hash": actual_hash,
            }
        if tool_name == "plan_ncs_education_path" and result.get("ok"):
            if query_route is None:
                query_route = result.get("query_route")
            elif query_route.get("tool") == tool_name:
                # Publish the validated request route, including its original intent
                # and risk flags, instead of the facade's separately generated route.
                for payload in (result, result.get("data")):
                    if isinstance(payload, dict):
                        payload["query_route"] = query_route
                        payload["route_fingerprint"] = query_route["route_fingerprint"]
                        payload["route_contract_schema"] = query_route["schema"]
        result.setdefault("meta_execution", {})
        result["meta_execution"].update(
            _route_execution_metadata(
                tool_name=tool_name,
                query_route=query_route,
                params=params,
            )
        )
        result["meta_execution"].update(context_binding_meta)
        return result
    return tool_response(
        {
            "tool_name": tool_name,
            "result": result,
            "meta_execution": _route_execution_metadata(
                tool_name=tool_name,
                query_route=query_route,
                params=params,
            ),
        },
        audit={
            "data_sources": ["NCS MCP tool registry"],
            "generated_at": now_utc(),
        },
    )


def list_classifications(
    major_code: str | None = None,
    major_name: str | None = None,
    middle_code: str | None = None,
    middle_name: str | None = None,
    small_code: str | None = None,
    small_name: str | None = None,
    sub_code: str | None = None,
    sub_name: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List NCS classifications and competency unit counts."""
    clauses: list[str] = []
    params: list[Any] = []
    exact_filter(clauses, params, "c.major_code", major_code)
    like_filter(clauses, params, "c.major_name", major_name)
    exact_filter(clauses, params, "c.middle_code", middle_code)
    like_filter(clauses, params, "c.middle_name", middle_name)
    exact_filter(clauses, params, "c.small_code", small_code)
    like_filter(clauses, params, "c.small_name", small_name)
    exact_filter(clauses, params, "c.sub_code", sub_code)
    like_filter(clauses, params, "c.sub_name", sub_name)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(clamp_limit(limit, default=100))
    with open_db() as conn:
        # A few units carry another classification than their code says; the
        # code decides here as it does in search and unit detail.
        sql = f"""
            SELECT
                c.classification_id,
                c.major_code, c.major_name,
                c.middle_code, c.middle_name,
                c.small_code, c.small_name,
                c.sub_code, c.sub_name,
                c.duty_def_api, c.duty_order,
                COALESCE(units.unit_count, 0) AS unit_count,
                COUNT(*) OVER () AS total_count
            FROM classifications c
            LEFT JOIN (
                SELECT c.classification_id, COUNT(*) AS unit_count
                FROM competency_units cu
                {unit_classification_join(conn)}
                GROUP BY c.classification_id
            ) units ON units.classification_id = c.classification_id
            {where}
            ORDER BY c.major_code, c.middle_code, c.small_code, c.sub_code
            LIMIT ?
        """
        rows = rows_to_dicts(conn.execute(sql, params).fetchall())
    total_count = rows[0]["total_count"] if rows else 0
    for row in rows:
        row.pop("total_count", None)
    return {"classifications": rows, "total_count": total_count}


def get_competency_units(
    major_code: str | None = None,
    major_name: str | None = None,
    middle_code: str | None = None,
    middle_name: str | None = None,
    small_code: str | None = None,
    small_name: str | None = None,
    sub_code: str | None = None,
    sub_name: str | None = None,
    level_min: int | None = None,
    level_max: int | None = None,
    keyword: str | None = None,
    api_match_status: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Get competency units by classification, level, keyword, or API match status."""
    clauses: list[str] = []
    params: list[Any] = []
    exact_filter(clauses, params, "c.major_code", major_code)
    like_filter(clauses, params, "c.major_name", major_name)
    exact_filter(clauses, params, "c.middle_code", middle_code)
    like_filter(clauses, params, "c.middle_name", middle_name)
    exact_filter(clauses, params, "c.small_code", small_code)
    like_filter(clauses, params, "c.small_name", small_name)
    exact_filter(clauses, params, "c.sub_code", sub_code)
    like_filter(clauses, params, "c.sub_name", sub_name)
    if level_min is not None:
        clauses.append("CAST(cu.unit_level_raw AS INTEGER) >= ?")
        params.append(level_min)
    if level_max is not None:
        clauses.append("CAST(cu.unit_level_raw AS INTEGER) <= ?")
        params.append(level_max)
    if keyword:
        clauses.append("(cu.unit_code LIKE ? OR cu.unit_name_raw LIKE ? OR cu.api_definition LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%", f"%{keyword}%"])
    if api_match_status:
        clauses.append("cu.api_match_status = ?")
        params.append(api_match_status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(clamp_limit(limit))
    with open_db() as conn:
        classification_join = unit_classification_join(conn)
        sql = f"""
            SELECT
                cu.unit_code,
                cu.unit_name_raw AS unit_name,
                cu.unit_level_raw AS level,
                cu.api_definition,
                cu.api_match_status,
                c.major_code, c.major_name,
                c.middle_code, c.middle_name,
                c.small_code, c.small_name,
                c.sub_code, c.sub_name
            FROM competency_units cu
            {classification_join}
            {where}
            ORDER BY c.major_code, c.middle_code, c.small_code, c.sub_code, cu.unit_code
            LIMIT ?
        """
        rows = conn.execute(sql, params).fetchall()
    return {"units": rows_to_dicts(rows)}


def search_ncs_units(
    keyword: str,
    major_code: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Search NCS competency units by keyword. Alias for ontology-facing clients."""
    return get_competency_units(major_code=major_code, keyword=keyword, limit=limit)


def get_unit_structure(
    unit_code: str,
    text_version: str = "raw",
    include_quality_issues: bool = False,
) -> dict[str, Any]:
    """Get a full competency unit hierarchy: elements, performance criteria, and KSA."""
    version = text_version if text_version in {"raw", "refined", "both"} else "raw"
    with open_db() as conn:
        classification_join = unit_classification_join(conn)
        unit = conn.execute(
            f"""
            SELECT
                cu.*,
                c.major_code, c.major_name,
                c.middle_code, c.middle_name,
                c.small_code, c.small_name,
                c.sub_code, c.sub_name,
                c.duty_def_api, c.duty_order
            FROM competency_units cu
            {classification_join}
            WHERE cu.unit_code = ?
            """,
            (unit_code,),
        ).fetchone()
        if unit is None:
            return {"error": "not_found", "unit_code": unit_code}
        elements = conn.execute(
            """
            SELECT *
            FROM competency_elements
            WHERE unit_code = ?
            ORDER BY CAST(element_no AS INTEGER), element_code_raw
            """,
            (unit_code,),
        ).fetchall()
        result_elements: list[dict[str, Any]] = []
        for element in elements:
            criteria_rows = conn.execute(
                """
                SELECT *
                FROM performance_criteria
                WHERE element_id = ?
                ORDER BY CAST(criteria_no AS INTEGER), criteria_id
                """,
                (element["element_id"],),
            ).fetchall()
            ksa_rows = conn.execute(
                """
                SELECT *
                FROM ksa_items
                WHERE element_id = ?
                ORDER BY ksa_type_code, CAST(ksa_no AS INTEGER), ksa_id
                """,
                (element["element_id"],),
            ).fetchall()
            criteria = []
            for row in criteria_rows:
                item = {
                    "criteria_id": row["criteria_id"],
                    "criteria_no": row["criteria_no"],
                    "text": text_value(row["criteria_text_raw"], row["criteria_text_refined"], version),
                    "review_status": row["review_status"],
                }
                if include_quality_issues:
                    item["quality_issues"] = quality_for(conn, "criteria", row["criteria_id"])
                criteria.append(item)
            ksa = []
            for row in ksa_rows:
                item = {
                    "ksa_id": row["ksa_id"],
                    "ksa_type": row["ksa_type_name"],
                    "ksa_no": row["ksa_no"],
                    "text": text_value(row["ksa_text_raw"], row["ksa_text_refined"], version),
                    "review_status": row["review_status"],
                }
                if include_quality_issues:
                    item["quality_issues"] = quality_for(conn, "ksa", row["ksa_id"])
                ksa.append(item)
            element_item = {
                "element_id": element["element_id"],
                "element_no": element["element_no"],
                "element_code": element["element_code_raw"],
                "element_name": element["element_name_raw"],
                "element_level": _display_element_level(element["element_level_raw"]),
                "api_element_name": element["api_element_name"],
                "api_element_level": _display_element_level(element["api_element_level"]),
                "api_match_status": element["api_match_status"],
                "performance_criteria": criteria,
                "ksa": ksa,
            }
            if include_quality_issues:
                element_item["quality_issues"] = quality_for(conn, "element", element["element_id"])
            result_elements.append(element_item)

        result = {
            "unit": {
                "unit_code": unit["unit_code"],
                "unit_name": unit["unit_name_raw"],
                "unit_level": unit["unit_level_raw"],
                "classification": unit_path(unit, include_duty_definition=True),
                "api_definition": unit["api_definition"],
                "api_match_status": unit["api_match_status"],
            },
            "elements": result_elements,
        }
        if include_quality_issues:
            result["unit"]["quality_issues"] = quality_for(conn, "unit", unit["unit_code"])
        return result


def get_element_detail(
    element_id: int,
    text_version: str = "raw",
    include_quality_issues: bool = False,
) -> dict[str, Any]:
    """Get one competency element with its performance criteria and KSA."""
    with open_db() as conn:
        element = conn.execute(
            """
            SELECT ce.*, cu.unit_name_raw, cu.unit_level_raw
            FROM competency_elements ce
            JOIN competency_units cu ON cu.unit_code = ce.unit_code
            WHERE ce.element_id = ?
            """,
            (element_id,),
        ).fetchone()
        if element is None:
            return {"error": "not_found", "element_id": element_id}
    unit_result = get_unit_structure(element["unit_code"], text_version, include_quality_issues)
    for item in unit_result.get("elements", []):
        if item["element_id"] == element_id:
            return {"unit": unit_result["unit"], "element": item}
    return {"error": "not_found", "element_id": element_id}


def get_performance_criteria(
    unit_code: str | None = None,
    element_id: int | None = None,
    keyword: str | None = None,
    text_version: str = "raw",
    limit: int = 50,
) -> dict[str, Any]:
    """Get performance criteria by unit, element, or keyword."""
    clauses: list[str] = []
    params: list[Any] = []
    if unit_code:
        clauses.append("ce.unit_code = ?")
        params.append(unit_code)
    if element_id:
        clauses.append("pc.element_id = ?")
        params.append(element_id)
    if keyword:
        clauses.append("(pc.criteria_text_raw LIKE ? OR pc.criteria_text_refined LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT
            pc.*, ce.unit_code, ce.element_name_raw, cu.unit_name_raw
        FROM performance_criteria pc
        JOIN competency_elements ce ON ce.element_id = pc.element_id
        JOIN competency_units cu ON cu.unit_code = ce.unit_code
        {where}
        ORDER BY ce.unit_code, ce.element_id, CAST(pc.criteria_no AS INTEGER), pc.criteria_id
        LIMIT ?
    """
    params.append(clamp_limit(limit))
    version = text_version if text_version in {"raw", "refined", "both"} else "raw"
    with open_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {
        "criteria": [
            {
                "criteria_id": row["criteria_id"],
                "unit_code": row["unit_code"],
                "unit_name": row["unit_name_raw"],
                "element_id": row["element_id"],
                "element_name": row["element_name_raw"],
                "criteria_no": row["criteria_no"],
                "text": text_value(row["criteria_text_raw"], row["criteria_text_refined"], version),
                "review_status": row["review_status"],
            }
            for row in rows
        ]
    }


def get_ksa(
    unit_code: str | None = None,
    element_id: int | None = None,
    ksa_type: str | None = None,
    keyword: str | None = None,
    text_version: str = "raw",
    limit: int = 50,
) -> dict[str, Any]:
    """Get KSA items by unit, element, KSA type, or keyword."""
    clauses: list[str] = []
    params: list[Any] = []
    if unit_code:
        clauses.append("ce.unit_code = ?")
        params.append(unit_code)
    if element_id:
        clauses.append("ki.element_id = ?")
        params.append(element_id)
    if ksa_type:
        clauses.append("(ki.ksa_type_name = ? OR ki.ksa_type_code = ?)")
        params.extend([ksa_type, ksa_type])
    if keyword:
        clauses.append("(ki.ksa_text_raw LIKE ? OR ki.ksa_text_refined LIKE ?)")
        params.extend([f"%{keyword}%", f"%{keyword}%"])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"""
        SELECT
            ki.*, ce.unit_code, ce.element_name_raw, cu.unit_name_raw
        FROM ksa_items ki
        JOIN competency_elements ce ON ce.element_id = ki.element_id
        JOIN competency_units cu ON cu.unit_code = ce.unit_code
        {where}
        ORDER BY ce.unit_code, ce.element_id, ki.ksa_type_code, CAST(ki.ksa_no AS INTEGER), ki.ksa_id
        LIMIT ?
    """
    params.append(clamp_limit(limit))
    version = text_version if text_version in {"raw", "refined", "both"} else "raw"
    with open_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {
        "ksa": [
            {
                "ksa_id": row["ksa_id"],
                "unit_code": row["unit_code"],
                "unit_name": row["unit_name_raw"],
                "element_id": row["element_id"],
                "element_name": row["element_name_raw"],
                "ksa_type": row["ksa_type_name"],
                "ksa_no": row["ksa_no"],
                "text": text_value(row["ksa_text_raw"], row["ksa_text_refined"], version),
                "review_status": row["review_status"],
            }
            for row in rows
        ]
    }


from .search import (
    _NCS_SEARCH_GENERIC_TOKEN_FACTOR,
    _NCS_SEARCH_GENERIC_TOKENS,
    _NCS_SEARCH_LOW_INFORMATION_SUFFIXES,
    _NCS_SEARCH_MATCH_MODES,
    _NCS_SEARCH_QUERY_EQUIVALENTS,
    _NCS_SEARCH_TYPES,
    _candidate_ncs_search_expansion_bases,
    _escape_ncs_search_like,
    _execute_ncs_search_tiers,
    _ncs_search_fallback_ranking,
    _ncs_search_like_any,
    _ncs_search_markdown,
    _ncs_search_match_metadata,
    _ncs_search_tier_predicates,
    _normalize_ncs_search_query,
    _normalize_ncs_search_text,
    _round_robin_ncs_search_results,
    _validated_ncs_search_token_expansions,
    configure_search_runtime as _configure_search_runtime,
    search_ncs,
)
from .search.core import (
    NCS_SEARCH_MAX_QUERY_WORDS,
    _ncs_search_boundary_match,
    _ncs_search_unit_lexicon,
    partial_unit_matches,
    shorter_query,
    _NCS_SEARCH_CODE_ONLY,
    _NCS_SEARCH_SET_ASIDE,
    _NCS_SEARCH_UNIT_CODE,
    job_of_department,
    requested_subject,
    resolve_ncs_search_context,
)

_configure_search_runtime(
    open_db_factory=lambda: open_db(),
    clamp_limit=lambda *args, **kwargs: clamp_limit(*args, **kwargs),
    unit_path=lambda *args, **kwargs: unit_path(*args, **kwargs),
    tier_predicates=lambda *args, **kwargs: _ncs_search_tier_predicates(*args, **kwargs),
    tier_executor=lambda *args, **kwargs: _execute_ncs_search_tiers(*args, **kwargs),
    token_expander=lambda *args, **kwargs: _validated_ncs_search_token_expansions(
        *args, **kwargs
    ),
)

@mcp.tool()
@guard_public_tool
def get_quality_issues(
    target_type: str | None = None,
    unit_code: str | None = None,
    issue_type: str | None = None,
    severity: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Get quality issues, optionally scoped to a target type, unit, issue type, or severity."""
    clauses: list[str] = []
    params: list[Any] = []
    target_ids: list[str] = []
    with open_db() as conn:
        if unit_code:
            target_ids.append(unit_code)
            element_rows = conn.execute(
                "SELECT element_id FROM competency_elements WHERE unit_code = ?", (unit_code,)
            ).fetchall()
            element_ids = [str(row["element_id"]) for row in element_rows]
            target_ids.extend(element_ids)
            if element_ids:
                placeholders = ",".join("?" for _ in element_ids)
                criteria_rows = conn.execute(
                    f"SELECT criteria_id FROM performance_criteria WHERE element_id IN ({placeholders})",
                    element_ids,
                ).fetchall()
                ksa_rows = conn.execute(
                    f"SELECT ksa_id FROM ksa_items WHERE element_id IN ({placeholders})",
                    element_ids,
                ).fetchall()
                target_ids.extend(str(row["criteria_id"]) for row in criteria_rows)
                target_ids.extend(str(row["ksa_id"]) for row in ksa_rows)
        if target_type:
            clauses.append("target_type = ?")
            params.append(target_type)
        if target_ids:
            placeholders = ",".join("?" for _ in target_ids)
            clauses.append(f"target_id IN ({placeholders})")
            params.extend(target_ids)
        if issue_type:
            clauses.append("issue_type = ?")
            params.append(issue_type)
        if severity:
            clauses.append("severity = ?")
            params.append(severity)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"""
            SELECT *
            FROM quality_issues
            {where}
            ORDER BY issue_id
            LIMIT ?
            """,
            params + [clamp_limit(limit)],
        ).fetchall()
    issues = rows_to_dicts(rows)
    if not issues:
        return not_found_response("품질 이슈 조회 결과가 없습니다.")
    return tool_response(
        {"quality_issues": issues},
        audit={
            "data_sources": ["quality_issues"],
            "returned": len(issues),
            "generated_at": now_utc(),
        },
    )


def resolve_ncs_query_scope(
    query: str,
    major_code: str | None = None,
    middle_code: str | None = None,
    small_code: str | None = None,
    sub_code: str | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Resolve a natural-language query against NCS hierarchy, tasks, and KSA concepts."""
    with open_db() as conn:
        result = training_resolve_ncs_query_scope(
            conn,
            query,
            major_code=major_code,
            middle_code=middle_code,
            small_code=small_code,
            sub_code=sub_code,
            limit=limit,
        )
    # The domain resolver uses ok=bool(candidates). A completed lookup with
    # no candidates is an empty result, not a transport/tool failure. Keep
    # explicit failures and malformed payloads on the normal error path.
    completed_without_match = (
        result.get("ok") is False
        and result.get("candidates") == []
        and isinstance(result.get("query"), str)
        and isinstance(result.get("normalized_query"), str)
        and not any(key in result for key in ("error", "isError", "timeout", "timed_out"))
    )
    return tool_response(
        result,
        ok=True if completed_without_match else None,
        audit={
            "data_sources": [
                "classifications",
                "competency_units",
                "competency_elements",
                "performance_criteria",
                "ontology_concepts",
            ],
            "generated_at": now_utc(),
        },
    )


def search_training_courses(
    query: str | None = None,
    major_code: str | None = None,
    unit_code: str | None = None,
    concept_query: str | None = None,
    limit: int = 20,
    link_limit: int = DEFAULT_COURSE_LINK_LIMIT,
    compact: bool = True,
    unit_codes: list[str] | None = None,
) -> dict[str, Any]:
    """Search cached NCS training courses collected from openapi18."""
    with open_db() as conn:
        courses = training_search_courses(
            conn,
            query=query,
            major_code=major_code,
            unit_code=unit_code,
            concept_query=concept_query,
            limit=limit,
            link_limit=link_limit,
            compact=compact,
            unit_codes=unit_codes,
        )
        total_count = training_count_courses(
            conn,
            query=query,
            major_code=major_code,
            unit_code=unit_code,
            concept_query=concept_query,
            unit_codes=unit_codes,
        )
    return tool_response(
        {
            "ok": True,
            "total_count": total_count,
            "query": query,
            "major_code": major_code,
            "unit_code": unit_code,
            "concept_query": concept_query,
            "training_courses": courses,
        },
        audit={
            "data_sources": (
                ["ncs_training_courses", "NCS training link tables"]
                if compact
                else [
                    "ncs_training_courses",
                    "ncs_training_course_unit_links",
                    "ncs_training_course_concept_links",
                    "ncs_training_course_element_links",
                    "training_goal_concept_links",
                    "training_delivery_relations",
                ]
            ),
            "returned": len(courses),
            "generated_at": now_utc(),
            "sqf_used": False,
            "learning_modules_used": False,
        },
        include_data_alias=False,
    )


def get_training_course(
    training_course_id: int,
    link_limit: int = DEFAULT_COURSE_LINK_LIMIT,
) -> dict[str, Any]:
    """Return one cached NCS training course with NCS unit and KSA concept links."""
    with open_db() as conn:
        result = training_get_course(conn, training_course_id, link_limit=link_limit)
        unit_codes = sorted({str(link["unit_code"]) for link in result.get("unit_links") or []})
        if unit_codes:
            names = conn.execute(
                "SELECT unit_code, unit_name_raw FROM competency_units "
                f"WHERE unit_code IN ({', '.join('?' for _ in unit_codes)})",
                unit_codes,
            )
            result["linked_unit_names"] = {row["unit_code"]: row["unit_name_raw"] for row in names}
    return tool_response(result, include_data_alias=False)


@builder_only_operation
def build_training_course_ontology_links(
    major_code: str | None = None,
    reset: bool = False,
) -> dict[str, Any]:
    """Build links from NCS training courses to KSA ontology concepts."""
    with open_db() as conn:
        result = training_build_course_links(conn, major_code=major_code, reset=reset)
    return tool_response(
        {"ok": True, **result},
        audit={
            "data_sources": [
                "ncs_training_courses",
                "ncs_training_course_unit_links",
                "ncs_training_course_concept_links",
                "ncs_training_course_element_links",
                "training_goal_concept_links",
                "training_delivery_relations",
                "ontology_concepts",
            ],
            "generated_at": now_utc(),
        },
    )


@builder_only_operation
def import_career_paths(
    csv_path: str,
    encoding: str = "cp949",
    reset: bool = False,
    limit: int | None = None,
) -> dict[str, Any]:
    """Import an NCS career development path CSV and link rows to NCS classifications and units."""
    with open_db() as conn:
        result = ncs_import_career_paths_csv(
            conn,
            csv_path,
            encoding=encoding,
            reset=reset,
            limit=limit,
        )
    return tool_response(
        result,
        audit={
            "data_sources": ["NCS career development path CSV", "ncs_career_paths"],
            "generated_at": now_utc(),
        },
    )


def search_career_paths(
    query: str | None = None,
    unit_code: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search career-development rows instead of returning an unrelated global summary."""
    clauses: list[str] = []
    params: list[Any] = []
    if query:
        clauses.append(
            "(job_name LIKE ? OR competency_name LIKE ? OR position_name LIKE ?)"
        )
        pattern = f"%{query}%"
        params.extend([pattern, pattern, pattern])
    if unit_code:
        clauses.append("matched_unit_code = ?")
        params.append(unit_code)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with open_db() as conn:
        rows = conn.execute(
            f"""
            SELECT career_path_id, job_code_raw, job_name,
                   competency_code_raw, competency_level_raw, competency_name,
                   position_level_raw, position_name,
                   major_code, middle_code, small_code, sub_code,
                   matched_unit_code, confidence_score, review_status
            FROM ncs_career_paths
            {where}
            ORDER BY
                CASE WHEN ? IS NOT NULL AND job_name = ? THEN 0
                     WHEN ? IS NOT NULL AND competency_name = ? THEN 1
                     WHEN ? IS NOT NULL AND job_name LIKE ? THEN 2
                     WHEN ? IS NOT NULL AND competency_name LIKE ? THEN 3
                     ELSE 4 END,
                job_name, competency_name, career_path_id
            LIMIT ?
            """,
            (
                *params,
                query,
                query,
                query,
                query,
                query,
                f"{query}%" if query else None,
                query,
                f"{query}%" if query else None,
                clamp_limit(limit, default=20, maximum=100),
            ),
        ).fetchall()
    return tool_response(
        {"query": query, "unit_code": unit_code, "career_paths": rows_to_dicts(rows)},
        audit={"data_sources": ["ncs_career_paths"], "generated_at": now_utc()},
    )


def get_career_path_summary(limit: int = 20) -> dict[str, Any]:
    """Summarize imported NCS career development paths and unmatched competency rows."""
    with open_db() as conn:
        result = ncs_career_path_summary(conn, limit=limit)
    return tool_response(
        result,
        audit={
            "data_sources": ["ncs_career_paths"],
            "generated_at": now_utc(),
        },
    )


def query_qualification_items(
    unit_code: str,
    page_no: int = 1,
    num_of_rows: int = 10,
    timeout: int = 30,
) -> dict[str, Any]:
    """Query live qualification items linked to one NCS competency unit code."""
    settings = load_settings()
    if not settings.qualification_service_key:
        return error_response("qualification_service_key_missing")
    result = qualification_fetch_page(
        settings.qualification_service_key,
        unit_code=unit_code,
        page_no=page_no,
        num_of_rows=num_of_rows,
        timeout=timeout,
    )
    return tool_response(
        result,
        audit={
            "data_sources": ["ncsClCdJm/getNcsClCdJmList"],
            "generated_at": now_utc(),
        },
    )


def get_qualification_error_report(limit: int = 50) -> dict[str, Any]:
    """Report cached NCS qualification API collection errors by status, major, and sample unit."""
    with open_db() as conn:
        result = qualification_cached_error_report(conn, limit=limit)
    return tool_response(
        result,
        audit={
            "data_sources": ["ncs_qualification_collection_status", "competency_units", "classifications"],
            "generated_at": now_utc(),
        },
    )


@builder_only_operation
def retry_qualification_errors(
    major_code: str | None = None,
    limit_units: int | None = None,
    page_no: int = 1,
    num_of_rows: int = 50,
    max_pages: int | None = None,
    timeout: int = 30,
    request_delay: float = 1.0,
    max_retries: int = 5,
    retry_backoff_seconds: float = 5.0,
    retry_ready_only: bool = True,
) -> dict[str, Any]:
    """Retry qualification API error units, respecting next_retry_at by default."""
    settings = load_settings()
    if not settings.qualification_service_key:
        return error_response("qualification_service_key_missing")
    result = qualification_retry_error_units(
        settings.db_path,
        settings.qualification_service_key,
        major_code=major_code,
        limit_units=limit_units,
        page_no=page_no,
        num_of_rows=num_of_rows,
        max_pages=max_pages,
        timeout=timeout,
        request_delay=request_delay,
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff_seconds,
        retry_ready_only=retry_ready_only,
    )
    return tool_response(
        result,
        audit={
            "data_sources": [
                "ncsClCdJm/getNcsClCdJmList",
                "ncs_qualification_collection_status",
                "ncs_qualification_items",
                "ncs_unit_qualification_links",
            ],
            "generated_at": now_utc(),
        },
    )


def search_qualification_items(
    unit_code: str | None = None,
    qualification_name: str | None = None,
    qualification_code: str | None = None,
    unit_type: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search cached qualification items linked to NCS competency units."""
    with open_db() as conn:
        raw_links = qualification_search_links(
            conn,
            unit_code=unit_code,
            qualification_name=qualification_name,
            qualification_code=qualification_code,
            unit_type=unit_type,
            limit=limit,
        )
        qualification_fields = (
            "unit_code",
            "jm_cd",
            "jm_nm",
            "exam_insti_nm",
            "compe_unit_name",
            "organ_std_ver_cd",
            "ablt_unit_typ_cd",
            "ablt_unit_typ_nm",
            "min_edu_trng_tm",
            "unit_name",
            "major_code",
            "major_name",
            "confidence_score",
            "review_status",
        )
        links = [
            {field: row.get(field) for field in qualification_fields}
            for row in raw_links
        ]
        if sqlite_object_exists(conn, "ncs_qualification_collection_status"):
            summary = qualification_cached_summary(conn, limit=10)
            summary["collection_status_available"] = True
        else:
            summary = {
                "ok": True,
                "qualification_item_count": int(
                    conn.execute("SELECT COUNT(*) FROM ncs_qualification_items").fetchone()[0]
                ),
                "unit_qualification_link_count": int(
                    conn.execute("SELECT COUNT(*) FROM ncs_unit_qualification_links").fetchone()[0]
                ),
                "collection_status_available": False,
                "missing_optional_tables": ["ncs_qualification_collection_status"],
            }
    return tool_response(
        {
            "qualification_links": links,
            "summary": summary,
        },
        audit={
            "data_sources": ["ncs_qualification_items", "ncs_unit_qualification_links"],
            "generated_at": now_utc(),
        },
    )


def query_job_base_competencies(
    major_code: str = "02",
    module_name: str | None = None,
    page_no: int = 1,
    num_of_rows: int = 10,
    timeout: int = 30,
) -> dict[str, Any]:
    """Query live NCS job base competencies by major code and optional unit-name keyword."""
    settings = load_settings()
    if not settings.job_base_service_key:
        return error_response("job_base_service_key_missing")
    result = job_base_fetch_page(
        settings.job_base_service_key,
        major_code=major_code,
        module_name=module_name,
        page_no=page_no,
        num_of_rows=num_of_rows,
        timeout=timeout,
    )
    return tool_response(
        result,
        audit={
            "data_sources": ["ncsJobBase/openapi19"],
            "generated_at": now_utc(),
        },
    )


def search_job_base_competencies(
    unit_code: str | None = None,
    competency_name: str | None = None,
    factor_name: str | None = None,
    major_code: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search cached NCS job base competencies linked to NCS competency units."""
    requested_limit = clamp_limit(limit, default=20, maximum=200)
    applied_limit = min(requested_limit, PUBLIC_JOB_BASE_LINK_LIMIT)
    with open_db() as conn:
        raw_links = job_base_search_links(
            conn,
            unit_code=unit_code,
            competency_name=competency_name,
            factor_name=factor_name,
            major_code=major_code,
            limit=applied_limit + 1,
        )
        truncated = len(raw_links) > applied_limit
        total_count = (
            job_base_count_links(
                conn,
                unit_code=unit_code,
                competency_name=competency_name,
                factor_name=factor_name,
                major_code=major_code,
            )
            if truncated
            else len(raw_links)
        )
        links = [
            {field: row.get(field) for field in PUBLIC_JOB_BASE_LINK_FIELDS}
            for row in raw_links[:applied_limit]
        ]
        summary = {
            "returned_count": len(links),
            "total_count": total_count,
            "truncated": total_count > len(links),
            "requested_limit": requested_limit,
            "applied_limit": applied_limit,
        }
    return tool_response(
        {
            "job_base_links": links,
            "summary": summary,
        },
        audit={
            "data_sources": [
                "ncs_job_base_competencies",
                "ncs_job_base_factors",
                "ncs_unit_job_base_links",
            ],
            "generated_at": now_utc(),
        },
    )


def _unit_without_courses_response(typed: Any, code: str, given: dict[str, str]) -> dict[str, Any]:
    """Why a unit code gave no course: no such unit, a classification it is not in, or no linked course."""
    registered = _unit_code_hint(code).get("registered_unit_code")
    if not registered:
        return _unit_not_found_response(typed, [])
    levels = zip(("major_code", "middle_code", "small_code", "sub_code"), re.findall(r"\d\d", registered))
    outside = {key: given[key] for key, digits in levels if given.get(key) and given[key] != digits}
    if outside:
        response = not_found_response(
            f"{registered}은(는) 등록된 능력단위이지만 함께 넣은 분류"
            f"({', '.join(f'{key}={value}' for key, value in outside.items())})에 속하지 않습니다. 분류를 빼고 다시 요청하세요."
        )
        response["error"]["outside_classification"] = outside
    else:
        response = not_found_response(
            f"{registered}은(는) 등록된 능력단위이지만, 이 서버에 수집된 훈련과정 가운데 연결된 것이 없습니다."
        )
    response["error"]["registered_unit_code"] = registered
    return response


def _unit_a_question_is_about(conn: Any, query: Any) -> str | None:
    """The one unit code of '0202020103 교육 추천해줘' or '0202020103 인력채용 교육'; None when another job is named too."""
    text = unicodedata.normalize("NFKC", str(query)).strip()
    codes = set(_NCS_SEARCH_UNIT_CODE.findall(text))
    if len(codes) != 1:
        return None
    code = codes.pop()
    rest = " ".join(_NCS_SEARCH_UNIT_CODE.sub(" ", text).split())
    if not rest or names_no_job(rest, TASK_TRAINING):
        return code
    subject = re.sub(r"\W", "", requested_subject(conn, rest, also=TRAINING_REQUEST_WORD_RE))
    names = conn.execute(
        "SELECT unit_name_raw FROM competency_units WHERE unit_code = :code OR SUBSTR(unit_code, 1, 10) = :code", {"code": code}
    ).fetchall()
    return code if subject and any(subject in re.sub(r"\W", "", str(row[0])) for row in names) else None


def _clarification_units(
    clarification: dict[str, Any], query: str, classification_filter: dict[str, Any]
) -> list[dict[str, Any]]:
    """Units to choose from: those the scope lookup matched, then what ncs_search finds."""
    matched = [row for row in clarification.get("candidates") or [] if isinstance(row, dict) and row.get("unit_code")]
    matched.sort(key=lambda row: row.get("candidate_type") != "unit")
    codes = [str(row["unit_code"]) for row in matched]
    if len(set(codes)) < 5:
        found = search_ncs(
            query=query, scope="unit", limit=5, classification_filter=classification_filter or None
        ).get("results", [])
        codes.extend(str(row["id"]) for row in found if row.get("type") == "unit")
    codes = list(dict.fromkeys(codes))[:5]
    with open_db() as conn:
        rows = conn.execute(
            "SELECT cu.unit_code, cu.unit_name_raw AS unit_name, "
            "c.major_name, c.middle_name, c.small_name, c.sub_name "
            f"FROM competency_units cu {unit_classification_join(conn)} "
            f"WHERE cu.unit_code IN ({', '.join('?' for _ in codes)})",
            codes,
        ).fetchall() if codes else []
    by_code = {row["unit_code"]: dict(row) for row in rows}
    return [by_code[code] for code in codes if code in by_code]


@mcp.tool(structured_output=False)
@guard_public_tool
def recommend_training_for_task(
    criteria_id: Annotated[int | None, Field(description="수행준거 ID")] = None,
    unit_code: Annotated[str | None, Field(description="능력단위코드. 알면 가장 정확")] = None,
    query: Annotated[str | None, Field(description="업무 이름. 예: 급여")] = None,
    major_code: Annotated[str | None, Field(description="대분류 두 자리")] = None,
    middle_code: Annotated[str | None, Field(description="중분류 두 자리")] = None,
    small_code: Annotated[str | None, Field(description="소분류 두 자리")] = None,
    sub_code: Annotated[str | None, Field(description="세분류 두 자리")] = None,
    mode: Annotated[str, Field(description="쓰지 않음")] = "all",
    current_concepts: Annotated[list[str] | None, Field(description="이미 아는 지식·기술. 모자란 쪽을 먼저 추천")] = None,
    preferred_max_hours: Annotated[float | None, Field(description="원하는 최대 시간")] = None,
    preferred_methods: Annotated[list[str] | None, Field(description="집체훈련, 원격훈련, 현장실습")] = None,
    limit: Annotated[int, Field(description="받을 개수")] = 5,
    save: Annotated[bool, Field(description="쓰지 않음")] = False,
    compact: Annotated[bool, Field(description="짧게 받기")] = False,
) -> dict[str, Any]:
    """업무나 능력단위에 맞는 훈련과정을 수행준거와 KSA 근거로 추천합니다. Recommend training from task evidence.

    The legacy save parameter is accepted for compatibility; MCP never saves results.
    """
    given = {"major_code": major_code, "middle_code": middle_code, "small_code": small_code, "sub_code": sub_code}
    codes, problem = _classification_filter_input({key: value for key, value in given.items() if value not in (None, "")})
    if problem:
        return error_response("invalid_tool_parameters", tool_name="recommend_training_for_task", message=problem)
    major_code, middle_code, small_code, sub_code = (codes.get(key) for key in given)
    if query and not unit_code and criteria_id is None:
        text = unicodedata.normalize("NFKC", str(query)).strip()
        asked = without_requester(_NCS_SEARCH_SET_ASIDE.sub("", text))
        if asked != text:
            query = text = asked
        if (
            # ... was read as every unit there is, and one of them recommended.
            not any(character.isalpha() for character in text) and not _NCS_SEARCH_CODE_ONLY.fullmatch(text)
            # 신입사원 교육 추천해줘 asks for a job first; 교육 by itself may be the job.
            or not codes and " " in text and names_no_job(query, TASK_TRAINING)
        ):
            return error_response("missing_task_locator", message=_JOB_NAME_MISSING)

    def recommend(conn: Any) -> dict[str, Any]:
        """Everything that reads the database, so that the capacity limit covers all of it."""
        given_code, subject = unit_code, query
        if query and not unit_code and criteria_id is None:
            given_code = _unit_a_question_is_about(conn, query)
            subject = None if given_code else query
        code = given_code
        if given_code:
            code, versions = _resolve_unit_code_input(given_code)
            if versions:
                return _unit_not_found_response(given_code, versions)
        elif query and criteria_id is None:
            subject = _training_subject(conn, query)
        located = bool(given_code) or criteria_id is not None
        # Next to a unit or a criterion, the question can only pick a task inside it.
        for wanted in dict.fromkeys((subject, None) if located else (subject,)):
            result = training_recommend_for_task(
                conn,
                criteria_id=criteria_id,
                unit_code=code,
                query=wanted,
                major_code=major_code,
                middle_code=middle_code,
                small_code=small_code,
                sub_code=sub_code,
                mode=mode,
                current_concepts=current_concepts,
                preferred_max_hours=preferred_max_hours,
                preferred_methods=preferred_methods,
                limit=limit,
                save=False,
            )
            if result.get("ok"):
                break
        if compact:
            result = training_compact_task_response(result, recommendation_limit=limit)
        if result.get("ok"):
            result.setdefault("disclaimer", DISCLAIMER)
        clarification = result.get("clarification")
        error_code = (result.get("error") or {}).get("code") if result.get("ok") is False else None
        unknown = _unknown_classification_text(codes) if codes and error_code else None
        if unknown:
            result = not_found_response(unknown)
            result["error"]["unknown_classification"] = True
        elif error_code == "NOT_FOUND" and given_code:
            result = _unit_without_courses_response(given_code, code, codes)
        elif error_code == "NOT_FOUND" and criteria_id is not None:
            result = not_found_response(
                f"수행준거를 찾을 수 없습니다: {_echo_input(criteria_id)}. "
                "수행준거 ID는 ncs_unit_detail(include=[\"criteria\"])이나 ncs_search(scope=\"criteria\")에서 확인하세요."
            )
        elif error_code == "missing_task_locator":
            result["error"]["message"] = (
                "추천할 대상이 없습니다. 직무나 과업 이름은 query에, 능력단위코드는 unit_code에, "
                "수행준거 ID는 criteria_id에 넣으세요."
            )
        elif subject and isinstance(clarification, dict):
            clarification["units"] = _clarification_units(clarification, subject, codes)
        return result

    result, capacity, failure = execute_capacity_bound_recommendation("recommend_training_for_task", recommend)
    if failure is not None:
        return failure
    try:
        assert result is not None
        result["capacity"] = capacity
        return tool_response(result)
    except Exception as exc:
        return recommendation_execution_error(
            "recommend_training_for_task",
            exc,
            capacity,
        )


@mcp.tool()
@guard_public_tool
def recommend_training_transition(
    current_query: str,
    target_query: str,
    major_code: str | None = None,
    current_major_code: str | None = None,
    target_major_code: str | None = None,
    current_middle_code: str | None = None,
    target_middle_code: str | None = None,
    current_small_code: str | None = None,
    target_small_code: str | None = None,
    current_sub_code: str | None = None,
    target_sub_code: str | None = None,
    mode: str = "all",
    preferred_max_hours: float | None = None,
    preferred_methods: list[str] | None = None,
    limit: int = 5,
    save: bool = False,
    compact: bool = False,
) -> dict[str, Any]:
    """Recommend training for moving from one NCS scope to another using KSA gap analysis.

    The legacy save parameter is accepted for compatibility; MCP never saves results.
    """
    result, capacity, failure = execute_capacity_bound_recommendation(
        "recommend_training_transition",
        lambda conn: training_recommend_transition(
            conn,
            current_query=current_query,
            target_query=target_query,
            major_code=major_code,
            current_major_code=current_major_code,
            target_major_code=target_major_code,
            current_middle_code=current_middle_code,
            target_middle_code=target_middle_code,
            current_small_code=current_small_code,
            target_small_code=target_small_code,
            current_sub_code=current_sub_code,
            target_sub_code=target_sub_code,
            mode=mode,
            preferred_max_hours=preferred_max_hours,
            preferred_methods=preferred_methods,
            limit=limit,
            save=False,
        ),
    )
    if failure is not None:
        return failure
    try:
        assert result is not None
        if compact:
            result = training_compact_transition_response(
                result,
                recommendation_limit=limit,
            )
        if result.get("ok"):
            result.setdefault("disclaimer", DISCLAIMER)
        result["capacity"] = capacity
        return tool_response(result)
    except Exception as exc:
        return recommendation_execution_error(
            "recommend_training_transition",
            exc,
            capacity,
        )


@mcp.tool()
@guard_public_tool
def plan_ncs_education_path(
    current_query: str,
    target_query: str,
    plan_objective: str | None = None,
    target_population: str | None = None,
    scenario: str | None = None,
    major_code: str | None = None,
    current_major_code: str | None = None,
    target_major_code: str | None = None,
    current_middle_code: str | None = None,
    target_middle_code: str | None = None,
    current_small_code: str | None = None,
    target_small_code: str | None = None,
    current_sub_code: str | None = None,
    target_sub_code: str | None = None,
    mode: str = "all",
    preferred_max_hours: float | None = None,
    preferred_methods: list[str] | None = None,
    preferred_facilities: list[str] | None = None,
    limit: int = 5,
    save: bool = False,
) -> dict[str, Any]:
    """Build an NCS education-system plan with KSA evidence and delivery-fit matrix."""
    try:
        route_evidence = aihr_plan_route_evidence(
            current_query,
            target_query,
            available_tool_names=set(
                tool_registry.mcp_tools_for_mode(operator_tools_enabled=False)
            ),
            major_code=major_code,
            current_major_code=current_major_code,
            target_major_code=target_major_code,
            current_middle_code=current_middle_code,
            target_middle_code=target_middle_code,
            current_small_code=current_small_code,
            target_small_code=target_small_code,
            current_sub_code=current_sub_code,
            target_sub_code=target_sub_code,
        )
        route_contract_schema = (
            route_evidence.get("route_contract", {}).get("schema")
            if isinstance(route_evidence.get("route_contract"), dict)
            else route_evidence.get("schema")
        )
        route_fingerprint = route_evidence.get("route_fingerprint")
        missing_route_fields = _missing_aihr_plan_query_route_fields(route_evidence)
    except Exception as exc:
        return recommendation_execution_error(
            "plan_ncs_education_path",
            exc,
            None,
        )
    if missing_route_fields:
        route_failure_payload = {
            "ok": False,
            "error": {
                "code": "missing_query_route_contract",
                "message": "AI-HR education planner route contract is incomplete.",
                "missing_fields": missing_route_fields,
            },
            "query_route": route_evidence,
            "route_contract_schema": route_contract_schema,
            "route_fingerprint": route_fingerprint,
            "missing_query_route_fields": missing_route_fields,
            "disclaimer": DISCLAIMER,
        }
        route_failure_data = {
            "query_route": route_evidence,
            "route_contract_schema": route_contract_schema,
            "route_fingerprint": route_fingerprint,
            "missing_query_route_fields": missing_route_fields,
        }
        return tool_response(route_failure_payload, data=route_failure_data)
    result, capacity, failure = execute_capacity_bound_recommendation(
        "plan_ncs_education_path",
        lambda conn: training_recommend_transition(
            conn,
            current_query=current_query,
            target_query=target_query,
            major_code=major_code,
            current_major_code=current_major_code,
            target_major_code=target_major_code,
            current_middle_code=current_middle_code,
            target_middle_code=target_middle_code,
            current_small_code=current_small_code,
            target_small_code=target_small_code,
            current_sub_code=current_sub_code,
            target_sub_code=target_sub_code,
            mode=mode,
            preferred_max_hours=preferred_max_hours,
            preferred_methods=preferred_methods,
            preferred_facilities=preferred_facilities,
            limit=limit,
            save=False,
        ),
    )
    if failure is not None:
        return failure
    try:
        assert result is not None
        if result.get("ok"):
            result = training_compact_transition_response(
                result,
                recommendation_limit=limit,
            )
            result = training_compact_education_plan_response(
                result,
                plan_objective=plan_objective,
                target_population=target_population,
                scenario=scenario,
                recommendation_limit=limit,
            )
            result["query_route"] = route_evidence
            result["route_contract_schema"] = route_contract_schema
            result["route_fingerprint"] = route_fingerprint
            missing_route_fields = []
            result["missing_query_route_fields"] = missing_route_fields
            result.setdefault("disclaimer", DISCLAIMER)
        result["capacity"] = capacity
        return tool_response(result)
    except Exception as exc:
        return recommendation_execution_error(
            "plan_ncs_education_path",
            exc,
            capacity,
        )


def search_ncs_reference_chunks(
    query: str,
    document_id: int | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search imported NCS reference chunks and return summaries with page/chunk locations."""
    payload, audit = legacy_search_ncs_reference_chunks_payload(
        open_db,
        query=query,
        document_id=document_id,
        limit=limit,
    )
    return tool_response(payload, audit=audit)


@mcp.tool()
@guard_public_tool
def recommend_task_transitions(
    criteria_id: int | None = None,
    query: str | None = None,
    unit_code: str | None = None,
    mode: str = "all",
    limit: int = 10,
    evidence_limit: int = 12,
) -> dict[str, Any]:
    """Recommend nearby NCS tasks for upskilling/reskilling from atomic KSA ontology links."""
    with open_db() as conn:
        result = db_recommend_task_transitions(
            conn,
            criteria_id=criteria_id,
            query=query,
            unit_code=unit_code,
            mode=mode,
            limit=limit,
            evidence_limit=evidence_limit,
        )
    return tool_response(
        result,
        audit={
            "data_sources": [
                "task_similarity_links",
                "task_ksa_concept_relations",
                "ksa_atomic_items",
                "ontology_concepts",
            ],
            "generated_at": now_utc(),
        },
    )


def insert_review_audit(
    conn,
    *,
    entity_type: str,
    entity_id: str,
    action: str,
    previous_status: str | None,
    new_status: str | None,
    reviewer_id: str | None,
    notes: str | None,
    source_decision_packet: str | None = None,
    source_artifact_hash: str | None = None,
    rationale: str | None = None,
    evidence_refs: list[Any] | None = None,
    created_by_tool: str | None = None,
    run_artifact: str | None = None,
) -> None:
    evidence_refs_json = json.dumps(evidence_refs or [], ensure_ascii=False)
    stored_source_decision_packet = normalize_source_decision_packet_ref(
        source_decision_packet,
        extensions=TRUSTED_REVIEW_PACKET_EXTENSIONS,
    )
    conn.execute(
        """
        INSERT INTO review_audit_log(
            entity_type, entity_id, action, previous_status,
            new_status, reviewer_id, notes, source_decision_packet,
            source_artifact_hash, rationale, evidence_refs_json,
            created_by_tool, run_artifact, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            entity_type,
            entity_id,
            action,
            previous_status,
            new_status,
            reviewer_id,
            notes,
            stored_source_decision_packet,
            source_artifact_hash,
            rationale,
            evidence_refs_json,
            created_by_tool,
            run_artifact,
            now_utc(),
        ),
    )


REVIEWABLE_LINK_STATUSES = {
    "human_reviewed",
    "reviewed",
    "accepted",
    "rejected",
    "candidate",
    "candidate_auto",
    "auto_linked",
    "review_required",
}
TRUSTED_REVIEW_STATUSES = {"human_reviewed", "reviewed", "accepted"}
AUTOMATED_REVIEWER_IDS = {"", "automated_eval_gate", "automation", "mcp", "system"}


def normalize_review_link_status(review_status: str) -> str | None:
    status = " ".join(str(review_status or "").strip().split())
    return status if status in REVIEWABLE_LINK_STATUSES else None


TRUSTED_REVIEW_PACKET_EXTENSIONS = REVIEW_PACKET_EXTENSIONS


def _review_packet_sha256(path: Path) -> str:
    return shared_review_packet_sha256(path)


def _resolve_review_packet_artifact(source_decision_packet: str | None) -> Path | None:
    return resolve_repo_reports_artifact(
        source_decision_packet,
        extensions=TRUSTED_REVIEW_PACKET_EXTENSIONS,
    )


def trusted_review_provenance_blockers(
    *,
    review_status: str,
    reviewer_id: str | None,
    source_decision_packet: str | None,
    source_artifact_hash: str | None,
    rationale: str | None,
) -> list[str]:
    if review_status not in TRUSTED_REVIEW_STATUSES:
        return []
    blockers: list[str] = []
    if (reviewer_id or "").strip().lower() in AUTOMATED_REVIEWER_IDS:
        blockers.append("trusted_status_requires_explicit_human_reviewer_id")
    if not (source_decision_packet or "").strip():
        blockers.append("trusted_status_requires_source_decision_packet")
    packet_path = _resolve_review_packet_artifact(source_decision_packet)
    if source_decision_packet and packet_path is None:
        blockers.append("trusted_status_requires_packet_backed_source_decision_packet")
    if not (source_artifact_hash or "").strip():
        blockers.append("trusted_status_requires_source_artifact_hash")
    elif not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", str(source_artifact_hash)):
        blockers.append("trusted_status_requires_sha256_source_artifact_hash")
    elif packet_path is not None:
        expected_hash = "sha256:" + _review_packet_sha256(packet_path)
        if str(source_artifact_hash).lower() != expected_hash:
            blockers.append("trusted_status_requires_matching_source_artifact_hash")
    if not (rationale or "").strip():
        blockers.append("trusted_status_requires_rationale")
    return blockers


def normalize_optional_confidence(confidence_score: float | None) -> float | None:
    if confidence_score is None:
        return None
    value = float(confidence_score)
    if value < 0 or value > 1:
        raise ValueError("confidence_score must be between 0 and 1")
    return value


def concept_with_aliases(conn, concept_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT *
        FROM ontology_concepts
        WHERE concept_id = ?
        """,
        (concept_id,),
    ).fetchone()
    if row is None:
        return None
    aliases = conn.execute(
        """
        SELECT alias_id, alias_text, normalized_alias_key, alias_source, created_at
        FROM ontology_concept_aliases
        WHERE concept_id = ?
        ORDER BY alias_text
        """,
        (concept_id,),
    ).fetchall()
    return {**row_to_dict(row), "aliases": rows_to_dicts(aliases)}


def search_ontology_concepts(
    query: str | None = None,
    concept_type: str | None = None,
    definition_status: str | None = None,
    review_status: str | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search ontology concept nodes with alias and evidence counts."""
    clauses: list[str] = []
    params: list[Any] = []
    if concept_type:
        clauses.append("oc.concept_type = ?")
        params.append(concept_type)
    if definition_status:
        clauses.append("oc.definition_status = ?")
        params.append(definition_status)
    if review_status:
        clauses.append("oc.review_status = ?")
        params.append(review_status)
    if query:
        like = f"%{query}%"
        clauses.append(
            """
            (
                oc.concept_name LIKE ?
                OR oc.definition LIKE ?
                OR EXISTS (
                    SELECT 1
                    FROM ontology_concept_aliases alias
                    WHERE alias.concept_id = oc.concept_id
                      AND alias.alias_text LIKE ?
                )
            )
            """
        )
        params.extend([like, like, like])
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    if query:
        ordering = """
            CASE
                WHEN TRIM(oc.concept_name) = TRIM(?) COLLATE NOCASE THEN 0
                WHEN EXISTS (
                    SELECT 1 FROM ontology_concept_aliases alias
                    WHERE alias.concept_id = oc.concept_id
                      AND TRIM(alias.alias_text) = TRIM(?) COLLATE NOCASE
                ) THEN 1
                WHEN oc.concept_name LIKE ? THEN 2
                WHEN EXISTS (
                    SELECT 1 FROM ontology_concept_aliases alias
                    WHERE alias.concept_id = oc.concept_id
                      AND alias.alias_text LIKE ?
                ) THEN 3
                WHEN oc.concept_name LIKE ? THEN 4
                WHEN EXISTS (
                    SELECT 1 FROM ontology_concept_aliases alias
                    WHERE alias.concept_id = oc.concept_id
                      AND alias.alias_text LIKE ?
                ) THEN 5
                WHEN oc.definition LIKE ? THEN 6
                ELSE 7
            END,
            CASE oc.review_status
                WHEN 'human_reviewed' THEN 0
                WHEN 'reviewed' THEN 1
                WHEN 'accepted' THEN 1
                ELSE 2
            END,
            oc.concept_type,
            LENGTH(oc.concept_name),
            oc.concept_name
        """
        ordering_params: list[Any] = [
            query,
            query,
            f"{query}%",
            f"{query}%",
            like,
            like,
            like,
        ]
    else:
        ordering = "oc.review_status, oc.concept_type, oc.concept_name"
        ordering_params = []
    with open_db() as conn:
        # Hosted ontology snapshots replace the large relation/link tables with
        # postings.  Keep the public row shape identical while using posting
        # metadata for counts; counts must not require decoding every edge.
        compact_ontology = has_compact_ontology_postings(conn)
        compact_criteria = has_compact_criteria_postings(conn)
        if compact_ontology:
            relation_count_sql = """
                COALESCE((
                    SELECT SUM(post.target_count)
                    FROM ontology_relation_outgoing AS post
                    WHERE post.source_concept_id = oc.concept_id
                ), 0)
            """
        elif sqlite_object_exists(conn, "ontology_concept_relations"):
            relation_count_sql = """
                (SELECT COUNT(DISTINCT rel.relation_id)
                 FROM ontology_concept_relations AS rel
                 WHERE rel.source_concept_id = oc.concept_id)
            """
        else:
            relation_count_sql = "0"
        if compact_criteria:
            criteria_count_sql = """
                COALESCE((
                    SELECT post.criteria_count
                    FROM criteria_concept_inverse AS post
                    WHERE post.concept_id = oc.concept_id
                ), 0)
            """
        elif sqlite_object_exists(conn, "criteria_concept_links"):
            criteria_count_sql = """
                (SELECT COUNT(DISTINCT ccl.criteria_id)
                 FROM criteria_concept_links AS ccl
                 WHERE ccl.concept_id = oc.concept_id)
            """
        else:
            criteria_count_sql = "0"
        alias_count_sql = (
            "(SELECT COUNT(DISTINCT alias.alias_id) FROM "
            "ontology_concept_aliases AS alias WHERE alias.concept_id = oc.concept_id)"
            if sqlite_object_exists(conn, "ontology_concept_aliases")
            else "0"
        )
        ksa_count_sql = (
            "(SELECT COUNT(DISTINCT kcl.ksa_id) FROM ksa_concept_links AS kcl "
            "WHERE kcl.concept_id = oc.concept_id)"
            if sqlite_object_exists(conn, "ksa_concept_links")
            else "0"
        )
        learning_module_count_sql = (
            "(SELECT COUNT(DISTINCT lmcl.learn_module_seq) "
            "FROM learning_module_concept_links AS lmcl "
            "WHERE lmcl.concept_id = oc.concept_id)"
            if sqlite_object_exists(conn, "learning_module_concept_links")
            else "0"
        )
        rows = conn.execute(
            f"""
            SELECT
                oc.concept_id, oc.concept_name, oc.normalized_key,
                oc.concept_type, oc.definition, oc.definition_status,
                oc.relation_status, oc.review_status,
                {alias_count_sql} AS alias_count,
                {relation_count_sql} AS relation_count,
                {ksa_count_sql} AS ksa_link_count,
                {criteria_count_sql} AS criteria_link_count,
                {learning_module_count_sql} AS learning_module_count
            FROM ontology_concepts oc
            {where}
            ORDER BY {ordering}
            LIMIT ?
            """,
            params + ordering_params + [clamp_limit(limit, default=20, maximum=100)],
        ).fetchall()
    return tool_response(
        {
            "query": query,
            "concept_type": concept_type,
            "concepts": rows_to_dicts(rows),
        },
        audit={
            "data_sources": [
                "ontology_concepts",
                "ontology_concept_aliases",
                "ksa_concept_links",
                "criteria_concept_links",
                "learning_module_concept_links",
            ],
            "generated_at": now_utc(),
        },
    )


@mcp.tool()
@guard_public_tool
def get_concept_evidence(concept_id: int, limit: int = 20) -> dict[str, Any]:
    """Return source KSA, criteria, learning-module, relation, and recommendation evidence for a concept."""
    max_rows = clamp_limit(limit, default=20, maximum=100)
    with open_db() as conn:
        concept = concept_with_aliases(conn, concept_id)
        if concept is None:
            return error_response("concept_not_found", concept_id=concept_id)
        compact_ontology = has_compact_ontology_postings(conn)
        if compact_ontology:
            relation_rows = ontology_relation_rows
            outgoing_rows = relation_rows(conn, source_ids=[concept_id])
            incoming_rows = relation_rows(conn, target_ids=[concept_id])
            endpoint_ids = {
                int(row["target_concept_id"])
                for row in outgoing_rows
            } | {
                int(row["source_concept_id"])
                for row in incoming_rows
            }
            names: dict[int, dict[str, Any]] = {}
            if endpoint_ids:
                placeholders = ",".join("?" for _ in endpoint_ids)
                endpoint_rows = conn.execute(
                    f"""
                    SELECT concept_id, concept_name, concept_type
                    FROM ontology_concepts
                    WHERE concept_id IN ({placeholders})
                    """,
                    sorted(endpoint_ids),
                ).fetchall()
                names = {
                    int(row[0]): {
                        "concept_name": row[1],
                        "concept_type": row[2],
                    }
                    for row in endpoint_rows
                }
            outgoing = [
                {
                    "relation_id": row["relation_id"],
                    "relation_type": row["relation_type"],
                    "relation_label": row["relation_label"],
                    "review_status": row["review_status"],
                    "target_concept_id": row["target_concept_id"],
                    "target_concept_name": names.get(
                        int(row["target_concept_id"]), {}
                    ).get("concept_name"),
                    "target_concept_type": names.get(
                        int(row["target_concept_id"]), {}
                    ).get("concept_type"),
                }
                for row in outgoing_rows
            ]
            incoming = [
                {
                    "relation_id": row["relation_id"],
                    "relation_type": row["relation_type"],
                    "relation_label": row["relation_label"],
                    "review_status": row["review_status"],
                    "source_concept_id": row["source_concept_id"],
                    "source_concept_name": names.get(
                        int(row["source_concept_id"]), {}
                    ).get("concept_name"),
                    "source_concept_type": names.get(
                        int(row["source_concept_id"]), {}
                    ).get("concept_type"),
                }
                for row in incoming_rows
            ]
            outgoing.sort(key=lambda row: (row["relation_type"], row["target_concept_name"] or ""))
            incoming.sort(key=lambda row: (row["relation_type"], row["source_concept_name"] or ""))
            outgoing = outgoing[:max_rows]
            incoming = incoming[:max_rows]
        else:
            outgoing = conn.execute(
                """
                SELECT
                    rel.relation_id, rel.relation_type, rel.relation_label,
                    rel.review_status, target.concept_id AS target_concept_id,
                    target.concept_name AS target_concept_name,
                    target.concept_type AS target_concept_type
                FROM ontology_concept_relations rel
                JOIN ontology_concepts target ON target.concept_id = rel.target_concept_id
                WHERE rel.source_concept_id = ?
                ORDER BY rel.relation_type, target.concept_name
                LIMIT ?
                """,
                (concept_id, max_rows),
            ).fetchall()
            incoming = conn.execute(
                """
                SELECT
                    rel.relation_id, rel.relation_type, rel.relation_label,
                    rel.review_status, source.concept_id AS source_concept_id,
                    source.concept_name AS source_concept_name,
                    source.concept_type AS source_concept_type
                FROM ontology_concept_relations rel
                JOIN ontology_concepts source ON source.concept_id = rel.source_concept_id
                WHERE rel.target_concept_id = ?
                ORDER BY rel.relation_type, source.concept_name
                LIMIT ?
                """,
                (concept_id, max_rows),
            ).fetchall()
        classification_join = unit_classification_join(conn)
        ksa_rows = conn.execute(
            f"""
            SELECT
                kcl.link_id, kcl.link_status, ki.ksa_id, ki.ksa_type_name,
                ki.ksa_no, ki.ksa_text_raw, ki.ksa_text_refined,
                ce.element_id, ce.element_name_raw, ce.unit_code,
                cu.unit_name_raw, c.major_code, c.major_name,
                c.middle_code, c.middle_name, c.small_code, c.small_name,
                c.sub_code, c.sub_name
            FROM ksa_concept_links kcl
            JOIN ksa_items ki ON ki.ksa_id = kcl.ksa_id
            JOIN competency_elements ce ON ce.element_id = ki.element_id
            JOIN competency_units cu ON cu.unit_code = ce.unit_code
            {classification_join}
            WHERE kcl.concept_id = ?
            ORDER BY ce.unit_code, ce.element_id, ki.ksa_type_code, ki.ksa_id
            LIMIT ?
            """,
            (concept_id, max_rows),
        ).fetchall()
        if has_compact_criteria_postings(conn):
            criteria_ids = concept_criteria_ids(conn, [concept_id]).get(concept_id, [])
            if criteria_ids:
                placeholders = ",".join("?" for _ in criteria_ids)
                criteria_rows = conn.execute(
                    f"""
                    SELECT
                        NULL AS link_id, 'criteria_concept_posting' AS relation_type,
                        'raw' AS link_status,
                        pc.criteria_id, pc.criteria_no, pc.criteria_text_raw,
                        pc.criteria_text_refined, ce.element_id, ce.element_name_raw,
                        ce.unit_code, cu.unit_name_raw
                    FROM performance_criteria pc
                    JOIN competency_elements ce ON ce.element_id = pc.element_id
                    JOIN competency_units cu ON cu.unit_code = ce.unit_code
                    WHERE pc.criteria_id IN ({placeholders})
                    ORDER BY ce.unit_code, ce.element_id, pc.criteria_id
                    LIMIT ?
                    """,
                    [*criteria_ids, max_rows],
                ).fetchall()
            else:
                criteria_rows = []
        elif sqlite_object_exists(conn, "criteria_concept_links"):
            criteria_rows = conn.execute(
                """
                SELECT
                    ccl.link_id, ccl.relation_type, ccl.link_status,
                    pc.criteria_id, pc.criteria_no, pc.criteria_text_raw,
                    pc.criteria_text_refined, ce.element_id, ce.element_name_raw,
                    ce.unit_code, cu.unit_name_raw
                FROM criteria_concept_links ccl
                JOIN performance_criteria pc ON pc.criteria_id = ccl.criteria_id
                JOIN competency_elements ce ON ce.element_id = pc.element_id
                JOIN competency_units cu ON cu.unit_code = ce.unit_code
                WHERE ccl.concept_id = ?
                ORDER BY ce.unit_code, ce.element_id, pc.criteria_id
                LIMIT ?
                """,
                (concept_id, max_rows),
            ).fetchall()
        else:
            criteria_rows = []
        if sqlite_object_exists(conn, "learning_module_concept_links") and sqlite_object_exists(
            conn, "ncs_learning_modules"
        ):
            module_rows = conn.execute(
                """
                SELECT
                    lmcl.link_id, lmcl.link_method, lmcl.confidence_score,
                    lm.learn_module_seq, lm.learn_module_name,
                    lm.ncs_lclas_cd, lm.ncs_lclas_name,
                    lm.ncs_mclas_cd, lm.ncs_mclas_name,
                    lm.ncs_sclas_cd, lm.ncs_sclas_name,
                    lm.ncs_subd_cd, lm.ncs_subd_name
                FROM learning_module_concept_links lmcl
                JOIN ncs_learning_modules lm ON lm.learn_module_seq = lmcl.learn_module_seq
                WHERE lmcl.concept_id = ?
                ORDER BY lmcl.confidence_score DESC, lm.learn_module_seq
                LIMIT ?
                """,
                (concept_id, max_rows),
            ).fetchall()
        else:
            module_rows = []
        if all(
            sqlite_object_exists(conn, table)
            for table in (
                "education_recommendation_evidence",
                "education_recommendation_items",
                "education_recommendation_runs",
            )
        ):
            recommendation_rows = conn.execute(
                """
                SELECT
                    e.evidence_id, e.run_id, e.item_id, e.evidence_type,
                    e.source_table, e.source_id, e.evidence_summary,
                    e.confidence_score, i.rank, i.learn_module_seq,
                    i.learn_module_name, r.query, r.created_at AS run_created_at
                FROM education_recommendation_evidence e
                JOIN education_recommendation_items i ON i.item_id = e.item_id
                JOIN education_recommendation_runs r ON r.run_id = e.run_id
                WHERE e.concept_id = ?
                ORDER BY e.run_id DESC, i.rank, e.evidence_id
                LIMIT ?
                """,
                (concept_id, max_rows),
            ).fetchall()
        else:
            recommendation_rows = []
    return tool_response(
        {
            "concept": concept,
            "relations": {
                "outgoing": rows_to_dicts(outgoing),
                "incoming": rows_to_dicts(incoming),
            },
            "source_ksa": rows_to_dicts(ksa_rows),
            "source_criteria": rows_to_dicts(criteria_rows),
            "learning_modules": rows_to_dicts(module_rows),
            "recommendation_evidence": rows_to_dicts(recommendation_rows),
        },
        audit={
            "data_sources": [
                "ontology_concepts",
                "ontology_concept_relations",
                "ksa_items",
                "performance_criteria",
                "ncs_learning_modules",
                "education_recommendation_evidence",
            ],
            "generated_at": now_utc(),
        },
    )


@mcp.tool()
@builder_only_operation
def review_learning_module_ncs_link(
    link_id: int,
    review_status: str,
    reviewer_id: str = "mcp",
    notes: str = "",
    confidence_score: float | None = None,
    source_decision_packet: str | None = None,
    source_artifact_hash: str | None = None,
    rationale: str | None = None,
    evidence_refs: list[str] | None = None,
    run_artifact: str | None = None,
) -> dict[str, Any]:
    """Human-review one learning-module to NCS unit link for trusted recommendations."""
    with open_db() as conn:
        result = ncs_ref_review_module_link(
            conn,
            link_id=link_id,
            review_status=review_status,
            reviewer_id=reviewer_id,
            notes=notes,
            confidence_score=confidence_score,
            source_decision_packet=source_decision_packet,
            source_artifact_hash=source_artifact_hash,
            rationale=rationale,
            evidence_refs=evidence_refs,
            run_artifact=run_artifact,
        )
    return tool_response(result)


@mcp.tool()
@builder_only_operation
def review_training_goal_concept_link(
    link_id: int,
    review_status: str,
    reviewer_id: str = "mcp",
    notes: str = "",
    confidence_score: float | None = None,
    source_decision_packet: str | None = None,
    source_artifact_hash: str | None = None,
    rationale: str | None = None,
    evidence_refs: list[str] | None = None,
    run_artifact: str | None = None,
) -> dict[str, Any]:
    """Human-review one training-goal to KSA concept link used by ranking."""
    status = normalize_review_link_status(review_status)
    if status is None:
        return error_response(
            "unsupported_review_status",
            review_status=review_status,
            allowed=sorted(REVIEWABLE_LINK_STATUSES),
        )
    try:
        confidence = normalize_optional_confidence(confidence_score)
    except ValueError as exc:
        return error_response("invalid_tool_parameters", message=str(exc))
    provenance_blockers = trusted_review_provenance_blockers(
        review_status=status,
        reviewer_id=reviewer_id,
        source_decision_packet=source_decision_packet,
        source_artifact_hash=source_artifact_hash,
        rationale=rationale,
    )
    if provenance_blockers:
        return error_response(
            "trusted_review_provenance_required",
            review_status=status,
            blockers=provenance_blockers,
        )
    with open_db() as conn:
        row = conn.execute(
            """
            SELECT l.*, c.compe_unit_name AS course_name, oc.concept_name, oc.concept_type
            FROM training_goal_concept_links l
            JOIN ncs_training_courses c ON c.training_course_id = l.training_course_id
            JOIN ontology_concepts oc ON oc.concept_id = l.concept_id
            WHERE l.link_id = ?
            """,
            (link_id,),
        ).fetchone()
        if row is None:
            return error_response("training_goal_concept_link_not_found", link_id=link_id)
        timestamp = now_utc()
        if confidence is None:
            conn.execute(
                """
                UPDATE training_goal_concept_links
                SET review_status = ?,
                    updated_at = ?
                WHERE link_id = ?
                """,
                (status, timestamp, link_id),
            )
        else:
            conn.execute(
                """
                UPDATE training_goal_concept_links
                SET review_status = ?,
                    confidence_score = ?,
                    updated_at = ?
                WHERE link_id = ?
                """,
                (status, confidence, timestamp, link_id),
            )
        insert_review_audit(
            conn,
            entity_type="training_goal_concept_link",
            entity_id=str(link_id),
            action="review_training_goal_concept_link",
            previous_status=row["review_status"],
            new_status=status,
            reviewer_id=reviewer_id,
            notes=notes,
            source_decision_packet=source_decision_packet,
            source_artifact_hash=source_artifact_hash,
            rationale=rationale or notes,
            evidence_refs=evidence_refs,
            created_by_tool="mcp.review_training_goal_concept_link",
            run_artifact=run_artifact,
        )
        updated = conn.execute(
            """
            SELECT l.*, c.compe_unit_name AS course_name, oc.concept_name, oc.concept_type
            FROM training_goal_concept_links l
            JOIN ncs_training_courses c ON c.training_course_id = l.training_course_id
            JOIN ontology_concepts oc ON oc.concept_id = l.concept_id
            WHERE l.link_id = ?
            """,
            (link_id,),
        ).fetchone()
        conn.commit()
    return tool_response(
        {
            "link_id": link_id,
            "previous_status": row["review_status"],
            "new_status": status,
            "link_usable_for_recommendation": status != "rejected",
            "trusted_for_recommendation": status in {"human_reviewed", "reviewed", "accepted"},
            "link": row_to_dict(updated),
        },
        audit={
            "data_sources": ["training_goal_concept_links", "review_audit_log"],
            "generated_at": now_utc(),
            "reviewer_id": reviewer_id,
        },
    )


@mcp.tool()
@builder_only_operation
def review_task_ksa_concept_relation(
    relation_id: int,
    review_status: str,
    reviewer_id: str = "mcp",
    notes: str = "",
    confidence_score: float | None = None,
    source_decision_packet: str | None = None,
    source_artifact_hash: str | None = None,
    rationale: str | None = None,
    evidence_refs: list[str] | None = None,
    run_artifact: str | None = None,
) -> dict[str, Any]:
    """Human-review one task-KSA concept relation used by transition reasoning."""
    status = normalize_review_link_status(review_status)
    if status is None:
        return error_response(
            "unsupported_review_status",
            review_status=review_status,
            allowed=sorted(REVIEWABLE_LINK_STATUSES),
        )
    try:
        confidence = normalize_optional_confidence(confidence_score)
    except ValueError as exc:
        return error_response("invalid_tool_parameters", message=str(exc))
    provenance_blockers = trusted_review_provenance_blockers(
        review_status=status,
        reviewer_id=reviewer_id,
        source_decision_packet=source_decision_packet,
        source_artifact_hash=source_artifact_hash,
        rationale=rationale,
    )
    if provenance_blockers:
        return error_response(
            "trusted_review_provenance_required",
            review_status=status,
            blockers=provenance_blockers,
        )
    with open_db() as conn:
        row = conn.execute(
            """
            SELECT r.*,
                   sc.concept_name AS source_concept_name,
                   tc.concept_name AS target_concept_name,
                   pc.criteria_text_raw,
                   ce.unit_code,
                   ce.element_name_raw
            FROM task_ksa_concept_relations r
            JOIN ontology_concepts sc ON sc.concept_id = r.source_concept_id
            JOIN ontology_concepts tc ON tc.concept_id = r.target_concept_id
            JOIN performance_criteria pc ON pc.criteria_id = r.criteria_id
            JOIN competency_elements ce ON ce.element_id = r.element_id
            WHERE r.relation_id = ?
            """,
            (relation_id,),
        ).fetchone()
        if row is None:
            return error_response("task_ksa_concept_relation_not_found", relation_id=relation_id)
        if confidence is None:
            conn.execute(
                """
                UPDATE task_ksa_concept_relations
                SET review_status = ?
                WHERE relation_id = ?
                """,
                (status, relation_id),
            )
        else:
            conn.execute(
                """
                UPDATE task_ksa_concept_relations
                SET review_status = ?,
                    confidence_score = ?
                WHERE relation_id = ?
                """,
                (status, confidence, relation_id),
            )
        insert_review_audit(
            conn,
            entity_type="task_ksa_concept_relation",
            entity_id=str(relation_id),
            action="review_task_ksa_concept_relation",
            previous_status=row["review_status"],
            new_status=status,
            reviewer_id=reviewer_id,
            notes=notes,
            source_decision_packet=source_decision_packet,
            source_artifact_hash=source_artifact_hash,
            rationale=rationale or notes,
            evidence_refs=evidence_refs,
            created_by_tool="mcp.review_task_ksa_concept_relation",
            run_artifact=run_artifact,
        )
        updated = conn.execute(
            """
            SELECT r.*,
                   sc.concept_name AS source_concept_name,
                   tc.concept_name AS target_concept_name,
                   pc.criteria_text_raw,
                   ce.unit_code,
                   ce.element_name_raw
            FROM task_ksa_concept_relations r
            JOIN ontology_concepts sc ON sc.concept_id = r.source_concept_id
            JOIN ontology_concepts tc ON tc.concept_id = r.target_concept_id
            JOIN performance_criteria pc ON pc.criteria_id = r.criteria_id
            JOIN competency_elements ce ON ce.element_id = r.element_id
            WHERE r.relation_id = ?
            """,
            (relation_id,),
        ).fetchone()
        conn.commit()
    return tool_response(
        {
            "relation_id": relation_id,
            "previous_status": row["review_status"],
            "new_status": status,
            "relation_usable_for_transition": status != "rejected",
            "trusted_for_transition": status in {"human_reviewed", "reviewed", "accepted"},
            "relation": row_to_dict(updated),
        },
        audit={
            "data_sources": ["task_ksa_concept_relations", "review_audit_log"],
            "generated_at": now_utc(),
            "reviewer_id": reviewer_id,
        },
    )


@mcp.tool()
@builder_only_operation
def review_ontology_concept(
    concept_id: int,
    concept_name: str | None = None,
    concept_type: str | None = None,
    definition: str | None = None,
    definition_status: str | None = None,
    relation_status: str | None = None,
    review_status: str = "human_reviewed",
    aliases: list[str] | None = None,
    reviewer_id: str = "mcp",
    notes: str = "",
    source_decision_packet: str | None = None,
    source_artifact_hash: str | None = None,
    rationale: str | None = None,
    evidence_refs: list[str] | None = None,
    run_artifact: str | None = None,
) -> dict[str, Any]:
    """Human-review an ontology concept without mutating raw KSA source text."""
    with open_db() as conn:
        row = conn.execute("SELECT * FROM ontology_concepts WHERE concept_id = ?", (concept_id,)).fetchone()
        if row is None:
            return error_response("concept_not_found", concept_id=concept_id)
        target_review_status = review_status or row["review_status"]
        provenance_blockers = trusted_review_provenance_blockers(
            review_status=target_review_status,
            reviewer_id=reviewer_id,
            source_decision_packet=source_decision_packet,
            source_artifact_hash=source_artifact_hash,
            rationale=rationale,
        )
        if provenance_blockers:
            return error_response(
                "trusted_review_provenance_required",
                review_status=target_review_status,
                blockers=provenance_blockers,
            )
        target_type = (concept_type or row["concept_type"]).strip()
        if target_type not in {"knowledge", "skill", "attitude"}:
            return error_response("unsupported_concept_type", concept_type=target_type)
        target_name = (concept_name if concept_name is not None else row["concept_name"]).strip()
        if not target_name:
            return error_response("concept_name_required", concept_id=concept_id)
        normalized_key = normalize_concept_key(target_name)
        duplicate = conn.execute(
            """
            SELECT concept_id
            FROM ontology_concepts
            WHERE concept_type = ?
              AND normalized_key = ?
              AND concept_id <> ?
            """,
            (target_type, normalized_key, concept_id),
        ).fetchone()
        if duplicate is not None:
            return error_response(
                "duplicate_concept",
                concept_id=concept_id,
                duplicate_concept_id=duplicate["concept_id"],
            )
        definition_value = definition.strip() if definition is not None else row["definition"]
        if definition_status is None and definition is not None:
            definition_status = "defined" if definition_value else "missing"
        timestamp = now_utc()
        conn.execute(
            """
            UPDATE ontology_concepts
            SET concept_name = ?,
                normalized_key = ?,
                concept_type = ?,
                definition = ?,
                definition_source = ?,
                definition_status = ?,
                relation_status = ?,
                review_status = ?,
                updated_at = ?
            WHERE concept_id = ?
            """,
            (
                target_name,
                normalized_key,
                target_type,
                definition_value or None,
                "manual" if definition is not None else row["definition_source"],
                definition_status or row["definition_status"],
                relation_status or row["relation_status"],
                target_review_status,
                timestamp,
                concept_id,
            ),
        )
        for alias in aliases or []:
            alias_text = " ".join(str(alias).strip().split())
            if not alias_text:
                continue
            conn.execute(
                """
                INSERT OR IGNORE INTO ontology_concept_aliases(
                    concept_id, alias_text, normalized_alias_key, alias_source, created_at
                ) VALUES (?, ?, ?, 'manual', ?)
                """,
                (concept_id, alias_text, normalize_concept_key(alias_text), timestamp),
            )
        insert_review_audit(
            conn,
            entity_type="ontology_concept",
            entity_id=str(concept_id),
            action="review_ontology_concept",
            previous_status=row["review_status"],
            new_status=target_review_status,
            reviewer_id=reviewer_id,
            notes=notes,
            source_decision_packet=source_decision_packet,
            source_artifact_hash=source_artifact_hash,
            rationale=rationale or notes,
            evidence_refs=evidence_refs,
            created_by_tool="mcp.review_ontology_concept",
            run_artifact=run_artifact,
        )
        updated = concept_with_aliases(conn, concept_id)
        conn.commit()
    return tool_response(
        {
            "concept_id": concept_id,
            "previous_status": row["review_status"],
            "new_status": target_review_status,
            "concept": updated,
        },
        audit={
            "data_sources": ["ontology_concepts", "ontology_concept_aliases", "review_audit_log"],
            "generated_at": now_utc(),
            "reviewer_id": reviewer_id,
        },
    )


# Backward-compatible direct-call aliases. These names are intentionally not
# decorated as MCP tools.
compare_raw_refined = READ_ONLY_LEGACY_HANDLERS.compare_raw_refined
get_api_join_status = READ_ONLY_LEGACY_HANDLERS.get_api_join_status
get_sqf_duties = READ_ONLY_LEGACY_HANDLERS.get_sqf_duties
search_sqf_jobs = READ_ONLY_LEGACY_HANDLERS.search_sqf_jobs
get_sqf_job_level = READ_ONLY_LEGACY_HANDLERS.get_sqf_job_level
build_sqf_ncs_mapping_candidates = _legacy_build_sqf_ncs_mapping_candidates
map_sqf_to_ncs = _legacy_map_sqf_to_ncs
analyze_gap = READ_ONLY_LEGACY_HANDLERS.analyze_gap
recommend_next_ncs_units = READ_ONLY_LEGACY_HANDLERS.recommend_next_ncs_units
explain_mapping = READ_ONLY_LEGACY_HANDLERS.explain_mapping
search_learning_modules = READ_ONLY_LEGACY_HANDLERS.search_learning_modules
get_learning_module = READ_ONLY_LEGACY_HANDLERS.get_learning_module
prepare_ontology_review_queue = _legacy_prepare_ontology_review_queue
collect_qualification_items = _legacy_collect_qualification_items
collect_job_base_competencies = _legacy_collect_job_base_competencies
get_learning_path_for_sqf_job = READ_ONLY_LEGACY_HANDLERS.get_learning_path_for_sqf_job
recommend_education_for_duty = _legacy_recommend_education_for_duty
explain_education_recommendation = READ_ONLY_LEGACY_HANDLERS.explain_education_recommendation
import_ncs_reference_html = _legacy_import_ncs_reference_html
import_ncs_reference_docx = _legacy_import_ncs_reference_docx
extract_ncs_reference_entities = _legacy_extract_ncs_reference_entities
link_reference_entities_to_ncs = _legacy_link_reference_entities_to_ncs
recommend_learning_modules_by_ncs = _legacy_recommend_learning_modules_by_ncs
review_exact_learning_module_name_links = _legacy_review_exact_learning_module_name_links
build_ncs_derived_learning_plans = _legacy_build_ncs_derived_learning_plans
build_report_training_courses = _legacy_build_report_training_courses
recommend_education_by_concepts = _legacy_recommend_education_by_concepts
review_sqf_ncs_match = _legacy_review_sqf_ncs_match
get_sqf_ontology_summary = READ_ONLY_LEGACY_HANDLERS.get_sqf_ontology_summary
search_sqf_document_chunks = READ_ONLY_LEGACY_HANDLERS.search_sqf_document_chunks
search_sqf_precision_matches = READ_ONLY_LEGACY_HANDLERS.search_sqf_precision_matches
get_sqf_ontology_job_level = READ_ONLY_LEGACY_HANDLERS.get_sqf_ontology_job_level


NCS_EXECUTABLE_TOOL_HANDLERS = {
    "ncs_search": ncs_search,
    "ncs_unit_detail": ncs_unit_detail,
    "ncs_training": ncs_training,
    "ncs_analysis": ncs_analysis,
    "recommend_training_for_task": recommend_training_for_task,
    "recommend_training_transition": recommend_training_transition,
    "plan_ncs_education_path": plan_ncs_education_path,
    "recommend_task_transitions": recommend_task_transitions,
    "get_concept_evidence": get_concept_evidence,
}


def current_mcp_tool_surface() -> dict[str, Any]:
    tool_manager = getattr(mcp, "_tool_manager", None)
    tools = getattr(tool_manager, "_tools", None)
    names = sorted(tools) if isinstance(tools, dict) else []
    name_set = set(names)
    settings = load_settings()
    operator_requested = bool(settings.operator_tools_enabled)
    read_only_mode = bool(getattr(settings, "read_only_mode", False))
    operator_enabled = operator_requested and not read_only_mode
    advanced_enabled = bool(getattr(settings, "advanced_tools_enabled", False))
    configured_tools = tool_registry.mcp_tools_for_mode(
        operator_tools_enabled=operator_enabled,
        advanced_tools_enabled=advanced_enabled,
    )
    return {
        "user_tools": sorted(tool_registry.USER_MCP_TOOLS & name_set),
        "operator_tools": sorted(tool_registry.OPERATOR_MCP_TOOLS & name_set),
        "operator_tools_enabled": operator_enabled,
        "operator_tools_requested": operator_requested,
        "operator_tools_blocked_by_read_only": operator_requested and read_only_mode,
        "hidden_operator_tools": sorted(tool_registry.OPERATOR_MCP_TOOLS - name_set),
        "advanced_tools_enabled": advanced_enabled,
        "hidden_advanced_tools": sorted(tool_registry.ADVANCED_MCP_TOOLS - name_set),
        "legacy_tools_present": sorted(tool_registry.LEGACY_MCP_TOOLS & name_set),
        "unexpected_tools": sorted(name_set - configured_tools),
        "all_tools": names,
    }


def remove_inactive_mcp_tools() -> None:
    tool_manager = getattr(mcp, "_tool_manager", None)
    tools = getattr(tool_manager, "_tools", None)
    if isinstance(tools, dict):
        for name in tool_registry.LEGACY_MCP_TOOLS:
            tools.pop(name, None)
        settings = load_settings()
        operator_enabled = bool(settings.operator_tools_enabled) and not bool(
            getattr(settings, "read_only_mode", False)
        )
        if not operator_enabled:
            for name in tool_registry.OPERATOR_MCP_TOOLS:
                tools.pop(name, None)
        if not bool(getattr(settings, "advanced_tools_enabled", False)):
            for name in tool_registry.ADVANCED_MCP_TOOLS:
                tools.pop(name, None)


remove_inactive_mcp_tools()


def is_loopback_bind_host(host: str | None) -> bool:
    value = str(host or "").strip().lower()
    if value in {"", "localhost"}:
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def configure_transport(
    *,
    transport: str,
    host: str | None = None,
    port: int | None = None,
    stateful_http: bool = False,
    json_response: bool | None = None,
    allow_remote_bind: bool = False,
) -> None:
    global CURRENT_TRANSPORT
    effective_host = host or str(mcp.settings.host or "")
    if (
        transport in {"sse", "streamable-http"}
        and not allow_remote_bind
        and not is_loopback_bind_host(effective_host)
    ):
        raise ValueError(
            "Refusing to bind unauthenticated NCS MCP HTTP transport to a "
            "non-loopback host without --allow-remote-bind."
        )
    CURRENT_TRANSPORT = transport
    if host:
        mcp.settings.host = host
    if port is not None:
        mcp.settings.port = port
    if transport == "streamable-http":
        mcp.settings.stateless_http = not stateful_http
        mcp.settings.json_response = True if json_response is None else bool(json_response)
    elif json_response is not None:
        mcp.settings.json_response = bool(json_response)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the NCS MCP server.")
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport. Defaults to stdio for local clients.",
    )
    parser.add_argument("--host", default=None, help="HTTP host for sse or streamable-http transports.")
    parser.add_argument("--port", type=int, default=None, help="HTTP port for sse or streamable-http transports.")
    parser.add_argument(
        "--allow-remote-bind",
        action="store_true",
        help=(
            "Allow an unauthenticated HTTP transport to bind beyond loopback. "
            "Use only behind an institution-controlled private gateway."
        ),
    )
    parser.add_argument(
        "--stateful-http",
        action="store_true",
        help="Use stateful streamable HTTP sessions. Default streamable-http mode is stateless.",
    )
    parser.add_argument(
        "--no-json-response",
        action="store_true",
        help="Disable JSON responses in streamable-http mode.",
    )
    args = parser.parse_args(argv)
    configure_transport(
        transport=args.transport,
        host=args.host,
        port=args.port,
        stateful_http=args.stateful_http,
        json_response=False if args.no_json_response else None,
        allow_remote_bind=args.allow_remote_bind,
    )
    mcp.run(args.transport)


if __name__ == "__main__":
    main()
