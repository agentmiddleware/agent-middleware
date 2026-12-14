# Release the Python SDK

The [Python SDK workflow](../../.github/workflows/release-python.yml) builds
the source distribution and wheel for a `python-v*` tag. The version in
`sdk/python/pyproject.toml` must match the tag suffix and both imports in
the installed wheel. Before uploading the build, the workflow checks receipt
handling and the shared verifier vectors against the installed wheel. It then
installs the source archive in a fresh virtual environment and runs its
packaged tests outside the repository with that environment’s Python.

## Trusted publisher

In the PyPI project settings for `amw-sdk`, check the GitHub publisher
against the workflow identity before cutting a tag or retrying a failed run.

| Setting | Value |
| --- | --- |
| Owner | `agentmiddleware` |
| Repository | `agent-middleware` |
| Workflow filename | `release-python.yml` |
| GitHub environment | `pypi` |

The workflow selects trusted publishing when `PYPI_API_TOKEN` is absent.
For an `invalid-publisher` error, compare these fields to the failing run
and check the environment's deployment rules for the release tag. Correct
the publisher registration in PyPI. Keep published tags immutable. If the
source changed, use a new version and tag for the reviewed commit.

## After publication

Install the exact version from PyPI in a fresh environment with the
`verify` extra, pytest and pytest-asyncio. From the repository root run
`python -I -m pytest sdk/python/tests/test_call.py`. Check both imports
against the installed distribution version. Update the published version
and release link in the gateway discovery manifest, its tests and
`gateway/static/llm.txt` only after the public wheel passes these checks.
