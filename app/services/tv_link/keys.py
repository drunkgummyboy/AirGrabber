"""AirGrabber's own key for the TV's remote service, and the proof that a pairing code was read from the TV's screen.

The key and its certificate (RSA: the pairing's secret is made from the RSA numbers of both sides' certificates) are
made once, in `<data>/tv-link/`, and are a secret of this PC's: never logged, never in a backup, an export or a
server-move bundle, and never shared between AirGrabber and its Nightwatch copy (each has its own data folder).

cryptography is optional (below `# optional` in requirements.txt), so it is imported only inside the functions;
`available()` says whether it is there.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

FOLDER = "tv-link"
_CERT = "client.pem"
_KEY = "client-key.pem"
_LIFETIME = timedelta(days=20 * 365 + 5)
_CLOCK_MARGIN = timedelta(days=1)
_KEY_BITS = 2048


class WrongCode(Exception):
    """The code typed isn't the one the TV shows (its first two signs don't fit the keys)."""


def available() -> bool:
    """cryptography is installed."""
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def fingerprint(der: bytes) -> str:
    """A certificate's SHA-256 in lowercase hex (what is kept to recognise the TV by)."""
    return hashlib.sha256(der).hexdigest()


def same_fingerprint(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode(), right.encode())


def _write(path: Path, data: bytes, *, secret: bool) -> None:
    """Whole or not at all; a secret readable by its owner only where the system has such a thing."""
    temporary = path.with_name(path.name + ".tmp")
    if secret and sys.platform != "win32":
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
    else:
        temporary.write_bytes(data)
    os.replace(temporary, path)


def ensure_client(root: Path) -> tuple[Path, Path]:
    """(certificate file, key file) of the link, made in `<root>/tv-link` if there are none. ImportError without
    cryptography."""
    from cryptography import x509

    folder = root / FOLDER
    cert = folder / _CERT
    key = folder / _KEY
    if cert.is_file() and key.is_file():
        try:
            x509.load_pem_x509_certificate(cert.read_bytes())
            return cert, key
        except ValueError:
            log.warning("The TV link's certificate is damaged; making a new one")
    folder.mkdir(parents=True, exist_ok=True)
    cert.unlink(missing_ok=True)  # never an old certificate beside a new key
    from app import identity

    _make(cert, key, identity.NAMES.folder)
    log.info("Made the TV link's key")
    return cert, key


def _make(cert_file: Path, key_file: Path, name: str) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=_KEY_BITS)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    start = datetime.now(UTC) - _CLOCK_MARGIN
    made = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(start)
        .not_valid_after(start + _LIFETIME)
        .sign(key, hashes.SHA256())
    )
    _write(
        key_file,
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
        secret=True,
    )
    _write(cert_file, made.public_bytes(serialization.Encoding.PEM), secret=False)


def _numbers(cert: object) -> tuple[bytes, bytes]:
    """A certificate's RSA modulus and exponent as big-endian bytes without leading zeros."""
    from cryptography.hazmat.primitives.asymmetric import rsa

    public = getattr(cert, "public_key")()  # noqa: B009 - x509.Certificate, typed loosely here
    if not isinstance(public, rsa.RSAPublicKey):
        raise WrongCode
    numbers = public.public_numbers()

    def raw(value: int) -> bytes:
        return value.to_bytes((value.bit_length() + 7) // 8, "big")

    return raw(numbers.n), raw(numbers.e)


def pairing_secret(client_cert_pem: bytes, server_cert_der: bytes, code: str) -> bytes:
    """The secret that proves `code` (six hex signs, as the TV shows them) was read from the TV's screen: SHA-256 over both
    certificates' RSA numbers and the code's last four signs. WrongCode when the code isn't six hex signs or its first two
    signs aren't the first byte of that hash (the TV would refuse it all the same)."""
    from cryptography import x509

    if len(code) != 6 or not code.isascii() or any(sign not in "0123456789abcdefABCDEF" for sign in code):
        raise WrongCode
    try:
        client = x509.load_pem_x509_certificate(client_cert_pem)
        server = x509.load_der_x509_certificate(server_cert_der)
    except ValueError:
        raise WrongCode from None
    digest = hashlib.sha256()
    for part in (*_numbers(client), *_numbers(server)):
        digest.update(part)
    digest.update(bytes.fromhex(code[2:]))
    result = digest.digest()
    if result[0] != int(code[:2], 16):
        raise WrongCode
    return result
