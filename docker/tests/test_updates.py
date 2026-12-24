import asyncio
import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

from supervisor_start import options_env
from updates import DAY, VERSION, Updates, latest_version, numbers


class TestUpdates(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def test_version_numbers_and_installers(self):
        self.assertGreater(numbers("0.10.0"), numbers("0.3.0"))
        for value in (None, True, "-1.0.0", "0.3", "0.3.1<script>", "9"*500):
            with self.assertRaises(ValueError):
                numbers(value)
        root = Path(__file__).resolve().parents[1]
        self.assertIn(f'version: "{VERSION}"', (root/'config.yaml').read_text(encoding="utf8"))
        compose = (root.parent/'compose.yaml').read_text(encoding="utf8")
        self.assertIn("target: runtime", compose)
        self.assertIn("guotrace-standalone:${COMPOSE_PROJECT_NAME:-guotrace}-stable", compose)

    def test_supervisor_options(self):
        values = dict(lan_ip="192.168.1.20", admin_password="test-only-fake-secret")
        env = options_env(values)
        self.assertEqual(set(env), {"BIND_IP","PORT","ADMIN_SHA256","INTERVAL"})
        self.assertEqual(env["PORT"], "18445")
        self.assertNotIn(values["admin_password"], str(env))
        for invalid in [dict(lan_ip=ip) for ip in ("127.0.0.1","0.0.0.0","1.2.3.4","169.254.1.1","test")] + [
            dict(admin_password="tiny"),dict(interval_minutes=0),dict(web_port=True),
            dict(admin_password=" "*40),dict(web_port=65536),dict(interval_minutes=1.5)
        ]:
            with self.assertRaises(ValueError):
                options_env({**values, **invalid})

    async def test_opt_in_persistence_and_throttle(self):
        with patch("updates.latest_version",return_value="99.0.0") as fetch:
            u = Updates(self.directory)
            await u.check(scheduled=True)
            fetch.assert_not_called()
            self.assertTrue((await u.check(enabled=True))["available"])
            u = Updates(self.directory)
            self.assertTrue(u.info()["auto"])
            await asyncio.gather(u.check(scheduled=True), u.check())
            fetch.assert_awaited_once()
            u.attempt -= DAY
            await u.check(scheduled=True)
            self.assertEqual(fetch.await_count, 2)
            await u.check(enabled=False)
            u = Updates(self.directory)
            u.attempt -= DAY
            await u.check(scheduled=True)
            self.assertFalse(u.info()["auto"])
            self.assertEqual(fetch.await_count, 2)

    async def test_failure_keeps_last_success(self):
        u = Updates(self.directory)
        with patch("updates.latest_version",return_value=VERSION):
            info = await u.check()
            self.assertFalse(info["failed"] or info["available"])
        with patch("updates.latest_version",side_effect=TimeoutError), patch("updates.time.time",return_value=u.attempt+61):
            await u.check()
        restored = Updates(self.directory).info()
        self.assertTrue(restored["failed"])
        self.assertEqual(restored["latest"], VERSION)
        self.assertEqual(restored["checked"], info["checked"])

    async def test_bounded_anonymous_request(self):
        requests = []
        async def reply(request):
            requests.append(request.path)
            self.assertNotIn("Cookie", request.headers)
            self.assertNotIn("Authorization", request.headers)
            self.assertFalse(request.query)
            if request.path == "/redirect":
                raise web.HTTPFound("/valid")
            return web.Response(body=payload)
        app = web.Application()
        app.router.add_get("/{kind}",reply)
        async with TestServer(app) as server:
            valid = json.dumps(dict(domain="guotrace_bridge",version=VERSION)).encode()
            with patch("updates.SOURCE",str(server.make_url("/valid"))):
                payload = valid
                self.assertEqual(await latest_version(),VERSION)
                for payload in (b"[]",valid+b" "*8192,b"{}",valid.replace(b"guotrace_bridge",b"guotrace")):
                    with self.assertRaises(ValueError):
                        await latest_version()
            with patch("updates.SOURCE",str(server.make_url("/redirect"))):
                payload = valid
                with self.assertRaises(ValueError):
                    await latest_version()
                self.assertEqual(requests[-1],"/redirect")
