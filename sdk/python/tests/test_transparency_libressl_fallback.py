"""LibreSSL -attime fallback for RFC 3161 timestamp verification.

OpenSSL builds without ``-attime`` (LibreSSL on stock macOS) must still reject
tokens whose signer or pinned CA was outside its validity window at issuance,
and must not treat a generic usage dump as an unsupported-flag signal.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from b2a_sdk.transparency import (
    IncompleteProofError,
    _attime_unsupported,
    _timestamp,
)

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="OpenSSL ts required")

_LIBRESSL_ATTME_STDERR = (
    b"ts: Unknown option: -attime\nts: Use -help for summary.\nUsage: ts [options]\n"
)
_GENUINE_ATTME_FAILURE = b"Verification: FAILED\nCertificate has expired\n"
_GENERIC_USAGE = b"Usage: ts -verify [options]\n  -in file\n  -CAfile file\n"


def _write_cert(path: Path, *, not_before: datetime, not_after: datetime) -> Path:
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    path.mkdir(parents=True, exist_ok=True)
    signer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Local TSA")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .serial_number(x509.random_serial_number())
        .public_key(signer.public_key())
        .not_valid_before(not_before)
        .not_valid_after(not_after)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.TIME_STAMPING]),
            critical=True,
        )
        .sign(signer, hashes.SHA256())
    )
    cert = path / "tsa.pem"
    key = path / "tsa.key"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(
        signer.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert


def _openssl(*args: str) -> bytes:
    return subprocess.run(["openssl", *args], check=True, capture_output=True, timeout=10).stdout


def _timestamp_token(
    path: Path,
    imprint: str,
    *,
    expired: bool = False,
    not_before: datetime | None = None,
    not_after: datetime | None = None,
) -> tuple[str, str]:
    """Ephemeral local TSA; never talks to an external signer."""
    now = datetime.now(timezone.utc)
    cert = _write_cert(
        path,
        not_before=not_before or (now - timedelta(days=2)),
        not_after=not_after or (now + timedelta(days=-1 if expired else 1)),
    )
    key = path / "tsa.key"
    serial = path / "serial"
    serial.write_text("01\n")
    config = path / "openssl.cnf"
    config.write_text(
        f"[tsa]\ndefault_tsa=local\n[local]\nserial={serial}\nsigner_cert={cert}\n"
        f"signer_key={key}\nsigner_digest=sha256\ndefault_policy=1.2.3.4.1\ndigests=sha256\n"
    )
    query = path / "query.tsq"
    _openssl("ts", "-query", "-digest", imprint, "-sha256", "-cert", "-out", str(query))
    result = _openssl("ts", "-reply", "-queryfile", str(query), "-config", str(config))
    return str(cert), base64.b64encode(result).decode()


def _install_libressl_shim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH shim that rejects -attime the way LibreSSL does; delegates otherwise."""
    real = shutil.which("openssl")
    assert real is not None
    shim_dir = tmp_path / "libressl-shim"
    shim_dir.mkdir(parents=True, exist_ok=True)
    shim = shim_dir / "openssl"
    shim.write_text(
        "#!/bin/sh\n"
        'for arg in "$@"; do\n'
        '  if [ "$arg" = "-attime" ]; then\n'
        '    printf "%s" "ts: Unknown option: -attime\\n" >&2\n'
        '    printf "%s" "Usage: ts [options]\\n" >&2\n'
        "    exit 1\n"
        "  fi\n"
        "done\n"
        f'exec "{real}" "$@"\n'
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def _period_end() -> int:
    return int(datetime.now(timezone.utc).timestamp()) - 60


def test_libressl_shim_accepts_valid_token(tmp_path, monkeypatch):
    imprint = "ab" * 32
    ca_file, response = _timestamp_token(tmp_path, imprint)
    _install_libressl_shim(tmp_path / "shim", monkeypatch)
    _timestamp(response, imprint, ca_file, _period_end())


def test_embedded_cert_outside_issuance_window_raises(tmp_path, monkeypatch):
    """Cert valid now but not yet valid at the authenticated issuance time."""
    imprint = "cd" * 32
    ca_file, response = _timestamp_token(tmp_path, imprint)
    der = base64.b64decode(response)
    issued = datetime.now(timezone.utc) - timedelta(days=10)
    stamp = issued.strftime("%b %d %H:%M:%S.%f %Y").encode()
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        if "-attime" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=_LIBRESSL_ATTME_STDERR)
        if "-reply" in cmd and "-text" in cmd:
            body = (
                b"Status info:\nStatus description: Operation Okay.\n"
                b"Hash Algorithm: sha256\n"
                b"Time stamp: " + stamp + b" GMT\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr=b"")
        if "-reply" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=der, stderr=b"")
        if "-verify" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"Verification: OK\n", stderr=b"")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="RFC 3161"):
        _timestamp(response, imprint, ca_file, int(issued.timestamp()) - 60)


