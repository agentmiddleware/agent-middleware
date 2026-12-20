#!/usr/bin/env python3
"""Run the rules against past work: what would each rule have reported, and when?

    python3 scripts/correction_loop/retro.py --from-cache prs.jsonl
    python3 scripts/correction_loop/retro.py            # fetches pull requests with gh

For every commit on main, the tree rules are run on the files the commit
changed, before and after the change. A file counts against the commit when it
holds more occurrences after the change than before, which is the same test the
baseline applies to a new pull request. The commit rule and the evidence rule
are applied to the commit message and the pull request body.

Open pull requests are measured the same way, from the point where they left
main to their head commit. Nothing is posted anywhere: the result is written to
retro.md next to the correction log, and to retro.json when --json is given.

It reads git objects directly and checks out nothing.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path
from tempfile import TemporaryDirectory

import checks
import corrections

RETRO_JSON = "retro.json"
RETRO_MD = "retro.md"
PR_NUMBER = re.compile(r"\(#(\d+)\)\s*$")
TREE_RULES = sorted(checks.TREE_SCANNERS)
LOCAL_APP = ("app.py", "app/__init__.py")
TOP = 12


def git_bytes(root: Path, *args: str) -> bytes | None:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, check=False
    )
    return result.stdout if result.returncode == 0 else None


def exists(root: Path, rev: str, path: str) -> bool:
    return git_bytes(root, "cat-file", "-e", f"{rev}:{path}") is not None


def changed_files(
    root: Path, before: str | None, after: str
) -> list[tuple[str | None, str | None]]:
    """Return (path before, path after) for each file that differs. None means absent."""
    if before is None:
        out = checks.git(
            root,
            "diff-tree",
            "-r",
            "--root",
            "--no-commit-id",
            "--name-status",
            "-z",
            after,
        )
    else:
        out = checks.git(root, "diff", "--name-status", "-M", "-z", before, after)
    fields = [field for field in out.split("\0") if field]
    pairs: list[tuple[str | None, str | None]] = []
    index = 0
    while index < len(fields):
        status = fields[index]
        if status.startswith(("R", "C")):
            old, new = fields[index + 1], fields[index + 2]
            pairs.append((old if status.startswith("R") else None, new))
            index += 3
        else:
            path = fields[index + 1]
            pairs.append(
                (None if status == "A" else path, None if status == "D" else path)
            )
            index += 2
    return pairs


def count_at(root: Path, rev: str, paths: list[str]) -> dict[str, Counter]:
    """Run the tree rules on the given files as they were at one revision."""
    counts: dict[str, Counter] = {rule_id: Counter() for rule_id in TREE_RULES}
    if not paths:
        return counts
    with TemporaryDirectory() as temp:
        scratch = Path(temp)
        written = []
        for path in paths:
            blob = git_bytes(root, "show", f"{rev}:{path}")
            if blob is None:
                raise RuntimeError(f"git could not read {rev}:{path}")
            target = scratch / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(blob)
            written.append(path)
            if path.endswith(".py") and path.startswith(checks.APACHE_ROOTS):
                folder = str(Path(path).parent)
                for name in LOCAL_APP:
                    sibling = f"{folder}/{name}"
                    if sibling not in paths and exists(root, rev, sibling):
                        placeholder = scratch / sibling
                        placeholder.parent.mkdir(parents=True, exist_ok=True)
                        placeholder.touch()
        for rule_id in TREE_RULES:
            for finding in checks.TREE_SCANNERS[rule_id](scratch, sorted(written)):
                counts[rule_id][finding.path] += 1
    return counts


def measure(root: Path, before: str | None, after: str) -> dict[str, dict]:
    """Per rule: occurrences added and removed between two revisions, and the files that grew."""
    pairs = changed_files(root, before, after)
    old = count_at(root, before, [a for a, _ in pairs if a]) if before else {}
    new = count_at(root, after, [b for _, b in pairs if b])
    result = {}
    for rule_id in TREE_RULES:
        added, removed, grew = 0, 0, []
        for path_before, path_after in pairs:
            was = old.get(rule_id, Counter())[path_before] if path_before else 0
            now = new[rule_id][path_after] if path_after else 0
            if now > was:
                added += now - was
                grew.append(path_after)
            else:
                removed += was - now
        result[rule_id] = {
            "added": added,
            "removed": removed,
            "files": sorted(grew)[:20],
        }
    return result


def main_commits(root: Path, branch: str) -> list[dict]:
    out = checks.git(
        root,
        "log",
        "--reverse",
        "--first-parent",
        f"--format=%H%x00%P%x00%cs%x00{checks.SIGN_OFF_TRAILERS}%x00%B%x00",
        branch,
    )
    commits = []
    for sha, parents, date, trailers, message in checks.log_records(out, 5):
        subject = message.strip().split("\n", 1)[0]
        number = PR_NUMBER.search(subject)
        commits.append(
            {
                "sha": sha,
                "parent": parents.split()[0] if parents else None,
                "date": date,
                "subject": subject,
                "signed_off": checks.signed_off(trailers),
                "pr": int(number.group(1)) if number else None,
            }
        )
    return commits


def opened_by_dependabot(pr: dict) -> bool:
    """Match the workflow's actor independently of branch and engine labels."""
    if "author" not in pr:
        # Old snapshots only have a branch name.
        return pr["headRefName"].lower().startswith("dependabot/")
    return (pr["author"] or {}).get("login") in ("dependabot", "dependabot[bot]")


