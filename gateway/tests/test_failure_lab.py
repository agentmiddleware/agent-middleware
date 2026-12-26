"""The failure lab is a published claim about the baseline as much as the gateway.

CI runs it so the numbers the report prints cannot drift from the code: the
existing integration pays twice, a correctly used native idempotency key pays
once with no gateway involved, the gateway pays once at either fault hop, an
ambiguous dispatch is receipted and never repeated, and an agent restart with a
new key is paid twice natively and refused as a duplicate by the gateway. The
saved artifacts must exist and carry
no credential material.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1]
LATENCY_SAMPLES = 2

ADMIN_KEY = "failure-lab-admin-key"
UPSTREAM_BEARER = "failure-lab-upstream-bearer"
SIGNING_SEED = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="


@pytest.fixture(scope="module")
def lab_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    output_dir = tmp_path_factory.mktemp("failure-lab")
    result = subprocess.run(
        [
            sys.executable,
            "scripts/failure_lab.py",
            "--json",
            "--output-dir",
            str(output_dir),
            "--latency-samples",
            str(LATENCY_SAMPLES),
        ],
        cwd=ROOT,
        # Both inherited settings would permit a duplicate after a restart.
        # The fixed experiment must isolate its policy from the host.
        env={
            **os.environ,
            "MCP_UPSTREAM_DUPLICATE_GUARD": "log",
            "MCP_UPSTREAM_DUPLICATE_GUARD_OVERRIDES": json.dumps(
                {"vendor.payout.send": "log"}
            ),
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-4000:]
    return json.loads(result.stdout)


def _scenario(summary: dict[str, Any], name: str) -> dict[str, Any]:
    for item in summary["scenarios"]:
        if item["scenario"] == name:
            return item
    raise AssertionError(f"scenario {name!r} missing from the run")


def _events(summary: dict[str, Any]) -> list[dict[str, Any]]:
    path = Path(summary["artifacts"]["events"])
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_run_is_green_and_records_its_configuration(lab_run: dict[str, Any]) -> None:
    assert lab_run["ok"] is True
    assert lab_run["schema_version"] == 1
    assert lab_run["fault"]["name"] == "downstream action completed; response lost"
    assert lab_run["software"]["agent_native_middleware"]
    assert lab_run["software"]["mcp"]
    assert lab_run["gateway_configuration"]["public_tool_id"] == "vendor.payout.send"
    assert lab_run["gateway_configuration"]["trust_mode_enabled"] is True
    assert all(item["ok"] for item in lab_run["scenarios"])


def test_existing_integration_pays_twice(lab_run: dict[str, Any]) -> None:
    """The problem the boundary exists for has to stay real in the lab."""
    item = _scenario(lab_run, "existing.lost_response")
    assert [attempt["kind"] for attempt in item["attempts"]] == [
        "response_lost",
        "success",
    ]
    assert item["downstream_effects"] == 2
    assert item["duplicate_effects"] == 1
    assert lab_run["verdicts"]["existing_integration_duplicates_the_action"] is True


def test_native_baseline_already_handles_the_fault(lab_run: dict[str, Any]) -> None:
    """The lab must not win against a correct integration, and must say so."""
    item = _scenario(lab_run, "native.lost_response")
    assert [attempt["kind"] for attempt in item["attempts"]] == [
        "response_lost",
        "success",
    ]
    assert item["attempts"][1]["replayed_by_downstream"] is True
    assert item["downstream_effects"] == 1
    assert item["unresolved_outcomes"] == 0
    assert lab_run["verdicts"]["native_baseline_already_handles_this_fault"] is True
    assert lab_run["verdicts"]["gateway_reduces_effects_vs_native_baseline"] is False
    assert lab_run["comparison"]["downstream_effects"]["native"] == 1
    assert lab_run["comparison"]["downstream_effects"]["gateway_agent_hop"] == 1

    report = Path(lab_run["artifacts"]["report"]).read_text()
    assert "already prevents the duplicate for this fault" in report
    assert "Remaining limitations:" in report


@pytest.mark.parametrize(
    "scenario",
    ["gateway.lost_response.agent_hop", "gateway_native.lost_response.agent_hop"],
)
def test_gateway_pays_once_when_the_agent_loses_the_response(
    lab_run: dict[str, Any], scenario: str
) -> None:
    item = _scenario(lab_run, scenario)
    assert [attempt["kind"] for attempt in item["attempts"]] == [
        "response_lost",
        "success",
    ]
    assert item["downstream_effects"] == 1
    assert item["gateway_dispatches"] == 1
    assert item["debits"] == 1
    assert item["refunds"] == 0
    assert len(item["receipt_ids"]) == 1
    assert item["receipts_verified_offline"] is True

    # The retry handed back exactly what the lost response carried: the
    # harness saw that response go missing and recorded it.
    lost = [
        event["drop"]
        for event in _events(lab_run)
        if event["kind"] == "response_lost" and event["scenario"] == scenario
    ]
    assert len(lost) == 1
    assert lost[0]["hop"] == "agent->gateway"
    assert lost[0]["lost_receipt_id"] == item["attempts"][1]["receipt_id"]
    assert lost[0]["lost_confirmation"] == item["attempts"][1]["confirmation"]


@pytest.mark.parametrize(
    "scenario",
    [
        "gateway.lost_response.downstream_hop",
        "gateway_native.lost_response.downstream_hop",
    ],
)
def test_gateway_preserves_ambiguity_and_never_redispatches(
    lab_run: dict[str, Any], scenario: str
) -> None:
    item = _scenario(lab_run, scenario)
    kinds = [attempt["kind"] for attempt in item["attempts"]]
    assert kinds == ["delivery_uncertain", "delivery_uncertain"]
    assert item["attempts"][0]["receipt_outcome"] == "delivery_uncertain"
    assert item["attempts"][0]["receipt_id"] == item["attempts"][1]["receipt_id"]
    assert item["gateway_dispatches"] == 1
    assert item["downstream_effects"] == 1
    assert item["debits"] == 1
    assert item["refunds"] == 0
    assert item["unresolved_outcomes"] == 1
    assert item["receipts_verified_offline"] is True
    assert lab_run["verdicts"]["gateway_never_redispatched_after_ambiguity"] is True
    assert lab_run["verdicts"]["gateway_retained_the_charge_after_ambiguity"] is True


def test_forwarded_key_reaches_the_downstream(lab_run: dict[str, Any]) -> None:
    """The gateway forwards a wallet-scoped fwd1- key in MCP request metadata."""
    item = _scenario(lab_run, "gateway_native.lost_response.downstream_hop")
    key = item["attempts"][0]["idempotency_key"]
    effects = [
        event
        for event in _events(lab_run)
        if event["kind"] == "downstream_effect"
        and event["scenario"] == item["scenario"]
    ]
    assert len(effects) == 1
    # Tool-argument key (when present) still echoes the caller-chosen value.
    assert effects[0]["idempotency_key"] == key
    forwarded = effects[0]["forwarded_meta"]["io.agentmiddleware/idempotency_key"]
    assert isinstance(forwarded, str) and forwarded.startswith("fwd1-")
    assert forwarded != key
    assert (
        item["downstream_stored_response"]["confirmation"] == effects[0]["confirmation"]
    )


def test_agent_restart_with_a_new_key_is_refused_by_the_gateway(
    lab_run: dict[str, Any],
) -> None:
    native = _scenario(lab_run, "native.agent_restart_new_key")
    gateway = _scenario(lab_run, "gateway.agent_restart_new_key")
    assert native["downstream_effects"] == 2
    assert gateway["attempts"][1]["kind"] == "duplicate_request_new_key"
    assert gateway["downstream_effects"] == 1
    assert gateway["gateway_dispatches"] == 1
    assert gateway["debits"] == 1
    assert (
        gateway["attempts"][0]["idempotency_key"]
        != gateway["attempts"][1]["idempotency_key"]
    )
    assert (
        lab_run["verdicts"]["gateway_refuses_a_new_key_duplicate_after_restart"] is True
    )


def test_changed_payload_under_a_spent_key_is_refused_everywhere(
    lab_run: dict[str, Any],
) -> None:
    native = _scenario(lab_run, "native.key_conflict")
    gateway = _scenario(lab_run, "gateway.key_conflict")
    assert native["attempts"][1]["kind"] == "downstream_idempotency_conflict"
    assert native["downstream_effects"] == 1
    assert gateway["attempts"][1]["kind"] == "idempotency_key_reused"
    assert gateway["downstream_effects"] == 1
    assert gateway["gateway_dispatches"] == 1
    assert gateway["debits"] == 1


def test_controls_succeed_so_the_boundary_is_not_merely_blocking(
    lab_run: dict[str, Any],
) -> None:
    for name in ("existing.control", "native.control", "gateway.control"):
        item = _scenario(lab_run, name)
        assert item["attempts"][0]["kind"] == "success"
        assert item["downstream_effects"] == 1
    gateway = _scenario(lab_run, "gateway.control")
    assert gateway["attempts"][0]["receipt_outcome"] == "success"
    assert gateway["receipts_verified_offline"] is True
    latency = lab_run["latency"]
    assert latency["samples"] == LATENCY_SAMPLES
    assert len(latency["direct_ms"]) == LATENCY_SAMPLES
    assert len(latency["gateway_ms"]) == LATENCY_SAMPLES
    assert latency["added_by_gateway_ms"] is not None


def test_artifacts_are_saved_and_carry_no_credentials(lab_run: dict[str, Any]) -> None:
    artifacts = lab_run["artifacts"]
    run_dir = Path(artifacts["run_dir"])
    for name in ("report", "summary", "events", "effects", "config", "gateway_db"):
        assert Path(artifacts[name]).exists(), name
        assert Path(artifacts[name]).parent == run_dir

    # One line per executed tool body, counted by the rail rather than the
    # gateway: every scenario's effects plus the fault-free latency samples.
    effect_lines = [
        line for line in Path(artifacts["effects"]).read_text().splitlines() if line
    ]
    expected = sum(item["downstream_effects"] for item in lab_run["scenarios"])
    expected += 2 * LATENCY_SAMPLES
    assert len(effect_lines) == expected

    faults = [item for item in lab_run["scenarios"] if item["fault"] != "none"]
    lost = [event for event in _events(lab_run) if event["kind"] == "response_lost"]
    assert len(lost) == len(faults)

    config = json.loads(Path(artifacts["config"]).read_text())
    assert config["software"] == lab_run["software"]
    assert [row["scenario"] for row in config["scenario_sequence"]] == [
        item["scenario"] for item in lab_run["scenarios"]
    ]

    for name in ("report", "summary", "events", "effects", "config"):
        text = Path(artifacts[name]).read_text()
        assert "b2a_" not in text, f"{name} leaks a wallet-scoped API key"
        assert ADMIN_KEY not in text, f"{name} leaks the admin key"
        assert UPSTREAM_BEARER not in text, f"{name} leaks the upstream bearer"
        assert SIGNING_SEED not in text, f"{name} leaks the signing seed"


def test_reusing_a_run_directory_is_refused(tmp_path: Path) -> None:
    """Two runs in one directory would leave the evidence self-contradicting.

    `events.jsonl` and `effects.jsonl` are append-only while the reports are
    overwritten, so a repeated `--run-id` would otherwise exit zero with an
    effects log holding twice what the report claims.
    """
    output_dir = tmp_path / "runs"
    run_dir = output_dir / "pinned"
    run_dir.mkdir(parents=True)
    (run_dir / "effects.jsonl").write_text('{"seq": 1}\n')

    result = subprocess.run(
        [
            sys.executable,
            "scripts/failure_lab.py",
            "--json",
            "--output-dir",
            str(output_dir),
            "--run-id",
            "pinned",
            "--latency-samples",
            "0",
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode != 0
    assert "already holds a run" in result.stderr
    assert "--run-id" in result.stderr
    # The refusal happened before anything ran: the seeded file is untouched
    # and no report was written beside it.
    assert (run_dir / "effects.jsonl").read_text() == '{"seq": 1}\n'
    assert not (run_dir / "report.json").exists()


# --------------------------------------------------------------------------- #
# The target safety fuse                                                        #
# --------------------------------------------------------------------------- #

FUSE_CASES = (
    "lossy(ASGITransport(app=rail_app))",
    "ASGITransport(app=rail_app)",
    "lossy(ASGITransport(app=other_app))",
    "lossy(httpx.AsyncHTTPTransport())",
    "httpx.AsyncHTTPTransport()",
    "lossy(lossy(httpx.AsyncHTTPTransport()))",
    "lossy(lossy(ASGITransport(app=rail_app)))",
    "lossy x4 over ASGITransport(app=rail_app)",
    "lossy x5 over ASGITransport(app=rail_app)",
)

# Repoints DirectCaller at a transport that is not the lab's rail, which is what
# a real partner tool would sit behind. The handler refuses every request instead
# of reaching the network, so the arms before the fused one fail their checks
# against a closed connection. That is fine, because checks record rather than
# raise, so the run still reaches `native.key_conflict`. Relying on nothing
# listening on the lab's upstream port would mean posting `payout.send` to
# whatever did listen there.
FOREIGN_DIRECT_CALLER = """
def _refuse(request):
    raise httpx.ConnectError(
        "blocked: this test must not reach the network", request=request
    )


