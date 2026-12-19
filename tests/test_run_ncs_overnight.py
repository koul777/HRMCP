"""Focused controller safety tests; no Codex, network, live DB, or real commits."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import timedelta
from unittest.mock import patch

MODULE = Path(__file__).resolve().parents[1] / "scripts/run_ncs_overnight.py"
SPEC = importlib.util.spec_from_file_location("run_ncs_overnight", MODULE)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        # resolve(): macOS temp dirs sit behind a /var -> /private/var symlink.
        self.root = Path(self.temporary.name).resolve()
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.session = self.root / "session"
        self.session.mkdir()
        self.prompt = self.root / "prompt.txt"
        self.prompt.write_text("Do one narrow useful task.", encoding="utf-8")
        self.config = {"workspace": str(self.workspace), "session_dir": str(self.session),
            "codex_executable": sys.executable, "python_executable": sys.executable,
            "duration_hours": 7, "interval_seconds": 3600, "handoff_reserve_seconds": 0,
            "roles": [{"name": name, "model": "test-model", "prompt_path": str(self.prompt)}
                      for name in ("engineer", "reviewer")]}
        self.controller = runner.Controller(self.config)

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        runner.atomic_json(path, value)

    def fixture(self):
        c = self.controller
        c.started = runner.utcnow() - timedelta(hours=1)
        for root in (self.workspace / "src/ncs_mcp", self.root / "baseline/ncs_mcp"):
            root.mkdir(parents=True)
            (root / "server.py").write_text("value = 1\n", encoding="utf-8")
        c.baseline_source = self.root / "baseline"
        c.baseline_manifest = runner.source_record(c.baseline_source)
        c.initial_head = "initial"
        c.trusted_hashes = {"scripts/ncs_harness.py": "harness", "scripts/benchmark_ncs_code_ab.py": "bench",
                            "scripts/review_ncs_performance_kpi.py": "review"}
        c.frozen_hashes = lambda: dict(c.trusted_hashes)
        self.directory = self.session / "cycles/001"
        self.directory.mkdir(parents=True)
        self.cycle_started = runner.utcnow() - timedelta(seconds=10)
        cases = self.session / "cases.json"
        self.write(cases, [{"id": "one"}])
        c.frozen_cases = {"path": str(cases), "sha256": runner.sha_file(cases)}
        c.db_path = self.root / "test.db"
        c.db_path.write_bytes(b"immutable database fixture")
        c.db_identity = {"bytes": c.db_path.stat().st_size, "sha256": runner.sha_file(c.db_path)}
        manifest = {"baseline": runner.source_record(c.baseline_source), "candidate": runner.source_record(self.workspace / "src")}
        db = {"path": str(c.db_path), "bytes": c.db_identity["bytes"], "sha256_before": c.db_identity["sha256"]}
        self.benchmark = {"runs_per_case": 14, "records": [], "cases_sha256": runner.sha_file(cases),
            "started_at": (runner.utcnow() - timedelta(seconds=5)).isoformat(),
            "finished_at": (runner.utcnow() - timedelta(seconds=3)).isoformat(),
            "source_before": manifest, "source_after": manifest, "database": db, "candidate_database": dict(db)}
        self.benchmark_path = self.directory / "benchmark.json"
        self.write(self.benchmark_path, self.benchmark)
        self.plan_path = self.directory / "plan.json"
        self.write(self.plan_path, {"frozen_at": (runner.utcnow() - timedelta(seconds=6)).isoformat(), "primary_cases": str(cases)})
        source = self.workspace / "src/ncs_mcp/server.py"
        self.review = {"schema": "ncs_overnight_commit_review_v1", "cycle": 1,
            "generated_at": runner.utcnow().isoformat(), "decision": "commit",
            "benchmark_path": str(self.benchmark_path), "plan_path": str(self.plan_path),
            "approved_files": [{"path": "src/ncs_mcp/server.py", "sha256": runner.sha_file(source)}],
            "companion_checklist": [{"id": name, "status": "pass", "evidence": [
                {"path": str(self.benchmark_path), "sha256": runner.sha_file(self.benchmark_path)}]}
                for name in runner.CHECKLIST]}
        for item in self.review["companion_checklist"]:
            proof = {"schema": "ncs_overnight_companion_evidence_v1", "id": item["id"], "status": "pass",
                     "candidate_sha256": manifest["candidate"]["sha256"], "baseline_sha256": manifest["baseline"]["sha256"]}
            if item["id"] == "quality_and_applicable_guardrails":
                proof["guardrails"] = [{"id": f"G{i:02d}", "status": "pass", "rationale": "fixture",
                                         "evidence": [str(self.benchmark_path)]} for i in range(1, 11)]
            proof_path = self.directory / (item["id"] + ".json")
            self.write(proof_path, proof)
            item["evidence"] = [{"path": str(proof_path), "sha256": runner.sha_file(proof_path)}]
        c.changed_paths = lambda: {"src/ncs_mcp/server.py"}
        c.git = lambda *args: b"initial\n" if args == ("rev-parse", "HEAD") else b""
        return c

    def gate(self):
        return self.controller.gate(self.review, 1, self.cycle_started, self.directory, 20)

    def test_fixed_deadline_counts_preparation(self):
        started = runner.utcnow() - timedelta(hours=2)
        config = {**self.config, "started_at_utc": started.isoformat(),
                  "deadline_utc": (started + timedelta(hours=7)).isoformat()}
        c = runner.Controller(config)
        self.assertGreater(c.remaining(), 4.99 * 3600)
        self.assertLessEqual(c.remaining(), 5 * 3600)
        config["deadline_utc"] = (started + timedelta(hours=8)).isoformat()
        with self.assertRaises(ValueError):
            runner.Controller(config)

    def test_overdue_checkpoint_starts_next_cycle_without_skipping_an_hour(self):
        started = runner.timestamp("2026-10-19T16:04:00+00:00")
        # The first cycle chose 17:04 before its work began. Finishing one
        # second late must not infer a new 18:04 target from the finish time.
        fixed_first_boundary = 3600
        self.assertEqual(runner.checkpoint_delay(started, fixed_first_boundary,
                         started + timedelta(seconds=3601)), 0)
        self.assertEqual(runner.checkpoint_delay(started, fixed_first_boundary,
                         started + timedelta(seconds=3599)), 1)
        self.assertEqual(runner.checkpoint_delay(started, 7200,
                         started + timedelta(seconds=3601)), 3599)

    def test_expired_deadline_never_launches(self):
        self.controller.deadline = runner.utcnow() - timedelta(seconds=1)
        with patch.object(runner.subprocess, "Popen") as launch:
            result = self.controller.run_process([sys.executable, "-c", "raise SystemExit(0)"], self.session / "expired", 10)
        launch.assert_not_called()
        self.assertTrue(result["stopped"])

    def test_timeout_terminates_specific_process_tree(self):
        started = time.monotonic()
        result = self.controller.run_process([sys.executable, "-c", "import time; time.sleep(30)"], self.session / "timeout", .2)
        self.assertTrue(result["timed_out"], result)
        self.assertIsNotNone(result["returncode"])
        self.assertLess(time.monotonic() - started, 6)
        self.assertTrue((self.session / "timeout.stderr.log").exists())

    def test_stop_file_prevents_launch(self):
        (self.session / "STOP").touch()
        result = self.controller.run_process(["missing"], self.session / "stop", 30)
        self.assertTrue(result["stopped"])

    def test_native_process_success_and_descendant_containment(self):
        prefix = self.session / "native_success"
        result = self.controller.run_process([sys.executable, "-c", "print('native child resumed')"], prefix, 10)
        self.assertEqual(result["returncode"], 0, result)
        self.assertIn("native child resumed", prefix.with_suffix(".stdout.log").read_text(encoding="utf-8"))
        marker = self.session / "escaped_child.txt"
        child = "import time; from pathlib import Path; time.sleep(1); Path(" + repr(str(marker)) + ").write_text('escaped')"
        parent = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); time.sleep(30)"
        result = self.controller.run_process([sys.executable, "-c", parent], self.session / "tree_timeout", .25)
        self.assertTrue(result["timed_out"], result)
        time.sleep(1.1)
        self.assertFalse(marker.exists(), "A descendant escaped the bounded phase job")

    def test_real_git_crlf_checkout_matches_filtered_index_not_lf_storage(self):
        subprocess.run(["git", "init", "--quiet", str(self.workspace)], check=True,
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        c = self.controller
        c.git("config", "core.autocrlf", "true")
        name = "src/ncs_mcp/example.py"
        source = self.workspace / name
        source.parent.mkdir(parents=True)
        source.write_bytes(b"value = 1\r\nprint(value)\r\n")
        measured = runner.sha_file(source)
        c.git("add", "--", name)
        record = c.staged_source_record(name)
        self.assertEqual(record["checkout_sha256"], measured)
        self.assertNotEqual(record["blob_sha256"], measured)
        self.assertEqual(c.git("show", ":" + name), b"value = 1\nprint(value)\n")
        self.assertEqual(c.git("config", "--get", "core.autocrlf").strip(), b"true")
        # apply_patch can leave a legitimate LF checkout on Windows too.
        source.write_bytes(b"value = 1\nprint(value)\n")
        c.git("add", "--", name)
        record = c.staged_source_record(name)
        self.assertEqual(record["blob_sha256"], runner.sha_file(source))
        self.assertNotEqual(record["checkout_sha256"], runner.sha_file(source))

    def test_lock_rejects_second_writer_and_releases(self):
        path = self.session / "controller.lock"
        with runner.SessionLock(path):
            with self.assertRaises(FileExistsError):
                with runner.SessionLock(path):
                    self.fail("second writer acquired lock")
        self.assertFalse(path.exists())

    def test_path_boundaries_and_protected_files(self):
        for name in ("../src/ncs_mcp/a.py", "tests/../a.py", "/tests/a.py", "C:/tests/a.py", "tests\\a.py",
                     "tests/./a.py", "reports/a.py", "data/a.py", "src/ncs_mcp/quality_gates.py",
                     "tests/test_review_ncs_performance_kpi.py", "tests/fixtures/a.json"):
            self.assertFalse(runner.allowed_source(name), name)
        for name in ("src/ncs_mcp/a.py", "tests/test_search.py", "deploy/vercel_mcp_app/src/ncs_mcp/search.py"):
            self.assertTrue(runner.allowed_source(name), name)
        with self.assertRaises(ValueError):
            runner.within(self.workspace, self.root / "outside.py")

    def test_unknown_review_schema_holds(self):
        self.fixture()
        self.review["schema"] = "unknown"
        self.assertIn("Unknown review", self.gate()["reason"])

    def test_stale_review_holds(self):
        self.fixture()
        self.review["generated_at"] = (self.cycle_started - timedelta(seconds=1)).isoformat()
        self.assertIn("Stale", self.gate()["reason"])

    def test_wrong_source_holds_before_any_tests_or_stage(self):
        self.fixture()
        self.benchmark["source_after"]["candidate"]["sha256"] = "wrong"
        self.write(self.benchmark_path, self.benchmark)
        with patch.object(self.controller, "run_process") as run:
            result = self.gate()
        self.assertIn("Measured candidate", result["reason"])
        run.assert_not_called()

    def test_missing_companion_evidence_holds(self):
        self.fixture()
        self.review["companion_checklist"] = []
        self.assertIn("Missing companion", self.gate()["reason"])

    def test_unknown_companion_status_holds(self):
        self.fixture()
        self.review["companion_checklist"][0]["status"] = "unknown"
        self.assertIn("Unknown/failing", self.gate()["reason"])

    def test_preexisting_index_holds(self):
        self.fixture()
        self.controller.git = lambda *args: b"initial\n" if args == ("rev-parse", "HEAD") else b"tests/staged.py\0"
        self.assertIn("Preexisting index", self.gate()["reason"])

    def test_unapproved_report_never_staged(self):
        self.fixture()
        self.controller.changed_paths = lambda: {"src/ncs_mcp/server.py", "reports/not_source.json"}
        self.assertIn("exactly match", self.gate()["reason"])

    def test_rejected_trials_persist_and_second_initial_is_rejected(self):
        self.fixture()
        self.controller.ledger(self.benchmark_path, self.benchmark)
        second = {**self.benchmark, "started_at": runner.utcnow().isoformat()}
        self.write(self.directory / "second_trial.json", second)
        with self.assertRaisesRegex(ValueError, "one initial14"):
            self.controller.ledger(self.benchmark_path, self.benchmark)
        ledger = runner.read_json(self.session / "trial_ledger.json")
        self.assertEqual(len(ledger), 2)
        (self.directory / "second_trial.json").unlink()
        with self.assertRaisesRegex(ValueError, "one initial14"):
            self.controller.ledger(self.benchmark_path, self.benchmark)

    def test_failed_actual_tests_cannot_stage(self):
        self.fixture()
        real_sha = runner.sha_file
        def digest(path):
            name = str(path).replace("\\", "/")
            for key, value in self.controller.trusted_hashes.items():
                if name.endswith(key):
                    return value
            return real_sha(path)
        def run(argv, prefix, budget, **kwargs):
            if prefix.name == "metric":
                self.write(self.directory / "controller_kpi.json", {"validation_ok": True, "technical_performance_eligible": True})
                return {"returncode": 0, "timed_out": False, "stopped": False}
            return {"returncode": 1, "timed_out": False, "stopped": False}
        with patch.object(runner, "sha_file", side_effect=digest), patch.object(self.controller, "run_process", side_effect=run):
            result = self.gate()
        self.assertIn("Actual tests/lint failed", result["reason"])

    def test_role_argv_sandbox_and_environment_options(self):
        with patch.object(self.controller, "run_process", return_value={}) as run:
            self.controller.role("engineer", 1, self.session, 60)
        argv = run.call_args.args[0]
        self.assertIn("workspace-write", argv)
        self.assertIn('approval_policy="never"', argv)
        self.assertIn("--add-dir", argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        with patch.object(self.controller, "run_process", return_value={}) as run:
            self.controller.role("reviewer", 1, self.session, 60)
        self.assertIn("read-only", run.call_args.args[0])

    def test_successful_gate_stages_only_explicit_source_and_updates_baseline(self):
        self.fixture()
        c = self.controller
        calls = []
        staged = False
        committed = False
        source = self.workspace / "src/ncs_mcp/server.py"
        real_sha = runner.sha_file
        def digest(path):
            name = str(path).replace("\\", "/")
            for key, value in c.trusted_hashes.items():
                if name.endswith(key):
                    return value
            return real_sha(path)
        def git(*args):
            nonlocal staged, committed
            calls.append(args)
            if args == ("rev-parse", "HEAD"):
                return b"committed\n" if committed else b"initial\n"
            if args[:2] == ("diff", "--cached"):
                return b"src/ncs_mcp/server.py\0" if staged else b""
            if args[0] == "add":
                staged = True
            if args[0] == "show":
                return source.read_bytes()
            if args[0] == "cat-file":
                return source.read_bytes().replace(b"\n", b"\r\n")
            if args[0] == "commit":
                committed = True
            return b""
        def run(argv, prefix, budget, **kwargs):
            if prefix.name == "metric":
                self.write(self.directory / "controller_kpi.json", {"validation_ok": True, "technical_performance_eligible": True})
            elif prefix.name == "validation_tests":
                (self.directory / "validation_tests.stderr.log").write_text("Ran 15 tests in 0.123s\n\nOK (skipped=2)\n", encoding="utf-8")
            else:
                (self.directory / "validation_lint.stdout.log").write_text('{"ok": true, "errors": 0}', encoding="utf-8")
            return {"returncode": 0, "timed_out": False, "stopped": False}
        with patch.object(runner, "sha_file", side_effect=digest), patch.object(c, "git", side_effect=git), patch.object(c, "run_process", side_effect=run):
            result = self.gate()
        self.assertTrue(result["commit_performed"], result)
        self.assertEqual(result["decision"], "commit")
        staged_record = result["staged_files"]["src/ncs_mcp/server.py"]
        self.assertEqual(staged_record["blob_sha256"], staged_record["measured_checkout_sha256"])
        self.assertNotEqual(staged_record["checkout_sha256"], staged_record["measured_checkout_sha256"])
        self.assertEqual([args for args in calls if args[0] == "add"], [("add", "--", "src/ncs_mcp/server.py")])
        self.assertFalse(any("push" in args or "-A" in args or "--hard" in args for args in calls))
        self.assertTrue((c.baseline_source / "ncs_mcp/server.py").exists())

    def test_test_exit_zero_without_actual_success_record_holds(self):
        self.fixture()
        c = self.controller
        real_sha = runner.sha_file
        def digest(path):
            name = str(path).replace("\\", "/")
            for key, value in c.trusted_hashes.items():
                if name.endswith(key):
                    return value
            return real_sha(path)
        def run(argv, prefix, budget, **kwargs):
            if prefix.name == "metric":
                self.write(self.directory / "controller_kpi.json", {"validation_ok": True, "technical_performance_eligible": True})
            elif prefix.name == "validation_tests":
                (self.directory / "validation_tests.stderr.log").write_text("Ran 0 tests in 0.001s\n\nOK\n", encoding="utf-8")
            else:
                (self.directory / "validation_lint.stdout.log").write_text('{"ok": true, "errors": 0}', encoding="utf-8")
            return {"returncode": 0, "timed_out": False, "stopped": False}
        with patch.object(runner, "sha_file", side_effect=digest), patch.object(c, "run_process", side_effect=run), patch.object(c, "git", wraps=c.git) as git:
            result = self.gate()
        self.assertIn("positive-count", result["reason"])
        self.assertFalse(any(call.args[0] == "add" for call in git.call_args_list))

    def test_prompt_is_frozen_even_if_agent_changes_file(self):
        self.prompt.write_text("Unexpected changed instruction", encoding="utf-8")
        with patch.object(self.controller, "run_process", return_value={}) as run:
            self.controller.role("engineer", 1, self.session, 60)
        self.assertIn("Do one narrow useful task", run.call_args.kwargs["prompt"])
        self.assertNotIn("Unexpected changed instruction", run.call_args.kwargs["prompt"])

    def test_ledger_tampering_fails_closed(self):
        self.fixture()
        self.controller.capture_trials()
        self.write(self.session / "trial_ledger.json", [])
        with self.assertRaisesRegex(ValueError, "ledger was altered"):
            self.controller.capture_trials()


if __name__ == "__main__":
    unittest.main()
