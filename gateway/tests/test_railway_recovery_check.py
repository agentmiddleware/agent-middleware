"""Run the release gate through its CLI with the Railway process stubbed out."""

from datetime import datetime, timezone
import json
import subprocess
from types import SimpleNamespace

import pytest

from scripts import railway_recovery_check as gate


NOW = datetime(2026, 12, 14, 1, 56, tzinfo=timezone.utc)
CUTOFF = "2026-12-13T17:53:30-08:00"
SEGMENT = "00000001000002AC000000A0"
ARCHIVED = "2026-12-14T01:54:06Z"
TARGET = {
    "project": "amw",
    "environment": "production",
    "service": "database",
    "volume_instance": "db-volume",
}


@pytest.fixture
def rail(monkeypatch, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr(gate, "datetime", Clock)
    limits = {"maxBackupsCount": 10, "maxBackupsUsagePercent": 0.5}
    volume = {
        "id": TARGET["volume_instance"],
        "environmentId": TARGET["environment"],
        "serviceId": TARGET["service"],
        "state": "READY",
        "deletedAt": None,
        "isPendingDeletion": False,
        "currentSizeMB": 400,
        "sizeMB": 1000,
        "volume": {
            "project": {
                "id": TARGET["project"],
                "subscriptionPlanLimit": {"volumes": limits},
            }
        },
    }
    backups = [
        {
            "id": "snapshot",
            "createdAt": "2026-12-14T01:54:00Z",
            "expiresAt": None,
            "referencedMB": 400,
            "usedMB": 99,
        }
    ]
    wal = {
        **TARGET,
        "archiver": {
            "last_archived_wal": SEGMENT,
            "last_archived_time": ARCHIVED,
            "last_failed_time": None,
        },
    }
    estimate = {
        "baseBackupLabel": "20261210-082304F_20261213-082521D",
        "estimatedScratchMB": 900,
        "planMaxSizeMB": 900,
        "likelyToFit": True,
    }
    calls = []

    def run(command, *, timeout, check, capture_output, text):
        assert command[:3] == ["railway", "api", "--compact"]
        assert 0 < timeout <= 30 and check and capture_output and text
        query = command[3].strip()
        assert query.startswith("query(") and "mutation" not in query.lower()
        assert all(flag == "--raw-var" for flag in command[4::2])
        variables = dict(pair.split("=", 1) for pair in command[5::2])
        assert variables["volume"] == TARGET["volume_instance"]
        calls.append(variables)
        if "volumeInstancePitrRestoreEstimate(" in query:
            assert "targetTimestamp: $when" in query
            data = {"volumeInstancePitrRestoreEstimate": estimate}
        else:
            assert "volumeInstance(id: $volume)" in query
            assert "volumeInstanceBackupList(volumeInstanceId: $volume)" in query
            data = {"volumeInstance": volume, "volumeInstanceBackupList": backups}
        return subprocess.CompletedProcess(command, 0, json.dumps({"data": data}))

    monkeypatch.setattr(gate.subprocess, "run", run)
    return SimpleNamespace(
        limits=limits,
        volume=volume,
        backups=backups,
        wal=wal,
        path=tmp_path / "wal.json",
        estimate=estimate,
        calls=calls,
    )


@pytest.fixture
def invoke(rail, capsys):
    def run(*, blocked=False, **options):
        args = []
        for key, value in {**TARGET, "method": "snapshot", **options}.items():
            args.extend(["--" + key.replace("_", "-"), str(value)])
        if options.get("wal_report") == rail.path:
            rail.path.write_text(json.dumps(rail.wal), encoding="utf-8")
        code = gate.main(args)
        out, err = capsys.readouterr()
        assert "private-diagnostic" not in out + err
        if blocked:
            assert code == 1 and not out and err.startswith("BLOCKED:"), (out, err)
            return err
        assert code == 0 and not err, (out, err)
        return json.loads(out)

    return run


@pytest.mark.parametrize("count", [10, 15])
def test_full_production_quota_blocks_before_drain(rail, invoke, count):
    rail.backups[:] = [dict(rail.backups[0], id=str(i)) for i in range(count)]
    message = invoke(blocked=True)
    assert f"{count}/10" in message and "keep writers online" in message
    assert rail.calls == [{"volume": TARGET["volume_instance"]}]


def test_staging_capacity_counts_existing_backups_and_current_volume(rail, invoke):
    rail.volume["environmentId"] = "staging"
    report = invoke(environment="staging")
    assert report["phase"] == "before-drain" and report["backups"] == 1
    assert "snapshot_id" not in report
    # One more MB consumes the remaining space at the plan threshold.
    rail.backups[0]["usedMB"] += 1
    assert "keep writers online" in invoke(environment="staging", blocked=True)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("maxBackupsCount", 0),
        ("maxBackupsCount", True),
        ("maxBackupsUsagePercent", None),
        ("maxBackupsUsagePercent", 50),
        ("maxBackupsUsagePercent", float("nan")),
    ],
)
def test_invalid_plan_limits_block(rail, invoke, key, value):
    rail.limits[key] = value
    invoke(blocked=True)


