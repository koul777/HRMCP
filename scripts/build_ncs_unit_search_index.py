"""Build an optional candidate index on a disposable NCS SQLite copy.

    python scripts/build_ncs_unit_search_index.py --db path/to/copy.db [--with-task-evidence]

No alias, classification, unit or KSA text is changed. The live query still
applies its original predicates, classification join, scoring and pagination.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import zlib
from collections import Counter
from contextlib import closing
from itertools import groupby
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ncs_mcp.classification_identity import unit_classification_join  # noqa: E402
from ncs_mcp.search import core, practitioner_phrases, unit_evidence  # noqa: E402
from ncs_mcp.search.prefix_index import (  # noqa: E402
    UNIT_PREFIX_FTS, UNIT_PREFIX_MAP, UNIT_PREFIX_STATE, prefix_fts_document,
)

CANONICAL_DB = ROOT / "data" / "processed" / "ncs.db"


def _unit_documents(conn: sqlite3.Connection, storage: str | bool):
    """Index the same effective fields as the unit tier, including official path."""
    fields = (
        "cu.unit_name_raw", "cu.api_definition", "c.major_name", "c.middle_name",
        "c.small_name", "c.sub_name",
    )
    columns = ", ".join(core._ncs_search_column(name, storage) for name in fields)
    alias = (
        "alias_search_norm" if storage
        else "COALESCE(alias_text, '') || ' ' || COALESCE(normalized_query, '')"
    )
    rows = conn.execute(
        f"""
        WITH aliases AS (
            SELECT unit_code, GROUP_CONCAT({alias}, ' ') AS terms
            FROM ncs_query_aliases WHERE unit_code IS NOT NULL GROUP BY unit_code
        )
        SELECT cu.unit_code, c.classification_id, {columns}, aliases.terms FROM competency_units cu
        {unit_classification_join(conn)}
        LEFT JOIN aliases ON aliases.unit_code = cu.unit_code
        ORDER BY cu.unit_code
        """
    )
    for code, classification_id, *values in rows:
        if not storage:
            values = [core._fold_legacy_search_text(value) for value in values]
        yield code, classification_id, prefix_fts_document(core._fold_legacy_search_text(code), *values)


def _unit_evidence_documents(conn: sqlite3.Connection, storage: bool | str):
    # Order once by the stable visible-unit ID. Raw and refined evidence
    # contribute independently; a NULL source never becomes a match.
    queries = []
    for table, alias, stem in (
        ("performance_criteria", "pc", "criteria_text"),
        ("ksa_items", "ki", "ksa_text"),
    ):
        fields = []
        for form in ("raw", "refined"):
            name = f"{alias}.{stem}_{form}"
            projected = core._ncs_search_column(name, storage)
            fields.append(f"CASE WHEN {name} IS NOT NULL THEN {projected} END")
        queries.append(
            f"SELECT m.unit_id, {', '.join(fields)} FROM {UNIT_PREFIX_MAP} m "
            "JOIN competency_elements ce ON m.unit_code = ce.unit_code "
            f"JOIN {table} {alias} ON ce.element_id = {alias}.element_id"
        )
    rows = conn.execute(" UNION ALL ".join(queries) + " ORDER BY 1")
    for uid, group in groupby(rows, key=lambda row: row[0]):
        words = set()
        for _, raw, refined in group:
            for field in (raw, refined):
                if not field:
                    continue
                value = str(field) if storage else core._fold_legacy_search_text(field)
                if "\0" in value or "\n" in value:
                    raise ValueError("Embedded separator in unit evidence. Use the ordinary index.")
                words.update(value.split(" "))
        yield uid, sorted(words)


def _build_task_evidence(conn: sqlite3.Connection, storage: bool | str, count: int) -> None:
    state, docs = unit_evidence.EVIDENCE_STATE, unit_evidence.EVIDENCE_WORDS
    conn.execute(f"CREATE TABLE IF NOT EXISTS {state} (storage TEXT PRIMARY KEY, dictionary BLOB NOT NULL)")
    conn.execute(f"DELETE FROM {state}")
    conn.execute(f"CREATE TABLE IF NOT EXISTS {docs} (unit_id INTEGER PRIMARY KEY, words BLOB NOT NULL)")
    conn.execute(f"DELETE FROM {docs}")
    # Share common source words across independently readable zlib blocks.
    # Store no query, score, review decision or additional semantic evidence.
    frequencies: Counter[str] = Counter()
    documents = {}
    for uid, words in _unit_evidence_documents(conn, storage):
        frequencies.update(words)
        documents[uid] = "\n".join(words).encode("utf-8")
    common = [word for word, _ in frequencies.most_common(32768)]
    dictionary = "\n".join(reversed(common)).encode("utf-8")[-32768:]
    for uid in range(1, count + 1):
        content = documents.get(uid, b"")
        if len(content) > unit_evidence.MAX_DOCUMENT_BYTES:
            raise ValueError("Oversized unit evidence. Use the ordinary index.")
        encoder = zlib.compressobj(zdict=dictionary)
        block = encoder.compress(content) + encoder.flush()
        conn.execute(f"INSERT INTO {docs} VALUES (?, ?)", (uid, block))
    for table in ("competency_elements", "performance_criteria", "ksa_items", UNIT_PREFIX_MAP, docs):
        for operation in ("INSERT", "UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {state}_{table}_{operation} "
                f"AFTER {operation} ON {table} BEGIN DELETE FROM {state}; END"
            )
    conn.execute(f"INSERT INTO {state} VALUES (?, ?)", (storage or "legacy", dictionary))


def _build(conn: sqlite3.Connection, *, with_task_evidence: bool = False) -> dict:
    storage = core._normalized_search_storage(conn)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {UNIT_PREFIX_STATE} (storage TEXT PRIMARY KEY, hint_count INTEGER)"
    )
    conn.execute(f"DELETE FROM {UNIT_PREFIX_STATE}")
    # Unit codes are the identity. The source rowid need not survive VACUUM.
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {UNIT_PREFIX_MAP} "
        "(unit_id INTEGER PRIMARY KEY, unit_code TEXT NOT NULL UNIQUE, classification_id INTEGER NOT NULL)"
    )
    conn.execute(f"DELETE FROM {UNIT_PREFIX_MAP}")
    if not conn.execute(
        "SELECT 1 FROM pragma_table_info(?) WHERE name = 'classification_id'", (UNIT_PREFIX_MAP,),
    ).fetchone():
        conn.execute(f"ALTER TABLE {UNIT_PREFIX_MAP} ADD COLUMN classification_id INTEGER")
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {UNIT_PREFIX_FTS} USING fts5("
        "prefixes, content='', detail='none', columnsize=0, tokenize='ascii')"
    )
    conn.execute(f"INSERT INTO {UNIT_PREFIX_FTS}({UNIT_PREFIX_FTS}) VALUES ('delete-all')")
    count = 0
    for count, (code, classification_id, prefixes) in enumerate(_unit_documents(conn, storage), 1):
        conn.execute(
            f"INSERT INTO {UNIT_PREFIX_MAP} (unit_id, unit_code, classification_id) VALUES (?, ?, ?)",
            (count, code, classification_id),
        )
        conn.execute(f"INSERT INTO {UNIT_PREFIX_FTS}(rowid, prefixes) VALUES (?, ?)", (count, prefixes))
    if not count:
        raise ValueError("No visible units. Index was not published.")
    for action in ("optimize", "integrity-check"):
        conn.execute(f"INSERT INTO {UNIT_PREFIX_FTS}({UNIT_PREFIX_FTS}) VALUES (?)", (action,))

    # Serving copies are normally immutable. Fall back immediately on edits;
    # changes in the optional hints only affect their frequency denominator.
    sources = ["classifications", "competency_units", "ncs_query_aliases", UNIT_PREFIX_MAP]
    hint_count = None
    if practitioner_phrases.has_phrase_table(conn):
        sources.append(practitioner_phrases.TABLE)
        hint_count = conn.execute(
            f"SELECT COUNT(*) FROM {UNIT_PREFIX_MAP} m WHERE EXISTS "
            f"(SELECT 1 FROM {practitioner_phrases.TABLE} p WHERE p.unit_code = m.unit_code)"
        ).fetchone()[0]
    for table in sources:
        invalidate = (
            f"UPDATE {UNIT_PREFIX_STATE} SET hint_count = NULL WHERE hint_count IS NOT NULL"
            if table == practitioner_phrases.TABLE else f"DELETE FROM {UNIT_PREFIX_STATE}"
        )
        for operation in ("INSERT", "UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {UNIT_PREFIX_STATE}_{table}_{operation} "
                f"AFTER {operation} ON {table} BEGIN {invalidate}; END"
            )
    conn.execute(f"INSERT INTO {UNIT_PREFIX_STATE} VALUES (?, ?)", (storage or "legacy", hint_count))
    summary = {"storage": storage or "legacy", "visible_units": count, "visible_hint_units": hint_count}
    if with_task_evidence:
        _build_task_evidence(conn, storage, count)
        summary["task_evidence_documents"] = count
    return summary


def build_index(db: Path, *, with_task_evidence: bool = False) -> dict:
    db = db.expanduser().resolve()
    if db == CANONICAL_DB.resolve() or (
        db.exists() and CANONICAL_DB.exists() and db.samefile(CANONICAL_DB)
    ):
        raise ValueError("Refusing to modify the canonical data/processed/ncs.db. Use a copy.")
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        return _build(conn, with_task_evidence=with_task_evidence)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--with-task-evidence", action="store_true", help="Index task and KSA terms per visible unit")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build_index(args.db, with_task_evidence=args.with_task_evidence)))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
