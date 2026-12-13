"""Unit tests for correction-to-check rules."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from checks import comment_justification, em_dash, layer_boundary, proof_section
from checks.types import Violation


class EmDashTests(unittest.TestCase):
    def test_flags_em_and_en_dash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / "gateway" / "docs"
            docs.mkdir(parents=True)
            target = docs / "copy.md"
            target.write_text(
                "Good hyphen-minus.\nBad em \u2014 here.\nBad en \u2013 here.\n",
                encoding="utf-8",
            )
            hits = em_dash.find_violations(root)
            self.assertEqual(len(hits), 2)
            self.assertTrue(all(isinstance(h, Violation) for h in hits))
            self.assertIn("issue #250", hits[0].root_cause)
            self.assertIn("Replace the long dash", hits[0].fix)

    def test_clean_file_has_no_hits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / "gateway" / "docs"
            docs.mkdir(parents=True)
            (docs / "copy.md").write_text(
                "Use commas, colons, or parentheses.\n", encoding="utf-8"
            )
            self.assertEqual(em_dash.find_violations(root), [])


class CommentJustificationTests(unittest.TestCase):
    def test_flags_workaround_without_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "gateway" / "app"
            app.mkdir(parents=True)
            (app / "x.py").write_text(
                "# workaround for flaky clock\nx = 1\n", encoding="utf-8"
            )
            hits = comment_justification.find_violations(root)
            self.assertEqual(len(hits), 1)
            self.assertIn("justification", hits[0].message)

    def test_allows_todo_with_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "gateway" / "app"
            app.mkdir(parents=True)
            (app / "x.py").write_text(
                "# TODO(#123): wire the real hook\nx = 1\n", encoding="utf-8"
            )
            self.assertEqual(comment_justification.find_violations(root), [])

    def test_flags_noqa_without_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "gateway" / "app"
            app.mkdir(parents=True)
            (app / "x.py").write_text("import os  # noqa: F401\n", encoding="utf-8")
            hits = comment_justification.find_violations(root)
            self.assertEqual(len(hits), 1)
            self.assertIn("suppression", hits[0].message)

    def test_allows_noqa_with_issue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "gateway" / "app"
            app.mkdir(parents=True)
            (app / "x.py").write_text(
                "import os  # noqa: F401  # issue #99\n", encoding="utf-8"
            )
            self.assertEqual(comment_justification.find_violations(root), [])


class LayerBoundaryTests(unittest.TestCase):
    def test_flags_services_importing_routers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            services = root / "gateway" / "app" / "services"
            services.mkdir(parents=True)
            (services / "bad.py").write_text(
                "from app.routers import mcp\n",
                encoding="utf-8",
            )
            hits = layer_boundary.find_violations(root)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0].rule_id, "amw-layer-boundary")

    def test_flags_relative_router_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            services = root / "gateway" / "app" / "services"
            services.mkdir(parents=True)
            (services / "demo_tenant.py").write_text(
                "from ..routers.mcp_standard import _auto_permit_ttl_seconds\n",
                encoding="utf-8",
            )
            hits = layer_boundary.find_violations(root)
            self.assertEqual(len(hits), 1)
            self.assertIn("app.routers.mcp_standard", hits[0].message)

    def test_allows_clean_services(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            services = root / "gateway" / "app" / "services"
            services.mkdir(parents=True)
            (services / "ok.py").write_text(
                "from app.db import models\n", encoding="utf-8"
            )
            self.assertEqual(layer_boundary.find_violations(root), [])


class ProofSectionTests(unittest.TestCase):
    def test_flags_empty_proof_on_agent_branch(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = "## Summary\n\nHi\n\n## Proof\n\n\n"
        try:
            hits = proof_section.find_violations(Path("."))
            self.assertEqual(len(hits), 1)
            self.assertIn("empty", hits[0].message)
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_flags_unchanged_pr_template_proof(self) -> None:
        root = Path(__file__).resolve().parents[4]
        template = (root / ".github" / "PULL_REQUEST_TEMPLATE.md").read_text(
            encoding="utf-8"
        )
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = template
        try:
            hits = proof_section.find_violations(Path("."))
            self.assertEqual(len(hits), 1)
            self.assertIn("empty", hits[0].message)
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_passes_filled_proof(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = (
            "## Summary\n\nHi\n\n## Proof\n\n```\npytest -q\n9 passed\n```\n"
        )
        try:
            self.assertEqual(proof_section.find_violations(Path(".")), [])
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_passes_proof_with_subsection_heading(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = (
            "## Proof\n\n## Commands\n\n```\npytest -q\n9 passed\n```\n\n"
            "## Risk and compatibility\n\nnone\n"
        )
        try:
            self.assertEqual(proof_section.find_violations(Path(".")), [])
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_flags_spaced_empty_fence(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = "## Proof\n\n``` text\n\n```\n"
        try:
            hits = proof_section.find_violations(Path("."))
            self.assertEqual(len(hits), 1)
            self.assertIn("empty", hits[0].message)
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_unclosed_fence_still_ends_at_template_header(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = (
            "## Proof\n\n```\n\n## Risk and compatibility\n\nnone\n"
            "## Contributor checklist\n\n- [ ] x\n"
        )
        try:
            hits = proof_section.find_violations(Path("."))
            self.assertEqual(len(hits), 1)
            self.assertIn("empty", hits[0].message)
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_empty_proof_does_not_absorb_related_issues(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "cursor/demo-d66d"
        os.environ["AMW_PR_TITLE"] = "demo"
        os.environ["AMW_PR_BODY"] = (
            "## Proof\n\n\n## Related issues\n\nCloses #1 with lots of text\n"
        )
        try:
            hits = proof_section.find_violations(Path("."))
            self.assertEqual(len(hits), 1)
            self.assertIn("empty", hits[0].message)
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)

    def test_ignores_human_branch(self) -> None:
        os.environ["AMW_PR_BRANCH"] = "feature/human-work"
        os.environ["AMW_PR_TITLE"] = "docs update"
        os.environ["AMW_PR_BODY"] = "## Summary\n\nNo proof section\n"
        try:
            self.assertEqual(proof_section.find_violations(Path(".")), [])
        finally:
            for key in ("AMW_PR_BRANCH", "AMW_PR_TITLE", "AMW_PR_BODY"):
                os.environ.pop(key, None)


class GroupScriptSmoke(unittest.TestCase):
    def test_group_script_runs(self) -> None:
        root = Path(__file__).resolve().parents[4]
        log = root / "docs" / "corrections.jsonl"
        self.assertTrue(log.is_file())
        for line in log.read_text(encoding="utf-8").splitlines():
            if line.strip():
                json.loads(line)


if __name__ == "__main__":
    unittest.main()
