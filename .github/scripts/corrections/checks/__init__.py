"""Deterministic correction checks.

Each check module exposes:
- RULE_ID: stable string
- ROOT_CAUSE: one-line root cause
- FIX: one-line fix instruction for agents
- find_violations(repo_root: Path) -> list[Violation]
"""

from __future__ import annotations

from pathlib import Path

from . import comment_justification, em_dash, layer_boundary, proof_section
from .types import Violation

CHECKS = (
    em_dash,
    comment_justification,
    layer_boundary,
    proof_section,
)

__all__ = ["CHECKS", "Violation", "all_violations"]


def all_violations(repo_root: Path) -> list[Violation]:
    found: list[Violation] = []
    for module in CHECKS:
        found.extend(module.find_violations(repo_root))
    return found
