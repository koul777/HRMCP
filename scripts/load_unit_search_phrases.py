"""Load generated unit phrase hints into a disposable copy of an NCS database."""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from ncs_mcp.search.normalization import normalize_search_text  # noqa: E402
from ncs_mcp.search.practitioner_phrases import INDEX_STATE, PREFIX_TABLE, TABLE  # noqa: E402
from ncs_mcp.search.prefix_index import prefix_fts_document  # noqa: E402


CANONICAL_DB = ROOT / "data" / "processed" / "ncs.db"
# The local model sometimes slips Chinese characters or kana into a Korean
# phrase ("외부감사人来"); such phrases are generation errors, not hints.
FOREIGN_SCRIPT = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# The unique index also supports lookups by unit_code alone.
CREATE_TABLE = f"""
    CREATE TABLE IF NOT EXISTS {TABLE} (
        phrase_id INTEGER PRIMARY KEY,
        unit_code TEXT NOT NULL,
        phrase TEXT NOT NULL,
        phrase_norm TEXT NOT NULL,
        model TEXT,
        prompt_version TEXT,
        review_status TEXT NOT NULL DEFAULT 'auto_generated',
        generated_at TEXT,
        UNIQUE (unit_code, phrase)
    )
"""
# For a serving copy, retain one normalized document per unit. Newlines
# separate phrases and can never appear inside a normalized query term.
CREATE_COMPACT_TABLE = f"""
    CREATE TABLE IF NOT EXISTS {TABLE} (
        phrase_id INTEGER PRIMARY KEY,
        unit_code TEXT NOT NULL UNIQUE,
        phrase_norm TEXT NOT NULL,
        model TEXT,
        prompt_version TEXT,
        review_status TEXT NOT NULL DEFAULT 'auto_generated',
        generated_at TEXT
    )
"""
INSERT_PHRASE = f"""
    INSERT OR IGNORE INTO {TABLE}
        (unit_code, phrase, phrase_norm, model, prompt_version, review_status, generated_at)
    VALUES (?, ?, ?, ?, ?, 'auto_generated', ?)
"""


def _build_prefix_index(conn: sqlite3.Connection) -> None:
    """Publish a compact, contentless candidate index in the load transaction."""
    # An old database without a stable INTEGER PRIMARY KEY can be renumbered
    # by VACUUM. Keep it on the legacy reader until the next fresh build.
    columns = conn.execute(f"PRAGMA table_info({TABLE})").fetchall()
    if not any(row[1] == "phrase_id" and row[2] == "INTEGER" and row[5] == 1 for row in columns):
        return
    if not conn.execute("SELECT 1 FROM pragma_module_list WHERE name = 'fts5'").fetchone():
        return
    conn.execute(f"CREATE TABLE IF NOT EXISTS {INDEX_STATE} (ready INTEGER PRIMARY KEY)")
    conn.execute(f"DELETE FROM {INDEX_STATE}")
    conn.execute(
        f"CREATE VIRTUAL TABLE IF NOT EXISTS {PREFIX_TABLE} USING fts5("
        "prefixes, content='', detail='none', columnsize=0, tokenize='ascii')"
    )
    conn.execute(f"INSERT INTO {PREFIX_TABLE}({PREFIX_TABLE}) VALUES ('delete-all')")
    rows = conn.execute(f"SELECT phrase_id, phrase_norm FROM {TABLE} ORDER BY phrase_id")
    conn.executemany(
        f"INSERT INTO {PREFIX_TABLE}(rowid, prefixes) VALUES (?, ?)",
        ((key, prefix_fts_document(text)) for key, text in rows),
    )
    for action in ("optimize", "integrity-check"):
        conn.execute(f"INSERT INTO {PREFIX_TABLE}({PREFIX_TABLE}) VALUES (?)", (action,))
    # A later manual edit must never make a new hint invisible. Readers
    # fall back to the ordinary scan until the next successful rebuild.
    for operation in ("INSERT", "UPDATE", "DELETE"):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS {INDEX_STATE}_{operation} AFTER {operation} ON {TABLE} "
            f"BEGIN DELETE FROM {INDEX_STATE}; END"
        )
    conn.execute(f"INSERT INTO {INDEX_STATE} VALUES (1)")


