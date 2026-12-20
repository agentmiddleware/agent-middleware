"""Offline checks for E2B job inputs. No SDK, account or sandbox required."""

import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import jobs
else:
    import jobs


class JobInputs(unittest.TestCase):
    def test_site_packages_public_verifier_inputs_at_the_selected_revision(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            root = Path(tmp)
            jobs.git(root, "init", "-q")
            jobs.git(root, "config", "--local", "user.name", "Test")
            jobs.git(root, "config", "--local", "user.email", "test@example.invalid")

            def commit(*paths):
                for path in paths:
                    (root / path).parent.mkdir(parents=True, exist_ok=True)
                    (root / path).write_text("{}")
                jobs.git(root, "add", ".")
                jobs.git(root, "commit", "-qm", "fixture")
                return jobs.git(root, "rev-parse", "HEAD").decode().strip()

            def contents(sha):
                payload = jobs.pack(root, sha, jobs.PATHS["site"])
                with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
                    return set(archive.getnames())

            site = "site/test_verify_receipt.py"
            vectors = {"spec/test-vectors/keys.json", "spec/test-vectors/receipts.json"}
            archive = {
                "verifier/fixtures/archive/keys.json",
                "verifier/fixtures/archive/receipts.json",
            }
            legacy = commit(site, *vectors, "spec/test-vectors/unrelated.json")
            current = commit(*archive, "verifier/fixtures/archive/unrelated.json")
            self.assertEqual(contents(legacy), {site, *vectors})
            self.assertEqual(contents(current), {site, *vectors, *archive})

    def test_only_selected_files_from_the_requested_commit_leave_the_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(root), *args],
                    env={"PATH": os.environ["PATH"], "HOME": tmp},
                    text=True,
                ).strip()

            git("init", "-q")
            git("config", "--local", "user.name", "Test")
            git("config", "--local", "user.email", "test@example.invalid")
            sdk = root / "sdk/python"
            sdk.mkdir(parents=True)
            script = sdk / "main.py"
            script.write_bytes(b"original")
            (sdk / "alias.py").symlink_to("main.py")
            for name in (".env", ".env.local", "a.key", "x.db", "secrets/a.py"):
                path = sdk / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(b"excluded")
            (root / "outside.txt").write_bytes(b"outside")
            git("add", "-f", ".")
            git("commit", "-qm", "selected")
            sha = git("rev-parse", "HEAD")
            script.write_bytes(b"new head")
            git("commit", "-qam", "later")
            script.write_bytes(b"staged")
            git("add", "sdk/python/main.py")
            script.write_bytes(b"unstaged")
            (sdk / "scratch.py").write_bytes(b"untracked")

            payload = jobs.pack(root, sha, ("sdk/python",))
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
                self.assertEqual(archive.getnames(), ["sdk/python/main.py"])
                member = archive.getmembers()[0]
                self.assertTrue(member.isfile())
                self.assertEqual(archive.extractfile(member).read(), b"original")

    def test_env_file_must_be_private_ignored_regular_and_untracked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "-C", tmp, "init", "-q"], check=True)
            path = root / ".env"
            path.touch(mode=0o600)
            (root / ".gitignore").write_text(".env\n.env.link\n")
            jobs.verify_env_file(path)
            link = root / ".env.link"
            link.symlink_to(path)
            with self.assertRaises(jobs.InputError):
                jobs.verify_env_file(link)
            path.chmod(0o644)
            with self.assertRaises(jobs.InputError):
                jobs.verify_env_file(path)
            path.chmod(0o600)
            subprocess.run(["git", "-C", tmp, "add", "-f", ".env"], check=True)
            with self.assertRaises(jobs.InputError):
                jobs.verify_env_file(path)

    def test_preserves_utf8_and_accepts_exact_byte_limit(self):
        for source in ("print('café')\n".encode(), ("é" * 32768).encode()):
            self.assertEqual(jobs.read_code(io.BytesIO(source)), source)

    def test_rejects_empty_oversized_or_credential_input(self):
        for source in (
            b"",
            b" \n\t",
            b"x" * 65537,
            ("é" * 32769).encode(),
            b"# settings\nE2B_API_KEY=placeholder\n",
        ):
            with self.subTest(size=len(source)), self.assertRaises(ValueError):
                jobs.read_code(io.BytesIO(source))

    def test_gateway_selection(self):
        self.assertIn("tests/", jobs.gateway_tests([]))
        targets = ["tests/test_one.py", "tests/test_two.py::test_case"]
        command = jobs.gateway_tests(targets)
        for target in targets:
            self.assertIn(target, command)

    def test_invalid_target_rejects_the_entire_selection(self):
        for target in (
            "-q",
            "--rootdir=/tmp",
            "/tests/test_x.py",
            "tests/../app/x.py",
            "tests/test_x.py -q",
            "tests/test_x.py::name;id",
            "tests/$(id).py",
            "tests/test_x.txt",
            "tests/test_x.py\n",
        ):
            with self.subTest(target=target), self.assertRaises(ValueError):
                jobs.gateway_tests(["tests/test_one.py", target])


if __name__ == "__main__":
    unittest.main()
