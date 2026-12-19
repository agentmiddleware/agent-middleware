"""Offline verification of one closed, witnessed AMW wallet-log interval.

Trust roots and the wallet and interval to check come from the verifier, never
from the party supplying the proof. Absence is only a statement about this log.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .receipt_verifier import (
    VerificationError,
    VerificationKey,
    canonical_json,
    verify_bundle,
    verify_ed25519,
)

BATCH_SECONDS = 600
VERSION = "amw-transparency-v1"
_DIGEST = re.compile("[a-f0-9]{64}")
_WITNESS_PREFIX = b"amw-witness-v1\x00"


class IncompleteProofError(Exception):
    """Insufficient independent evidence to draw a conclusion."""


def _decode(value: str) -> bytes:
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, TypeError) as exc:
        raise ValueError("invalid base64") from exc
    if base64.b64encode(raw).decode() != value:
        raise ValueError("noncanonical base64")
    return raw


def _digest(value: bytes) -> bytes:
    return hashlib.sha256(value).digest()


def merkle_root(leaves: list[dict[str, Any]]) -> str:
    """RFC 6962 hashing, with domain-separated leaves and internal nodes."""
    layer = [_digest(b"\x00" + canonical_json(leaf).encode()) for leaf in leaves]
    while len(layer) > 1:
        parents = [_digest(b"\x01" + layer[i] + layer[i + 1]) for i in range(0, len(layer) - 1, 2)]
        if len(layer) % 2:
            parents.append(layer[-1])
        layer = parents
    return (layer[0] if layer else _digest(b"")).hex()


def witness_message(signing_input: str, signature: str) -> bytes:
    """The independent signer countersigns the exact AMW-signed checkpoint."""
    return _WITNESS_PREFIX + _digest(signing_input.encode()) + _decode(signature)


def _attime_unsupported(stderr: bytes) -> bool:
    """True when the openssl build rejects -attime itself, not the response.

    A build without the option (LibreSSL) prints an unknown-option error that
    names ``-attime``, often with usage text. A genuine verification failure
    reports verification errors instead. Generic usage dumps that never mention
    ``-attime`` are not treated as an unsupported-flag signal.
    """
    text = stderr.lower()
    if b"-attime" not in text:
        return False
    return b"unknown option" in text or b"usage:" in text


def _read_tlv(buf: bytes, pos: int) -> tuple[int, int, int]:
    """One DER TLV header: (tag, content offset, content length)."""
    tag = buf[pos]
    if tag & 0x1F == 0x1F:
        raise ValueError("multi-byte tag")
    pos += 1
    first = buf[pos]
    pos += 1
    if first & 0x80:
        count = first & 0x7F
        if count == 0 or count > 2:
            raise ValueError("unsupported length form")
        length = int.from_bytes(buf[pos : pos + count], "big")
        pos += count
    else:
        length = first
    return tag, pos, length


def _tlv_children(buf: bytes, start: int, length: int) -> list[tuple[int, int, int]]:
    children = []
    pos, end = start, start + length
    while pos < end:
        tag, content, size = _read_tlv(buf, pos)
        children.append((tag, content, size))
        pos = content + size
    if pos != end:
        raise ValueError("length mismatch")
    return children


def _asn1_time(tag: int, raw: bytes) -> datetime:
    text = raw.decode("ascii")
    if tag == 0x17:  # UTCTime, YYMMDDHHMMSSZ
        short_year = int(text[:2])
        year = 2000 + short_year if short_year < 50 else 1900 + short_year
        rest = text[2:]
    elif tag == 0x18:  # GeneralizedTime, YYYYMMDDHHMMSSZ
        year = int(text[:4])
        rest = text[4:]
    else:
        raise ValueError("not a time")
    rest = rest.rstrip("Z").split(".")[0].split("+")[0].split("-")[0]
    month, day, hour, minute, second = (int(rest[i : i + 2]) for i in range(0, 10, 2))
    return datetime(year, month, day, hour, minute, second, tzinfo=timezone.utc)


def _x509_certificate_window_at(
    der: bytes, cert_start: int, cert_length: int
) -> tuple[datetime, datetime] | None:
    """Validity window of one Certificate SEQUENCE content, or None if unparseable."""
    try:
        tbs_tag, tbs_start, tbs_length = _tlv_children(der, cert_start, cert_length)[0]
        if tbs_tag != 0x30:
            return None
        fields = _tlv_children(der, tbs_start, tbs_length)
        index = 1 if fields[0][0] == 0xA0 else 0  # skip explicit version
        validity_tag, validity_start, validity_length = fields[index + 3]
        if validity_tag != 0x30:
            return None
        times = _tlv_children(der, validity_start, validity_length)
        if len(times) != 2:
            return None
        return (
            _asn1_time(times[0][0], der[times[0][1] : times[0][1] + times[0][2]]),
            _asn1_time(times[1][0], der[times[1][1] : times[1][1] + times[1][2]]),
        )
    except (IndexError, ValueError, OverflowError):
        return None


def _x509_certificate_window(der: bytes) -> tuple[datetime, datetime] | None:
    """Validity window of one X.509 certificate DER, or None if unparseable."""
    try:
        tag, start, length = _read_tlv(der, 0)
        if tag != 0x30:
            return None
        return _x509_certificate_window_at(der, start, length)
    except (IndexError, ValueError, OverflowError):
        return None


_PEM_CERT = re.compile(
    rb"-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END CERTIFICATE-----"
)


def _ca_file_windows(ca_file: str) -> list[tuple[datetime, datetime]] | None:
    """Validity windows of certificates in the pinned timestamp CA file.

    Accepts PEM (one or more CERTIFICATE blocks) or a single DER certificate.
    Returns None when no parseable certificate is present, so callers fail closed.
    """
    try:
        raw = Path(ca_file).read_bytes()
    except OSError:
        return None
    windows: list[tuple[datetime, datetime]] = []
    if b"-----BEGIN CERTIFICATE-----" in raw:
        for match in _PEM_CERT.finditer(raw):
            try:
                der = base64.b64decode(re.sub(rb"\s+", b"", match.group(1)), validate=True)
            except (binascii.Error, ValueError):
                continue
            window = _x509_certificate_window(der)
            if window is not None:
                windows.append(window)
    else:
        window = _x509_certificate_window(raw)
        if window is not None:
            windows.append(window)
    return windows or None


def _certificate_windows(der: bytes) -> list[tuple[datetime, datetime]] | None:
    """Validity windows of the certificates embedded in a timestamp response.

    Walks only the DER structure of the TimeStampResp token; it extracts
    dates and never interprets signatures, which openssl verifies. Returns
    None when the structure is not exactly what an RFC 3161 response with an
    embedded signer certificate must look like, so callers fail closed.
    """
    try:
        tag, start, length = _read_tlv(der, 0)
        if tag != 0x30:
            return None
        parts = _tlv_children(der, start, length)
        if len(parts) < 2 or parts[1][0] != 0x30:
            return None
        content_info = _tlv_children(der, parts[1][1], parts[1][2])
        if len(content_info) < 2 or content_info[1][0] != 0xA0:
            return None
        _, explicit_start, explicit_length = content_info[1]
        tag, start, length = _read_tlv(der, explicit_start)
        if tag != 0x30 or start + length > explicit_start + explicit_length:
            return None
        signed_data = _tlv_children(der, start, length)
        cert_set = next((part for part in signed_data if part[0] == 0xA0), None)
        if cert_set is None:
            return None
        windows = []
        for cert_tag, cert_start, cert_length in _tlv_children(der, cert_set[1], cert_set[2]):
            if cert_tag != 0x30:
                continue
            window = _x509_certificate_window_at(der, cert_start, cert_length)
            if window is None:
                return None
            windows.append(window)
        return windows or None
    except (IndexError, ValueError, OverflowError):
        return None


def _timestamp(response: str, imprint: str, ca_file: str, period_end: int) -> None:
    if not ca_file or not Path(ca_file).is_file():
        raise IncompleteProofError("missing pinned timestamp CA file")
    if not isinstance(response, str) or len(response) > 131072:
        raise ValueError("timestamp too large")
    der = _decode(response)

    def openssl_result(*options: str) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                ["openssl", "ts", *options, "-in", str(response_path)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise IncompleteProofError("OpenSSL timestamp verifier unavailable") from exc

    def openssl(*options: str) -> bytes:
        result = openssl_result(*options)
        if result.returncode:
            raise ValueError("RFC 3161 verification failed")
        return result.stdout

    try:
        with tempfile.TemporaryDirectory() as temp:
            response_path = Path(temp) / "response.tsr"
            response_path.write_bytes(der)
            openssl("-verify", "-digest", imprint, "-CAfile", ca_file)
            if openssl("-reply") != der:
                raise ValueError("trailing or noncanonical RFC 3161 data")
            info = openssl("-reply", "-text")
            if re.findall(rb"^Hash Algorithm: (.+)$", info, re.M) != [b"sha256"]:
                raise ValueError("timestamp must use SHA-256")
            stamps = re.findall(rb"^Time stamp: (.+) GMT$", info, re.M)
            if len(stamps) != 1:
                raise ValueError("invalid timestamp time")
            when = re.sub(r"\.\d+ ", " ", stamps[0].decode("ascii"))
            issued = datetime.strptime(when, "%b %d %H:%M:%S %Y").replace(tzinfo=timezone.utc)
            if issued.timestamp() < period_end or issued > datetime.now(timezone.utc):
                raise ValueError("timestamp outside permitted window")
            # The signer must also have been trusted when this response was issued.
            attime = openssl_result(
                "-verify",
                "-digest",
                imprint,
                "-CAfile",
                ca_file,
                "-attime",
                str(int(issued.timestamp())),
            )
            if attime.returncode:
                if not _attime_unsupported(attime.stderr):
                    raise ValueError("RFC 3161 verification failed")
                # LibreSSL (stock macOS openssl) has no -attime. Fall back to
                # checking the validity windows of the certificates embedded
                # in the response and of the pinned ca_file against the
                # authenticated issuance time. Signature and chain verification
                # above still come from openssl; this only replaces the
                # at-time validity check that -attime would have performed.
                windows = _certificate_windows(der)
                if windows is None:
                    raise IncompleteProofError("OpenSSL timestamp verifier unavailable")
                ca_windows = _ca_file_windows(ca_file)
                if ca_windows is None:
                    raise IncompleteProofError("OpenSSL timestamp verifier unavailable")
                if any(not start <= issued <= end for start, end in (*windows, *ca_windows)):
                    raise ValueError("RFC 3161 verification failed")
    except OSError as exc:
        raise IncompleteProofError("cannot stage timestamp for OpenSSL") from exc


def _checkpoint(
    proof: dict[str, Any],
    keys: dict[str, bytes | VerificationKey],
    wallet_id: str,
    period: int,
    previous: str | None,
) -> dict[str, Any]:
    if not isinstance(proof, dict) or set(proof) - {
        "signing_input",
        "signature",
        "witness_signature",
        "timestamp_response",
        "leaves",
    }:
        raise ValueError("unexpected proof fields")
    raw = proof["signing_input"]
    claims = json.loads(raw)
    if not isinstance(claims, dict) or canonical_json(claims) != raw:
        raise ValueError("noncanonical checkpoint")
    if claims["version"] != VERSION or claims["alg"] != "Ed25519":
        raise ValueError("unsupported checkpoint")
    signer = keys.get(claims["kid"])
    if not isinstance(signer, bytes):
        raise IncompleteProofError("unknown gateway key")
    if not verify_ed25519(signer, _decode(proof["signature"]), raw.encode()):
        raise ValueError("invalid gateway signature")
    if set(claims) != {
        "version",
        "alg",
        "kid",
        "wallet_id",
        "payload_hash",
        "root",
        "count",
        "start",
        "end",
        "previous",
        "offset",
        "audit_seq_at_seal",
        "audit_hash_at_seal",
    }:
        raise ValueError("unexpected checkpoint fields")
    payload = {k: v for k, v in claims.items() if k != "payload_hash"}
    if claims["payload_hash"] != _digest(canonical_json(payload).encode()).hex():
        raise ValueError("inconsistent checkpoint digest")
    if (
        claims["wallet_id"] != wallet_id
        or type(claims["start"]) is not int
        or type(claims["end"]) is not int
        or claims["start"] != period
        or claims["end"] != period + BATCH_SECONDS
    ):
        raise ValueError("wrong wallet or period")
    if previous is not None and claims["previous"] != previous:
        raise ValueError("checkpoint chain mismatch")
    if claims["previous"] is not None and not _DIGEST.fullmatch(claims["previous"]):
        raise ValueError("invalid preceding checkpoint")
    if claims["previous"] is None and claims["offset"] != 0:
        raise ValueError("invalid genesis")
    if type(claims["audit_seq_at_seal"]) is not int or claims["audit_seq_at_seal"] < 0:
        raise ValueError("invalid audit anchor")
    audit_hash = claims["audit_hash_at_seal"]
    if audit_hash is None and claims["audit_seq_at_seal"] > 0:
        raise ValueError("missing audit anchor")
    if audit_hash is not None and not _DIGEST.fullmatch(audit_hash):
        raise ValueError("invalid audit anchor")
    _check_entries(claims, proof["leaves"])
    return claims


def _check_attestation(proof: dict[str, Any], witness_key: bytes, tsa_ca: str, end: int) -> None:
    if not proof.get("witness_signature") or not proof.get("timestamp_response"):
        raise IncompleteProofError("awaiting independent witness and timestamp")
    message = witness_message(proof["signing_input"], proof["signature"])
    signature = _decode(proof["witness_signature"])
    if not verify_ed25519(witness_key, signature, message):
        raise ValueError("invalid witness signature")
    _timestamp(proof["timestamp_response"], _digest(message + signature).hex(), tsa_ca, end)


def _check_entries(claims: dict[str, Any], leaves: list[dict[str, Any]]) -> None:
    if type(claims["offset"]) is not int or claims["offset"] < 0:
        raise ValueError("invalid checkpoint offset")
    if (
        type(claims["count"]) is not int
        or not isinstance(leaves, list)
        or len(leaves) != claims["count"]
    ):
        raise ValueError("incomplete batch")
    identifiers = set()
    for seq, leaf in enumerate(leaves, start=claims["offset"] + 1):
        if not isinstance(leaf, dict) or set(leaf) != {
            "seq",
            "record_id",
            "kind",
            "digest",
            "action_hash",
        }:
            raise ValueError("malformed log entry fields")
        if not isinstance(leaf["record_id"], str) or not leaf["record_id"].strip():
            raise ValueError("missing log record ID")
        identity = (leaf["kind"], leaf["record_id"])
        if identity in identifiers:
            raise ValueError("duplicate log record")
        identifiers.add(identity)
        if type(leaf["seq"]) is not int or leaf["seq"] != seq:
            raise ValueError("nonconsecutive entries")
        if leaf["kind"] not in {"receipt", "denial", "outcome"} or not _DIGEST.fullmatch(
            leaf["digest"]
        ):
            raise ValueError("malformed entry")
        if leaf["action_hash"] is not None and not _DIGEST.fullmatch(leaf["action_hash"]):
            raise ValueError("invalid action hash")
    if merkle_root(leaves) != claims["root"]:
        raise ValueError("Merkle root mismatch")


def prepare_witness_message(
    proof: dict[str, Any],
    keys: dict[str, bytes | VerificationKey],
    *,
    wallet_id: str,
    period: int,
    previous: str | None,
    offset: int,
) -> bytes:
    """Check the gateway signature, batch data and witness-pinned predecessor before signing."""
    try:
        claims = _checkpoint(proof, keys, wallet_id, period, previous)
        if claims["previous"] != previous or claims["offset"] != offset:
            raise ValueError("witness predecessor mismatch")
        if period % BATCH_SECONDS or claims["end"] > datetime.now(timezone.utc).timestamp():
            raise ValueError("invalid or unclosed witness period")
        return witness_message(proof["signing_input"], proof["signature"])
    except (KeyError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError("malformed checkpoint") from exc


def verify_transparency(
    proof: dict[str, Any] | list[dict[str, Any]],
    keys: dict[str, bytes | VerificationKey],
    *,
    wallet_id: str,
    period: int,
    witness_key: bytes,
    tsa_ca: str,
    previous: str | None = None,
    until: int | None = None,
    receipt: dict[str, Any] | None = None,
    absent_receipt_id: str | None = None,
    absent_action: str | None = None,
) -> dict[str, Any]:
    """Verify a batch or an ordered array of batches with a caller-pinned exclusive end.

    Missing evidence raises IncompleteProofError. Tampered proofs and contradicted
    assertions raise ValueError. Inclusion and absence use the same complete
    reconstruction, binding the exact receipt and every requested interval.
    """
    if (
        type(period) is not int
        or period < 0
        or period % BATCH_SECONDS
        or not isinstance(wallet_id, str)
    ):
        raise ValueError("expected wallet and aligned UTC period required")
    if sum(value is not None for value in (receipt, absent_receipt_id, absent_action)) > 1:
        raise ValueError("choose one assertion")
    if not isinstance(witness_key, bytes) or len(witness_key) != 32 or witness_key in keys.values():
        raise IncompleteProofError("independent Ed25519 witness key required")
    if until is None:
        if isinstance(proof, list):
            raise IncompleteProofError("a log range requires an expected exclusive end")
        until = period + BATCH_SECONDS
    if type(until) is not int or until <= period or until % BATCH_SECONDS:
        raise ValueError("expected an aligned exclusive period end")
    batches = proof if isinstance(proof, list) else [proof]
    if len(batches) != (until - period) // BATCH_SECONDS:
        raise IncompleteProofError("missing or unexpected batch in requested range")
    checkpoints: list[dict[str, Any]] = []
    leaves: list[dict[str, Any]] = []
    try:
        for index, batch in enumerate(batches):
            claims = _checkpoint(batch, keys, wallet_id, period + index * BATCH_SECONDS, previous)
            if checkpoints:
                prior = checkpoints[-1]
                if claims["offset"] != prior["offset"] + prior["count"]:
                    raise ValueError("nonconsecutive checkpoint offset")
                if claims["audit_seq_at_seal"] < prior["audit_seq_at_seal"] or (
                    claims["audit_seq_at_seal"] == prior["audit_seq_at_seal"]
                    and claims["audit_hash_at_seal"] != prior["audit_hash_at_seal"]
                ):
                    raise ValueError("inconsistent audit anchor")
            _check_attestation(batch, witness_key, tsa_ca, claims["end"])
            previous = _digest(batch["signing_input"].encode()).hex()
            checkpoints.append(claims)
            leaves.extend(batch["leaves"])
        if receipt is not None:
            result = verify_bundle(receipt, keys)
            if not result.ok:
                if result.is_rejected:
                    raise ValueError("invalid receipt")
                raise IncompleteProofError("cannot verify receipt")
            target = _digest(receipt["signing_input"].encode()).hex()
            if result.claims["wallet_id"] != wallet_id or not any(
                leaf["kind"] == "receipt"
                and leaf["record_id"] == result.receipt_id
                and leaf["digest"] == target
                and leaf["action_hash"] == result.claims["request_hash"]
                for leaf in leaves
            ):
                raise ValueError("receipt is not included")
        if absent_receipt_id is not None and (
            not isinstance(absent_receipt_id, str)
            or not absent_receipt_id.strip()
            or any(
                leaf["kind"] == "receipt" and leaf["record_id"] == absent_receipt_id
                for leaf in leaves
            )
        ):
            raise ValueError("receipt absence contradicted or missing receipt ID")
        if absent_action is not None:
            if not _DIGEST.fullmatch(absent_action):
                raise ValueError("expected a SHA-256 action hash")
            if any(leaf["action_hash"] == absent_action for leaf in leaves):
                raise ValueError("action is present")
            if any(leaf["action_hash"] is None for leaf in leaves):
                raise IncompleteProofError("some entries lack an action hash")
        if len(checkpoints) == 1:
            return checkpoints[0]
        return {
            "wallet_id": wallet_id,
            "start": period,
            "end": until,
            "count": len(leaves),
            "checkpoints": checkpoints,
        }
    except (KeyError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError("malformed transparency proof") from exc
    except VerificationError as exc:
        raise IncompleteProofError("signature verification unavailable") from exc
