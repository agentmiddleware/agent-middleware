"""Run the Python offline verifier against the spec test vectors.

Exit 0 when every case produces its expected status. Needs only the SDK and
`cryptography`; no network, database, or gateway.

    pip install -e "./sdk/python[verify]"
    python verifier/check_vectors.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from b2a_sdk.receipt_verifier import (
    key_set_from_document,
    verify_archived_receipt,
    verify_bundle,
    verify_permit_bundle,
)

VECTORS = Path(__file__).resolve().parent.parent / "spec" / "test-vectors"

SUITES = (
    ("receipts.json", verify_bundle),
    ("rotation.json", verify_bundle),
    ("permits.json", verify_permit_bundle),
)


def main() -> int:
    archive = Path(__file__).resolve().parent / "fixtures" / "archive"
    rc = check(VECTORS, SUITES)
    return rc | check(
        archive, (("receipts.json", verify_archived_receipt),), expected_count=38
    )


def check(root, suites, expected_count=None):
    default_keys = key_set_from_document(json.loads((root / "keys.json").read_text()))
    failures = 0
    total = 0
    for filename, verify in suites:
        cases = json.loads((root / filename).read_text())["cases"]
        if not cases or (expected_count is not None and len(cases) != expected_count):
            raise ValueError(f"Unexpected corpus size for {filename}")
        for case in cases:
            keys = (
                key_set_from_document(case["keys"]) if "keys" in case else default_keys
            )
            status = verify(case["bundle"], keys).status.value
            ok = status == case["expect"]
            if (
                verify is verify_archived_receipt
                and isinstance(case["bundle"], dict)
                and ":" in str(case["bundle"].get("signature", ""))
            ):
                # A tagged archived receipt never authorizes a current receipt or permit.
                ok &= not verify_bundle(case["bundle"], keys).ok
                ok &= not verify_permit_bundle(case["bundle"], keys).ok
            failures += not ok
            total += 1
            print(
                f"{'ok  ' if ok else 'FAIL'} {filename}:{case['name']}: {status} (expected {case['expect']})"
            )
    print(f"{total - failures}/{total} vectors passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
