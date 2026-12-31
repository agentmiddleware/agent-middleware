#!/usr/bin/env python3
"""Run a command and print a block that proves it ran, ready for a pull request.

    python3 scripts/correction_loop/evidence.py -- python3 -m unittest discover -s scripts/correction_loop -p 'test_*.py'

The command's output streams to the terminal as it runs. When it ends, a
Markdown block is printed on standard output. Paste that block under the
Validation heading of the pull request. Check AMW005 reads the first line of
the block: it names the commit that was tested and the exit code.

Commit your change first. A block taken with uncommitted changes says so, and
AMW005 does not accept it, because it describes code that is in no commit.
The tree is read again when the command ends, so a command that edits files,
leaves new files behind or moves the checkout to another commit is reported
the same way.

The block holds the last lines of the command's output, each cut at 400 characters.
Read it before you paste it into a public pull request.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_TAIL = 40
MAX_LINE = 400
BACKTICKS = re.compile(r"`+")


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, check=True, text=True
    ).stdout


def tree_state() -> tuple[str, list[str]]:
    """Return the head sha and the files that differ from it, untracked files included.

    A status line is two status letters, a space, then the path. The first letter is a
    space for a file that is modified but not staged, so the output is not stripped.
    Untracked files are asked for by name: a checkout can be set to leave them out.
    """
    sha = git("rev-parse", "HEAD").strip()
    status = git("status", "--porcelain", "--untracked-files=normal")
    changed = [line[3:] for line in status.splitlines() if line]
    return sha, changed


def listed(paths: list[str]) -> str:
    return ", ".join(paths[:5]) + (" and more" if len(paths) > 5 else "")


def run(command: list[str]) -> tuple[int, list[str], float]:
    """Run the command, echo its output to standard error, and keep the lines."""
    started = time.monotonic()
    lines: list[str] = []
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
    except OSError as error:
        return (
            127,
            [f"could not start {command[0]}: {error}"],
            time.monotonic() - started,
        )
    with process:
        for line in process.stdout or []:
            sys.stderr.write(line)
            lines.append(line.rstrip("\n"))
    return process.returncode, lines, time.monotonic() - started


def fence_for(lines: list[str]) -> str:
    """Pick a code fence longer than any run of backticks in the output."""
    longest = max(
        (len(run) for line in lines for run in BACKTICKS.findall(line)), default=0
    )
    return "`" * max(3, longest + 1)


def inline_command(command: list[str]) -> str:
    """The command as one line of inline code that its own text cannot close.

    A line break in an argument would put its text outside the code, where a line
    such as a heading would change the page around the block.
    """
    joined = shlex.join(command).replace("\r", "\\r").replace("\n", "\\n")
    longest = max((len(run) for run in BACKTICKS.findall(joined)), default=0)
    ticks = "`" * (longest + 1)
    return f"{ticks}{joined}{ticks}"


def render(
    command: list[str],
    sha: str,
    tree: str,
    exit_code: int,
    lines: list[str],
    seconds: float,
    tail: int,
    when: dt.datetime,
) -> str:
    shown = [line[:MAX_LINE] for line in lines[-tail:]] if tail > 0 else []
    fence = fence_for(shown)
    tree_note = "clean" if tree == "clean" else "has uncommitted changes"
    kept = (
        f"last {len(shown)} of {len(lines)} lines"
        if len(lines) > len(shown)
        else f"{len(lines)} lines"
    )
    parts = [
        f"<!-- amw-evidence commit={sha} exit={exit_code} tree={tree} -->",
        f"- Command: {inline_command(command)}",
        f"- Commit: `{sha[:12]}` (working tree {tree_note})",
        f"- Exit code: {exit_code}",
        f"- Ran: {when.strftime('%Y-%m-%dT%H:%M:%SZ')}, {seconds:.1f} s",
        "",
        f"Output ({kept}):",
        "",
        f"{fence}text",
        *shown,
        fence,
    ]
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--tail", type=int, default=DEFAULT_TAIL, help="output lines to keep"
    )
    parser.add_argument("--out", type=Path, help="also write the block to this file")
    parser.add_argument(
        "command", nargs=argparse.REMAINDER, help="command to run, after --"
    )
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command to run after --")

    sha, changed = tree_state()
    exit_code, lines, seconds = run(command)
    sha_after, changed_after = tree_state()
    written = [path for path in changed_after if path not in changed]
    moved = sha_after != sha
    tree = "dirty" if changed or written or moved else "clean"
    block = render(
        command,
        sha,
        tree,
        exit_code,
        lines,
        seconds,
        args.tail,
        dt.datetime.now(dt.UTC),
    )
    sys.stdout.write(block)
    if args.out:
        args.out.write_text(block, encoding="utf-8")
    if changed:
        print(
            f"Not evidence for a commit: these files are not in {sha[:12]}: {listed(changed)}. "
            "Commit them, or remove or ignore them, then run it again.",
            file=sys.stderr,
        )
    if moved:
        print(
            f"Not evidence for a commit: the checkout moved from {sha[:12]} to "
            f"{sha_after[:12]} while it ran. Run it again when nothing else is changing "
            "the checkout.",
            file=sys.stderr,
        )
    if written:
        print(
            f"Not evidence for a commit: these files changed while it ran: {listed(written)}. "
            "Commit or ignore what the command writes, then run it again.",
            file=sys.stderr,
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
