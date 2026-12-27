"""Temporary DNS certificates for loopback-only tests."""
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


def certificate(directory, name, *aliases, expired=False):
    """A temporary issuer and test-only PEM chain. No network or system trust changes."""
    now = datetime.now(timezone.utc)
    issuer = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "GuoTrace Test CA")])
    ca_key = ec.generate_private_key(ec.SECP256R1())
    key = ec.generate_private_key(ec.SECP256R1())
    base = (x509.CertificateBuilder().issuer_name(issuer)
            .not_valid_before(now-timedelta(days=2)))
    ca = (base.subject_name(issuer).public_key(ca_key.public_key()).serial_number(1)
          .not_valid_after(now+timedelta(days=2))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0),critical=True)
          .sign(ca_key,hashes.SHA256()))
    leaf = (base.subject_name(x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,name)]))
            .public_key(key.public_key()).serial_number(2)
            .not_valid_after(now+timedelta(days=-1 if expired else 1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in (name, *aliases)]),critical=False)
            .sign(ca_key,hashes.SHA256()))
    pem = serialization.Encoding.PEM
    root = ca.public_bytes(pem)
    (directory/"privkey.pem").write_bytes(key.private_bytes(pem,serialization.PrivateFormat.PKCS8,
                                                            serialization.NoEncryption()))
    (directory/"fullchain.pem").write_bytes(leaf.public_bytes(pem)+root)
    return root, leaf.fingerprint(hashes.SHA256()).hex()
