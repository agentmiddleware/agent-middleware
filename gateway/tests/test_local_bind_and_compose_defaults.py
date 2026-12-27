"""Pin local bind and compose defaults for SEL-1012 / SWEEP-003.

Local examples must fail closed: loopback host in `.env.example`, loopback
published ports in Compose, and DEBUG opt-in rather than forced true.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_EXAMPLE = ROOT / ".env.example"
COMPOSE = ROOT / "docker-compose.yml"


def _uncommented_assignments(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def test_env_example_binds_loopback_and_keeps_debug_off() -> None:
    assignments = _uncommented_assignments(ENV_EXAMPLE)
    assert assignments.get("HOST") == "127.0.0.1", (
        ".env.example must default HOST to 127.0.0.1; override to 0.0.0.0 "
        "only inside containers or behind a reverse proxy"
    )
    assert assignments.get("HOST") != "0.0.0.0"
    assert assignments.get("DEBUG") == "false"


def test_compose_publishes_loopback_and_does_not_force_debug() -> None:
    compose = COMPOSE.read_text(encoding="utf-8")
    assert '"127.0.0.1:8000:8000"' in compose, (
        "docker-compose.yml must publish the host port on loopback only"
    )
    assert '"8000:8000"' not in compose
    assert "0.0.0.0:8000:8000" not in compose
    env_lines = [
        line.strip()
        for line in compose.splitlines()
        if line.strip().startswith("- DEBUG=")
    ]
    assert env_lines == ["- DEBUG=${DEBUG:-false}"], (
        "docker-compose.yml must not hardcode DEBUG=true; use DEBUG=${DEBUG:-false}"
    )
