"""Regression tests using only synthetic, isolated packages."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase

from bridge_api import city_route
from server import Manager

spec = importlib.util.spec_from_file_location(
    "changes",Path(__file__).resolve().parents[1]/"bridge/custom_components/guotrace_bridge/changes.py"
)
changes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(changes)


class Reminders(TestCase):
    def setUp(self):
        self.t = changes.Tracker()
        self.rows = []
        self.accounts = [dict(id="a",state="ok")]
        self.row = dict(watch_id="gt_test",entry_id="a",group="in_transit",canonical_status="in_transit")

    def update(self):
        return self.t.update({"items":self.rows},self.accounts)

    def test_first_read_progress_arrival_and_code(self):
        self.rows = [self.row]
        self.assertFalse(self.update())
        self.row["followed"] = True
        self.assertFalse(self.update())
        self.row.update(scan_ref="new")
        self.assertEqual(self.update()[0]["change"],"progress")
        self.row.update(group="ready_for_pickup",canonical_status="ready_for_pickup",pickup_station="示例快递柜")
        self.assertEqual(self.update()[0]["milestone"],"locker")
        self.row["pickup_code"] = "DEMO123"
        event = self.update()
        self.assertEqual(event[0]["change"],"code")
        self.assertNotIn("DEMO123",str(event))
        self.assertFalse(self.update())

    def test_no_history_or_restored_replay(self):
        self.update()
        self.rows = [self.row,dict(self.row,group="done",canonical_status="delivered",watch_id="older")]
        self.assertEqual(len(self.update()),1)
        self.rows = []
        self.assertFalse(self.update())
        self.rows = [self.row]
        self.assertFalse(self.update())
        self.accounts[0]["state"] = "expired"
        self.row.update(scan_ref="retry")
        self.assertFalse(self.update())
        self.accounts[0]["state"] = "ok"
        self.row.update(scan_ref="success")
        self.assertFalse(self.update())
        self.t.reset()
        self.assertFalse(self.update())

    def test_new_account_and_duplicate_change(self):
        self.rows = [self.row]
        self.update()
        self.accounts.append(dict(id="b",state="ok"))
        self.rows.append(dict(self.row,watch_id="other",entry_id="b"))
        self.assertFalse(self.update())
        self.row.update(entry_id="b",scan_ref="other view")
        self.assertFalse(self.update())
        self.row["canonical_status"] = "out_for_delivery"
        self.assertEqual(self.update()[0]["change"],"status")

    def test_duplicate_visibility_changes_are_not_delivery_events(self):
        transit = dict(self.row, entry_id="b", latest_time="2026-12-25 11:00")
        arrived = dict(self.row, group="ready_for_pickup", canonical_status="ready_for_pickup",
                       latest_time="2026-12-25 12:00", pickup_code="SECRET")
        self.accounts = [dict(id="a",state="ok",items=[arrived]), dict(id="b",state="ok",items=[transit])]
        self.rows = [arrived]
        self.assertFalse(self.update())
        self.accounts[0]["items"] = []
        self.rows = [transit]
        self.assertFalse(self.update())
        self.accounts[0]["items"] = [arrived]
        self.rows = [arrived]
        self.assertFalse(self.update())
        transit.update(group="done", canonical_status="delivered", latest_time="2026-12-25 13:00")
        self.rows = [transit]
        self.assertEqual([event["status"] for event in self.update()], ["delivered"])
        self.assertNotIn("SECRET", str(vars(self.t)))

    def test_scan_is_not_destination(self):
        row = dict(timeline=[dict(text="快件已离开【杭州市转运中心】，发往宁波市"),
                             dict(text="快件已抵达上海市转运中心")],
                   latest_event="预计明日送达", latest_location="宁波市")
        self.assertEqual(city_route(row),["上海","杭州"])
        self.assertEqual(city_route(dict(latest_event="收件地址：北京路")),[])
        self.assertEqual(city_route(dict(latest_event="发往广州市",latest_location="广州")),[])


class WatchSettings(IsolatedAsyncioTestCase):
    async def test_default_override_and_privacy(self):
        with TemporaryDirectory() as temp:
            m = Manager(temp)
            m.bridge.state={"instance":"demo","digest":"x","details":True}
            for aid in ("a","b"):
                row=dict(parcel_id="p"+aid,canonical_status="in_transit",tracking_number="SAMPLE101",
                         latest_event="到达上海市分拨中心，电话1234567",latest_location="上海市某街")
                m.store.put(aid,dict(id=aid,name=aid,site="jd",rows=[row],state="ok",enabled=True))
            await m.request("edit",{"id":"a","follow_all":True},"demo")
            def snapshot():
                return m.bridge.snapshot(m.accounts)
            initial=snapshot()
            self.assertEqual(len(initial["items"]),1)
            self.assertTrue(initial["items"][0]["followed"])
            self.assertEqual(initial["items"][0]["route_cities"],["上海"])
            self.assertEqual(len({a["items"][0]["watch_id"] for a in initial["accounts"]}),1)
            for raw in ["SAMPLE101","1234567","某街"]:
                self.assertNotIn(raw,json.dumps(initial,ensure_ascii=False))
            for value,expected in [(False,False),(True,True),(None,True)]:
                await m.request("watch",{"id":"a","parcel":"pa","value":value},"demo")
                self.assertIs(snapshot()["items"][0]["followed"],expected)
            self.assertNotIn("pa",Manager(temp).accounts["a"]["watch"])
            m.bridge.state["details"]=False
            for key in ("watch_id","followed","scan_ref","上海"):
                self.assertNotIn(key,json.dumps(snapshot(),ensure_ascii=False))
