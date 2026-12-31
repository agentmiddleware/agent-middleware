"""Read-only AMW recovery checks before draining writers and before migration."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import re
import subprocess
import sys

_VOLUME = """
query($volume: String!) {
  volumeInstance(id: $volume) {
    id environmentId serviceId state deletedAt isPendingDeletion currentSizeMB sizeMB
    volume { project { id subscriptionPlanLimit } }
  }
  volumeInstanceBackupList(volumeInstanceId: $volume) {
    id createdAt expiresAt referencedMB usedMB
  }
}
"""
_ESTIMATE = """
query($volume: String!, $when: DateTime!) {
  volumeInstancePitrRestoreEstimate(volumeInstanceId: $volume, targetTimestamp: $when) {
    baseBackupLabel estimatedScratchMB planMaxSizeMB likelyToFit
  }
}
"""


class Blocked(Exception):
    """A safe operator message without service responses or credentials."""


def railway(query, **variables):
    command = ["railway", "api", "--compact", query]
    for name, value in variables.items():
        command.extend(["--raw-var", f"{name}={value}"])
    reply = subprocess.run(
        command, timeout=30, check=True, capture_output=True, text=True
    )
    result = json.loads(reply.stdout)
    if result.get("errors") or not result.get("data"):
        raise Blocked("Railway returned incomplete data")
    return result["data"]


def instant(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise Blocked("use timestamps with an explicit timezone")
    return parsed.astimezone(timezone.utc)


def size(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise Blocked("missing or invalid storage figures")
    return value


def check(args, now):
    data = railway(_VOLUME, volume=args.volume_instance)
    instance = data["volumeInstance"]
    project = instance["volume"]["project"]
    if (
        instance["id"] != args.volume_instance
        or instance["environmentId"] != args.environment
        or instance["serviceId"] != args.service
        or project["id"] != args.project
        or instance["state"] != "READY"
        or instance["deletedAt"] is not None
        or instance["isPendingDeletion"] is not False
    ):
        raise Blocked("volume is unavailable or belongs to another target")
    backups = data["volumeInstanceBackupList"]
    if not isinstance(backups, list):
        raise Blocked("backup inventory unavailable")
    limits = project["subscriptionPlanLimit"]["volumes"]
    limit = limits["maxBackupsCount"]
    if type(limit) is not int or limit < 1:
        raise Blocked("unknown backup limit")
    cutoff = instant(args.cutoff) if args.cutoff is not None else None
    # A matching snapshot ID and cutoff can both survive a previous shell
    # session. Treat this as a short-lived operational check only.
    if cutoff and not now - timedelta(minutes=15) <= cutoff <= now:
        raise Blocked("drain cutoff must be within the last 15 minutes")
    report = {
        "method": args.method,
        "phase": "after-drain" if cutoff else "before-drain",
        "volume_instance": args.volume_instance,
        "backups": len(backups),
        "backup_limit": limit,
    }
    if cutoff:
        report["cutoff"] = cutoff.isoformat()
    if args.cutoff_wal is not None and (args.method != "pitr" or not cutoff):
        raise Blocked("cutoff WAL is only for post-drain PITR verification")
    if args.method == "snapshot":
        if args.wal_report or (cutoff is None and args.snapshot_id):
            raise Blocked("snapshot ID is only for post-drain snapshot verification")
        if cutoff:
            if not args.snapshot_id or not args.snapshot_id.strip():
                raise Blocked("supply the new snapshot ID on this volume")
            matches = [b for b in backups if b["id"] == args.snapshot_id]
            if len(matches) != 1:
                raise Blocked("supply the new snapshot ID on this volume")
            backup = matches[0]
            if (
                not cutoff <= instant(backup["createdAt"]) <= now
                or size(backup["referencedMB"]) <= 0
                or (
                    backup["expiresAt"] is not None
                    and instant(backup["expiresAt"]) <= now
                )
            ):
                raise Blocked("snapshot is stale, empty or expired")
            return {**report, "snapshot_id": args.snapshot_id}
        if len(backups) >= limit:
            raise Blocked(
                f"snapshot quota full ({len(backups)}/{limit}), keep writers online"
            )
        # Conservative upper bound: assume no block sharing with prior backups.
        fraction = size(limits["maxBackupsUsagePercent"])
        used = sum(size(b["usedMB"]) for b in backups)
        if not 0 < fraction <= 1 or (
            used + size(instance["currentSizeMB"])
            >= size(instance["sizeMB"]) * fraction
        ):
            raise Blocked("insufficient confirmed snapshot space, keep writers online")
        return report

    if args.snapshot_id or not args.wal_report:
        raise Blocked("PITR requires a recent scoped WAL report")
    wal = json.loads(args.wal_report.read_text(encoding="utf-8"))
    if (
        wal["volume_instance"] != args.volume_instance
        or wal["service"] != args.service
        or wal["environment"] != args.environment
        or wal["project"] != args.project
    ):
        raise Blocked("WAL report belongs to another target")
    archive = wal["archiver"]
    archived = instant(archive["last_archived_time"])
    failed = archive["last_failed_time"]
    if (
        not isinstance(archive["last_archived_wal"], str)
        or not re.fullmatch(r"[0-9A-F]{24}", archive["last_archived_wal"])
        or not now - timedelta(minutes=5) <= archived <= now
        or (failed is not None and instant(failed) >= archived)
        or (cutoff and archived <= cutoff)
    ):
        raise Blocked(
            "need a recent successful WAL archive after the cutoff and any failure"
        )
    # A delayed, older segment can finish archiving *after* a drain.
    # Compare fixed-width segment names only within the same timeline.
    if cutoff:
        segment = archive["last_archived_wal"]
        if (
            not args.cutoff_wal
            or not re.fullmatch(r"[0-9A-F]{24}", args.cutoff_wal)
            or segment[:8] != args.cutoff_wal[:8]
            or segment < args.cutoff_wal
        ):
            raise Blocked("need archival through the cutoff WAL on the same timeline")
        report["cutoff_wal"] = args.cutoff_wal
    target = (cutoff or archived).isoformat()
    estimate = railway(_ESTIMATE, volume=args.volume_instance, when=target)[
        "volumeInstancePitrRestoreEstimate"
    ]
    if (
        not estimate
        or not isinstance(estimate["baseBackupLabel"], str)
        or not estimate["baseBackupLabel"].strip()
        or estimate["likelyToFit"] is not True
        or not 0
        < size(estimate["estimatedScratchMB"])
        <= size(estimate["planMaxSizeMB"])
    ):
        raise Blocked("no usable PITR base or insufficient restore capacity")
    return {
        **report,
        "target": target,
        "archived_at": archived.isoformat(),
        "base_backup": estimate["baseBackupLabel"],
        "estimated_scratch_mb": estimate["estimatedScratchMB"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("project", "environment", "service", "volume-instance"):
        parser.add_argument(f"--{field}", required=True, help="Railway ID")
    parser.add_argument("--method", required=True, choices=["snapshot", "pitr"])
    parser.add_argument(
        "--cutoff", help="UTC instant recorded after the last writer stopped"
    )
    parser.add_argument(
        "--cutoff-wal", help="WAL filename recorded after drain for PITR"
    )
    parser.add_argument("--snapshot-id", help="new backup ID after drain")
    parser.add_argument(
        "--wal-report", type=Path, help="scoped archive statistics JSON"
    )
    args = parser.parse_args(argv)
    try:
        report = check(args, datetime.now(timezone.utc))
    except Blocked as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OverflowError,
        subprocess.SubprocessError,
    ):
        print("BLOCKED: unable to verify Railway or recovery data", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
