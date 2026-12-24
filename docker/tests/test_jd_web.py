"""Exercise domestic JD imports and partial order pages with synthetic data only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import Mock, patch

from carrier import failure, fingerprint, manual
from engine.api import parse_cookie_header
from engine.jd_render import read_orders
from engine.providers import WebOrderClient
from server import Manager, visible
from workspace import Notice, browser_login


DESKTOP = "pin=demo; thor=FAKE_DESKTOP; page=example"
MOBILE = "pt_key=FAKE_MOBILE; pt_pin=demo"
BOTH = DESKTOP + "; " + MOBILE


class ImportTests(TestCase):
    def test_select_only_the_requested_site(self):
        for raw, source, expected in [
            (BOTH, "auto", DESKTOP), (BOTH, "mobile", MOBILE), (MOBILE, "auto", MOBILE),
            (DESKTOP + "; pt_pin=demo", "desktop", DESKTOP),
            ("Request URL: https://trade.m.jd.com/order/orderlist_jdm.shtml\nCookie: " + BOTH, "auto", MOBILE),
            ("请求网址: https://order.jd.com/center/list.action\nCookie: " + BOTH, "auto", DESKTOP),
        ]:
            result = manual("jd", raw, jd_source=source)
            self.assertEqual(parse_cookie_header(result["cookie"]), parse_cookie_header(expected))
        values = [{"name": k, "value": v} for k, v in parse_cookie_header(BOTH).items()]
        self.assertEqual(browser_login("jd", values), manual("jd", DESKTOP))

    def test_incomplete_and_mixed_cookies_never_reach_the_network(self):
        for value, source in [
            ("pin=demo", "auto"), (DESKTOP, "mobile"), (MOBILE, "desktop"),
            (DESKTOP + "; pt_pin=other", "auto"), (BOTH + "; pt_key=second", "desktop"),
            ("Request URL: https://details.jd.com/normal/item.action\nCookie: " + BOTH, "desktop"),
            ("Request URL: https://trade.m.jd.com/order/orderlist_jdm.shtml\nCookie: " + BOTH, "desktop"),
            ("Request URL: https://order.jd.hk/center/list.action\nCookie: " + BOTH, "auto"),
            (DESKTOP, "unexpected"),
        ]:
            with self.assertRaises(Notice) as err:
                manual("jd", value, jd_source=source)
            state, message = failure(err.exception)
            self.assertNotEqual(state, "expired")
            self.assertNotIn("FAKE", message)
        with self.assertRaises(Notice):
            fingerprint("jd", {"cookie": DESKTOP + "; pt_pin=other"})


class OrderPages(TestCase):
    def test_partial_page_keeps_the_original_detail_index(self):
        cards = [{"i": 0, "status": "", "codes": []},
                 {"i": 1, "status": "待收货", "codes": []}]
        page = SimpleNamespace(view=lambda _: {"state": "orders", "rows": cards}, deadline=float("inf"))
        with patch("engine.jd_render.time.sleep"), patch("engine.jd_render._details",
                return_value={"codes": ["TEST123456"]}) as details:
            view = read_orders(page, 5)
        details.assert_called_once_with(page, 1)
        client = WebOrderClient(None, "jd", manual("jd", DESKTOP))
        snapshot = client._rendered_snapshot(view, "样例")
        self.assertTrue(snapshot.partial)
        self.assertEqual(snapshot.order_summary["visible"], 2)
        self.assertEqual(snapshot.order_summary["unresolved"], 1)
        self.assertEqual([p.tracking_number for p in snapshot.parcels], ["TEST123456"])

    def test_loading_and_verification_do_not_become_empty_orders(self):
        loading = {"state": "orders", "rows": [{"i": 0, "status": "", "codes": []}]}
        ready = {"state": "orders", "rows": [{"i": 0, "status": "待付款", "codes": []}]}
        with patch("engine.jd_render.time.sleep"):
            for sequence, expected in [([loading]*25, "incomplete"), ([loading]*3 + [ready]*2, "orders"),
                                       ([loading]*5 + [{"state": "check"}]*2, "check")]:
                result = read_orders(SimpleNamespace(view=Mock(side_effect=sequence)), 0)
                self.assertEqual(result["state"], expected)
                self.assertNotIn("skipped_cards", result)


class SyncTests(IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.manager = Manager(self.path)
        self.enterContext(patch.object(WebOrderClient, "_fetch", return_value=([], DESKTOP)))
        self.render = self.enterContext(patch("engine.providers._render_jd"))
        self.render.return_value = {"state": "orders", "rows": [
            {"status": "待收货", "codes": ["TEST123456"]}]}

    async def bind(self):
        response = await self.manager.auth("import", {
            "site": "jd", "text": BOTH, "name": "演示", "jd_source": "desktop"
        }, "local-test")
        self.assertEqual(response["count"], 1)
        account = self.manager.accounts[response["id"]]
        self.assertEqual(visible(account)["jd_site"], "desktop")
        self.assertNotIn("FAKE", json.dumps(visible(account)))
        self.assertEqual(self.render.call_args.args[0], parse_cookie_header(DESKTOP))
        return response["id"]

    async def test_ambiguous_orders_retain_cache_confirmed_empty_clears_it(self):
        aid = await self.bind()
        initial = self.manager.accounts[aid]
        for view in ({"state":"orders", "rows":[{"status":"已发货", "codes":[]}]},
                     {"state":"incomplete"}, {"state":"unsupported"}, {"state":"check"}):
            self.render.return_value = view
            await self.manager.sync(aid)
            result = Manager(self.path).accounts[aid]
            self.assertEqual(result["rows"], initial["rows"])
            self.assertEqual(result["last"], initial["last"])
            self.assertNotIn("FAKE", result["message"])
            self.assertIn(result["state"], {"error", "verify"})
        self.render.return_value = {"state":"empty", "rows":[]}
        await self.manager.sync(aid)
        final = self.manager.accounts[aid]
        self.assertEqual(final["rows"], [])
        self.assertIn("暂无订单", final["message"])

    async def test_only_pending_orders_are_still_visible(self):
        aid = await self.bind()
        self.render.return_value = {"state":"orders", "rows":[{"status":"等待发货", "title":"样例", "codes":[]}]}
        await self.manager.sync(aid)
        rows = self.manager.accounts[aid]["rows"]
        self.assertEqual([r["canonical_status"] for r in rows], ["pending_shipment"])
