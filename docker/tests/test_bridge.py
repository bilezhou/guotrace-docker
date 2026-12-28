import asyncio
import hashlib
import io
import json
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock
import zipfile

from aiohttp.test_utils import TestServer, TestClient
from PIL import Image
from server import Manager, WebSession, build
from vault import tls
from workspace import Workspace, frame_ready, Notice
from bridge_api import Bridge


class TestBridge(IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.m = Manager(self.root)
        tls(self.root, "127.0.0.1")

    async def test_duplicate_pickup_product_only_in_overview(self):
        br = self.m.bridge
        number = "TEST00001234"
        image = "https://images.example.org/item.jpg"
        row = dict(parcel_id="p", tracking_number=number, canonical_status="ready_for_pickup",
                   latest_time="2026-12-20 16:00:00", title="示例商品", image_url=image)
        shop = dict(id="shop", site="pdd", name="商城", rows=[row], notes={"p":"PRIVATE"})
        scan = dict(row, tracking_number=number.lower(), title="快递包裹", image_url="", pickup_code="DEMO-15")
        station = dict(id="station", site="cainiao", name="驿站", rows=[scan])
        data = {"shop":shop, "station":station}
        br.issue(False)
        summary = br.snapshot(data)
        self.assertEqual(len(summary["items"]), 1)
        self.assertNotIn("title", summary["items"][0])
        br.issue(True)
        for source in (data, dict(reversed(list(data.items())))):
            result = br.snapshot(source)
            merged, = result["items"]
            self.assertEqual(merged["entry_id"], "station")
            self.assertEqual(merged["title"], row["title"])
            self.assertEqual(merged["image_url"], image)
            self.assertEqual(merged["pickup_code"], "DEMO-15")
            local = {a["id"]:a["items"][0] for a in result["accounts"]}
            self.assertEqual(local["station"]["title"], "快递包裹")
            self.assertNotIn("image_url", local["station"])
            self.assertFalse(local["shop"]["pickup_code"])
            self.assertNotIn("PRIVATE", json.dumps(result))
        shop["hidden"] = ["p"]
        self.assertNotIn(image, json.dumps(br.snapshot(data)))
        shop["hidden"] = []
        row["image_url"] = image + "?token=PRIVATE"
        self.assertNotIn("image_url", br.snapshot(data)["items"][0])
        for mask in ("*****", "＊＊＊", "•", "…", "····"):
            with self.subTest(mask=mask):
                row["tracking_number"] = scan["tracking_number"] = "TEST" + mask + "234"
                items = br.snapshot(data)["items"]
                self.assertEqual(len(items), 2)
                self.assertEqual(len({item["watch_id"] for item in items}), 2)

    async def test_scopes_and_duplicates(self):
        row = dict(parcel_id="p",title="Sample",tracking_number="AA11111222",masked_tracking_number="AA*****22",
                   latest_time="2026-02-01",pickup_code="PICKUP",pickup_station="STATION",canonical_status="ready_for_pickup",
                   latest_event="PRIVATE",timeline=[{"text":"PRIVATE"}])
        data={}
        for aid in ("a","b"):
            data[aid]=dict(id=aid,site="test",name="Test",state="ok",creds={"cookie":"PRIVATE"},
                 notes={"p":"PRIVATE"},hidden=["hidden"],rows=[row,dict(row,parcel_id="hidden",title="HIDDEN"),
                 dict(row,parcel_id="old",canonical_status="delivered",latest_time="2002-01-01",title="OLD")])
        br=self.m.bridge
        old=br.issue(False)["key"]
        first=br.snapshot(data)
        self.assertEqual(len(first["items"]),1)
        self.assertNotIn("PICKUP",json.dumps(first))
        self.assertNotIn("Sample",json.dumps(first))
        new=br.issue(True)["key"]
        self.assertFalse(br.valid("Bearer "+old))
        br=Bridge(self.root)
        self.assertTrue(br.valid("Bearer "+new))
        self.assertNotIn(new,br.path.read_text())
        result=br.snapshot(data)
        self.assertEqual(result["instance"],first["instance"])
        self.assertEqual(result["items"][0]["pickup_code"],"PICKUP")
        for bad in ("PRIVATE","AA11111222","OLD","HIDDEN"):
            self.assertNotIn(bad,json.dumps(result))
        br.revoke()
        self.assertFalse(Bridge(self.root).valid("Bearer "+new))

    async def test_full_tracking_requires_new_explicit_grant(self):
        br=self.m.bridge
        row=dict(parcel_id="p",tracking_number="Abc12345",masked_tracking_number="Abc***45",canonical_status="in_transit")
        data={"a":dict(id="a",name="Test",rows=[row,dict(row,parcel_id="x",tracking_number="Ab***45")])}
        for scope,flag in [(False,True),(True,False),(True,"true"),(True,1)]:
            old=br.issue(scope,full_tracking=flag)["key"]
            self.assertNotIn("Abc12345",json.dumps(br.snapshot(data)))
        grant=br.issue(True,full_tracking=True)
        self.assertFalse(br.valid("Bearer "+old))
        fresh=Bridge(self.root)
        self.assertTrue(fresh.info()["full_tracking"])
        snap=fresh.snapshot(data)
        for group in (snap,snap["accounts"][0]):
            self.assertEqual(group["items"][0]["tracking_number"],"Abc12345")
            self.assertNotIn("tracking_number",group["items"][1])
        fresh.issue(True)
        self.assertNotIn("Abc12345",json.dumps(fresh.snapshot(data)))
        self.assertFalse(fresh.valid("Bearer "+grant["key"]))

    async def test_completed_history_scope(self):
        from unittest.mock import patch
        br=self.m.bridge
        recent=dict(parcel_id="new",canonical_status="delivered",tracking_number="NEW",sort_time=100*86400)
        old=dict(recent,parcel_id="old",tracking_number="OLD",sort_time=80*86400)
        active=dict(old,canonical_status="in_transit",tracking_number="ACTIVE")
        data={"a":dict(id="a",name="A",hidden=["hidden"],rows=[recent,old,active,dict(old,parcel_id="hidden",tracking_number="SECRET")]),
              "b":dict(id="b",name="B",rows=[dict(old,sort_time=75*86400,canonical_status="in_transit")])}
        with patch('bridge_api.time.time',return_value=114*86400), patch('bridge_api.display_rows',side_effect=lambda a,t:a['rows']):
            for days,count in [(0,1),(3,1),(7,1),(14,2),(30,2),(-1,3)]:
                br.issue(True,full_tracking=True,completed_days=days)
                snap=Bridge(self.root).snapshot(data)
                self.assertEqual(snap["completed_days"],days)
                self.assertEqual(len(snap["items"]),count)
                self.assertNotIn("SECRET",json.dumps(snap))
                self.assertIn("ACTIVE",json.dumps(snap["items"]))
            br._save({"details":False})
            self.assertEqual(len(br.snapshot(data)["items"]),2)
            self.assertFalse(br.info()["full_tracking"])
            for value in [True,False,-2,100,"14",None]:
                with self.assertRaises(ValueError):
                    br.issue(True,completed_days=value)

    async def test_http_read_only(self):
        app=build(self.m,hashlib.sha256(b'test').hexdigest(),'127.0.0.1','18445')
        async with TestClient(TestServer(app)) as c:
            path='/api/v1/parcels'
            self.assertEqual((await c.get('/ha-bridge.zip')).status,401)
            self.assertEqual((await c.get(path)).status,401)
            headers={'Origin':'https://127.0.0.1:18445','Host':'127.0.0.1:18445','X-GuoTrace':'1'}
            self.m.sessions["demo"]=WebSession.start(60)
            headers["Cookie"]="__Host-gt_session=demo"
            self.assertEqual((await c.get(path,headers=headers)).status,401)
            r=await c.post('/api/ha_create',headers=headers,json={"details":True})
            key=(await r.json())["key"]
            zipdata=await (await c.get('/ha-bridge.zip',headers=headers)).read()
            with zipfile.ZipFile(io.BytesIO(zipdata)) as z:
                self.assertIn("custom_components/guotrace_bridge/manifest.json",z.namelist())
                for name, size in (("icon.png", 256), ("icon@2x.png", 512)):
                    with Image.open(io.BytesIO(z.read("custom_components/guotrace_bridge/brand/" + name))) as icon:
                        self.assertEqual((icon.format, icon.mode, icon.size), ("PNG", "RGBA", (size, size)))
                        icon.verify()
                self.assertFalse(any('.env' in name or 'private' in name for name in z.namelist()))
            token={'Authorization':'Bearer '+key}
            r=await c.get(path,headers=token)
            self.assertEqual(r.status,200)
            self.assertEqual((await r.json())["accounts"],[])
            del headers['Cookie']
            for api in ('sync','ha_create','list','ha_revoke','begin'):
                r=await c.post('/api/'+api,headers={**headers,**token},json={})
                self.assertEqual(r.status,401)

    async def test_slow_frame(self):
        w=Workspace(self.root,"demo","jd","web","test","")
        w.context=MagicMock()
        w._screen=AsyncMock(side_effect=[TimeoutError(),{"image":"sample"}])
        self.assertTrue((await w.screen({}))["pending"])
        self.assertEqual((await w.screen({}))["image"],"sample")
        w._screen=AsyncMock(side_effect=Notice('安全边界'))
        with self.assertRaises(Notice):
            await w.screen({})

    async def test_blank_frame(self):
        img=Image.new("RGB",(1220,790),"#f6f7f9")
        for ready in (False,True):
            if ready:img.paste("black",(400,310,500,410))
            f=io.BytesIO()
            img.save(f,format='JPEG')
            self.assertEqual(frame_ready(f.getvalue()),ready)

    async def test_jd_approval_and_invalid_tab(self):
        w=Workspace(self.root,"owner","jd","web","test","")
        w.context=MagicMock()
        page=MagicMock(url="chrome-error://chromewebdata/")
        w.context.pages=[page]
        w.context.cookies=AsyncMock(return_value=[])
        w.home=AsyncMock()
        for _ in range(3):
            self.assertTrue((await w.screen({}))['pending'])
        w.home.assert_awaited_once()
        w.context.cookies.return_value=[dict(name="pin",value="demo"),dict(name="thor",value="TEST")]
        result=await w.screen({})
        self.assertEqual(result,{'stage':'authorized','url':'order.jd.com'})
        w.started_with=await w._jd_binding()
        with self.assertRaises(Notice):
            await w.screen({})
        w.home.assert_awaited_once()
        self.assertFalse(w.committed)
        w.context.new_cdp_session.assert_not_called()
