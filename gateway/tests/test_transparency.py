"""Wallet batch proofs are exercised against the product and a local RFC 3161 signer."""

import asyncio
import base64
import hashlib
import json
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select
from sqlmodel import col

from app.core.config import get_settings
from app.db.database import get_session_factory
from app.db.models import ControlPlaneAuditEventModel, ReceiptModel
from app.db.transparency_models import TransparencyHead, TransparencyLeaf
from app.main import app
from app.services import transparency as log
from app.services.audit_chain import AuditChainAnchor, verify_audit_chain
from app.services.audit_log import record_audit_event
from app.services.signing_keys import sha256_hex
from b2a_sdk.receipt_verifier import key_set_from_document
from b2a_sdk.transparency import (
    IncompleteProofError,
    verify_transparency,
    prepare_witness_message,
)
from b2a_sdk.verify_cli import main
from tests.test_receipt_resolutions import _portable_receipt, _setup, _uncertain_receipt
from tests.test_trust_helpers import BOOTSTRAP_HEADERS, provision_agent_wallet


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as value:
        yield value


def _timestamp(path, imprint, *, expired=False):
    """Generate an ephemeral local TSA. Never access an external signer."""

    def openssl(*args):
        return subprocess.run(
            ["openssl", *args], check=True, capture_output=True, timeout=10
        ).stdout

    cert = path / "tsa.pem"
    key = path / "tsa.key"
    if not cert.exists():
        now = datetime.now(timezone.utc)
        signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Local TSA")])
        certificate = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .serial_number(x509.random_serial_number())
            .public_key(signer.public_key())
            .not_valid_before(now - timedelta(days=2))
            .not_valid_after(now + timedelta(days=-1 if expired else 1))
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.TIME_STAMPING]),
                critical=True,
            )
            .sign(signer, hashes.SHA256())
        )
        cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key.write_bytes(
            signer.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
    serial = path / "serial"
    serial.write_text("01\n")
    config = path / "openssl.cnf"
    config.write_text(
        f"[tsa]\ndefault_tsa=local\n[local]\nserial={serial}\nsigner_cert={cert}\n"
        f"signer_key={key}\nsigner_digest=sha256\ndefault_policy=1.2.3.4.1\ndigests=sha256\n"
    )
    query = path / "query.tsq"
    openssl("ts", "-query", "-digest", imprint, "-sha256", "-cert", "-out", query)
    result = openssl("ts", "-reply", "-queryfile", query, "-config", config)
    return str(cert), base64.b64encode(result).decode()


async def _deny(wallet):
    return await record_audit_event(
        event="mcp.invoke",
        wallet_id=wallet,
        ok=False,
        error="permit_required",
        metadata={"request_hash": sha256_hex({"request": uuid4().hex})},
    )


@pytest.mark.anyio
async def test_leaf_write_and_source_record_rollback_together(
    client, clean_database, monkeypatch
):
    owner, permit = await _setup(client)
    wallet = owner["agent_wallet_id"]
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    append = log.append_leaf

    async def interrupt(*args, **kwargs):
        await append(*args, **kwargs)
        raise RuntimeError("injected transaction interruption")

    monkeypatch.setattr(log, "append_leaf", interrupt)
    with pytest.raises(RuntimeError, match="transaction interruption"):
        await _deny(wallet)
    with pytest.raises(RuntimeError, match="transaction interruption"):
        await _uncertain_receipt(owner, permit, uuid4().hex)
    async with get_session_factory()() as session:
        assert await session.get(TransparencyHead, wallet) is None
        assert (await session.execute(select(TransparencyLeaf))).first() is None
        assert (await session.execute(select(ReceiptModel))).first() is None
        assert (
            await session.execute(
                select(ControlPlaneAuditEventModel).where(
                    col(ControlPlaneAuditEventModel.wallet_id) == wallet,
                    col(ControlPlaneAuditEventModel.error) == "permit_required",
                )
            )
        ).first() is None


@pytest.mark.anyio
async def test_rollback_before_first_seal_preserves_unsealed_leaf_order(
    client, clean_database, monkeypatch
):
    wallet = (await provision_agent_wallet(client))["agent_wallet_id"]
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    period = log.current_period()
    writes = iter((period - 1200, period - 600, period - 1800))
    with monkeypatch.context() as clock:
        clock.setattr(log, "current_period", lambda: next(writes))
        for _ in range(3):
            await _deny(wallet)
    monkeypatch.setattr(log, "current_period", lambda: period)
    assert await log.seal_due_batches() == 2
    first = await log.export_batch(wallet, period - 1200)
    second = await log.export_batch(wallet, period - 600)
    assert [leaf["seq"] for leaf in first["leaves"]] == [1]
    assert [leaf["seq"] for leaf in second["leaves"]] == [2, 3]


@pytest.mark.anyio
async def test_seal_order_and_atomicity(client, clean_database, monkeypatch):
    agent = await provision_agent_wallet(client)
    wallet = agent["agent_wallet_id"]
    await _deny(wallet)
    assert await log.seal_due_batches() == 0
    monkeypatch.setattr(get_settings(), "TRANSPARENCY_ENABLED", True)
    period = log.current_period()
    monkeypatch.setattr(log, "current_period", lambda: period)
    with monkeypatch.context() as clock:
        clock.setattr(log, "current_period", lambda: period - 1200)
        events = await asyncio.gather(*(_deny(wallet) for _ in range(4)))
        assert await log.seal_due_batches() == 0
    assert await log.seal_due_batches() == 2
    assert await log.seal_due_batches() == 0
    first = await log.export_batch(wallet, period - 1200)
    second = await log.export_batch(wallet, period - 600)
    assert [x["seq"] for x in first["leaves"]] == [1, 2, 3, 4]
    assert {x["record_id"] for x in first["leaves"]} == {e.event_id for e in events}
    assert second["leaves"] == []
    assert json.loads(second["signing_input"])["previous"] == sha256_hex(
        first["signing_input"]
    )
    # Even an old clock cannot append to the witnessed interval.
    monkeypatch.setattr(log, "current_period", lambda: period - 600)
    await _deny(wallet)
    assert (await log.export_batch(wallet, period - 600))["leaves"] == []
    # A deleted unsealed tail cannot be sealed as an empty interval.
    async with get_session_factory().begin() as session:
        await session.execute(
            delete(TransparencyLeaf).where(col(TransparencyLeaf.seq) == 5)
        )
    monkeypatch.setattr(log, "current_period", lambda: period + 600)
    assert await log.seal_due_batches() == 0
    assert await log.export_batch(wallet, period) is None


@pytest.mark.anyio
@pytest.mark.skipif(shutil.which("openssl") is None, reason="OpenSSL ts required")
async def test_offline_witnessed_batch(client, clean_database, monkeypatch, tmp_path):
    owner, permit = await _setup(client)
    outsider = await provision_agent_wallet(client)
    wallet = owner["agent_wallet_id"]
    settings = get_settings()
    period = log.current_period() - 1200
    monkeypatch.setattr(log, "current_period", lambda: period + 1200)
    url = f"/v1/transparency/batches/{period}"
    assert (await client.get(url, headers=owner["agent_headers"])).status_code == 404
    monkeypatch.setattr(settings, "TRANSPARENCY_ENABLED", True)
    with monkeypatch.context() as clock:
        clock.setattr(log, "current_period", lambda: period)
        receipt = await _uncertain_receipt(owner, permit, uuid4().hex)
        await _deny(wallet)
        await _deny(wallet)
        assert await log.seal_due_batches() == 0
    assert await log.seal_due_batches() == 2
    assert (
        await client.get(
            url, params={"wallet_id": wallet}, headers=outsider["agent_headers"]
        )
    ).status_code == 403
    response = await client.get(url, headers=owner["agent_headers"])
    assert response.status_code == 200, response.text
    proof = response.json()
    assert [x["kind"] for x in proof["leaves"]] == ["receipt", "denial", "denial"]
    keys_doc = (await client.get("/.well-known/trust-keys.json")).json()
    keys = key_set_from_document(keys_doc)
    portable = await _portable_receipt(client, receipt.receipt_id, owner)
    witness = Ed25519PrivateKey.generate()
    witness_key = witness.public_key().public_bytes_raw()
    message = prepare_witness_message(
        proof, keys, wallet_id=wallet, period=period, previous=None, offset=0
    )
    signature = witness.sign(message)
    imprint = hashlib.sha256(message + signature).hexdigest()
    ca_file, response = _timestamp(tmp_path, imprint)
    options = dict(
        wallet_id=wallet, period=period, witness_key=witness_key, tsa_ca=ca_file
    )
    with pytest.raises(IncompleteProofError):
        verify_transparency(proof, keys, **options)
    witness_b64 = base64.b64encode(witness_key).decode()
    monkeypatch.setattr(settings, "TRANSPARENCY_WITNESS_PUBLIC_KEY_B64", witness_b64)
    monkeypatch.setattr(settings, "TRANSPARENCY_TSA_CA_FILE", ca_file)
    body = {
        "witness_signature": base64.b64encode(signature).decode(),
        "timestamp_response": response,
    }

    async def attest(headers, data):
        return await client.post(
            f"{url}/attest", params={"wallet_id": wallet}, headers=headers, json=data
        )

    assert (await attest(owner["agent_headers"], body)).status_code == 403
    assert (
        await attest(
            BOOTSTRAP_HEADERS, {**body, "timestamp_response": body["witness_signature"]}
        )
    ).status_code == 422
    # Hold each caller after its read so both enter verification before
    # either can persist the evidence. The second UPDATE must lose the race.
    export = log.export_batch
    both_read = asyncio.Barrier(2)

    async def simultaneous_read(wallet_id, start):
        snapshot = await export(wallet_id, start)
        assert snapshot["witness_signature"] is None
        await asyncio.wait_for(both_read.wait(), timeout=10)
        return snapshot

    with monkeypatch.context() as race:
        race.setattr(log, "export_batch", simultaneous_read)
        results = await asyncio.gather(
            *(attest(BOOTSTRAP_HEADERS, body) for _ in range(2))
        )
    for result in results:
        assert result.status_code == 200, result.text
    assert (await attest(BOOTSTRAP_HEADERS, body)).status_code == 200

    # A different, valid TSA response verified from the original snapshot
    # must still conflict with the attestation already committed.
    _, alternate = _timestamp(tmp_path, imprint)
    assert alternate != response

    async def delayed_read(wallet_id, start):
        return proof.copy()

    with monkeypatch.context() as race:
        race.setattr(log, "export_batch", delayed_read)
        conflict = await attest(
            BOOTSTRAP_HEADERS, {**body, "timestamp_response": alternate}
        )
        assert conflict.status_code == 409, conflict.text
    proof = (await client.get(url, headers=owner["agent_headers"])).json()
    assert proof["timestamp_response"] == response
    claims = verify_transparency(proof, keys, receipt=portable, **options)
    assert claims["count"] == 3
    anchor = AuditChainAnchor(
        claims["wallet_id"], claims["audit_seq_at_seal"], claims["audit_hash_at_seal"]
    )
    anchored = await verify_audit_chain(wallet_id=wallet, trusted_anchor=anchor)
    assert anchored.valid and anchored.complete and anchored.checked_events >= 2
    expired = tmp_path / "expired"
    expired.mkdir()
    invalid_ca, expired_stamp = _timestamp(expired, imprint, expired=True)
    with pytest.raises(ValueError, match="RFC 3161"):
        verify_transparency(
            {**proof, "timestamp_response": expired_stamp},
            keys,
            **{**options, "tsa_ca": invalid_ca},
        )
    verify_transparency(proof, keys, absent_receipt_id=uuid4().hex, **options)
    verify_transparency(proof, keys, absent_action=sha256_hex(uuid4().hex), **options)
    with pytest.raises(IncompleteProofError, match="independent"):
        verify_transparency(
            proof, keys, **{**options, "witness_key": next(iter(keys.values()))}
        )
    for extra in (
        {"absent_receipt_id": receipt.receipt_id},
        {"absent_action": receipt.request_hash},
        {"period": period + 600},
        {"wallet_id": outsider["agent_wallet_id"]},
        {"previous": sha256_hex(uuid4().hex)},
        {"witness_key": Ed25519PrivateKey.generate().public_key().public_bytes_raw()},
    ):
        with pytest.raises(ValueError, match="absence|present|wallet|chain|witness"):
            verify_transparency(proof, keys, **{**options, **extra})
    leaves = proof["leaves"]
    for tamper in (
        {"leaves": leaves[:-1]},
        {
            "leaves": [
                {k: v for k, v in leaves[0].items() if k != "record_id"},
                *leaves[1:],
            ]
        },
        {"leaves": [{**leaves[0], "record_id": ""}, *leaves[1:]]},
        {"leaves": [{**leaves[0], "seq": True}, *leaves[1:]]},
        {"wallet_id": outsider["agent_wallet_id"]},
        {"leaves": leaves[::-1]},
        {"leaves": [{**leaves[0], "digest": leaves[1]["digest"]}, *leaves[1:]]},
        {"timestamp_response": body["witness_signature"]},
        {"witness_signature": proof["signature"]},
    ):
        with pytest.raises(
            ValueError, match="batch|entries|root|3161|witness|fields|record"
        ):
            verify_transparency({**proof, **tamper}, keys, **options)
    for name, data in (("batch", proof), ("keys", keys_doc), ("receipt", portable)):
        (tmp_path / name).write_text(json.dumps(data))
    (tmp_path / "witness").write_text(witness_b64)
    args = [
        "--log",
        "--bundle",
        str(tmp_path / "batch"),
        "--keys",
        str(tmp_path / "keys"),
        "--witness-key",
        str(tmp_path / "witness"),
        "--tsa-ca",
        ca_file,
        "--wallet",
        wallet,
        "--period",
        str(period),
        "--json",
    ]
    assert main([*args, "--include-receipt", str(tmp_path / "receipt")]) == 0
    assert main([*args, "--absent-receipt-id", receipt.receipt_id]) == 1
    (tmp_path / "batch").write_text(json.dumps({**proof, "timestamp_response": None}))
    assert main(args) == 2

    (tmp_path / "batch").write_text('{"leaves":[],' + json.dumps(proof)[1:])
    assert main(args) == 2
    # A range cannot silently skip its last interval or an unwitnessed empty one.
    second = await log.export_batch(wallet, period + 600)
    until = period + 1200
    with pytest.raises(IncompleteProofError, match="missing"):
        verify_transparency([proof], keys, **options, until=until)
    with pytest.raises(IncompleteProofError, match="awaiting"):
        verify_transparency([proof, second], keys, **options, until=until)
    with pytest.raises(ValueError, match="predecessor"):
        prepare_witness_message(
            second, keys, wallet_id=wallet, period=period + 600, previous=None, offset=3
        )
    next_message = prepare_witness_message(
        second,
        keys,
        wallet_id=wallet,
        period=period + 600,
        previous=sha256_hex(proof["signing_input"]),
        offset=3,
    )
    next_signature = witness.sign(next_message)
    _, next_stamp = _timestamp(tmp_path, sha256_hex(next_message + next_signature))
    attested = {
        **second,
        "witness_signature": base64.b64encode(next_signature).decode(),
        "timestamp_response": next_stamp,
    }
    result = verify_transparency([proof, attested], keys, **options, until=until)
    assert len(result["checkpoints"]) == 2
    (tmp_path / "batch").write_text(json.dumps([proof, attested]))
    assert main([*args, "--until", str(until)]) == 0
    assert main(args) == 2
