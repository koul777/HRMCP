from __future__ import annotations

from contextlib import closing
import sqlite3
import unittest
from unittest.mock import patch

from scripts import audit_ncs_source_probes as probes


class SourceProbeTests(unittest.TestCase):
    def test_element_pairs_keep_the_first_two_distinct_nontrivial_elements(self):
        rows = [
            ("01", "A", "원가", "원가 확인하기"),
            ("01", "A", "원가", "검토하기"),
            ("01", "A", "원가", "조건 검토하기"),
            ("01", "A", "원가", "조건 검토"),
            ("01", "A", "원가", "기준 설정하기"),
            ("01", "A", "원가", "후속 조치하기"),
            ("24", "Z", "시공", "현장 확인하기"),
        ]
        self.assertEqual(probes.search_cases(rows, 2), [
            {"query": "조건 검토 이후 기준 설정 업무를 진행하려고 합니다", "expected": ["A"], "majors": ["01"]},
        ])

    def test_limits_and_fingerprints_are_deterministic_across_majors(self):
        groups = [[(major, major + suffix, "기획", f"{suffix} {value}하기")
                   for value in ("과제 검토", "업무 설계")]
                  for major in ("01", "24") for suffix in ("A", "B", "C")]
        cases = probes.search_cases(sum(groups, []), 2)
        self.assertEqual(cases, probes.search_cases(sum(reversed(groups), []), 2))
        info = probes.sample_info(cases, [case["majors"][0] for case in cases])
        self.assertEqual(info["by_major"], {"01": 2, "24": 2})
        self.assertNotEqual(info["input_sha256"], probes.sample_info(cases[:-1], [])["input_sha256"])

    def test_same_major_targets_prefer_courses_and_nearby_distinct_source_jobs(self):
        rows = [
            ("01", "01", "02", "01", "설계", 3),
            ("01", "01", "02", "02", "설계", 1),
            ("01", "01", "02", "03", "구축", 1),
            ("01", "01", "03", "01", "영업", 2),
            ("24", "02", "04", "03", "기획", 4),
        ]
        for listing in (rows, reversed(rows)):
            self.assertEqual(probes.transition_cases(listing, 1), [
                {"major_code": "01", "current_query": "구축", "target_query": "설계"},
            ])

    def test_transition_coverage_deduplicates_per_case_and_requires_same_direct_slot(self):
        def recommend(conn, **params):
            self.assertIs(params["save"], False)
            self.assertEqual(params["limit"], 5)
            return {"recommendations": [
                {"match": {"gap_hit_ids": [1, 2], "goal_hit_ids": [1, 3]}},
                {"match": {"gap_hit_ids": [2], "goal_hit_ids": [2]}},
                {"match": {"gap_hit_ids": [1, 4], "goal_hit_ids": [4]}},
                {"match": {"gap_hit_ids": [5], "goal_hit_ids": [5]}},
            ]}

        slots = [
            {"training_course_id": n, "tier": "primary", "scope_alignment": "near" if n == 2 else "direct",
             "direct_unit_evidence": True, "goal_direct_concept_hits": int(n != 3)}
            for n in range(1, 5)
        ]
        cases = [{"major_code": "01", "current_query": "설계", "target_query": t} for t in ("구축", "시공")]
        with closing(sqlite3.connect(":memory:")) as conn, patch.object(probes.kpi, "scenario_slots", return_value=slots):
            conn.execute("CREATE TABLE ncs_training_courses (training_course_id INTEGER PRIMARY KEY)")
            conn.executemany("INSERT INTO ncs_training_courses VALUES (?)", [(1,), (2,), (3,)])
            conn.execute("PRAGMA query_only=ON")
            result = probes.transition_summary(conn, cases, recommend, {1: {1, 2}, 2: {2}, 4: {5}})
        self.assertEqual(result["g03_top5_violations"], {"invalid_source_id": 2})
        self.assertEqual(result["top3"], {
            "slots": 6, "literal_goal_slots": 4, "distinct_courses": 3, "max_course_frequency": 2,
            "sum_distinct_gap_ids_per_case": 6, "sum_distinct_goal_ids_per_case": 8,
            "sum_direct_literal_gap_ids_per_case": 2,
        })

    def test_search_reports_empty_results_and_keeps_aggregate_only(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.executescript("""
                CREATE TABLE competency_units (unit_code, unit_name_raw);
                CREATE TABLE classifications (unit_code, major_code);
                CREATE TABLE competency_elements (element_id, unit_code, element_name_raw);
                INSERT INTO competency_units VALUES ('A', '원가');
                INSERT INTO classifications VALUES ('A', '12');
                INSERT INTO competency_elements VALUES (1,'A','금액 검토하기'), (2,'A','계약서 확인하기');
                PRAGMA query_only=ON;
            """)
            report = probes.probe_search(
                conn, "JOIN classifications c USING(unit_code)",
                lambda *args, **kwargs: {"results": [], "error": {"code": "no_data"}}, 5,
            )
        self.assertEqual(report["errors"], 1)
        self.assertEqual(report["hits"], {"1": 0, "3": 0, "10": 0})
        self.assertNotIn("계약서", str(report))
        self.assertNotIn("query", report)


if __name__ == "__main__":
    unittest.main()