def exempt(entry: dict) -> bool:
    """Older report entries only recorded a single engine name."""
    return entry.get("dependabot", entry["agent"] == "dependabot")


def merged_entry(root: Path, commit: dict, prs: dict[int, dict]) -> dict:
    pr = prs.get(commit["pr"] or -1)
    entry = {
        "kind": "merged",
        "pr": commit["pr"],
        "sha": commit["sha"],
        "date": commit["date"],
        "title": commit["subject"][:120],
        "agent": corrections.agent_of(pr) if pr else "unknown",
        "dependabot": opened_by_dependabot(pr) if pr else False,
        "rules": measure(root, commit["parent"], commit["sha"]),
        "unsigned_commits": 0 if commit["signed_off"] else 1,
        "evidence": corrections.evidence_kind(pr.get("body") or "")
        if pr
        else "unknown",
    }
    if pr and entry["evidence"] == "evidence-block":
        # Squash merges replace the PR commits. Older caches only contain the
        # original head, so use all available PR ids, never the squash SHA.
        shas = [
            node["commit"]["oid"]
            for source in ("declared", "commits")
            for node in pr.get(source, {}).get("nodes", [])
            if node["commit"].get("oid")
        ]
        entry["evidence_problems"] = len(checks.scan_pr_evidence(pr["body"], shas))
    return entry


def open_entry(root: Path, pr: dict, branch: str) -> dict | None:
    """Measure an open pull request from where it left main to its head."""
    nodes = pr["commits"]["nodes"]
    head = nodes[0]["commit"]["oid"] if nodes else None
    if not head or git_bytes(root, "cat-file", "-e", f"{head}^{{commit}}") is None:
        return None
    base = (git_bytes(root, "merge-base", branch, head) or b"").decode().strip()
    if not base:
        return None
    unsigned = checks.scan_commit_sign_off(checks.commits_in_range(root, base, head))
    body = pr.get("body") or ""
    entry = {
        "kind": "open",
        "pr": pr["number"],
        "sha": head,
        "date": pr["createdAt"][:10],
        "title": pr["title"][:120],
        "agent": corrections.agent_of(pr),
        "dependabot": opened_by_dependabot(pr),
        "rules": measure(root, base, head),
        "unsigned_commits": len(unsigned),
        "evidence": corrections.evidence_kind(body),
    }
    if entry["evidence"] == "evidence-block":
        # A real block can be checked the way AMW005 checks it: against the commits of
        # the pull request, its merges of main included.
        in_range = checks.commits_in_range(root, base, head, merges=True)
        shas = [commit.sha for commit in in_range]
        entry["evidence_problems"] = len(checks.scan_pr_evidence(body, shas))
    return entry


def fetch_heads(root: Path, shas: list[str]) -> None:
    """Fetch open pull request heads by commit id. No branch or ref is created."""
    missing = [
        sha
        for sha in shas
        if git_bytes(root, "cat-file", "-e", f"{sha}^{{commit}}") is None
    ]

    def fetch(batch: list[str]) -> bool:
        result = subprocess.run(
            ["git", "-C", str(root), "fetch", "--quiet", "--no-tags", "origin", *batch],
            capture_output=True,
            check=False,
        )
        return result.returncode == 0

    for start in range(0, len(missing), 20):
        batch = missing[start : start + 20]
        if not fetch(batch) and len(batch) > 1:
            for sha in batch:
                if git_bytes(root, "cat-file", "-e", f"{sha}^{{commit}}") is None:
                    fetch([sha])


