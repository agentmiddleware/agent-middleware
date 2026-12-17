"""Offline checks. No Docker daemon, remote database or deployment required."""

import hashlib
import os
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import Mock, patch
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts.ops.drill import postgres
from scripts.ops.drill.archive import MAX_DUMP, Drill
from scripts.ops.staging_watchdog import Coverage, Sample, Target, plan

HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)
TICK = timedelta(microseconds=1)


class LocalBackupTests(unittest.TestCase):
    def setUp(self):
        ids = tuple((uuid4(), uuid4()) for _ in range(4))
        self.target = Target(uuid4(), uuid4(), ids, ids[0][0])
        self.now = datetime.now(UTC)
        self.dump = CompletedProcess([], 0, b"PGDMP" + os.urandom(64))
        self.addCleanup(self.assert_gone)
        self.archive = self.enterContext(Drill(self.target))
        self.folder = Path(self.archive._store.name)

    def assert_gone(self):
        self.assertFalse(self.folder.exists())
        self.assertIsNone(self.archive._cipher)

    def capture(self, delta=timedelta(0)):
        return self.archive.capture(self.target, self.now + delta, self.dump)

    def test_capture_persists_only_authenticated_ciphertext(self):
        receipt = self.capture()
        (artifact,) = self.folder.iterdir()
        sealed = artifact.read_bytes()
        self.assertEqual(artifact.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.dump.stdout, sealed)
        self.assertEqual(hashlib.sha256(sealed).hexdigest(), receipt.sha256)
        restore = Mock(return_value=True)
        evidence = self.archive.restore(receipt, self.now, restore)
        restore.assert_called_once_with(self.dump.stdout)
        self.assertIs(evidence.ciphertext_verified, True)
        self.assertEqual(evidence.expires_at, self.now + WEEK)
        self.assertNotEqual(receipt.sha256, self.capture().sha256)

    def test_bad_input_never_publishes_an_artifact(self):
        for code, body in (
            (1, self.dump.stdout),
            (0, b""),
            (0, b"PGDMP"),
            (0, b"diagnostics"),
            (0, b"PGDMP" + bytes(MAX_DUMP)),
        ):
            with self.assertRaisesRegex(ValueError, "failed local dump"):
                self.archive.capture(
                    self.target, self.now, CompletedProcess([], code, body)
                )
        with self.assertRaisesRegex(ValueError, "target"):
            self.archive.capture(
                replace(self.target, project=uuid4()), self.now, self.dump
            )
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_fail_before_restore_on_corruption_bad_key_or_scope(self):
        receipt = self.capture()
        restore = Mock(return_value=True)
        artifact = self.archive._files[receipt]
        for bad in (
            replace(receipt, target=replace(self.target, environment=uuid4())),
            replace(receipt, captured_at=self.now - HOUR),
        ):
            with self.assertRaises(ValueError):
                self.archive.restore(bad, self.now, restore)
        with (
            patch.object(self.archive, "_cipher", AESGCM(os.urandom(32))),
            self.assertRaises(InvalidTag),
        ):
            self.archive.restore(receipt, self.now, restore)
        artifact.write_bytes(artifact.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.archive.restore(receipt, self.now, restore)
        restore.assert_not_called()

    def test_altered_catalog_cannot_extend_the_retention_window(self):
        receipt = self.capture()
        changed = replace(receipt, captured_at=self.now + HOUR)
        self.archive._files[changed] = self.archive._files.pop(receipt)
        restore = Mock(return_value=True)
        with self.assertRaises(InvalidTag):
            self.archive.restore(changed, self.now + WEEK, restore)
        restore.assert_not_called()

    def test_missing_artifact_blocks_restore_and_expiry_confirmation(self):
        receipt = self.capture()
        self.archive._files[receipt].unlink()
        restore = Mock(return_value=True)
        with self.assertRaisesRegex(ValueError, "invalid drill artifact"):
            self.archive.restore(receipt, self.now, restore)
        restore.assert_not_called()
        with self.assertRaises(FileNotFoundError):
            self.archive.expire(self.now + WEEK)

    def test_failed_restore_or_integrity_check_gives_no_evidence(self):
        receipt = self.capture()
        for code, output in ((1, b"t"), (0, b"f"), (0, b"")):
            with (
                patch.object(
                    postgres, "_run", return_value=CompletedProcess([], code, output)
                ),
                self.assertRaisesRegex(ValueError, "integrity check"),
            ):
                self.archive.restore(receipt, self.now, postgres._restore)

    def test_expiry_is_per_capture_and_ignores_file_mtime(self):
        first = self.capture()
        second = self.capture(HOUR)
        later = self.archive._files[second]
        os.utime(later, (0, 0))
        self.assertEqual(self.archive.expire(self.now + WEEK - TICK), 0)
        restore = Mock(return_value=True)
        for now in (self.now - TICK, self.now + WEEK):
            with self.assertRaisesRegex(ValueError, "expired"):
                self.archive.restore(first, now, restore)
        restore.assert_not_called()
        self.assertEqual(self.archive.expire(self.now + WEEK), 1)
        self.assertEqual(list(self.folder.iterdir()), [later])
        self.assertEqual(self.archive.expire(self.now + WEEK), 0)
        self.assertEqual(self.archive.expire(self.now + WEEK + HOUR), 1)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_watchdog_requires_fresh_verified_backup_each_hour(self):
        coverage = Coverage(
            self.target, self.now, self.now + WEEK, self.now + WEEK, 10, HOUR, "CTEST"
        )
        states = tuple((d, "RUNNING") for _, d in self.target.deployments)
        at = self.now + HOUR

        def faults(item, when):
            backup = self.archive.restore(
                item, when, lambda body: body == self.dump.stdout
            )
            sample = Sample(self.target, when, states, 0, backup)
            return plan(coverage, sample, when).faults

        first = self.capture()
        self.assertFalse(faults(first, at - TICK))
        self.assertEqual(faults(first, at), ("backup_missing_or_unverified",))
        self.assertFalse(faults(self.capture(HOUR), at))

    @patch("subprocess.run")
    def test_restore_uses_only_an_isolated_local_docker_instance(self, run):
        postgres._run(postgres._RESTORE, self.dump.stdout)
        (args,) = run.call_args.args
        options = run.call_args.kwargs
        self.assertEqual(args[1], "--host=unix:///var/run/docker.sock")
        self.assertIn("--network=none", args)
        self.assertIn("--pull=never", args)
        self.assertIn("--read-only", args)
        self.assertEqual(set(options["env"]), {"HOME", "PATH"})
        self.assertTrue(options["check"])
        self.assertEqual(options["input"], self.dump.stdout)
        self.assertTrue(all(isinstance(arg, str) for arg in args))


if __name__ == "__main__":
    unittest.main()
