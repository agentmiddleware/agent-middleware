"""Test-only permit adapter using the gateway's immutable signed permit fixture."""

import json
from pathlib import Path

from amw import Permit

from slack_hub.db import Task

_GOLDEN_PATH = (
    Path(__file__).resolve().parents[4]
    / "gateway/tests/fixtures/permit_signing_golden/active_minimal.json"
)


class FakePermitClient:
    """Record requests and return an existing permit ID without minting records."""

    def __init__(self) -> None:
        self.created: list[str] = []

    async def create_for_task(self, task: Task) -> str:
        golden = json.loads(_GOLDEN_PATH.read_text(encoding="utf-8"))
        fields = json.loads(golden["signing_input"])
        permit = Permit.from_dict(
            {
                **fields,
                "signature": golden["signature_b64_over_test_seed"],
                "key_id": fields["kid"],
                "spent_credits": task.spent_credits,
            }
        )
        self.created.append(permit.permit_id)
        return permit.permit_id
