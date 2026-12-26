"""Pytest wrapper for the v2 conformance harness.

The real work lives in run_conformance_v2.py (a standalone script, so it
can run without pytest). This wrapper runs it in-process, once, in a
single event loop. Run it with the gateway's dependencies, from
anywhere:

  uv run --directory <gateway> --no-project --isolated --python 3.12 \
    --with-requirements requirements.txt --with pytest \
    --with-editable '../sdk/python[verify]' \
    python -m pytest <this file> -q
"""

import asyncio
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "run_conformance_v2",
    Path(__file__).resolve().parent / "run_conformance_v2.py",
)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def test_gateway_matches_lean_v2_model():
    assert asyncio.run(mod.main()) == 0
