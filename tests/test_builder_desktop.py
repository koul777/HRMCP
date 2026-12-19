import json
import subprocess
import tempfile
import tkinter as tk
import unittest
import queue
import threading
from pathlib import Path
from unittest.mock import patch, Mock

from ncs_mcp import builder_desktop
from ncs_mcp.builder_desktop import BuilderWindow, BuilderCancelled, capacity_for_version, format_result
from ncs_mcp.builder_release import snapshot_capacity_message
from ncs_mcp.builder_session import BuilderSession
from ncs_mcp.data_builder import DataBuilder


class BuilderDesktopTests(unittest.TestCase):
    @staticmethod
    def capacity(version='a1', status='soft_cap_warning'):
        size = 480_000_000 if status == 'hard_cap_exceeded' else 478_756_864
        return {'version': version, 'status': status, 'database_bytes': size,
                'soft_cap_bytes': 460_000_000, 'hard_cap_bytes': 480_000_000,
                'soft_headroom_bytes': 460_000_000 - size,
                'hard_headroom_bytes': 480_000_000 - size}

    def test_capacity_result_shows_numeric_warning_for_package_and_deploy(self):
        for key in ('package', 'deployment'):
            text = format_result({'version': 'a1', key: {'ok': True, 'snapshot_capacity': self.capacity()}})
            self.assertIn('478,756,864', text)
            self.assertIn('1,243,136', text)
            self.assertIn('경고', text)
            self.assertIn('다른 검증을 통과하면 배포', text)
        self.assertNotIn('경량 DB 용량', format_result({'version': 'a1', 'sources': ['training-courses']}))

    def test_scorecard_lines_show_values_deltas_and_failures(self):
        card = {'path': 'reports/accuracy/a1/scorecard.md', 'regressions': ['search_long_hit3'],
                'metrics': {'search_long_hit3': 0.56, 'search_long_mrr': 0.514, 'qualification_coverage': 0.7069},
                'comparison': {'search_long_hit3': {'delta': -0.02}, 'search_long_mrr': {'delta': 0.014},
                               'qualification_coverage': {'delta': None}}}
        text = format_result({'version': 'a1', 'sources': ['training-courses'], 'accuracy_scorecard': card})
        self.assertIn('긴 문장 질의 3위 안: 56.0% (-2.0p)', text)
        self.assertIn('긴 문장 질의 MRR: 0.514 (+0.014)', text)
        self.assertIn('자격 수집 커버리지: 70.7%', text)
        self.assertIn('직전보다 떨어진 지표: search_long_hit3', text)
        self.assertIn('정확도 측정 실패(OSError)', format_result({'version': 'a1', 'accuracy_scorecard': {'error': 'OSError'}}))
        self.assertNotIn('정확도 점수표', format_result({'version': 'a1'}))

    def test_capacity_ui_rejects_other_version_and_missing_measurement(self):
        release = {'snapshot_capacity': self.capacity(version='other')}
        self.assertIsNone(capacity_for_version(release, 'a1'))
        self.assertIn('미측정', format_result({'version': 'a1', 'package': release}))
        self.assertIn('미측정', snapshot_capacity_message({'database_bytes': 'untrusted'}))
        self.assertIsNone(capacity_for_version({'snapshot_capacity': {}}, None))

    def test_reselected_version_restores_soft_warning_or_hard_block_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = DataBuilder(Path(tmp))
            folder = engine._version_dir('a1')
            folder.mkdir(parents=True)
            (folder / 'build.json').write_text('{"status":"ready"}')
            window = self.window_stub(3)
            window.engine = engine
            window.capacity_status = Mock()
            window.phase_states = {}
            window.phase_labels = {number: Mock() for number in range(1, 5)}
            window.update_overall = Mock()
            for status, release_status, completed in (
                    ('soft_cap_warning', 'package_ready', True),
                    ('hard_cap_exceeded', 'build_failed', False)):
                (folder / 'release.json').write_text(json.dumps({
                    'status': release_status, 'package_validated': completed,
                    'snapshot_capacity': self.capacity(status=status)}))
                window.restore_phase_states('a1')
                text = window.capacity_status.set.call_args.args[0]
                self.assertIn('경고' if completed else '차단', text)
                self.assertEqual(window.phase_states[3], 'done' if completed else 'pending')

    def window_stub(self, phase):
        window = BuilderWindow.__new__(BuilderWindow)
        window.root = Mock()
        window.busy = True
        window.closing = False
        window.active_phase = phase
        window.cancel_requested = threading.Event()
        window.events = queue.Queue()
        return window

    def test_close_requests_cooperative_cancel_and_unwinds_lock(self):
        window = self.window_stub(2)
        with patch('ncs_mcp.builder_desktop.messagebox.askyesno', return_value=True):
            window.close()
        window.root.withdraw.assert_called_once()
        with tempfile.TemporaryDirectory() as tmp:
            engine = DataBuilder(Path(tmp), progress=window.report_progress)
            with self.assertRaises(BuilderCancelled):
                with engine.exclusive():
                    engine.progress('next page')
            self.assertFalse((engine.state / 'operation.lock').exists())
        self.assertTrue(window.events.empty())

    def test_deployment_close_keeps_verification_running(self):
        window = self.window_stub(4)
        with patch('ncs_mcp.builder_desktop.messagebox.askyesno', return_value=True):
            window.close()
        self.assertFalse(window.cancel_requested.is_set())
        window.report_progress('verify production')
        self.assertEqual(window.events.get_nowait()[0], 'progress')

    def test_declining_close_keeps_window_and_work(self):
        window = self.window_stub(1)
        with patch('ncs_mcp.builder_desktop.messagebox.askyesno', return_value=False):
            window.close()
        self.assertFalse(window.cancel_requested.is_set())
        window.root.withdraw.assert_not_called()

    def test_copy_current_uses_guarded_builder_operation(self):
        with tempfile.TemporaryDirectory() as tmp:
            window = BuilderWindow.__new__(BuilderWindow)
            window.engine = Mock()
            window.engine.state = Path(tmp)
            (Path(tmp) / "deployed.json").write_text(
                '{"version":"deployed-version"}', encoding="utf-8"
            )
            window.start = Mock()

            window.copy_current()

            title, operation = window.start.call_args.args
            self.assertIn("코드 배포용 Builder 버전", title)
            self.assertEqual(
                window.start.call_args.kwargs, {"journal_phase": "copy_current"}
            )
            operation()
            window.engine.copy_current.assert_called_once_with()

    def test_copy_current_rejects_missing_deployed_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            window = BuilderWindow.__new__(BuilderWindow)
            window.engine = Mock()
            window.engine.state = Path(tmp)
            window.start = Mock()

            with patch("ncs_mcp.builder_desktop.messagebox.showerror") as showerror:
                window.copy_current()

            window.start.assert_not_called()
            showerror.assert_called_once()

    def test_non_phase_copy_result_persists_selected_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            window = BuilderWindow.__new__(BuilderWindow)
            window.root = Mock()
            window.events = queue.Queue()
            window.events.put(("result", {"version": "new-version"}))
            window.events.put(("done", None))
            window.busy = True
            window.closing = False
            window.active_phase = None
            window.active_journal = True
            window.started_at = None
            window.selected_version = "old-version"
            window.session = BuilderSession(Path(tmp))
            window.session.start("copy_current", "old-version")
            window.selection_label = Mock()
            window.deploy_selection = Mock()
            window.restore_phase_states = Mock()
            window.preview_text = Mock()
            window.bar = Mock()
            window.status = Mock()
            window.log = Mock()
            window._buttons = []
            window.reload_history = Mock()

            window.poll()

            restored = BuilderSession(Path(tmp))
            self.assertEqual(restored.data["selected_version"], "new-version")
            self.assertEqual(restored.data["attempts"][-1]["status"], "completed")
            self.assertEqual(restored.data["attempts"][-1]["phase"], "copy_current")

    def test_reopen_restores_completed_version_and_package_after_deploy_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = DataBuilder(Path(tmp))
            version = '20260909_123456_abcd'
            folder = engine._version_dir(version)
            folder.mkdir(parents=True)
            (folder / 'build.json').write_text(json.dumps(dict(version=version, kind='api', status='ready', source_delta={'counts':{}}, sources=['training-courses'])))
            (folder / 'release.json').write_text(json.dumps(dict(status='deploy_failed', package_validated=True)))
            journal = BuilderSession(engine.state)
            journal.start(3, version)
            journal.finish(version)
            journal.start(4, version)
            journal.fail('connection failed')
            root = tk.Tk()
            root.withdraw()
            try:
                with patch('ncs_mcp.builder_desktop.DataBuilder', return_value=engine):
                    window = BuilderWindow(root)
                self.assertEqual(window.selected_version, version)
                self.assertEqual(window.phase_states, {1:'done', 2:'done', 3:'done', 4:'pending'})
                self.assertIn('75%', window.overall_label.get())
                self.assertFalse(window.busy)
            finally:
                root.destroy()


class BuilderScorecardTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "reports" / "accuracy" / "a1" / "scorecard.json"
        self.path.parent.mkdir(parents=True)
        self.engine = Mock()
        self.engine.candidate.return_value = self.root / "ncs.db"
        self.result = {"version": "a1", "status": "ready"}
        self.enterContext(patch.object(builder_desktop, "PROJECT_ROOT", self.root))
        self.run = self.enterContext(patch.object(builder_desktop.subprocess, "run"))

    def test_scorecard_removes_stale_result_before_start_and_allows_worker_time(self):
        self.path.write_text('{"complete":true,"metrics":{"search_dev_hit3":1}}', encoding="utf-8")
        self.run.return_value.returncode = 0
        result = builder_desktop.with_accuracy_scorecard(self.engine, self.result)
        self.assertIs(result, self.result)
        self.assertEqual(result["status"], "ready")
        self.assertFalse(self.path.exists())
        self.assertGreater(self.run.call_args.kwargs["timeout"], 3600)
        self.assertIn("정확도 측정 실패", format_result(result))
        self.assertNotIn("100.0%", format_result(result))

    def test_scorecard_handles_exit_status_and_completeness_independently(self):
        for exit_code, complete, expected in (
            (0, True, "정확도 점수표"),
            (0, False, "정확도 측정: 일부만 측정됨"),
            (1, False, "정확도 측정: 일부만 측정됨"),
            (2, True, "정확도 측정 실패"),
        ):
            with self.subTest(exit_code=exit_code, complete=complete):
                def produce(command, **kwargs):
                    card = {"label": "a1", "complete": complete, "comparison": {}, "regressions": [],
                            "metrics": {"qualification_coverage": 0.75,
                                        "search_long_mrr": 0.514 if complete else None}}
                    self.path.write_text(json.dumps(card), encoding="utf-8")
                    return subprocess.CompletedProcess(command, exit_code)

                self.run.side_effect = produce
                result = builder_desktop.with_accuracy_scorecard(self.engine, self.result)
                summary = result["accuracy_scorecard"]
                self.assertEqual(summary["exit_code"], exit_code)
                self.assertIs(summary["complete"], complete and exit_code == 0)
                text = format_result(result)
                self.assertIn(expected, text)
                self.assertEqual(result["status"], "ready")
                if not complete:
                    self.assertIn("자격 수집 커버리지: 75.0%", text)
                    self.assertIn("긴 문장 질의 MRR: -", text)
                if complete and exit_code:
                    self.assertNotIn("75.0%", text)

    def test_scorecard_timeout_or_candidate_failure_keeps_successful_build(self):
        self.run.side_effect = subprocess.TimeoutExpired("scorecard", 4200)
        result = builder_desktop.with_accuracy_scorecard(self.engine, self.result)
        self.assertEqual(result["status"], "ready")
        self.assertIn("정확도 측정 실패(TimeoutExpired)", format_result(result))
        self.engine.candidate.side_effect = builder_desktop.BuilderError("candidate unavailable")
        result = builder_desktop.with_accuracy_scorecard(self.engine, self.result)
        self.assertEqual(result["status"], "ready")
        self.assertIn("정확도 측정 실패(BuilderError)", format_result(result))
        self.assertNotIn("candidate unavailable", format_result(result))
        self.assertEqual(self.run.call_count, 1)

    def test_scorecard_runs_after_excel_and_api_resume(self):
        for kind, phase in (("excel-validation", 1), ("api-collection", 2), ("api-validation", 2)):
            with self.subTest(kind=kind):
                window = BuilderWindow.__new__(BuilderWindow)
                window.selected_version = "a1"
                window.engine = Mock()
                window.engine.resume_kind.return_value = kind
                window.engine.resume.return_value = self.result
                window.start = Mock()
                window.resume_selected()
                self.assertEqual(window.start.call_args.kwargs["phase"], phase)
                operation = window.start.call_args.args[1]
                with patch.object(builder_desktop, "with_accuracy_scorecard") as measure:
                    self.assertIs(operation(), measure.return_value)
                    window.engine.resume.assert_called_once_with("a1")
                    measure.assert_called_once_with(window.engine, self.result, window.report_progress)

    def test_open_folder_uses_native_opener(self):
        window = BuilderWindow.__new__(BuilderWindow)
        for name, platform, opener in (("nt", "win32", None), ("posix", "darwin", "open"),
                                       ("posix", "linux", "xdg-open")):
            with (self.subTest(platform=platform), patch.object(builder_desktop, "os") as os_api,
                  patch.object(builder_desktop, "sys") as sys_api,
                  patch.object(builder_desktop.subprocess, "Popen") as popen):
                os_api.name = name
                sys_api.platform = platform
                window.open_folder(self.root)
                if opener is None:
                    os_api.startfile.assert_called_once_with(str(self.root))
                    popen.assert_not_called()
                else:
                    os_api.startfile.assert_not_called()
                    popen.assert_called_once_with([opener, str(self.root)])
