"""Exercise the scorecard against disposable fixtures without starting a worker or Git."""
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scripts import ncs_accuracy_scorecard as scorecard


def worker_evidence():
    def evaluation(**overall):
        return {"evaluation": {"current": {"overall": overall}}}

    return {
        "evidence_complete": True,
        "exact": {"name": {"overall": {"hit_at_1": 0.99}}, "code": {"overall": {"hit_at_1": 1.0}}},
        "development": {
            "regression40": evaluation(hit_at_3=0.95),
            "dev90": evaluation(hit_at_1=0.7, hit_at_3=0.85),
            "dev_long": evaluation(hit_at_1=0.4, hit_at_3=0.56, mrr=0.514),
        },
        "output_contract": {"status": "checked", "ok": True},
        "reviewed_transition_sample": {
            "scenario_ids": [1], "diagnostic_evaluation": {"expected_course_recall_at_k": 0.75},
        },
    }


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.history = self.folder / "history.jsonl"
        self.db = self.folder / "fixture.db"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("""
                CREATE TABLE ncs_training_courses(training_course_id INTEGER PRIMARY KEY);
                CREATE TABLE ncs_training_course_unit_links(training_course_id INTEGER, review_status TEXT);
                CREATE TABLE training_goal_concept_links(
                    training_course_id INTEGER, link_method TEXT, review_status TEXT
                );
                CREATE TABLE competency_units(unit_code TEXT PRIMARY KEY);
                CREATE TABLE ncs_qualification_collection_status(unit_code TEXT, collection_status TEXT);
                CREATE TABLE ontology_concepts(definition_status TEXT, review_status TEXT);
                CREATE TABLE training_transition_gold_scenarios(review_status TEXT);
                INSERT INTO ncs_training_courses VALUES (1),(2),(3),(4);
                INSERT INTO ncs_training_course_unit_links VALUES
                    (1,'auto_linked'),(1,'candidate'),(2,NULL),(3,'\u3000rejected\t'),(4,'rejected'),
                    (5,'auto_linked'),(6,'auto_linked'),(7,'auto_linked');
                INSERT INTO training_goal_concept_links VALUES
                    (1,'training_goal_concept_text','auto_linked'),
                    (1,'training_goal_concept_text','candidate'),
                    (2,'training_goal_concept_text','rejected'),
                    (2,'training_goal_concept_token','review_required'),
                    (3,'training_goal_concept_text',' rejected '),
                    (4,'training_goal_concept_text',NULL),
                    (5,'training_goal_concept_text','auto_linked'),
                    (6,'training_goal_concept_text','auto_linked'),
                    (7,'training_goal_concept_text','auto_linked');
                INSERT INTO competency_units VALUES ('a'),('b'),('c');
                INSERT INTO ncs_qualification_collection_status VALUES
                    ('a','collected'),('a','collected'),('b','empty'),('c','error'),
                    ('orphan','collected'),('missing','empty');
                INSERT INTO ontology_concepts VALUES ('missing','candidate');
                INSERT INTO training_transition_gold_scenarios VALUES ('candidate_auto');
            """)

    def measure(self, worker, *, exit_code=0, extra=()):
        def simulate(command, **kwargs):
            if isinstance(worker, Exception):
                raise worker
            if worker is not None:
                nonce = command[command.index("--execution-nonce") + 1]
                evidence = {"execution_nonce": nonce, **worker}
                (self.folder / "candidate.json").write_text(json.dumps(evidence), encoding="utf-8")
            return subprocess.CompletedProcess(command, exit_code)

        argv = ["--db", str(self.db), "--label", "current", "--out-dir", str(self.folder),
                "--history", str(self.history), *extra]
        with (patch.object(scorecard.subprocess, "run", side_effect=simulate),
              patch.object(scorecard, "git_head", return_value=None), patch("builtins.print")):
            code = scorecard.main(argv)
        card = json.loads((self.folder / "scorecard.json").read_text(encoding="utf-8"))
        return code, card

    def test_unmeasured_contract_is_not_a_checked_failure(self):
        for contract in (None, {}, {"ok": None}, {"status": "not_evaluated", "ok": False}):
            with self.subTest(contract=contract):
                self.assertIsNone(scorecard.search_metrics({"output_contract": contract})["plan_contract_ok"])
        worker = worker_evidence()
        worker["output_contract"]["ok"] = False
        code, card = self.measure(worker)
        self.assertEqual(code, 0)
        self.assertIs(card["complete"], True)
        self.assertEqual(len(card["metrics"]), 16)
        self.assertEqual(card["metrics"]["plan_contract_ok"], 0.0)
        self.assertEqual(card["metrics"]["concept_defined_rate"], 0.0)
        self.assertEqual(len(scorecard.read_history(self.history)), 1)
        self.measure(worker, extra=("--no-history",))
        self.assertEqual(len(scorecard.read_history(self.history)), 1)

    def test_worker_failures_keep_coverage_and_do_not_append(self):
        self.measure(worker_evidence())
        previous = self.history.read_bytes()
        for evidence, exit_code in (
            (None, 2),
            (subprocess.TimeoutExpired("worker", 3600), 1),
            (OSError(), 1),
            (worker_evidence(), 1),
            ({**worker_evidence(), "execution_nonce": "stale"}, 0),
            ({**worker_evidence(), "evidence_complete": False}, 0),
        ):
            with self.subTest(exit_code=exit_code, kind=type(evidence).__name__):
                code, card = self.measure(evidence, exit_code=exit_code)
                self.assertNotEqual(code, 0)
                self.assertIs(card["complete"], False)
                self.assertIsNone(card["metrics"]["plan_contract_ok"])
                self.assertIsNone(card["metrics"]["search_long_hit1"])
                self.assertEqual(card["metrics"]["course_unit_link_rate"], 0.5)
                self.assertNotIn("plan_contract_ok", card["regressions"])
                self.assertEqual(self.history.read_bytes(), previous)

    def test_worker_flag_alone_does_not_make_a_complete_card(self):
        worker = worker_evidence()
        del worker["development"]["dev_long"]["evaluation"]["current"]["overall"]["mrr"]
        code, card = self.measure(worker)
        self.assertNotEqual(code, 0)
        self.assertIs(card["complete"], False)
        self.assertIsNone(card["metrics"]["search_long_mrr"])
        self.assertEqual(card["metrics"]["search_long_hit3"], 0.56)
        self.assertFalse(self.history.exists())

    def test_missing_coverage_denominator_blocks_history(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("DELETE FROM competency_units;")
        code, card = self.measure(worker_evidence())
        self.assertNotEqual(code, 0)
        self.assertIsNone(card["metrics"]["qualification_coverage"])
        self.assertIs(card["complete"], False)
        self.assertFalse(self.history.exists())

    def test_previous_is_per_metric_with_db_label_and_best(self):
        history = [
            {"label": "first", "db": {"path": "first.db"}, "metrics": {"search_dev_hit3": 0.99}},
            {"label": "middle", "db": {"path": "second.db"}, "metrics": {"search_dev_hit3": 0.8}},
            {"label": "last", "db": {"path": "last.db"},
             "metrics": {"search_dev_hit3": None, "search_long_hit1": 0.0}},
        ]
        comparison = scorecard.compare({"search_dev_hit3": 0.79989, "search_long_hit1": 0.2}, history)
        dev = comparison["search_dev_hit3"]
        self.assertEqual(dev["previous"], 0.8)
        self.assertEqual(dev["previous_label"], "middle")
        self.assertEqual(dev["previous_db_path"], "second.db")
        self.assertEqual(dev["best_before"], 0.99)
        self.assertTrue(dev["regressed"])
        self.assertAlmostEqual(dev["delta"], -0.00011)
        long = comparison["search_long_hit1"]
        self.assertEqual(long["previous"], 0.0)
        self.assertEqual(long["previous_label"], "last")
        self.assertEqual(long["previous_db_path"], "last.db")
        self.assertIsNone(comparison["search_long_mrr"]["previous_label"])

    def test_regression_requires_more_than_one_ten_thousandth(self):
        key = "search_long_mrr"
        for value, expected in ((0.29991, False), (0.2999, False), (0.2998999, True), (None, False)):
            with self.subTest(value=value):
                row = scorecard.compare({key: value}, [{"metrics": {key: 0.3}}])[key]
                self.assertIs(row["regressed"], expected)

    def test_coverage_counts_distinct_existing_parents_with_usable_links(self):
        original = self.db.read_bytes()
        metrics = scorecard.coverage_metrics(self.db)
        self.assertEqual(metrics["course_unit_link_rate"], 2 / 4)
        self.assertEqual(metrics["course_goal_direct_rate"], 2 / 4)
        self.assertEqual(metrics["course_goal_any_rate"], 3 / 4)
        self.assertEqual(metrics["qualification_coverage"], 2 / 3)
        self.assertIsNone(scorecard.ratio(4, 3))
        self.assertTrue(all(0 <= value <= 1 for key, value in metrics.items() if not key.startswith("_")))
        self.assertEqual(self.db.read_bytes(), original)

    def test_status_column_detection_is_independent_for_each_link_table(self):
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("ALTER TABLE training_goal_concept_links DROP COLUMN review_status")
            metrics = scorecard.coverage_metrics(self.db)
            self.assertEqual(metrics["course_goal_direct_rate"], 1.0)
            self.assertEqual(metrics["course_goal_any_rate"], 1.0)
            self.assertEqual(metrics["course_unit_link_rate"], 0.5)
            conn.execute("ALTER TABLE ncs_training_course_unit_links DROP COLUMN review_status")
        self.assertEqual(scorecard.coverage_metrics(self.db)["course_unit_link_rate"], 1.0)

    def test_markdown_units_apply_to_current_previous_delta_and_best(self):
        units = {metric.key: metric.unit for metric in scorecard.METRICS}
        self.assertEqual(units.pop("search_long_mrr"), "score")
        self.assertEqual(set(units.values()), {"ratio"})
        previous = {"label": "old", "db": {"path": "old.db"},
                    "metrics": {"search_long_mrr": 0.5, "search_long_hit3": 0.58}}
        self.history.write_text(json.dumps(previous) + "\n", encoding="utf-8")
        self.measure(worker_evidence())
        text = (self.folder / "scorecard.md").read_text(encoding="utf-8")
        self.assertIn("긴 문장 질의 MRR | 0.514 | 0.500 | +0.014 | 0.500 |", text)
        self.assertIn("긴 문장 질의 3위 안 적중률 | 56.0% | 58.0% | -2.0p | 58.0% |", text)
        self.assertIn("old.db", text)

    def test_worker_environment_excludes_service_keys_without_mutating_parent(self):
        keys = {"NCS_SERVICE_KEY", "NCS_TRAINING_COURSE_SERVICE_KEY",
                "NCS_QUALIFICATION_SERVICE_KEY", "NCS_JOB_BASE_SERVICE_KEY"}
        environment = dict.fromkeys(keys, "unused")
        environment["PRESERVE_ME"] = "yes"
        with (patch.dict(os.environ, environment, clear=True),
              patch.object(scorecard.subprocess, "run") as run):
            run.return_value.returncode = 2
            scorecard.run_worker(self.db, self.folder, self.folder, 3600)
            child = run.call_args.kwargs["env"]
            self.assertTrue(keys.isdisjoint(child))
            self.assertTrue(keys.issubset(os.environ))
            self.assertEqual(child["PRESERVE_ME"], "yes")
            self.assertEqual(child["PYTHONPATH"], str(self.folder))


if __name__ == "__main__":
    unittest.main()
