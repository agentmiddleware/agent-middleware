"""Shared models for PostgreSQL gateway vs direct-provider load comparison.

This module is imported by ``check_load_comparison.py`` and the opt-in
``tests/test_postgres_load_comparison.py`` suite. It does not start workers or
touch a database on import.
"""

from __future__ import annotations

import json
import math
import os
import platform
import statistics
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

SCHEMA_VERSION = 1
REPORT_KIND = "postgres_load_comparison"

# Pinned workload for release-comparable reports. A candidate that changes these
# values is not comparable to an approved reference and must fail the check.
DEFAULT_CONCURRENCY_LEVELS = (1, 10, 50)
DEFAULT_REPETITIONS = 3
DEFAULT_MIN_REQUESTS = 1000
DEFAULT_WORKER_COUNT = 2
DEFAULT_PARTNER_DELAY_MS = 5
DEFAULT_REQUEST_SIZE_BYTES = 64
DEFAULT_RATE_LIMIT_POSTURE = "disabled"

SCENARIO_SHARED_PERMIT = "shared_permit"
SCENARIO_SEPARATE_PERMITS = "separate_permits"
SCENARIO_COMPLETED_KEY_REPLAY = "completed_key_replay"
SCENARIO_SAME_KEY_RACE = "same_key_race"
DEFAULT_SCENARIOS = (
    SCENARIO_SHARED_PERMIT,
    SCENARIO_SEPARATE_PERMITS,
    SCENARIO_COMPLETED_KEY_REPLAY,
    SCENARIO_SAME_KEY_RACE,
)

PATH_DIRECT = "direct"
PATH_GOVERNED = "governed"
DEFAULT_PATHS = (PATH_DIRECT, PATH_GOVERNED)

# Proposed release gates (enforced only after a reviewed same-machine reference).
THROUGHPUT_FLOOR_RATIO = 0.90
P95_CEILING_RATIO = 1.20


@dataclass(frozen=True)
class WorkloadSpec:
    concurrency_levels: tuple[int, ...] = DEFAULT_CONCURRENCY_LEVELS
    repetitions: int = DEFAULT_REPETITIONS
    min_requests_per_rep: int = DEFAULT_MIN_REQUESTS
    scenarios: tuple[str, ...] = DEFAULT_SCENARIOS
    paths: tuple[str, ...] = DEFAULT_PATHS
    worker_count: int = DEFAULT_WORKER_COUNT
    partner_delay_ms: int = DEFAULT_PARTNER_DELAY_MS
    request_size_bytes: int = DEFAULT_REQUEST_SIZE_BYTES
    rate_limit_posture: str = DEFAULT_RATE_LIMIT_POSTURE

    def case_ids(self) -> tuple[str, ...]:
        return tuple(
            case_id(scenario=scenario, concurrency=concurrency, path=path)
            for scenario in self.scenarios
            for concurrency in self.concurrency_levels
            for path in self.paths
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "concurrency_levels": list(self.concurrency_levels),
            "repetitions": self.repetitions,
            "min_requests_per_rep": self.min_requests_per_rep,
            "scenarios": list(self.scenarios),
            "paths": list(self.paths),
            "worker_count": self.worker_count,
            "partner_delay_ms": self.partner_delay_ms,
            "request_size_bytes": self.request_size_bytes,
            "rate_limit_posture": self.rate_limit_posture,
        }

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> WorkloadSpec:
        return cls(
            concurrency_levels=tuple(int(v) for v in payload["concurrency_levels"]),
            repetitions=int(payload["repetitions"]),
            min_requests_per_rep=int(payload["min_requests_per_rep"]),
            scenarios=tuple(str(v) for v in payload["scenarios"]),
            paths=tuple(str(v) for v in payload["paths"]),
            worker_count=int(payload["worker_count"]),
            partner_delay_ms=int(payload["partner_delay_ms"]),
            request_size_bytes=int(payload["request_size_bytes"]),
            rate_limit_posture=str(payload["rate_limit_posture"]),
        )


def case_id(*, scenario: str, concurrency: int, path: str) -> str:
    return f"{scenario}_c{concurrency}_{path}"


