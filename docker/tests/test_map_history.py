"""Map coverage using fictional scans, without provider network access."""
import asyncio
import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from bridge_api import Bridge, city_route
from carrier import read_account
from engine.api import CainiaoClient, CainiaoRateLimitError, CainiaoTokenError
from engine.models import TrackingEvent


class Routes(TestCase):
    def test_fill_between_anchors_and_order(self):
        points = [dict(text=f"快件到达{city}市，电话 PRIVATE", time=f"2026-12-12T0{n}:00:00")
                  for n, city in enumerate(["上海", "苏州", "杭州"])]
        for scans in (["上海", "杭州"], ["杭州", "上海"], ["杭州"], []):
            for series in (points, points[::-1]):
                row = dict(route_cities=scans, timeline=series, latest_event="已到南京市",
                           latest_time="2026-12-11T00:00:00")
                self.assertEqual(city_route(row), ["上海", "苏州", "杭州"])
        self.assertEqual(city_route(dict(route_cities=["上海", "杭州"],
                        timeline=[dict(text="快件到达苏州市")])), ["上海", "杭州"])

    def test_old_timeline_does_not_move_the_pin_back(self):
        row = dict(route_cities=["上海", "杭州"], latest_event="本人签收",
                   latest_time="2026-12-12T14:00:00",
                   timeline=[dict(text="已到苏州市", time="2026-12-11T10:00:00")])
        self.assertEqual(city_route(row), ["上海", "杭州"])
        self.assertEqual(city_route(dict(row, latest_event="到达宁波市")), ["上海", "杭州", "宁波"])

    def test_unknown_locations_and_predictions(self):
        for text, location in [("发往杭州市", "杭州市"), ("预计明日抵达苏州市", "苏州"),
                               ("已揽收", "预计到达杭州"), ("收件地址：南京路", ""),
                               ("客服热线", "上海路"), ("即将到达北京市", "北京")]:
            self.assertEqual(city_route(dict(latest_event=text, latest_location=location)), [])
        self.assertEqual(city_route(dict(latest_event="发往杭州市", latest_location="苏州")), ["苏州"])
        self.assertEqual(city_route(dict(latest_event="已到达了【南昌站】，下一站广州市")), ["南昌"])


