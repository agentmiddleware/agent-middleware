"""Exercise the offline report boundary without a provider or a real database."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import socket
import subprocess
from uuid import uuid4

import pytest

from scripts import railway_restore_evidence as gate


@pytest.fixture
def drill(monkeypatch, tmp_path, capsys):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 16, 10, 27, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(gate, "datetime", Clock)

    def forbidden(*args, **kwargs):
        pytest.fail("offline evidence validation must not call a provider")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    source = {key: str(uuid4()) for key in gate.SCOPE}
    target = {**source, "environment": str(uuid4()), "volume_instance": str(uuid4())}
    revision = "062_intents"
    expected = {
        **source,
        "method": "pitr",
        "cutoff": "2026-01-16T10:20:30Z",
        "revision": revision,
    }
    restore = {
        "provider": "railway",
        "method": "pitr",
        "operation_id": str(uuid4()),
        "status": "completed",
        "cutoff": expected["cutoff"],
        "recovery_point": "2026-01-16T02:20:30-08:00",
        "started_at": "2026-01-16T10:22:00Z",
        "finished_at": "2026-01-16T10:23:00.250000Z",
        "verified_at": "2026-01-16T10:26:00Z",
    }

    def counts(label):
        digest = sha256(label).hexdigest()
        return {
            "source_rows": 2,
            "restored_rows": 2,
            "source_sha256": digest,
            "restored_sha256": digest,
        }

    report = {
        "source": source,
        "target": target,
        "restore": restore,
        "schema": {
            "source_revision": revision,
            "restored_revision": revision,
            "packaged_head": revision,
            "required_objects_present": True,
        },
        "receipts": {**counts(b"receipts"), "signatures_verified": 2},
        "ledger": {**counts(b"ledger"), "entries_checked": 2, "reconciled": True},
        "audit": {
            **counts(b"audit"),
            "checked_events": 2,
            "valid": True,
            "complete": True,
        },
        "replay": {
            "reconnected": True,
            "same_key": True,
            "same_payload": True,
            "same_receipt": True,
            "same_response": True,
            "new_debits": 0,
            "new_receipts": 0,
            "redispatches": 0,
        },
        "isolation": {
            "isolated": True,
            "production_traffic": False,
            "external_dispatches": False,
        },
    }
    path = tmp_path / "private-diagnostic.json"

    def invoke(*, blocked=True, raw=None, mode=0o600, file=None, **kwargs):
        if file is None:
            path.write_bytes(json.dumps(report).encode() if raw is None else raw)
            path.chmod(mode)
            file = path
        args = []
        for key, value in {**expected, "evidence": file, **kwargs}.items():
            args.extend(["--" + key.replace("_", "-"), str(value)])
        code = gate.main(args)
        out, err = capsys.readouterr()
        assert "private-diagnostic" not in out + err
        assert not any(
            value in out + err
            for value in (*source.values(), *target.values(), restore["operation_id"])
            if value.strip()
        )
        if blocked:
            assert code == 1 and not out and err.startswith("BLOCKED:")
        else:
            assert code == 0 and not err
            return json.loads(out)

    return report, invoke, path


def test_private_pitr_report_returns_only_timing_and_method(drill):
    _, invoke, path = drill
    expected = {
        "check": "operator-evidence-only",
        "method": "pitr",
        "restore_seconds": 60.25,
        "cutoff_to_verification_seconds": 330,
        "recovery_point_offset_seconds": 0,
    }
    assert invoke(blocked=False, mode=0o400) == expected
    original = path.read_bytes()
    assert invoke(blocked=False, file=path) == expected
    assert path.read_bytes() == original and path.stat().st_mode & 0o777 == 0o400


def test_newer_snapshot_requires_matching_method_and_precedes_restore(drill):
    report, invoke, _ = drill
    report["restore"].update(method="snapshot", recovery_point="2026-01-16T10:21:10Z")
    invoke()
    assert (
        invoke(blocked=False, method="snapshot")["recovery_point_offset_seconds"] == 40
    )
    for point in ("2026-01-16T10:20:29Z", "2026-01-16T10:22:01Z"):
        report["restore"]["recovery_point"] = point
        invoke(method="snapshot")


def test_every_section_and_field_is_mandatory(drill):
    report, invoke, _ = drill
    for section, values in report.items():
        raw = json.dumps(
            {key: value for key, value in report.items() if key != section}
        )
        invoke(raw=raw.encode())
        for field in values:
            incomplete = {key: value for key, value in values.items() if key != field}
            invoke(raw=json.dumps({**report, section: incomplete}).encode())
            invoke(
                raw=json.dumps({**report, section: {**values, field: None}}).encode()
            )


@pytest.mark.parametrize("name", [*gate.SCOPE, "cutoff", "revision"])
def test_wrong_inventory_or_cutoff_does_not_pass(drill, name):
    _, invoke, _ = drill
    value = {"cutoff": "2026-01-16T10:20:31Z", "revision": "061_transparency"}.get(
        name, str(uuid4())
    )
    invoke(**{name: value})


def test_isolated_pitr_copy_in_a_new_service_requires_a_new_volume_and_no_traffic(
    drill,
):
    report, invoke, _ = drill
    source = report["source"]
    report["target"].update(environment=source["environment"], service=str(uuid4()))
    invoke(blocked=False)
    report["isolation"]["production_traffic"] = True
    invoke()
    report["isolation"]["production_traffic"] = False
    report["target"]["volume_instance"] = source["volume_instance"]
    invoke()


@pytest.mark.parametrize("key", ["volume_instance", "environment"])
def test_restore_must_be_isolated_from_source(drill, key):
    report, invoke, _ = drill
    report["target"][key] = report["source"][key]
    invoke()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("restore.provider", "local"),
        ("restore.method", "pg_restore"),
        ("restore.status", "pending"),
        ("restore.operation_id", " "),
        ("target.service", "localhost"),
        ("target.project", "00000000-0000-0000-0000-000000000000"),
        ("restore.recovery_point", "2026-01-16T10:20:31Z"),
        ("restore.started_at", "2026-01-16T10:23:00.250000Z"),
        ("restore.started_at", "2026-01-16T10:19:00Z"),
        ("restore.finished_at", "2026-01-16T10:27:00Z"),
        ("restore.verified_at", "9999-12-31T00:00:00Z"),
        ("restore.verified_at", "2026-01-16T10:26:00"),
        ("restore.started_at", "2026-01-16T10:22:00+00:60"),
        ("schema.source_revision", "061_transparency"),
        ("schema.restored_revision", "061_transparency"),
        ("schema.packaged_head", "061_transparency"),
        ("schema.required_objects_present", 1),
        ("receipts.restored_rows", 1),
        ("receipts.signatures_verified", 1),
        ("receipts.signatures_verified", 2.0),
        ("receipts.restored_sha256", sha256(b"other").hexdigest()),
        ("ledger.source_rows", 3),
        ("ledger.entries_checked", 0),
        ("ledger.reconciled", False),
        ("ledger.reconciled", "true"),
        ("audit.checked_events", 1),
        ("audit.complete", False),
        ("audit.valid", False),
        ("audit.valid", 1),
        ("audit.complete", "true"),
        ("replay.reconnected", False),
        ("replay.same_key", False),
        ("replay.same_payload", False),
        ("replay.same_receipt", False),
        ("replay.same_response", 1),
        ("replay.new_debits", 1),
        ("replay.new_receipts", False),
        ("replay.redispatches", 1),
        ("isolation.isolated", False),
        ("isolation.production_traffic", True),
        ("isolation.external_dispatches", True),
        ("isolation.production_traffic", 0),
        ("isolation.extra", "private-diagnostic"),
    ],
)
def test_partial_inconsistent_or_local_evidence_blocks(drill, name, value):
    report, invoke, _ = drill
    section, field = name.split(".")
    report[section][field] = value
    invoke()


@pytest.mark.parametrize("count", [0, -1, True])
def test_empty_or_invalid_counts_even_if_equal(drill, count):
    report, invoke, _ = drill
    report["receipts"].update(
        source_rows=count, restored_rows=count, signatures_verified=count
    )
    invoke()


@pytest.mark.parametrize("digest", ["", "partial", sha256(b"").hexdigest()])
def test_matching_empty_or_malformed_fingerprints_are_insufficient(drill, digest):
    report, invoke, _ = drill
    report["audit"].update(source_sha256=digest, restored_sha256=digest)
    invoke()


@pytest.mark.parametrize("marker", ["directory", "file"])
def test_report_inside_git_checkout_is_rejected_even_via_parent_alias(drill, marker):
    _, invoke, path = drill
    invoke(blocked=False)
    checkout = path.parent / "checkout"
    reports = checkout / "reports"
    reports.mkdir(parents=True)
    git = checkout / ".git"
    if marker == "directory":
        git.mkdir()
    else:
        git.touch()  # Linked worktrees use a file instead of a directory.
    moved = path.rename(reports / path.name)
    invoke(file=moved)
    alias = path.parent / "alias"
    alias.symlink_to(reports, target_is_directory=True)
    invoke(file=alias / path.name)


def test_report_with_another_hard_link_is_rejected(drill):
    _, invoke, path = drill
    invoke(blocked=False)
    second = path.with_suffix(".copy")
    second.hardlink_to(path)
    invoke(file=path)
    second.unlink()
    invoke(file=path, blocked=False)


def test_duplicate_nested_keys_invalid_encoding_and_untrusted_files(drill):
    report, invoke, path = drill
    valid = json.dumps(report).encode()
    invoke(raw=valid.replace(b'"valid": true', b'"valid": false, "valid": true'))
    invoke(raw=valid + b" " * gate.MAX_BYTES)
    invoke(raw=b"\xffprivate-diagnostic")
    invoke(raw=b"[]")
    invoke(mode=0o640)
    path.chmod(0o600)
    link = path.with_suffix(".link")
    link.symlink_to(path)
    invoke(file=link)
    invoke(file=path.parent)
    invoke(file=path.with_suffix(".missing"))
    fifo = path.with_suffix(".pipe")
    os.mkfifo(fifo, 0o600)
    invoke(file=fifo)
