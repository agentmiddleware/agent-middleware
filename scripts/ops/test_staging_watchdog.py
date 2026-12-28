"""Offline policy tests. No deployment, backup or notification clients."""

import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from staging_watchdog import (
    Backup,
    Coverage,
    Sample,
    Target,
    acknowledge,
    alert_due,
    plan,
)

HOUR = timedelta(hours=1)
WEEK = timedelta(days=7)


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        now = self.now = datetime.now(UTC)
        deployments = tuple((uuid4(), uuid4()) for _ in range(4))
        target = self.target = Target(uuid4(), uuid4(), deployments, deployments[0][0])
        self.coverage = Coverage(
            target, now - HOUR, now + HOUR, now + HOUR, 10, HOUR / 10, "CTEST"
        )
        self.running = deployments[0][1]
        states = tuple(
            (d, "RUNNING" if d == self.running else "STOPPED") for _, d in deployments
        )
        self.backup = Backup(target, now, now + WEEK, True)
        self.sample = Sample(target, now, states, 0, self.backup)

    def test_no_action_inside_coverage_or_for_stopped_deployments(self):
        clean = plan(self.coverage, self.sample, self.now)
        self.assertFalse(clean.faults)
        self.assertFalse(clean.stop_candidates)
        self.assertFalse(alert_due(self.coverage, clean, None))
        stopped = tuple((d, "STOPPED") for d, _ in self.sample.states)
        idle = replace(self.sample, states=stopped, spend_cents=None)
        self.assertFalse(plan(self.coverage, idle, self.now).stop_candidates)

    def test_drift_ambiguity_and_stale_observations_block_any_plan(self):
        other = replace(self.target, project=uuid4())
        states = self.sample.states
        for changes in (
            {"target": other},
            {"target": replace(self.target, environment=uuid4())},
            {"target": replace(self.target, deployments=self.target.deployments[1:])},
            {"states": states + (states[0],)},
            {"states": ((self.running, "PENDING"), *states[1:])},
            {"states": ((uuid4(), "RUNNING"), *states[1:])},
            {"observed_at": self.now + HOUR},
            {"observed_at": self.now - HOUR},
            {"observed_at": self.now.replace(tzinfo=None)},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                plan(self.coverage, replace(self.sample, **changes), self.now)

    def test_exclusive_cutoffs_and_unknown_spend_select_only_running_targets(self):
        for changes in (
            {"deadline": self.now},
            {"staffed_until": self.now},
            {"staffed_from": self.now + HOUR},
            {"deadline": self.now.replace(tzinfo=None)},
            {"slack_channel": ""},
        ):
            with self.subTest(changes=changes):
                report = plan(replace(self.coverage, **changes), self.sample, self.now)
                self.assertEqual(report.stop_candidates, (self.running,))
        for cents in (None, 10, -1, True):
            report = plan(
                self.coverage, replace(self.sample, spend_cents=cents), self.now
            )
            self.assertEqual(report.stop_candidates, (self.running,))

    def test_backups_require_scope_encryption_freshness_and_retention(self):
        for backup in (
            None,
            replace(self.backup, target=replace(self.target, environment=uuid4())),
            replace(self.backup, ciphertext_verified=False),
            replace(self.backup, expires_at=self.now + HOUR),
            replace(
                self.backup,
                captured_at=self.now + HOUR,
                expires_at=self.now + HOUR + WEEK,
            ),
            replace(
                self.backup,
                captured_at=self.now - HOUR,
                expires_at=self.now - HOUR + WEEK,
            ),
        ):
            report = plan(self.coverage, replace(self.sample, backup=backup), self.now)
            self.assertEqual(report.stop_candidates, (self.running,))
            self.assertEqual(report.faults, ("backup_missing_or_unverified",))

    def test_only_confirmed_delivery_suppresses_an_unchanged_incident(self):
        fault = plan(self.coverage, replace(self.sample, backup=None), self.now)
        response = {
            "ok": True,
            "channel": self.coverage.slack_channel,
            "ts": f"{self.now.timestamp():.6f}",
        }
        self.assertTrue(alert_due(self.coverage, fault, None))
        for changes in ({"ok": False}, {"ok": 1}, {"ts": ""}, {"channel": "COTHER"}):
            with self.assertRaises(ValueError):
                acknowledge(self.coverage, fault, response | changes)
        ack = acknowledge(self.coverage, fault, response)
        self.assertFalse(alert_due(self.coverage, fault, ack))
        other = replace(self.coverage, slack_channel="COTHER")
        self.assertTrue(alert_due(other, fault, ack))
        spent = plan(self.coverage, replace(self.sample, spend_cents=None), self.now)
        self.assertTrue(alert_due(self.coverage, spent, ack))
