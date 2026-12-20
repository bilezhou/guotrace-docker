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
from server import Manager, build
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

    async def test_http_read_only(self):
        app=build(self.m,hashlib.sha256(b'test').hexdigest(),'127.0.0.1','18445')
        async with TestClient(TestServer(app)) as c:
            path='/api/v1/parcels'
            self.assertEqual((await c.get('/ha-bridge.zip')).status,401)
            self.assertEqual((await c.get(path)).status,401)
            headers={'Origin':'https://127.0.0.1:18445','Host':'127.0.0.1:18445','X-GuoTrace':'1'}
            self.m.sessions["demo"]=asyncio.get_running_loop().time()+120
            headers["Cookie"]="__Host-gt_session=demo"
            self.assertEqual((await c.get(path,headers=headers)).status,401)
            r=await c.post('/api/ha_create',headers=headers,json={"details":True})
            key=(await r.json())["key"]
            zipdata=await (await c.get('/ha-bridge.zip',headers=headers)).read()
            with zipfile.ZipFile(io.BytesIO(zipdata)) as z:
                self.assertIn("custom_components/guotrace_bridge/manifest.json",z.namelist())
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
