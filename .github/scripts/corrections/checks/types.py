"""Shared types for correction checks."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Violation:
    rule_id: str
    path: str
    line: int | None
    message: str
    root_cause: str
    fix: str
