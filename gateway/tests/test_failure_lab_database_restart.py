"""Run the database restart scenario on pull requests as well as on main."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from failure_lab.configurations import Configuration


def test_database_restart_before_and_after_send_started(tmp_path: Path) -> None:
    output = tmp_path / "run"
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "failure_lab",
            "run",
            "--test",
            "T11",
            "--source",
            "internal_test",
            "--no-telemetry",
            "--output",
            str(output),
        ],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-4000:]
    results = json.loads((output / "evidence" / "results.json").read_text())
    configurations = {
        entry["configuration"]: entry for entry in results[0]["configurations"]
    }
    for name in (
        Configuration.GATEWAY_NATIVE.value,
        Configuration.GATEWAY_NAIVE.value,
    ):
        entry = configurations[name]
        assert entry["verdict"] == "PASS", entry["observation"]
        cases = {case["case"]: case for case in entry["extra"]["cases"]}
        before = cases["outage_after_claim"]
        assert before["attempt_send_started_during_outage"] == [False]
        assert before["dispatches_total"] == 0
        assert before["executions_total"] == 0
        assert before["final_attempt_states"] == ["delivery_uncertain"]

        after = cases["outage_after_send_started"]
        assert after["attempt_send_started_during_outage"] == [True]
        assert after["dispatches_during_outage"] == 1
        assert after["executions_during_outage"] == 1
        assert after["dispatches_total"] == 1
        assert after["executions_total"] == 1
        assert after["retry_dispatches"] == 0
        assert after["final_attempt_states"] == ["delivery_uncertain"]
