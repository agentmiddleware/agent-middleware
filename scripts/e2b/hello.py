# /// script
# requires-python = ">=3.11"
# dependencies = ["e2b>=2.56,<3", "python-dotenv>=1.2.4,<2"]
# ///
"""Run with uv run scripts/e2b/hello.py from the AMW repository root."""

import os
from pathlib import Path

from dotenv import load_dotenv
from e2b import AuthenticationException, Sandbox, SandboxException


def main() -> None:
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", override=False)
    key = os.getenv("E2B_API_KEY", "")
    if not key.startswith("e2b_") or len(key) <= 4 or not key.isprintable():
        raise SystemExit("Set E2B_API_KEY to the e2b_ secret in your shell or .env.")

    # Leave the new sandbox running until E2B's default timeout.
    try:
        sandbox = Sandbox.create()
        print(f"Sandbox ID = {sandbox.sandbox_id}", flush=True)
        result = sandbox.commands.run('echo "Hello from E2B"')
    except AuthenticationException:
        raise SystemExit("E2B rejected the key. Check the secret.") from None
    except (SandboxException, OSError, ValueError) as exc:
        raise SystemExit(f"E2B request failed ({type(exc).__name__}).") from None

    print(result.stdout, end="")
    print(f"Exit code = {result.exit_code}")
    if result.stdout.rstrip("\r\n") != "Hello from E2B" or result.exit_code != 0:
        raise SystemExit("Unexpected sandbox result.")


if __name__ == "__main__":
    main()
