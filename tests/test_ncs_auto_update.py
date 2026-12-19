"""Auto-update detection and accuracy scorecard helpers; no network, no Builder run."""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODULE_PATH = ROOT / "scripts" / "ncs_auto_update.py"
updater = load("ncs_auto_update")
scorecard = load("ncs_accuracy_scorecard")

BOARD = """
<tr><td>121</td><td class="ta_l"><a onclick="fn_view('20261020093000111')" class="Boardtit"
 title="2026년도 훈련분야 NCS 활용 실태조사 이슈리포트 공유"><pre>x</pre></a></td>
 <td><a onclick="javascript:gfn_file_downloadFile('01','20261020092900001','20261020092900002', {'downlDstinCd':'09'})">첨부</a></td></tr>
<tr><td>120</td><td class="ta_l"><a onclick="fn_view('20260601000000001')" class="Boardtit"
 title="공지 없는 게시물"><pre>y</pre></a></td><td></td></tr>
<tr><td>119</td><td class="ta_l"><a onclick="fn_view('20260205111407114')" class="Boardtit btn_view"
 title="NCS 정보망 DB(대분류별, 2026년 2월 기준)"><pre>NCS 정보망 DB</pre></a></td>
 <td><a onclick="javascript:gfn_file_downloadFile('01','20260205111403008','20260205111403797', {'downlDstinCd':'09'})">첨부</a></td></tr>
<tr><td>90</td><td class="ta_l"><a onclick="fn_view('20250321144454312')" class="Boardtit"
 title="NCS 정보망 DB(대분류별, 2025년 3월 기준)"><pre>z</pre></a></td>
 <td><a onclick="javascript:gfn_file_downloadFile('01','20250321143899111','20250321144199222', {'downlDstinCd':'09'})">첨부</a></td></tr>
"""


