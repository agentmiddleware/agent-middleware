"""Lifecycle checks use SDK doubles only. No sandbox or key required."""

import io
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __package__:
    from . import jobs
else:
    import jobs


class Exit(Exception):
    exit_code = 7
    stdout = ""
    stderr = "expected failure"


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.create = Mock()
        self.box = self.create.return_value
        self.box.sandbox_id = "test"
        self.box.get_info.return_value.allow_internet_access = False
        self.box.kill.return_value = True
        self.out = io.StringIO()
        self.key = "local-placeholder"
        self.success = SimpleNamespace(exit_code=0, stdout="done", stderr="")
        sdk = SimpleNamespace(
            Sandbox=SimpleNamespace(create=self.create), CommandExitException=Exit
        )
        self.enterContext(patch.dict(sys.modules, e2b=sdk))
        self.enterContext(redirect_stdout(self.out))
        self.enterContext(redirect_stderr(self.out))

    def run_job(self, name="gateway"):
        return jobs.run_box(name, self.key, "revision", b"source", "install", "task")

    def test_agent_stays_offline_and_sends_only_source(self):
        self.box.commands.run.side_effect = Exit()
        self.assertEqual(self.run_job("python"), 7)
        opts = self.create.call_args.kwargs
        self.assertFalse(opts["allow_internet_access"])
        self.assertFalse(opts["network"]["allow_public_traffic"])
        self.assertNotIn("envs", opts)
        self.box.files.write.assert_called_once_with("/home/user/task", b"source")
        self.box.update_network.assert_not_called()
        self.box.kill.assert_called_once()
        self.assertNotIn(self.key, self.out.getvalue())

    def test_preparation_then_offline_test_and_cleanup(self):
        self.box.commands.run.side_effect = [self.success, self.success]
        self.assertEqual(self.run_job(), 0)
        self.assertEqual(
            [c[0] for c in self.box.method_calls],
            [
                "files.write",
                "commands.run",
                "update_network",
                "get_info",
                "commands.run",
                "kill",
            ],
        )
        self.box.update_network.assert_called_once_with(
            {"allow_internet_access": False}
        )

    def test_setup_fails_before_running_tests(self):
        self.box.commands.run.side_effect = Exit()
        self.assertEqual(self.run_job(), 7)
        self.box.commands.run.assert_called_once()
        self.box.kill.assert_called_once()

    def test_missing_exit_code_fails_and_host_key_is_redacted(self):
        self.box.commands.run.return_value = SimpleNamespace(stdout=self.key)
        self.assertNotEqual(self.run_job("node"), 0)
        self.assertNotIn(self.key, self.out.getvalue())

    def test_offline_policy_unverified(self):
        self.box.get_info.return_value.allow_internet_access = None
        with self.assertRaises(RuntimeError):
            self.run_job("sh")
        self.box.commands.run.assert_not_called()
        self.box.kill.assert_called_once()

    def test_interrupt_during_upload_still_stops_sandbox(self):
        self.box.files.write.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_job()
        self.box.kill.assert_called_once()

    def test_no_success_if_cleanup_unconfirmed(self):
        self.box.commands.run.return_value = self.success
        self.box.kill.return_value = False
        with self.assertRaises(RuntimeError):
            self.run_job("python")

    def test_input_including_the_host_key_is_rejected_before_creation(self):
        with self.assertRaises(jobs.InputError):
            jobs.run_box(
                "sh", self.key, "none", b"echo " + self.key.encode(), "", "unused"
            )
        self.create.assert_not_called()

    def test_uncertain_create_is_not_repeated(self):
        self.create.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.run_job()
        self.create.assert_called_once()
        self.box.commands.run.assert_not_called()
