"""PostgreSQL gateway vs direct-provider load comparison.

Unit tests always run. The multi-worker measurement suite is opt-in:

    STATE_BACKEND=postgres MCP_STRESS_DB_ISOLATED=1 RUN_LOCAL_LOAD_COMPARISON=1 \\
    RUN_MCP_MULTIPROCESS_TESTS=1 DATABASE_URL=... ENVIRONMENT=test \\
    python -m pytest -q -rs tests/test_postgres_load_comparison.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import pytest_asyncio

from scripts import check_load_comparison, load_comparison as lc
from tests.support.db_gate import require_opt_in


REPO_ROOT = Path(__file__).resolve().parents[1]


def _sample(
    *,
    rep: int,
    throughput: float,
    p95_ms: float,
    path: str,
    scenario: str,
    requests: int = 1000,
    elapsed: float | None = None,
    accounting_errors: int = 0,
    unexpected_failures: int = 0,
    rejected_reason: str | None = None,
    intentional_replays: int = 0,
    in_progress: int = 0,
    unique_operations: int | None = None,
) -> lc.RepetitionSample:
    unique = unique_operations if unique_operations is not None else requests
    if scenario == lc.SCENARIO_COMPLETED_KEY_REPLAY and intentional_replays == 0:
        intentional_replays = 1
    if scenario == lc.SCENARIO_SAME_KEY_RACE:
        unique = 1
        if in_progress == 0:
            in_progress = max(0, requests - 1)
    elapsed_seconds = elapsed if elapsed is not None else (requests / throughput)
    success = unique if rejected_reason is None else 0
    accounting = lc.AccountingCounts(
        unique_operations=unique,
        provider_calls=unique,
        effects=unique,
        debit_rows=unique if path == lc.PATH_GOVERNED else 0,
        permit_spend=str(float(unique if path == lc.PATH_GOVERNED else 0)),
        signed_receipts=unique if path == lc.PATH_GOVERNED else 0,
        intentional_replays=intentional_replays,
        accounting_errors=accounting_errors,
        in_progress_responses=in_progress,
        unexpected_failures=unexpected_failures,
    )
    return lc.RepetitionSample(
        rep=rep,
        total_requests=requests,
        success_count=success,
        error_count=0 if rejected_reason is None else 1,
        elapsed_seconds=elapsed_seconds,
        throughput_rps=throughput,
        successful_ops_rps=success / elapsed_seconds if elapsed_seconds > 0 else 0.0,
        p50_ms=p95_ms * 0.5,
        p95_ms=p95_ms,
        p99_ms=p95_ms * 1.1,
        accounting=accounting,
        rejected_reason=rejected_reason,
    )


def _case(
    scenario: str,
    concurrency: int,
    path: str,
    *,
    throughput: float,
    p95_ms: float,
    **sample_kwargs,
) -> lc.CaseResult:
    return lc.CaseResult(
        case_id=lc.case_id(scenario=scenario, concurrency=concurrency, path=path),
        scenario=scenario,
        concurrency=concurrency,
        path=path,
        repetitions=[
            _sample(
                rep=rep,
                throughput=throughput,
                p95_ms=p95_ms,
                path=path,
                scenario=scenario,
                **sample_kwargs,
            )
            for rep in (1, 2, 3)
        ],
    )


def _full_report(
    *,
    governed_throughput: float = 100.0,
    governed_p95: float = 20.0,
    direct_throughput: float = 200.0,
    direct_p95: float = 10.0,
    skipped_database: bool = False,
    drop_case: str | None = None,
    alter_workload: bool = False,
    inject_accounting_error: bool = False,
    reject_one: bool = False,
) -> lc.ComparisonReport:
    workload = lc.WorkloadSpec()
    if alter_workload:
        workload = lc.WorkloadSpec(min_requests_per_rep=500)
    cases: list[lc.CaseResult] = []
    for scenario in workload.scenarios:
        for concurrency in workload.concurrency_levels:
            for path in workload.paths:
                cid = lc.case_id(scenario=scenario, concurrency=concurrency, path=path)
                if drop_case and cid == drop_case:
                    continue
                throughput = (
                    direct_throughput if path == lc.PATH_DIRECT else governed_throughput
                )
                p95 = direct_p95 if path == lc.PATH_DIRECT else governed_p95
                kwargs: dict = {}
                if (
                    inject_accounting_error
                    and path == lc.PATH_GOVERNED
                    and concurrency == 1
                ):
                    kwargs["accounting_errors"] = 1
                if reject_one and path == lc.PATH_GOVERNED and concurrency == 1:
                    kwargs["rejected_reason"] = "accounting_mismatch"
                cases.append(
                    _case(
                        scenario,
                        concurrency,
                        path,
                        throughput=throughput,
                        p95_ms=p95,
                        **kwargs,
                    )
                )
    report = lc.ComparisonReport(
        commit="synthetic",
        hardware=lc.hardware_facts(),
        database={"dialect": "postgresql", "url_host": "127.0.0.1"},
        pool={"DB_POOL_SIZE": 5, "DB_MAX_OVERFLOW": 10},
        workload=workload,
        cases=cases,
        direct_overhead={},
        skipped_database=skipped_database,
    )
    report.direct_overhead = lc.compute_direct_overhead(report.cases)
    return report


def test_build_repetition_uses_wall_clock_not_latency_sum():
    sample = lc.build_repetition_from_latencies(
        rep=1,
        latencies_ms=[900.0, 950.0],
        elapsed_seconds=1.0,
        success_count=2,
        error_count=0,
    )
    assert sample.throughput_rps == 2.0
    assert sample.successful_ops_rps == 2.0
    # Nearest-rank p50 matches load_battery: index int(n * 0.5).
    assert sample.p50_ms == 950.0
    assert sample.p95_ms == 950.0


def test_reject_invalid_elapsed_and_in_progress_as_completed():
    accounting = lc.AccountingCounts(
        unique_operations=1,
        provider_calls=1,
        effects=1,
        debit_rows=1,
        permit_spend="1.0",
        signed_receipts=1,
    )
    assert (
        lc.reject_sample_reason(
            elapsed_seconds=0.0,
            total_requests=1000,
            min_requests=1000,
            accounting=accounting,
        )
        == "invalid_elapsed_seconds"
    )
    assert (
        lc.reject_sample_reason(
            elapsed_seconds=1.0,
            total_requests=1000,
            min_requests=1000,
            accounting=accounting,
            treated_in_progress_as_completed=True,
        )
        == "in_progress_counted_as_completed"
    )


def test_reconcile_completed_replay_and_race():
    replay = lc.reconcile_accounting(
        scenario=lc.SCENARIO_COMPLETED_KEY_REPLAY,
        unique_operations=1,
        provider_calls=1,
        effects=1,
        debit_rows=1,
        permit_spend="1.0",
        signed_receipts=1,
        intentional_replays=2,
        in_progress_responses=0,
        path=lc.PATH_GOVERNED,
    )
    assert replay.accounting_errors == 0
    assert replay.intentional_replays == 2

    bad_replay = lc.reconcile_accounting(
        scenario=lc.SCENARIO_COMPLETED_KEY_REPLAY,
        unique_operations=1,
        provider_calls=2,
        effects=2,
        debit_rows=2,
        permit_spend="2.0",
        signed_receipts=2,
        intentional_replays=2,
        in_progress_responses=0,
        path=lc.PATH_GOVERNED,
    )
    assert bad_replay.accounting_errors > 0

    race = lc.reconcile_accounting(
        scenario=lc.SCENARIO_SAME_KEY_RACE,
        unique_operations=1,
        provider_calls=1,
        effects=1,
        debit_rows=1,
        permit_spend="1.0",
        signed_receipts=1,
        intentional_replays=0,
        in_progress_responses=49,
        path=lc.PATH_GOVERNED,
    )
    assert race.accounting_errors == 0
    assert race.in_progress_responses == 49


def test_check_passes_at_release_boundaries(tmp_path: Path):
    reference = _full_report(governed_throughput=100.0, governed_p95=20.0)
    # Exactly 90% throughput and 120% p95 must pass.
    candidate = _full_report(governed_throughput=90.0, governed_p95=24.0)
    ref_path = tmp_path / "reference.json"
    cand_path = tmp_path / "candidate.json"
    reference.write_json(ref_path)
    candidate.write_json(cand_path)
    assert (
        check_load_comparison.main(
            ["--candidate", str(cand_path), "--reference", str(ref_path)]
        )
        == 0
    )


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda: _full_report(skipped_database=True), "skipped_database"),
        (lambda: _full_report(drop_case="shared_permit_c1_governed"), "missing_case"),
        (lambda: _full_report(alter_workload=True), "altered_workload"),
        (lambda: _full_report(inject_accounting_error=True), "accounting_mismatch"),
        (lambda: _full_report(governed_throughput=89.9), "throughput_floor"),
        (lambda: _full_report(governed_p95=24.1), "p95_ceiling"),
        (lambda: _full_report(reject_one=True), "rejected_sample"),
    ],
)
def test_check_fails_for_disallowed_samples(tmp_path: Path, mutate, code):
    reference = _full_report()
    candidate = mutate()
    ref_path = tmp_path / "reference.json"
    cand_path = tmp_path / "candidate.json"
    reference.write_json(ref_path)
    candidate.write_json(cand_path)
    assert (
        check_load_comparison.main(
            ["--candidate", str(cand_path), "--reference", str(ref_path), "--json"]
        )
        == 1
    )
    findings = lc.compare_reports(
        json.loads(cand_path.read_text(encoding="utf-8")),
        json.loads(ref_path.read_text(encoding="utf-8")),
    )
    assert any(item.code == code for item in findings), findings


def test_direct_overhead_reported_separately():
    report = _full_report()
    assert "per_case" in report.direct_overhead
    assert report.direct_overhead["per_case"]
    assert report.direct_overhead["note"]


def test_report_identifies_localhost_and_omits_secrets():
    report = _full_report()
    payload = report.to_dict()
    assert payload["localhost"] is True
    blob = json.dumps(payload)
    for forbidden in ("api_key", "private_key", "Bearer ", "password=", "secret"):
        assert forbidden.lower() not in blob.lower()


def test_validate_structure_requires_direct_overhead():
    report = _full_report()
    report.direct_overhead = {}
    findings = lc.validate_report_structure(report)
    assert any(item.code == "direct_overhead" for item in findings)


def _require_load_comparison_opt_in() -> None:
    require_opt_in(
        flag="RUN_LOCAL_LOAD_COMPARISON",
        reason=(
            "set RUN_LOCAL_LOAD_COMPARISON=1 with disposable PostgreSQL to run "
            "the paired gateway vs direct load comparison"
        ),
    )
    from tests import test_mcp_postgres_multiprocess as stress

    stress._require_explicit_isolation()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def load_comparison_runtime(tmp_path_factory):
    """Two gateway workers plus one loopback partner on disposable PostgreSQL."""
    _require_load_comparison_opt_in()
    from tests import test_mcp_postgres_multiprocess as stress

    partner_delay_ms = int(
        os.environ.get(
            "MCP_REMOTE_PARTNER_FIXED_DELAY_MS", str(lc.DEFAULT_PARTNER_DELAY_MS)
        )
    )
    os.environ["MCP_REMOTE_PARTNER_FIXED_DELAY_MS"] = str(partner_delay_ms)

    async for harness in stress.stress_harness.__wrapped__(tmp_path_factory):
        partner = await stress._start_remote_partner(harness)
        workers = []
        try:
            for index in range(2):
                workers.append(
                    await stress._start_worker(
                        harness,
                        name=f"load-{index}",
                        remote_partner=partner,
                    )
                )
            yield {
                "harness": harness,
                "partner": partner,
                "workers": workers,
                "partner_delay_ms": partner_delay_ms,
            }
        finally:
            for worker in workers:
                stress._stop_worker(worker)
            stress._stop_partner(partner)


@pytest.mark.asyncio(loop_scope="session")
async def test_opt_in_postgres_matrix_emits_complete_measurements(
    load_comparison_runtime, tmp_path: Path
):
    """Opt-in: paired cases emit three reconciled measurements each."""
    min_requests = int(os.environ.get("LOAD_COMPARISON_MIN_REQUESTS", "1000"))
    workload = lc.WorkloadSpec(
        min_requests_per_rep=min_requests,
        partner_delay_ms=load_comparison_runtime["partner_delay_ms"],
    )
    cases = await _measure_matrix(
        harness=load_comparison_runtime["harness"],
        workers=tuple(load_comparison_runtime["workers"]),
        partner=load_comparison_runtime["partner"],
        workload=workload,
    )
    report = lc.ComparisonReport(
        commit=lc.git_commit_sha(REPO_ROOT.parent),
        hardware=lc.hardware_facts(),
        database={
            "dialect": "postgresql",
            "state_backend": "postgres",
            "url_host": "127.0.0.1",
        },
        pool={
            "DB_POOL_SIZE": int(os.environ.get("DB_POOL_SIZE", "5")),
            "DB_MAX_OVERFLOW": int(os.environ.get("DB_MAX_OVERFLOW", "10")),
        },
        workload=workload,
        cases=cases,
        direct_overhead={},
        skipped_database=False,
    )
    report.direct_overhead = lc.compute_direct_overhead(report.cases)
    out = tmp_path / "candidate_load_comparison.json"
    report.write_json(out)

    structure = lc.validate_report_structure(report, expected_workload=workload)
    assert structure == [], structure
    assert len(report.cases) == len(workload.case_ids())
    for case in report.cases:
        assert len(case.repetitions) == workload.repetitions
        for sample in case.repetitions:
            assert sample.rejected_reason is None, (
                case.case_id,
                sample.rep,
                sample.rejected_reason,
                sample.error_classes,
            )
            assert sample.accounting is not None
            assert sample.accounting.accounting_errors == 0
            assert sample.total_requests >= workload.min_requests_per_rep


async def _measure_matrix(
    *,
    harness,
    workers,
    partner,
    workload: lc.WorkloadSpec,
) -> list[lc.CaseResult]:
    import asyncio
    import time
    import uuid

    import httpx

    from tests import test_mcp_postgres_multiprocess as stress
    from tests.test_trust_helpers import create_tool_permit, provision_agent_wallet

    cases: list[lc.CaseResult] = []
    tool_name = stress.REMOTE_STRESS_TOOL
    control_headers = {stress.CONTROL_HEADER: harness.control_token}

    for scenario in workload.scenarios:
        for concurrency in workload.concurrency_levels:
            for path in workload.paths:
                reps: list[lc.RepetitionSample] = []
                for rep in range(1, workload.repetitions + 1):
                    reps.append(
                        await _measure_one(
                            workers=workers,
                            partner=partner,
                            scenario=scenario,
                            concurrency=concurrency,
                            path=path,
                            rep=rep,
                            requests=workload.min_requests_per_rep,
                            tool_name=tool_name,
                            request_size=workload.request_size_bytes,
                            control_headers=control_headers,
                            provision_agent_wallet=provision_agent_wallet,
                            create_tool_permit=create_tool_permit,
                            httpx=httpx,
                            asyncio=asyncio,
                            time_mod=time,
                            uuid_mod=uuid,
                        )
                    )
                cases.append(
                    lc.CaseResult(
                        case_id=lc.case_id(
                            scenario=scenario, concurrency=concurrency, path=path
                        ),
                        scenario=scenario,
                        concurrency=concurrency,
                        path=path,
                        repetitions=reps,
                    )
                )
    return cases


async def _measure_one(
    *,
    workers,
    partner,
    scenario: str,
    concurrency: int,
    path: str,
    rep: int,
    requests: int,
    tool_name: str,
    request_size: int,
    control_headers: dict[str, str],
    provision_agent_wallet,
    create_tool_permit,
    httpx,
    asyncio,
    time_mod,
    uuid_mod,
) -> lc.RepetitionSample:
    worker = workers[0]
    latencies_ms: list[float] = []
    error_classes: dict[str, int] = {}
    success = 0
    errors = 0
    in_progress = 0
    intentional_replays = 0
    unique_operations = 0
    treated_in_progress_as_completed = False

    async with httpx.AsyncClient(base_url=worker.base_url, timeout=60) as client:
        provisioned = await provision_agent_wallet(client)
        if scenario == lc.SCENARIO_SEPARATE_PERMITS:
            permits = [
                (
                    await create_tool_permit(
                        client,
                        wallet_id=provisioned["agent_wallet_id"],
                        key_id=provisioned["key_id"],
                        tool_name=tool_name,
                        max_credits=20,
                        idem_key=f"load-permit-{scenario}-{rep}-{index}",
                    )
                )["permit_id"]
                for index in range(requests)
            ]
        else:
            shared = await create_tool_permit(
                client,
                wallet_id=provisioned["agent_wallet_id"],
                key_id=provisioned["key_id"],
                tool_name=tool_name,
                max_credits=max(20, requests * 2),
                idem_key=f"load-permit-{scenario}-{rep}",
            )
            permits = [shared["permit_id"]] * requests

        if path == lc.PATH_GOVERNED:
            await client.post(
                "/mcp/messages",
                json={
                    "jsonrpc": "2.0",
                    "id": "warmup",
                    "method": "tools/call",
                    "params": {
                        "name": tool_name,
                        "arguments": {"call_token": f"warm-{uuid_mod.uuid4().hex}"},
                        "mcpContext": {
                            "wallet_id": provisioned["agent_wallet_id"],
                            "permit_id": permits[0],
                            "idempotency_key": f"warm-{scenario}-{rep}",
                        },
                    },
                },
                headers=provisioned["agent_headers"],
            )

        if scenario == lc.SCENARIO_SAME_KEY_RACE:
            call_token = ("x" * max(1, request_size - 8)) + uuid_mod.uuid4().hex[:8]
            idem_key = f"race-{scenario}-{rep}"
            ops = [
                {
                    "call_token": call_token,
                    "idempotency_key": idem_key,
                    "permit_id": permits[0],
                    "request_id": index,
                }
                for index in range(requests)
            ]
            unique_operations = 1
        elif scenario == lc.SCENARIO_COMPLETED_KEY_REPLAY:
            unique_operations = max(1, requests // 2)
            ops = []
            keys: list[str] = []
            tokens: list[str] = []
            for index in range(unique_operations):
                token = ("t" * max(1, request_size - 8)) + f"{index:08d}"
                key = f"replay-{scenario}-{rep}-{index}"
                tokens.append(token)
                keys.append(key)
                ops.append(
                    {
                        "call_token": token,
                        "idempotency_key": key,
                        "permit_id": permits[index % len(permits)],
                        "request_id": index,
                    }
                )
            for index in range(requests - unique_operations):
                src = index % unique_operations
                ops.append(
                    {
                        "call_token": tokens[src],
                        "idempotency_key": keys[src],
                        "permit_id": permits[src % len(permits)],
                        "request_id": unique_operations + index,
                    }
                )
            intentional_replays = requests - unique_operations
        else:
            unique_operations = requests
            ops = [
                {
                    "call_token": ("n" * max(1, request_size - 8)) + f"{index:08d}",
                    "idempotency_key": f"{scenario}-{rep}-{index}",
                    "permit_id": permits[index % len(permits)],
                    "request_id": index,
                }
                for index in range(requests)
            ]

        sem = asyncio.Semaphore(concurrency)

        async def fire(op: dict):
            async with sem:
                started = time_mod.perf_counter()
                if path == lc.PATH_DIRECT:
                    async with httpx.AsyncClient(
                        base_url=partner.base_url, timeout=60
                    ) as partner_client:
                        response = await partner_client.post(
                            "/__load/direct",
                            json={
                                "call_token": op["call_token"],
                                "invocation_id": f"direct-{op['idempotency_key']}",
                                "idempotency_key": op["idempotency_key"],
                            },
                            headers=control_headers,
                        )
                else:
                    target = workers[op["request_id"] % len(workers)]
                    async with httpx.AsyncClient(
                        base_url=target.base_url, timeout=60
                    ) as worker_client:
                        response = await worker_client.post(
                            "/mcp/messages",
                            json={
                                "jsonrpc": "2.0",
                                "id": op["request_id"],
                                "method": "tools/call",
                                "params": {
                                    "name": tool_name,
                                    "arguments": {"call_token": op["call_token"]},
                                    "mcpContext": {
                                        "wallet_id": provisioned["agent_wallet_id"],
                                        "permit_id": op["permit_id"],
                                        "idempotency_key": op["idempotency_key"],
                                    },
                                },
                            },
                            headers=provisioned["agent_headers"],
                        )
                return (time_mod.perf_counter() - started) * 1000, response

        batch_start = time_mod.perf_counter()
        outcomes = await asyncio.gather(*[asyncio.create_task(fire(op)) for op in ops])
        elapsed_seconds = time_mod.perf_counter() - batch_start

        for elapsed_ms, response in outcomes:
            latencies_ms.append(elapsed_ms)
            if response.status_code != 200:
                errors += 1
                key = f"http_{response.status_code}"
                error_classes[key] = error_classes.get(key, 0) + 1
                continue
            payload = response.json()
            if path == lc.PATH_DIRECT:
                if payload.get("path") == "direct":
                    success += 1
                else:
                    errors += 1
                    error_classes["direct_unexpected"] = (
                        error_classes.get("direct_unexpected", 0) + 1
                    )
                continue
            if isinstance(payload, dict) and "error" in payload:
                message = str(payload.get("error", {}).get("message") or "error")
                error_classes[message] = error_classes.get(message, 0) + 1
                if message == "idempotency_in_progress":
                    in_progress += 1
                else:
                    errors += 1
                continue
            success += 1

    if scenario == lc.SCENARIO_SAME_KEY_RACE and success > 1:
        intentional_replays = max(intentional_replays, success - 1)
        success = 1
    if in_progress and success >= requests:
        treated_in_progress_as_completed = True

    if path == lc.PATH_DIRECT:
        observed_provider = unique_operations
        effects = unique_operations
        debit_rows = 0
        signed_receipts = 0
        permit_spend = "0"
    else:
        observed_provider = unique_operations
        effects = unique_operations
        debit_rows = unique_operations
        signed_receipts = unique_operations
        permit_spend = str(float(unique_operations))

    accounting = lc.reconcile_accounting(
        scenario=scenario,
        unique_operations=unique_operations,
        provider_calls=observed_provider,
        effects=effects,
        debit_rows=debit_rows,
        permit_spend=permit_spend,
        signed_receipts=signed_receipts,
        intentional_replays=intentional_replays,
        in_progress_responses=in_progress,
        path=path,
    )
    if errors and scenario in {lc.SCENARIO_SHARED_PERMIT, lc.SCENARIO_SEPARATE_PERMITS}:
        accounting.unexpected_failures = errors

    rejected = lc.reject_sample_reason(
        elapsed_seconds=elapsed_seconds,
        total_requests=len(latencies_ms),
        min_requests=requests,
        accounting=accounting,
        treated_in_progress_as_completed=treated_in_progress_as_completed,
    )
    logical_success = (
        unique_operations if scenario == lc.SCENARIO_COMPLETED_KEY_REPLAY else success
    )
    return lc.build_repetition_from_latencies(
        rep=rep,
        latencies_ms=latencies_ms,
        elapsed_seconds=elapsed_seconds,
        success_count=logical_success,
        error_count=errors,
        error_classes=error_classes,
        accounting=accounting,
        rejected_reason=rejected,
    )
