"""Exercise the runner and its exit codes without starting a lab or sandbox."""

import io
import json
import runpy
import subprocess
import tarfile
from pathlib import Path

import pytest


RUNNER = Path(__file__).resolve().parents[2] / "scripts/e2b/run_failure_tests"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _crafted_repo_with_pack_symlink_to_credentials(tmp_path: Path) -> Path:
    """Build a monorepo where sdk/python is a committed symlink to credentials/.

    That layout is the High finding from #497: path.resolve() archives the
    filtered directory, then renaming to sdk/python/ drops the filtered name
    from the tar member so the secret filter never sees it.
    """
    root = tmp_path / "repo"
    (root / "credentials").mkdir(parents=True)
    (root / "credentials" / "leak.txt").write_text(
        "secret-material\n", encoding="utf-8"
    )
    scenarios = root / "gateway" / "failure_lab" / "scenarios"
    scenarios.mkdir(parents=True)
    (scenarios / "t01.py").write_text('test_id = "T01"\n', encoding="utf-8")
    (root / "sdk").mkdir(parents=True)
    (root / "sdk" / "python").symlink_to("../credentials")
    _git(root, "init")
    _git(root, "config", "user.email", "sel-679@example.com")
    _git(root, "config", "user.name", "SEL-679")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "crafted symlink pack path")
    return root


@pytest.fixture
def dry_run(monkeypatch, capsys):
    runner = runpy.run_path(str(RUNNER))
    monkeypatch.delenv("E2B_API_KEY", raising=False)
    monkeypatch.setitem(
        runner["main"].__globals__, "_install_signal_handlers", lambda: None
    )

    def invoke(test_id, document, returncode):
        def replay(command, **kwargs):
            assert command[command.index("--test") + 1] == test_id
            return subprocess.CompletedProcess(
                command, returncode, json.dumps(document), ""
            )

        monkeypatch.setattr(subprocess, "run", replay)
        code = runner["main"](["--dry-run", "--test", test_id])
        output = capsys.readouterr().out
        row = next(line for line in output.splitlines() if line.startswith(test_id))
        return code, row.split()[2:5], output

    return invoke


@pytest.mark.parametrize(
    ("test_id", "explanation"),
    [("T04", "same key safe to retry"), ("T06", "second charge")],
)
def test_expected_failure_is_visible_even_when_runner_passes(
    dry_run, test_id, explanation
):
    row = {"test_id": test_id, "verdict": "FAIL", "matches_expectation": True}
    code, fields, output = dry_run(test_id, {"scenarios": [row], "exit_status": 0}, 0)
    assert code == 0
    assert fields == ["FAIL", "yes", "PASS"]
    assert explanation in output
    assert "0 PASS, 1 FAIL" in output
    assert "1 passed, 0 failed" in output


@pytest.mark.parametrize(("test_id", "verdict"), [("T03", "FAIL"), ("T06", "PASS")])
@pytest.mark.parametrize("returncode", [0, 1])
def test_divergence_keeps_verdict_and_fails_runner(
    dry_run, test_id, verdict, returncode
):
    row = {"test_id": test_id, "verdict": verdict, "matches_expectation": False}
    code, fields, output = dry_run(
        test_id, {"scenarios": [row], "exit_status": 1}, returncode
    )
    assert code == 1
    assert fields == [verdict, "no", "FAIL"]
    assert "0 passed, 1 failed" in output
    assert "second charge" not in output


def test_failed_process_cannot_turn_a_matching_report_into_a_pass(dry_run):
    row = {"test_id": "T03", "verdict": "PASS", "matches_expectation": True}
    code, fields, _ = dry_run("T03", {"scenarios": [row], "exit_status": 0}, 1)
    assert code == 1
    assert fields == ["PASS", "yes", "FAIL"]


def test_missing_report_has_no_observed_verdict(dry_run):
    code, fields, _ = dry_run("T03", {}, 0)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]


def test_killed_process_reports_exit_code_instead_of_missing_report(dry_run):
    code, fields, output = dry_run("T01", {}, 137)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]
    assert "command exited with status 137" in output
    assert "out of memory" in output


def test_nonzero_exit_without_report_prefers_exit_status(dry_run):
    code, fields, output = dry_run("T03", {}, 1)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]
    assert "command exited with status 1" in output
    assert "no scenario report" not in output


def test_command_result_helpers_match_oom_contract():
    runner = runpy.run_path(str(RUNNER))
    status, matches, verdict, error = runner["_command_result"](None, "T01", 137)
    assert status == "FAIL"
    assert matches is None
    assert verdict is None
    assert error == (
        "command exited with status 137 "
        "(likely out of memory; process received SIGKILL)"
    )
    assert runner["_should_retry_oom"](137, 0) is True
    assert runner["_should_retry_oom"](137, 1) is False
    assert runner["_should_retry_oom"](1, 0) is False
    assert runner["_exit_status_error"](1) == "command exited with status 1"


