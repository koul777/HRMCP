"""Generate practitioner-style task phrases per NCS unit with a local Ollama model.

Purpose: long practitioner queries ("신규 직원을 뽑기 위해 공고를 내고 면접을 진행")
miss because their words never appear in the unit's official text, so lexical
search never retrieves the unit. This writes machine-generated phrasings of each
unit's own official name, definition and element names, to be tested later as a
low-weight extra search field (doc2query style).

Leakage guard: the prompt sees only the unit's official text. It never reads an
evaluation fixture, and every unit gets the same treatment.

Output is JSONL outside the DB (one line per unit, resumable). Nothing here is
source data, a definition, or a reviewed value: rows carry
``review_status='auto_generated'``. Read-only on the DB, local model only.

    python scripts/generate_unit_practitioner_phrases.py --db data/processed/ncs.db \
        --out data/derived/unit_practitioner_phrases.jsonl --model qwen3:4b
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib import request

PROMPT_VERSION = "unit_phrases_v1"
PROMPT = """아래는 NCS(국가직무능력표준) 능력단위 하나의 공식 내용이다.

분야: {path}
능력단위: {name}
정의: {definition}
능력단위요소: {elements}

이 능력단위가 하는 일을 회사 실무자가 메신저나 업무 요청에서 쓰는 말로 8개 적어라.
- 한 줄에 하나, 8~25자, 번호나 기호 없이.
- 공식 용어를 그대로 반복하지 말고 현장에서 쓰는 평범한 말로 바꿔라(예: 선발 -> 면접 보고 뽑기).
- 이 능력단위에 없는 일을 지어내지 마라.
- 설명이나 머리말 없이 8줄만 출력하라."""


def read_done(path: Path) -> set[str]:
    done: set[str] = set()
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                done.add(json.loads(line)["unit_code"])
            except (ValueError, KeyError):
                continue
    return done


def units(db: Path, limit: int | None, seed: int | None) -> list[dict]:
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT cu.unit_code, COALESCE(cu.api_unit_name, cu.unit_name_raw) AS name, cu.api_definition, "
        "c.major_name, c.middle_name, c.small_name, c.sub_name FROM competency_units cu "
        "JOIN classifications c USING(classification_id) ORDER BY cu.unit_code").fetchall()
    elements: dict[str, list[str]] = {}
    for row in conn.execute("SELECT unit_code, COALESCE(api_element_name, element_name_raw) FROM competency_elements "
                            "ORDER BY unit_code, element_no"):
        elements.setdefault(row[0], []).append(row[1])
    conn.close()
    result = [{"unit_code": r["unit_code"], "name": r["name"], "definition": r["api_definition"] or "",
               "path": " > ".join(x for x in (r["major_name"], r["middle_name"], r["small_name"], r["sub_name"]) if x),
               "elements": elements.get(r["unit_code"], [])} for r in rows]
    if seed is not None:
        random.Random(seed).shuffle(result)
    return result[:limit] if limit else result


def generate(unit: dict, model: str, host: str, timeout: int) -> tuple[list[str], dict]:
    prompt = PROMPT.format(path=unit["path"], name=unit["name"], definition=unit["definition"] or "(없음)",
                           elements=", ".join(unit["elements"]) or "(없음)")
    body = json.dumps({"model": model, "prompt": prompt, "stream": False, "think": False,
                       "options": {"temperature": 0.3, "seed": 20261220, "num_predict": 400}}).encode()
    started = time.monotonic()
    with request.urlopen(request.Request(f"{host}/api/generate", data=body,
                                         headers={"Content-Type": "application/json"}), timeout=timeout) as response:
        payload = json.loads(response.read())
    text = re.sub(r"<think>.*?</think>", "", payload.get("response", ""), flags=re.S)
    phrases = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•·]|\d+[.)])\s*", "", line).strip().strip('"')
        if 4 <= len(line) <= 40 and line not in phrases:
            phrases.append(line)
    return phrases[:8], {"seconds": round(time.monotonic() - started, 2),
                         "eval_count": payload.get("eval_count")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="qwen3:4b")
    parser.add_argument("--host", default="http://127.0.0.1:11434")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--seed", type=int, help="shuffle units (pilot sampling across majors)")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--reverse", action="store_true",
                        help="walk units from the end (a second worker on the same output file)")
    args = parser.parse_args(argv)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    done = read_done(args.out)
    todo = [unit for unit in units(args.db, args.limit, args.seed) if unit["unit_code"] not in done]
    if args.reverse:
        todo.reverse()
    print(f"todo {len(todo)} (already {len(done)})", flush=True)
    started = time.monotonic()
    with args.out.open("a", encoding="utf-8") as out:
        for index, unit in enumerate(todo, 1):
            if index % 25 == 1:
                # Another worker may share the output file: skip what it wrote.
                done |= read_done(args.out)
            if unit["unit_code"] in done:
                continue
            try:
                phrases, meta = generate(unit, args.model, args.host, args.timeout)
            except Exception as exc:  # keep going; the unit stays todo for the next run
                print(f"skip {unit['unit_code']}: {type(exc).__name__}", flush=True)
                continue
            done.add(unit["unit_code"])
            out.write(json.dumps({"unit_code": unit["unit_code"], "unit_name": unit["name"], "phrases": phrases,
                                  "model": args.model, "prompt_version": PROMPT_VERSION,
                                  "review_status": "auto_generated", "generated_at": datetime.now(UTC).isoformat(
                                      timespec="seconds"), **meta}, ensure_ascii=False) + "\n")
            out.flush()
            if index % 25 == 0 or index == len(todo):
                rate = (time.monotonic() - started) / index
                print(f"{index}/{len(todo)} {rate:.2f}s/unit eta {rate * (len(todo) - index) / 3600:.1f}h", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
