"""A certificate authority of one's own, for HTTPS on the local network.

Staff devices trust the authority once; the server's certificate is then renewed
here without touching them.  The authority is constrained to private network
addresses, so even if its key were stolen it could not vouch for a web site.

Keys stay in the secrets folder outside the project.  Only the authority's public
certificate is copied where it can be handed out (data/lan/).
"""
from __future__ import annotations

import ipaddress
import os
import secrets
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from floormon.lan.net import LOOPBACK, PRIVATE_NETWORKS

CA_DAYS = 5 * 365
SERVER_DAYS = 397
RENEW_BEFORE_DAYS = 30
NOTHING_BY_NAME = "vissanic.invalid"     # allows no real host name
SERVER_NAME = "VISSANIX staff page"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _name(common: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])


def _write(path: Path, data: bytes) -> None:
    staging = path.with_name(path.name + ".new")
    staging.write_bytes(data)
    try:
        os.chmod(staging, 0o600)
    except OSError:
        pass
    os.replace(staging, path)


def _key_bytes(key) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def _usage(**wanted: bool) -> x509.KeyUsage:
    names = ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
             "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only")
    return x509.KeyUsage(**{n: wanted.get(n, False) for n in names})


def _make_authority(now: datetime):
    key = ec.generate_private_key(ec.SECP256R1())
    name = _name(f"VISSANIX LAN {secrets.token_hex(3)}")
    allowed = [x509.IPAddress(n) for n in (*PRIVATE_NETWORKS, LOOPBACK)]
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=CA_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(_usage(key_cert_sign=True, crl_sign=True), critical=True)
        .add_extension(x509.NameConstraints(
            permitted_subtrees=[*allowed, x509.DNSName(NOTHING_BY_NAME)], excluded_subtrees=None),
            critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256()))
    return key, certificate


def _make_server(address: str, authority_key, authority, now: datetime):
    key = ec.generate_private_key(ec.SECP256R1())
    certificate = (
        # The address goes in the alternative names only: a common name that looks like a
        # host name is held to the authority's constraint on names and refused.
        x509.CertificateBuilder().subject_name(_name(SERVER_NAME)).issuer_name(authority.subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(min(now + timedelta(days=SERVER_DAYS), authority.not_valid_after_utc))
        .add_extension(x509.SubjectAlternativeName(
            [x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(_usage(digital_signature=True), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(
            authority_key.public_key()), critical=False)
        .sign(authority_key, hashes.SHA256()))
    return key, certificate


def _load_authority(folder: Path, now: datetime):
    try:
        key = serialization.load_pem_private_key((folder / "ca.key").read_bytes(), None)
        certificate = x509.load_pem_x509_certificate((folder / "ca.crt").read_bytes())
    except FileNotFoundError:
        return None
    if certificate.not_valid_after_utc - now < timedelta(days=RENEW_BEFORE_DAYS):
        return None
    return key, certificate


def _server_still_good(folder: Path, address: str, authority, now: datetime) -> bool:
    try:
        certificate = x509.load_pem_x509_certificate((folder / "server.crt").read_bytes())
        certificate.verify_directly_issued_by(authority)
        names = certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        (folder / "server.key").read_bytes()
    except (OSError, ValueError, TypeError, InvalidSignature, x509.ExtensionNotFound):
        return False
    return (ipaddress.ip_address(address) in names.value.get_values_for_type(x509.IPAddress)
            and certificate.not_valid_after_utc - now > timedelta(days=RENEW_BEFORE_DAYS))


def fingerprint(certificate_file: Path) -> str:
    certificate = x509.load_pem_x509_certificate(Path(certificate_file).read_bytes())
    return certificate.fingerprint(hashes.SHA256()).hex(":").upper()


def ensure(address: str, folder: Path, publish: Path, now: datetime | None = None) -> dict:
    """Certificates for *address*.  Returns the file paths and what was newly made.

    *folder* holds the keys; the authority's certificate is copied to *publish*.
    """
    now = now or _now()
    folder.mkdir(parents=True, exist_ok=True)
    made: list[str] = []
    found = _load_authority(folder, now)
    if found is None:
        found = _make_authority(now)
        _write(folder / "ca.key", _key_bytes(found[0]))
        _write(folder / "ca.crt", found[1].public_bytes(serialization.Encoding.PEM))
        made.append("authority")
    authority_key, authority = found
    if made or not _server_still_good(folder, address, authority, now):
        key, certificate = _make_server(address, authority_key, authority, now)
        _write(folder / "server.key", _key_bytes(key))
        _write(folder / "server.crt", certificate.public_bytes(serialization.Encoding.PEM))
        made.append("server")
    publish.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(folder / "ca.crt", publish)
    return {"certificate": folder / "server.crt", "key": folder / "server.key",
            "authority": publish, "fingerprint": fingerprint(publish), "made": made}
