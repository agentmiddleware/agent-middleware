# /// script
# requires-python = ">=3.11"
# dependencies = ["e2b==2.68.0", "python-dotenv>=1.2.4,<2"]
# ///
"""Run AMW checks in E2B. The caller's checkout is data, never a host plugin."""

from __future__ import annotations

import argparse
import io
import os
import re
import runpy
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO

HERE = Path(__file__).resolve().parent
LAB = runpy.run_path(str(HERE / "run_failure_tests"))
IMAGE = SimpleNamespace(**runpy.run_path(str(HERE / "prewarm.py")))
SDK = ("sdk/python", "spec/test-vectors", "spec/request-key-v1")
GATEWAY = (*SDK, "gateway", "scripts/e2b/run_failure_tests")
PATHS = {
    "gateway": GATEWAY,
    "pilot": GATEWAY,
    "sdk": (*SDK, "verifier"),
    "integrations": (*SDK, "integrations/framework_integrations"),
    "typescript": ("sdk/typescript", *SDK[1:]),
    "site": (
        "site",
        "spec/test-vectors/keys.json",
        "spec/test-vectors/receipts.json",
        "verifier/fixtures/archive/keys.json",
        "verifier/fixtures/archive/receipts.json",
    ),
    "lint": (*GATEWAY[:-1], "scripts/e2b"),
    "lab": ("gateway", "sdk/python"),
}
LANGUAGES = {"python": "python3", "node": "node", "sh": "bash"}
REMOTE = "/home/user/amw"
PRIVATE = {"allow_public_traffic": False, "expose_localhost_ports": False}
DEFAULT_TESTS = [
    "tests/test_packaging_deps.py",
    "tests/test_duplicate_guard_config.py",
    "tests/test_duplicate_guard_restart.py",
    "tests/test_delivery_uncertain_replay.py",
    "tests/test_failure_lab_e2b_runner.py",
]
# No shell or test options from caller input.
TARGET = re.compile(r"tests/(?:[\w-]+/)*test_[\w-]+\.py(?:::[\w]+){0,2}", re.ASCII)
PRIVATE_TEXT = re.compile(
    rb"(?i)(?:\b(?:E2B_API_KEY|[A-Z0-9_]+_(?:API_KEY|PASSWORD|TOKEN))\s*=|"
    rb"\be2b_[a-z0-9_-]{24,}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    rb"\b(?:sk-|ghp_|github_pat_|xox[baprs]-)[a-z0-9_-]{16,})"
)


class InputError(ValueError):
    """Safe to show the operator."""


# Absolute GIT_* location vars redirect `git -C` away from the selected tree.
GIT_REPO_LOCATION = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


def gateway_tests(items: list[str]) -> str:
    if not all(TARGET.fullmatch(item) for item in items):
        raise InputError("Use gateway-relative tests/test_name.py or ::test_function.")
    return shlex.join(items or DEFAULT_TESTS)


def read_code(stream: BinaryIO) -> bytes:
    code = stream.read(65537)
    if not code.strip() or len(code) > 65536 or b"\0" in code:
        raise InputError("Agent jobs accept 1 to 65536 bytes of nonempty UTF-8 source.")
    try:
        code.decode("utf-8")
    except UnicodeDecodeError as error:
        raise InputError("Expected UTF-8 source.") from error
    if PRIVATE_TEXT.search(code):
        raise InputError("Possible credential in input. Supply only nonsensitive code.")
    return code


def git_env() -> dict[str, str]:
    """Minimal env for Git. Drop repository-location overrides from the caller."""
    return {
        key: os.environ[key]
        for key in ("PATH", "HOME", "TMPDIR", "LANG")
        if key in os.environ
    }


def git(root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        timeout=90,
        env=git_env(),
    ).stdout


def pack(root: Path, sha: str, paths: tuple[str, ...], *, key: str = "") -> bytes:
    """Preserve relative paths. No index, working tree, git history, links or private files."""
    if paths == PATHS["site"]:
        # Older revisions predate the archive. Git rejects missing pathspecs.
        site, *fixtures = paths
        files = git(root, "ls-tree", "-r", "-z", "--name-only", sha, "--", *fixtures)
        present = set(files.split(b"\0"))
        paths = (site, *(path for path in fixtures if path.encode() in present))
    source = git(root, "archive", "--format=tar", sha, "--", *paths)
    if key and key.encode() in source:
        raise InputError("Unexpected key in source")
    result = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(source), mode="r:") as src,
        tarfile.open(fileobj=result, mode="w:gz") as dest,
    ):
        for entry in src:
            path = Path(entry.name)
            if not entry.isfile() or path.is_absolute() or ".." in path.parts:
                continue
            if LAB["_is_sensitive_payload_path"](entry.name):
                continue
            info = tarfile.TarInfo(entry.name)
            info.size = entry.size
            info.mode = entry.mode & 0o755
            dest.addfile(info, src.extractfile(entry))
    return result.getvalue()