@pytest.mark.parametrize("key", TARGET)
def test_mismatched_target_blocks(rail, invoke, key):
    if key == "volume_instance":
        rail.volume["id"] = "other"
        invoke(blocked=True)
    else:
        invoke(blocked=True, **{key: "other"})


@pytest.mark.parametrize(
    "changes",
    [
        {"state": "CREATING"},
        {"deletedAt": ARCHIVED},
        {"isPendingDeletion": True},
        {"currentSizeMB": -1},
        {"sizeMB": None},
    ],
)
def test_unavailable_or_unsized_volume_blocks(rail, invoke, changes):
    rail.volume.update(changes)
    invoke(blocked=True)


def test_verify_snapshot_when_it_consumed_last_slot(rail, invoke):
    rail.limits["maxBackupsCount"] = 1
    report = invoke(cutoff=CUTOFF, snapshot_id="snapshot")
    assert report["phase"] == "after-drain"
    assert report["cutoff"] == "2026-12-14T01:53:30+00:00"
    assert report["snapshot_id"] == "snapshot"


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "other"},
        {"createdAt": "2026-12-14T01:53:29Z"},
        {"createdAt": "2026-12-14T01:56:01Z"},
        {"createdAt": "2026-12-14T01:54:00"},
        {"expiresAt": NOW.isoformat()},
        {"referencedMB": 0},
        {"referencedMB": False},
    ],
)
def test_snapshot_must_be_current_and_nonempty(rail, invoke, changes):
    rail.backups[0].update(changes)
    invoke(blocked=True, cutoff=CUTOFF, snapshot_id="snapshot")


def test_snapshot_requires_one_unambiguous_id(rail, invoke):
    rail.backups[0]["id"] = None
    invoke(blocked=True, cutoff=CUTOFF)
    rail.backups[0]["id"] = " "
    invoke(blocked=True, cutoff=CUTOFF, snapshot_id=" ")
    rail.backups[0]["id"] = "snapshot"
    rail.backups *= 2
    invoke(blocked=True, cutoff=CUTOFF, snapshot_id="snapshot")


@pytest.mark.parametrize(
    "cutoff", ["2026-12-14T01:53:30", "2026-12-14T01:56:01Z", "invalid"]
)
def test_cutoff_requires_explicit_timezone_and_cannot_be_in_future(invoke, cutoff):
    invoke(blocked=True, cutoff=cutoff, snapshot_id="snapshot")


def test_pitr_before_and_after_drain_estimate_exact_instant(rail, invoke):
    rail.limits["maxBackupsCount"] = 1  # Full snapshot quota.
    rail.wal["archiver"]["last_failed_time"] = CUTOFF
    args = {"method": "pitr", "wal_report": rail.path}
    before = invoke(**args)
    after = invoke(**args, cutoff=CUTOFF, cutoff_wal=SEGMENT)
    assert before["phase"] == "before-drain"
    assert after["phase"] == "after-drain"
    assert before["target"] == after["archived_at"] == "2026-12-14T01:54:06+00:00"
    assert after["target"] == after["cutoff"] == "2026-12-14T01:53:30+00:00"
    assert after["estimated_scratch_mb"] == 900
    assert after["base_backup"] == rail.estimate["baseBackupLabel"]
    assert rail.calls[1::2] == [
        {"volume": TARGET["volume_instance"], "when": result["target"]}
        for result in (before, after)
    ]


@pytest.mark.parametrize("key", TARGET)
def test_wal_must_match_target_before_requesting_estimate(rail, invoke, key):
    rail.wal[key] = "other"
    invoke(blocked=True, method="pitr", wal_report=rail.path)
    assert len(rail.calls) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"last_archived_wal": "00000001.history"},
        {"last_archived_wal": {"private-diagnostic": True}},
        {"last_archived_time": "2026-12-14T01:50:59Z"},
        {"last_archived_time": "2026-12-14T01:56:01Z"},
        {"last_archived_time": "2026-12-14T01:54:06"},
        {"last_failed_time": ARCHIVED},
        {"last_failed_time": "2026-12-14T01:54:07Z"},
    ],
)
def test_wal_requires_recent_success_after_any_failure(rail, invoke, changes):
    rail.wal["archiver"].update(changes)
    invoke(blocked=True, method="pitr", wal_report=rail.path)
    assert len(rail.calls) == 1


