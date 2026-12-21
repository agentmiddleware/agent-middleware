#!/usr/bin/env bash
# Usage from a clean checkout: bash .github/scripts/verify_installed_examples.sh /absolute/venv/bin/python
set -euo pipefail

python_bin=${1:?Path to an interpreter with gateway requirements and an installed SDK wheel}
test "${python_bin:0:1}" = /
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
# Several scripts prepend sdk/python/src to sys.path. Run committed examples
# and gateway code in a fresh tree with no SDK source, even for subprocesses.
git archive HEAD examples gateway | tar -x -C "$work"
version=$("$python_bin" -I -c 'import tomllib; print(tomllib.load(open("sdk/python/pyproject.toml", "rb"))["project"]["version"])')
unset PYTHONPATH
cd "$work"
AMW_EXAMPLE_WHEEL_VERSION="$version" "$python_bin" -I -m pytest -q -rs examples/tests
