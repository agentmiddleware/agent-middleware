# Release the Python SDK

The [Python SDK workflow](../../.github/workflows/release-python.yml) builds
the source distribution and wheel for a `python-v*` tag or a manual run.
The version in `sdk/python/pyproject.toml` must match the tag suffix or
manual input, both artifact names and both installed imports.

Before uploading, the workflow installs each distribution in its own
fresh environment and runs the release checkout's complete SDK suite against
each installation. This includes the signed timestamp, permit forwarding,
catalog discovery, padded keys, UTF-8 retry keys and the ASCII-only MCP
serving bridge. Missing required cases, skipped tests and deselected tests
fail verification. The workflow also runs the shared verifier
vectors against the wheel and tests the unpacked archive outside the checkout.

To check one artifact locally, install it with the `verify,mcp` extras,
pytest and pytest-asyncio in a fresh Python 3.12 environment. Run from the
repository root using that environment's interpreter.

```bash
python -I .github/scripts/verify_installed_sdk.py
python -I verifier/check_vectors.py
```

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

The read-only `verify-published` job installs the exact public wheel from
PyPI in a new environment with caching disabled and repeats the installed
SDK suite and shared vectors. It retries installation while the index
updates. If verification fails, investigate the existing release before
announcing it. Rerun only the verification job for an indexing delay.
A failure here does not undo publication.

Update the published version and release link in the gateway discovery
manifest, its tests and `gateway/static/llm.txt` only after the public
wheel passes these checks.
