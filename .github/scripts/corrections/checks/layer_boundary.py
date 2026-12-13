"""Warn when lower layers import HTTP routers.

Audit (FR8): gateway layers are roughly
  routers -> services/core/middleware/schemas
  services -> db/core/schemas
  db -> (models only)

services/ and db/ must not import app.routers. Tests may import routers.
integrations/ and sdk/ are separate packages and are not covered here.
"""

from __future__ import annotations

import ast
from pathlib import Path

from .types import Violation

RULE_ID = "amw-layer-boundary"
ROOT_CAUSE = (
    "A lower layer imported app.routers, which inverts the gateway dependency "
    "direction (routers may call services; services and db must not call routers)."
)
FIX = (
    "Move the shared symbol into app.services, app.core, or app.schemas, and "
    "import it from there. Do not import routers from services or db."
)

FORBIDDEN_IMPORTERS = (
    "gateway/app/services",
    "gateway/app/db",
)
FORBIDDEN_MODULE_PREFIX = "app.routers"


def _package_parts_for_file(rel: str) -> list[str] | None:
    """Map gateway/app/services/foo.py -> ['app', 'services']."""
    path = Path(rel)
    if path.parts[:1] != ("gateway",) or len(path.parts) < 3:
        return None
    # Drop gateway/ prefix and the module filename.
    return list(path.with_suffix("").parts[1:-1])


def _resolve_from_import(rel: str, module: str | None, level: int) -> str | None:
    """Resolve ImportFrom to an absolute module path (PEP 328)."""
    if level == 0:
        return module
    pkg_parts = _package_parts_for_file(rel)
    if pkg_parts is None:
        return module
    # level 1 = current package; level 2 = parent; etc.
    up = level - 1
    if up > len(pkg_parts):
        parent: list[str] = []
    else:
        parent = pkg_parts[: len(pkg_parts) - up]
    if module:
        return ".".join([*parent, *module.split(".")])
    return ".".join(parent) if parent else None


def _is_forbidden_import(module: str | None, name: str | None = None) -> bool:
    if module and (
        module == FORBIDDEN_MODULE_PREFIX
        or module.startswith(FORBIDDEN_MODULE_PREFIX + ".")
    ):
        return True
    if module is None and name == "routers":
        # from app import routers
        return True
    return bool(module == "app" and name == "routers")


def _file_violations(path: Path, rel: str) -> list[Violation]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except (SyntaxError, UnicodeDecodeError):
        return []
    found: list[Violation] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_import(alias.name):
                    found.append(
                        Violation(
                            rule_id=RULE_ID,
                            path=rel,
                            line=getattr(node, "lineno", None),
                            message=f"{rel}:{node.lineno}: import {alias.name}",
                            root_cause=ROOT_CAUSE,
                            fix=FIX,
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            resolved = _resolve_from_import(rel, node.module, node.level)
            if resolved and _is_forbidden_import(resolved):
                found.append(
                    Violation(
                        rule_id=RULE_ID,
                        path=rel,
                        line=getattr(node, "lineno", None),
                        message=f"{rel}:{node.lineno}: from {resolved} import ...",
                        root_cause=ROOT_CAUSE,
                        fix=FIX,
                    )
                )
                continue
            for alias in node.names:
                if _is_forbidden_import(resolved, alias.name):
                    found.append(
                        Violation(
                            rule_id=RULE_ID,
                            path=rel,
                            line=getattr(node, "lineno", None),
                            message=(
                                f"{rel}:{node.lineno}: from {resolved or '...'} "
                                f"import {alias.name}"
                            ),
                            root_cause=ROOT_CAUSE,
                            fix=FIX,
                        )
                    )
    return found


def find_violations(repo_root: Path) -> list[Violation]:
    violations: list[Violation] = []
    for rel_root in FORBIDDEN_IMPORTERS:
        root = repo_root / rel_root
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            rel = path.relative_to(repo_root).as_posix()
            violations.extend(_file_violations(path, rel))
    return violations