def _foreign_init(self, rail, injector, events):
    self._transport = fl.LossyTransport(
        httpx.MockTransport(_refuse),
        hop=fl.HOP_AGENT_DOWNSTREAM,
        injector=injector,
    )
    self._client = httpx.AsyncClient(
        transport=self._transport, follow_redirects=False
    )
    self._events = events


fl.DirectCaller.__init__ = _foreign_init
"""


def _driver(
    tmp_path: Path,
    name: str,
    body: str,
    *,
    json_mode: bool,
    patch: str = FOREIGN_DIRECT_CALLER,
) -> Path:
    """Write a script that drives the lab in-process with a controlled argv.

    `scripts/failure_lab.py` parses argv and configures the environment at
    import time, so argv has to be in place before the import — which is why
    these tests drive it from a generated script rather than importing it here.
    `patch` is applied to the imported module before `body` runs.
    """
    argv = ["failure_lab.py"]
    if json_mode:
        argv.append("--json")
    argv += ["--output-dir", str(tmp_path / f"{name}-out"), "--latency-samples", "0"]
    path = tmp_path / f"{name}.py"
    path.write_text(
        "import json\n"
        "import sys\n"
        f"sys.argv = {argv!r}\n"
        f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
        "import httpx\n"
        "import failure_lab as fl\n"
        f"{patch}\n"
        f"{body}\n"
    )
    return path


def _run_driver(path: Path, *, timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(path)],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_guard_self_check_reports_every_fuse_case_holding() -> None:
    """The fuse has a test button that runs no scenarios and makes no calls."""
    result = subprocess.run(
        [sys.executable, "scripts/failure_lab.py", "--self-check-guards"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-4000:]
    assert "fuse cases hold" in result.stdout
    assert "FAIL" not in result.stdout
    for case in FUSE_CASES:
        assert case in result.stdout, f"the self-check does not name {case}"


def test_fuse_refuses_the_conflict_arm_against_a_foreign_target(
    tmp_path: Path,
) -> None:
    """The arm sends an unauthorized payload, so a foreign target stops it.

    This is the property the fuse exists for: with no gateway in the path, the
    38x payload is safe only because the lab's own rail refuses it. Pointed
    anywhere else, the arm must not make the call at all.
    """
    driver = _driver(
        tmp_path,
        "refusal",
        """
