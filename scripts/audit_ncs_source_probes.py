"""Reproducible, read-only probes from visible NCS elements and linked courses.

Reports describe source self-retrieval and recommendation evidence. No labels,
approval decisions, gold scenarios, or independent relevance estimates are created.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sys

if __package__:
    from . import audit_ncs_exact_lookup as exact
    from . import measure_ncs_kpi_snapshot as kpi
else:
    import audit_ncs_exact_lookup as exact
    import measure_ncs_kpi_snapshot as kpi


ROOT = Path(__file__).resolve().parents[1]
SEED = "20270101"


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).digest()


def search_cases(rows, per_major):
    """Take the first two distinct nontrivial elements in source order."""
    groups = defaultdict(list)
    for major, code, name, element in rows:
        text = (element or "").strip()
        if text.endswith("하기"):
            text = text[:-2].rstrip()
        if len(text) < 3 or (name and name in text):
            continue
        elements = groups[major, code]
        if len(elements) < 2 and text not in elements:
            elements.append(text)
    by_major = defaultdict(list)
    for (major, code), elements in groups.items():
        if len(elements) != 2:
            continue
        query = f"{elements[0]} 이후 {elements[1]} 업무를 진행하려고 합니다"
        if len(query.split()) > 5:
            by_major[major].append({"query": query, "expected": [code], "majors": [major]})

    def key(case):
        return digest(f"{SEED}-unit-element-pairs-{case['expected'][0]}")

    return [case for _, cases in sorted(by_major.items()) for case in sorted(cases, key=key)[:per_major]]


def transition_cases(rows, per_major):
    """Prefer targets with at least three courses, then pick a nearby distinct job."""
    groups = defaultdict(list)
    for row in rows:
        groups[row[0]].append(tuple(row))

    def target_key(item):
        return item[5] < 3, digest(f"target-{SEED}-{item[:4]}"), item

    cases = []
    for major, items in sorted(groups.items()):
        for target in sorted(items, key=target_key)[:per_major]:
            pool = [item for item in items if item[4] != target[4]]
            if not pool:
                continue

            def current_key(item):
                return (item[1] != target[1], item[2] != target[2],
                        digest(f"current-{SEED}-{item[:4] + target[:4]}"), item)

            current = min(pool, key=current_key)
            cases.append({"current_query": current[4], "target_query": target[4], "major_code": major})
    return cases


def sample_info(cases, majors):
    canonical = json.dumps(cases, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {"cases": len(cases), "by_major": dict(sorted(Counter(majors).items())),
            "input_sha256": digest(canonical).hex()}


def probe_search(conn, join, search, per_major):
    rows = conn.execute(
        "SELECT c.major_code, cu.unit_code, cu.unit_name_raw, ce.element_name_raw "
        "FROM competency_units cu " + join +
        " JOIN competency_elements ce ON cu.unit_code=ce.unit_code ORDER BY cu.unit_code, ce.element_id"
    )
    cases = search_cases(rows, per_major)
    results = exact.evaluate(cases, search, limit=10)
    return {
        "sample": sample_info(cases, (case["majors"][0] for case in cases)),
        "errors": sum(bool(row["error_code"]) for row in results),
        "hits": {str(n): sum(row["rank"] is not None and row["rank"] <= n for row in results)
                 for n in (1, 3, 10)},
        **exact.aggregate(results),
    }


def transition_summary(conn, cases, recommend, literal_links):
    valid_ids = {row[0] for row in conn.execute("SELECT training_course_id FROM ncs_training_courses")}
    violations, frequency = Counter(), Counter()
    slots_returned = with_literal = gap_count = goal_count = direct_gap_count = empty = 0
    for case in cases:
        response = recommend(conn, **case, limit=kpi.K03_LIMIT, save=False)
        slots = kpi.scenario_slots(response, kpi.K03_LIMIT)
        violations.update(kpi.g03_violations(slots, valid_ids))
        empty += not slots
        gaps, goals, direct_gaps = set(), set(), set()
        for slot, item in zip(slots[:kpi.K03_SLOTS], response.get("recommendations") or []):
            course = slot["training_course_id"]
            frequency[course] += 1
            slots_returned += 1
            with_literal += slot["goal_direct_concept_hits"] > 0
            match = item.get("match") or {}
            gap_ids = set(match.get("gap_hit_ids") or [])
            goal_ids = set(match.get("goal_hit_ids") or [])
            gaps.update(gap_ids)
            goals.update(goal_ids)
            if slot["direct_unit_evidence"] and slot["scope_alignment"] == "direct":
                direct_gaps.update(gap_ids & goal_ids & literal_links.get(course, set()))
        gap_count += len(gaps)
        goal_count += len(goals)
        direct_gap_count += len(direct_gaps)

    return {
        "sample": sample_info(cases, (row["major_code"] for row in cases)),
        "without_recommendations": empty, "g03_top5_violations": dict(violations),
        "top3": {"slots": slots_returned, "literal_goal_slots": with_literal,
                 "distinct_courses": len(frequency), "max_course_frequency": max(frequency.values(), default=0),
                 "sum_distinct_gap_ids_per_case": gap_count, "sum_distinct_goal_ids_per_case": goal_count,
                 "sum_direct_literal_gap_ids_per_case": direct_gap_count},
    }


def probe_transitions(conn, join, per_major):
    from ncs_mcp import training_recommendation as tr

    rows = conn.execute(
        "SELECT c.major_code, c.middle_code, c.small_code, c.sub_code, c.sub_name, "
        "COUNT(DISTINCT tc.training_course_id) FROM competency_units cu " + join +
        " JOIN ncs_training_courses tc ON tc.ncs_cl_cd=cu.unit_code WHERE TRIM(c.sub_name) <> '' "
        "GROUP BY c.major_code, c.middle_code, c.small_code, c.sub_code, c.sub_name "
        "HAVING COUNT(DISTINCT tc.training_course_id) >= 1"
    )
    cases = transition_cases(rows, per_major)
    literal_links = defaultdict(set)
    for row in conn.execute(
        "SELECT training_course_id, concept_id, review_status, link_method "
        "FROM training_goal_concept_links WHERE link_method='training_goal_concept_text'"
    ):
        if tr._link_is_usable(row):
            literal_links[row["training_course_id"]].add(row["concept_id"])
    return transition_summary(conn, cases, tr.recommend_training_transition, literal_links)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--per-major", type=int, default=5)
    parser.add_argument("--only", choices=("both", "search", "transition"), default="both")
    parser.add_argument("--source-root", type=Path, default=ROOT / "src")
    args = parser.parse_args()
    if args.per_major < 1:
        parser.error("--per-major must be positive")
    db = args.db.resolve(strict=True)
    try:
        output = exact.validate_output_path(args.out, db)
    except ValueError as exc:
        parser.error(str(exc))
    source = args.source_root.resolve(strict=True)
    if not (source / "ncs_mcp/__init__.py").is_file():
        parser.error("--source-root must contain the ncs_mcp package")
    sys.path.insert(0, str(source))
    os.environ.update(NCS_DB_PATH=str(db), NCS_MCP_READ_ONLY="1", NCS_MCP_ENABLE_OPERATOR_TOOLS="0")
    import ncs_mcp
    from ncs_mcp.classification_identity import unit_classification_join
    from ncs_mcp.db import connect

    if not Path(ncs_mcp.__file__).resolve().is_relative_to(source):
        parser.error("the requested runtime was not loaded")
    before = db.stat()
    report = {
        "schema": "ncs_source_probes_v1", "seed": SEED, "per_major_limit": args.per_major,
        "evidence_kind": "synthetic_source_diagnostic", "db_writes": False, "human_approval_claim": False,
    }
    with closing(connect(db, read_only=True)) as conn:
        join = unit_classification_join(conn)
        if args.only in ("both", "search"):
            from ncs_mcp.server import search_ncs
            report["search"] = probe_search(conn, join, search_ncs, args.per_major)
        if args.only in ("both", "transition"):
            report["transition"] = probe_transitions(conn, join, args.per_major)

    after = db.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        parser.error("database changed during the audit")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({name: report[name]["sample"]["cases"] for name in ("search", "transition") if name in report}))


if __name__ == "__main__":
    main()
