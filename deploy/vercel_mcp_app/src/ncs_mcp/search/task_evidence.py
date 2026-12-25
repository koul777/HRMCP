"""Unit candidates from official element, criterion, and KSA wording.

Unit names and definitions hold only part of the words practitioners use:
인사발령, 퇴직금, or 근로계약서 occur in criteria and KSA but in no unit name or
definition. Only query words missing from both are looked up here, so a search
whose words all occur there never scans the criteria and KSA tables.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from .normalization import normalize_search_text
from .prefix_index import PREFIX_FTS_TABLES, prefix_fts_term

EVIDENCE_WEIGHT = 4.0
ROW_SATURATION = 1.2
MAX_WORDS = 4
MAX_RANKED_CANDIDATES = 20
# alias, table, text column, Builder-made prefix index of the same rows
SOURCES = (
    ("ce", "competency_elements", "element_name_raw", None),
    ("pc", "performance_criteria", "criteria_text_raw", ("criteria_id", PREFIX_FTS_TABLES["criteria"])),
    ("ki", "ksa_items", "ksa_text_raw", ("ksa_id", PREFIX_FTS_TABLES["ksa"])),
)


class TaskEvidence(NamedTuple):
    score: float
    words: list[str]
    whole: bool  # one element, criterion or KSA has every specific word of the query


def find_units(
    conn: Any,
    words: Mapping[str, list[str]],
    context: Mapping[str, float],
    *,
    unit_total: int,
    column_for: Callable[[str], str],
    boundary_match: Callable[[Any, Any], int],
    prefix_indexed: bool,
    classification_join: str,
    scope_clause: str,
    scope_params: Mapping[str, str],
) -> tuple[dict[str, TaskEvidence], set[str]]:
    """Units whose own task wording has a word at a lexical boundary, and the words found.

    ``words`` maps each query word to its spellings, longest first; the longest
    spelling the corpus uses is the one that counts (퇴직금을 -> 퇴직금).
    ``context`` holds the weights of the remaining query words: wording that
    covers more of the whole query is stronger evidence.
    """
    variants = dict(list(words.items())[:MAX_WORDS])
    needles = [normalize_search_text(min(spellings, key=len)) for spellings in variants.values()]
    needle_params = {f"task_word_{index}": needle for index, needle in enumerate(needles)}
    prefixes = [prefix_fts_term(needle) for needle in needles]
    rows: list[tuple[str, str]] = []
    for alias, table, column, index in SOURCES:
        source_text = column_for(f"{alias}.{column}")
        text = f"LOWER(COALESCE({source_text}, ''))"
        # Lowering every row costs more than the search itself and changes no Hangul.
        where = "(" + " OR ".join(
            f"INSTR({source_text if needle == needle.upper() else text}, :{name}) > 0"
            for name, needle in needle_params.items()
        ) + ")"
        params = {**scope_params, **needle_params}
        if prefix_indexed and index and all(prefixes):
            identifier, index_table = index
            where += (
                f" AND {alias}.{identifier} IN "
                f"(SELECT rowid FROM {index_table} WHERE {index_table} MATCH :task_prefix)"
            )
            params["task_prefix"] = " OR ".join(f'"{prefix}"' for prefix in prefixes)
        # A classification scope is read from its own units; without one the text
        # is scanned once and only the hits are joined to their units.
        if scope_clause:
            source = (
                f"competency_units cu {classification_join} "
                "CROSS JOIN competency_elements ce ON ce.unit_code = cu.unit_code"
            )
            if alias != "ce":
                source += f" CROSS JOIN {table} {alias} ON {alias}.element_id = ce.element_id"
            where = f"{scope_clause} AND {where}"
        else:
            source = f"{table} {alias}"
            if alias != "ce":
                source += f" CROSS JOIN competency_elements ce ON ce.element_id = {alias}.element_id"
        rows.extend(conn.execute(f"SELECT ce.unit_code, {text} AS evidence_text FROM {source} WHERE {where}", params))
    rows = [(str(code), text) for code, text in rows]
    used: dict[str, str] = {}
    unit_count: dict[str, int] = {}
    for word, spellings in variants.items():
        for spelling in spellings:
            units = {code for code, text in rows if boundary_match(text, spelling)}
            if units:
                used[word], unit_count[word] = spelling, len(units)
                break
    # A word found in few units says more about them; a word found nowhere still
    # counts against the coverage of the whole query.
    weight = {
        word: max(0.05, 1 - math.log(unit_count[word]) / math.log(max(unit_total, 2))) if word in used else 1.0
        for word in variants
    }
    whole = sum(weight.values()) + sum(context.values())
    best: dict[str, float] = {}
    count: dict[str, int] = {}
    matched: dict[str, set[str]] = {}
    for code, text in rows:
        found = [word for word, spelling in used.items() if boundary_match(text, spelling)]
        if not found:
            continue
        covered = sum(weight[word] for word in found) + sum(
            value for term, value in context.items() if boundary_match(text, term)
        )
        best[code] = max(best.get(code, 0.0), covered / whole)
        count[code] = count.get(code, 0) + 1
        matched.setdefault(code, set()).update(found)
    return {
        code: TaskEvidence(
            EVIDENCE_WEIGHT * best[code] * count[code] * (ROW_SATURATION + 1) / (count[code] + ROW_SATURATION),
            [used[word] for word in used if word in matched[code]],
            best[code] > 0.999,
        )
        for code in best
    }, set(used)


def additional_unit_codes(evidence: Mapping[str, TaskEvidence], existing: set[str]) -> list[str]:
    """Units the lexical search did not return, strongest task wording first."""
    codes = [code for code in evidence if code not in existing]
    return sorted(codes, key=lambda code: (-evidence[code].score, code))
