from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from medical_iot.registry.pki import Authority, device_id, new_csr


@pytest.mark.parametrize(
    "identity", ["PUMP-00000", "PUMP-50001", "PUMP-1", "PUMP-00001\n", "../key", "gateway"]
)
def test_identity_rejects_invalid(identity):
    with pytest.raises(ValueError):
        device_id(identity)


def test_issue_constrains_identity_and_lifetime(tmp_path):
    ca = Authority.create(tmp_path)
    key, csr = new_csr("PUMP-00001")
    cert = x509.load_pem_x509_certificate(ca.issue_device("PUMP-00001", csr))
    assert cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == "PUMP-00001"
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()
    assert cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(days=30, minutes=1)
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    assert (tmp_path / "ca.key").stat().st_mode & 0o777 == 0o600
    assert Authority.load(tmp_path).certificate.serial_number == ca.certificate.serial_number


def test_csr_identity_and_extensions_are_not_trusted(tmp_path):
    ca = Authority.create(tmp_path)
    _, csr = new_csr("PUMP-00002")
    with pytest.raises(ValueError):
        ca.issue_device("PUMP-00001", csr)
    key = ec.generate_private_key(ec.SECP256R1())
    csr = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PUMP-00001")]))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    with pytest.raises(ValueError):
        ca.issue_device("PUMP-00001", csr)
    with pytest.raises(ValueError):
        ca.issue_device("PUMP-00001", b"x" * 16385)


def test_crl_contains_exact_revoked_serials(tmp_path):
    ca = Authority.create(tmp_path)
    now = datetime.now(UTC)
    crl = x509.load_pem_x509_crl(ca.crl([(123, now)]))
    assert crl.get_revoked_certificate_by_serial_number(123) is not None
    assert crl.is_signature_valid(ca.certificate.public_key())


def test_existing_authority_is_never_overwritten(tmp_path):
    Authority.create(tmp_path)
    with pytest.raises(FileExistsError):
        Authority.create(tmp_path)


def test_certificate_profiles_include_key_identifiers(tmp_path):
    ca = Authority.create(tmp_path)
    ski = ca.certificate.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
    _, csr = new_csr("PUMP-00001")
    leaf = x509.load_pem_x509_certificate(ca.issue_device("PUMP-00001", csr))
    assert (
        leaf.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
        == ski
    )
    assert leaf.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value.digest
    crl = x509.load_pem_x509_crl(ca.crl([]))
    assert (
        crl.extensions.get_extension_for_class(x509.AuthorityKeyIdentifier).value.key_identifier
        == ski
    )