@dataclass
class AccountingCounts:
    unique_operations: int
    provider_calls: int
    effects: int
    debit_rows: int
    permit_spend: str
    signed_receipts: int
    intentional_replays: int = 0
    accounting_errors: int = 0
    in_progress_responses: int = 0
    unexpected_failures: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> AccountingCounts:
        return cls(
            unique_operations=int(payload["unique_operations"]),
            provider_calls=int(payload["provider_calls"]),
            effects=int(payload["effects"]),
            debit_rows=int(payload["debit_rows"]),
            permit_spend=str(payload["permit_spend"]),
            signed_receipts=int(payload["signed_receipts"]),
            intentional_replays=int(payload.get("intentional_replays", 0)),
            accounting_errors=int(payload.get("accounting_errors", 0)),
            in_progress_responses=int(payload.get("in_progress_responses", 0)),
            unexpected_failures=int(payload.get("unexpected_failures", 0)),
        )


@dataclass
class RepetitionSample:
    rep: int
    total_requests: int
    success_count: int
    error_count: int
    elapsed_seconds: float
    throughput_rps: float
    successful_ops_rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    error_classes: dict[str, int] = field(default_factory=dict)
    accounting: AccountingCounts | None = None
    # Present when a sample is rejected before comparison (never treat as success).
    rejected_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "rep": self.rep,
            "total_requests": self.total_requests,
            "success_count": self.success_count,
            "error_count": self.error_count,
            "elapsed_seconds": self.elapsed_seconds,
            "throughput_rps": self.throughput_rps,
            "successful_ops_rps": self.successful_ops_rps,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "p99_ms": self.p99_ms,
            "error_classes": dict(self.error_classes),
            "rejected_reason": self.rejected_reason,
        }
        if self.accounting is not None:
            payload["accounting"] = self.accounting.to_dict()
        return payload

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> RepetitionSample:
        accounting_payload = payload.get("accounting")
        return cls(
            rep=int(payload["rep"]),
            total_requests=int(payload["total_requests"]),
            success_count=int(payload["success_count"]),
            error_count=int(payload["error_count"]),
            elapsed_seconds=float(payload["elapsed_seconds"]),
            throughput_rps=float(payload["throughput_rps"]),
            successful_ops_rps=float(payload["successful_ops_rps"]),
            p50_ms=float(payload["p50_ms"]),
            p95_ms=float(payload["p95_ms"]),
            p99_ms=float(payload["p99_ms"]),
            error_classes={
                str(k): int(v)
                for k, v in dict(payload.get("error_classes") or {}).items()
            },
            accounting=(
                AccountingCounts.from_mapping(accounting_payload)
                if isinstance(accounting_payload, Mapping)
                else None
            ),
            rejected_reason=(
                None
                if payload.get("rejected_reason") in (None, "")
                else str(payload["rejected_reason"])
            ),
        )


@dataclass
class CaseResult:
    case_id: str
    scenario: str
    concurrency: int
    path: str
    repetitions: list[RepetitionSample]

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "scenario": self.scenario,
            "concurrency": self.concurrency,
            "path": self.path,
            "repetitions": [rep.to_dict() for rep in self.repetitions],
        }

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> CaseResult:
        return cls(
            case_id=str(payload["case_id"]),
            scenario=str(payload["scenario"]),
            concurrency=int(payload["concurrency"]),
            path=str(payload["path"]),
            repetitions=[
                RepetitionSample.from_mapping(item)
                for item in payload.get("repetitions") or []
            ],
        )


