"""Detect upstream NCS changes and build a new Builder version without deploying.

Two upstream sources are watched:

- the "NCS 정보망 DB" post on the ncs.go.kr 일반자료실 board (the full Excel DB),
- the training-course (openapi18) and job-base (openapi19) APIs, by a content
  fingerprint.

When either changed, ``run`` calls the same DataBuilder engine the desktop
Builder uses: ① ``build_delta`` for a new Excel, then ② ``refresh_api``. Each
step writes a new version under ``.state/ncs-data-builder/versions/``. This
script never writes ``data/processed/ncs.db``, never deploys, never collects the
qualification API and never writes a review status. After a build it runs the
accuracy scorecard on the new version DB.

    python scripts/ncs_auto_update.py check
    python scripts/ncs_auto_update.py run [--force-api] [--force-excel] [--base-db PATH]

Service keys are read from settings and never printed or written to state.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterator

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

STATE_SCHEMA = "ncs_auto_update_state_v1"
BOARD_URL = "https://www.ncs.go.kr/th06/bbs_lib_list.do?libDstinCd=01"
DOWNLOAD_URL = "https://www.ncs.go.kr/common/file/downloadFile.do"
POST_URL = "https://www.ncs.go.kr/th06/bbs_lib_view.do?libDstinCd=01&libSeq={post_id}"
USER_AGENT = "Mozilla/5.0 (compatible; ncs-auto-update)"
DB_TITLE_RE = re.compile(r"NCS\s*정보망\s*DB")
# The board is a table: one <tr> per post, the attachment link (if any) in the
# same row.  Parsing per row keeps a post without a file from borrowing the
# next post's attachment.
ROW_BLOCK_RE = re.compile(r"<tr[^>]*>(?P<row>.*?)</tr>", re.S | re.I)
VIEW_RE = re.compile(r"fn_view\('(?P<post>\d+)'\)")
TITLE_RE = re.compile(r'title="(?P<title>[^"]*)"')
FILE_RE = re.compile(
    r"gfn_file_downloadFile\('(?P<sys>\d+)','(?P<mst>\d+)','(?P<det>\d+)'"
    r"(?:,\s*\{'downlDstinCd':'(?P<dst>\d+)'\})?"
)
API_SOURCES = ("training-courses", "job-base")
API_OK_CODES = {"000", "", "002"}  # 002: no data for this major
MIN_EXCEL_BYTES = 1024 * 1024
JOB_BASE_FULL_REFRESH_DAYS = 7
SERVICE_KEY_ENV = ("NCS_SERVICE_KEY", "NCS_TRAINING_COURSE_SERVICE_KEY",
                   "NCS_QUALIFICATION_SERVICE_KEY", "NCS_JOB_BASE_SERVICE_KEY")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def state_dir(root: Path) -> Path:
    return root / ".state" / "ncs-auto-update"


def load_state(root: Path) -> dict:
    path = state_dir(root) / "state.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema": STATE_SCHEMA, "excel": {}, "api": {}, "created_versions": []}


def save_state(root: Path, state: dict) -> None:
    directory = state_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / f"state.json.{os.getpid()}.tmp"
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, directory / "state.json")


class _FileLock:
    """An OS advisory lock on run.lock that the kernel drops when the holder dies.

    flock (POSIX) and msvcrt.locking (Windows) are released on process exit,
    including kill and power loss, so a dead run never leaves a lock behind and
    nothing has to judge staleness or delete another run's file.  The file
    itself is kept; its JSON content only says who holds it.
    """

    # Windows byte-range locks are mandatory: lock one byte far past the JSON
    # so the holder description stays readable by other processes.
    WINDOWS_LOCK_OFFSET = 2**31 - 2

    def __init__(self, path: Path) -> None:
        self.path = path
        self.handle = None

    def acquire(self) -> bool:
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(self.WINDOWS_LOCK_OFFSET)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self.handle = handle
        return True

    def describe(self, holder: dict) -> None:
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(json.dumps(holder).encode("utf-8"))
        self.handle.flush()

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(self.WINDOWS_LOCK_OFFSET)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


@contextmanager
def run_lock(root: Path) -> Iterator[None]:
    directory = state_dir(root)
    directory.mkdir(parents=True, exist_ok=True)
    lock = _FileLock(directory / "run.lock")
    if not lock.acquire():
        raise SystemExit(f"another auto-update run holds {lock.path}")
    try:
        lock.describe({"pid": os.getpid(), "started_at": now()})
        yield
    finally:
        lock.release()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------- Excel board

def parse_board(page: str) -> list[dict]:
    """Return NCS 정보망 DB posts newest first; ``file`` is None without an attachment."""
    posts: dict[str, dict] = {}
    for row in ROW_BLOCK_RE.finditer(page):
        text = row.group("row")
        view = VIEW_RE.search(text)
        if not view:
            continue
        title_match = TITLE_RE.search(text, view.start())
        title = html.unescape(title_match.group("title")).strip() if title_match else ""
        if not DB_TITLE_RE.search(title):
            continue
        attachment = FILE_RE.search(text)
        posts.setdefault(view.group("post"), {
            "post_id": view.group("post"),
            "title": title,
            "file": {"sysDstinCd": attachment.group("sys"), "fileMstky": attachment.group("mst"),
                     "filedetlSeq": attachment.group("det"),
                     "downlDstinCd": attachment.group("dst") or "09"} if attachment else None,
        })
    return sorted(posts.values(), key=lambda post: int(post["post_id"]), reverse=True)


def ncs_session():
    """ncs.go.kr only offers ciphers OpenSSL 3 rejects at its default security level.

    Lower the cipher security level for this host's session only; certificate
    and hostname verification stay on.
    """
    import ssl

    import requests
    from requests.adapters import HTTPAdapter

    context = ssl.create_default_context()
    context.set_ciphers("DEFAULT@SECLEVEL=1")

    class _Adapter(HTTPAdapter):
        def init_poolmanager(self, *args, **kwargs):
            kwargs["ssl_context"] = context
            return super().init_poolmanager(*args, **kwargs)

    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    session.mount("https://www.ncs.go.kr/", _Adapter())
    return session


def fetch_board(timeout: int = 30) -> str:
    response = ncs_session().get(BOARD_URL, timeout=timeout)
    response.raise_for_status()
    response.encoding = response.encoding or "utf-8"
    return response.text


def excel_filename(title: str) -> str:
    match = re.search(r"(20\d\d)\s*년\s*(\d{1,2})\s*월", title)
    if not match:
        return "ncs_info_network_db_" + datetime.now().strftime("%Y_%m") + ".xlsx"
    return f"ncs_info_network_db_{match.group(1)}_{int(match.group(2)):02d}.xlsx"


def download_excel(post: dict, directory: Path, timeout: int = 900) -> Path:
    """Download into a fresh temporary file; the caller validates before use."""
    directory.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix="ncs_db_", suffix=".xlsx.part", dir=directory)
    os.close(handle)
    target = Path(name)
    try:
        with ncs_session().post(DOWNLOAD_URL, data=post["file"], timeout=timeout, stream=True) as response:
            response.raise_for_status()
            expected = int(response.headers.get("Content-Length") or 0)
            with target.open("wb") as out:
                for block in response.iter_content(1024 * 1024):
                    out.write(block)
        size = target.stat().st_size
        if expected and size != expected:
            raise RuntimeError(f"download truncated: {size} of {expected} bytes")
        if size < MIN_EXCEL_BYTES:
            raise RuntimeError(f"download too small for the full NCS DB: {size} bytes")
        with target.open("rb") as check:
            if check.read(4) != b"PK\x03\x04":
                raise RuntimeError("downloaded attachment is not an xlsx (zip) file")
        # Without Content-Length a cut-off transfer still starts with "PK";
        # a full CRC pass over every member catches truncation and damage.
        try:
            with zipfile.ZipFile(target) as archive:
                damaged = archive.testzip()
        except zipfile.BadZipFile as exc:
            raise RuntimeError("downloaded xlsx is incomplete or damaged") from exc
        if damaged is not None:
            raise RuntimeError(f"downloaded xlsx has a damaged member: {damaged}")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return target


def check_excel(root: Path, state: dict, *, fetch: Callable[[], str] = fetch_board) -> dict:
    try:
        posts = parse_board(fetch())
    except Exception as exc:  # network or TLS failure: report, do not guess
        return {"status": "error", "reason": f"board fetch failed: {type(exc).__name__}"}
    if not posts:
        # The board's first page lists the newest posts; a new DB post always
        # lands there.  No DB post at all means the page changed shape.
        return {"status": "error", "reason": "no NCS 정보망 DB post found on the board's first page"}
    latest = posts[0]
    applied = state.get("excel", {})
    result = {"latest_post": latest, "post_url": POST_URL.format(post_id=latest["post_id"]),
              "applied_post_id": applied.get("post_id")}
    applied_id = int(applied["post_id"]) if str(applied.get("post_id") or "").isdigit() else None
    if latest["file"] is None:
        result["status"] = "error"
        result["reason"] = "the newest NCS 정보망 DB post has no attachment"
    elif applied_id == int(latest["post_id"]):
        result["status"] = "unchanged"
    elif applied_id and applied_id > int(latest["post_id"]):
        result["status"] = "unchanged"
        result["note"] = "applied post is newer than the board's newest; the board may have removed a post"
    else:
        result["status"] = "new_or_unverified"
    return result


# ---------------------------------------------------------------- API probes

def _canonical(rows: list[dict]) -> str:
    return hashlib.sha256("\n".join(sorted(json.dumps(row, ensure_ascii=False, sort_keys=True)
                                           for row in rows)).encode()).hexdigest()


class ProbeIncomplete(RuntimeError):
    """The API answered with an error code or fewer rows than it reported.

    Messages name the source, major and page only; they never carry request text.
    """


def _checked(payload: dict, source: str, major: str, page: int) -> dict:
    code = str(payload.get("code") or "")
    if code not in API_OK_CODES:
        raise ProbeIncomplete(f"{source} major {major} page {page}: result code {code}")
    return payload


def probe_training(service_key: str, majors: list[str], delay: float = 0.3,
                   fetch: Callable[..., dict] | None = None) -> dict:
    """Full content fingerprint: about 40 requests for the whole NCS scope.

    Every major must return as many rows as its reported total; otherwise the
    probe fails and no fingerprint is stored.
    """
    if fetch is None:
        from ncs_mcp.training_course_api import fetch_training_course_page as fetch

    per_major, all_rows = {}, []
    for major in majors:
        page, rows, total = 1, [], 0
        while True:
            payload = _checked(fetch(service_key, major_code=major, page_no=page, num_of_rows=500),
                               "training-courses", major, page)
            total = int(payload.get("total_count") or 0)
            rows.extend(payload["rows"])
            if not payload["rows"] or len(rows) >= total:
                break
            if page >= 200:
                raise ProbeIncomplete(f"training-courses major {major}: more than 200 pages")
            page += 1
            time.sleep(delay)
        if len(rows) != total:
            raise ProbeIncomplete(f"training-courses major {major}: {len(rows)} rows of {total}")
        per_major[major] = {"total_count": total, "rows": len(rows), "sha256": _canonical(rows)}
        all_rows.extend(rows)
        time.sleep(delay)
    return {"kind": "full_content", "row_count": len(all_rows), "fingerprint": _canonical(all_rows),
            "per_major": per_major}


def probe_job_base(service_key: str, majors: list[str], delay: float = 0.3,
                   fetch: Callable[..., dict] | None = None) -> dict:
    """Counts plus first-page content per major (the full set is ~230K rows).

    Changes past the first page with the same count are not visible here; the
    run refreshes job-base in full every JOB_BASE_FULL_REFRESH_DAYS days.
    """
    if fetch is None:
        from ncs_mcp.job_base_api import fetch_job_base_page as fetch

    per_major = {}
    for major in majors:
        payload = _checked(fetch(service_key, major_code=major, page_no=1, num_of_rows=500),
                           "job-base", major, 1)
        total = int(payload.get("total_count") or 0)
        if total and not payload["rows"]:
            raise ProbeIncomplete(f"job-base major {major}: empty first page of {total}")
        per_major[major] = {"total_count": total, "first_page_sha256": _canonical(payload["rows"])}
        time.sleep(delay)
    fingerprint = hashlib.sha256(json.dumps(per_major, sort_keys=True).encode()).hexdigest()
    return {"kind": "counts_and_first_pages", "row_count": sum(v["total_count"] for v in per_major.values()),
            "fingerprint": fingerprint, "per_major": per_major}


def check_api(state: dict, majors: list[str], settings: Any) -> dict:
    keys = {"training-courses": settings.training_course_service_key, "job-base": settings.job_base_service_key}
    probes = {"training-courses": probe_training, "job-base": probe_job_base}
    result = {}
    for source in API_SOURCES:
        if not keys[source]:
            result[source] = {"status": "error", "reason": "service key missing in settings"}
            continue
        try:
            probe = probes[source](keys[source], majors)
        except ProbeIncomplete as exc:
            result[source] = {"status": "error", "reason": f"probe incomplete: {exc}"}
            continue
        except Exception as exc:  # never echo request text: it can carry the key
            result[source] = {"status": "error", "reason": f"probe failed: {type(exc).__name__}"}
            continue
        previous = state.get("api", {}).get(source, {})
        if not previous.get("fingerprint"):
            status = "unverified"
        elif previous["fingerprint"] != probe["fingerprint"]:
            status = "changed"
        elif source == "job-base" and _older_than_days(previous.get("recorded_at"), JOB_BASE_FULL_REFRESH_DAYS):
            status = "stale"  # the probe sees counts and first pages only
        else:
            status = "unchanged"
        changed_majors = sorted(
            major for major, row in probe["per_major"].items()
            if previous.get("per_major", {}).get(major) != row
        ) if previous.get("per_major") else []
        result[source] = {"status": status, "probe": probe, "previous_row_count": previous.get("row_count"),
                          "changed_majors": changed_majors}
    return result


def _older_than_days(stamp: str | None, days: int) -> bool:
    if not stamp:
        return True
    try:
        recorded = datetime.fromisoformat(stamp)
    except ValueError:
        return True
    if recorded.tzinfo is None:
        recorded = recorded.replace(tzinfo=UTC)
    return (datetime.now(UTC) - recorded).total_seconds() > days * 86400


# ---------------------------------------------------------------- pipeline

def canonical_db(root: Path) -> Path:
    return (root / "data" / "processed" / "ncs.db").resolve(strict=True)


def file_identity(path: Path) -> dict:
    stat = path.stat()
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def resolve_base_db(root: Path, state: dict, explicit: Path | None,
                    candidate: Callable[[str], Path] | None = None) -> tuple[Path, dict]:
    """Pick the DB the next version builds on, and say why.

    The chain continues from the last auto version only while the canonical
    data/processed/ncs.db is the file the chain started from.  Operator work on
    the canonical DB (qualification batches) changes its identity; the run then
    starts again from the canonical DB and re-applies the Excel delta and both
    APIs, so neither side's changes are lost.  A last version that no longer
    validates is not used either.
    """
    if explicit:
        return explicit.resolve(strict=True), {"reason": "explicit", "rebase": False}
    canonical = canonical_db(root)
    identity = file_identity(canonical)
    last = state.get("last_version")
    if not last:
        return canonical, {"reason": "canonical", "rebase": False, "canonical_identity": identity}
    recorded = state.get("canonical_identity")
    if recorded is None:
        # State written before identities were tracked: adopt the current file.
        state["canonical_identity"] = recorded = identity
    if recorded != identity:
        return canonical, {"reason": "canonical_changed", "rebase": True, "canonical_identity": identity}
    try:
        if candidate is not None:
            path = Path(candidate(last))
        else:
            path = root / ".state" / "ncs-data-builder" / "versions" / last / "ncs.db"
            if not path.is_file():
                raise FileNotFoundError(path)
        return path.resolve(), {"reason": "last_version", "rebase": False}
    except Exception as exc:
        return canonical, {"reason": f"last_version_invalid: {type(exc).__name__}", "rebase": True,
                           "canonical_identity": identity}


def refresh_matches_probe(evidence: dict, source: str, probe: dict) -> bool:
    """True when the Builder collection proved every major and saw the totals the probe saw."""
    results = (evidence.get("source_results") or {}).get(source) or []
    by_major = {str(row.get("major_code")): row for row in results}
    if not probe.get("per_major"):
        return False
    if set(by_major) != set(probe["per_major"]):
        # Majors added or dropped between the probe and the collection (a new
        # workbook) were never compared, so the fingerprint would not cover them.
        return False
    for major, row in probe["per_major"].items():
        collected = by_major[major]
        if not collected.get("completion_proven"):
            return False
        expected = int(row.get("total_count") or 0)
        if int(collected.get("reported_total_count") or 0) != expected:
            return False
        seen = collected.get("rows_upserted", collected.get("rows_processed"))
        if seen is None or int(seen) < expected:
            return False  # rows actually stored are unknown or fewer than reported
    return True


def excel_delta_suspicious(source_delta: dict | None, limit: float = 0.05) -> str | None:
    """A workbook missing whole majors or deleting many units is not applied further."""
    if not source_delta:
        return None
    absent = source_delta.get("absent_baseline_major_codes") or []
    if absent:
        return f"the new workbook lacks majors present in the base DB: {', '.join(absent)}"
    counts = source_delta.get("counts") or {}
    base_units = sum(int(counts.get(key) or 0) for key in ("deleted", "updated", "unchanged"))
    deleted = int(counts.get("deleted") or 0)
    if base_units and deleted / base_units > limit:
        return f"the new workbook deletes {deleted} of {base_units} units (over {limit:.0%})"
    return None


def child_env(root: Path) -> dict:
    env = {key: value for key, value in os.environ.items() if key not in SERVICE_KEY_ENV}
    env["PYTHONPATH"] = str(root / "src")
    return env


def progress_logger(log: Callable[[str], None]) -> Callable[[Any], None]:
    """Builder progress arrives per 32 MiB block; log stage changes and every 10%."""
    last: dict[str, Any] = {"stage": None, "decile": -1}

    def report(value: Any) -> None:
        if not isinstance(value, dict):
            log(f"  · {value}")
            return
        stage, done, total = value.get("stage"), value.get("completed"), value.get("total")
        decile = int(done * 10 / total) if isinstance(done, (int, float)) and total else -1
        if stage != last["stage"] or decile > last["decile"]:
            last.update(stage=stage, decile=decile)
            suffix = f" {decile * 10}%" if decile >= 0 else ""
            log(f"  · {stage}{suffix}")

    return report


def notify(title: str, message: str) -> None:
    if sys.platform == "darwin":
        script = f'display notification {json.dumps(message)} with title {json.dumps(title)}'
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


def run_scorecard(root: Path, db: Path, label: str, log: Callable[[str], None]) -> dict | None:
    out_dir = root / "reports" / "accuracy" / label
    command = [sys.executable, "-X", "utf8", str(root / "scripts" / "ncs_accuracy_scorecard.py"),
               "--db", str(db), "--label", label, "--out-dir", str(out_dir),
               "--history", str(root / "reports" / "accuracy" / "history.jsonl")]
    log(f"정확도 측정 시작: {label}")
    summary = out_dir / "scorecard.json"
    summary.unlink(missing_ok=True)  # never read a previous run's result
    try:
        completed = subprocess.run(command, cwd=root, capture_output=True, text=True, encoding="utf-8",
                                   env=child_env(root), timeout=4200)
    except subprocess.TimeoutExpired:
        log("정확도 측정 실패: 시간 초과")
        return None
    if completed.returncode != 0 or not summary.is_file():
        log(f"정확도 측정 실패: exit={completed.returncode}")
        return None
    log(f"정확도 측정 완료: {summary}")
    return json.loads(summary.read_text(encoding="utf-8"))


def run(args: argparse.Namespace) -> dict:
    from ncs_mcp.api_refresh_builder import discover_major_codes
    from ncs_mcp.config import load_settings
    from ncs_mcp.data_builder import DataBuilder, inspect_workbook

    root = args.root.resolve()
    logs = state_dir(root) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    def log(message: str) -> None:
        line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {message}"
        print(line, flush=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    with run_lock(root):
        state = load_state(root)
        settings = load_settings()
        engine = DataBuilder(root=root, progress=progress_logger(log))
        base, base_reason = resolve_base_db(root, state, args.base_db, candidate=engine.candidate)
        log(f"기준 DB: {base} ({base_reason['reason']})")
        report: dict[str, Any] = {"schema": "ncs_auto_update_run_v2", "started_at": now(), "base_db": str(base),
                                  "base_reason": base_reason, "errors": [],
                                  "deploy": False, "db_writes_to_canonical": False, "human_approval_claim": False}
        rebase = bool(base_reason.get("rebase"))

        excel = check_excel(root, state) if not args.skip_excel else {"status": "skipped"}
        report["excel_check"] = excel
        log(f"NCS 정보망 DB 게시물: {excel.get('latest_post', {}).get('title', '-')} ({excel['status']})")
        if excel["status"] == "error":
            report["errors"].append(f"excel check: {excel.get('reason')}")
        excel_source = None
        if (excel["status"] == "new_or_unverified" or args.force_excel) and (excel.get("latest_post") or {}).get("file"):
            post = excel["latest_post"]
            log("첨부 Excel 내려받는 중")
            part = download_excel(post, root / "data" / "raw" / "incoming")
            downloaded = part.rename(part.with_suffix(""))  # *.xlsx.part -> *.xlsx for inspection
            digest = sha256_file(downloaded)
            try:
                inspect_workbook(downloaded)  # before the file joins data/raw
            except Exception as exc:
                downloaded.unlink(missing_ok=True)
                raise RuntimeError(f"downloaded workbook failed inspection: {type(exc).__name__}") from None
            applied = state.get("excel", {})
            # Skip a rebuild only when this exact file was applied to the chain,
            # or recorded as the canonical DB's own source.  A file that merely
            # sits in data/raw proves nothing about the base DB.
            if digest == applied.get("file_sha256") and not args.force_excel and not rebase:
                downloaded.unlink()
                log("이미 반영한 파일과 같음")
                state["excel"] = {**applied, "post_id": post["post_id"], "title": post["title"],
                                  "checked_at": now()}
                excel["status"] = "unchanged_same_file"
                save_state(root, state)
            else:
                target = root / "data" / "raw" / excel_filename(post["title"])
                if target.exists() and sha256_file(target) != digest:
                    target = target.with_name(target.stem + f"_{post['post_id']}.xlsx")
                if not target.exists():
                    shutil.move(str(downloaded), target)
                else:
                    downloaded.unlink()
                log(f"새 Excel 확인: {target.name}")
                excel_source = (post, target, digest)
        elif rebase and state.get("excel", {}).get("applied_version"):
            # The chain had applied an Excel delta the canonical DB may lack.
            recorded = state["excel"]
            path = root / recorded.get("path", "")
            if path.is_file() and sha256_file(path) == recorded.get("file_sha256"):
                excel_source = ({"post_id": recorded.get("post_id"), "title": recorded.get("title")},
                                path, recorded["file_sha256"])
                log(f"기준 DB가 바뀌어 Excel 변경분을 다시 반영: {path.name}")
            else:
                # Building on the canonical DB without that delta would drop it
                # from the chain for good, so nothing moves until it is restored.
                report["errors"].append("rebase needs the applied Excel file, which is missing or changed; "
                                        "no version built")
                report["chain_blocked"] = True

        majors = discover_major_codes(base)
        api = check_api(state, majors, settings) if not args.skip_api else {}
        report["api_check"] = {source: {k: v for k, v in row.items() if k != "probe"} | (
            {"row_count": row["probe"]["row_count"], "fingerprint": row["probe"]["fingerprint"]} if "probe" in row else {})
            for source, row in api.items()}
        for source, row in api.items():
            log(f"API {source}: {row['status']}" + (f" (행 {row['probe']['row_count']:,})" if "probe" in row else ""))
            if row["status"] == "error":
                report["errors"].append(f"api {source}: {row.get('reason')}")

        current = base
        produced: list[str] = []

        def record_version(version: str) -> None:
            produced.append(version)
            state["last_version"] = version
            state.setdefault("created_versions", []).append(version)
            if "canonical_identity" in base_reason:
                state["canonical_identity"] = base_reason["canonical_identity"]
            save_state(root, state)  # a later failure must not forget this step

        if report.get("chain_blocked"):
            log("기준 DB가 바뀌었는데 반영했던 Excel 파일이 없음. 새 버전을 만들지 않음")
        elif excel_source:
            post, target, digest = excel_source
            log("① Excel 변경분 반영 시작")
            built = engine.build_delta(target, current)
            suspicious = excel_delta_suspicious(built.get("source_delta"))
            if suspicious:
                # The version stays on disk for review but the chain does not move to it.
                report["errors"].append(f"excel delta held back: {suspicious}")
                report["held_back_version"] = built["version"]
                log(f"① 보류: {suspicious}. 버전 {built['version']}은 검토용으로만 남김")
                excel_source = None
            else:
                current = engine.candidate(built["version"])
                state["excel"] = {"post_id": post["post_id"], "title": post["title"], "file_sha256": digest,
                                  "path": str(target.relative_to(root)), "applied_version": built["version"],
                                  "recorded_at": now()}
                record_version(built["version"])
                log(f"① 완료: 버전 {built['version']}")

        if args.skip_api or report.get("chain_blocked"):
            api_needed: list[str] = []
            if excel_source:
                log("--skip-api: 새 능력단위의 훈련과정·직업기초능력 연결은 다음 실행에서 갱신")
        elif args.force_api or excel_source or rebase:
            # New units need both link sets rebuilt; a rebased chain needs both APIs again.
            api_needed = [source for source in API_SOURCES if api.get(source, {}).get("status") != "error"]
        else:
            api_needed = [s for s, row in api.items() if row["status"] in {"changed", "unverified", "stale"}]
        if api_needed:
            log(f"② API 갱신 시작: {', '.join(api_needed)}")
            refreshed = engine.refresh_api(current, api_needed)
            current = engine.candidate(refreshed["version"])
            evidence_path = root / ".state" / "ncs-data-builder" / "versions" / refreshed["version"] / "api-refresh.json"
            evidence = json.loads(evidence_path.read_text(encoding="utf-8")) if evidence_path.is_file() else {}
            for source in api_needed:
                if source in api and "probe" in api[source]:
                    probe = api[source]["probe"]
                    if refresh_matches_probe(evidence, source, probe):
                        state.setdefault("api", {})[source] = {
                            "fingerprint": probe["fingerprint"], "kind": probe["kind"], "row_count": probe["row_count"],
                            "per_major": probe["per_major"], "applied_version": refreshed["version"],
                            "recorded_at": now()}
                    else:
                        # Keep the old fingerprint so the next run collects again.
                        report["errors"].append(f"api {source}: collected totals differ from the probe; will retry")
            record_version(refreshed["version"])
            log(f"② 완료: 버전 {refreshed['version']} ({refreshed.get('api_outcome')})")
        else:
            for source, row in api.items():
                if row["status"] == "unchanged":
                    state.setdefault("api", {}).setdefault(source, {})["checked_at"] = now()

        report["produced_versions"] = produced
        if produced or args.score_always:
            label = produced[-1] if produced else f"check_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            report["scorecard"] = run_scorecard(root, current, label, log)
            if report["scorecard"] is None:
                report["errors"].append("accuracy scorecard failed")
        state["last_run"] = {"at": now(), "produced_versions": produced, "errors": report["errors"],
                             "log": str(log_path.relative_to(root))}
        save_state(root, state)
        report["finished_at"] = now()
        out = state_dir(root) / "last_run.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        if report["errors"]:
            notify("NCS 자동 갱신", f"확인이 필요한 문제 {len(report['errors'])}건. 로그를 확인하세요")
        elif produced:
            notify("NCS 자동 갱신", f"새 버전 {produced[-1]} 준비됨. 배포는 Builder에서 확인 후 진행")
        log("끝. 배포는 하지 않았음. 새 버전은 Builder 이력에서 확인")
        return report


def check(args: argparse.Namespace) -> dict:
    from ncs_mcp.api_refresh_builder import discover_major_codes
    from ncs_mcp.config import load_settings

    from ncs_mcp.data_builder import DataBuilder

    root = args.root.resolve()
    state = load_state(root)
    # DataBuilder() creates its state folder; check must stay read-only, and a
    # chain version can only exist when that folder already does.
    builder_state = root / ".state" / "ncs-data-builder"
    candidate = DataBuilder(root=root).candidate if builder_state.is_dir() else None
    base, base_reason = resolve_base_db(root, state, args.base_db, candidate=candidate)
    result = {"checked_at": now(), "base_db": str(base), "base_reason": base_reason, "errors": [],
              "excel": check_excel(root, state) if not args.skip_excel else {"status": "skipped"}}
    if result["excel"]["status"] == "error":
        result["errors"].append(f"excel check: {result['excel'].get('reason')}")
    if not args.skip_api:
        api = check_api(state, discover_major_codes(base), load_settings())
        result["api"] = {source: {k: v for k, v in row.items() if k != "probe"} | (
            {"row_count": row["probe"]["row_count"]} if "probe" in row else {}) for source, row in api.items()}
        result["errors"] += [f"api {source}: {row.get('reason')}" for source, row in api.items()
                             if row["status"] == "error"]
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "run"))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base-db", type=Path)
    parser.add_argument("--force-api", action="store_true", help="refresh both APIs even if unchanged")
    parser.add_argument("--force-excel", action="store_true", help="rebuild from the newest board Excel")
    parser.add_argument("--skip-excel", action="store_true")
    parser.add_argument("--skip-api", action="store_true")
    parser.add_argument("--score-always", action="store_true", help="measure accuracy even with no new version")
    args = parser.parse_args(argv)
    result = check(args) if args.command == "check" else run(args)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 1 if result.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(main())