def reported(entry: dict, rule_id: str) -> bool:
    """Would this rule have reported the pull request? Dependabot's are not checked."""
    if exempt(entry):
        return False
    if rule_id == "AMW004":
        return entry["unsigned_commits"] > 0
    if rule_id == "AMW005":
        if "evidence_problems" in entry:
            return entry["evidence_problems"] > 0
        return entry["evidence"] in ("none", "prose")
    return entry["rules"][rule_id]["added"] > 0


def link(entry: dict) -> str:
    return f"#{entry['pr']}" if entry["pr"] else f"`{entry['sha'][:10]}`"


def render(
    entries: list[dict], branch: str, taken: str, skipped: Iterable[int] = ()
) -> str:
    """Write the report. `skipped` names the open pull requests that were not measured."""
    merged = [entry for entry in entries if entry["kind"] == "merged"]
    opened = [entry for entry in entries if entry["kind"] == "open"]
    missing = sorted(skipped)
    rule_ids = sorted(checks.RULES)
    measured = (
        f"{len(opened)} of {len(opened) + len(missing)}"
        if missing
        else str(len(opened))
    )
    lines = [
        "# Retroactive run",
        "",
        (
            f"What each rule would have reported on past work. Taken {taken} from `{branch}`: "
            f"{len(merged)} commits on main ({merged[0]['date']} to {merged[-1]['date']}) "
            f"and {measured} open pull requests."
        ),
        "",
        (
            "A tree rule reports a change when a file it touched holds more occurrences after the "
            "change than before. AMW004 reports a commit with no sign off. AMW005 checks evidence "
            "blocks against the original pull request commits. For older work without a marker "
            "it counts missing run output. Dependabot pull requests are excluded."
        ),
        "",
        "## Merged work",
        "",
        "| Rule | Changes it would have reported | Occurrences added | Occurrences removed |",
        "| --- | ---: | ---: | ---: |",
    ]
    for rule_id in rule_ids:
        hits = sum(1 for entry in merged if reported(entry, rule_id))
        name = f"{rule_id} `{checks.RULES[rule_id].name}`"
        if rule_id in TREE_RULES:
            added = sum(entry["rules"][rule_id]["added"] for entry in merged)
            removed = sum(entry["rules"][rule_id]["removed"] for entry in merged)
            lines.append(
                f"| {name} | {corrections.share(hits, len(merged))} | {added} | {removed} |"
            )
        else:
            lines.append(f"| {name} | {corrections.share(hits, len(merged))} | | |")

    months: dict[str, list[dict]] = defaultdict(list)
    for entry in merged:
        months[entry["date"][:7]].append(entry)
    lines += [
        "",
        "### By month",
        "",
        "| Month | Changes | " + " | ".join(rule_ids) + " |",
    ]
    lines.append("| --- | ---: | " + " | ".join("---:" for _ in rule_ids) + " |")
    for month, group in sorted(months.items()):
        cells = [
            str(sum(1 for entry in group if reported(entry, rule_id)))
            for rule_id in rule_ids
        ]
        lines.append(f"| {month} | {len(group)} | " + " | ".join(cells) + " |")

    agents: dict[str, list[dict]] = defaultdict(list)
    for entry in merged:
        agents[entry["agent"]].append(entry)
    lines += [
        "",
        "### By agent",
        "",
        "| Agent | Changes | " + " | ".join(rule_ids) + " |",
    ]
    lines.append("| --- | ---: | " + " | ".join("---:" for _ in rule_ids) + " |")
    for agent, group in sorted(agents.items(), key=lambda item: -len(item[1])):
        cells = [
            str(sum(1 for entry in group if reported(entry, rule_id)))
            for rule_id in rule_ids
        ]
        lines.append(f"| {agent} | {len(group)} | " + " | ".join(cells) + " |")

    for rule_id in TREE_RULES:
        worst = sorted(merged, key=lambda entry: -entry["rules"][rule_id]["added"])[
            :TOP
        ]
        worst = [entry for entry in worst if entry["rules"][rule_id]["added"]]
        if not worst:
            continue
        lines += ["", f"### {rule_id}: changes that added the most", ""]
        lines += [
            "| Change | Date | Agent | Added | First files |",
            "| --- | --- | --- | ---: | --- |",
        ]
        for entry in worst:
            files = ", ".join(
                f"`{path}`" for path in entry["rules"][rule_id]["files"][:3]
            )
            lines.append(
                f"| {link(entry)} | {entry['date']} | {entry['agent']} "
                f"| {entry['rules'][rule_id]['added']} | {files} |"
            )

    lines += ["", "## Open pull requests", ""]
    if missing:
        lines += [
            (
                f"Not measured: {', '.join(f'#{number}' for number in missing)}. "
                "The head commit of each could not be read, so nothing below covers them."
            ),
            "",
        ]
    if not opened:
        lines.append("None measured.")
    else:
        lines.append("| Pull request | Agent | " + " | ".join(rule_ids) + " |")
        lines.append("| --- | --- | " + " | ".join("---:" for _ in rule_ids) + " |")
        for entry in sorted(opened, key=lambda entry: entry["pr"]):
            cells = []
            for rule_id in rule_ids:
                if exempt(entry):
                    cells.append("not checked")
                elif rule_id == "AMW004":
                    cells.append(
                        str(entry["unsigned_commits"])
                        if entry["unsigned_commits"]
                        else ""
                    )
                elif rule_id == "AMW005" and "evidence_problems" in entry:
                    cells.append(
                        "evidence not accepted" if reported(entry, rule_id) else ""
                    )
                elif rule_id == "AMW005":
                    cells.append("no output" if reported(entry, rule_id) else "")
                else:
                    cells.append(str(entry["rules"][rule_id]["added"] or ""))
            lines.append(
                f"| #{entry['pr']} | {entry['agent']} | " + " | ".join(cells) + " |"
            )
        lines += [
            "",
            (
                "Tree rule cells count new occurrences. AMW004 counts commits with no sign off. "
                "An empty cell means the rule reports nothing. Dependabot pull requests "
                "are not checked."
            ),
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=checks.REPO_ROOT)
    parser.add_argument("--repo", default=corrections.DEFAULT_REPO)
    parser.add_argument("--branch", default="origin/main")
    parser.add_argument(
        "--from-cache", type=Path, help="read pull requests from a saved file"
    )
    parser.add_argument(
        "--skip-open", action="store_true", help="measure merged work only"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help=f"also write every measurement to {RETRO_JSON}",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()

    if args.from_cache:
        loaded = [
            json.loads(line)
            for line in args.from_cache.read_text().splitlines()
            if line
        ]
    else:
        loaded = corrections.fetch_pull_requests(args.repo)
    prs = {pr["number"]: pr for pr in loaded}

    entries = []
    commits = main_commits(root, args.branch)
    for index, commit in enumerate(commits, start=1):
        entries.append(merged_entry(root, commit, prs))
        if index % 50 == 0:
            print(f"measured {index} of {len(commits)} commits", file=sys.stderr)

    skipped = []
    if not args.skip_open:
        open_prs = [pr for pr in loaded if pr["state"] == "OPEN"]
        heads = [
            pr["commits"]["nodes"][0]["commit"]["oid"]
            for pr in open_prs
            if pr["commits"]["nodes"]
        ]
        fetch_heads(root, heads)
        for pr in open_prs:
            entry = open_entry(root, pr, args.branch)
            if entry:
                entries.append(entry)
            else:
                skipped.append(pr["number"])

    folder = corrections.log_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    taken = dt.date.today().isoformat()
    (folder / RETRO_MD).write_text(
        render(entries, args.branch, taken, skipped), encoding="utf-8"
    )
    print(f"Wrote {folder / RETRO_MD}: {len(entries)} changes measured")
    if args.json:
        payload = {
            "taken": taken,
            "branch": args.branch,
            "entries": entries,
            "open_not_measured": sorted(skipped),
        }
        (folder / RETRO_JSON).write_text(
            json.dumps(payload, indent=1, sort_keys=True) + "\n"
        )
        print(f"Wrote {folder / RETRO_JSON}")
    if skipped:
        print(
            f"Open pull requests whose head could not be read: {skipped}",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
