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
HOOKS_JSON = REPO_ROOT / ".muse" / "hooks.json"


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


def _guard(payload: dict) -> subprocess.CompletedProcess[str]:
    return _run_hook("pre-tool-guard.sh", stdin=json.dumps(payload))


class HooksJsonSchemaTests(unittest.TestCase):
    def test_hooks_json_matches_muse_schema(self) -> None:
        data = json.loads(HOOKS_JSON.read_text(encoding="utf-8"))
        self.assertIn("hooks", data)
        hooks = data["hooks"]
        self.assertIsInstance(hooks, dict)
        self.assertTrue(hooks, msg="expected at least one event")
        for event, groups in hooks.items():
            self.assertIsInstance(groups, list, msg=event)
            self.assertTrue(groups, msg=f"{event} must have matcher groups")
            for group in groups:
                self.assertIsInstance(group, dict, msg=event)
                self.assertIn("hooks", group, msg=f"{event} group missing nested hooks")
                self.assertNotIn(
                    "command",
                    group,
                    msg=f"{event} group must nest handlers under hooks, not top-level command",
                )
                self.assertNotIn("timeout_seconds", group, msg=event)
                nested = group["hooks"]
                self.assertIsInstance(nested, list, msg=event)
                self.assertTrue(nested, msg=f"{event} hooks array empty")
                for handler in nested:
                    self.assertEqual(handler.get("type"), "command", msg=event)
                    self.assertIsInstance(handler.get("command"), str, msg=event)
                    self.assertTrue(handler["command"], msg=event)
                    self.assertIn("timeout", handler, msg=event)
                    self.assertIsInstance(handler["timeout"], int, msg=event)
                    self.assertNotIn("timeout_seconds", handler, msg=event)


