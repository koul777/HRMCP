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
from ncs_mcp.search.practitioner_phrases import TABLE  # noqa: E402


CANONICAL_DB = ROOT / "data" / "processed" / "ncs.db"
# The local model sometimes slips Chinese characters or kana into a Korean
# phrase ("외부감사人来"); such phrases are generation errors, not hints.
FOREIGN_SCRIPT = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
# The primary-key index also supports lookups by unit_code alone.
CREATE_TABLE = f"""
    CREATE TABLE IF NOT EXISTS {TABLE} (
        unit_code TEXT NOT NULL,
        phrase TEXT NOT NULL,
        phrase_norm TEXT NOT NULL,
        model TEXT,
        prompt_version TEXT,
        review_status TEXT NOT NULL DEFAULT 'auto_generated',
        generated_at TEXT,
        PRIMARY KEY (unit_code, phrase)
    )
"""
INSERT_PHRASE = f"""
    INSERT OR IGNORE INTO {TABLE}
        (unit_code, phrase, phrase_norm, model, prompt_version, review_status, generated_at)
    VALUES (?, ?, ?, ?, ?, 'auto_generated', ?)
"""


def load_phrases(db: Path, phrases: Path, *, replace: bool = False) -> dict[str, int]:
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
        conn.execute(CREATE_TABLE)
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
            inserted = conn.executemany(
                INSERT_PHRASE,
                (
                    (
                        code, phrase, normalize_search_text(phrase), record.get("model"),
                        record.get("prompt_version"), record.get("generated_at"),
                    )
                    for phrase in unique if 0 < len(phrase) <= 80
                ),
            ).rowcount
            if inserted:
                summary["units_loaded"] += 1
                summary["phrases_loaded"] += inserted
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--phrases", type=Path, required=True)
    parser.add_argument("--replace", action="store_true", help="Clear existing hints first")
    args = parser.parse_args(argv)
    try:
        summary = load_phrases(args.db, args.phrases, replace=args.replace)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