def project_job(name: str, items: list[str], *, warm: bool = False) -> tuple[str, str]:
    """Return dependency preparation and the offline command separately."""
    if name == "typescript":
        if warm:
            setup = IMAGE.OFFLINE
            env = IMAGE.OFFLINE
        else:
            setup = (
                "npm install --prefix /tmp/js --ignore-scripts --no-audit --no-fund "
                f"node-linux-x64@{IMAGE.NODE}\n"
            )
            env = "export PATH=/tmp/js/node_modules/node-linux-x64/bin:$PATH\n"
            setup += env
        return (
            setup
            + "cd sdk/typescript\nnpm ci --ignore-scripts --no-audit --no-fund"
            + (" --offline" if warm else ""),
            env
            + "cd sdk/typescript\nnode --version\nnpm run lint\nnpm run typecheck\nnpm test",
        )
    setup = (
        f"python3 -m pip install --disable-pip-version-check -q --target /tmp/tools uv=={IMAGE.UV}\n"
        f"export PATH=/tmp/tools/bin:$PATH\nuv venv --python {IMAGE.PYTHON} .venv\nuv pip install --quiet "
    )
    commands = {
        "gateway": (
            "-r gateway/requirements.txt -e './sdk/python[verify,mcp]'",
            "cd gateway\npython -m pytest -q -rs --tb=short " + gateway_tests(items),
        ),
        "pilot": (
            "-r gateway/requirements.txt -e './sdk/python[verify,mcp]'",
            "cd gateway\nUV_OFFLINE=1 PYTEST_ADDOPTS=-rs make test-innovation-pilot",
        ),
        "sdk": (
            "'hatchling' -e './sdk/python[dev,mcp]'",
            (
                "python -m pytest -q -rs --tb=short sdk/python/tests\n"
                "python verifier/check_vectors.py\n"
                "uv build --no-build-isolation --offline sdk/python --out-dir /tmp/amw-build"
            ),
        ),
        "integrations": (
            "pytest langchain-core -e './sdk/python[verify]'",
            "python -m pytest -q -rs --tb=short integrations/framework_integrations/tests",
        ),
        "site": (
            "pytest 'cryptography>=50.0.0'",
            (
                "node --test site/test_footer_sponsor.mjs\n"
                "python -m pytest -q -rs --tb=short site/test_verify_receipt.py"
            ),
        ),
        "lint": (
            "\"$(grep -E '^ruff==[0-9.]+$' gateway/requirements-dev.txt)\"",
            (
                "ruff check gateway sdk/python scripts/e2b\n"
                "ruff format --check gateway sdk/python scripts/e2b\n"
                "if test -f scripts/e2b/test_jobs.py; then python -B -m unittest discover -s scripts/e2b; fi"
            ),
        ),
    }
    deps, check = commands[name]
    if warm:
        venv = (
            f"ln -s {IMAGE.BASE}/gateway .venv"
            if name in ("gateway", "pilot")
            else f"uv venv --python {IMAGE.PYTHON} .venv"
        )
        install = IMAGE.OFFLINE + venv + "\nuv pip install --offline --quiet " + deps
        if name in ("gateway", "pilot", "sdk", "integrations"):
            install += (
                "\n.venv/bin/python -c 'from pathlib import Path; import amw; "
                'assert Path(amw.__file__).resolve().is_relative_to(Path("sdk/python/src").resolve())'
                "'"
            )
        return install, IMAGE.OFFLINE + 'export PATH="$PWD/.venv/bin:$PATH"\n' + check
    return setup + deps, 'export PATH="$PWD/.venv/bin:/tmp/tools/bin:$PATH"\n' + check


def lab(root: Path, sha: str, cases: list[str], key: str) -> int:
    """Give the existing failure lab a stable HEAD and its scenario definitions."""
    flags = [
        "--concurrency",
        "4",
        "--command-timeout",
        "180",
        "--sandbox-timeout",
        "600",
    ]
    for case in cases:
        flags.extend(["--test", case])
    with tempfile.TemporaryDirectory(prefix="amw-lab-") as folder:
        snapshot = Path(folder)
        git(root, "clone", "--shared", "--no-checkout", "--quiet", str(root), folder)
        git(snapshot, "update-ref", "--no-deref", "HEAD", sha)
        restored = ("gateway/failure_lab/scenarios", "sdk/python/pyproject.toml")
        entries = git(snapshot, "ls-tree", "-r", "-t", "-z", sha, "--", *restored)
        for entry in entries.split(b"\0"):
            if entry and entry.split(b" ", 1)[0] not in (
                b"040000",
                b"100644",
                b"100755",
            ):
                raise InputError(
                    "Failure lab discovery requires regular files and directories."
                )
        git(
            snapshot,
            "restore",
            "--source=HEAD",
            "--worktree",
            "--",
            *restored,
        )
        # LAB["main"] inherits os.environ and archives via unscoped Git helpers.
        cleared = {
            name: os.environ.pop(name)
            for name in GIT_REPO_LOCATION
            if name in os.environ
        }
        try:
            os.environ["E2B_API_KEY"] = key
            return LAB["main"](["--repo-root", folder, *flags])
        finally:
            os.environ.update(cleared)