class PreToolGuardTests(unittest.TestCase):
    def test_user_prompt_submit_referencing_memory_is_allowed(self) -> None:
        result = _guard(
            {
                "hook_event_name": "UserPromptSubmit",
                "prompt": "Load routing from .agents/memory/MEMORY.md before work.",
            }
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_readonly_pretooluse_referencing_memory_is_allowed(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Read",
                "tool_input": {"file_path": ".agents/memory/MEMORY.md"},
            }
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_read_file_memory_is_allowed(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "read_file",
                "tool_input": {"file_path": ".agents/memory/MEMORY.md"},
            }
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_write_targeting_agents_md_is_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "AGENTS.md", "content": "noop"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_muse_write_file_agents_md_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "write_file",
                "tool_input": {"file_path": "AGENTS.md"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_muse_edit_file_hooks_json_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "edit_file",
                "tool_input": {"file_path": ".muse/hooks.json"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_muse_apply_patch_memory_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "apply_patch",
                "tool_input": {
                    "patch": "*** Update File: .agents/memory/MEMORY.md\n@@\n-old\n+new\n"
                },
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_muse_exec_command_rm_agents_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "exec_command",
                "tool_input": {"command": "rm -rf .agents"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_lowercase_bash_rm_agents_md_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "bash",
                "tool_input": {"command": "rm AGENTS.md"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_find_delete_agents_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "find .agents -delete"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_find_exec_rm_agents_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "find .agents -type f -exec rm {} +"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_delimiter_semicolon_after_agents_md_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "rm AGENTS.md;echo done"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_delimiter_and_after_agents_md_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "rm AGENTS.md&&ls"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_redirect_to_agents_md_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "echo x>AGENTS.md"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_append_settings_json_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "cat x>>settings.json"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_case_variant_git_config_write_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": ".GIT/config", "content": "x"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_case_variant_settings_json_write_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "Settings.json", "content": "x"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_case_variant_agents_md_and_muse_blocked(self) -> None:
        for path in ("agents.md", ".MUSE/hooks.json", ".Agents/x"):
            with self.subTest(path=path):
                result = _guard(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": "Write",
                        "tool_input": {"file_path": path, "content": "x"},
                    }
                )
                self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_cat_agents_md_is_allowed(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "cat AGENTS.md"},
            }
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_shell_command_substitution_mutation_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "echo $(rm AGENTS.md)"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_xargs_mutation_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "ls .agents | xargs rm"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_read_prefix_then_git_checkout_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Bash",
                "tool_input": {"command": "cat AGENTS.md && git checkout -- AGENTS.md"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_hyphenated_sk_secret_in_prompt_blocked(self) -> None:
        secret = "sk-" + "proj-" + ("a" * 20)
        result = _guard(
            {
                "hook_event_name": "UserPromptSubmit",
                "prompt": f"use {secret}",
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_backtick_mutation_blocked(self) -> None:
        commands = (
            "echo `rm AGENTS.md`",
            "echo `rm -rf .agents`",
        )
        for command in commands:
            with self.subTest(command=command):
                result = _guard(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": "Bash",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_glob_and_brace_mutations_blocked(self) -> None:
        commands = (
            "rm AGENTS.m?",
            "rm AGENTS.*",
            "rm AGENTS.m[d]",
            "rm {AGENTS.md,x}",
            "rm -rf .agent?",
            "rm .mus?",
            "rm -rf .gi?",
            "echo x > AGENTS.m?",
            "rm .muse/*",
        )
        for command in commands:
            with self.subTest(command=command):
                result = _guard(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": "Bash",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_shell_safe_globs_allowed(self) -> None:
        commands = (
            "rm foo.txt",
            "rm build/*.tmp",
            "rm notes?.bak",
        )
        for command in commands:
            with self.subTest(command=command):
                result = _guard(
                    {
                        "hook_event_name": "PreToolUse",
                        "tool_name": "Bash",
                        "tool_input": {"command": command},
                    }
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)

    def test_large_write_payload_still_blocks(self) -> None:
        # Larger than typical ARG_MAX / MAX_ARG_STRLEN (~128KiB) so an
        # environment-based transfer would fail open with exit 126.
        content = "x" * (150 * 1024)
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "Write",
                "tool_input": {"file_path": "AGENTS.md", "content": content},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)
        self.assertNotEqual(result.returncode, 126)

    def test_unknown_tool_with_protected_path_blocked(self) -> None:
        result = _guard(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "CustomWriteTool",
                "tool_input": {"file_path": "AGENTS.md", "content": "x"},
            }
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)

    def test_invalid_json_payload_exits_2(self) -> None:
        result = subprocess.run(
            ["bash", str(HOOKS / "pre-tool-guard.sh")],
            input="{not-json",
            text=True,
            capture_output=True,
            cwd=str(REPO_ROOT),
            check=False,
        )
        self.assertEqual(result.returncode, 2, msg=result.stderr)


class LifecycleJournalJsonTests(unittest.TestCase):
    def test_special_characters_in_env_emit_valid_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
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

    def test_hook_event_name_from_stdin_when_env_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            env = {**os.environ}
            env.pop("MUSE_HOOK_EVENT", None)
            result = subprocess.run(
                ["bash", str(HOOKS / "lifecycle-journal.sh")],
                input=json.dumps(
                    {"hook_event_name": "SessionStart", "source": "startup"}
                ),
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env=env,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            files = list((cwd / ".muse-state" / "friction").glob("*.jsonl"))
            self.assertTrue(files)
            parsed = json.loads(
                files[0].read_text(encoding="utf-8").strip().splitlines()[-1]
            )
            self.assertEqual(parsed["event"], "SessionStart")

    def test_session_and_thread_id_from_stdin_when_env_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            env = {**os.environ}
            env.pop("MUSE_HOOK_EVENT", None)
            env.pop("MUSE_SESSION_ID", None)
            env.pop("MUSE_THREAD_ID", None)
            result = subprocess.run(
                ["bash", str(HOOKS / "lifecycle-journal.sh")],
                input=json.dumps(
                    {
                        "hook_event_name": "SessionStart",
                        "session_id": "sess-from-stdin",
                        "thread_id": "thread-from-stdin",
                    }
                ),
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env=env,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            files = list((cwd / ".muse-state" / "friction").glob("*.jsonl"))
            self.assertTrue(files)
            parsed = json.loads(
                files[0].read_text(encoding="utf-8").strip().splitlines()[-1]
            )
            self.assertEqual(parsed["session_id"], "sess-from-stdin")
            self.assertEqual(parsed["thread_id"], "thread-from-stdin")

    def test_large_payload_does_not_fail_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            # ~150 KiB exceeds MAX_ARG_STRLEN; env-var transfer would exit 126.
            huge = "y" * (150 * 1024)
            payload = json.dumps(
                {
                    "hook_event_name": "SessionStart",
                    "session_id": "large-sess",
                    "detail": huge,
                }
            )
            result = subprocess.run(
                ["bash", str(HOOKS / "lifecycle-journal.sh")],
                input=payload,
                text=True,
                capture_output=True,
                cwd=str(cwd),
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotEqual(result.returncode, 126)
            files = list((cwd / ".muse-state" / "friction").glob("*.jsonl"))
            self.assertTrue(files)
            parsed = json.loads(
                files[0].read_text(encoding="utf-8").strip().splitlines()[-1]
            )
            self.assertEqual(parsed["event"], "SessionStart")
            self.assertEqual(parsed["session_id"], "large-sess")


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

    def test_large_payload_does_not_fail_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            huge = "z" * (150 * 1024)
            result = subprocess.run(
                ["bash", str(HOOKS / "notify-and-fail.sh")],
                input=json.dumps({"hook_event_name": "StopFailure", "detail": huge}),
                text=True,
                capture_output=True,
                cwd=str(cwd),
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertNotEqual(result.returncode, 126)
            files = list((cwd / ".muse-state" / "friction").glob("*.jsonl"))
            self.assertTrue(files)
            parsed = json.loads(
                files[0].read_text(encoding="utf-8").strip().splitlines()[-1]
            )
            self.assertEqual(parsed["event"], "StopFailure")
            self.assertTrue(parsed["detail"])

    def test_secret_shapes_are_redacted_in_friction_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            # Assemble at runtime so the source file never holds a contiguous
            # secret-shaped token for gitleaks (same pattern as gateway tests).
            sk = "sk-" + "testsecret123456"
            ghp = "ghp_" + "testsecret123456"
            stdin = f"boom {sk} leaked and also {ghp} in the payload"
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
            self.assertNotIn(sk, raw)
            self.assertNotIn(ghp, raw)
            parsed = json.loads(raw.strip().splitlines()[-1])
            self.assertIn("[REDACTED]", parsed["detail"])

    def test_expanded_secret_shapes_are_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            pem_label = "RSA " + "PRIVATE KEY"
            pem_body = "MIIEowIBAAKCAQEA" + "0Z3VS5JJcds3xfn/ygWyF6PZGBw="
            pem = f"-----BEGIN {pem_label}-----\n{pem_body}\n-----END {pem_label}-----"
            ec_label = "EC " + "PRIVATE KEY"
            gho = "gho_" + "testoauthsecret123456"
            api_val = "supersecret" + "apikeyvalue"
            tok_val = "tok_" + "abc123xyz"
            cs_val = "cs_live_" + "secretvalue"
            aws_val = "wJalrXUtnFEMI" + "/K7MDENG"
            aws_name = "AWS_SECRET_" + "ACCESS_KEY"
            quoted_api = "quoted" + "secretapivalue"
            quoted_pw = "quoted" + "passwordvalue"
            stdin = "\n".join(
                [
                    pem,
                    f"truncated -----BEGIN {ec_label}-----",
                    gho,
                    f"api_key={api_val}",
                    f"access_token: {tok_val}",
                    f"client_secret={cs_val}",
                    f"{aws_name}={aws_val}",
                    json.dumps({"api_key": quoted_api}),
                    f"password='{quoted_pw}'",
                ]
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
            raw = next(
                iter((cwd / ".muse-state" / "friction").glob("*.jsonl"))
            ).read_text(encoding="utf-8")
            for leak in (
                pem_body,
                gho,
                api_val,
                tok_val,
                cs_val,
                aws_val,
                quoted_api,
                quoted_pw,
            ):
                self.assertNotIn(leak, raw)
            self.assertIn("[REDACTED]", raw)

    def test_hook_event_name_from_stdin_when_env_unset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            env = {**os.environ}
            env.pop("MUSE_HOOK_EVENT", None)
            result = subprocess.run(
                ["bash", str(HOOKS / "notify-and-fail.sh")],
                input=json.dumps({"hook_event_name": "StopFailure", "detail": "x"}),
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env=env,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            parsed = json.loads(
                next(iter((cwd / ".muse-state" / "friction").glob("*.jsonl")))
                .read_text(encoding="utf-8")
                .strip()
                .splitlines()[-1]
            )
            self.assertEqual(parsed["event"], "StopFailure")


class PostEditGateTests(unittest.TestCase):
    def test_gate_failure_exits_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            # No engine-review-pass test present: simulate failure by wrapping.
            # Call the real script from a fake repo root that has a failing node test.
            scripts = cwd / "scripts" / "ci"
            scripts.mkdir(parents=True)
            (scripts / "engine-review-pass.test.mjs").write_text(
                "import test from 'node:test';\n"
                "test('force fail', () => { throw new Error('fail'); });\n",
                encoding="utf-8",
            )
            # Make cwd look like a git root for the gate script.
            subprocess.run(
                ["git", "init"], cwd=str(cwd), check=True, capture_output=True
            )
            result = subprocess.run(
                ["bash", str(HOOKS / "post-edit-gate.sh")],
                text=True,
                capture_output=True,
                cwd=str(cwd),
                env=os.environ.copy(),
                check=False,
            )
            self.assertEqual(result.returncode, 2, msg=result.stderr)
            self.assertIn("engine-review-pass", result.stderr)


if __name__ == "__main__":
    unittest.main()
