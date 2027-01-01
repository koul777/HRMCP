"""Optional unit-local lookup for existing task/KSA word-boundary checks."""
from __future__ import annotations

import sqlite3
import zlib
from collections.abc import Iterable

from .prefix_index import UNIT_PREFIX_MAP, UNIT_PREFIX_STATE


EVIDENCE_STATE = "ncs_unit_evidence_state_v1"
EVIDENCE_WORDS = "ncs_unit_evidence_words_v1"
# An unusually large or malformed entry falls back to the source rows.
MAX_DOCUMENT_BYTES = 1 << 20


def indexed_words(
    conn: sqlite3.Connection,
    codes: list[str],
    needles: Iterable[str],
    storage: bool | str,
) -> dict[str, list[str]] | None:
    """Serve only single words on a complete index for this projection.

    A space-free needle cannot cross a normalized space. Replacing the space
    with a newline preserves the left boundary without joining adjacent words.
    Multi-word phrases still require the original source rows in their order.
    """
    if not codes or any(not text or " " in text or "\0" in text or "\n" in text for text in needles):
        return None
    tables = (UNIT_PREFIX_MAP, UNIT_PREFIX_STATE, EVIDENCE_STATE, EVIDENCE_WORDS)
    count = conn.execute(
        "SELECT COUNT(*) FROM main.sqlite_master WHERE type = 'table' AND name IN (?, ?, ?, ?)",
        tables,
    ).fetchone()[0]
    if count != len(tables):
        return None
    state = conn.execute(
        f"SELECT dictionary FROM main.{EVIDENCE_STATE} JOIN main.{UNIT_PREFIX_STATE} USING (storage) "
        "WHERE storage = ?", (storage or "legacy",),
    ).fetchone()
    if not state or not isinstance(state[0], bytes) or len(state[0]) > 32768:
        return None
    rows = conn.execute(
        f"SELECT m.unit_code, e.words FROM main.{UNIT_PREFIX_MAP} m "
        f"JOIN main.{EVIDENCE_WORDS} e ON e.unit_id = m.unit_id "
        f"WHERE m.unit_code IN ({', '.join('?' for _ in codes)})",
        codes,
    )
    result: dict[str, list[str]] = {}
    try:
        for code, block in rows:
            if not isinstance(block, bytes):
                return None
            stream = zlib.decompressobj(zdict=state[0])
            words = stream.decompress(block, MAX_DOCUMENT_BYTES)
            if not stream.eof or stream.unused_data or stream.unconsumed_tail:
                return None
            result[str(code)] = [words.decode("utf-8")]
    except (zlib.error, UnicodeDecodeError):
        return None
    return result if len(result) == len(codes) else None
