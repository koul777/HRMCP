"""Bounded, sequential local Codex work, independent review, and fail-closed commits.

Config is frozen before launch. STOP stops the next step and terminates the active
process tree. A stale lock is deliberately not removed automatically. No push,
deployment, API collection, or database writer is provided by this controller.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

SCHEMA = "ncs_overnight_config_v1"
CHECKLIST = {
    "quality_and_applicable_guardrails",
    "staged_source_matches_measured_candidate",
    "tests_lint_and_deploy_source_parity",
    "harness_configs_dependencies_and_patch_manifest",
    "retest_budget_and_all_trial_disclosure",
    "source_only_commit_and_push_scope",
}
GIT_FLAGS = ["-c", "filter.lfs.clean=cat", "-c", "filter.lfs.smudge=cat",
             "-c", "filter.lfs.process=", "-c", "filter.lfs.required=false"]


def utcnow() -> datetime:
    return datetime.now(UTC)


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Timestamp needs a timezone")
    return result.astimezone(UTC)


def checkpoint_delay(started: datetime, boundary_seconds: float, now: datetime) -> float:
    """Wait for the boundary selected before work, never skip an overdue hour."""
    return max(0, (started + timedelta(seconds=boundary_seconds) - now).total_seconds())


def read_json(path: Path) -> Any:
    def invalid(value):
        raise ValueError(f"Nonfinite JSON: {value}")
    return json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=invalid)


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def sha_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_record(root: Path) -> dict[str, Any]:
    files = {p.relative_to(root).as_posix(): sha_file(p) for p in sorted(root.rglob("*.py"))}
    return {"root": str(root.resolve()), "files": files,
            "sha256": hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()}


def allowed_source(name: str) -> bool:
    if "\\" in name or ":" in name:
        return False
    parts = PurePosixPath(name).parts
    protected = ("quality_gates", "performance_kpi", "benchmark_ncs", "run_ncs_overnight", "kpi_guardrail")
    if any(token in name for token in protected) or PurePosixPath(name).as_posix() != name:
        return False
    if not parts or any(part in (".", "..") for part in parts) or name.startswith("/"):
        return False
    return name.endswith(".py") and (name.startswith("src/ncs_mcp/") or
           name.startswith("deploy/vercel_mcp_app/src/ncs_mcp/") or name.startswith("tests/"))


def within(root: Path, value: str | Path) -> Path:
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Path escapes allowed directory: {value}")
    return path


class SessionLock:
    def __init__(self, path: Path):
        self.path = path
        self.fd: int | None = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(self.fd, json.dumps({"pid": os.getpid(), "created_at": utcnow().isoformat()}).encode())
        return self

    def __exit__(self, *_):
        if self.fd is not None:
            os.close(self.fd)
            self.path.unlink()


class WindowsJob:
    """Kill-on-close job; assignment failure prevents the phase from proceeding."""
    def __init__(self, process: subprocess.Popen):
        from ctypes import wintypes as wt

        class Basic(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                        ("flags", wt.DWORD), ("min_ws", ctypes.c_size_t), ("max_ws", ctypes.c_size_t),
                        ("active", wt.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", wt.DWORD), ("scheduling", wt.DWORD)]

        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]

        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", IO), ("process_memory", ctypes.c_size_t),
                        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                        ("peak_job", ctypes.c_size_t)]

        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wt.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        self.kernel.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
        self.kernel.CloseHandle.argtypes = [wt.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        limits = Extended()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not self.kernel.SetInformationJobObject(
                self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)) or not self.kernel.AssignProcessToJobObject(
                self.handle, wt.HANDLE(int(process._handle))):
            self.close()
            raise OSError(ctypes.get_last_error(), "Cannot contain phase in Windows Job Object")
        # Popen was created suspended. Resume its sole primary thread only after
        # containment, so even an immediately spawned descendant inherits the job.
        class ThreadEntry(ctypes.Structure):
            _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("thread_id", wt.DWORD),
                        ("owner_pid", wt.DWORD), ("base_priority", wt.LONG),
                        ("delta_priority", wt.LONG), ("flags", wt.DWORD)]
        self.kernel.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
        self.kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
        self.kernel.Thread32First.argtypes = [wt.HANDLE, ctypes.POINTER(ThreadEntry)]
        self.kernel.Thread32Next.argtypes = [wt.HANDLE, ctypes.POINTER(ThreadEntry)]
        self.kernel.OpenThread.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        self.kernel.OpenThread.restype = wt.HANDLE
        self.kernel.ResumeThread.argtypes = [wt.HANDLE]
        self.kernel.ResumeThread.restype = wt.DWORD
        snapshot = self.kernel.CreateToolhelp32Snapshot(4, 0)
        resumed = 0
        try:
            entry = ThreadEntry()
            entry.size = ctypes.sizeof(entry)
            found = self.kernel.Thread32First(snapshot, ctypes.byref(entry))
            while found:
                if entry.owner_pid == process.pid:
                    thread = self.kernel.OpenThread(2, False, entry.thread_id)
                    if thread:
                        try:
                            if self.kernel.ResumeThread(thread) != 0xFFFFFFFF:
                                resumed += 1
                        finally:
                            self.kernel.CloseHandle(thread)
                found = self.kernel.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            self.kernel.CloseHandle(snapshot)
        if resumed != 1:
            self.close()
            raise OSError("Could not resume exactly one contained primary thread")

    def close(self):
        if self.handle:
            self.kernel.TerminateJobObject(self.handle, 1)
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class Controller:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        if config.get("schema", SCHEMA) != SCHEMA:
            raise ValueError("Unsupported config schema")
        self.workspace = Path(config["workspace"]).resolve()
        self.session = Path(config["session_dir"]).resolve()
        self.trusted = Path(config.get("trusted_workspace", self.workspace)).resolve()
        self.python = config.get("python_executable", sys.executable)
        self.codex = config["codex_executable"]
        self.interval = float(config.get("interval_seconds", 3600))
        hours = float(config.get("duration_hours", 7))
        if not math.isfinite(hours) or not 0 < hours <= 7 or not math.isfinite(self.interval) or not 60 <= self.interval <= 3600:
            raise ValueError("Duration must be <=7 hours and interval 60..3600 seconds")
        self.started = timestamp(config["started_at_utc"]) if config.get("started_at_utc") else utcnow()
        self.deadline = timestamp(config["deadline_utc"]) if config.get("deadline_utc") else self.started + timedelta(hours=hours)
        if self.deadline <= self.started or (self.deadline - self.started).total_seconds() > hours * 3600 + 1:
            raise ValueError("Deadline exceeds authorized duration")
        self.monotonic_deadline = time.monotonic() + max(0, (self.deadline - utcnow()).total_seconds())
        self.reserve = float(config.get("handoff_reserve_seconds", 3600))
        if not math.isfinite(self.reserve) or self.reserve < 0:
            raise ValueError("Invalid handoff reserve")
        self.roles = {role["name"]: dict(role) for role in config["roles"]}
        if len(self.roles) != len(config["roles"]) or not self.roles.keys() <= {"engineer", "reviewer", "recorder"}:
            raise ValueError("Role names must be unique engineer/reviewer/recorder")
        if not {"engineer", "reviewer"} <= self.roles.keys():
            raise ValueError("Engineer and reviewer roles required")
        self.prompts = {}
        for name, role in self.roles.items():
            if not isinstance(role.get("model"), str) or not role["model"] or role.get("reasoning_effort", "high") not in (
                    "low", "medium", "high", "xhigh", "max", "ultra"):
                raise ValueError("Invalid role model/reasoning effort")
            self.prompts[name] = Path(role["prompt_path"]).read_text(encoding="utf-8-sig")
        self.baseline_source = Path(config.get("baseline_source", self.trusted / "src")).resolve()
        self.db_path = Path(config["db_path"]).resolve() if config.get("db_path") else None
        self.state: dict[str, Any] = {"schema": "ncs_overnight_status_v1", "pid": os.getpid(),
            "started_at_utc": self.started.isoformat(), "deadline_utc": self.deadline.isoformat(),
            "controller_started_at_utc": utcnow().isoformat(), "status": "starting", "cycles": [],
            "commits": [], "kpi_objective_complete": False}
        self.trusted_hashes: dict[str, str] = {}
        self.baseline_manifest: dict[str, Any] | None = None
        self.db_identity: dict[str, Any] | None = None
        self.frozen_cases: dict[str, str] | None = None
        self.trials: list[dict[str, Any]] = []
        self.ledger_hash: str | None = None
        self.heartbeat_enabled = True
        self.initial_head = config.get("initial_head")

    def remaining(self) -> float:
        return max(0, min((self.deadline - utcnow()).total_seconds(), self.monotonic_deadline - time.monotonic()))

    def stopped(self) -> bool:
        return (self.session / "STOP").exists() or self.remaining() <= 0

    def heartbeat(self) -> None:
        if not self.heartbeat_enabled:
            return
        self.state["updated_at_utc"] = utcnow().isoformat()
        self.state["remaining_seconds"] = round(self.remaining(), 3)
        atomic_json(self.session / "status.json", self.state)
        atomic_json(self.session / "heartbeat.json", {key: self.state[key] for key in
                    ("pid", "status", "updated_at_utc", "remaining_seconds", "deadline_utc")})

    def run_process(self, argv: list[str], prefix: Path, budget: float, *, prompt: str | None = None) -> dict[str, Any]:
        timeout = min(max(0, budget), self.remaining())
        record: dict[str, Any] = {"argv": argv, "started_at": utcnow().isoformat(), "timeout_seconds": timeout,
                                 "returncode": None, "timed_out": False, "stopped": False}
        prefix.parent.mkdir(parents=True, exist_ok=True)
        if timeout <= 0 or self.stopped():
            record["stopped"] = True
            record["finished_at"] = utcnow().isoformat()
            atomic_json(prefix.with_suffix(".process.json"), record)
            return record
        env = {**os.environ, "NCS_MCP_READ_ONLY": "1", "NCS_MCP_ENABLE_OPERATOR_TOOLS": "0",
               "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1",
               "PYTHONPATH": str(self.workspace / "src")}
        if self.db_path:
            env["NCS_DB_PATH"] = str(self.db_path)
        until = time.monotonic() + timeout
        job = None
        process = None
        with prefix.with_suffix(".stdout.log").open("wb") as stdout, prefix.with_suffix(".stderr.log").open("wb") as stderr:
            try:
                process = subprocess.Popen(argv, cwd=self.workspace, shell=False, stdin=subprocess.PIPE if prompt else subprocess.DEVNULL,
                    stdout=stdout, stderr=stderr, env=env,
                    creationflags=(subprocess.CREATE_NO_WINDOW | 4) if os.name == "nt" else 0, start_new_session=os.name != "nt")
                record["pid"] = process.pid
                if os.name == "nt":
                    job = WindowsJob(process)
                if prompt:
                    process.stdin.write(prompt.encode("utf-8"))
                    process.stdin.close()
                while process.poll() is None:
                    self.heartbeat()
                    if self.stopped() or time.monotonic() >= until:
                        record["stopped"] = self.stopped()
                        record["timed_out"] = not record["stopped"]
                        break
                    time.sleep(min(2, max(0.01, until - time.monotonic()), self.remaining()))
            except Exception as exc:
                record["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                if job:
                    job.close()  # Also disposes lingering descendants after a successful parent exit.
                elif process and os.name != "nt":
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                elif process and process.poll() is None:
                    process.kill()
                if process:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=5)
                    record["returncode"] = process.poll()
        record["finished_at"] = utcnow().isoformat()
        atomic_json(prefix.with_suffix(".process.json"), record)
        return record

    def git(self, *args: str) -> bytes:
        result = subprocess.run(["git", *GIT_FLAGS, "-C", str(self.workspace), *args],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=min(20, max(1, self.remaining())),
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return result.stdout

    def changed_paths(self) -> set[str]:
        tracked = self.git("diff", "--name-only", "-z", "HEAD", "--", ".", ":(exclude)data/**")
        others = self.git("ls-files", "--others", "--exclude-standard", "-z", "--", ".", ":(exclude)data/**")
        return {p.decode("utf-8") for p in (tracked + others).split(b"\0") if p}

    def staged_source_record(self, name: str) -> dict[str, str]:
        """Record Git storage bytes and the checkout bytes actually benchmarked.

        Text attributes/core.autocrlf can legitimately store LF while the measured
        Windows checkout uses CRLF. Applying Git's checkout filters to the staged
        blob preserves that distinction without changing repository configuration.
        """
        blob = self.git("show", ":" + name)
        checkout = self.git("cat-file", "--filters", "--path=" + name, ":" + name)
        return {"blob_sha256": hashlib.sha256(blob).hexdigest(),
                "checkout_sha256": hashlib.sha256(checkout).hexdigest()}

    def frozen_hashes(self) -> dict[str, str]:
        names = ["scripts/review_ncs_performance_kpi.py", "scripts/benchmark_ncs_code_ab.py",
                 "scripts/ncs_harness.py", "docs/ncs_kpi_guardrails.v1.json", "docs/NCS_KPI_GUARDRAILS.md"]
        return {name: sha_file(self.trusted / name) for name in names}

    def role(self, name: str, cycle: int, directory: Path, budget: float, *, final: bool = False) -> dict[str, Any]:
        role = self.roles[name]
        prompt = self.prompts[name]
        prompt += (f"\nController context: cycle={cycle}; UTC deadline={self.deadline.isoformat()}; "
                   f"phase budget={int(budget)} seconds; workspace={self.workspace}; evidence directory={directory}; "
                   f"baseline_source={self.baseline_source}; DB={self.db_path}.\n"
                   "Never commit, stage, push, deploy, mutate DB/raw data or trusted KPI/evaluation harnesses. "
                   "Only the controller may stage/commit. Stop before the phase budget. "
                   "Consult prior cycle evidence and continue useful work; do not repeat a benchmark when candidate is unchanged. "
                   "If no useful work remains, last message may be JSON with work_remaining=false and concrete evidence.\n")
        if name == "engineer":
            prompt += ("Commit companion evidence contract (generate only from actual observed checks): one JSON per checklist ID, "
                "schema=ncs_overnight_companion_evidence_v1, id, status=pass, candidate_sha256 and baseline_sha256 "
                "matching benchmark source aggregates, with check evidence. quality_and_applicable_guardrails additionally "
                "needs guardrails=[{id:G01..G10,status:pass|not_applicable,rationale,evidence:[paths]}], all ten explicitly "
                "accounted for. Unknown or unmeasured is hold, never fabricate pass. Reviewer references these files by SHA256.\n")
        if final:
            prompt += "FINAL HANDOFF PERIOD: validation and evidence/handoff only. Do not make new source changes.\n"
        if name == "reviewer":
            prompt += ("Last message MUST be one strict JSON object (no markdown): schema=ncs_overnight_commit_review_v1, "
                f"cycle={cycle}, generated_at=timezone-aware ISO timestamp, decision=hold|commit, reason. "
                "For commit also benchmark_path, plan_path (absolute existing evidence paths in this session), "
                "approved_files=[{path:repo-relative path,sha256}], companion_checklist=[{id,status:pass,evidence:[{path,sha256}]}]. "
                f"Exactly these companion IDs are required: {sorted(CHECKLIST)}. Unknown/missing is hold. "
                "Use evidence paths already produced by engineer; read-only review cannot create files. "
                "Review generated_at must be within this cycle; plan/benchmark may carry over within this session, "
                "provided current candidate/baseline/DB hashes still match exactly. Frozen plan precedes benchmark. "
                "Disclose all trials including rejected measurements; at most 14 initial pairs and one planned 30-pair retest.\n")
        output = directory / f"{name}.last.txt"
        argv = [str(self.codex), "exec", "--ignore-user-config", "--model", role["model"], "--config", "agents.enabled=false", "--config",
                f'model_reasoning_effort="{role.get("reasoning_effort", "high")}"', "--config", 'approval_policy="never"',
                "--sandbox", "workspace-write" if name == "engineer" else "read-only", "--json",
                "--output-last-message", str(output)]
        if self.config.get("windows_sandbox"):
            if self.config["windows_sandbox"] not in ("unelevated", "elevated"):
                raise ValueError("Unknown Windows sandbox mode")
            argv += ["--config", f'windows.sandbox="{self.config["windows_sandbox"]}"']
        if name == "engineer":
            argv += ["--add-dir", str(self.session)]
        argv += ["-"]
        return self.run_process(argv, directory / name, budget, prompt=prompt)

    def capture_trials(self) -> list[dict[str, Any]]:
        path = self.session / "trial_ledger.json"
        if self.ledger_hash and (not path.exists() or sha_file(path) != self.ledger_hash):
            raise ValueError("Controller trial ledger was altered")
        entries = self.trials
        for entry in entries:
            if not Path(entry["snapshot"]).exists() or sha_file(Path(entry["snapshot"])) != entry["sha256"]:
                raise ValueError("Archived trial evidence was altered/deleted")
        # Observe every recognizable benchmark, not just the reviewer's chosen winner.
        for candidate in sorted((self.session / "cycles").rglob("*.json")):
            try:
                item = read_json(candidate)
                if not isinstance(item, dict) or not {"runs_per_case", "source_before", "records"} <= item.keys():
                    continue
                digest = sha_file(candidate)
                if not any(entry["sha256"] == digest for entry in entries):
                    snapshot = self.session / "trial_snapshots" / (digest + ".json")
                    snapshot.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(candidate, snapshot)
                    entries.append({"path": str(candidate), "snapshot": str(snapshot), "sha256": digest, "observed_at": utcnow().isoformat(),
                        "candidate": item.get("source_before", {}).get("candidate", {}).get("sha256"),
                        "baseline": item.get("source_before", {}).get("baseline", {}).get("sha256"),
                        "cases": item.get("cases_sha256"), "runs": item.get("runs_per_case"),
                        "started_at": item.get("started_at"), "finished_at": item.get("finished_at")})
            except (OSError, ValueError, AttributeError):
                continue
        atomic_json(path, entries)  # Never clear rejected trials.
        self.ledger_hash = sha_file(path)
        return entries

    def ledger(self, selected: Path, benchmark: dict[str, Any]) -> None:
        entries = self.capture_trials()
        key = benchmark["source_before"]
        relevant = [e for e in entries if e["candidate"] == key["candidate"]["sha256"] and
                    e["baseline"] == key["baseline"]["sha256"] and e["cases"] == benchmark["cases_sha256"]]
        initial = [e for e in relevant if e["runs"] == 14]
        retests = [e for e in relevant if e["runs"] == 30]
        if len(initial) != 1 or len(retests) > 1 or len(initial) + len(retests) != len(relevant):
            raise ValueError("Trial ledger requires one initial14 and at most one retest30, with no other trials")
        if retests and timestamp(initial[0]["finished_at"]) > timestamp(retests[0]["started_at"]):
            raise ValueError("Retest precedes initial completion")
        if benchmark["runs_per_case"] == 14 and retests:
            raise ValueError("Cannot select initial result after observing retest")
        if not any(e["sha256"] == sha_file(selected) for e in relevant):
            raise ValueError("Selected benchmark not in permanent ledger")

    def gate(self, review: dict[str, Any], cycle: int, cycle_started: datetime, directory: Path,
             budget: float) -> dict[str, Any]:
        result: dict[str, Any] = {"schema": "ncs_overnight_commit_gate_v1", "decision": "hold", "commit_performed": False}
        until = time.monotonic() + min(budget, self.remaining())
        try:
            if review.get("schema") != "ncs_overnight_commit_review_v1" or review.get("cycle") != cycle:
                raise ValueError("Unknown review schema or cycle")
            if not cycle_started <= timestamp(review["generated_at"]) <= utcnow() + timedelta(seconds=5):
                raise ValueError("Stale/future review")
            if review.get("decision") != "commit":
                raise ValueError("Reviewer holds: " + str(review.get("reason", "no reason")))
            if self.stopped() or self.remaining() <= self.reserve:
                raise ValueError("Deadline/STOP/final handoff period")
            if self.frozen_hashes() != self.trusted_hashes:
                raise ValueError("Trusted KPI/harness changed")
            if self.git("rev-parse", "HEAD").decode().strip() != self.initial_head:
                raise ValueError("Unauthorized HEAD change")
            if self.git("diff", "--cached", "--name-only", "-z"):
                raise ValueError("Preexisting index; no staging permitted")
            rows = review.get("approved_files", [])
            approved = {row["path"]: row["sha256"] for row in rows}
            if not approved or len(approved) != len(rows) or set(approved) != self.changed_paths():
                raise ValueError("Approved files must exactly match all candidate changes")
            for name, digest in approved.items():
                path = within(self.workspace, name)
                if not allowed_source(name) or not path.is_file() or path.is_symlink() or sha_file(path) != digest:
                    raise ValueError("Unsafe/missing/changed approved source: " + name)
            benchmark_path = within(self.session, review["benchmark_path"])
            plan_path = within(self.session, review["plan_path"])
            benchmark = read_json(benchmark_path)
            plan = read_json(plan_path)
            case_path = Path(plan["primary_cases"])
            case_path = (case_path if case_path.is_absolute() else plan_path.parent / case_path).resolve()
            if self.frozen_cases != {"path": str(case_path), "sha256": sha_file(case_path)}:
                raise ValueError("Plan cases differ from session-frozen performance fixture")
            if self.config.get("primary_workload") and plan.get("primary_metric", {}).get("workload") != self.config["primary_workload"]:
                raise ValueError("Primary workload differs from session contract")
            if not self.started <= timestamp(benchmark["started_at"]) <= timestamp(benchmark["finished_at"]) <= utcnow():
                raise ValueError("Benchmark not from this session")
            if not self.started <= timestamp(plan["frozen_at"]) <= timestamp(benchmark["started_at"]):
                raise ValueError("Frozen plan not from this session")
            current = source_record(self.workspace / "src")
            baseline = source_record(self.baseline_source)
            if baseline != self.baseline_manifest:
                raise ValueError("Baseline changed without a verified controller commit")
            if benchmark["source_before"]["candidate"] != current or benchmark["source_after"]["candidate"] != current:
                raise ValueError("Measured candidate differs from current source")
            if benchmark["source_before"]["baseline"] != baseline or benchmark["source_after"]["baseline"] != baseline:
                raise ValueError("Measured baseline differs from committed baseline")
            if not self.db_path:
                raise ValueError("No frozen DB path configured")
            db = benchmark["database"]
            candidate_db = benchmark["candidate_database"]
            if Path(db["path"]).resolve() != self.db_path or Path(candidate_db["path"]).resolve() != self.db_path:
                raise ValueError("Wrong database path")
            if self.db_path.stat().st_size != db["bytes"] or sha_file(self.db_path) != db["sha256_before"]:
                raise ValueError("Current DB identity differs from measured DB")
            if self.db_identity != {"bytes": db["bytes"], "sha256": db["sha256_before"]}:
                raise ValueError("DB identity changed since session start")
            self.ledger(benchmark_path, benchmark)
            if benchmark["runs_per_case"] == 30:
                initial = next(entry for entry in self.trials if entry["runs"] == 14 and
                    entry["candidate"] == current["sha256"] and entry["baseline"] == baseline["sha256"] and
                    entry["cases"] == benchmark["cases_sha256"])
                initial_out = directory / "controller_initial_trial_kpi.json"
                initial_run = self.run_process([str(self.python), str(self.trusted / "scripts/review_ncs_performance_kpi.py"),
                    "--benchmark", initial["snapshot"], "--plan", str(plan_path), "--out", str(initial_out)],
                    directory / "initial_metric", until - time.monotonic())
                if initial_run["returncode"] != 0 or initial_run["timed_out"] or initial_run["stopped"]:
                    raise ValueError("Initial trial companion validation failed")
                initial_review = read_json(initial_out)
                if initial_review.get("validation_ok") is not True or initial_review.get("measurement_phase") != "initial":
                    raise ValueError("Retest has no valid initial14 companion evidence")
                # A successful first trial cannot be rerun merely to improve its number.
                if initial_review.get("technical_performance_eligible") is True:
                    raise ValueError("Retest is not allowed after an already eligible initial trial")
            checklist = review.get("companion_checklist", [])
            if len(checklist) != len(CHECKLIST) or {item["id"] for item in checklist} != CHECKLIST:
                raise ValueError("Missing companion checklist")
            for item in checklist:
                if item.get("status") != "pass" or not item.get("evidence"):
                    raise ValueError("Unknown/failing companion check")
                matched = False
                for evidence in item["evidence"]:
                    path = within(self.session, evidence["path"])
                    if not path.is_file() or not path.stat().st_size or sha_file(path) != evidence["sha256"]:
                        raise ValueError("Missing/changed companion evidence")
                    proof = read_json(path)
                    if (isinstance(proof, dict) and proof.get("schema") == "ncs_overnight_companion_evidence_v1"
                            and proof.get("id") == item["id"] and proof.get("candidate_sha256") == current["sha256"]
                            and proof.get("baseline_sha256") == baseline["sha256"] and proof.get("status") == "pass"):
                        if item["id"] == "quality_and_applicable_guardrails":
                            guards = proof.get("guardrails", [])
                            if len(guards) != 10 or {g.get("id") for g in guards} != {f"G{i:02d}" for i in range(1, 11)}:
                                continue
                            if any(g.get("status") not in ("pass", "not_applicable") or not g.get("rationale") or not g.get("evidence") for g in guards):
                                continue
                        matched = True
                if not matched:
                    raise ValueError("Companion evidence has no matching candidate-bound proof schema")
            metric_path = directory / "controller_kpi.json"
            metric = self.run_process([str(self.python), str(self.trusted / "scripts/review_ncs_performance_kpi.py"),
                "--benchmark", str(benchmark_path), "--plan", str(plan_path), "--out", str(metric_path),
                "--require-improvement"], directory / "metric", until - time.monotonic())
            if metric["returncode"] != 0 or metric["timed_out"] or metric["stopped"] or metric.get("error"):
                raise ValueError("Trusted KPI recomputation failed")
            metrics = read_json(metric_path)
            if metrics.get("validation_ok") is not True or metrics.get("technical_performance_eligible") is not True:
                raise ValueError("KPI improvement not established")
            # Harness is trusted/frozen; candidate copy must be identical before executing it.
            for name in ("scripts/ncs_harness.py", "scripts/benchmark_ncs_code_ab.py", "scripts/review_ncs_performance_kpi.py"):
                if sha_file(self.workspace / name) != self.trusted_hashes[name]:
                    raise ValueError("Candidate evaluation harness changed")
            checks = []
            for name, argv in [("tests", [str(self.python), "-m", "unittest", "discover", "-s", "tests", "-v"]),
                               ("lint", [str(self.python), str(self.workspace / "scripts/ncs_harness.py"), "lint"])]:
                record = self.run_process(argv, directory / ("validation_" + name), until - time.monotonic())
                checks.append(record)
                if record["returncode"] != 0 or record["timed_out"] or record["stopped"] or record.get("error"):
                    raise ValueError("Actual tests/lint failed or incomplete")
            lint = json.loads((directory / "validation_lint.stdout.log").read_text(encoding="utf-8-sig"))
            if lint.get("ok") is not True or lint.get("errors") != 0:
                raise ValueError("Lint did not report zero errors")
            stderr = (directory / "validation_tests.stderr.log").read_text(encoding="utf-8", errors="replace")
            if not re.search(r"(?m)^OK(?: \(skipped=[0-9]+\))?\s*$", stderr) or not re.search(r"\bRan [1-9][0-9]* tests? in ", stderr):
                raise ValueError("Tests have no actual positive-count success evidence")
            atomic_json(directory / "validation.json", {"candidate": current, "checks": checks})
            if source_record(self.workspace / "src") != current or self.frozen_hashes() != self.trusted_hashes:
                raise ValueError("Source/harness changed during validation")
            if self.db_path.stat().st_size != self.db_identity["bytes"] or sha_file(self.db_path) != self.db_identity["sha256"]:
                raise ValueError("DB changed during candidate validation")
            for name, digest in approved.items():
                if sha_file(within(self.workspace, name)) != digest:
                    raise ValueError("Approved file changed during validation")
            if self.changed_paths() != set(approved) or self.git("diff", "--cached", "--name-only", "-z"):
                raise ValueError("Candidate/index changed during validation")
            if self.stopped() or self.remaining() <= self.reserve or time.monotonic() >= until:
                raise ValueError("Commit deadline reached")
            self.git("add", "--", *sorted(approved))
            staged = {name.decode() for name in self.git("diff", "--cached", "--name-only", "-z").split(b"\0") if name}
            if staged != set(approved):
                raise ValueError("Staged source path mismatch; index preserved for inspection")
            result["staged_files"] = {}
            for name, digest in approved.items():
                staged_record = self.staged_source_record(name)
                result["staged_files"][name] = {**staged_record, "measured_checkout_sha256": digest}
                if digest not in (staged_record["blob_sha256"], staged_record["checkout_sha256"]):
                    raise ValueError("Staged source content mismatch; index preserved")
            self.git("commit", "-m",
                     f"perf: measured NCS improvement (overnight cycle {cycle})")
            result["commit_performed"] = True
            self.initial_head = self.git("rev-parse", "HEAD").decode().strip()
            result["commit"] = self.initial_head
            result["commit_state"] = "performed_baseline_pending"
            result["generated_at"] = utcnow().isoformat()
            atomic_json(directory / "gate.json", result)
            snapshot = self.session / "baselines" / self.initial_head / "src"
            shutil.copytree(self.workspace / "src", snapshot, ignore=shutil.ignore_patterns("__pycache__"))
            self.baseline_source = snapshot
            self.baseline_manifest = source_record(snapshot)
            result.update({"decision": "commit", "commit_performed": True, "commit": self.initial_head,
                           "commit_state": "verified", "approved_files": approved, "baseline_source": str(snapshot)})
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
            result["reason"] = f"{type(exc).__name__}: {exc}"
        result["generated_at"] = utcnow().isoformat()
        atomic_json(directory / "gate.json", result)
        return result

    def run(self, dry_run: bool = False) -> int:
        self.session.mkdir(parents=True, exist_ok=True)
        if dry_run:
            print(json.dumps({"schema": SCHEMA, "workspace": str(self.workspace), "session_dir": str(self.session),
                "deadline_utc": self.deadline.isoformat(), "remaining_seconds": self.remaining(),
                "roles": list(self.roles), "db_writes": False, "push": False, "dry_run": True}))
            return 0
        with SessionLock(self.session / "controller.lock"):
            previous = self.session / "status.json"
            if previous.exists():
                raise ValueError("Session already started; create a new authorized manifest instead of resetting time/ledger")
            self.trusted_hashes = self.frozen_hashes()
            self.baseline_manifest = source_record(self.baseline_source)
            if self.config.get("frozen_cases_path"):
                cases = Path(self.config["frozen_cases_path"]).resolve()
                self.frozen_cases = {"path": str(cases), "sha256": sha_file(cases)}
                if self.config.get("frozen_cases_sha256", self.frozen_cases["sha256"]) != self.frozen_cases["sha256"]:
                    raise ValueError("Frozen fixture hash differs from authorized config")
            if self.db_path:
                self.db_identity = {"bytes": self.db_path.stat().st_size, "sha256": sha_file(self.db_path)}
            observed_head = self.git("rev-parse", "HEAD").decode().strip()
            if self.initial_head and self.initial_head != observed_head:
                raise ValueError("Initial HEAD mismatch")
            self.initial_head = observed_head
            if self.git("diff", "--cached", "--name-only", "-z"):
                raise ValueError("Preexisting index")
            if self.changed_paths():
                raise ValueError("Initial candidate workspace must be clean")
            self.state.update({"trusted_hashes": self.trusted_hashes, "initial_head": self.initial_head,
                               "baseline_source": str(self.baseline_source), "baseline_manifest": self.baseline_manifest,
                               "database_identity": self.db_identity, "status": "running"})
            inhibitor = None
            if os.name == "nt":
                inhibitor = ctypes.WinDLL("kernel32", use_last_error=True).SetThreadExecutionState
                inhibitor.argtypes = [ctypes.c_uint]
                inhibitor.restype = ctypes.c_uint
                ok = bool(inhibitor(0x80000001))  # Continuous + system required; display may sleep.
                self.state["sleep_inhibitor"] = {"requested": True, "active": ok,
                    "warning": None if ok else "Local sleep may pause observed work; deadline remains fixed"}
            else:
                self.state["sleep_inhibitor"] = {"requested": False, "active": False}
            self.heartbeat()
            cycle = 0
            consecutive_failures = 0
            try:
                while not self.stopped():
                    cycle += 1
                    started = utcnow()
                    start_clock = time.monotonic()
                    directory = self.session / "cycles" / f"{cycle:03d}"
                    directory.mkdir(parents=True)
                    final = self.remaining() <= self.reserve
                    # Leave the hourly boundary for review/record, even if work overruns.
                    slice_seconds = min(self.interval, self.remaining())
                    elapsed_session = max(0, (utcnow() - self.started).total_seconds())
                    anchored_boundary = (math.floor(elapsed_session / self.interval) + 1) * self.interval
                    slice_seconds = min(slice_seconds, max(1, anchored_boundary - elapsed_session))
                    if self.state.get("last_review_at"):
                        due = timestamp(self.state["last_review_at"]) + timedelta(seconds=self.interval)
                        slice_seconds = min(slice_seconds, max(1, (due - utcnow()).total_seconds()))
                    work_budget = min(2400, max(0, slice_seconds - min(960, slice_seconds * .3)))
                    if final:
                        work_budget = min(work_budget, 900)
                    else:
                        work_budget = min(work_budget, max(0, self.remaining() - self.reserve))
                    entry: dict[str, Any] = {"cycle": cycle, "started_at": started.isoformat(), "final_handoff": final}
                    self.state["cycles"].append(entry)
                    self.state["phase"] = "engineer"
                    entry["engineer"] = self.role("engineer", cycle, directory, work_budget, final=final)
                    self.capture_trials()
                    entry["engineer_continuations"] = []
                    if not final:
                        for continuation in (2, 3):
                            remaining_work = work_budget - (time.monotonic() - start_clock)
                            last = entry["engineer_continuations"][-1] if entry["engineer_continuations"] else entry["engineer"]
                            if remaining_work < 60 or self.stopped() or last.get("returncode") != 0 or last.get("timed_out"):
                                break
                            output = (directory / "engineer.last.txt") if continuation == 2 else directory / "engineer-02/engineer.last.txt"
                            try:
                                if read_json(output).get("work_remaining") is False:
                                    break
                            except (OSError, ValueError, AttributeError):
                                pass
                            extra = directory / f"engineer-{continuation:02d}"
                            extra.mkdir()
                            self.state["phase"] = f"engineer_continuation_{continuation}"
                            entry["engineer_continuations"].append(self.role("engineer", cycle, extra, remaining_work))
                            self.capture_trials()
                    if self.stopped():
                        break
                    self.state["phase"] = "reviewer"
                    review_budget = min(900, max(0, slice_seconds - (time.monotonic() - start_clock) - min(60, slice_seconds * .05)))
                    entry["reviewer"] = self.role("reviewer", cycle, directory, review_budget, final=final)
                    self.capture_trials()
                    try:
                        review = read_json(directory / "reviewer.last.txt")
                    except (OSError, ValueError) as exc:
                        review = {"decision": "hold", "reason": f"Invalid reviewer output: {exc}"}
                    atomic_json(directory / "commit_review.json", review)
                    self.state["phase"] = "commit_gate"
                    gate_budget = max(0, slice_seconds - (time.monotonic() - start_clock) - 60)
                    phase_failed = any(entry[name].get("returncode") != 0 or entry[name].get("timed_out") or
                        entry[name].get("stopped") or entry[name].get("error") for name in ("engineer", "reviewer"))
                    phase_failed = phase_failed or any(p.get("returncode") != 0 or p.get("timed_out") or p.get("stopped") or p.get("error")
                                                      for p in entry["engineer_continuations"])
                    if phase_failed:
                        entry["gate"] = {"decision": "hold", "commit_performed": False,
                                         "reason": "Engineer/reviewer phase failed or was incomplete"}
                        atomic_json(directory / "gate.json", entry["gate"])
                    elif review.get("decision") != "commit":
                        entry["gate"] = self.gate(review, cycle, started, directory, gate_budget)
                    else:
                        # Hashing a large DB and bootstrapping are themselves bounded
                        # inside a contained subprocess, not just their child commands.
                        gate_state = directory / "gate_input.json"
                        atomic_json(gate_state, {"config": {**self.config,
                            "started_at_utc": self.started.isoformat(), "deadline_utc": self.deadline.isoformat()},
                            "review": review, "cycle": cycle, "cycle_started": started.isoformat(),
                            "budget": gate_budget, "trusted_hashes": self.trusted_hashes,
                            "baseline_manifest": self.baseline_manifest, "baseline_source": str(self.baseline_source),
                            "initial_head": self.initial_head, "db_identity": self.db_identity,
                            "frozen_cases": self.frozen_cases, "trials": self.trials, "ledger_hash": self.ledger_hash})
                        gate_process = self.run_process([str(self.python), str(Path(__file__).resolve()),
                            "--gate-state", str(gate_state)], directory / "gate_worker", gate_budget)
                        if (directory / "gate.json").exists():
                            entry["gate"] = read_json(directory / "gate.json")
                        else:
                            entry["gate"] = {"decision": "hold", "commit_performed": False,
                                "reason": "Gate worker incomplete", "process": gate_process}
                            atomic_json(directory / "gate.json", entry["gate"])
                        if entry["gate"].get("commit_performed"):
                            self.state["commits"].append({"cycle": cycle, "commit": entry["gate"].get("commit"),
                                "recorded_at": utcnow().isoformat(), "gate": str(directory / "gate.json")})
                            if gate_process["returncode"] != 0 or gate_process["timed_out"] or gate_process["stopped"]:
                                raise ValueError("Commit gate interrupted; inspect HEAD and evidence manually")
                            self.initial_head = entry["gate"]["commit"]
                            self.baseline_source = Path(entry["gate"]["baseline_source"])
                            self.baseline_manifest = source_record(self.baseline_source)
                        # The gate can discover additional trials; preserve its full
                        # append-only disclosure before another worker gets access.
                        self.trials = read_json(self.session / "trial_ledger.json")
                        self.ledger_hash = sha_file(self.session / "trial_ledger.json")
                    if self.git("rev-parse", "HEAD").decode().strip() != self.initial_head:
                        raise ValueError("Worker changed HEAD outside controller commit gate")
                    if "recorder" in self.roles and not self.stopped():
                        self.state["phase"] = "recorder"
                        entry["recorder"] = self.role("recorder", cycle, directory,
                            min(180, max(0, slice_seconds - (time.monotonic() - start_clock))), final=final)
                    entry["finished_at"] = utcnow().isoformat()
                    entry["observed_seconds"] = round(time.monotonic() - start_clock, 3)
                    self.state["last_review_checkpoint_at"] = entry["reviewer"]["finished_at"]
                    if not (entry["reviewer"].get("returncode") != 0 or entry["reviewer"].get("timed_out") or entry["reviewer"].get("stopped")):
                        self.state["last_review_at"] = entry["reviewer"]["finished_at"]
                    self.state["baseline_source"] = str(self.baseline_source)
                    self.heartbeat()
                    consecutive_failures = consecutive_failures + 1 if phase_failed else 0
                    if consecutive_failures >= 2:
                        self.state["status"] = "blocked_repeated_phase_failures"
                        break
                    if final:
                        self.state["status"] = "failed_final_handoff" if phase_failed else "completed_final_handoff"
                        break
                    if review.get("work_remaining") is False and not phase_failed:
                        self.state["status"] = "completed_work_early"
                        break
                    # Healthy cycles can continue useful work immediately; failed
                    # phases retry at the next hourly boundary, never a token loop.
                    next_start = time.monotonic() + checkpoint_delay(self.started, anchored_boundary, utcnow())
                    if cycle >= math.ceil((self.deadline - self.started).total_seconds() / self.interval):
                        self.state["status"] = "completed_scheduled_cycles"
                        break
                    while not self.stopped() and time.monotonic() < next_start:
                        self.state["phase"] = "failure_backoff" if phase_failed else "awaiting_hourly_checkpoint"
                        self.heartbeat()
                        time.sleep(max(0, min(2, next_start - time.monotonic(), self.remaining())))
                else:
                    self.state["status"] = "stopped" if (self.session / "STOP").exists() else "deadline_reached"
                if self.state["status"] == "running":
                    self.state["status"] = "stopped" if (self.session / "STOP").exists() else "deadline_reached"
                return 0
            except Exception as exc:
                self.state.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
                with contextlib.suppress(Exception):
                    self.state["observed_final_head"] = self.git("rev-parse", "HEAD").decode().strip()
                    self.state["unconfirmed_head_change"] = self.state["observed_final_head"] != self.initial_head
                    if self.state["unconfirmed_head_change"]:
                        self.state["commit_state"] = "unconfirmed"
                        if self.state["cycles"]:
                            last = self.state["cycles"][-1]
                            last["gate"] = {**last.get("gate", {}), "decision": "hold",
                                "commit_state": "unconfirmed", "commit_performed": None,
                                "observed_head": self.state["observed_final_head"],
                                "reason": "HEAD changed before a complete controller commit receipt; inspect manually"}
                            atomic_json(self.session / "cycles" / f'{last["cycle"]:03d}' / "gate.json", last["gate"])
                return 1
            finally:
                if inhibitor:
                    inhibitor(0x80000000)
                    self.state["sleep_inhibitor"]["active"] = False
                    self.state["sleep_inhibitor"]["released_at"] = utcnow().isoformat()
                self.state["finished_at_utc"] = utcnow().isoformat()
                self.state["observed_controller_seconds"] = round((utcnow() - timestamp(self.state["controller_started_at_utc"])).total_seconds(), 3)
                self.heartbeat()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--gate-state", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.gate_state:
            state = read_json(args.gate_state)
            controller = Controller(state["config"])
            controller.heartbeat_enabled = False  # Parent owns the sole status/heartbeat writer.
            for key in ("trusted_hashes", "baseline_manifest", "initial_head", "db_identity", "frozen_cases", "trials", "ledger_hash"):
                setattr(controller, key, state[key])
            controller.baseline_source = Path(state["baseline_source"])
            controller.gate(state["review"], state["cycle"], timestamp(state["cycle_started"]),
                            args.gate_state.parent, state["budget"])
            return 0
        if not args.config:
            parser.error("--config is required")
        return Controller(read_json(args.config)).run(args.dry_run)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(f"Overnight controller refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