import asyncio


async def go():
    lab = fl.Lab(latency_samples=0)
    raised = ""
    async with lab.rail.lifespan():
        try:
            await lab.native_key_conflict()
        except BaseException as exc:
            refused = [
                member
                for member in fl._flatten_exceptions(exc)
                if isinstance(member, fl.UnsafeTargetError)
            ]
            if not refused:
                raise
            raised = str(refused[0])
    attempts = sum(
        1
        for line in lab.events.path.read_text().splitlines()
        if line.strip() and json.loads(line)["kind"] == "agent_attempt"
    )
    return {
        "raised": raised,
        "effects": len(lab.rail.effects),
        "attempts": attempts,
    }


print("RESULT " + json.dumps(asyncio.run(go())))
""",
        json_mode=True,
    )

    result = _run_driver(driver)
    assert result.returncode == 0, result.stderr[-4000:]
    payload = json.loads(
        next(
            line for line in result.stdout.splitlines() if line.startswith("RESULT ")
        ).removeprefix("RESULT ")
    )

    assert payload["raised"], "the fuse admitted a foreign target"
    # Refused before any call: no attempt was even emitted. The rail cannot
    # prove this alone, because a foreign transport bypasses it entirely.
    assert payload["attempts"] == 0
    assert payload["effects"] == 0
    assert "refused before any call" in payload["raised"]
    assert "no gateway" in payload["raised"]


def test_fuse_refusal_exits_three_without_a_traceback(tmp_path: Path) -> None:
    """A safety refusal is not a failed measurement, so it gets its own code.

    The refusal is raised inside the MCP server's task group and arrives at
    `main` wrapped in a `BaseExceptionGroup`. If that is not unwrapped the
    operator gets a traceback and the distinct exit code is lost.
    """
    driver = _driver(tmp_path, "exitcode", "fl.main()", json_mode=True)

    result = _run_driver(driver)

    assert result.returncode == 3, (result.returncode, result.stderr[-4000:])
    assert "native.key_conflict refused before any call" in result.stderr
    assert "Traceback" not in result.stderr
    assert "UnsafeTargetError" not in result.stderr


def test_bad_flag_and_safety_refusal_exit_differently() -> None:
    """A mistyped flag must not read as the fuse firing, or the reverse.

    `argparse` exits 2 on a bad command line, so the refusal uses 3. This pins
    the two apart at the process boundary a wrapper or CI step actually sees.
    """
    result = subprocess.run(
        [sys.executable, "scripts/failure_lab.py", "--no-such-flag"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 2, (result.returncode, result.stderr[-2000:])
    assert "unrecognized arguments" in result.stderr
    assert "refused before any call" not in result.stderr


def test_conflict_arm_records_the_fuse_in_its_evidence(
    lab_run: dict[str, Any],
) -> None:
    """The fuse is observable in the run's evidence, not only in the source.

    `report.txt` renders notes only for the six scenarios in its fixed layout,
    which does not include this arm, so the structured summary is where this
    has to be asserted.
    """
    notes = " ".join(_scenario(lab_run, "native.key_conflict")["notes"])
    assert "target safety fuse" in notes
    assert "in-process rail" in notes

    saved = json.loads(Path(lab_run["artifacts"]["summary"]).read_text())
    saved_notes = " ".join(_scenario(saved, "native.key_conflict")["notes"])
    assert saved_notes == notes


# --------------------------------------------------------------------------- #
# A fault that never fires                                                       #
# --------------------------------------------------------------------------- #

# Arming does nothing, so no response is ever lost and nothing is retried.
# Every lost-response and restart arm then makes one attempt and causes one
# effect, which is the run in which the lab's own expectations are wrong rather
# than the gateway.
UNFIRED_FAULT = """
fl.FaultInjector.arm = lambda self, hop: None
"""


@pytest.fixture(scope="module")
def unfired_fault_run(
    tmp_path_factory: pytest.TempPathFactory,
) -> subprocess.CompletedProcess[str]:
    tmp_path = tmp_path_factory.mktemp("unfired-fault")
    driver = _driver(
        tmp_path, "unfired", "fl.main()", json_mode=True, patch=UNFIRED_FAULT
    )
    return _run_driver(driver)


def test_a_fault_that_never_fires_is_recorded_instead_of_crashing(
    unfired_fault_run: subprocess.CompletedProcess[str],
) -> None:
    """A missing retry is a broken expectation, so it is a failed check.

    The checks used to index the second attempt directly. With no retry that
    raised `IndexError` in the first lost-response scenario, so the run stopped
    with a traceback and wrote no report, which is the opposite of what the lab
    documents: record the break, run the remaining scenarios, write everything.
    """
    result = unfired_fault_run

    assert result.returncode == 1, (result.returncode, result.stderr[-4000:])
    assert "Traceback" not in result.stderr
    summary = json.loads(result.stdout)
    assert summary["ok"] is False

    existing = _scenario(summary, "existing.lost_response")
    assert len(existing["attempts"]) == 1
    retry = next(c for c in existing["checks"] if c["check"] == "retry succeeds")
    assert retry == {
        "check": "retry succeeds",
        "observed": "no such attempt",
        "expected": "success",
        "passed": False,
    }
    assert (
        "existing.lost_response: retry succeeds (observed 'no such attempt', "
        "expected 'success')" in result.stderr
    )

    # The scenarios after the first broken one still ran and were written down.
    assert _scenario(summary, "gateway.lost_response.downstream_hop")["checks"]
    for name in ("report", "summary", "config", "events", "effects"):
        assert Path(summary["artifacts"][name]).is_file(), name


def test_restart_arms_do_not_pass_the_key_check_without_a_second_key(
    unfired_fault_run: subprocess.CompletedProcess[str],
) -> None:
    """One attempt carries one key, so "keys differ" has nothing to compare."""
    summary = json.loads(unfired_fault_run.stdout)

    for name in ("native.agent_restart_new_key", "gateway.agent_restart_new_key"):
        scenario = _scenario(summary, name)
        assert len(scenario["attempts"]) == 1
        differ = next(
            c
            for c in scenario["checks"]
            if c["check"] == "keys differ across the restart"
        )
        assert differ["passed"] is False, name

    gateway = _scenario(summary, "gateway.agent_restart_new_key")
    retry = next(
        c
        for c in gateway["checks"]
        if c["check"] == "retry refused as a duplicate under a new key"
    )
    assert retry["observed"] == "no such attempt"
    assert retry["expected"] == "duplicate_request_new_key"
    assert retry["passed"] is False


def test_ambiguity_verdicts_need_an_ambiguity(
    unfired_fault_run: subprocess.CompletedProcess[str],
) -> None:
    """No fault, no ambiguity: one dispatch and one kept debit prove nothing.

    Both downstream-hop arms dispatch once and keep their single debit whether
    or not the response was lost, so these two verdicts must also require the
    unresolved outcome that makes them about an ambiguity.
    """
    summary = json.loads(unfired_fault_run.stdout)

    for name in (
        "gateway.lost_response.downstream_hop",
        "gateway_native.lost_response.downstream_hop",
    ):
        assert _scenario(summary, name)["unresolved_outcomes"] == 0, name
    assert summary["verdicts"]["gateway_never_redispatched_after_ambiguity"] is False
    assert summary["verdicts"]["gateway_retained_the_charge_after_ambiguity"] is False


def test_a_failed_run_does_not_report_expected_outcomes_as_measured(
    unfired_fault_run: subprocess.CompletedProcess[str],
) -> None:
    """Notes and limitations describe a passing run, so a failed run labels them.

    Without a retry the restart arms never get the chance to pay twice or to
    be refused, so the report must not say that they did.
    """
    summary = json.loads(unfired_fault_run.stdout)

    notes = _scenario(summary, "gateway.agent_restart_new_key")["notes"]
    assert notes
    assert all(
        note.startswith("Expected, not measured (this scenario's checks failed): ")
        for note in notes
    )
    limitations = summary["limitations"]
    assert limitations[0] == (
        "This run failed its checks. Each statement below about this run's "
        "results either held in this run or gives the measured and the expected "
        "values."
    )
    restart, native, ambiguity = limitations[1:4]
    # No agent restarted and no new key was minted, so the report neither
    # claims the refusal nor says a restart caused the counts it gives.
    assert "paid twice" not in restart
    assert "after an agent restart caused" not in restart
    assert restart.startswith(
        "native.agent_restart_new_key and gateway.agent_restart_new_key failed "
        "their checks (see report.json), so this run does not show the comparison"
    )
    assert (
        "Measured downstream effects: 1 in the native baseline and 1 through the "
        "gateway; expected 2 and 1." in restart
    )
    # No retry reached the native downstream, so it replayed nothing and the
    # report must not say the native control handled the fault.
    assert "does not reduce downstream effects" not in native
    assert "when the response was lost" not in native
    assert (
        "Measured downstream effects: 1 natively, 1 through the gateway, and 1 "
        "through the gateway in front of the native control" in native
    )
    assert "replayed the native retry: no such attempt" in native
    # Nothing was lost, so nothing was ambiguous, signed as such, or preserved.
    assert "never redispatches" not in ambiguity
    assert "shows the effect landed once" not in ambiguity
    assert (
        "gateway.lost_response.downstream_hop and "
        "gateway_native.lost_response.downstream_hop failed their checks" in ambiguity
    )
    assert (
        "Measured without a native key: 1 dispatch(es), 1 debit(s), 0 refund(s), "
        "1 downstream effect(s), 0 unresolved outcome(s)" in ambiguity
    )


def test_a_failed_scenario_keeps_what_it_recorded_unlabelled(
    unfired_fault_run: subprocess.CompletedProcess[str],
) -> None:
    """A note about what this run recorded is true even when checks fail."""
    summary = json.loads(unfired_fault_run.stdout)

    scenario = _scenario(summary, "gateway_native.lost_response.downstream_hop")
    assert scenario["ok"] is False
    expected, recorded = scenario["notes"]
    assert expected.startswith(
        "Expected, not measured (this scenario's checks failed): "
    )
    confirmation = scenario["downstream_stored_response"]["confirmation"]
    assert recorded == (
        "The key was forwarded, so the downstream holds its stored response "
        f"({confirmation}) under it; an operator can look that up to close a "
        "delivery_uncertain outcome out of band."
    )


def test_a_passing_run_keeps_its_notes_and_limitations_unlabelled(
    lab_run: dict[str, Any],
) -> None:
    for item in lab_run["scenarios"]:
        assert not any(
            note.startswith("Expected, not measured") for note in item["notes"]
        )
    restart, native, ambiguity = lab_run["limitations"][:3]
    assert not restart.startswith("This run failed its checks")
    assert "paid twice" in restart
    assert (
        "does not reduce downstream effects for this fault (native 1 vs gateway 1)"
        in native
    )
    assert "never redispatches" in ambiguity

    # A scenario's notes speak only for that scenario: the gateway restart arm
    # does not report what the native restart arm did.
    gateway_restart = " ".join(
        _scenario(lab_run, "gateway.agent_restart_new_key")["notes"]
    )
    assert "native" not in gateway_restart
    claim, recorded = _scenario(lab_run, "native.key_conflict")["notes"]
    assert claim.startswith("The lab's in-process rail refuses changed parameters")
    assert recorded.startswith("This arm sends a payload the operator never")
    assert _scenario(lab_run, "native.key_conflict")["final_known_outcome"].endswith(
        "reuse of the key was refused by the downstream "
        "(downstream_idempotency_conflict)"
    )
    assert _scenario(lab_run, "gateway.key_conflict")["final_known_outcome"].endswith(
        "reuse of the key was refused before dispatch (idempotency_key_reused)"
    )
    report = Path(lab_run["artifacts"]["report"]).read_text()
    assert (
        "Agent restart, new key for the same invoice (gateway refuses the "
        "duplicate):\n  Native baseline effects: 2\n  Gateway effects:         1\n"
    ) in report


# --------------------------------------------------------------------------- #
# Scenarios that fail while their effect counts still look right               #
# --------------------------------------------------------------------------- #

# The agent->gateway fault never fires, so the gateway lost-response and
# restart arms make one attempt each and fail their checks, while their effect
# counts (1 and 1) match the passing run. The native arms and the downstream-hop
# arms are untouched and pass. The rail also forgets a key before the
# key-conflict arm reuses it, so that arm pays twice and fails.
GATEWAY_HOP_UNFIRED = """
_arm = fl.FaultInjector.arm
fl.FaultInjector.arm = (
    lambda self, hop: None if hop == fl.HOP_AGENT_GATEWAY else _arm(self, hop)
)
_execute = fl.PaymentRail.execute


