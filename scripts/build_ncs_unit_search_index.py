"""Build an optional candidate index on a disposable NCS SQLite copy.

    python scripts/build_ncs_unit_search_index.py --db path/to/copy.db

No alias, classification, unit or KSA text is changed. The live query still
applies its original predicates, classification join, scoring and pagination.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ncs_mcp.classification_identity import unit_classification_join  # noqa: E402
from ncs_mcp.search import core, practitioner_phrases  # noqa: E402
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
        SELECT cu.unit_code, {columns}, aliases.terms FROM competency_units cu
        {unit_classification_join(conn)}
        LEFT JOIN aliases ON aliases.unit_code = cu.unit_code
        ORDER BY cu.unit_code
        """
    )
    for code, *values in rows:
        if not storage:
            values = [core._fold_legacy_search_text(value) for value in values]
        yield code, prefix_fts_document(core._fold_legacy_search_text(code), *values)


def _build(conn: sqlite3.Connection) -> dict:
    storage = core._normalized_search_storage(conn)
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {UNIT_PREFIX_STATE} (storage TEXT PRIMARY KEY, hint_count INTEGER)"
    )
    conn.execute(f"DELETE FROM {UNIT_PREFIX_STATE}")
    # Unit codes are the identity. The source rowid need not survive VACUUM.
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {UNIT_PREFIX_MAP} "
        "(unit_id INTEGER PRIMARY KEY, unit_code TEXT NOT NULL UNIQUE)"
    )
    conn.execute(f"DELETE FROM {UNIT_PREFIX_MAP}")
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {UNIT_PREFIX_FTS} USING fts5("
        "prefixes, content='', detail='none', columnsize=0, tokenize='ascii')"
    )
    conn.execute(f"INSERT INTO {UNIT_PREFIX_FTS}({UNIT_PREFIX_FTS}) VALUES ('delete-all')")
    count = 0
    for count, (code, prefixes) in enumerate(_unit_documents(conn, storage), 1):
        conn.execute(f"INSERT INTO {UNIT_PREFIX_MAP} VALUES (?, ?)", (count, code))
        conn.execute(f"INSERT INTO {UNIT_PREFIX_FTS}(rowid, prefixes) VALUES (?, ?)", (count, prefixes))
    if not count:
        raise ValueError("No visible units. Index was not published.")
    for action in ("optimize", "integrity-check"):
        conn.execute(f"INSERT INTO {UNIT_PREFIX_FTS}({UNIT_PREFIX_FTS}) VALUES (?)", (action,))

    # Serving copies are normally immutable. Fall back immediately on edits;
    # changes in the optional hints only affect their frequency denominator.
    sources = ["classifications", "competency_units", "ncs_query_aliases"]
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
    return {"storage": storage or "legacy", "visible_units": count, "visible_hint_units": hint_count}


def build_index(db: Path) -> dict:
    db = db.expanduser().resolve()
    if db == CANONICAL_DB.resolve() or (
        db.exists() and CANONICAL_DB.exists() and db.samefile(CANONICAL_DB)
    ):
        raise ValueError("Refusing to modify the canonical data/processed/ncs.db. Use a copy.")
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        return _build(conn)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(build_index(args.db)))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    sys.exit(main())
