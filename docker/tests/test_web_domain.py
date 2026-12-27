"""Use synthetic origins, credentials and short-lived local test certificates only."""
import asyncio
import hashlib
import os
import ssl
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer
from cryptography.exceptions import UnsupportedAlgorithm
from domain_fixture import certificate

from server import COOKIE, Manager, build
from supervisor_start import options_env
from vault import tls


DOMAIN = "parcel.example.test"
LAN = "192.168.1.20"


class WebDomain(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.manager = Manager(self.path)
        self.digest = hashlib.sha256(b"example").hexdigest()
        self.settings = patch.dict(os.environ, WEB_ORIGIN="", WEB_TLS_DIR="")
        self.settings.start()
        self.addCleanup(self.settings.stop)

    async def client(self, origin="", port=18445):
        with patch.dict(os.environ, WEB_ORIGIN=origin):
            app = build(self.manager, self.digest, LAN, port)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def request(self, client, host, origin, action="unlock", **headers):
        base = {"Origin":origin, "Host":host, "X-GuoTrace":"1"}
        return await client.post("/api/"+action, json={"key":"example"}, headers={**base, **headers})

    async def test_domain_login_and_bridge_keep_direct_ip(self):
        client = await self.client("https://Parcel.Example.test:443/")
        for host, origin in [(DOMAIN, "https://"+DOMAIN), (DOMAIN+":443", "https://"+DOMAIN),
                             (LAN+":18445", "https://"+LAN+":18445")]:
            with self.subTest(host=host):
                response = await self.request(client, host, origin)
                self.assertEqual(response.status, 200)
                session = response.cookies[COOKIE]
                self.assertTrue(session["secure"] and session["httponly"])
                self.assertFalse(session["domain"])
                self.assertEqual(session["samesite"], "Strict")
                info = await self.request(client, host, origin, "ha_status", Cookie=COOKIE+"="+session.value)
                self.assertEqual((await info.json())["local_address"], "https://"+LAN+":18445")

    async def test_only_explicit_origin_and_actual_host(self):
        origin = "https://"+DOMAIN+":9443"
        client = await self.client(origin)
        for host, source in [(DOMAIN, "https://"+DOMAIN), (DOMAIN, origin),
                             (LAN+":18445", origin), (DOMAIN+":9443", "https://"+LAN+":18445"),
                             (DOMAIN+":9443", "null"), (DOMAIN+":9443", ""),
                             (DOMAIN+":9443", origin+"/"), (DOMAIN+":9443", "http://"+DOMAIN+":9443"),
                             (DOMAIN+":9443", "https://"+DOMAIN+".other.test:9443"),
                             (DOMAIN+":9443", "https://test@"+DOMAIN+":9443")]:
            with self.subTest(host=host, origin=source):
                response = await self.request(client, host, source, **{"X-Forwarded-Host":DOMAIN+":9443"})
                self.assertEqual(response.status, 403)
                self.assertNotIn(COOKIE, response.cookies)
        headers = [("Host",DOMAIN+":9443"), ("Origin",origin), ("X-GuoTrace","1")]
        for bad in [headers+[("Origin",origin)],headers[:-1]]:
            response = await client.post("/api/unlock", json={"key":"example"}, headers=bad)
            self.assertEqual(response.status, 403)
        self.assertFalse(self.manager.sessions)
        self.assertEqual((await self.request(client,DOMAIN+":9443",origin)).status, 200)

    async def test_lan_default_only_and_port_443(self):
        client = await self.client(port=443)
        self.assertEqual((await self.request(client,DOMAIN,"https://"+DOMAIN)).status, 403)
        self.assertEqual((await self.request(client,LAN,"https://"+LAN)).status, 200)

    async def test_multiple_addresses_require_matching_host_and_port(self):
        explicit = [DOMAIN, DOMAIN+":18445", "backup.home.arpa:9443"]
        client = await self.client("https://"+DOMAIN+":443, https://"+DOMAIN+":18445/, https://BACKUP.home.arpa:9443")
        for host in explicit:
            for origin in explicit:
                with self.subTest(host=host, origin=origin):
                    response = await self.request(client, host, "https://"+origin)
                    self.assertEqual(response.status, 200 if host == origin else 403)
        for other in ("backup.home.arpa", "backup.home.arpa:18445", DOMAIN+":9443"):
            self.assertEqual((await self.request(client, other, "https://"+other)).status, 403)

    def test_invalid_address_in_list_invalidates_entire_configuration(self):
        for bad in ("", "http://bad.example.com", "https://*.example.test", "https://a.test:0443",
                    "https://a.test/path", "https://a.test\n", "https://a.test,,https://b.test"):
            with self.subTest(bad=bad), patch.dict(os.environ, WEB_ORIGIN="https://"+DOMAIN+", "+bad):
                with self.assertRaisesRegex(ValueError, "WEB_ORIGIN"):
                    build(self.manager, self.digest, LAN, 18445)

    def local_chain(self, name):
        chain = certificate(self.path, name)
        (self.path/"fullchain.pem").rename(self.path/"local.crt")
        (self.path/"privkey.pem").rename(self.path/"local.key")
        return chain

    async def test_domain_cert_selects_only_configured_names_and_protects_all_during_rotation(self):
        fallback = "unlisted.example.test"
        fallback_ca, _ = self.local_chain(fallback)
        context = tls(self.path, LAN)
        names = (DOMAIN, "mirror.example.test")
        origins = ",".join("https://"+name for name in names)
        keys = self.path/"web"
        keys.mkdir()
        ca, _ = certificate(keys, "*.example.test")
        with patch.dict(os.environ, WEB_ORIGIN=origins, WEB_TLS_DIR=str(keys)):
            app = build(self.manager, self.digest, LAN, 18445, ssl_context=context)
        server = TestServer(app)
        self.addAsyncCleanup(server.close)

        async def connect(name, trust=ca):
            client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            client.load_verify_locations(cadata=trust.decode("ascii"))
            _, writer = await asyncio.open_connection(server.host, server.port, ssl=client, server_hostname=name)
            writer.close()
            await writer.wait_closed()

        with patch("web_access.CHECK_SECONDS", 0.05):
            await server.start_server(ssl=context)
            for name in names:
                await connect(name)
            # Both certs cover this hostname. Only the independent LAN chain is trusted here.
            await connect(fallback, fallback_ca)
            with self.assertLogs("web_access",level="WARNING") as log:
                certificate(keys, DOMAIN)  # Renewing a cert covering only the first hostname must fail.
                for _ in range(60):
                    await asyncio.sleep(.05)
                    if log.output:
                        break
            for name in names:
                await connect(name)
        with patch.dict(os.environ, WEB_ORIGIN=origins, WEB_TLS_DIR=str(keys)):
            with self.assertRaisesRegex(ValueError, "WEB_TLS_DIR"):
                build(self.manager, self.digest, LAN, 18445, ssl_context=context)

    def test_invalid_address_configuration(self):
        for bad in ("*", "https://*.test", "http://parcel.example.test", "https://example.test/path",
                    "https://example.test?key", "https://a@b.example", "https://127.0.0.1:80",
                    "https://a..test", "https://.a.test", "https://a.test:0", "https://a.test:65536",
                    "https://a.test:443:443", "https://a.test https://b.test", "https://a.test#x"):
            with self.subTest(origin=bad), patch.dict(os.environ, WEB_ORIGIN=bad):
                with self.assertRaisesRegex(ValueError, "WEB_ORIGIN"):
                    build(self.manager, self.digest, LAN, 18445)

    def test_supervisor_proxy_is_optional(self):
        opts = dict(lan_ip=LAN, admin_password="example-password-xyz")
        self.assertNotIn("WEB_ORIGIN", options_env(opts))
        settings = options_env(dict(opts, web_origin="https://"+DOMAIN))
        self.assertEqual(settings["WEB_ORIGIN"], "https://"+DOMAIN)
        self.assertNotIn("WEB_TLS_DIR", settings)

    async def test_domain_tls_and_renewal_leave_ip_and_ha_token_intact(self):
        context = tls(self.path, LAN)
        grant = self.manager.bridge.issue(True)["key"]
        keys = self.path / "certificates"
        keys.mkdir()
        root_ca, first = certificate(keys, DOMAIN)
        with patch.dict(os.environ, WEB_ORIGIN="https://"+DOMAIN, WEB_TLS_DIR=str(keys)):
            app = build(self.manager, self.digest, LAN, 18445, ssl_context=context)
        server = TestServer(app)
        self.addAsyncCleanup(server.close)
        with patch("web_access.CHECK_SECONDS", 0.05):
            await server.start_server(ssl=context)
            address = server.host, server.port

            async def peer(hostname, ca):
                client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                client.load_verify_locations(cadata=ca.decode("ascii"))
                _, writer = await asyncio.open_connection(*address, ssl=client, server_hostname=hostname)
                try:
                    raw = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
                    return hashlib.sha256(raw).hexdigest()
                finally:
                    writer.close()
                    await writer.wait_closed()

            local = (self.path/"local.crt").read_bytes()
            self.assertEqual(await peer("127.0.0.1",local), grant.split(".")[1])
            self.assertEqual(await peer(DOMAIN,root_ca), first)
            # A renewal tool may temporarily expose an incomplete pair.
            with self.assertLogs("web_access",level="WARNING") as log:
                (keys/"fullchain.pem").write_text("invalid",encoding="ascii")
                for _ in range(50):
                    await asyncio.sleep(.05)
                    if log.output:
                        break
            self.assertEqual(await peer(DOMAIN,root_ca), first)
            with self.assertLogs("web_access",level="INFO") as log:
                new_ca, second = certificate(keys, "*.example.test")
                for _ in range(60):
                    await asyncio.sleep(.05)
                    if any("INFO" in item for item in log.output):
                        break
            self.assertNotEqual(second, first)
            self.assertEqual(await peer(DOMAIN,new_ca), second)
            self.assertEqual(await peer("127.0.0.1",local), grant.split(".")[1])
            self.assertTrue(self.manager.bridge.valid("Bearer "+grant))
            self.assertEqual((self.path/"local.crt").read_bytes(),local)

    def test_domain_certificate_errors_do_not_overwrite_lan_files(self):
        context = tls(self.path, LAN)
        saved = [(self.path/name).read_bytes() for name in ("local.crt","local.key")]
        keys = self.path/"web"
        keys.mkdir()

        def refuse(origin):
            with patch.dict(os.environ, WEB_ORIGIN=origin,WEB_TLS_DIR=str(keys)):
                with self.assertRaisesRegex(ValueError, "WEB_"):
                    build(self.manager, self.digest, LAN, 18445, ssl_context=context)

        refuse("https://"+DOMAIN)
        certificate(keys, DOMAIN)
        refuse("")
        refuse("https://other.example.test")
        with patch("web_access.x509.load_pem_x509_certificate", side_effect=UnsupportedAlgorithm("test")):
            refuse("https://"+DOMAIN)
        certificate(keys, "*.example.test")
        refuse("https://second."+DOMAIN)
        (keys/"privkey.pem").write_bytes(saved[1])
        refuse("https://"+DOMAIN)
        certificate(keys, DOMAIN,expired=True)
        refuse("https://"+DOMAIN)
        self.assertEqual([(self.path/n).read_bytes() for n in ("local.crt","local.key")],saved)

    def test_existing_pem_chain_in_local_crt_pins_the_leaf(self):
        _, leaf = self.local_chain(DOMAIN)
        tls(self.path,LAN)
        self.assertEqual(self.manager.bridge.issue(True)["key"].split(".")[1],leaf)
