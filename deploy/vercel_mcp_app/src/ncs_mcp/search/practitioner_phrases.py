"""Optional, machine-generated retrieval hints for unit token-OR search."""

from __future__ import annotations

import math
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple

from .normalization import normalize_search_text
from .prefix_index import prefix_fts_term


TABLE = "ncs_unit_search_phrases"
PREFIX_TABLE = "ncs_unit_phrase_prefix_fts_v1"
INDEX_STATE = "ncs_unit_phrase_index_state_v1"
PHRASE_WEIGHT = 1.0
MAX_ADDED_CANDIDATES = 20
# Discount only terms shared by more than this many distinct visible units.
FULL_WEIGHT_UNITS = 20


class PhraseMatch(NamedTuple):
    score: float
    terms: list[str]


# Not cached: one sqlite_master lookup per search is microseconds, and a cache
# keyed on the connection would keep a stale answer if the table appears later.
def has_phrase_table(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type = 'table' AND name = ?",
        (TABLE,),
    ).fetchone() is not None


def prefix_filter(conn: sqlite3.Connection, terms: Iterable[str]) -> tuple[str, dict[str, str]]:
    """Use only a complete index. An unindexable OR term requires the full scan."""
    keys = {prefix_fts_term(term) for term in terms}
    if not keys or None in keys:
        return "", {}
    available = conn.execute(
        "SELECT COUNT(*) FROM main.sqlite_master WHERE type='table' AND name IN (?, ?)",
        (INDEX_STATE, PREFIX_TABLE),
    ).fetchone()[0]
    if available != 2 or not conn.execute(
        f"SELECT 1 FROM main.{INDEX_STATE} WHERE ready = 1 "
        "AND EXISTS (SELECT 1 FROM pragma_module_list WHERE name = 'fts5')"
    ).fetchone():
        return "", {}
    # Tokens are hex-encoded by the same prefix helper used for KSA evidence.
    # The literal and boundary checks below still decide every actual hit.
    return (
        f"p.rowid IN (SELECT rowid FROM main.{PREFIX_TABLE} "
        f"WHERE {PREFIX_TABLE} MATCH :phrase_prefix) AND ",
        {"phrase_prefix": " OR ".join(sorted(keys))},
    )


def score_phrases(
    conn: sqlite3.Connection,
    term_weights: Mapping[str, float],
    *,
    classification_join: str,
    scope_clause: str,
    scope_params: Mapping[str, str],
    escape_like: Callable[[str], str],
    boundary_match: Callable[[str, str], int],
    visible_hint_count: int | None = None,
) -> dict[str, PhraseMatch]:
    """Count a term once per visible unit, retaining query order for display."""
    # The loader normalizes this field even on legacy databases. Use one
    # boundary check for both storage types and keep the original query terms.
    terms: dict[str, str] = {}
    for term in term_weights:
        normalized = normalize_search_text(term)
        if normalized:
            terms.setdefault(normalized, term)
    if not terms:
        return {}

    patterns = {
        f"phrase_like_{index}": f"%{escape_like(term)}%"
        for index, term in enumerate(terms)
    }
    prefilter = " OR ".join(
        f"p.phrase_norm LIKE :{key} ESCAPE '\\'" for key in patterns
    )
    indexed, index_params = prefix_filter(conn, terms)
    if indexed:
        # FTS already restricts the scan. Repeating up to 18 LIKE filters
        # here is redundant with the exact per-term checks below.
        prefilter = "1 = 1"
    # Filter before counting or limiting so inactive and out-of-scope units
    # cannot consume admission slots or appear in the response statistics.
    rows = conn.execute(
        f"""
        SELECT p.unit_code, p.phrase_norm
        FROM main.{TABLE} p
        JOIN competency_units cu ON cu.unit_code = p.unit_code
        {classification_join}
        WHERE {indexed}({prefilter}) AND {scope_clause or '1 = 1'}
        """,
        {**scope_params, **patterns, **index_params},
    )
    hits: dict[str, set[str]] = {}
    for code, text in rows:
        for normalized, term in terms.items():
            if normalized in text and boundary_match(text, normalized):
                hits.setdefault(code, set()).add(term)

    # Repetition within a unit never increases document frequency. Count
    # only units eligible for this search, including the hard scope filter.
    frequency = Counter(term for matched in hits.values() for term in matched)
    common = {term: n for term, n in frequency.items() if n > FULL_WEIGHT_UNITS}
    weights = {term: PHRASE_WEIGHT * term_weights[term] for term in frequency}
    if common:
        total = None if scope_clause else visible_hint_count
        if total is None:
            total = conn.execute(
                f"""
                SELECT COUNT(*) FROM competency_units cu
                {classification_join}
                WHERE ({scope_clause or '1 = 1'})
                  AND EXISTS (SELECT 1 FROM main.{TABLE} p WHERE p.unit_code = cu.unit_code)
                """,
                scope_params,
            ).fetchone()[0]
        # At the threshold the multiplier is one. At corpus saturation a
        # term carries no information, but it remains in the matched terms.
        if total > FULL_WEIGHT_UNITS:
            denominator = math.log(total / FULL_WEIGHT_UNITS)
            for term, count in common.items():
                weights[term] *= math.log(total / min(count, total)) / denominator

    matches = {}
    for code, matched in hits.items():
        ordered = [term for term in terms.values() if term in matched]
        score = sum(weights[term] for term in ordered)
        matches[code] = PhraseMatch(score, ordered)
    return matches


def additional_unit_codes(
    matches: Mapping[str, PhraseMatch], existing_codes: Iterable[str],
) -> list[str]:
    existing = set(existing_codes)
    eligible = [
        code for code, match in matches.items()
        if code not in existing and len(match.terms) >= 2
    ]
    return sorted(eligible, key=lambda code: (-matches[code].score, code))[:MAX_ADDED_CANDIDATES]