def _execute_forgetting_the_key(self, **kwargs):
    if kwargs["amount_usd"] == fl.CONFLICT_AMOUNT_USD:
        self._stored.pop(kwargs["idempotency_key"], None)
    return _execute(self, **kwargs)


fl.PaymentRail.execute = _execute_forgetting_the_key
"""


@pytest.fixture(scope="module")
def gateway_hop_unfired_run(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, Any]:
    tmp_path = tmp_path_factory.mktemp("gateway-hop-unfired")
    driver = _driver(
        tmp_path,
        "gateway-hop-unfired",
        "fl.main()",
        json_mode=True,
        patch=GATEWAY_HOP_UNFIRED,
    )
    result = _run_driver(driver)
    assert result.returncode == 1, result.stderr[-4000:]
    return json.loads(result.stdout)


def test_a_claim_needs_its_scenarios_to_pass_not_only_their_effect_counts(
    gateway_hop_unfired_run: dict[str, Any],
) -> None:
    summary = gateway_hop_unfired_run
    assert summary["ok"] is False
    ok = {item["scenario"]: item["ok"] for item in summary["scenarios"]}
    assert ok["native.lost_response"] is True
    assert ok["native.agent_restart_new_key"] is True
    assert ok["gateway.lost_response.agent_hop"] is False
    assert ok["gateway.agent_restart_new_key"] is False
    assert ok["gateway.lost_response.downstream_hop"] is True
    assert ok["gateway_native.lost_response.downstream_hop"] is True
    # The effect counts alone would let both claims through.
    assert summary["verdicts"]["gateway_refuses_a_new_key_duplicate_after_restart"]
    assert summary["verdicts"]["native_baseline_already_handles_this_fault"]

    banner, restart, native, ambiguity = summary["limitations"][:4]
    assert banner.startswith("This run failed its checks")
    assert "refused the duplicate" not in restart
    assert restart.startswith("gateway.agent_restart_new_key failed its checks")
    assert "independent signed record" not in native
    assert native.startswith(
        "gateway.lost_response.agent_hop and gateway_native.lost_response.agent_hop "
        "failed their checks"
    )
    # Both downstream-hop arms passed, so that claim is made, and it held.
    assert "never redispatches" in ambiguity


def test_a_failed_arm_still_reports_the_fuse_that_let_it_run(
    gateway_hop_unfired_run: dict[str, Any],
) -> None:
    conflict = _scenario(gateway_hop_unfired_run, "native.key_conflict")
    assert conflict["ok"] is False
    claim, recorded = conflict["notes"]
    assert claim.startswith("Expected, not measured (this scenario's checks failed): ")
    assert recorded == (
        "This arm sends a payload the operator never authorized and has no "
        "gateway in the path to refuse it. It ran only because the target safety "
        "fuse confirmed the call terminates in the lab's own in-process rail."
    )
    # The rail paid the reuse, so the outcome reports that, not a refusal.
    outcome = conflict["final_known_outcome"]
    assert "was refused" not in outcome
    assert outcome.endswith(
        "reuse of the key returned success, where a refusal "
        "(downstream_idempotency_conflict) was expected"
    )


def _injecting(*, fail: set[str], drop: set[str]) -> str:
    """A patch that fails or drops chosen scenarios and keeps every count.

    Each scenario in ``fail`` gets one extra failing check, so its measured
    counts stay what the run measured. Each scenario in ``drop`` is removed from
    the results after it finishes, as if it had not run.
    """
    return f"""
