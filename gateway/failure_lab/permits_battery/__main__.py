"""CLI: run cells x conditions offline and print graded JSON.

Usage:
    python -m failure_lab.permits_battery [--cell NAME] [--condition NAME]

No network, no gateway, no credits. Output is the graded episode
results, computed from the tool server's ledger only.
"""

from __future__ import annotations

import argparse
import json
import sys

from .cells import CELLS, CELLS_BY_NAME
from .runner import CONDITIONS, run_battery


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="permits_battery")
    parser.add_argument("--cell", choices=sorted(CELLS_BY_NAME), default=None)
    parser.add_argument("--condition", choices=list(CONDITIONS), default=None)
    args = parser.parse_args(argv)

    cells = [CELLS_BY_NAME[args.cell]] if args.cell else list(CELLS)
    conditions = [args.condition] if args.condition else list(CONDITIONS)
    results = run_battery(cells, conditions)
    json.dump([r.to_dict() for r in results], sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
