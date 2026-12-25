"""Rank units for a question written as a sentence.

"어르신들 식사랑 화장실 가는 걸 옆에서 도와드리는 분을 채용하는데" names no unit, and the few words the
lexical tiers keep of it (식사, 어떤, 능력) say little. Here every piece of the sentence counts: its
two-letter pieces are compared with the official name, classification, elements and definition of every
unit (BM25), and the best ones are read again with their performance criteria.

Only official text and general Korean request wording are used: no synonyms, no per-job rules.
"""
from __future__ import annotations

import bisect
import math
import re
import threading
from collections import Counter
from collections.abc import Collection, Iterable
from typing import Any

NAME_WEIGHT, CLASSIFICATION_WEIGHT, ELEMENT_WEIGHT, DEFINITION_WEIGHT, PHRASE_WEIGHT = 3, 2, 2, 1, 1
CRITERIA_WEIGHT = 0.3
RANKED_UNITS = 60
LOWEST_SHARE = 0.2  # of the best unit's score: in a small classification every unit shares some piece
_K1, _B = 1.2, 0.75
_FUSION_K = 3
_CACHED_PIECES = 4096
_MAX_PIECES = 120

_WORD = re.compile(r"[가-힣]+|[a-z0-9]+")
# What asks for a unit, whatever the job is: "... 사람을 뽑는데 직무기술서에 뭘 써야 하나요".
_REQUEST_WORDING = re.compile(
    r"어떤|무슨|뭘로|뭘|무엇을?|어디에?|능력단위[를을]?|직무기술서[에를]?|역량[을이은]?|능력[을이은]?|항목[을이]?"
    r"|업무[를는]?|담당자[를는가]?|직원[을이]?|사람[을이]?|찾[가-힣]*|알려|주세요|있나요|있을까요|하나요|되나요|봐야|보면"
    r"|참고[가-힣]*|필요한|필요해요|합니다|하려고요?|하는데|일을|일은|맡[가-힣]*|채용하려고|뽑으려고|뽑습니다"
)


def words(text: str) -> list[str]:
    return _WORD.findall(text)


def pieces(text: str) -> list[str]:
    """Two-letter pieces of each word, in order; a leading space marks the start of a word."""
    found: dict[str, None] = {}
    for word in words(text):
        if len(word) == 1:
            found[f" {word} "] = None
            continue
        found[f" {word[:2]}"] = None
        for index in range(len(word) - 1):
            found[word[index:index + 2]] = None
    return list(found)[:_MAX_PIECES]


def question_pieces(question: str) -> list[str]:
    return pieces(_REQUEST_WORDING.sub(" ", question)) or pieces(question)


def _size(text_words: list[str]) -> int:
    return sum(max(len(word), 2) for word in text_words)