def load_phrases(
    db: Path, phrases: Path, *, replace: bool = False, compact: bool = False,
) -> dict[str, int]:
    db = db.expanduser().resolve()
    if db == CANONICAL_DB.resolve() or (
        db.exists() and CANONICAL_DB.exists() and db.samefile(CANONICAL_DB)
    ):
        raise ValueError("Refusing to modify the canonical data/processed/ncs.db. Use a copy.")

    summary = {
        "units_loaded": 0,
        "phrases_loaded": 0,
        "skipped_unknown_units": 0,
        "duplicate_unit_lines": 0,
        "dropped_foreign_script_phrases": 0,
    }
    seen: set[str] = set()
    with (
        phrases.open(encoding="utf-8-sig") as source,
        closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True)) as conn,
        conn,
    ):
        # Include schema creation and replacement in the same transaction as
        # parsing, so a truncated generator line cannot erase the previous load.
        conn.execute("BEGIN")
        known = {row[0] for row in conn.execute("SELECT unit_code FROM competency_units")}
        conn.execute(CREATE_COMPACT_TABLE if compact else CREATE_TABLE)
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({TABLE})")}
        if compact != ("phrase" not in columns):
            raise ValueError("Hint storage format mismatch. Use a fresh copy or the original format.")
        if compact and not replace and conn.execute(f"SELECT 1 FROM {TABLE} LIMIT 1").fetchone():
            raise ValueError("Compact input must be a complete set. Use --compact --replace.")
        if replace:
            conn.execute(f"DELETE FROM {TABLE}")
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            record = json.loads(line)
            code = record.get("unit_code") if isinstance(record, dict) else None
            if not isinstance(code, str) or not code.strip():
                raise ValueError(f"Missing unit_code on line {line_number}")
            code = code.strip()
            if code in seen:
                summary["duplicate_unit_lines"] += 1
                continue
            seen.add(code)
            if code not in known:
                summary["skipped_unknown_units"] += 1
                continue

            values = record.get("phrases")
            if not isinstance(values, list):
                raise ValueError(f"Expected a phrases list on line {line_number}")
            unique = dict.fromkeys(value.strip() for value in values if isinstance(value, str))
            foreign = [phrase for phrase in unique if FOREIGN_SCRIPT.search(phrase)]
            summary["dropped_foreign_script_phrases"] += len(foreign)
            for phrase in foreign:
                del unique[phrase]
            cleaned = [
                (phrase, normalize_search_text(phrase))
                for phrase in unique if 0 < len(phrase) <= 80
            ]
            cleaned = [(phrase, norm) for phrase, norm in cleaned if norm]
            if not cleaned:
                continue
            metadata = (record.get("model"), record.get("prompt_version"), record.get("generated_at"))
            if compact:
                normalized = dict.fromkeys(norm for _, norm in cleaned)
                document = "\n".join(normalized)
                conn.execute(
                    f"INSERT INTO {TABLE} "
                    "(unit_code, phrase_norm, model, prompt_version, generated_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (code, document, *metadata),
                )
                inserted = len(normalized)
            else:
                inserted = conn.executemany(
                    INSERT_PHRASE,
                    ((code, phrase, norm, *metadata) for phrase, norm in cleaned),
                ).rowcount
            if inserted:
                summary["units_loaded"] += 1
                summary["phrases_loaded"] += inserted
        _build_prefix_index(conn)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--phrases", type=Path, required=True)
    parser.add_argument("--replace", action="store_true", help="Clear existing hints first")
    parser.add_argument(
        "--compact", action="store_true", help="Store normalized hints grouped by unit on a fresh copy",
    )
    args = parser.parse_args(argv)
    try:
        summary = load_phrases(args.db, args.phrases, replace=args.replace, compact=args.compact)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