@pytest.mark.parametrize("cutoff", [ARCHIVED, "2026-12-14T01:54:07Z"])
def test_wal_must_strictly_follow_cutoff(rail, invoke, cutoff):
    invoke(
        blocked=True,
        method="pitr",
        wal_report=rail.path,
        cutoff=cutoff,
        cutoff_wal=SEGMENT,
    )
    assert len(rail.calls) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"baseBackupLabel": " "},
        {"baseBackupLabel": {"private-diagnostic": True}},
        {"likelyToFit": False},
        {"likelyToFit": 1},
        {"estimatedScratchMB": 901},
        {"estimatedScratchMB": 0},
        {"planMaxSizeMB": float("inf")},
    ],
)
def test_estimate_needs_base_backup_and_sufficient_capacity(rail, invoke, changes):
    rail.estimate.update(changes)
    invoke(
        blocked=True,
        method="pitr",
        wal_report=rail.path,
        cutoff=CUTOFF,
        cutoff_wal=SEGMENT,
    )
    assert len(rail.calls) == 2


def test_missing_or_mixed_evidence_blocks(rail, invoke):
    invoke(blocked=True, method="pitr")
    invoke(blocked=True, method="pitr", wal_report=rail.path, snapshot_id="snapshot")
    invoke(blocked=True, wal_report=rail.path)
    invoke(blocked=True, snapshot_id="snapshot")


def test_malformed_wal_file_is_not_printed(invoke, tmp_path):
    malformed = tmp_path / "private-diagnostic.json"
    malformed.write_text("private-diagnostic", encoding="utf-8")
    invoke(blocked=True, method="pitr", wal_report=malformed)


@pytest.mark.parametrize(
    "response",
    [
        "private-diagnostic",
        '{"data": null, "errors": [{"message": "private-diagnostic"}]}',
        '{"data": {"volumeInstance": null}}',
        subprocess.CalledProcessError(
            1, "private-diagnostic", stderr="private-diagnostic"
        ),
        subprocess.TimeoutExpired("private-diagnostic", 30),
    ],
)
def test_cli_withholds_railway_error_details(monkeypatch, invoke, response):
    def fail(*args, **kwargs):
        if isinstance(response, Exception):
            raise response
        return subprocess.CompletedProcess(args, 0, response)

    monkeypatch.setattr(gate.subprocess, "run", fail)
    invoke(blocked=True)


@pytest.mark.parametrize(
    "segment",
    ["", SEGMENT[:-1], "00000002000002AC000000A0", "00000001000002AC000000A1"],
)
def test_delayed_segment_is_insufficient_after_drain(rail, invoke, segment):
    invoke(
        blocked=True,
        method="pitr",
        wal_report=rail.path,
        cutoff=CUTOFF,
        cutoff_wal=segment,
    )
    assert len(rail.calls) == 1


def test_require_cutoff_wal_only_for_post_drain_pitr(rail, invoke):
    invoke(blocked=True, method="pitr", wal_report=rail.path, cutoff=CUTOFF)
    invoke(blocked=True, method="pitr", wal_report=rail.path, cutoff_wal=SEGMENT)
    invoke(blocked=True, cutoff=CUTOFF, snapshot_id="snapshot", cutoff_wal=SEGMENT)
    rail.wal["archiver"]["last_archived_wal"] = "00000001000002AC000000A1"
    report = invoke(
        method="pitr", wal_report=rail.path, cutoff=CUTOFF, cutoff_wal=SEGMENT
    )
    assert report["cutoff_wal"] == SEGMENT


@pytest.mark.parametrize("method", ["snapshot", "pitr"])
def test_old_cutoff_cannot_reuse_a_previous_release_check(rail, invoke, method):
    rail.backups[0]["createdAt"] = "2026-12-13T01:41:00Z"
    options = (
        {"snapshot_id": "snapshot"}
        if method == "snapshot"
        else {"wal_report": rail.path, "cutoff_wal": SEGMENT}
    )
    error = invoke(
        blocked=True, method=method, cutoff="2026-12-13T01:40:59Z", **options
    )
    assert "last 15 minutes" in error
    assert len(rail.calls) == 1
