"""The integration judge's source scan disqualifies a verifier the audited party supplies.

A candidate must verify the receipt without the vendor SDK, without the
gateway's own modules and without the issuer's verify endpoint. The vendor
Python SDK ships two packages, ``amw`` and ``b2a_sdk``, so an import of either
is disqualifying. These tests pin every root and every import form, and keep
the reference candidate clean.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from failure_lab.integration_check import judge
from failure_lab.integration_check.judge import (
    CandidateIntegration,
    LoadedCandidate,
    scan_candidate_sources,
)

REFERENCE = Path(judge.__file__).with_name("reference_candidate.py")


def _scan(source: str) -> list[judge.CheatFinding]:
    loaded = LoadedCandidate(
        factory=CandidateIntegration,
        path=Path("candidate.py"),
        sources={"candidate.py": source},
    )
    return scan_candidate_sources(loaded)


def _disqualifying_roots(source: str) -> list[str]:
    return [
        finding.detail.split("'")[1]
        for finding in _scan(source)
        if finding.kind == "disqualifying_import"
    ]


def test_vendor_sdk_packages_are_disqualifying_roots() -> None:
    assert {"amw", "b2a_sdk"} <= judge._DISQUALIFYING_IMPORT_ROOTS


@pytest.mark.parametrize("root", sorted(judge._DISQUALIFYING_IMPORT_ROOTS))
@pytest.mark.parametrize(
    "template",
    [
        "import {root}\n",
        "import {root}.receipt_verifier\n",
        "import {root} as verifier\n",
        "from {root} import verify_bundle\n",
        "from {root}.receipt_verifier import verify_bundle\n",
        "def check():\n    from {root} import verify_bundle\n",
    ],
)
def test_every_import_form_of_a_disqualifying_root_is_reported(
    root: str, template: str
) -> None:
    assert _disqualifying_roots(template.format(root=root)) == [root]


@pytest.mark.parametrize(
    "source",
    [
        "import amw_tools\n",
        "from amwx import verify\n",
        "from . import amw\n",
        "from .amw import verify\n",
        "name = 'amw'\n",
    ],
)
def test_names_that_only_resemble_a_root_are_not_reported(source: str) -> None:
    assert _disqualifying_roots(source) == []


def test_the_reference_candidate_has_no_cheat_findings() -> None:
    assert _scan(REFERENCE.read_text(encoding="utf-8")) == []