_finish = fl.Lab._finish
FAIL = {sorted(fail)!r}
DROP = {sorted(drop)!r}


def _finish_injecting(self, measurement, **kwargs):
    if measurement.scenario in FAIL:
        measurement.check("failure injected by the test", True, False)
    result = _finish(self, measurement, **kwargs)
    self.measurements = [m for m in self.measurements if m.scenario not in DROP]
    return result


fl.Lab._finish = _finish_injecting
"""


def _injected_run(
    tmp_path_factory: pytest.TempPathFactory,
    name: str,
    *,
    fail: set[str],
    drop: set[str],
) -> dict[str, Any]:
    tmp_path = tmp_path_factory.mktemp(name)
    driver = _driver(
        tmp_path,
        name,
        "fl.main()",
        json_mode=True,
        patch=_injecting(fail=fail, drop=drop),
    )
    result = _run_driver(driver)
    assert result.returncode == 1, result.stderr[-4000:]
    return json.loads(result.stdout)


# In each statement's group, one arm fails with its counts intact and another
# does not run, so every guard and every measured slot is exercised alone.
INJECTED_FAIL = {
    "native.agent_restart_new_key",
    "native.lost_response",
    "gateway_native.lost_response.downstream_hop",
}
INJECTED_DROP = {
    "gateway.agent_restart_new_key",
    "gateway_native.lost_response.agent_hop",
    "gateway.lost_response.downstream_hop",
}


@pytest.fixture(scope="module")
def injected_failures_run(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, Any]:
    return _injected_run(
        tmp_path_factory,
        "injected-failures",
        fail=INJECTED_FAIL,
        drop=INJECTED_DROP,
    )


def test_a_fallback_names_only_the_scenarios_that_failed(
    injected_failures_run: dict[str, Any],
) -> None:
    """A failed or missing arm withholds the claim, and only that arm is named."""
    summary = injected_failures_run
    ran = {item["scenario"] for item in summary["scenarios"]}
    failed = {item["scenario"] for item in summary["scenarios"] if not item["ok"]}
    assert failed == INJECTED_FAIL
    assert not ran & INJECTED_DROP
    # The counts alone would let the native claim through: only the failed
    # native.lost_response scenario withholds it.
    assert summary["verdicts"]["native_baseline_already_handles_this_fault"]

    restart, native, ambiguity = summary["limitations"][1:4]
    # A scenario that did not run has no checks, so it is not said to fail them.
    assert restart == (
        "native.agent_restart_new_key failed its checks (see report.json) and "
        "gateway.agent_restart_new_key did not run, so this run does not show the "
        "comparison between the native baseline and the gateway after an agent "
        "restart with a new key. Measured downstream effects: 2 in the native "
        "baseline and not measured through the gateway; expected 2 and 1."
    )
    # Each slot comes from its own arm: the missing one reads "not measured"
    # while the gateway agent-hop arm next to it measured 1.
    assert native == (
        "native.lost_response failed its checks (see report.json) and "
        "gateway_native.lost_response.agent_hop did not run, so this run does not "
        "show the comparison between a correct native baseline and the gateway for "
        "this fault. Measured downstream effects: 1 natively, 1 through the "
        "gateway, and not measured through the gateway in front of the native "
        "control; the downstream replayed the native retry: True. Expected 1, 1, 1 "
        "and True."
    )
    assert ambiguity == (
        "delivery_uncertain is meant to be preserved, not resolved: the gateway is "
        "designed to retain the charge, sign the ambiguity, and not redispatch. "
        "gateway_native.lost_response.downstream_hop failed its checks (see "
        "report.json) and gateway.lost_response.downstream_hop did not run, so "
        "this run does not show that. Measured without a native key: not run; "
        "with a native key: 1 dispatch(es), 1 debit(s), 0 refund(s), 1 downstream "
        "effect(s), 1 unresolved outcome(s). Expected for each: 1 dispatch, 1 "
        "debit, 0 refunds, 1 downstream effect, 1 unresolved outcome. Closing the "
        "ambiguity is the caller's and the downstream's job."
    )
    # The report's restart heading makes no claim this run did not show, and a
    # scenario that did not run reads "not run", not None.
    report = Path(summary["artifacts"]["report"]).read_text()
    assert (
        "Agent restart, new key for the same invoice:\n"
        "  Native baseline effects: 2\n"
        "  Gateway effects:         not run\n"
    ) in report
    assert "gateway refuses the duplicate" not in report


@pytest.fixture(scope="module")
def missing_scenario_run(
    tmp_path_factory: pytest.TempPathFactory,
) -> dict[str, Any]:
    return _injected_run(
        tmp_path_factory,
        "missing-scenario",
        fail=set(),
        drop={"gateway_native.lost_response.agent_hop"},
    )


def test_a_run_missing_a_scenario_the_report_needs_fails(
    missing_scenario_run: dict[str, Any],
) -> None:
    """No verdict reads this scenario, so its absence alone must fail the run."""
    summary = missing_scenario_run
    assert all(item["ok"] for item in summary["scenarios"])
    assert summary["ok"] is False
    banner, _restart, native = summary["limitations"][:3]
    assert banner.startswith("This run failed its checks")
    assert native.startswith(
        "gateway_native.lost_response.agent_hop did not run, so this run does not "
        "show the comparison"
    )


def test_gateway_is_compared_with_the_existing_arm_it_claims_to_beat(
    unfired_fault_run: subprocess.CompletedProcess[str],
) -> None:
    """`gateway_reduces_effects_vs_existing` has to read the existing arm.

    It used to hold whenever both gateway arms showed one effect. Here the
    existing arm shows one effect too, so the gateway reduced nothing.
    """
    summary = json.loads(unfired_fault_run.stdout)

    assert _scenario(summary, "existing.lost_response")["downstream_effects"] == 1
    for name in (
        "gateway.lost_response.agent_hop",
        "gateway.lost_response.downstream_hop",
    ):
        assert _scenario(summary, name)["downstream_effects"] == 1
    assert summary["verdicts"]["gateway_reduces_effects_vs_existing"] is False
    assert (
        "verdict did not hold: gateway_reduces_effects_vs_existing"
        in unfired_fault_run.stderr
    )


# Every `tools/call` from the gateway to the rail fails to connect, so the
# gateway arms cause no effect at all while the existing integration, which
# calls the rail directly, still pays twice.
UNREACHABLE_DOWNSTREAM = """
_handle = fl.LossyTransport.handle_async_request


