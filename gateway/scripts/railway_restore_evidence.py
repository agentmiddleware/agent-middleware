"""Check a restricted, operator-collected Railway drill report offline."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
from uuid import UUID


SCOPE = ("project", "environment", "service", "volume_instance")
TIMES = ("cutoff", "recovery_point", "started_at", "finished_at", "verified_at")
MAX_BYTES = 65536


class Blocked(Exception):
    """Report only fixed diagnostics, never evidence, paths or identifiers."""


def unique_fields(items):
    result = dict(items)
    if len(result) != len(items):
        raise Blocked("duplicate evidence field")
    return result


def read_report(path):
    # Resolve directory aliases, leaving the file itself subject to O_NOFOLLOW.
    path = Path(path)
    parent = Path(os.path.realpath(path.parent, strict=True))
    if any(os.path.lexists(root / ".git") for root in (parent, *parent.parents)):
        raise Blocked("store the drill report outside Git")
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(parent / path.name, flags), "rb") as file:
        info = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
        ):
            raise Blocked("require a private, owner-only regular file with one link")
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Blocked("evidence file too large")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)


def fields(obj, *names):
    if not isinstance(obj, dict) or obj.keys() != set(names):
        raise Blocked("missing or unexpected evidence fields")


def instant(value):
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        raise Blocked("need a timestamp with explicit time zone")
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def check_rows(report, section, count, *verdicts):
    rows = report[section]
    fields(
        rows,
        "source_rows",
        "restored_rows",
        "source_sha256",
        "restored_sha256",
        count,
        *verdicts,
    )
    total = rows["source_rows"]
    if (
        any(
            type(rows[key]) is not int or rows[key] != total
            for key in ("source_rows", "restored_rows", count)
        )
        or total <= 0
        or not re.fullmatch("[a-f0-9]{64}", rows["source_sha256"])
        or rows["source_sha256"] == sha256(b"").hexdigest()
        or rows["source_sha256"] != rows["restored_sha256"]
        or any(rows[key] is not True for key in verdicts)
    ):
        raise Blocked(f"need matching, fully checked {section} evidence")


def check(report, args, now):
    fields(
        report,
        "source",
        "target",
        "restore",
        "schema",
        "receipts",
        "ledger",
        "audit",
        "replay",
        "isolation",
    )
    source, target = report["source"], report["target"]
    for scope in (source, target):
        fields(scope, *SCOPE)
        for value in scope.values():
            identifier = UUID(value)
            if not identifier.int or str(identifier) != value:
                raise Blocked("invalid Railway ID")
    if source != {key: getattr(args, key) for key in SCOPE}:
        raise Blocked("source differs from release inventory")
    # A Railway service can have multiple instances across environments.
    # PITR can instead create a new service within the source environment.
    same_instance = all(
        source[key] == target[key] for key in ("environment", "service")
    )
    if same_instance or source["volume_instance"] == target["volume_instance"]:
        raise Blocked("require a separate service instance and restored volume")

    restore = report["restore"]
    fields(restore, "provider", "method", "operation_id", "status", *TIMES)
    if (
        restore["provider"] != "railway"
        or restore["method"] != args.method
        or restore["status"] != "completed"
        or not re.fullmatch("[A-Za-z0-9_-]{1,128}", restore["operation_id"])
    ):
        raise Blocked("need a completed Railway restore using the selected method")
    cutoff, point, start, end, verified = (instant(restore[key]) for key in TIMES)
    if (
        cutoff != instant(args.cutoff)
        or not cutoff <= point <= start < end <= verified <= now
        or (args.method == "pitr" and point != cutoff)
    ):
        raise Blocked("wrong cutoff, recovery point or drill chronology")

    schema = report["schema"]
    revisions = ("source_revision", "restored_revision", "packaged_head")
    fields(schema, *revisions, "required_objects_present")
    if (
        not re.fullmatch("[A-Za-z0-9_]+", args.revision)
        or any(schema[key] != args.revision for key in revisions)
        or schema["required_objects_present"] is not True
    ):
        raise Blocked("schema parity unconfirmed")
    check_rows(report, "receipts", "signatures_verified")
    check_rows(report, "ledger", "entries_checked", "reconciled")
    check_rows(report, "audit", "checked_events", "valid", "complete")

    replay = report["replay"]
    required = (
        "reconnected",
        "same_key",
        "same_payload",
        "same_receipt",
        "same_response",
    )
    counters = ("new_debits", "new_receipts", "redispatches")
    fields(replay, *required, *counters)
    if any(replay[key] is not True for key in required) or any(
        type(replay[key]) is not int or replay[key] != 0 for key in counters
    ):
        raise Blocked("idempotent replay unconfirmed")
    isolation = report["isolation"]
    fields(isolation, "isolated", "production_traffic", "external_dispatches")
    if (
        isolation["isolated"] is not True
        or isolation["production_traffic"] is not False
        or isolation["external_dispatches"] is not False
    ):
        raise Blocked("drill isolation unconfirmed")
    return {
        "check": "operator-evidence-only",
        "method": args.method,
        "recovery_point_offset_seconds": (point - cutoff).total_seconds(),
        "restore_seconds": (end - start).total_seconds(),
        "cutoff_to_verification_seconds": (verified - cutoff).total_seconds(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in SCOPE:
        parser.add_argument(
            "--" + name.replace("_", "-"), required=True, help="Source Railway ID"
        )
    parser.add_argument("--method", choices=("snapshot", "pitr"), required=True)
    parser.add_argument(
        "--cutoff", required=True, help="Expected drill cutoff with time zone"
    )
    parser.add_argument(
        "--revision", required=True, help="Expected Alembic revision at cutoff"
    )
    parser.add_argument(
        "--evidence", type=Path, required=True, help="Private drill report JSON"
    )
    args = parser.parse_args(argv)
    try:
        result = check(read_report(args.evidence), args, datetime.now(timezone.utc))
    except Blocked as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        print("BLOCKED: unreadable or malformed evidence", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
