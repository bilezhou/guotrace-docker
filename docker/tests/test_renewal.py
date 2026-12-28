"""Exercise scheduled recovery using isolated profiles and synthetic provider replies."""
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from carrier import fingerprint
from engine.api import (CainiaoRateLimitError, CainiaoSessionExpired, CainiaoTokenError,
                        CainiaoVerificationRequired)
from server import Manager, visible
from workspace import Workspace


EMPTY = {"data": {"packages": [], "totalPage": 1}}
OLD = {"cookie": "unb=demo; cookie2=fixture; _m_h5_tk=before_1"}
NEW = {"cookie": "unb=demo; cookie2=fixture; _m_h5_tk=after_2"}


class TestPortalRecovery(IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.manager = Manager(self.base)
        self.profile = "a" * 64
        self.folder = self.base / ("guotrace-jd-" + self.profile)
        self.folder.mkdir()
        (self.folder / "fixture").write_text("original")
        self.resumed = []
        self.result = NEW
        self.seed()

        async def portal(flow, previous):
            self.assertEqual(previous, self.profile)
            self.resumed.append(flow.profile)
            flow.directory.mkdir()
            (flow.directory / "fixture").write_text("renewed")
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

        self.enterContext(patch.object(Workspace, "resume_orders", portal))

    def seed(self, site="cainiao", **values):
        account = dict(id="a", name="演示", site=site, method="web", profile=self.profile,
                       enabled=True, creds=OLD, uid=fingerprint(site, OLD), changed=10, last=20,
                       state="ok", rows=[{"title": "cached", "parcel_id": "old"}],
                       notes={"old": "memo"}, hidden=["hidden"], follow_all=True)
        self.manager.store.put("a", {**account, **values})

    def persisted(self):
        return Manager(self.base).accounts["a"]

    def assert_intact(self):
        a = self.persisted()
        self.assertEqual((a["profile"], a["creds"], a["changed"], a["last"]), (self.profile, OLD, 10, 20))
        self.assertEqual(a["rows"][0]["title"], "cached")
        self.assertEqual((self.folder / "fixture").read_text(), "original")
        self.assertEqual(list(self.base.glob("guotrace-jd-*")), [self.folder])

    async def test_recover_once_and_commit_verified_profile(self):
        with patch("engine.api.CainiaoClient._async_call", side_effect=[CainiaoTokenError(), EMPTY]) as api:
            self.assertTrue(self.manager.schedule("a"))
            await self.manager.jobs["a"]
        a = self.persisted()
        self.assertEqual(a["state"], "ok")
        self.assertEqual(api.await_count, 2)
        self.assertEqual(self.resumed, [a["profile"]])
        self.assertFalse(self.folder.exists())
        self.assertEqual((self.base / ("guotrace-jd-" + a["profile"]) / "fixture").read_text(), "renewed")
        self.assertEqual(a["creds"], NEW)
        self.assertGreater(a["changed"], 10)
        self.assertEqual((a["notes"], a["hidden"], a["follow_all"]), ({"old": "memo"}, ["hidden"], True))
        self.assertNotIn("after_2", str(visible(a)))
        self.assertNotIn(a["profile"], str(visible(a)))

    async def test_other_logins_and_paused_accounts_never_open_the_browser(self):
        for fields in (dict(method="cookie"), dict(method="qr"), dict(enabled=False),
                       dict(state="verify"), dict(profile=""), dict(profile="../not-a-profile")):
            with self.subTest(fields=fields):
                self.seed(**fields)
                with patch("engine.api.CainiaoClient._async_call", side_effect=CainiaoTokenError()) as api:
                    await self.manager.sync("a")
                    self.assertEqual(api.await_count, 1)
        self.assertEqual(self.resumed, [])

    async def test_login_verification_and_limits_do_not_trigger_recovery(self):
        for error, state in ((CainiaoVerificationRequired, "verify"), (CainiaoRateLimitError, "limit"),
                             (CainiaoSessionExpired, "expired")):
            for during in (False, True):
                with self.subTest(error=error, during=during):
                    self.seed()
                    responses = ([CainiaoTokenError()] if during else []) + [error("DO-NOT-LOG")]
                    n = len(self.resumed)
                    with patch("engine.api.CainiaoClient._async_call", side_effect=responses):
                        await self.manager.sync("a")
                    a = self.persisted()
                    self.assertEqual(a["state"], state)
                    self.assertNotIn("DO-NOT-LOG", a["message"])
                    self.assertEqual(len(self.resumed), n + int(during))
                    self.assert_intact()

    async def test_reject_other_account_or_unchanged_login_before_query(self):
        for result in ({"cookie": "unb=other; cookie2=wrong"}, {"cookie": OLD["cookie"] + "; ui=other"}):
            self.seed()
            self.result = result
            with patch("engine.api.CainiaoClient._async_call", side_effect=[CainiaoTokenError(), EMPTY]) as api:
                await self.manager.sync("a")
                self.assertEqual(api.await_count, 1)
            self.assert_intact()
        self.assertEqual(len(self.resumed), 2)

    async def test_cooldown_survives_restart_and_does_not_delay_normal_sync(self):
        with patch("engine.api.CainiaoClient._async_call", side_effect=CainiaoTokenError()) as api:
            for now, attempts in [(10000, 1), (11800, 1), (13600, 2)]:
                with patch("server.NOW", return_value=now):
                    await Manager(self.base).sync("a")
                    self.assertEqual(len(self.resumed), attempts)
                    self.assertEqual(self.persisted()["state"], "token_refresh")
                    self.assert_intact()
            self.assertEqual(api.await_count, 5)

    async def test_failed_write_never_removes_the_original(self):
        with patch("engine.api.CainiaoClient._async_call", side_effect=[CainiaoTokenError(), EMPTY]), \
                patch.object(self.manager.store, "put", side_effect=OSError()):
            with self.assertRaises(OSError):
                await self.manager.sync("a")
        self.assert_intact()

    async def test_taobao_uses_its_own_saved_website(self):
        self.seed("taobao")
        with patch("engine.api.CainiaoClient._async_call", side_effect=[CainiaoTokenError(), EMPTY]):
            await self.manager.sync("a")
        a = self.persisted()
        self.assertEqual((a["state"], a["site"], a["creds"]), ("ok", "taobao", NEW))
        self.assertEqual(self.resumed, [a["profile"]])

    async def test_portal_error_keeps_original_and_explains_next_step(self):
        self.result = CainiaoTokenError("DO-NOT-LOG")
        with patch("engine.api.CainiaoClient._async_call", side_effect=CainiaoTokenError()) as api:
            await self.manager.sync("a")
            self.assertEqual(api.await_count, 1)
        self.assert_intact()
        a = self.persisted()
        self.assertEqual(a["state"], "token_refresh")
        self.assertIn("每小时", a["message"])
        self.assertNotIn("DO-NOT-LOG", a["message"])

    async def test_partial_snapshot_does_not_replace_a_known_login(self):
        old = self.manager.accounts["a"]
        with patch("server.read_account", side_effect=[
                CainiaoTokenError(), {**old, "creds": NEW, "state": "partial"}]):
            await self.manager.sync("a")
        self.assert_intact()
        self.assertEqual(self.persisted()["state"], "token_refresh")

    async def test_first_page_success_does_not_need_a_browser(self):
        with patch("engine.api.CainiaoClient._async_call", return_value=EMPTY) as api:
            await self.manager.sync("a")
        self.assertEqual(self.persisted()["state"], "ok")
        self.assertEqual(api.await_count, 1)
        self.assertFalse(self.resumed)