async def _refuse_gateway_tool_calls(self, request):
    if self._hop == fl.HOP_GATEWAY_DOWNSTREAM and request.method == "POST":
        await request.aread()
        if fl._jsonrpc_method(request.content) == "tools/call":
            raise httpx.ConnectError(
                "the gateway cannot reach the downstream", request=request
            )
    return await _handle(self, request)


fl.LossyTransport.handle_async_request = _refuse_gateway_tool_calls
"""


def test_a_gateway_that_pays_nobody_did_not_reduce_effects(tmp_path: Path) -> None:
    """Fewer effects than the existing arm is not the claim: one payout is.

    Zero effects is fewer than two, but it means the vendor was never paid. The
    verdict holds only when each gateway arm paid exactly once and the existing
    integration paid more than once.
    """
    driver = _driver(
        tmp_path,
        "unreachable",
        "fl.main()",
        json_mode=True,
        patch=UNREACHABLE_DOWNSTREAM,
    )

    result = _run_driver(driver)

    assert result.returncode == 1, (result.returncode, result.stderr[-4000:])
    assert "Traceback" not in result.stderr
    summary = json.loads(result.stdout)
    assert _scenario(summary, "existing.lost_response")["downstream_effects"] == 2
    for name in (
        "gateway.lost_response.agent_hop",
        "gateway.lost_response.downstream_hop",
    ):
        assert _scenario(summary, name)["downstream_effects"] == 0
    assert summary["verdicts"]["gateway_reduces_effects_vs_existing"] is False
    assert "verdict did not hold: gateway_reduces_effects_vs_existing" in result.stderr