@dataclass
class ComparisonReport:
    commit: str
    hardware: dict[str, Any]
    database: dict[str, Any]
    pool: dict[str, Any]
    workload: WorkloadSpec
    cases: list[CaseResult]
    direct_overhead: dict[str, Any]
    localhost: bool = True
    skipped_database: bool = False
    schema_version: int = SCHEMA_VERSION
    kind: str = REPORT_KIND

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "kind": self.kind,
            "commit": self.commit,
            "localhost": self.localhost,
            "skipped_database": self.skipped_database,
            "hardware": dict(self.hardware),
            "database": dict(self.database),
            "pool": dict(self.pool),
            "worker_count": self.workload.worker_count,
            "request_size_bytes": self.workload.request_size_bytes,
            "rate_limit_posture": self.workload.rate_limit_posture,
            "partner_delay_ms": self.workload.partner_delay_ms,
            "workload": self.workload.to_dict(),
            "cases": [case.to_dict() for case in self.cases],
            "direct_overhead": dict(self.direct_overhead),
        }

    def write_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def percentile_ms(latencies_ms: Sequence[float], fraction: float) -> float:
    if not latencies_ms:
        return 0.0
    ordered = sorted(float(value) for value in latencies_ms)
    index = int(len(ordered) * fraction)
    if index >= len(ordered):
        return ordered[-1]
    return ordered[index]


def build_repetition_from_latencies(
    *,
    rep: int,
    latencies_ms: Sequence[float],
    elapsed_seconds: float,
    success_count: int,
    error_count: int,
    error_classes: Mapping[str, int] | None = None,
    accounting: AccountingCounts | None = None,
    rejected_reason: str | None = None,
) -> RepetitionSample:
    total_requests = len(latencies_ms)
    throughput = (
        total_requests / elapsed_seconds
        if elapsed_seconds > 0 and total_requests
        else 0.0
    )
    successful_ops = success_count / elapsed_seconds if elapsed_seconds > 0 else 0.0
    return RepetitionSample(
        rep=rep,
        total_requests=total_requests,
        success_count=success_count,
        error_count=error_count,
        elapsed_seconds=elapsed_seconds,
        throughput_rps=throughput,
        successful_ops_rps=successful_ops,
        p50_ms=percentile_ms(latencies_ms, 0.50),
        p95_ms=percentile_ms(latencies_ms, 0.95),
        p99_ms=percentile_ms(latencies_ms, 0.99),
        error_classes=dict(error_classes or {}),
        accounting=accounting,
        rejected_reason=rejected_reason,
    )


def git_commit_sha(repo_root: Path | None = None) -> str:
    cwd = str(repo_root) if repo_root is not None else None
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return completed.stdout.strip() or "unknown"


def hardware_facts() -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count(),
    }


def reconcile_accounting(
    *,
    scenario: str,
    unique_operations: int,
    provider_calls: int,
    effects: int,
    debit_rows: int,
    permit_spend: str,
    signed_receipts: int,
    intentional_replays: int,
    in_progress_responses: int,
    path: str,
) -> AccountingCounts:
    """Compare observed counts to the expected shape for one scenario.

    Expected in-progress responses are never treated as completed operations.
    Intentional replays are counted separately and must not create new effects
    or debits on the governed path.
    """
    errors = 0
    if unique_operations < 0 or intentional_replays < 0 or in_progress_responses < 0:
        errors += 1

    if scenario in {SCENARIO_SHARED_PERMIT, SCENARIO_SEPARATE_PERMITS}:
        expected_effects = unique_operations
        expected_provider = unique_operations
        expected_debits = unique_operations if path == PATH_GOVERNED else 0
        expected_receipts = unique_operations if path == PATH_GOVERNED else 0
        expected_replays = 0
        expected_in_progress = 0
    elif scenario == SCENARIO_COMPLETED_KEY_REPLAY:
        # One completed unique op plus intentional same-key replays.
        expected_effects = unique_operations
        expected_provider = unique_operations
        expected_debits = unique_operations if path == PATH_GOVERNED else 0
        expected_receipts = unique_operations if path == PATH_GOVERNED else 0
        expected_replays = intentional_replays
        expected_in_progress = 0
        if intentional_replays < 1:
            errors += 1
    elif scenario == SCENARIO_SAME_KEY_RACE:
        expected_effects = unique_operations
        expected_provider = unique_operations
        expected_debits = unique_operations if path == PATH_GOVERNED else 0
        expected_receipts = unique_operations if path == PATH_GOVERNED else 0
        expected_replays = intentional_replays
        expected_in_progress = in_progress_responses
        if unique_operations != 1:
            errors += 1
    else:
        errors += 1
        expected_effects = unique_operations
        expected_provider = unique_operations
        expected_debits = unique_operations if path == PATH_GOVERNED else 0
        expected_receipts = unique_operations if path == PATH_GOVERNED else 0
        expected_replays = intentional_replays
        expected_in_progress = in_progress_responses

    if provider_calls != expected_provider:
        errors += 1
    if effects != expected_effects:
        errors += 1
    if debit_rows != expected_debits:
        errors += 1
    if signed_receipts != expected_receipts:
        errors += 1
    if intentional_replays != expected_replays and scenario != SCENARIO_SAME_KEY_RACE:
        # same_key_race may observe a mix of in-progress and replay; both are
        # non-completed observations and must not inflate unique_operations.
        if scenario != SCENARIO_COMPLETED_KEY_REPLAY:
            errors += 1
    if scenario == SCENARIO_SAME_KEY_RACE and expected_in_progress < 0:
        errors += 1
    if path == PATH_GOVERNED:
        try:
            spend_value = float(permit_spend)
        except (TypeError, ValueError):
            errors += 1
            spend_value = -1.0
        if spend_value != float(expected_debits):
            errors += 1
    elif permit_spend not in {"0", "0.0", "0.00000000"}:
        errors += 1

    return AccountingCounts(
        unique_operations=unique_operations,
        provider_calls=provider_calls,
        effects=effects,
        debit_rows=debit_rows,
        permit_spend=str(permit_spend),
        signed_receipts=signed_receipts,
        intentional_replays=intentional_replays,
        accounting_errors=errors,
        in_progress_responses=in_progress_responses,
        unexpected_failures=0,
    )