def test_unparseable_embedded_certs_raise_incomplete(tmp_path, monkeypatch):
    imprint = "ef" * 32
    ca_file, _ = _timestamp_token(tmp_path, imprint)
    # Canonical base64 of non-TimeStampResp DER: openssl is mocked past verify.
    junk = base64.b64encode(b"\x30\x03\x01\x01\x00").decode()
    issued = datetime.now(timezone.utc)
    stamp = issued.strftime("%b %d %H:%M:%S.%f %Y").encode()

    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        if "-attime" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=_LIBRESSL_ATTME_STDERR)
        if "-reply" in cmd and "-text" in cmd:
            body = (
                b"Status info:\nStatus description: Operation Okay.\n"
                b"Hash Algorithm: sha256\n"
                b"Time stamp: " + stamp + b" GMT\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr=b"")
        if "-reply" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=base64.b64decode(junk), stderr=b"")
        if "-verify" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"Verification: OK\n", stderr=b"")
        raise AssertionError(f"unexpected openssl invocation: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(IncompleteProofError, match="unavailable"):
        _timestamp(junk, imprint, ca_file, _period_end())


def test_genuine_attime_failure_raises_value_error(tmp_path, monkeypatch):
    imprint = "11" * 32
    ca_file, response = _timestamp_token(tmp_path, imprint)
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        if "-attime" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=_GENUINE_ATTME_FAILURE)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="RFC 3161"):
        _timestamp(response, imprint, ca_file, _period_end())


def test_expired_pinned_ca_at_issuance_raises(tmp_path, monkeypatch):
    """Pinned ca_file outside the issuance window must fail the LibreSSL fallback.

    The embedded response certs remain valid at the authenticated issuance
    time; only the pinned CA window is outside it. On 3f9ef2a1 this passed.
    """
    imprint = "22" * 32
    now = datetime.now(timezone.utc)
    # Long-lived signer so a backdated issuance still sits inside the
    # embedded certificate window; only the replacement ca_file fails.
    _, response = _timestamp_token(
        tmp_path,
        imprint,
        not_before=now - timedelta(days=30),
        not_after=now + timedelta(days=30),
    )
    der = base64.b64decode(response)
    issued = now - timedelta(days=5)
    # CA currently valid (so a live -verify would accept it now) but not yet
    # valid at the backdated issuance time used below.
    stale_ca = _write_cert(
        tmp_path / "stale-ca",
        not_before=now - timedelta(days=1),
        not_after=now + timedelta(days=30),
    )
    stamp = issued.strftime("%b %d %H:%M:%S.%f %Y").encode()

    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        if "-attime" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=_LIBRESSL_ATTME_STDERR)
        if "-reply" in cmd and "-text" in cmd:
            body = (
                b"Status info:\nStatus description: Operation Okay.\n"
                b"Hash Algorithm: sha256\n"
                b"Time stamp: " + stamp + b" GMT\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr=b"")
        if "-reply" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=der, stderr=b"")
        if "-verify" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"Verification: OK\n", stderr=b"")
        raise AssertionError(f"unexpected openssl invocation: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="RFC 3161"):
        _timestamp(response, imprint, str(stale_ca), int(issued.timestamp()) - 60)


def test_generic_usage_stderr_without_attime_raises(tmp_path, monkeypatch):
    """A usage dump that never names -attime must not enter the weaker fallback."""
    imprint = "33" * 32
    ca_file, response = _timestamp_token(tmp_path, imprint)
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        if "-attime" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=_GENERIC_USAGE)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="RFC 3161"):
        _timestamp(response, imprint, ca_file, _period_end())


def test_attime_unsupported_requires_attime_mention():
    assert _attime_unsupported(_LIBRESSL_ATTME_STDERR) is True
    assert _attime_unsupported(_GENUINE_ATTME_FAILURE) is False
    assert _attime_unsupported(_GENERIC_USAGE) is False
    assert _attime_unsupported(b"unknown option -foo\nusage: ts\n") is False


def test_unparseable_pinned_ca_raises_incomplete(tmp_path, monkeypatch):
    imprint = "44" * 32
    _, response = _timestamp_token(tmp_path, imprint)
    der = base64.b64decode(response)
    bad_ca = tmp_path / "not-a-cert.pem"
    bad_ca.write_text("not a certificate\n")
    issued = datetime.now(timezone.utc)
    stamp = issued.strftime("%b %d %H:%M:%S.%f %Y").encode()

    def fake_run(cmd, *args, **kwargs):
        cmd = list(cmd)
        if "-attime" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout=b"", stderr=_LIBRESSL_ATTME_STDERR)
        if "-reply" in cmd and "-text" in cmd:
            body = (
                b"Status info:\nStatus description: Operation Okay.\n"
                b"Hash Algorithm: sha256\n"
                b"Time stamp: " + stamp + b" GMT\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=body, stderr=b"")
        if "-reply" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=der, stderr=b"")
        if "-verify" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=b"Verification: OK\n", stderr=b"")
        raise AssertionError(f"unexpected openssl invocation: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(IncompleteProofError, match="unavailable"):
        _timestamp(response, imprint, str(bad_ca), _period_end())
