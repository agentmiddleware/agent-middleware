"""Every evidence-bundle write must already be redacted before it hits disk.

CodeQL flags ``path.write_bytes(payload)`` in ``failure_lab.evidence``
(``py/clear-text-storage-sensitive-data``). The sink is generic; the question
is whether any caller can pass an unredacted secret. This test plants
credential-shaped values in every channel that feeds a ``write_bytes`` call
— including receipt ids (filenames + manifest), notes, and scenario ids —
and asserts none of them appear in any written file or path.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from failure_lab.effect_ledger import EffectLedger
from failure_lab.evidence import build_evidence_bundle, verify_bundle_integrity


# Credential-shaped values that ``redact()`` / ``redact_text()`` must mask.
# Each is long enough to be scannable and matches the lab's credential patterns
# (``amw_`` / ``sk_`` / bearer / key-name rules).
API_KEY = "amw_live_SEL831_api_key_should_never_land_on_disk"
BEARER_TOKEN = "Bearer sk_live_SEL831_bearer_token_value_xyz"
TRUST_PRIVATE_KEY = "TRUST_SIGNING_PRIVATE_KEY_B64_SEL831_seed_value_abcdef"
CONFIG_TOKEN = "lab-admin-SEL831-config-token-abcdef12"
RESULT_SECRET = "amw_dev_SEL831_result_observation_secret99"
RECEIPT_SECRET = "amw_live_SEL831_receipt_payload_secret88"
REPRO_SECRET = "amw_live_SEL831_repro_command_secret77"
ENV_SECRET = "amw_live_SEL831_process_env_secret66"
# Credential-shaped identifiers that historically bypassed document-tree
# redact() by landing in filenames, notes, and scenario_ids (SEL-831).
RECEIPT_ID_SECRET = "amw_live_SEL831_receipt_id_secret55"
TEST_ID_SECRET = "amw_live_SEL831_test_id_secret44"
NOTE_RECEIPT_ID_SECRET = "amw_live_SEL831_note_receipt_id_secret33"
# Credential-shaped string seed: environment.json redacts under the seed key
# rule, but manifest.random_seed / reproduction.random_seed historically
# copied the raw value (SEL-831 / AMW review on 2a60edf1).
SEED_SECRET = "amw_live_shape_secret_abcdef123456"
PUBLIC_INTEGER_SEED = 831042

ALL_SECRETS = (
    API_KEY,
    "sk_live_SEL831_bearer_token_value_xyz",  # bare token without Bearer prefix
    TRUST_PRIVATE_KEY,
    CONFIG_TOKEN,
    RESULT_SECRET,
    RECEIPT_SECRET,
    REPRO_SECRET,
    ENV_SECRET,
    RECEIPT_ID_SECRET,
    TEST_ID_SECRET,
    NOTE_RECEIPT_ID_SECRET,
    SEED_SECRET,
)


def _ledger_effect(tmp_path: Path, detail: str) -> dict:
    """Record one effect through the product ledger, then attach test detail.

    The ledger mints ``effect_id``. ``detail`` is a test-supplied string used
    to plant a credential in the downstream-effects write path.
    """
    ledger = EffectLedger(tmp_path / "effects.db")
    outcome = ledger.execute(
        operation_id="op-sel-831",
        request_id="req-sel-831",
        idempotency_key="idem-sel-831",
        amount=1,
        currency="USD",
        customer_id="cust-sel-831",
        payment_id="pay-sel-831",
        configuration="C_gateway_with_native_idempotency",
    )
    assert outcome.record is not None
    row = ledger.effects()[0].as_dict()
    row["detail"] = detail
    return row


def _result_document(
    tmp_path: Path,
    *,
    observation: str,
    event_detail: str,
    test_id: str = "T831",
) -> dict:
    return {
        "test_id": test_id,
        "title": "redaction coverage probe",
        "claim": "No written evidence-bundle file carries an unredacted secret.",
        "definition_version": "1",
        "definition_hash": "b" * 64,
        "started_at": "2026-12-16T00:00:00Z",
        "finished_at": "2026-12-16T00:00:01Z",
        "verdict": "PASS",
        "expected": {},
        "matches_expectation": True,
        "limitations": [],
        "events": [
            {
                "at": "2026-12-16T00:00:00Z",
                "kind": "invoke",
                "detail": event_detail,
            }
        ],
        "configurations": [
            {
                "configuration": "C_gateway_with_native_idempotency",
                "label": "Native controls + Agent Middleware",
                "verdict": "PASS",
                "expectation": "PASS",
                "observation": observation,
                "counters": {},
                "attempts": [],
                "downstream_effects": [
                    _ledger_effect(tmp_path, f"tool saw Authorization: {BEARER_TOKEN}")
                ],
                "crossings": [],
                "gateway": {
                    "api_key_used": API_KEY,
                    "headers": {"Authorization": BEARER_TOKEN},
                },
                "receipts": [],
                "remaining_risks": [],
                "extra": {},
                "error": None,
            }
        ],
    }


def _bundle_bytes(directory: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)).replace(os.sep, "/"): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _assert_no_raw_secrets(written: dict[str, bytes]) -> None:
    leaks: list[str] = []
    for relative, payload in written.items():
        text = payload.decode("utf-8", errors="replace")
        for secret in ALL_SECRETS:
            if secret in relative:
                leaks.append(f"path {relative!r}: raw secret of length {len(secret)}")
            if secret in text:
                leaks.append(f"{relative}: raw secret of length {len(secret)}")
    assert not leaks, "unredacted secrets reached disk:\n" + "\n".join(leaks)


@pytest.fixture
def secret_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUST_SIGNING_PRIVATE_KEY_B64", ENV_SECRET)
    monkeypatch.setenv("STATIC_DEV_API_KEYS", API_KEY)


def test_no_evidence_bundle_file_contains_an_unredacted_secret(
    tmp_path: Path, secret_env: None
) -> None:
    """Plant secrets in every write_bytes input channel; none may survive."""
    target = tmp_path / "bundle"
    document = _result_document(
        tmp_path,
        observation=f"invoke used {RESULT_SECRET} as the agent credential",
        event_detail=f"Authorization: {BEARER_TOKEN}",
        test_id=TEST_ID_SECRET,
    )

    result = build_evidence_bundle(
        target,
        [document],
        environment={
            "run_id": "sel-831-probe",
            "api_key": API_KEY,
            "admin_token": CONFIG_TOKEN,
            "seed": SEED_SECRET,
            "traffic_source": "ci_run",
        },
        trust_keys={
            "issuer": "lab",
            "signing_private_key_b64": TRUST_PRIVATE_KEY,
            "public_key": "not-a-secret-public-material",
        },
        test_configuration={
            "gateway_url": "http://127.0.0.1:8000",
            "api_key": API_KEY,
            "control_token": CONFIG_TOKEN,
            "downstream_bearer_token": BEARER_TOKEN,
        },
        definitions=[
            {
                "test_id": TEST_ID_SECRET,
                "title": "redaction coverage probe",
                "api_key": API_KEY,
                "notes": f"definition must not keep {RESULT_SECRET}",
            }
        ],
        receipts={
            RECEIPT_ID_SECRET: {
                "receipt_id": RECEIPT_ID_SECRET,
                "api_key": API_KEY,
                "authorization": BEARER_TOKEN,
                "payload": {"token": RECEIPT_SECRET},
            },
            # Non-mapping value forces a note that embeds the receipt id.
            # Both receipt keys redact to the same marker, so filenames collide
            # and must take a deterministic -2, -3, … suffix.
            NOTE_RECEIPT_ID_SECRET: "not a mapping",
        },
        verification_results=[
            {
                "receipt_id": RECEIPT_ID_SECRET,
                "api_key": API_KEY,
                "claims": {"SIGNATURE_VALID": True},
            }
        ],
        fault_injection_points=[
            {
                "point": "after_debit",
                "token": CONFIG_TOKEN,
                "detail": f"injected with {RESULT_SECRET}",
            }
        ],
        reproduction_command=(
            f"FAILURE_LAB_API_KEY={REPRO_SECRET} python -m failure_lab.run T831"
        ),
        secret_values=ALL_SECRETS,
        include_environment_secrets=True,
        overwrite=True,
    )

    written = _bundle_bytes(result.directory)
    assert written, "bundle wrote no files"
    expected_paths = {
        "environment.json",
        "trust-keys.json",
        "test-definition.json",
        "event-log.jsonl",
        "downstream-effects.json",
        "gateway-events.json",
        "verification-results.json",
        "summary.html",
        "report.txt",
        "results.json",
        "manifest.json",
    }
    missing = expected_paths - set(written)
    assert not missing, f"expected bundle files missing: {sorted(missing)}"
    assert any(path.startswith("receipts/") for path in written)

    _assert_no_raw_secrets(written)

    # Spot-check that redaction markers actually replaced credential fields
    # rather than the write path simply omitting the documents.
    trust = json.loads(written["trust-keys.json"])
    assert "signing_private_key_b64" in trust
    assert trust["signing_private_key_b64"].startswith("<redacted:")
    assert TRUST_PRIVATE_KEY not in written["trust-keys.json"].decode()

    environment = json.loads(written["environment.json"])
    assert environment["run"]["api_key"].startswith("<redacted:")
    assert environment["test_configuration"]["api_key"].startswith("<redacted:")

    results = json.loads(written["results.json"])
    dumped = json.dumps(results)
    assert RESULT_SECRET not in dumped
    assert API_KEY not in dumped

    manifest = json.loads(written["manifest.json"])
    assert RECEIPT_ID_SECRET not in json.dumps(manifest)
    assert TEST_ID_SECRET not in json.dumps(manifest)
    assert NOTE_RECEIPT_ID_SECRET not in json.dumps(manifest)
    assert all(
        RECEIPT_ID_SECRET not in entry.get("path", "")
        and NOTE_RECEIPT_ID_SECRET not in entry.get("path", "")
        for entry in manifest.get("receipts", [])
    )
    assert all(
        TEST_ID_SECRET not in scenario_id
        for scenario_id in manifest["reproduction"]["scenario_ids"]
    )
    receipt_paths = [entry["path"] for entry in manifest.get("receipts", [])]
    assert len(receipt_paths) == 2
    assert len(set(receipt_paths)) == 2
    assert any(path.endswith("-2.json") for path in receipt_paths)
    # Manifest paths must still name the files that exist on disk.
    integrity = verify_bundle_integrity(result.directory)
    assert integrity.ok, integrity.problems


def test_string_seed_is_redacted_and_integer_seed_is_kept(
    tmp_path: Path, secret_env: None
) -> None:
    """String seeds must not land in any written file; int seeds must.

    ``environment.json`` already redacts under the ``seed`` key rule. The
    gap was ``manifest.json`` / ``reproduction.random_seed`` copying
    ``environment["seed"]`` raw (AMW FAIL on 2a60edf1).
    """
    document = _result_document(
        tmp_path,
        observation="seed redaction probe",
        event_detail="no credential in event",
    )

    string_target = tmp_path / "string-seed"
    string_result = build_evidence_bundle(
        string_target,
        [document],
        environment={
            "run_id": "sel-831-seed-string",
            "seed": SEED_SECRET,
            "traffic_source": "ci_run",
        },
        secret_values=(SEED_SECRET,),
        include_environment_secrets=True,
        overwrite=True,
    )
    string_written = _bundle_bytes(string_result.directory)
    assert string_written
    for relative, payload in string_written.items():
        text = payload.decode("utf-8", errors="replace")
        assert SEED_SECRET not in relative, relative
        assert SEED_SECRET not in text, relative

    environment = json.loads(string_written["environment.json"])
    assert environment["run"]["seed"].startswith("<redacted:")
    assert environment["random_seed"].startswith("<redacted:")

    manifest = json.loads(string_written["manifest.json"])
    assert isinstance(manifest["random_seed"], str)
    assert manifest["random_seed"].startswith("<redacted:")
    assert isinstance(manifest["reproduction"]["random_seed"], str)
    assert manifest["reproduction"]["random_seed"].startswith("<redacted:")
    assert SEED_SECRET not in json.dumps(manifest)

    int_target = tmp_path / "int-seed"
    int_result = build_evidence_bundle(
        int_target,
        [document],
        environment={
            "run_id": "sel-831-seed-int",
            "seed": PUBLIC_INTEGER_SEED,
            "traffic_source": "ci_run",
        },
        random_seed=PUBLIC_INTEGER_SEED,
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    int_written = _bundle_bytes(int_result.directory)
    int_manifest = json.loads(int_written["manifest.json"])
    assert int_manifest["random_seed"] == PUBLIC_INTEGER_SEED
    assert int_manifest["reproduction"]["random_seed"] == PUBLIC_INTEGER_SEED
    int_environment = json.loads(int_written["environment.json"])
    assert int_environment["random_seed"] == PUBLIC_INTEGER_SEED
    assert int_environment["run"]["seed"] == PUBLIC_INTEGER_SEED
    assert verify_bundle_integrity(int_result.directory).ok


def _colliding_receipt_markers(count: int) -> dict[str, str]:
    """Build count receipt ids that collapse onto the same redacted filename.

    The first id is the literal stem that a ``-2`` collision suffix would claim.
    The rest are credential-shaped ids that redact to the same marker, so a
    one-shot ``-2`` suffix overwrites the first receipt and leaves integrity
    green unless the writer loops and the checker counts every input.
    """
    if count < 2:
        raise ValueError("need at least two receipts to collide")
    markers: dict[str, str] = {
        "redacted_credential-2": "payload-literal-stem",
    }
    for index in range(count - 1):
        # Twelve trailing chars so the credential shape rule fires.
        receipt_id = f"amw_{'abcdefghijkl'[index % 12] * 12}"
        markers[receipt_id] = f"payload-{index}"
    return markers


def _assert_all_receipts_survive(directory: Path, markers: dict[str, str]) -> None:
    written = _bundle_bytes(directory)
    manifest = json.loads(written["manifest.json"])
    receipt_rows = manifest["receipts"]
    paths = [row["path"] for row in receipt_rows]
    assert len(paths) == len(markers)
    assert len(set(paths)) == len(markers)
    # Case-insensitive volumes treat names that differ only by case as one file.
    assert len({path.casefold() for path in paths}) == len(markers)
    recovered = {json.loads(written[path])["marker"] for path in paths}
    assert recovered == set(markers.values())
    for relative in paths:
        assert relative in written
    integrity = verify_bundle_integrity(directory)
    assert integrity.ok, integrity.problems
    # Every input receipt is counted: distinct receipts[] paths match inputs.
    assert len(receipt_rows) == len(markers)
    assert len({row["path"] for row in receipt_rows}) == len(markers)


def test_three_colliding_receipt_ids_keep_distinct_paths(tmp_path: Path) -> None:
    """Three ids that share one redacted filename must all survive.

    Order: literal ``redacted_credential-2``, then two ``amw_…`` ids that both
    redact to ``redacted_credential``. A one-shot ``-2`` suffix reuses the
    first path, overwrites its payload, and used to leave integrity ok.
    """
    markers = _colliding_receipt_markers(3)
    document = _result_document(
        tmp_path,
        observation="three-id receipt filename collision probe",
        event_detail="no credential in event",
    )
    credential_ids = [
        receipt_id for receipt_id in markers if receipt_id.startswith("amw_")
    ]
    result = build_evidence_bundle(
        tmp_path / "bundle-three",
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    _assert_all_receipts_survive(result.directory, markers)
    written = _bundle_bytes(result.directory)
    manifest = json.loads(written["manifest.json"])
    paths = [row["path"] for row in manifest["receipts"]]
    assert "receipts/redacted_credential.json" in paths
    assert "receipts/redacted_credential-2.json" in paths
    assert "receipts/redacted_credential-3.json" in paths
    dumped = json.dumps(manifest)
    assert all(receipt_id not in dumped for receipt_id in credential_ids)
    assert all(
        all(receipt_id not in relative for receipt_id in credential_ids)
        for relative in written
    )


@pytest.mark.parametrize("count", [4, 5, 8])
def test_n_colliding_receipt_ids_keep_distinct_paths(
    tmp_path: Path, count: int
) -> None:
    """N colliding redacted ids keep distinct -2, -3, … paths; integrity counts all."""
    markers = _colliding_receipt_markers(count)
    document = _result_document(
        tmp_path,
        observation=f"{count}-id receipt filename collision probe",
        event_detail="no credential in event",
    )
    result = build_evidence_bundle(
        tmp_path / f"bundle-n-{count}",
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    _assert_all_receipts_survive(result.directory, markers)
    path_set = {
        row["path"]
        for row in json.loads(_bundle_bytes(result.directory)["manifest.json"])[
            "receipts"
        ]
    }
    assert "receipts/redacted_credential.json" in path_set
    for suffix in range(2, count + 1):
        assert f"receipts/redacted_credential-{suffix}.json" in path_set


def test_integrity_check_rejects_duplicate_receipt_paths(tmp_path: Path) -> None:
    """Duplicate receipts[] paths mean a receipt was lost; integrity must fail."""
    markers = _colliding_receipt_markers(3)
    document = _result_document(
        tmp_path,
        observation="integrity duplicate receipt path probe",
        event_detail="no credential in event",
    )
    result = build_evidence_bundle(
        tmp_path / "bundle-dup",
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    manifest_path = result.directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # Simulate the one-shot overwrite index: two receipts claim the same path.
    assert len(manifest["receipts"]) >= 2
    manifest["receipts"][0]["path"] = manifest["receipts"][1]["path"]
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    integrity = verify_bundle_integrity(result.directory)
    assert not integrity.ok
    assert any("distinct paths" in problem for problem in integrity.problems)


def test_case_aliased_receipt_ids_keep_distinct_paths(tmp_path: Path) -> None:
    """Receipt ids that differ only by case must not share a filename.

    A case-sensitive set treats ``Receipt-A.json`` and ``receipt-a.json`` as
    distinct, so both writes succeed on ext4. On a case-insensitive volume
    the later write overwrites the earlier file while integrity still
    reports ok unless allocation and the checker compare casefolded names.
    """
    markers = {
        "Redacted_Credential": "payload-literal-stem",
        "amw_aaaaaaaaaaaa": "payload-redacted",
        "Receipt-A": "payload-receipt-a-upper",
        "receipt-a": "payload-receipt-a-lower",
        "Alpha": "payload-alpha-title",
        "alpha": "payload-alpha-lower",
        "ALPHA": "payload-alpha-upper",
    }
    document = _result_document(
        tmp_path,
        observation="case-aliased receipt filename probe",
        event_detail="no credential in event",
    )
    result = build_evidence_bundle(
        tmp_path / "bundle-casefold",
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    _assert_all_receipts_survive(result.directory, markers)
    written = _bundle_bytes(result.directory)
    manifest = json.loads(written["manifest.json"])
    paths = [row["path"] for row in manifest["receipts"]]
    assert len({path.casefold() for path in paths}) == len(markers)
    assert "amw_aaaaaaaaaaaa" not in json.dumps(manifest)


def test_integrity_check_rejects_casefold_duplicate_receipt_paths(
    tmp_path: Path,
) -> None:
    """receipts[] paths that differ only by case are the same file on FAT/NTFS."""
    markers = _colliding_receipt_markers(3)
    document = _result_document(
        tmp_path,
        observation="integrity casefold duplicate receipt path probe",
        event_detail="no credential in event",
    )
    result = build_evidence_bundle(
        tmp_path / "bundle-casefold-dup",
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    manifest_path = result.directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["receipts"]) >= 2
    original = manifest["receipts"][1]["path"]
    swapped = original.swapcase()
    assert swapped != original
    assert swapped.casefold() == original.casefold()
    manifest["receipts"][0]["path"] = swapped
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    integrity = verify_bundle_integrity(result.directory)
    assert not integrity.ok
    assert any(
        "collide case-insensitively" in problem for problem in integrity.problems
    )


def test_three_colliding_receipts_keep_every_payload(tmp_path: Path) -> None:
    """A collision must keep every payload, not merely a suffix spelling.

    These ids overwrite on 35bee39e: the third write lands on
    ``redacted_credential-0002.json`` and the first receipt is lost. The
    assertion is recovered markers and path count, not ``-0002`` vs ``-3``.
    """
    markers = {
        "redacted_credential-0002": "payload-literal-0002",
        "amw_aaaaaaaaaaaa": "payload-redacted-a",
        "amw_bbbbbbbbbbbb": "payload-redacted-b",
    }
    document = _result_document(
        tmp_path,
        observation="three-id receipt payload survival probe",
        event_detail="no credential in event",
    )
    result = build_evidence_bundle(
        tmp_path / "bundle-payloads",
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    written = _bundle_bytes(result.directory)
    manifest = json.loads(written["manifest.json"])
    receipt_rows = manifest["receipts"]
    paths = [row["path"] for row in receipt_rows]
    assert len(paths) == len(markers)
    recovered = [json.loads(written[path])["marker"] for path in paths]
    assert set(recovered) == set(markers.values())
    assert len(set(paths)) == len(markers)
    assert len({row["path"] for row in receipt_rows}) == len(markers)


def _build_marker_bundle(tmp_path: Path, name: str, markers: dict[str, str]) -> Path:
    document = _result_document(
        tmp_path,
        observation=f"{name} receipt filename probe",
        event_detail="no credential in event",
    )
    result = build_evidence_bundle(
        tmp_path / name,
        [document],
        receipts={
            receipt_id: {"receipt_id": receipt_id, "marker": marker}
            for receipt_id, marker in markers.items()
        },
        secret_values=(),
        include_environment_secrets=False,
        overwrite=True,
    )
    return result.directory


def test_case_only_colliding_receipt_ids_keep_distinct_paths(
    tmp_path: Path,
) -> None:
    """Ids that differ only by case must keep distinct casefolded paths.

    On a case-insensitive volume, ``Receipt-A.json`` and ``receipt-a.json``
    are the same file. A case-sensitive allocator keeps both manifest rows,
    the second write overwrites the first payload, and integrity still
    returns ok. The on-disk name of the first claimant keeps its original
    case.
    """
    cases = (
        {"Receipt-A": "payload-upper", "receipt-a": "payload-lower"},
        {
            "Alpha": "payload-alpha",
            "alpha": "payload-lower-alpha",
            "ALPHA": "payload-caps-alpha",
        },
    )
    for index, markers in enumerate(cases):
        directory = _build_marker_bundle(tmp_path, f"bundle-case-{index}", markers)
        written = _bundle_bytes(directory)
        manifest = json.loads(written["manifest.json"])
        receipt_rows = manifest["receipts"]
        paths = [row["path"] for row in receipt_rows]
        assert len(paths) == len(markers)
        assert len({path.casefold() for path in paths}) == len(markers)
        first_id = next(iter(markers))
        assert f"receipts/{first_id}.json" in paths
        for row in receipt_rows:
            payload = json.loads(written[row["path"]])
            assert payload["marker"] == markers[row["receipt_id"]]
        integrity = verify_bundle_integrity(directory)
        assert integrity.ok, integrity.problems


def test_integrity_check_rejects_case_insensitive_duplicate_paths(
    tmp_path: Path,
) -> None:
    """Case-aliased receipts[] paths collide on a case-insensitive volume."""
    markers = {
        "Receipt-A": "payload-upper",
        "receipt-a": "payload-lower",
    }
    directory = _build_marker_bundle(tmp_path, "bundle-case-dup", markers)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["receipts"]) == 2
    # Point the second row at a case-aliased copy of the first path.
    manifest["receipts"][1]["path"] = manifest["receipts"][0]["path"].swapcase()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    integrity = verify_bundle_integrity(directory)
    assert not integrity.ok
    assert any(
        "collide case-insensitively" in problem for problem in integrity.problems
    )