def reject_sample_reason(
    *,
    elapsed_seconds: float,
    total_requests: int,
    min_requests: int,
    accounting: AccountingCounts | None,
    treated_in_progress_as_completed: bool = False,
) -> str | None:
    if total_requests < min_requests:
        return "insufficient_requests"
    if elapsed_seconds <= 0:
        return "invalid_elapsed_seconds"
    if treated_in_progress_as_completed:
        return "in_progress_counted_as_completed"
    if accounting is None:
        return "missing_accounting"
    if accounting.accounting_errors:
        return "accounting_mismatch"
    if accounting.unexpected_failures:
        return "unexpected_failures"
    return None


def compute_direct_overhead(
    cases: Sequence[CaseResult],
) -> dict[str, Any]:
    """Median governed/direct ratios per concurrency, reported separately."""
    by_key: dict[tuple[str, int], dict[str, list[float]]] = {}
    for case in cases:
        accepted = [
            rep
            for rep in case.repetitions
            if rep.rejected_reason is None and rep.elapsed_seconds > 0
        ]
        if not accepted:
            continue
        key = (case.scenario, case.concurrency)
        bucket = by_key.setdefault(key, {"direct": [], "governed": []})
        throughputs = [rep.throughput_rps for rep in accepted]
        bucket[case.path].append(statistics.median(throughputs))

    rows: list[dict[str, Any]] = []
    for (scenario, concurrency), bucket in sorted(by_key.items()):
        if not bucket["direct"] or not bucket["governed"]:
            continue
        direct = statistics.median(bucket["direct"])
        governed = statistics.median(bucket["governed"])
        ratio = (governed / direct) if direct > 0 else None
        rows.append(
            {
                "scenario": scenario,
                "concurrency": concurrency,
                "direct_median_throughput_rps": direct,
                "governed_median_throughput_rps": governed,
                "governed_over_direct_ratio": ratio,
            }
        )
    return {"per_case": rows, "note": "direct baseline is not the release gate"}


