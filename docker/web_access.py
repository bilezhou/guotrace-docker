"""Explicit HTTPS origins in addition to the original LAN endpoint."""
import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import ssl
from stat import S_ISREG

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm

LOG = logging.getLogger(__name__)
CHECK_SECONDS = 60
_CERT_ERRORS = (OSError, ValueError, UnsupportedAlgorithm, x509.DuplicateExtension, x509.UnsupportedGeneralNameType)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def authority(host, port):
    return host if str(port) == "443" else f"{host}:{port}"


def web_authorities(value):
    """Reject the entire list on a typo. Never infer additional ports or subdomains."""
    if not value:
        return set()
    return {_web_authority(item.strip(" ")) for item in value.split(",")}


def _web_authority(value):
    match = re.fullmatch(r"https://([a-z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?/?",
                         value, re.IGNORECASE | re.ASCII)
    if match:
        host, port = match[1].lower(), int(match[2] or 443)
        labels = host.split(".")
        if (port <= 65535 and len(labels) > 1 and labels[-1][0:1].isalpha()
                and all(_LABEL.fullmatch(part) for part in labels)):
            return authority(host, port)
    raise ValueError("WEB_ORIGIN 请填写完整 HTTPS 地址，多个用英文逗号分隔，不要留空项或包含通配符、路径。")


def same_origin(headers, allowed):
    """Check the browser origin and the actual Host. Never infer trust from proxy headers."""
    origins, hosts = headers.getall("Origin", []), headers.getall("Host", [])
    if len(origins) != 1 or len(hosts) != 1:
        return False
    origin, host = origins[0], hosts[0]
    if not origin.isascii() or not host.isascii() or not origin.startswith("https://"):
        return False

    def normalize(value):
        value = value.lower()
        return value.removesuffix(":443") if value.count(":") == 1 else value

    target = normalize(host)
    return target in allowed and normalize(origin[8:]) == target


class DomainCertificate:
    """Serve a separate certificate only for the configured DNS name, leaving HA's pin intact."""

    def __init__(self, local, addresses, directory):
        if not addresses or not Path(directory).is_absolute() or local is None:
            raise ValueError("WEB_TLS_DIR 需要绝对路径和有效的 WEB_ORIGIN。")
        self.names = {address.partition(":")[0] for address in addresses}
        self.chain = Path(directory) / "fullchain.pem"
        self.key = Path(directory) / "privkey.pem"
        self.stamp = None
        try:
            self.refresh()
        except _CERT_ERRORS as error:
            raise ValueError("WEB_TLS_DIR 加载失败。请检查证书域名、有效期、文件权限和配套的未加密私钥。") from error
        local.sni_callback = self.select

    def select(self, connection, name, _context):
        if name and name.lower() in self.names:
            connection.context = self.context

    def files(self):
        files = (self.chain.stat(), self.key.stat())
        if not all(S_ISREG(info.st_mode) for info in files):
            raise ValueError("Certificate and key must be regular files")
        return tuple((info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) for info in files)

    def refresh(self):
        stamp = self.files()
        if stamp == self.stamp:
            return False
        leaf = x509.load_pem_x509_certificate(self.chain.read_bytes())
        now = datetime.now(timezone.utc)
        if not leaf.not_valid_before_utc <= now < leaf.not_valid_after_utc:
            raise ValueError("Certificate outside validity period")
        try:
            san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        except x509.ExtensionNotFound as error:
            raise ValueError("Missing subjectAltName") from error
        # A wildcard in a certificate covers only one label, never another allowed origin.
        covered = {item.lower() for item in san.get_values_for_type(x509.DNSName)}
        for name in self.names:
            wildcard = "*." + name.partition(".")[2]
            if name not in covered and (name.count(".") < 2 or wildcard not in covered):
                raise ValueError("Certificate must cover every name in WEB_ORIGIN")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.chain, self.key, password=b"")
        if stamp != self.files():
            raise ValueError("Certificate files changed while loading")
        self.context = context
        self.stamp = stamp
        return True

    async def monitor(self):
        warned = False
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            try:
                if await asyncio.to_thread(self.refresh):
                    LOG.info("网页域名证书已重新加载。")
                    warned = False
            except _CERT_ERRORS:
                if not warned:
                    LOG.warning("网页证书更新失败，保留上次证书。请检查 WEB_TLS_DIR 中的证书和私钥。")
                    warned = True

    async def lifecycle(self, app):
        task = asyncio.create_task(self.monitor())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
