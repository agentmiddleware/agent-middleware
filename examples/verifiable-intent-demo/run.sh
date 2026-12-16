#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
exec uv run --no-project --isolated --python 3.12 \
  --with-requirements gateway/requirements.txt \
  --with-editable './sdk/python[verify]' \
  python examples/verifiable-intent-demo/demo.py