def load_report(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("report root must be a JSON object")
    return payload


def parse_report(payload: Mapping[str, Any]) -> ComparisonReport:
    workload = WorkloadSpec.from_mapping(payload["workload"])
    return ComparisonReport(
        commit=str(payload.get("commit", "unknown")),
        hardware=dict(payload.get("hardware") or {}),
        database=dict(payload.get("database") or {}),
        pool=dict(payload.get("pool") or {}),
        workload=workload,
        cases=[CaseResult.from_mapping(item) for item in payload.get("cases") or []],
        direct_overhead=dict(payload.get("direct_overhead") or {}),
        localhost=bool(payload.get("localhost", True)),
        skipped_database=bool(payload.get("skipped_database", False)),
        schema_version=int(payload.get("schema_version", SCHEMA_VERSION)),
        kind=str(payload.get("kind", REPORT_KIND)),
    )


def _median(values: Sequence[float]) -> float:
    if not values:
        raise ValueError("median requires at least one value")
    return float(statistics.median(values))


def _accepted_reps(case: CaseResult) -> list[RepetitionSample]:
    return [rep for rep in case.repetitions if rep.rejected_reason is None]


@dataclass(frozen=True)
class CheckFinding:
    code: str
    detail: str


def validate_report_structure(
    report: ComparisonReport,
    *,
    expected_workload: WorkloadSpec | None = None,
) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    if report.kind != REPORT_KIND:
        findings.append(CheckFinding("kind", f"unexpected kind {report.kind!r}"))
    if report.schema_version != SCHEMA_VERSION:
        findings.append(
            CheckFinding(
                "schema_version",
                f"unsupported schema_version {report.schema_version}",
            )
        )
    if report.skipped_database:
        findings.append(CheckFinding("skipped_database", "database suite was skipped"))
    if not report.localhost:
        findings.append(
            CheckFinding("localhost", "report must identify localhost conditions")
        )
    if not report.direct_overhead or "per_case" not in report.direct_overhead:
        findings.append(
            CheckFinding(
                "direct_overhead",
                "direct-call overhead must be reported separately",
            )
        )

    workload = expected_workload or report.workload
    if report.workload.to_dict() != workload.to_dict():
        findings.append(
            CheckFinding("workload", "workload does not match the pinned baseline")
        )

    expected_ids = set(workload.case_ids())
    seen_ids = {case.case_id for case in report.cases}
    missing = sorted(expected_ids - seen_ids)
    extra = sorted(seen_ids - expected_ids)
    if missing:
        findings.append(
            CheckFinding("missing_case", f"missing cases: {', '.join(missing)}")
        )
    if extra:
        findings.append(
            CheckFinding("extra_case", f"unexpected cases: {', '.join(extra)}")
        )

    for case in report.cases:
        if case.case_id != case_id(
            scenario=case.scenario, concurrency=case.concurrency, path=case.path
        ):
            findings.append(
                CheckFinding(
                    "case_id",
                    f"case_id {case.case_id!r} does not match scenario/path/concurrency",
                )
            )
        if len(case.repetitions) != workload.repetitions:
            findings.append(
                CheckFinding(
                    "repetitions",
                    f"{case.case_id}: expected {workload.repetitions} repetitions, "
                    f"got {len(case.repetitions)}",
                )
            )
        for rep in case.repetitions:
            if rep.total_requests < workload.min_requests_per_rep:
                findings.append(
                    CheckFinding(
                        "min_requests",
                        f"{case.case_id} rep {rep.rep}: fewer than "
                        f"{workload.min_requests_per_rep} measured requests",
                    )
                )
            if rep.elapsed_seconds <= 0 and rep.rejected_reason is None:
                findings.append(
                    CheckFinding(
                        "elapsed",
                        f"{case.case_id} rep {rep.rep}: invalid elapsed_seconds",
                    )
                )
            if rep.rejected_reason is not None:
                findings.append(
                    CheckFinding(
                        "rejected_sample",
                        f"{case.case_id} rep {rep.rep}: {rep.rejected_reason}",
                    )
                )
                continue
            if rep.accounting is None:
                findings.append(
                    CheckFinding(
                        "accounting",
                        f"{case.case_id} rep {rep.rep}: missing accounting block",
                    )
                )
                continue
            if rep.accounting.accounting_errors:
                findings.append(
                    CheckFinding(
                        "accounting_mismatch",
                        f"{case.case_id} rep {rep.rep}: accounting_errors="
                        f"{rep.accounting.accounting_errors}",
                    )
                )
            if rep.accounting.unexpected_failures:
                findings.append(
                    CheckFinding(
                        "unexpected_failures",
                        f"{case.case_id} rep {rep.rep}: unexpected_failures="
                        f"{rep.accounting.unexpected_failures}",
                    )
                )
            if rep.error_count and case.path == PATH_GOVERNED:
                # Shared/separate permit paths require zero unexpected failures.
                if case.scenario in {
                    SCENARIO_SHARED_PERMIT,
                    SCENARIO_SEPARATE_PERMITS,
                }:
                    findings.append(
                        CheckFinding(
                            "unexpected_failures",
                            f"{case.case_id} rep {rep.rep}: error_count="
                            f"{rep.error_count}",
                        )
                    )
    return findings


def validate_release_limits(
    candidate: ComparisonReport,
    reference: ComparisonReport,
    *,
    throughput_floor: float = THROUGHPUT_FLOOR_RATIO,
    p95_ceiling: float = P95_CEILING_RATIO,
) -> list[CheckFinding]:
    findings: list[CheckFinding] = []
    reference_by_id = {case.case_id: case for case in reference.cases}
    for case in candidate.cases:
        if case.path != PATH_GOVERNED:
            continue
        ref_case = reference_by_id.get(case.case_id)
        if ref_case is None:
            findings.append(
                CheckFinding("missing_case", f"reference lacks {case.case_id}")
            )
            continue
        cand_reps = _accepted_reps(case)
        ref_reps = _accepted_reps(ref_case)
        if len(cand_reps) != candidate.workload.repetitions:
            findings.append(
                CheckFinding(
                    "incomplete_case",
                    f"{case.case_id}: candidate lacks three accepted measurements",
                )
            )
            continue
        if len(ref_reps) != reference.workload.repetitions:
            findings.append(
                CheckFinding(
                    "incomplete_case",
                    f"{case.case_id}: reference lacks three accepted measurements",
                )
            )
            continue
        cand_throughput = _median([rep.throughput_rps for rep in cand_reps])
        ref_throughput = _median([rep.throughput_rps for rep in ref_reps])
        cand_p95 = _median([rep.p95_ms for rep in cand_reps])
        ref_p95 = _median([rep.p95_ms for rep in ref_reps])
        if ref_throughput <= 0 or ref_p95 <= 0:
            findings.append(
                CheckFinding(
                    "reference_sample",
                    f"{case.case_id}: reference medians are not usable",
                )
            )
            continue
        floor = ref_throughput * throughput_floor
        ceiling = ref_p95 * p95_ceiling
        # Boundary values pass: exactly at the floor/ceiling is allowed.
        if cand_throughput + 1e-12 < floor:
            findings.append(
                CheckFinding(
                    "throughput_floor",
                    f"{case.case_id}: median throughput {cand_throughput:.6f} "
                    f"< {throughput_floor:.0%} of reference {ref_throughput:.6f}",
                )
            )
        if cand_p95 - 1e-12 > ceiling:
            findings.append(
                CheckFinding(
                    "p95_ceiling",
                    f"{case.case_id}: median p95 {cand_p95:.6f} "
                    f"> {p95_ceiling:.0%} of reference {ref_p95:.6f}",
                )
            )
    return findings


def compare_reports(
    candidate_payload: Mapping[str, Any],
    reference_payload: Mapping[str, Any],
) -> list[CheckFinding]:
    candidate = parse_report(candidate_payload)
    reference = parse_report(reference_payload)
    findings = validate_report_structure(
        candidate, expected_workload=reference.workload
    )
    findings.extend(validate_report_structure(reference))
    if candidate.workload.to_dict() != reference.workload.to_dict():
        findings.append(
            CheckFinding(
                "altered_workload",
                "candidate workload differs from the approved reference",
            )
        )
    findings.extend(validate_release_limits(candidate, reference))
    # Deduplicate while preserving order.
    seen: set[tuple[str, str]] = set()
    unique: list[CheckFinding] = []
    for finding in findings:
        key = (finding.code, finding.detail)
        if key in seen:
            continue
        seen.add(key)
        unique.append(finding)
    return unique


def nearly_equal(left: float, right: float, *, rel: float = 1e-9) -> bool:
    return math.isclose(left, right, rel_tol=rel, abs_tol=1e-12)
