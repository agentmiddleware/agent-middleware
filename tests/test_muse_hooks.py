"""Regression tests for Muse Code hook review findings (SEL-887 / PR #585)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOKS = REPO_ROOT / "scripts" / "muse-hooks"


def _run_hook(
    script: str,
    *,
    stdin: str = "",
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    base = os.environ.copy()
    if env:
        base.update(env)
    return subprocess.run(
        ["bash", str(HOOKS / script)],
        input=stdin,
        text=True,
        capture_output=True,
        cwd=str(cwd or REPO_ROOT),
        env=base,
        check=False,
    )


class PreToolGuardTests(unittest.TestCase):
    def test_user_prompt_submit_referencing_memory_is_allowed(self) -> None:
        payload = json.dumps(
            {
                "hook_event_name": "UserPromptSubmit",
                "prompt": "Load routing from .agents/memory/MEMORY.md before work.",
            }
        )
        result = _run_hook("pre-tool-guard.sh", stdin=payload)
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stderr={result.stderr!r} stdout={result.stdout!r}",
        )

    def test_readonly_pretooluse_referencing_memory_is_allowed(self) -> None:
        payload = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Read",
                "tool_input": {"file_path": ".agents/memory/MEMORY.md"},
            }
        )
        result = _run_hook("pre-tool-guard.sh", stdin=payload)
        self.assertEqual(
            result.returncode,
            0,
            msg=f"stderr={result.stderr!r} stdout={result.stdout!r}",
        )

    def test_write_targeting_agents_md_is_blocked(self) -> None:
        payload = json.dumps(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "AGENTS.md", "content": "noop"},
            }
        )
        result = _run_hook("pre-tool-guard.sh", stdin=payload)
        self.assertEqual(
            result.returncode,
            2,
            msg=f"stderr={result.stderr!r} stdout={result.stdout!r}",
        )


class LifecycleJournalJsonTests(unittest.TestCase):
    def test_special_characters_in_env_emit_valid_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            (cwd / "scripts" / "muse-hooks").mkdir(parents=True)
            # Run against the real script from the repo via absolute path; cwd
            # only affects where .muse-state is written.
            result = subprocess.run(
                ["bash", str(HOOKS / "lifecycle-journal.sh")],
                input="",
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env={
                    **os.environ,
                    "MUSE_HOOK_EVENT": 'evt"x',
                    "MUSE_SESSION_ID": 'a"b\\c',
                    "MUSE_THREAD_ID": "t\n1",
                },
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            friction = cwd / ".muse-state" / "friction"
            files = list(friction.glob("*.jsonl"))
            self.assertTrue(files, msg="expected a friction JSONL file")
            line = files[0].read_text(encoding="utf-8").strip().splitlines()[-1]
            parsed = json.loads(line)
            self.assertEqual(parsed["session_id"], 'a"b\\c')
            self.assertEqual(parsed["event"], 'evt"x')
            self.assertEqual(parsed["thread_id"], "t\n1")


class NotifyAndFailTests(unittest.TestCase):
    def test_special_characters_in_env_emit_valid_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            result = subprocess.run(
                ["bash", str(HOOKS / "notify-and-fail.sh")],
                input='detail with "quotes" and \\ backslash',
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env={
                    **os.environ,
                    "MUSE_HOOK_EVENT": 'fail"ure',
                },
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            friction = cwd / ".muse-state" / "friction"
            files = list(friction.glob("*.jsonl"))
            self.assertTrue(files)
            line = files[0].read_text(encoding="utf-8").strip().splitlines()[-1]
            parsed = json.loads(line)
            self.assertEqual(parsed["event"], 'fail"ure')
            self.assertIn("quotes", parsed["detail"])

    def test_secret_shapes_are_redacted_in_friction_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            stdin = (
                "boom sk-testsecret123456 leaked and also "
                "ghp_testsecret123456 in the payload"
            )
            result = subprocess.run(
                ["bash", str(HOOKS / "notify-and-fail.sh")],
                input=stdin,
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env={**os.environ, "MUSE_HOOK_EVENT": "StopFailure"},
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            friction = cwd / ".muse-state" / "friction"
            files = list(friction.glob("*.jsonl"))
            self.assertTrue(files)
            raw = files[0].read_text(encoding="utf-8")
            self.assertNotIn("sk-testsecret123456", raw)
            self.assertNotIn("ghp_testsecret123456", raw)
            parsed = json.loads(raw.strip().splitlines()[-1])
            self.assertIn("[REDACTED]", parsed["detail"])


if __name__ == "__main__":
    unittest.main()
