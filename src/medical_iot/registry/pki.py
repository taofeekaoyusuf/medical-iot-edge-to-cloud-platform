"""Development PKI. Device private keys never cross the registration boundary."""

import ipaddress
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


def device_id(value: str) -> str:
    if not re.fullmatch(r"PUMP-[0-9]{5}", value) or not 1 <= int(value[5:]) <= 50000:
        raise ValueError("invalid device identity")
    return value


def write_private(path: Path, data: bytes) -> None:
    # Exclusive creation prevents accidental CA/key replacement.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def key_bytes(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def new_csr(identity: str) -> tuple[ec.EllipticCurvePrivateKey, bytes]:
    device_id(identity)
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, identity)]))
        .sign(key, hashes.SHA256())
    )
    return key, csr.public_bytes(serialization.Encoding.PEM)


class Authority:
    def __init__(self, key, certificate):
        self.key = key
        self.certificate = certificate

    @classmethod
    def create(cls, directory: Path):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any((directory / name).exists() for name in ("ca.key", "ca.pem")):
            raise FileExistsError("authority already exists")
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Medical IoT local demo CA")])
        now = datetime.now(UTC)
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False
            )
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
            .add_extension(
                x509.KeyUsage(False, False, False, False, False, True, True, False, False), True
            )
            .sign(key, hashes.SHA256())
        )
        write_private(directory / "ca.key", key_bytes(key))
        write_private(directory / "ca.pem", cert.public_bytes(serialization.Encoding.PEM))
        return cls(key, cert)

    @classmethod
    def load(cls, directory: Path):
        path = directory / "ca.key"
        if path.stat().st_mode & 0o077:
            raise ValueError("CA key must only be accessible by its owner")
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate((directory / "ca.pem").read_bytes())
        if key.public_key().public_numbers() != cert.public_key().public_numbers():
            raise ValueError("CA key and certificate do not match")
        now = datetime.now(UTC)
        if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
            raise ValueError("CA certificate is not currently valid")
        if not cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise ValueError("certificate is not a CA")
        cert.verify_directly_issued_by(cert)
        return cls(key, cert)

    def issue_device(self, identity: str, csr_pem: bytes) -> bytes:
        device_id(identity)
        if len(csr_pem) > 16384:
            raise ValueError("CSR exceeds 16 KiB")
        csr = x509.load_pem_x509_csr(csr_pem)
        expected = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, identity)])
        if not csr.is_signature_valid or csr.subject != expected or len(csr.extensions):
            raise ValueError("CSR must contain only the requested device CN")
        public = csr.public_key()
        if not isinstance(public, ec.EllipticCurvePublicKey) or public.curve.name != "secp256r1":
            raise ValueError("device key must use ECDSA P-256")
        return self.issue(identity, public, days=30)

    def issue(self, identity, public_key, *, days=30, server=False):
        """Trusted local provisioning helper; never exposed through HTTP."""
        now = datetime.now(UTC)
        expiry = now + timedelta(days=days)
        if expiry > self.certificate.not_valid_after_utc:
            raise ValueError("renew the local CA before issuing this certificate")
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, identity)]))
            .issuer_name(self.certificate.subject)
            .public_key(public_key)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.certificate.public_key()),
                False,
            )
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(expiry)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(
                x509.KeyUsage(True, False, False, False, False, False, False, False, False), True
            )
            .add_extension(
                x509.ExtendedKeyUsage(
                    [ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH]
                ),
                False,
            )
        )
        if server:
            builder = builder.add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
                ),
                False,
            )
        return builder.sign(self.key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)

    def crl(self, revoked: list[tuple[int, datetime]]) -> bytes:
        now = datetime.now(UTC)
        builder = (
            x509.CertificateRevocationListBuilder()
            .issuer_name(self.certificate.subject)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.certificate.public_key()),
                False,
            )
            .last_update(now - timedelta(seconds=1))
            .next_update(now + timedelta(days=1))
        )
        for serial, when in revoked:
            builder = builder.add_revoked_certificate(
                x509.RevokedCertificateBuilder().serial_number(serial).revocation_date(when).build()
            )
        return builder.sign(self.key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)
