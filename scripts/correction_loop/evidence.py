#!/usr/bin/env python3
"""Run a command and print a block that proves it ran, ready for a pull request.

    python3 scripts/correction_loop/evidence.py -- uv run pytest gateway/tests/test_permits.py

The command's output streams to the terminal as it runs. When it ends, a
Markdown block is printed on standard output. Paste that block under the
Validation heading of the pull request. Check AMW005 reads the first line of
the block: it names the commit that was tested and the exit code.

Commit your change first. A block taken with uncommitted changes says so, and
AMW005 does not accept it, because it describes code that is in no commit.

The block holds the last lines of the command's output exactly as printed.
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
    ).stdout.strip()


def tree_state() -> tuple[str, list[str]]:
    """Return the head sha and the files that differ from it, untracked files included."""
    sha = git("rev-parse", "HEAD")
    changed = [line[3:] for line in git("status", "--porcelain").splitlines() if line]
    return sha, changed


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
        f"- Command: `{shlex.join(command)}`",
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
    tree = "dirty" if changed else "clean"
    exit_code, lines, seconds = run(command)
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
    if tree == "dirty":
        listed = ", ".join(changed[:5]) + (" and more" if len(changed) > 5 else "")
        print(
            f"Not evidence for a commit: these files are not in {sha[:12]}: {listed}. "
            "Commit them, or remove or ignore them, then run it again.",
            file=sys.stderr,
        )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
