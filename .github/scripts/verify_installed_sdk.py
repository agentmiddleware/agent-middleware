"""Run the release checkout's tests against a fresh, non-editable install."""

import importlib
import importlib.metadata
import sys
import tomllib
from pathlib import Path

SDK = Path(__file__).resolve().parents[2] / "sdk/python"

# A candidate missing a regression test could otherwise pass its own suite.
# Require the actual tests, not just the modules or a minimum total count.
REQUIRED = {
    "test_call_verify_accepts_receipt_with_naive_created_at",
    "test_verify_rejects_naive_created_at_for_a_different_instant",
    "test_verify_rejects_created_at_with_a_different_offset",
    "test_serve_forwards_explicit_permit_only_in_metadata_on_every_attempt",
    "test_serve_invalid_explicit_permit_never_falls_back_to_auto_mint",
    "test_discovery_cli_sends_wallet_key_only_to_configured_gateway",
    "test_call_mcp_tool_rejects_bad_key_before_sending",
    "test_sync_call_rejects_padded_key_before_io",
    "test_preflight_and_invoke_send_identical_utf8_key_bytes",
    "test_call_mcp_tool_forwards_caller_key",
    "test_serve_async_rejects_non_ascii_idempotency_key_before_send",
    # Operation identity and outcome support (#696 / R10).
    "test_operation_key_is_versioned_and_unambiguous",
    "test_operation_key_survives_process_restart",
    "test_new_client_keeps_identity_even_when_arguments_drift",
    "test_stable_operation_across_restart_with_intent_outcome_and_evidence",
    "test_outcome_apis_report_feature_disabled",
    "test_sync_outcome_apis_report_feature_disabled",
    "test_sync_stable_operation_across_restart_with_intent_outcome_and_evidence",
    "test_action_permit_helper_surfaces_unmounted_route_without_implying_issuance",
}


class ReleaseChecks:
    def __init__(self) -> None:
        self.missing = REQUIRED.copy()
        self.skipped = []

    def pytest_runtest_logreport(self, report) -> None:
        if report.skipped:
            self.skipped.append(report.nodeid)
        if report.when == "call" and report.passed:
            name = report.nodeid.split("[", 1)[0].split("::")[-1]
            self.missing.discard(name)

    def pytest_deselected(self, items) -> None:
        # A passing parameter clears the function name from missing, even
        # when pytest filtered out another case for the same function.
        self.skipped.extend(item.nodeid for item in items)

    def pytest_collectreport(self, report) -> None:
        if report.skipped:
            self.skipped.append(report.nodeid)


def main() -> int:
    import pytest

    expected = tomllib.loads((SDK / "pyproject.toml").read_text())["project"]["version"]
    dist = importlib.metadata.distribution("amw-sdk")
    if dist.version != expected:
        raise SystemExit(f"Expected amw-sdk {expected}, installed {dist.version}")
    for name in ("amw", "b2a_sdk"):
        module = importlib.import_module(name)
        installed = dist.locate_file(f"{name}/__init__.py")
        if module.__version__ != expected or not Path(module.__file__).samefile(
            installed
        ):
            raise SystemExit(f"Unexpected SDK version or import path for {name}")

    checks = ReleaseChecks()
    result = pytest.main(["-q", "-rs", str(SDK / "tests")], plugins=[checks])
    if result:
        return int(result)
    if checks.missing or checks.skipped:
        raise SystemExit(
            f"Release checks missing {sorted(checks.missing)}, skipped {checks.skipped}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
