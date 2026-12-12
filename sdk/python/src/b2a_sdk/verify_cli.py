"""Command-line offline verification of a trust-plane receipt.

Usage::

    b2a-verify-receipt --bundle receipt.json --keys trust-keys.json
    b2a-verify-receipt --bundle receipt.json --issuer https://api.example.com

With ``--issuer`` the key set is fetched from that origin's published
``/.well-known/trust-keys.json``; that fetch needs no credential. Pass
``--keys`` instead to verify with a key set you already hold, with no network
access at all.

Exit codes are meant to be branched on:

===  ==========================================================
0    signature verified
1    well-formed bundle that does not hold together — treat as
     tampered (failed signature, or a signature that verified over
     bytes contradicting the envelope around them)
2    could not determine (unknown key, malformed input, bad usage)
===  ==========================================================

The 1/2 split matters: a script that treats "I could not reach the key
server" the same as "this receipt is forged" will eventually raise a fraud
alarm during an outage.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .receipt_verifier import (
    VerificationError,
    key_set_from_document,
    verify_bundle,
)

EXIT_VERIFIED = 0
EXIT_INVALID = 1
EXIT_UNDETERMINED = 2

_KEYS_PATH = "/.well-known/trust-keys.json"


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate JSON field")
    return value


def _read_json(path: str, *, strict: bool = False) -> Any:
    options: dict[str, Any] = {"object_pairs_hook": _unique_keys} if strict else {}
    if path == "-":
        return json.load(sys.stdin, **options)
    with open(path, encoding="utf-8") as handle:
        return json.load(handle, **options)


def _issuer_key_url(issuer: str) -> str:
    """Fetch keys from the issuer's origin, never from userinfo or a path."""
    if not isinstance(issuer, str):
        raise VerificationError("issuer must be an http or https origin")
    text = issuer.strip()
    if not text or any(char.isspace() or ord(char) == 127 for char in text):
        raise VerificationError("issuer must be an http or https origin")
    try:
        parsed = urlsplit(text)
        host = parsed.hostname
        port = parsed.port
        userinfo = parsed.username is not None or parsed.password is not None
    except ValueError as exc:
        raise VerificationError("issuer must be an http or https origin") from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not host
        or userinfo
        or parsed.query
        or parsed.fragment
    ):
        raise VerificationError(
            "issuer must be an http or https origin with no userinfo, query, or fragment"
        )
    if ":" in host:
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    return f"{parsed.scheme}://{netloc}{_KEYS_PATH}"


