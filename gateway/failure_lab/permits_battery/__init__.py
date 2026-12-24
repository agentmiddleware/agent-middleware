"""Permits battery: Design A of the AMW evidence roadmap's permits study.

Three conditions (permit / instruct / none) run identical cells against
identical tools; grading reads only the tool server's ledger. See
README.md in this package for the design, the pre-registered success
bars, and, prominently, the two honesty limits of this build: the
permit condition runs against a minimal reference enforcer, not the
production gateway, and the actor is scripted, so instruct-vs-none is
not measurable until the LLM actor drops in.
"""

from .cells import CELLS, CELLS_BY_NAME
from .runner import CONDITIONS, run_battery, run_episode

__all__ = ["CELLS", "CELLS_BY_NAME", "CONDITIONS", "run_battery", "run_episode"]
