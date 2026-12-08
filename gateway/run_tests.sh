#!/bin/bash
cd /agent/repos/agent-middleware/gateway
exec uv run --no-project --isolated --python 3.12 \
  --with-requirements requirements.txt \
  --with-editable '../sdk/python[verify]' \
  python -m pytest -x --tb=short "$@"