class Backfill(IsolatedAsyncioTestCase):
    def setup_feed(self, active=1, closed=4):
        packages = [dict(mailNo=f"EXAMPLE{i:03}", latestTime="2026-12-20 16:00:00",
                         lastLogisticDetail="到达杭州市转运中心" if i < active else "本人已签收")
                    for i in range(active+closed)]
        self.calls = []
        self.errors = {}
        self.stalled = set()
        self.response = {"data":{"packages":packages, "totalPage":1}}

        async def detail(client, number):
            i = int(number[-3:])
            self.calls.append(i)
            if i in self.stalled:
                await asyncio.Event().wait()
            if i in self.errors:
                raise self.errors[i]
            return dict(mail_no=number, pickup_code="NOT-A-TICKET", raw_status="待取件",
                        timeline=[TrackingEvent(time="2026-12-19T10:00:00", text="到达苏州市")],
                        origin_city="上海", destination_city="杭州", route_cities=["上海", "苏州"])
        self.enterContext(patch.object(CainiaoClient, "_async_detail", detail))
        self.enterContext(patch.object(CainiaoClient, "_async_call", return_value=self.response))

    @staticmethod
    def account(site="cainiao"):
        return dict(id="example", name="测试", site=site, creds={"cookie":"unb=demo; cookie2=example"})

    async def test_mixed_and_restart(self):
        self.setup_feed()
        for site in ("cainiao", "taobao"):
            self.calls.clear()
            account = self.account(site)
            for expected in ([0, 1, 2], [0, 3, 4], [0]):
                account = await read_account(json.loads(json.dumps(account)))
                self.assertEqual(self.calls, expected)
                self.calls.clear()
            for i, row in enumerate(account["rows"]):
                self.assertEqual(row["canonical_status"], "delivered" if i else "in_transit")
                self.assertEqual(row["origin_city"], "上海")
                self.assertEqual(row["route_cities"], ["上海", "苏州"])
                self.assertEqual(len(row["timeline"]), 1)
                self.assertFalse(row["pickup_code"])
                self.assertEqual(row["latest_time"], "2026-12-20T16:00:00+08:00")

    async def test_history_does_not_displace_active_or_fetch_hidden(self):
        self.setup_feed(7, 4)
        account = await read_account(self.account())
        self.assertEqual(self.calls, list(range(6)))
        self.response["data"]["packages"] = self.response["data"]["packages"][7:]
        account["hidden"] = [account["rows"][7]["parcel_id"]]
        self.calls.clear()
        account = await read_account(account)
        self.assertEqual(self.calls, [8, 9, 10])
        self.assertFalse(account["rows"][0]["timeline"])

    async def test_slow_history_does_not_block_other_parcels_after_restart(self):
        self.setup_feed()
        for site in ("cainiao", "taobao"):
            self.stalled.add(1)
            account = self.account(site)
            for cycle, expected in enumerate(([0, 1], [0, 2, 3], [0, 4, 1], [0])):
                self.calls.clear()
                if cycle == 2:
                    self.stalled.clear()
                # Exercise real cancellation of the optional pass without waiting 12 seconds.
                with patch("carrier.asyncio", wraps=asyncio) as runtime:
                    runtime.timeout.side_effect = asyncio.timeout if cycle else lambda _: asyncio.timeout(0)
                    account = await read_account(json.loads(json.dumps(account)))
                self.assertEqual(self.calls, expected)
                self.assertEqual(account["state"], "ok")
                self.assertEqual(account["rows"][0]["canonical_status"], "in_transit")
                for row in account["rows"][1:]:
                    self.assertEqual(row["canonical_status"], "delivered")
                    self.assertFalse(row["pickup_code"])
            self.assertEqual(len(account["map_checked"]), 4)
            self.assertTrue(all(row["route_cities"] for row in account["rows"]))

    async def test_timeout_keeps_progress_and_skips_hidden_resume_target(self):
        self.setup_feed(1, 5)
        self.errors[2] = TimeoutError()
        account = await read_account(self.account())
        self.assertEqual(self.calls, [0, 1, 2])
        self.assertEqual(account["map_checked"], [account["rows"][1]["parcel_id"]])
        account["hidden"] = [account["rows"][3]["parcel_id"]]
        self.calls.clear()
        account = await read_account(account)
        self.assertEqual(self.calls, [0, 4, 5])
        self.assertFalse(account["rows"][3]["timeline"])
        self.errors.clear()
        self.calls.clear()
        account = await read_account(account)
        self.assertEqual(self.calls, [0, 2])
        self.assertEqual(len(account["map_checked"]), 4)
        with tempfile.TemporaryDirectory() as directory:
            bridge = Bridge(Path(directory))
            bridge.state = dict(instance="demo", digest="test", details=True, completed_days=-1)
            exported = bridge.snapshot({account["id"]: account})
        history = [row for row in exported["items"] if row["group"] == "done"]
        self.assertEqual(len(history), 4)
        self.assertTrue(all(row["route_cities"] == ["上海", "苏州"] for row in history))
        self.assertNotIn("map_after", json.dumps(exported))
        self.assertNotIn("NOT-A-TICKET", json.dumps(exported))

    async def test_outer_cancellation_is_not_a_history_timeout(self):
        self.setup_feed()
        self.errors[1] = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await read_account(self.account())
        self.assertEqual(self.calls, [0, 1])

    async def test_backfill_stops_after_limits(self):
        self.setup_feed()
        for error, state in [(CainiaoRateLimitError, "limit"), (CainiaoTokenError, "partial")]:
            self.errors[1] = error()
            self.calls.clear()
            account = await read_account(self.account())
            self.assertEqual(self.calls, [0, 1])
            self.assertEqual(account["state"], state)
            self.assertEqual(len(account["rows"]), 5)

    async def test_incomplete_pass_does_not_launch_history(self):
        self.setup_feed()
        self.errors[0] = CainiaoRateLimitError()
        result = await read_account(self.account())
        self.assertEqual(self.calls, [0])
        self.assertEqual(result["state"], "limit")
