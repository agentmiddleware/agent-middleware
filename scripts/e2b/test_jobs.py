"""Offline checks for E2B job inputs. No SDK, account or sandbox required."""

import io
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            root = Path(tmp)
            jobs.git(root, "init", "-q")
            jobs.git(root, "config", "--local", "user.name", "Test")
            jobs.git(root, "config", "--local", "user.email", "test@example.invalid")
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
            jobs.git(root, "add", "-f", ".")
            jobs.git(root, "commit", "-qm", "selected")
            sha = jobs.git(root, "rev-parse", "HEAD").decode().strip()
            script.write_bytes(b"new head")
            jobs.git(root, "commit", "-qam", "later")
            script.write_bytes(b"staged")
            jobs.git(root, "add", "sdk/python/main.py")
            script.write_bytes(b"unstaged")
            (sdk / "scratch.py").write_bytes(b"untracked")

            payload = jobs.pack(root, sha, ("sdk/python",))
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
                self.assertEqual(archive.getnames(), ["sdk/python/main.py"])
                member = archive.getmembers()[0]
                self.assertTrue(member.isfile())
                self.assertEqual(archive.extractfile(member).read(), b"original")

    def test_env_file_must_be_private_ignored_regular_and_untracked(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            root = Path(tmp)
            jobs.git(root, "init", "-q")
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
            jobs.git(root, "add", "-f", ".env")
            with self.assertRaises(jobs.InputError):
                jobs.verify_env_file(path)

    def _fixture_repo(self, root: Path, marker: bytes) -> str:
        root.mkdir(parents=True, exist_ok=True)
        jobs.git(root, "init", "-q")
        jobs.git(root, "config", "--local", "user.name", "Test")
        jobs.git(root, "config", "--local", "user.email", "test@example.invalid")
        scenarios = root / "gateway/failure_lab/scenarios"
        scenarios.mkdir(parents=True)
        (scenarios / "keep.txt").write_text("scenario\n")
        sdk = root / "sdk/python"
        sdk.mkdir(parents=True)
        (sdk / "pyproject.toml").write_text("[project]\nname='fixture'\n")
        (sdk / "marker.txt").write_bytes(marker)
        jobs.git(root, "add", ".")
        jobs.git(root, "commit", "-qm", "fixture")
        return jobs.git(root, "rev-parse", "HEAD").decode().strip()

    def test_lab_payload_ignores_caller_git_dir(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            selected = Path(tmp) / "selected"
            other = Path(tmp) / "other"
            sha = self._fixture_repo(selected, b"selected-commit")
            self._fixture_repo(other, b"wrong-repo")
            snap = Path(tmp) / "snap"
            jobs.git(
                selected,
                "clone",
                "--shared",
                "--no-checkout",
                "--quiet",
                str(selected),
                str(snap),
            )
            jobs.git(snap, "update-ref", "--no-deref", "HEAD", sha)
            jobs.git(
                snap,
                "restore",
                "--source=HEAD",
                "--worktree",
                "--",
                "gateway/failure_lab/scenarios",
                "sdk/python",
            )
            leaked = {
                name: str(other / ".git")
                for name in (
                    "GIT_DIR",
                    "GIT_COMMON_DIR",
                    "GIT_OBJECT_DIRECTORY",
                )
            }
            leaked["GIT_WORK_TREE"] = str(other)
            with patch.dict(os.environ, leaked):
                seen: dict[str, str | None] = {}

                def fake_main(argv: list[str]) -> int:
                    for name in jobs.GIT_REPO_LOCATION:
                        seen[name] = os.environ.get(name)
                    layout = jobs.LAB["resolve_layout"](
                        Path(argv[argv.index("--repo-root") + 1])
                    )
                    payload = jobs.LAB["build_payload_tarball"](layout)
                    with tarfile.open(
                        fileobj=io.BytesIO(payload), mode="r:gz"
                    ) as archive:
                        member = next(
                            info
                            for info in archive.getmembers()
                            if info.name.endswith("marker.txt")
                        )
                        self.assertEqual(
                            archive.extractfile(member).read(), b"selected-commit"
                        )
                    return 0

                with patch.dict(jobs.LAB, main=fake_main):
                    self.assertEqual(jobs.lab(selected, sha, [], "e2b_testkey12"), 0)
            for name in (
                "GIT_DIR",
                "GIT_WORK_TREE",
                "GIT_COMMON_DIR",
                "GIT_OBJECT_DIRECTORY",
            ):
                self.assertIsNone(seen.get(name), name)

    def test_lab_forwards_scenario_selection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            root = Path(tmp) / "selected"
            self._fixture_repo(root, b"selected-commit")
            for number in (1, 15, 16):
                (root / f"gateway/failure_lab/scenarios/t{number:02}.py").write_text(
                    f'test_id = "T{number:02}"\ntitle = "Scenario"\n'
                )
            jobs.git(root, "add", ".")
            jobs.git(root, "commit", "-qm", "scenarios")
            layout = jobs.LAB["resolve_layout"](root)
            scenarios = jobs.LAB["discover_scenarios"](layout)
            previous = os.getcwd()
            try:
                os.chdir(root)
                for selection in (["T01"], ["T15"], ["T16"], ["T15", "T16"], []):
                    with (
                        self.subTest(selection=selection),
                        patch(
                            "sys.argv",
                            ["jobs.py", "--rev", "HEAD", "lab", *selection],
                        ),
                        patch.object(jobs, "credential", return_value="placeholder"),
                        patch.object(jobs, "lab", return_value=0) as lab,
                    ):
                        self.assertEqual(jobs.main(), 0)
                        self.assertEqual(lab.call_args.args[2], selection)
                        chosen = jobs.LAB["select_scenarios"](
                            scenarios, tests=selection or None, tier=None
                        )
                        self.assertEqual(
                            [scenario.test_id for scenario in chosen],
                            selection or ["T01", "T15", "T16"],
                        )
            finally:
                os.chdir(previous)

            with (
                self.assertRaises(SystemExit) as raised,
                patch("sys.stderr", io.StringIO()),
            ):
                jobs.LAB["select_scenarios"](scenarios, tests=["T15", "T99"], tier=None)
            self.assertEqual(raised.exception.code, 2)

        for invalid in ("T00", "--base", "T15,T16", "T15\n"):
            with (
                self.subTest(invalid=invalid),
                patch("sys.argv", ["jobs.py", "lab", "--", invalid]),
                patch.object(jobs, "lab") as lab,
                patch("sys.stderr", io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                jobs.main()
            self.assertEqual(raised.exception.code, 2)
            lab.assert_not_called()

    def test_lab_rejects_symlinks_before_host_discovery(self):
        for relative in (
            "gateway/failure_lab/scenarios/t01.py",
            "sdk/python/pyproject.toml",
        ):
            with (
                self.subTest(relative=relative),
                tempfile.TemporaryDirectory() as tmp,
                patch.dict(os.environ, HOME=tmp),
            ):
                root = Path(tmp) / "selected"
                self._fixture_repo(root, b"selected-commit")
                outside = Path(tmp) / "outside"
                outside.write_text('test_id = "T01"\ntitle = "Outside"\n')
                link = root / relative
                link.unlink(missing_ok=True)
                link.symlink_to(outside)
                jobs.git(root, "add", ".")
                jobs.git(root, "commit", "-qm", "symlink")
                sha = jobs.git(root, "rev-parse", "HEAD").decode().strip()
                delegated = Mock(return_value=0)
                with (
                    patch.dict(jobs.LAB, main=delegated),
                    self.assertRaisesRegex(jobs.InputError, "regular files"),
                ):
                    jobs.lab(root, sha, [], "placeholder")
                delegated.assert_not_called()

    def test_missing_checkout_raises_input_error(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp):
            previous = os.getcwd()
            try:
                os.chdir(tmp)
                with (
                    patch("sys.argv", ["jobs.py", "gateway"]),
                    self.assertRaises(jobs.InputError) as raised,
                ):
                    jobs.main()
            finally:
                os.chdir(previous)
            self.assertIn("checkout", str(raised.exception).lower())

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
