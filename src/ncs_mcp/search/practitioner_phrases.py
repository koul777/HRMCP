"""Optional, machine-generated retrieval hints for unit token-OR search."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Mapping
from typing import NamedTuple

from .normalization import normalize_search_text


TABLE = "ncs_unit_search_phrases"
# Untuned starting value for the first recall evaluation.
PHRASE_WEIGHT = 1.0
MAX_ADDED_CANDIDATES = 20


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


def score_phrases(
    conn: sqlite3.Connection,
    term_weights: Mapping[str, float],
    *,
    classification_join: str,
    scope_clause: str,
    scope_params: Mapping[str, str],
    escape_like: Callable[[str], str],
    boundary_match: Callable[[str, str], int],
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
    # Filter before counting or limiting so inactive and out-of-scope units
    # cannot consume admission slots or appear in the response statistics.
    rows = conn.execute(
        f"""
        SELECT p.unit_code, p.phrase_norm
        FROM main.{TABLE} p
        JOIN competency_units cu ON cu.unit_code = p.unit_code
        {classification_join}
        WHERE ({prefilter}) AND {scope_clause or '1 = 1'}
        """,
        {**scope_params, **patterns},
    )
    hits: dict[str, set[str]] = {}
    for code, text in rows:
        for normalized, term in terms.items():
            if boundary_match(text, normalized):
                hits.setdefault(code, set()).add(term)

    matches = {}
    for code, matched in hits.items():
        ordered = [term for term in terms.values() if term in matched]
        score = sum(PHRASE_WEIGHT * term_weights[term] for term in ordered)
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
