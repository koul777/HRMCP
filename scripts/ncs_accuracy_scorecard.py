"""Accuracy scorecard for one NCS DB: the numbers to raise, run after every build.

Read-only. Runs the existing accuracy worker (``audit_ncs_accuracy_bundle.py
--worker``) in a fresh process for search metrics, adds evidence-coverage
counts with plain SQL, writes ``scorecard.json``/``scorecard.md`` and appends
complete runs to ``reports/accuracy/history.jsonl``. Each metric is compared
with its last measured value and its previous best.

The honest search holdout (``ncs_search_eval_nl_holdout_v2.json``) is not read:
it is reserved for release decisions. Development and regression sets are
in-sample, so a rise there is a dev signal, not generalization. A pass here is
not human approval, release readiness or deployment evidence.

    python scripts/ncs_accuracy_scorecard.py --db data/processed/ncs.db --label manual
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "ncs_accuracy_scorecard_v1"
HISTORY = ROOT / "reports" / "accuracy" / "history.jsonl"

SERVICE_KEY_NAMES = {
    "NCS_SERVICE_KEY", "NCS_TRAINING_COURSE_SERVICE_KEY",
    "NCS_QUALIFICATION_SERVICE_KEY", "NCS_JOB_BASE_SERVICE_KEY",
}


class Metric(NamedTuple):
    key: str
    name: str
    group: str
    meaning: str
    unit: Literal["ratio", "score"] = "ratio"


# Higher is better for all metrics.
METRICS = [
    Metric("search_exact_name_hit1", "능력단위명 그대로 검색 1위 적중률", "검색",
           "능력단위 이름을 그대로 넣었을 때 그 능력단위가 1위로 나오는 비율(대분류마다 10개)"),
    Metric("search_exact_code_hit1", "능력단위 코드 검색 1위 적중률", "검색", "원천 코드 표본의 1위 적중률. 비활성 분류도 분모에 포함"),
    Metric("search_regression_hit3", "자연어 회귀셋 3위 안 적중률", "검색",
           "HR 질의 40개. 개선 중 떨어지면 안 되는 기준"),
    Metric("search_dev_hit1", "자연어 개발셋 1위 적중률", "검색", "인사·노무·교육·총무·회계 45개와 비HR 45개(개발용)"),
    Metric("search_dev_hit3", "자연어 개발셋 3위 안 적중률", "검색", "인사·노무·교육·총무·회계 45개와 비HR 45개"),
    Metric("search_long_hit1", "긴 문장 질의 1위 적중률", "검색", "업무 상황을 문장으로 쓴 질의 50개"),
    Metric("search_long_hit3", "긴 문장 질의 3위 안 적중률", "검색", "업무 상황을 문장으로 쓴 질의 50개"),
    Metric("search_long_mrr", "긴 문장 질의 MRR", "검색", "정답 순위의 역수 평균", unit="score"),
    Metric("plan_contract_ok", "교육체계 산출 계약 충족", "추천", "교육경로 계획 응답에 필수 필드가 모두 있으면 1"),
    Metric("transition_expected_recall", "검토된 전환 시나리오 기대과정 재현율", "추천",
           "검토 상태가 있는 표본에서 기대 과정이 상위 5개 안에 나온 비율. 승인 근거는 별도로 확인"),
    Metric("course_unit_link_rate", "훈련과정 능력단위 연결률", "근거 데이터", "능력단위에 연결된 훈련과정 비율"),
    Metric("course_goal_direct_rate", "훈련목표 직접 근거 과정 비율", "근거 데이터",
           "훈련목표 문장이 KSA 개념을 직접 언급하는 과정 비율(가장 강한 추천 근거)"),
    Metric("course_goal_any_rate", "훈련목표 개념 연결 과정 비율", "근거 데이터", "직접·토큰·요소 추론 중 하나라도 있는 과정"),
    Metric("qualification_coverage", "자격 API 수집 커버리지", "근거 데이터", "수집 완료 또는 빈 응답이 확인된 능력단위 비율"),
    Metric("concept_defined_rate", "KSA 개념 실질 정의율", "근거 데이터",
           "사람이 확인한 정의가 있는 개념 비율(현재 대부분 고정 문장 후보)"),
    Metric("transition_reviewed_rate", "전환 시나리오 검토 상태 기록률", "근거 데이터", "DB에 기록된 검토 상태의 비율. 승인 근거는 별도로 확인"),
]


def ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or not denominator or not 0 <= numerator <= denominator:
        return None
    return numerator / denominator


def _usable_link_filter(conn: sqlite3.Connection, table: str) -> str:
    # Match training_recommendation._link_is_usable, including missing/NULL statuses.
    columns = {row[1].lower() for row in conn.execute(f"PRAGMA table_info({table})")}
    if "review_status" not in columns:
        return "1"
    return "link_is_usable(l.review_status)"


def coverage_metrics(db: Path) -> dict:
    conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)

    def one(sql: str) -> int:
        return conn.execute(sql).fetchone()[0]

    try:
        conn.execute("PRAGMA query_only=ON")
        # Python strip handles the same Unicode whitespace as the recommender's _clean.
        conn.create_function("link_is_usable", 1, lambda status: str(status).strip() != "rejected",
                             deterministic=True)
        courses = one("SELECT count(*) FROM ncs_training_courses")
        units = one("SELECT count(*) FROM competency_units")
        concepts = one("SELECT count(*) FROM ontology_concepts")
        scenarios = one("SELECT count(*) FROM training_transition_gold_scenarios")
        unit_filter = _usable_link_filter(conn, "ncs_training_course_unit_links")
        goal_filter = _usable_link_filter(conn, "training_goal_concept_links")
        linked = one(f"""
            SELECT count(DISTINCT c.training_course_id)
            FROM ncs_training_course_unit_links AS l
            JOIN ncs_training_courses AS c USING (training_course_id)
            WHERE {unit_filter}
        """)
        direct, any_goal = conn.execute(f"""
            SELECT count(DISTINCT CASE WHEN l.link_method = 'training_goal_concept_text'
                                       THEN c.training_course_id END),
                   count(DISTINCT c.training_course_id)
            FROM training_goal_concept_links AS l
            JOIN ncs_training_courses AS c USING (training_course_id)
            WHERE {goal_filter}
        """).fetchone()
        collected = one("""
            SELECT count(DISTINCT u.unit_code)
            FROM ncs_qualification_collection_status AS q
            JOIN competency_units AS u USING (unit_code)
            WHERE q.collection_status IN ('collected', 'empty')
        """)
        return {
            "course_unit_link_rate": ratio(linked, courses),
            "course_goal_direct_rate": ratio(direct, courses),
            "course_goal_any_rate": ratio(any_goal, courses),
            "qualification_coverage": ratio(collected, units),
            "concept_defined_rate": ratio(one(
                "SELECT count(*) FROM ontology_concepts WHERE definition_status = 'defined' "
                "AND review_status = 'human_reviewed'"), concepts),
            "transition_reviewed_rate": ratio(one(
                "SELECT count(*) FROM training_transition_gold_scenarios "
                "WHERE review_status IN ('reviewed', 'human_reviewed', 'accepted')"), scenarios),
            "_counts": {"courses": courses, "units": units, "concepts": concepts, "scenarios": scenarios},
        }
    finally:
        conn.close()


def _child_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if key.upper() not in SERVICE_KEY_NAMES}


def run_worker(db: Path, out_dir: Path, source: Path, timeout: int) -> dict:
    nonce = uuid.uuid4().hex
    command = [sys.executable, "-X", "utf8", str(ROOT / "scripts" / "audit_ncs_accuracy_bundle.py"), "--worker",
               "--worker-label", "candidate", "--source-root", str(source), "--db", str(db),
               "--out-dir", str(out_dir), "--execution-nonce", nonce]
    path = out_dir / "candidate.json"
    try:
        completed = subprocess.run(
            command, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=timeout,
            env={**_child_env(), "PYTHONPATH": str(source)},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        # Exit 1 can carry diagnostics, but must never qualify as a complete run.
        if completed.returncode not in (0, 1) or not path.is_file():
            return {"evidence_complete": False, "errors": [{"type": "worker_failed", "exit": completed.returncode}]}
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"evidence_complete": False, "errors": [{"type": type(exc).__name__}]}
    if not isinstance(report, dict) or report.get("execution_nonce") != nonce:
        return {"evidence_complete": False, "errors": [{"type": "stale_worker_evidence"}]}
    if completed.returncode:
        report["evidence_complete"] = False
    return report


def search_metrics(worker: dict) -> dict:
    def section(*path: str) -> dict:
        node = worker
        for key in path:
            node = node.get(key)
            if not isinstance(node, dict):
                return {}
        return node

    def overall(label: str) -> dict:
        return section("development", label, "evaluation", "current", "overall")

    contract = section("output_contract")
    ok = contract.get("ok")
    checked = contract.get("status", "checked") == "checked" and isinstance(ok, bool)
    sample = section("reviewed_transition_sample")
    diagnostic = section("reviewed_transition_sample", "diagnostic_evaluation")
    metrics = {
        "search_exact_name_hit1": section("exact", "name", "overall").get("hit_at_1"),
        "search_exact_code_hit1": section("exact", "code", "overall").get("hit_at_1"),
        "search_regression_hit3": overall("regression40").get("hit_at_3"),
        "search_dev_hit1": overall("dev90").get("hit_at_1"),
        "search_dev_hit3": overall("dev90").get("hit_at_3"),
        "search_long_hit1": overall("dev_long").get("hit_at_1"),
        "search_long_hit3": overall("dev_long").get("hit_at_3"),
        "search_long_mrr": overall("dev_long").get("mrr"),
        "plan_contract_ok": float(ok) if checked else None,
        "transition_expected_recall": diagnostic.get("expected_course_recall_at_k"),
    }
    # Incomplete evidence can include placeholder zeros or a failed search stage.
    for key, value in metrics.items():
        if worker.get("evidence_complete") is False or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            metrics[key] = None
    metrics["_transition_sample_size"] = len(sample.get("scenario_ids") or [])
    return metrics


def git_head() -> str | None:
    try:
        completed = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True,
                                   text=True, timeout=20, env=_child_env(),
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return completed.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def read_history(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def compare(values: dict, history: list[dict]) -> dict:
    previous = {}
    best = {}
    for row in history:
        for key, value in row.get("metrics", {}).items():
            if isinstance(value, (int, float)):
                previous[key] = row
                best[key] = max(best.get(key, value), value)

    result = {}
    for metric in METRICS:
        key = metric.key
        row = previous.get(key, {})
        before = row.get("metrics", {}).get(key)
        db = row.get("db")
        value = values.get(key)
        delta = None
        if before is not None and isinstance(value, (int, float)):
            # Decimal subtraction preserves the exact 0.0001 boundary in JSON values.
            delta = Decimal(str(value)) - Decimal(str(before))
        result[key] = {
            "previous": before,
            "previous_db_path": db.get("path") if isinstance(db, dict) else db,
            "previous_label": row.get("label"),
            "delta": float(delta) if delta is not None else None,
            "best_before": best.get(key),
            "regressed": delta is not None and delta < Decimal("-0.0001"),
        }
    return result


def fmt(value: float | None, unit: str, *, change: bool = False) -> str:
    if value is None:
        return "-"
    if unit == "score":
        return f"{value:+.3f}" if change else f"{value:.3f}"
    return f"{value * 100:+.1f}p" if change else f"{value:.1%}"


def markdown(card: dict) -> str:
    status = "완료" if card["complete"] else "일부만 측정됨"
    lines = [f"# NCS 정확도 점수표: {card['label']}", "",
             f"- 측정: {card['generated_at']} · 코드 {card.get('git_head') or '-'} · DB `{card['db']['path']}`",
             f"- 정확도 측정: {status} · 검색 근거 완결: {card['search_evidence_complete']} · 회귀: "
             f"{', '.join(card['regressions']) or '없음'}",
             "- 숨겨 둔 검증셋(holdout v2)은 읽지 않았음. 개발·회귀셋 수치는 개선에 쓰는 셋이라 일반화 성능이 아님", "",
             "| 구분 | 지표 | 값 | 직전 | 변화 | 지금까지 최고 | 직전 버전 · DB |", "|---|---|---|---|---|---|---|"]
    for metric in METRICS:
        row = card["comparison"][metric.key]
        current = fmt(card["metrics"].get(metric.key), metric.unit)
        previous = fmt(row["previous"], metric.unit)
        delta = fmt(row["delta"], metric.unit, change=True)
        best = fmt(row["best_before"], metric.unit)
        source = f"{row['previous_label'] or '-'} · `{row['previous_db_path'] or '-'}`"
        lines.append(f"| {metric.group} | {metric.name} | {current} | {previous} | {delta} | {best} | {source} |")
    lines += ["", "## 지표 뜻", ""]
    lines += [f"- **{metric.name}**: {metric.meaning}" for metric in METRICS]
    lines += ["", f"전환 시나리오 표본: {card['transition_sample_size']}개. 표본이 작아 참고용."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--source", type=Path, default=ROOT / "src")
    parser.add_argument("--history", type=Path, default=HISTORY)
    parser.add_argument("--no-history", action="store_true", help="do not append this run to the history")
    parser.add_argument("--timeout-seconds", type=int, default=3600)
    args = parser.parse_args(argv)
    db = args.db.resolve(strict=True)
    out_dir = (args.out_dir or ROOT / "reports" / "accuracy" / args.label).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    worker = run_worker(db, out_dir, args.source.resolve(strict=True), args.timeout_seconds)
    search = search_metrics(worker)
    try:
        coverage = coverage_metrics(db)
    except sqlite3.Error as exc:
        coverage = {"_counts": {}, "_error": type(exc).__name__}
    measured = {**search, **coverage}
    values = {metric.key: measured.get(metric.key) for metric in METRICS}
    complete = worker.get("evidence_complete") is True and all(value is not None for value in values.values())
    history = read_history(args.history)
    comparison = compare(values, history)
    stat = db.stat()
    card = {
        "schema": SCHEMA, "label": args.label, "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_head": git_head(),
        "db": {"path": str(db), "bytes": stat.st_size,
               "mtime": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
               "sha256": (worker.get("database_before") or {}).get("sha256")},
        "complete": complete, "metrics": values, "comparison": comparison,
        "coverage_error": coverage.get("_error"),
        "regressions": [key for key, row in comparison.items() if row["regressed"]],
        "search_evidence_complete": worker.get("evidence_complete") is True,
        "search_errors": worker.get("errors", []), "transition_sample_size": search["_transition_sample_size"],
        "counts": coverage["_counts"], "holdout_read": False, "read_only": True,
        "human_approval_claim": False, "release_readiness_claim": False,
    }
    (out_dir / "scorecard.json").write_text(json.dumps(card, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "scorecard.md").write_text(markdown(card), encoding="utf-8")
    if complete and not args.no_history:
        args.history.parent.mkdir(parents=True, exist_ok=True)
        with args.history.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"label": args.label, "generated_at": card["generated_at"],
                                     "git_head": card["git_head"], "db": card["db"],
                                     "complete": complete, "metrics": values},
                                    ensure_ascii=False) + "\n")
    print(json.dumps({"scorecard": str(out_dir / "scorecard.json"), "regressions": card["regressions"],
                      "complete": complete, "search_evidence_complete": card["search_evidence_complete"]},
                     ensure_ascii=False))
    return 0 if complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