def resolve_image(pin: str, digest: str, key: str) -> tuple[str, str, str]:
    name, _, build = pin.partition(":")
    if name != "amw-checks-" + digest[:16]:
        raise InputError(
            "Dependency inputs changed. Review and rebuild the private template."
        )
    if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", build):
        raise InputError("Pin the template to a build ID.")
    from e2b import Template

    info = Template.get_info(name, api_key=key)
    if not IMAGE.matches(info, build):
        raise InputError(
            "Expected the pinned, ready, private build. Check the E2B template."
        )
    return pin, info.template_id, digest


def run_box(
    name: str,
    key: str,
    sha: str,
    payload: bytes,
    setup: str,
    check: str,
    *,
    image: tuple[str, str, str] | None = None,
) -> int:
    if key and key.encode() in payload:
        raise InputError("Credential in job input.")
    from e2b import Sandbox

    agent = name in LANGUAGES
    start = time.monotonic()
    if image and name not in IMAGE.JOBS:
        raise InputError("Private dependency images are only for AMW project jobs.")
    if image:
        print(f"Private E2B build {image[0]}", flush=True)
    sandbox = Sandbox.create(
        **({"template": image[0]} if image else {}),
        api_key=key,
        timeout=90 if agent else 600,
        idempotency_key=str(uuid.uuid4()),
        network=PRIVATE.copy(),
        allow_internet_access=not (agent or image),
        metadata={"app": "amw", "job": name, "commit": sha},
    )
    try:
        print(f"Sandbox {sandbox.sandbox_id}", flush=True)
        if image:
            info = sandbox.get_info()
            if info.allow_internet_access is not False or info.template_id != image[1]:
                raise RuntimeError("Unexpected template or network state")
            if sandbox.files.read(IMAGE.BASE + "/signature").strip() != image[2]:
                raise RuntimeError("Template signature mismatch")
            print("Private image verified, internet disabled before upload", flush=True)
            setup = 'test "$(id -un)" = user\n' + setup
        if agent:
            sandbox.files.write("/home/user/task", payload)
        else:
            sandbox.files.write("/home/user/source.tgz", payload)
            code = command(
                sandbox,
                key,
                f"mkdir -p {REMOTE}\ntar -xzf /home/user/source.tgz -C {REMOTE}\ncd {REMOTE}\n"
                + setup,
                210,
            )
            if code:
                return code
            if not image:
                sandbox.update_network({"allow_internet_access": False})
            print(f"Ready for tests in {time.monotonic() - start:.2f}s", flush=True)
            check = f"cd {REMOTE}\n" + check
        if sandbox.get_info().allow_internet_access is not False:
            raise RuntimeError("Cannot confirm offline execution")
        print("Internet disabled for execution", flush=True)
        return command(sandbox, key, check, 45 if agent else 330)
    finally:
        try:
            stopped = sandbox.kill()
        except KeyboardInterrupt:
            print(
                f"Sandbox {sandbox.sandbox_id} kill interrupted. Check sandbox status.",
                file=sys.stderr,
                flush=True,
            )
            raise
        print(
            f"Sandbox {sandbox.sandbox_id} stopped={stopped} duration={time.monotonic() - start:.1f}s",
            flush=True,
        )
        if not stopped:
            raise RuntimeError("Cleanup unconfirmed")


def command(sandbox, key: str, script: str, timeout: int) -> int:
    result = LAB["_run_sandbox_command"](
        sandbox, "set -eo pipefail\n" + script, timeout=timeout
    )
    code, out, err = LAB["_command_output"](result)
    for stream, text in ((sys.stdout, out), (sys.stderr, err)):
        if text:
            print(
                LAB["_redact"](text.replace(key, "[redacted]"))[-12000:],
                file=stream,
                flush=True,
            )
    print(f"Exit code {code}", flush=True)
    return code


def verify_env_file(path: Path) -> None:
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise InputError("Use an owner-only, Git-ignored environment file.")
    try:
        git(path.parent, "check-ignore", "-q", "--", path.name)
    except subprocess.CalledProcessError as error:
        raise InputError("Environment file must be Git-ignored.") from error