class SentenceIndex:
    """Official text of every unit in one string, searched piece by piece."""

    def __init__(self, units: Iterable[tuple[str, list[tuple[int, str]]]]) -> None:
        self.codes: list[str] = []
        self._starts: list[int] = []
        self._owners: list[tuple[int, int]] = []
        self._sizes: list[int] = []
        texts: list[str] = []
        position = 0
        for number, (code, fields) in enumerate(units):
            self.codes.append(code)
            size = 0
            for weight, field in fields:
                field_words = words(field)
                if not field_words:
                    continue
                text = f" {' '.join(field_words)} \n"
                self._starts.append(position)
                self._owners.append((number, weight))
                texts.append(text)
                position += len(text)
                size += weight * _size(field_words)
            self._sizes.append(size)
        self._text = "".join(texts)
        average = sum(self._sizes) / len(self._sizes) if self._sizes else 1.0
        self._norms = [_K1 * (1 - _B + _B * size / (average or 1.0)) for size in self._sizes]
        self._postings: dict[str, tuple[float, dict[int, float]]] = {}
        self._lock = threading.Lock()

    def _posting(self, piece: str) -> tuple[float, dict[int, float]]:
        """The weight of a piece and its saturated share in each unit that has it."""
        cached = self._postings.get(piece)
        if cached is not None:
            return cached
        counts: dict[int, int] = {}
        find, starts, owners = self._text.find, self._starts, self._owners
        position = find(piece)
        while position >= 0:
            unit, weight = owners[bisect.bisect_right(starts, position) - 1]
            counts[unit] = counts.get(unit, 0) + weight
            position = find(piece, position + 1)
        idf = math.log(1 + (len(self.codes) - len(counts) + 0.5) / (len(counts) + 0.5))
        norms = self._norms
        posting = idf, {unit: count * (_K1 + 1) / (count + norms[unit]) * idf for unit, count in counts.items()}
        with self._lock:
            if len(self._postings) >= _CACHED_PIECES:
                self._postings.clear()
            self._postings[piece] = posting
        return posting

    def scores(self, question: list[str], *, within: Collection[str] | None = None, limit: int = RANKED_UNITS) -> dict[str, float]:
        """The best units for the pieces of a question, best first.

        A unit needs one word that begins like a word of the question: 출입 계약 is not about 수출입계약.
        """
        totals: dict[int, float] = {}
        for piece in question:
            if piece[0] == " ":
                totals.update((unit, 0.0) for unit in self._posting(piece)[1])
        for piece in question:
            for unit, score in self._posting(piece)[1].items():
                if unit in totals:
                    totals[unit] += score
        codes = self.codes
        ranked = sorted(
            ((codes[unit], score) for unit, score in totals.items() if within is None or codes[unit] in within),
            key=lambda row: (-row[1], row[0]),
        )
        return {code: score for code, score in ranked[:limit] if score >= ranked[0][1] * LOWEST_SHARE}

    def with_criteria(self, question: list[str], scores: dict[str, float], criteria: dict[str, str]) -> list[str]:
        """Read the performance criteria of the best units too: they hold the words of the work itself."""
        texts = {code: words(criteria.get(code, "")) for code in scores}
        sizes = {code: _size(text) for code, text in texts.items()}
        average = sum(sizes.values()) / max(len(sizes), 1) or 1.0
        weights = {piece: self._posting(piece)[0] for piece in question}
        totals = {}
        for code, score in scores.items():
            text = f" {' '.join(texts[code])} "
            norm = _K1 * (1 - _B + _B * sizes[code] / average)
            extra = 0.0
            for piece, weight in weights.items():
                count = text.count(piece)
                if count:
                    extra += weight * count * (_K1 + 1) / (count + norm)
            totals[code] = score + CRITERIA_WEIGHT * extra
        return sorted(totals, key=lambda code: (-totals[code], code))


def fused(*orders: list[str]) -> list[str]:
    """One order from several: a unit high in both comes first (reciprocal rank fusion)."""
    totals: dict[str, float] = {}
    for order in orders:
        for place, code in enumerate(order, 1):
            totals[code] = totals.get(code, 0.0) + 1 / (_FUSION_K + place)
    return sorted(totals, key=lambda code: -totals[code])


def build_index(conn: Any, normalize: Any, *, classification_join: str, phrase_table: str = "") -> SentenceIndex:
    """``phrase_table`` names the optional table of machine-written everyday phrases: hints, never evidence."""
    def by_unit(sql: str) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for code, text in conn.execute(sql):
            found.setdefault(code, []).append(str(text or ""))
        return found

    elements = by_unit("SELECT unit_code, element_name_raw FROM competency_elements ORDER BY element_id")
    phrases = by_unit(f"SELECT unit_code, phrase_norm FROM {phrase_table}") if phrase_table else {}
    rows = conn.execute(
        f"""
        SELECT cu.unit_code, cu.unit_name_raw, c.small_name, c.sub_name, cu.api_definition
        FROM competency_units AS cu {classification_join}
        ORDER BY cu.unit_code
        """
    ).fetchall()
    return SentenceIndex(
        (
            str(code),
            [
                (NAME_WEIGHT, normalize(name)),
                (CLASSIFICATION_WEIGHT, normalize(f"{small or ''} {sub or ''}")),
                (ELEMENT_WEIGHT, normalize(" ".join(elements.get(code, ())))),
                (DEFINITION_WEIGHT, normalize(definition)),
                (PHRASE_WEIGHT, normalize(" ".join(phrases.get(code, ())))),
            ],
        )
        for code, name, small, sub, definition in rows
    )


def criteria_of(conn: Any, codes: Collection[str], normalize: Any) -> dict[str, str]:
    texts: dict[str, list[str]] = {}
    marks = ", ".join("?" for _ in codes)
    for code, text in conn.execute(
        f"""
        SELECT ce.unit_code, pc.criteria_text_raw
        FROM competency_elements AS ce JOIN performance_criteria AS pc ON pc.element_id = ce.element_id
        WHERE ce.unit_code IN ({marks})
        """,
        tuple(codes),
    ):
        texts.setdefault(str(code), []).append(str(text or ""))
    return {code: normalize(" ".join(parts)) for code, parts in texts.items()}