class BoardTests(unittest.TestCase):
    def test_parse_board_keeps_only_db_posts_newest_first(self):
        posts = updater.parse_board(BOARD)
        self.assertEqual([p["post_id"] for p in posts], ["20260205111407114", "20250321144454312"])
        self.assertEqual(posts[0]["file"], {"sysDstinCd": "01", "fileMstky": "20260205111403008",
                                            "filedetlSeq": "20260205111403797", "downlDstinCd": "09"})

    def test_attachment_of_a_post_without_file_is_not_borrowed(self):
        page = BOARD.replace("NCS 정보망 DB(대분류별, 2026년 2월 기준)", "NCS 정보망 DB(대분류별, 2026년 9월 기준)")
        page = page.replace("fn_view('20260601000000001')", "fn_view('20260601000000001')")
        posts = updater.parse_board(page)
        self.assertEqual(posts[0]["file"]["fileMstky"], "20260205111403008")

    def test_excel_filename_from_title(self):
        self.assertEqual(updater.excel_filename("NCS 정보망 DB(대분류별, 2026년 2월 기준)"),
                         "ncs_info_network_db_2026_02.xlsx")
        self.assertEqual(updater.excel_filename("NCS 정보망 DB(대분류별, 2027년 11월 기준)"),
                         "ncs_info_network_db_2027_11.xlsx")

    def test_check_excel_states(self):
        fetch = lambda: BOARD  # noqa: E731
        self.assertEqual(updater.check_excel(ROOT, {}, fetch=fetch)["status"], "new_or_unverified")
        applied = {"excel": {"post_id": "20260205111407114"}}
        self.assertEqual(updater.check_excel(ROOT, applied, fetch=fetch)["status"], "unchanged")
        older = {"excel": {"post_id": "20250321144454312"}}
        self.assertEqual(updater.check_excel(ROOT, older, fetch=fetch)["status"], "new_or_unverified")
        self.assertEqual(updater.check_excel(ROOT, {}, fetch=lambda: "<html></html>")["status"], "error")

    def test_newest_db_post_without_attachment_is_an_error(self):
        page = BOARD.replace('title="공지 없는 게시물"',
                             'title="NCS 정보망 DB(대분류별, 2026년 6월 기준)"')
        posts = updater.parse_board(page)
        self.assertEqual(posts[0]["post_id"], "20260601000000001")
        self.assertIsNone(posts[0]["file"])
        self.assertEqual(posts[1]["file"]["fileMstky"], "20260205111403008")
        self.assertEqual(updater.check_excel(ROOT, {}, fetch=lambda: page)["status"], "error")

    def test_post_ids_compare_as_numbers(self):
        page = BOARD.replace("fn_view('20250321144454312')", "fn_view('9')")
        self.assertEqual(updater.parse_board(page)[-1]["post_id"], "9")
        newer_applied = {"excel": {"post_id": "100000000000000000"}}
        self.assertEqual(updater.check_excel(ROOT, newer_applied, fetch=lambda: BOARD)["status"], "unchanged")

    def test_board_fetch_failure_is_reported_not_raised(self):
        def broken():
            raise ConnectionError("no route")
        result = updater.check_excel(ROOT, {}, fetch=broken)
        self.assertEqual(result["status"], "error")
        self.assertIn("ConnectionError", result["reason"])

    def test_fingerprint_ignores_row_order(self):
        rows = [{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]
        self.assertEqual(updater._canonical(rows), updater._canonical(list(reversed(rows))))
        self.assertNotEqual(updater._canonical(rows), updater._canonical(rows[:1]))

    def test_progress_logger_throttles_block_progress(self):
        lines = []
        report = updater.progress_logger(lines.append)
        for done in range(0, 101):
            report({"stage": "해시", "completed": done, "total": 100})
        report({"stage": "복사", "completed": 0, "total": 10})
        report("문장 진행")
        self.assertEqual(len(lines), 11 + 1 + 1)


def fake_training(pages: dict, code: str = "000", total: int | None = None):
    def fetch(key, *, major_code, page_no, num_of_rows):
        rows = pages.get((major_code, page_no), [])
        reported = total if total is not None else sum(len(v) for (m, _), v in pages.items() if m == major_code)
        return {"code": code, "total_count": reported, "rows": rows}
    return fetch


class ProbeTests(unittest.TestCase):
    def test_training_probe_pages_until_total(self):
        pages = {("01", 1): [{"a": i} for i in range(500)], ("01", 2): [{"a": 500}]}
        probe = updater.probe_training("k", ["01"], delay=0, fetch=fake_training(pages))
        self.assertEqual(probe["row_count"], 501)
        self.assertEqual(probe["per_major"]["01"]["total_count"], 501)

    def test_training_probe_refuses_short_or_failed_answers(self):
        pages = {("01", 1): [{"a": 1}]}
        with self.assertRaises(updater.ProbeIncomplete):
            updater.probe_training("k", ["01"], delay=0, fetch=fake_training(pages, total=600))
        with self.assertRaises(updater.ProbeIncomplete):
            updater.probe_training("k", ["01"], delay=0, fetch=fake_training(pages, code="030"))

    def test_job_base_probe_refuses_empty_first_page(self):
        fetch = lambda key, **kw: {"code": "000", "total_count": 10, "rows": []}  # noqa: E731
        with self.assertRaises(updater.ProbeIncomplete):
            updater.probe_job_base("k", ["01"], delay=0, fetch=fetch)

    def test_check_api_marks_old_job_base_stale(self):
        settings = argparse.Namespace(training_course_service_key="", job_base_service_key="k")
        probe = {"kind": "counts", "row_count": 1, "fingerprint": "f", "per_major": {}}
        old = {"api": {"job-base": {"fingerprint": "f", "recorded_at": "2026-01-01T00:00:00+00:00"}}}
        with mock.patch.object(updater, "probe_job_base", return_value=probe):
            result = updater.check_api(old, ["01"], settings)
        self.assertEqual(result["job-base"]["status"], "stale")
        self.assertEqual(result["training-courses"]["status"], "error")
        fresh = {"api": {"job-base": {"fingerprint": "f", "recorded_at": updater.now()}}}
        with mock.patch.object(updater, "probe_job_base", return_value=probe):
            self.assertEqual(updater.check_api(fresh, ["01"], settings)["job-base"]["status"], "unchanged")

    def test_refresh_must_match_probe_totals(self):
        probe = {"per_major": {"01": {"total_count": 5}, "02": {"total_count": 3}}}
        good = {"source_results": {"job-base": [
            {"major_code": "01", "completion_proven": True, "reported_total_count": 5, "rows_processed": 5},
            {"major_code": "02", "completion_proven": True, "reported_total_count": 3, "rows_processed": 3}]}}
        self.assertTrue(updater.refresh_matches_probe(good, "job-base", probe))
        bad = json.loads(json.dumps(good))
        bad["source_results"]["job-base"][1]["reported_total_count"] = 2
        self.assertFalse(updater.refresh_matches_probe(bad, "job-base", probe))
        self.assertFalse(updater.refresh_matches_probe({}, "job-base", probe))
        extra = json.loads(json.dumps(good))
        extra["source_results"]["job-base"].append(
            {"major_code": "25", "completion_proven": True, "reported_total_count": 9, "rows_processed": 9})
        self.assertFalse(updater.refresh_matches_probe(extra, "job-base", probe))  # major the probe never saw
        short = json.loads(json.dumps(good))
        short["source_results"]["job-base"][0]["rows_processed"] = 4
        self.assertFalse(updater.refresh_matches_probe(short, "job-base", probe))  # fewer rows stored
        short["source_results"]["job-base"][0]["rows_processed"] = 5
        self.assertTrue(updater.refresh_matches_probe(short, "job-base", probe))
        unknown = json.loads(json.dumps(good))
        del unknown["source_results"]["job-base"][0]["rows_processed"]
        self.assertFalse(updater.refresh_matches_probe(unknown, "job-base", probe))  # stored rows unknown
        training = {"source_results": {"training-courses": [
            {"major_code": "01", "completion_proven": True, "reported_total_count": 5, "rows_upserted": 5},
            {"major_code": "02", "completion_proven": True, "reported_total_count": 3, "rows_upserted": 3}]}}
        self.assertTrue(updater.refresh_matches_probe(training, "training-courses", probe))

    def test_excel_delta_guard(self):
        self.assertIsNone(updater.excel_delta_suspicious(
            {"counts": {"deleted": 10, "updated": 100, "unchanged": 13000}}))
        self.assertIn("lacks majors", updater.excel_delta_suspicious(
            {"absent_baseline_major_codes": ["24"], "counts": {}}))
        self.assertIn("deletes", updater.excel_delta_suspicious(
            {"counts": {"deleted": 2000, "updated": 0, "unchanged": 11000}}))

    def test_child_env_drops_service_keys(self):
        with mock.patch.dict(os.environ, {"NCS_SERVICE_KEY": "secret", "NCS_JOB_BASE_SERVICE_KEY": "s2",
                                          "OTHER": "1"}):
            env = updater.child_env(ROOT)
        self.assertNotIn("NCS_SERVICE_KEY", env)
        self.assertNotIn("NCS_JOB_BASE_SERVICE_KEY", env)
        self.assertEqual(env["OTHER"], "1")


class DownloadTests(unittest.TestCase):
    def _serve(self, payload: bytes, length: str | None = None):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Length": length} if length else {}
        response.iter_content.return_value = [payload[i:i + 65536] for i in range(0, len(payload), 65536)]
        session = mock.Mock()
        session.post.return_value = response
        return mock.patch.object(updater, "ncs_session", return_value=session)

    def _xlsx(self) -> bytes:
        import io
        import zipfile
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("xl/workbook.xml", os.urandom(2 * 1024 * 1024))
        return buffer.getvalue()

    def test_complete_download_without_length_is_kept(self):
        with tempfile.TemporaryDirectory() as folder, self._serve(self._xlsx()):
            path = updater.download_excel({"file": {}}, Path(folder))
            self.assertTrue(path.is_file())

    def test_truncated_download_without_length_is_rejected(self):
        payload = self._xlsx()[: int(1.5 * 1024 * 1024)]
        with tempfile.TemporaryDirectory() as folder, self._serve(payload):
            with self.assertRaisesRegex(RuntimeError, "incomplete or damaged"):
                updater.download_excel({"file": {}}, Path(folder))
            self.assertEqual(list(Path(folder).iterdir()), [])


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        (self.root / "data" / "processed").mkdir(parents=True)
        self.canonical = self.root / "data" / "processed" / "ncs.db"
        self.canonical.write_bytes(b"canonical")

    def test_base_is_canonical_until_a_version_exists(self):
        path, why = updater.resolve_base_db(self.root, {}, None)
        self.assertEqual(path, self.canonical)
        self.assertFalse(why["rebase"])

    def test_base_follows_chain_while_canonical_is_unchanged(self):
        state = {"last_version": "v1", "canonical_identity": updater.file_identity(self.canonical)}
        path, why = updater.resolve_base_db(self.root, state, None, candidate=lambda v: self.root / v)
        self.assertEqual(path, self.root / "v1")
        self.assertEqual(why["reason"], "last_version")

    def test_canonical_change_rebases(self):
        state = {"last_version": "v1", "canonical_identity": {"size": 1, "mtime_ns": 1}}
        path, why = updater.resolve_base_db(self.root, state, None, candidate=lambda v: self.root / v)
        self.assertEqual(path, self.canonical)
        self.assertTrue(why["rebase"])

    def test_invalid_last_version_rebases(self):
        state = {"last_version": "v1", "canonical_identity": updater.file_identity(self.canonical)}

        def broken(version):
            raise ValueError("hash mismatch")
        path, why = updater.resolve_base_db(self.root, state, None, candidate=broken)
        self.assertEqual(path, self.canonical)
        self.assertTrue(why["rebase"])

    def test_old_state_adopts_current_canonical(self):
        state = {"last_version": "v1"}
        _, why = updater.resolve_base_db(self.root, state, None, candidate=lambda v: self.root / v)
        self.assertEqual(why["reason"], "last_version")
        self.assertEqual(state["canonical_identity"], updater.file_identity(self.canonical))

    def _lock(self):
        lock_dir = updater.state_dir(self.root)
        lock_dir.mkdir(parents=True, exist_ok=True)
        return lock_dir / "run.lock"

    def test_second_run_is_refused_while_the_lock_is_held(self):
        with updater.run_lock(self.root):
            holder = json.loads(self._lock().read_text(encoding="utf-8"))
            self.assertEqual(holder["pid"], os.getpid())
            with self.assertRaises(SystemExit):
                with updater.run_lock(self.root):
                    pass
        with updater.run_lock(self.root):  # released on exit
            pass

    def test_leftover_lock_file_of_a_dead_run_does_not_block(self):
        self._lock().write_text(json.dumps({"pid": 999999, "started_at": "2026-01-01"}), encoding="utf-8")
        with updater.run_lock(self.root):
            self.assertEqual(json.loads(self._lock().read_text(encoding="utf-8"))["pid"], os.getpid())

    def test_lock_held_by_another_process_blocks_until_it_dies(self):
        script = (
            "import sys, time, importlib.util\n"
            f"spec = importlib.util.spec_from_file_location('u', {str(MODULE_PATH)!r})\n"
            "u = importlib.util.module_from_spec(spec); spec.loader.exec_module(u)\n"
            "from pathlib import Path\n"
            f"with u.run_lock(Path({str(self.root)!r})):\n"
            "    print('held', flush=True)\n"
            "    time.sleep(60)\n"
        )
        child = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            with self.assertRaises(SystemExit):
                with updater.run_lock(self.root):
                    pass
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        # The OS releases a dead holder's lock; Windows may take a moment.
        deadline = time.monotonic() + 10
        while True:
            try:
                with updater.run_lock(self.root):
                    break
            except SystemExit:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)

    def _args(self, **overrides):
        values = dict(root=self.root, base_db=None, force_api=False, force_excel=False, skip_excel=False,
                      skip_api=False, score_always=False)
        values.update(overrides)
        return argparse.Namespace(**values)

    def _run(self, engine, *, api_status="unchanged", excel_status="unchanged", **overrides):
        excel = {"status": excel_status, "latest_post": {"post_id": "1", "title": "t", "file": None}}
        api = {source: {"status": api_status, "probe": {"row_count": 1, "fingerprint": "f", "kind": "k",
                                                          "per_major": {"01": {"total_count": 1}}}}
               for source in updater.API_SOURCES}
        engine_class = mock.Mock(return_value=engine)
        with mock.patch.object(updater, "check_excel", return_value=excel), \
             mock.patch.object(updater, "check_api", return_value=api), \
             mock.patch.object(updater, "run_scorecard", return_value={"ok": True}), \
             mock.patch.object(updater, "notify"), \
             mock.patch("ncs_mcp.data_builder.DataBuilder", engine_class), \
             mock.patch("ncs_mcp.api_refresh_builder.discover_major_codes", return_value=["01"]), \
             mock.patch("ncs_mcp.config.load_settings", return_value=argparse.Namespace()):
            return updater.run(self._args(**overrides))

    def test_excel_step_is_saved_even_when_api_refresh_fails(self):
        engine = mock.Mock()
        engine.build_delta.return_value = {"version": "vx", "source_delta": {"counts": {"unchanged": 10}}}
        engine.candidate.side_effect = lambda v: self.root / v
        engine.refresh_api.side_effect = RuntimeError("api down")
        incoming = self.root / "data" / "raw" / "ncs_info_network_db_2026_02.xlsx"
        incoming.parent.mkdir(parents=True)
        incoming.write_bytes(b"x")
        state = {"excel": {"post_id": "1", "title": "t", "file_sha256": updater.sha256_file(incoming),
                           "path": "data/raw/ncs_info_network_db_2026_02.xlsx", "applied_version": "v0"},
                 "last_version": "v0", "canonical_identity": {"size": 0, "mtime_ns": 0}}
        updater.save_state(self.root, state)  # canonical changed -> rebase re-applies the Excel delta
        with self.assertRaises(RuntimeError):
            self._run(engine)
        saved = updater.load_state(self.root)
        self.assertEqual(saved["last_version"], "vx")
        self.assertEqual(saved["excel"]["applied_version"], "vx")
        self.assertEqual(saved["canonical_identity"], updater.file_identity(self.canonical))
        with updater.run_lock(self.root):  # the failed run released its lock
            pass

    def test_scorecard_history_follows_root(self):
        completed = mock.Mock(returncode=1)
        with mock.patch.object(updater.subprocess, "run", return_value=completed) as run:
            self.assertIsNone(updater.run_scorecard(self.root, self.canonical, "lab", lambda message: None))
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--history") + 1],
                         str(self.root / "reports" / "accuracy" / "history.jsonl"))
        self.assertNotIn("NCS_SERVICE_KEY", run.call_args.kwargs["env"])

    def test_check_rebases_when_the_last_version_fails_validation(self):
        updater.save_state(self.root, {"last_version": "v1",
                                       "canonical_identity": updater.file_identity(self.canonical)})
        engine = mock.Mock()
        engine.candidate.side_effect = ValueError("hash mismatch")
        (self.root / ".state" / "ncs-data-builder").mkdir(parents=True, exist_ok=True)
        args = self._args(skip_excel=True, skip_api=True)
        with mock.patch("ncs_mcp.data_builder.DataBuilder", mock.Mock(return_value=engine)):
            result = updater.check(args)
        self.assertEqual(result["base_db"], str(self.canonical))
        self.assertTrue(result["base_reason"]["rebase"])

    def test_check_creates_no_builder_state(self):
        args = self._args(skip_excel=True, skip_api=True)
        result = updater.check(args)
        self.assertEqual(result["base_db"], str(self.canonical))
        self.assertFalse((self.root / ".state" / "ncs-data-builder").exists())

    def test_rebase_without_the_applied_excel_builds_nothing(self):
        engine = mock.Mock()
        engine.candidate.side_effect = lambda v: self.root / v
        engine.refresh_api.return_value = {"version": "vz", "api_outcome": "succeeded_append_only"}
        recorded = {"size": 0, "mtime_ns": 0}
        state = {"excel": {"post_id": "1", "title": "t", "file_sha256": "abc",
                           "path": "data/raw/missing.xlsx", "applied_version": "v0"},
                 "last_version": "v0", "canonical_identity": recorded}
        updater.save_state(self.root, state)  # canonical changed, but the Excel to re-apply is gone
        report = self._run(engine, api_status="changed", force_api=True)
        engine.build_delta.assert_not_called()
        engine.refresh_api.assert_not_called()
        self.assertTrue(report["chain_blocked"])
        self.assertTrue(report["errors"])
        saved = updater.load_state(self.root)
        self.assertEqual(saved["last_version"], "v0")
        self.assertEqual(saved["canonical_identity"], recorded)  # the next run tries the rebase again

    def test_skip_api_wins_over_force_and_excel(self):
        engine = mock.Mock()
        engine.candidate.side_effect = lambda v: self.root / v
        report = self._run(engine, api_status="changed", skip_api=True, force_api=True)
        engine.refresh_api.assert_not_called()
        self.assertEqual(report["produced_versions"], [])

    def test_changed_api_builds_and_records_fingerprint_only_when_collection_matches(self):
        engine = mock.Mock()
        engine.candidate.side_effect = lambda v: self.root / v
        engine.refresh_api.return_value = {"version": "va", "api_outcome": "completed_with_warnings"}
        report = self._run(engine, api_status="changed")
        engine.refresh_api.assert_called_once()
        self.assertEqual(report["produced_versions"], ["va"])
        saved = updater.load_state(self.root)
        self.assertEqual(saved["last_version"], "va")
        # No api-refresh.json evidence for "va": fingerprints stay unrecorded so the next run retries.
        self.assertNotIn("fingerprint", saved.get("api", {}).get("training-courses", {}))
        self.assertTrue(report["errors"])

        evidence_dir = self.root / ".state" / "ncs-data-builder" / "versions" / "vb"
        evidence_dir.mkdir(parents=True)
        proven = {"major_code": "01", "completion_proven": True, "reported_total_count": 1,
                  "rows_upserted": 1, "rows_processed": 1}
        (evidence_dir / "api-refresh.json").write_text(json.dumps(
            {"source_results": {source: [proven] for source in updater.API_SOURCES}}), encoding="utf-8")
        engine.refresh_api.return_value = {"version": "vb", "api_outcome": "succeeded_append_only"}
        report = self._run(engine, api_status="changed")
        saved = updater.load_state(self.root)
        self.assertEqual(saved["api"]["training-courses"]["fingerprint"], "f")
        self.assertEqual(saved["api"]["job-base"]["applied_version"], "vb")
        self.assertEqual(report["errors"], [])


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = Path(self.temporary.name).resolve() / "ncs.db"
        conn = sqlite3.connect(self.db)
        conn.executescript("""
            CREATE TABLE ncs_training_courses(training_course_id INTEGER);
            CREATE TABLE ncs_training_course_unit_links(training_course_id INTEGER);
            CREATE TABLE training_goal_concept_links(training_course_id INTEGER, link_method TEXT);
            CREATE TABLE competency_units(unit_code TEXT);
            CREATE TABLE ncs_qualification_collection_status(unit_code TEXT, collection_status TEXT);
            CREATE TABLE ontology_concepts(concept_id INTEGER, definition_status TEXT, review_status TEXT);
            CREATE TABLE training_transition_gold_scenarios(scenario_id INTEGER, review_status TEXT);
            INSERT INTO ncs_training_courses VALUES (1),(2),(3),(4);
            INSERT INTO ncs_training_course_unit_links VALUES (1),(2),(2);
            INSERT INTO training_goal_concept_links VALUES (1,'training_goal_concept_text'),(2,'training_goal_concept_token');
            INSERT INTO competency_units VALUES ('a'),('b');
            INSERT INTO ncs_qualification_collection_status VALUES ('a','collected'),('b','error');
            INSERT INTO ontology_concepts VALUES (1,'candidate','candidate'),(2,'defined','human_reviewed');
            INSERT INTO training_transition_gold_scenarios VALUES (1,'reviewed'),(2,'candidate_auto');
        """)
        conn.commit()
        conn.close()

    def test_coverage_metrics(self):
        metrics = scorecard.coverage_metrics(self.db)
        self.assertEqual(metrics["course_unit_link_rate"], 0.5)
        self.assertEqual(metrics["course_goal_direct_rate"], 0.25)
        self.assertEqual(metrics["course_goal_any_rate"], 0.5)
        self.assertEqual(metrics["qualification_coverage"], 0.5)
        self.assertEqual(metrics["concept_defined_rate"], 0.5)
        self.assertEqual(metrics["transition_reviewed_rate"], 0.5)

    def test_compare_flags_regression_and_tracks_best(self):
        history = [{"metrics": {"search_dev_hit3": 0.90}}, {"metrics": {"search_dev_hit3": 0.95}}]
        result = scorecard.compare({"search_dev_hit3": 0.93}, history)
        self.assertEqual(result["search_dev_hit3"]["previous"], 0.95)
        self.assertEqual(result["search_dev_hit3"]["best_before"], 0.95)
        self.assertTrue(result["search_dev_hit3"]["regressed"])
        self.assertFalse(scorecard.compare({"search_dev_hit3": 0.96}, history)["search_dev_hit3"]["regressed"])
        self.assertIsNone(scorecard.compare({}, [])["search_dev_hit3"]["delta"])

    def test_history_skips_broken_lines(self):
        path = Path(self.temporary.name) / "history.jsonl"
        path.write_text(json.dumps({"metrics": {"a": 1}}) + "\nnot json\n", encoding="utf-8")
        self.assertEqual(len(scorecard.read_history(path)), 1)

    def test_search_metrics_reads_worker_report(self):
        worker = {"exact": {"name": {"overall": {"hit_at_1": 0.99}}},
                  "development": {"dev_long": {"evaluation": {"current": {"overall": {"hit_at_3": 0.58}}}}},
                  "output_contract": {"ok": True},
                  "reviewed_transition_sample": {"scenario_ids": [3], "diagnostic_evaluation": {
                      "expected_course_recall_at_k": 1.0}}}
        metrics = scorecard.search_metrics(worker)
        self.assertEqual(metrics["search_exact_name_hit1"], 0.99)
        self.assertEqual(metrics["search_long_hit3"], 0.58)
        self.assertEqual(metrics["plan_contract_ok"], 1.0)
        self.assertEqual(metrics["_transition_sample_size"], 1)
        self.assertIsNone(metrics["search_dev_hit1"])


if __name__ == "__main__":
    unittest.main()
