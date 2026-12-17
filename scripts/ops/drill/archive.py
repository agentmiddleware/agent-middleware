"""Ephemeral, bounded backup rehearsal. Never open an existing database or store."""

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import NamedTemporaryFile, TemporaryDirectory

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts.ops.staging_watchdog import Backup, Target, _check_target, _utc

WEEK = timedelta(days=7)
MAX_DUMP = 8 * 1024 * 1024


@dataclass(frozen=True)
class Receipt:
    target: Target
    captured_at: datetime
    sha256: str

    @property
    def expires_at(self):
        return self.captured_at + WEEK


def _metadata(target: Target, captured_at: datetime) -> bytes:
    # Bind every pinned ID and the retention window to the authenticated dump.
    return json.dumps(
        [asdict(target), captured_at.isoformat(), (captured_at + WEEK).isoformat()],
        sort_keys=True,
        default=str,
    ).encode()


class Drill:
    """One temporary directory and one in-memory key for the lifetime of a test."""

    def __init__(self, target: Target):
        _check_target(target, target)
        self.target = target
        self._cipher = AESGCM(AESGCM.generate_key(bit_length=256))
        self._store = TemporaryDirectory(prefix="amw-drill-")
        self._files: dict[Receipt, Path] = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self._files.clear()
        self._cipher = None
        self._store.cleanup()

    def capture(
        self, source: Target, at: datetime, dump: CompletedProcess[bytes]
    ) -> Receipt:
        _check_target(self.target, source)
        payload = dump.stdout
        if not (
            _utc(at)
            and type(dump.returncode) is int
            and dump.returncode == 0
            and isinstance(payload, bytes)
            and 5 < len(payload) <= MAX_DUMP
            and payload.startswith(b"PGDMP")
        ):
            raise ValueError("invalid or failed local dump")

        nonce = os.urandom(12)
        sealed = nonce + self._cipher.encrypt(nonce, payload, _metadata(source, at))
        receipt = Receipt(source, at, hashlib.sha256(sealed).hexdigest())
        # No caller-supplied paths. Only completed ciphertext enters the catalog.
        with NamedTemporaryFile(dir=self._store.name, delete=False) as stream:
            path = Path(stream.name)
            stream.write(sealed)
        self._files[receipt] = path
        return receipt

    def restore(
        self,
        receipt: Receipt,
        now: datetime,
        restore_and_check: Callable[[bytes], bool],
    ) -> Backup:
        _check_target(self.target, receipt.target)
        if receipt not in self._files or not (
            _utc(now) and receipt.captured_at <= now < receipt.expires_at
        ):
            raise ValueError("unknown, future or expired capture")
        path = self._files[receipt]
        if path.is_symlink() or not path.is_file():
            raise ValueError("invalid drill artifact")
        with path.open("rb") as stream:
            sealed = stream.read(MAX_DUMP + 12 + 16 + 1)
        if hashlib.sha256(sealed).hexdigest() != receipt.sha256:
            raise ValueError("ciphertext digest mismatch")
        # Verify the entire authentication tag before giving pg_restore any bytes.
        payload = self._cipher.decrypt(
            sealed[:12], sealed[12:], _metadata(self.target, receipt.captured_at)
        )
        if restore_and_check(payload) is not True:
            raise ValueError("local restore or integrity check failed")
        return Backup(self.target, receipt.captured_at, receipt.expires_at, True)

    def expire(self, now: datetime) -> int:
        """Simulate storage lifecycle expiry, independent of filesystem mtime."""
        if not _utc(now):
            raise ValueError("expiry needs UTC")
        expired = [item for item in self._files if item.expires_at <= now]
        for item in expired:
            self._files[item].unlink()
            del self._files[item]
        return len(expired)