def credential(root: Path) -> str:
    from dotenv import dotenv_values

    path = Path(os.environ.get("AMW_E2B_ENV_FILE", root / ".env"))
    if any(
        os.environ.get(k)
        for k in ("E2B_DOMAIN", "E2B_API_URL", "E2B_SANDBOX_URL", "E2B_DEBUG")
    ):
        raise InputError("Remove custom E2B endpoints or debug settings.")
    key = os.environ.get("E2B_API_KEY")
    if not key and path.exists():
        verify_env_file(path)
        key = dotenv_values(path, interpolate=False).get("E2B_API_KEY")
    if not key or not re.fullmatch(r"e2b_[A-Za-z0-9_-]{10,}", key):
        raise InputError("Missing or invalid E2B_API_KEY. No local fallback.")
    return key


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rev", help="Committed revision to test. Defaults to clean HEAD."
    )
    parser.add_argument(
        "--base",
        action="store_true",
        help="Use E2B base with online preparation instead of the private build.",
    )
    parser.add_argument(
        "job", choices=[*PATHS, "agent", "build-template"], default="gateway", nargs="?"
    )
    parser.add_argument(
        "targets", nargs="*", help="Gateway pytest paths, lab IDs or agent language"
    )
    args = parser.parse_args()
    job, items = args.job, args.targets
    if args.base and job not in IMAGE.JOBS:
        parser.error("--base only applies to project test jobs.")
    if job == "agent":
        if (
            args.rev
            or len(items) != 1
            or items[0] not in LANGUAGES
            or sys.stdin.isatty()
        ):
            parser.error(
                "Pipe nonsensitive source to agent python, agent node or agent sh."
            )
        code = read_code(sys.stdin.buffer)
        return run_box(
            items[0],
            credential(Path.cwd()),
            "none",
            code,
            "",
            LANGUAGES[items[0]] + " /home/user/task",
        )
    if items and job not in ("gateway", "lab"):
        parser.error("Only gateway and lab take test names.")
    # The delegated runner checks each ID against the selected revision.
    if job == "lab" and not all(re.fullmatch("T(0[1-9]|[1-9][0-9])", i) for i in items):
        parser.error("Use lab IDs such as T01 or T02.")
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
    except subprocess.CalledProcessError as error:
        raise InputError("Run inside a Git checkout of the AMW monorepo.") from error
    sha = (
        git(
            root,
            "rev-parse",
            "--verify",
            "--end-of-options",
            (args.rev or "HEAD") + "^{commit}",
        )
        .decode()
        .strip()
    )
    if (
        not (root / "gateway/failure_lab/scenarios").is_dir()
        or not (root / "sdk/python/pyproject.toml").is_file()
    ):
        raise InputError("Run inside the AMW monorepo.")
    building = job == "build-template"
    paths = IMAGE.MANIFESTS if building else PATHS[job]
    if not args.rev and git(root, "status", "--porcelain", "--", *paths):
        raise InputError(
            "Uncommitted job inputs. Commit first or select a snapshot with --rev HEAD."
        )
    print(f"AMW {job} commit {sha}", flush=True)
    key = credential(root)
    if job == "lab":
        return lab(root, sha, items, key)
    pin = "" if args.base else os.environ.get("AMW_E2B_TEMPLATE", "")
    image = None
    if building or pin:
        data = {path: git(root, "show", f"{sha}:{path}") for path in IMAGE.MANIFESTS}
        if any(
            key.encode() in content or PRIVATE_TEXT.search(content)
            for content in data.values()
        ):
            raise InputError("Unexpected credential in dependency inputs.")
        try:
            digest = IMAGE.signature(data)
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise InputError(
                "Review changed dependency files before using the private template."
            ) from error
        if building:
            try:
                IMAGE.build(data, key)
            except IMAGE.ExistingBuild as error:
                raise InputError(str(error)) from error
            return 0
        image = resolve_image(pin, digest, key)
    setup, check = project_job(job, items, warm=bool(image))
    payload = pack(root, sha, PATHS[job], key=key)
    return run_box(job, key, sha, payload, setup, check, image=image)


if __name__ == "__main__":

    def stop(_sig, _frame):
        raise KeyboardInterrupt

    def safe_error(error_type, _value, _traceback):
        # Provider exceptions may include sensitive request details.
        print(
            f"AMW E2B job failed ({error_type.__name__}). Check sandbox status before retrying.",
            file=sys.stderr,
        )

    sys.excepthook = safe_error
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except InputError as error:
        print(
            str(error),
            file=sys.stderr,
        )
        sys.exit(2)