def _fetch_key_document(issuer: str, timeout: float) -> Any:
    try:
        import httpx
    except ImportError as exc:  # httpx is only needed for the --issuer fetch
        raise VerificationError(
            "Fetching a key set requires httpx; pass --keys to verify offline."
        ) from exc
    url = _issuer_key_url(issuer)
    response = httpx.get(url, timeout=timeout, follow_redirects=False)
    response.raise_for_status()
    return response.json()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="b2a-verify-receipt",
        description=(
            "Verify a portable trust-plane receipt offline with no account or "
            "live issuer callback. Issuer authenticity requires a public key "
            "obtained through a trusted channel."
        ),
    )
    parser.add_argument(
        "--bundle",
        required=True,
        help="Path to the portable receipt bundle JSON, or '-' for stdin.",
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--keys",
        help=(
            "Path to a trust-keys.json document held locally (fully offline). "
            "The verifier treats this supplied key set as trusted input."
        ),
    )
    source.add_argument(
        "--issuer",
        help="Origin to fetch /.well-known/trust-keys.json from, e.g. https://api.example.com",
    )
    parser.add_argument(
        "--expect-issuer",
        help=(
            "Require the bundle's unsigned issuer label to equal this origin. "
            "This is a consistency guard, not issuer authentication."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Key fetch timeout in seconds (default: 10).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the result as JSON instead of human-readable text.",
    )
    log = parser.add_argument_group("wallet transparency")
    log.add_argument(
        "--log",
        action="store_true",
        help="Verify a complete ten-minute log export supplied as --bundle.",
    )
    log.add_argument("--wallet", help="Expected wallet ID.")
    log.add_argument(
        "--until", type=int, help="Expected exclusive UTC end for an array of batches."
    )
    log.add_argument("--period", type=int, help="Expected UTC batch start, in Unix seconds.")
    log.add_argument(
        "--previous", help="Expected SHA-256 digest of the previous checkpoint signing input."
    )
    log.add_argument(
        "--witness-key",
        help="Local file with an independently pinned raw Ed25519 public key in base64.",
    )
    log.add_argument("--tsa-ca", help="Pinned timestamp authority CA file in PEM format.")
    assertion = log.add_mutually_exclusive_group()
    assertion.add_argument(
        "--include-receipt", help="Verify and locate this portable receipt JSON."
    )
    assertion.add_argument("--absent-receipt-id", help="Check receipt ID absence from this batch.")
    assertion.add_argument("--absent-action", help="Check request hash absence from this batch.")
    return parser


def _verify_log(args: argparse.Namespace, proof: Any, keys: Any) -> int:
    from .transparency import IncompleteProofError, verify_transparency

    try:
        witness_key = base64.b64decode(Path(args.witness_key).read_bytes().strip(), validate=True)
        receipt = _read_json(args.include_receipt, strict=True) if args.include_receipt else None
        if args.include_receipt is not None and not isinstance(receipt, dict):
            raise ValueError("expected a portable receipt")
    except (OSError, ValueError, RecursionError) as exc:
        print(f"could not read log inputs: {exc}", file=sys.stderr)
        return EXIT_UNDETERMINED

    try:
        claims = verify_transparency(
            proof,
            keys,
            wallet_id=args.wallet,
            period=args.period,
            until=args.until,
            witness_key=witness_key,
            tsa_ca=args.tsa_ca,
            previous=args.previous,
            receipt=receipt,
            absent_receipt_id=args.absent_receipt_id,
            absent_action=args.absent_action,
        )
    except (ValueError, IncompleteProofError) as exc:
        status = "invalid" if isinstance(exc, ValueError) else "undetermined"
        if args.json:
            print(json.dumps({"status": status, "ok": False, "reason": str(exc)}))
        else:
            print(f"{status.upper()}  {exc}", file=sys.stderr)
        return EXIT_INVALID if status == "invalid" else EXIT_UNDETERMINED
    assertion = "complete batch"
    if receipt is not None:
        assertion = "receipt included"
    if args.absent_action is not None or args.absent_receipt_id is not None:
        assertion = "absent from batch"
    if args.json:
        print(
            json.dumps({"status": "verified", "ok": True, "assertion": assertion, "claims": claims})
        )
    else:
        print(
            f"VERIFIED  {assertion}  wallet={args.wallet}  start={args.period}  end={claims['end']}"
        )
    return EXIT_VERIFIED


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    log_inputs = (args.wallet, args.period, args.witness_key, args.tsa_ca)
    if args.log:
        if any(value is None for value in log_inputs) or not args.keys or args.expect_issuer:
            parser.error(
                "--log requires --keys, --wallet, --period, --witness-key and --tsa-ca without --expect-issuer"
            )
    elif any(
        value is not None
        for value in (
            *log_inputs,
            args.until,
            args.previous,
            args.include_receipt,
            args.absent_action,
            args.absent_receipt_id,
        )
    ):
        parser.error("wallet transparency options require --log")

    try:
        bundle = _read_json(args.bundle, strict=True) if args.log else _read_json(args.bundle)
    except (OSError, ValueError, RecursionError) as exc:
        # ValueError covers both json.JSONDecodeError and UnicodeDecodeError
        # (e.g. a UTF-16 bundle from a PowerShell redirect): undecodable or
        # malformed input is "could not determine", never "tampered".
        print(f"could not read bundle: {exc}", file=sys.stderr)
        return EXIT_UNDETERMINED

    try:
        if args.keys:
            key_document = _read_json(args.keys, strict=True) if args.log else _read_json(args.keys)
        else:
            key_document = _fetch_key_document(args.issuer, args.timeout)
        key_set = key_set_from_document(key_document)
    except VerificationError as exc:
        print(f"could not load key set: {exc}", file=sys.stderr)
        return EXIT_UNDETERMINED
    except Exception as exc:
        print(f"could not load key set: {exc}", file=sys.stderr)
        return EXIT_UNDETERMINED

    if args.log:
        return _verify_log(args, bundle, key_set)

    try:
        result = verify_bundle(
            bundle,
            key_set,
            expected_issuer=args.expect_issuer,
        )
    except VerificationError as exc:
        print(f"verification could not run: {exc}", file=sys.stderr)
        return EXIT_UNDETERMINED

    if args.json:
        print(
            json.dumps(
                {
                    "status": result.status.value,
                    "ok": result.ok,
                    "reason": result.reason,
                    "receipt_id": result.receipt_id,
                    "key_id": result.key_id,
                    "claims": result.claims,
                },
                indent=2,
                sort_keys=True,
            )
        )
    elif result.ok:
        claims = result.claims
        print(f"VERIFIED  {result.receipt_id}")
        print(f"  signed by   {result.key_id}")
        print(f"  permit      {claims.get('permit_id')}")
        print(f"  tool        {claims.get('tool')}")
        print(f"  outcome     {claims.get('outcome')}")
        reason_code = claims.get("reason_code")
        if reason_code:
            print(f"  reason      {reason_code}")
        print(
            "  credits     "
            f"{claims.get('credits_charged')} charged "
            f"of {claims.get('credits_authorized')} authorized"
        )
        print(f"  at          {claims.get('created_at')}")
    else:
        print(f"{result.status.value.upper()}  {result.reason}", file=sys.stderr)

    if result.ok:
        return EXIT_VERIFIED
    if result.is_rejected:
        # MISMATCH belongs here, not in EXIT_UNDETERMINED. It is a determined
        # rejection -- the signature verified and the signed bytes then
        # contradicted the envelope -- which is exactly the relabelling attack
        # this tool exists to catch. Routing it to "could not determine" told
        # a branching script to treat a caught forgery as an outage.
        return EXIT_INVALID
    return EXIT_UNDETERMINED


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