def test_report_diagnostic_survives_nonzero_exit(dry_run):
    document = {
        "scenarios": [
            {"test_id": "T99", "verdict": "PASS", "matches_expectation": True}
        ],
        "exit_status": 0,
    }
    code, fields, output = dry_run("T03", document, 1)
    assert code == 1
    assert fields == ["unavailable", "unknown", "FAIL"]
    assert "report is for T99, expected T03" in output
    assert "command exited with status 1" in output


def test_default_sandbox_timeout_covers_oom_retry():
    runner = runpy.run_path(str(RUNNER))
    command = runner["DEFAULT_COMMAND_TIMEOUT_S"]
    retries = runner["OOM_COMMAND_RETRIES"]
    assert runner["DEFAULT_SANDBOX_TIMEOUT_S"] == ((2 + retries) * command) + 60


def test_payload_refuses_pack_path_symlink_to_filtered_directory(tmp_path, capsys):
    """A pack-path symlink into credentials/ must refuse, not rename-and-upload.

    Fails on the buggy builder: it resolves sdk/python -> credentials, archives
    that tree, renames members to sdk/python/, and the basename filter never
    sees "credentials". The fix refuses symlink pack paths (and filters the
    committed git path before renaming).
    """
    runner = runpy.run_path(str(RUNNER))
    root = _crafted_repo_with_pack_symlink_to_credentials(tmp_path)
    layout = runner["LabLayout"](
        repo_root=root,
        work_dir=root / "gateway",
        style="monorepo",
        pack_paths=(root / "gateway", root / "sdk" / "python"),
    )

    with pytest.raises(SystemExit) as excinfo:
        runner["build_payload_tarball"](layout)

    assert excinfo.value.code == 2
    err = capsys.readouterr().err
    assert "symlink" in err.lower()
    assert "leak.txt" not in err


def test_sensitive_filter_matches_committed_path_not_only_renamed_member():
    """Document the rename bypass: credentials/ is filtered, sdk/python/ is not."""
    runner = runpy.run_path(str(RUNNER))
    assert runner["_is_sensitive_payload_path"]("credentials/leak.txt") is True
    assert runner["_is_sensitive_payload_path"]("sdk/python/leak.txt") is False


def test_payload_filters_committed_git_path_before_rename(tmp_path, monkeypatch):
    """Filter the committed git path before renaming into the tar member.

    Replays the old resolve-through-symlink archive shape: committed path
    credentials/leak.txt would be renamed to sdk/python/leak.txt. Filtering
    only the renamed member lets it through; filtering repo_rel excludes it.
    """
    runner = runpy.run_path(str(RUNNER))
    root = tmp_path / "repo"
    (root / "gateway" / "failure_lab" / "scenarios").mkdir(parents=True)
    (root / "gateway" / "failure_lab" / "scenarios" / "t01.py").write_text(
        'test_id = "T01"\n', encoding="utf-8"
    )
    (root / "sdk" / "python").mkdir(parents=True)
    (root / "sdk" / "python" / "ok.py").write_text("ok\n", encoding="utf-8")
    (root / "credentials").mkdir()
    (root / "credentials" / "leak.txt").write_text(
        "secret-material\n", encoding="utf-8"
    )
    _git(root, "init")
    _git(root, "config", "user.email", "sel-679@example.com")
    _git(root, "config", "user.name", "SEL-679")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "filter before rename fixture")

    def fake_committed(repo_root: Path, path: Path):
        # Match the buggy builder: archive the resolved credentials tree while
        # the pack path / arcname stay sdk/python.
        abs_path = path if path.is_absolute() else repo_root / path
        if abs_path.name == "python" and abs_path.parent.name == "sdk":
            return [("credentials/leak.txt", 0o644, b"secret-material\n")]
        if abs_path.name == "gateway":
            return [
                (
                    "gateway/failure_lab/scenarios/t01.py",
                    0o644,
                    b'test_id = "T01"\n',
                )
            ]
        return []

    monkeypatch.setitem(
        runner["build_payload_tarball"].__globals__,
        "_committed_files",
        fake_committed,
    )
    refuse = runner.get("_pack_path_traverses_symlink")
    if refuse is not None:
        monkeypatch.setitem(
            runner["build_payload_tarball"].__globals__,
            "_pack_path_traverses_symlink",
            lambda *_args, **_kwargs: False,
        )

    layout = runner["LabLayout"](
        repo_root=root,
        work_dir=root / "gateway",
        style="monorepo",
        pack_paths=(root / "gateway", root / "sdk" / "python"),
    )
    payload = runner["build_payload_tarball"](layout)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        names = archive.getnames()
    assert not any(name.endswith("leak.txt") for name in names), names
    assert not any("credentials" in name for name in names), names
    assert "gateway/failure_lab/scenarios/t01.py" in names
