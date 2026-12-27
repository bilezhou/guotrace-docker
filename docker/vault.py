"""Application-owned parcel storage. There is no raw session read API."""
import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import secrets
import ssl
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


def replace(path: Path, data: bytes):
    tmp = path.with_suffix(".new")
    with tmp.open("wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Vault:
    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = self.path / "accounts.enc"
        key = self.path / "private.key"
        if not key.exists() and not self.db.exists():
            replace(key, Fernet.generate_key())
        self.cipher = Fernet(key.read_bytes())
        self.accounts = json.loads(self.cipher.decrypt(self.db.read_bytes())) if self.db.exists() else {}

    def put(self, key, value):
        # Serialize then replace; a failed validation or write never changes active data.
        next_state = dict(self.accounts)
        if value is None:
            next_state.pop(key, None)
        else:
            next_state[key] = value
        replace(self.db, self.cipher.encrypt(json.dumps(next_state, ensure_ascii=False).encode()))
        self.accounts = next_state


def tls(path, host):
    custom = path / "custom"
    crt, key = custom / "fullchain.pem", custom / "privkey.pem"
    if not (key.exists() and crt.exists()):
        if custom.is_dir():
            print("Custom certificate incomplete. Expect fullchain.pem and privkey.pem in the mounted custom directory.")
        # local.* keeps working for certificate mounts used before custom.* existed.
        crt, key = path / "local.crt", path / "local.key"
    ips = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address(host)}
    if not (key.exists() and crt.exists()):
        private = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "GuoTrace LAN")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
                .public_key(private.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1))
                .not_valid_after(now + dt.timedelta(days=360))
                .add_extension(x509.SubjectAlternativeName(
                    [x509.DNSName("localhost"), *(x509.IPAddress(ip) for ip in ips)]), critical=False)
                .sign(private, hashes.SHA256()))
        replace(key, private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
        replace(crt, cert.public_bytes(serialization.Encoding.PEM))
    print("GuoTrace HTTPS SHA256", x509.load_pem_x509_certificate(crt.read_bytes()).fingerprint(hashes.SHA256()).hex())
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(crt, key)
    return ctx
