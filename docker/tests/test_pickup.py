"""Only synthetic shipments. No account, browser session or carrier network needed."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from carrier import read_account
from engine.api import CainiaoClient
from engine.models import DetailRotation, Parcel, TrackingEvent
from engine.providers import PinduoduoClient, XiaomiClient, _OrderLookup
from pickup import MANUAL_TTL, DETAIL_TTL, reconcile
from server import Manager, visible
from vault import tls
from workspace import Notice


class Pickup(IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.manager = Manager(self.tmp.name)
        self.row = dict(parcel_id='p',entry_id='a',canonical_status='in_transit',
                        tracking_number='TEST00001234',title='示例',latest_time='2026-12-20 16:00:00')
        self.account = dict(id='a',name='样例',site='pdd',enabled=True,state='ok',rows=[self.row])
        self.manager.store.put('a',self.account)

    async def save(self, **kwargs):
        return await self.manager.request('ticket',dict(id='a',parcel='p',**kwargs),'fixture')

    async def test_station_instructions_without_station_name(self):
        for message in (
            '快件已送达【菜鸟-示例门店】，取件地址：服务中心，请及时取件。如遇取件码问题请联系快递员',
            '快件已送达，请出示手机号尾号取件',
            '请出示手机号***取件',
            '扫码取件或通过取件号取件',
            '您的快件已暂存，扫码取件或通过取件号取件',
        ):
            with self.subTest(message=message):
                parcel = Parcel("a", "样例", "TEST00001234", source="pdd", raw_status="已签收",
                                timeline=[TrackingEvent(time="2026-12-20 16:00:00", text=message)])
                parcel.refresh_status()
                row = parcel.as_dict()
                self.assertEqual(row["canonical_status"], "ready_for_pickup")
                self.assertEqual(row["pickup_code"], "")
                self.assertTrue(visible(dict(self.account, rows=[row]))["rows"][0]["can_add_ticket"])

    async def test_pdd_shop_scan_only_uses_available_matching_ticket(self):
        client = PinduoduoClient(None, {"cookie":"PDDAccessToken=demo; pdd_user_id=222"})
        ref = _OrderLookup("TEST00001234", "demo", None)
        parcel = Parcel("a", "样例", ref.tracking, source="pdd", raw_status="已签收")
        event = dict(time="2026-12-20 16:00:00", text="已送达【示例店】，取件地址：服务中心，请及时取件")
        shipping = dict(mailNo=ref.tracking, traces=[event])
        cabinet = dict(code="03-002", status="3")
        for data, expected in ((cabinet, "03-002"), ({}, ""), (dict(cabinet, status="4"), "")):
            store = dict(orderSn=ref.order_sn, traceData=dict(shipping=shipping), cabinetData=data)
            html = "window.rawData=" + json.dumps(dict(store=store))
            row = client._parse_order_shipment(html, parcel, ref).as_dict()
            self.assertEqual(row["canonical_status"], "ready_for_pickup")
            self.assertEqual(row["pickup_code"], expected)
        shipping["mailNo"] = "OTHER0000001"
        self.assertIsNone(client._parse_order_shipment("window.rawData=" + json.dumps(dict(store=store)), parcel, ref))

    async def test_pickup_instructions_do_not_reopen_or_anticipate(self):
        for message in (
            '快件已送达，本人已签收。如遇取件码问题请联系快递员',
            '快件已送达，收件人已取件，请及时取件',
            '已送达收件人，请及时取件',
            '已送达，快递员上门取件',
            '正在派送，送达后请出示手机号取件',
            '取件地址为服务中心，尚未入库，请及时取件',
            '已送达，若您需要扫码取件请咨询客服',
            '快件已送达【服务中心】',
        ):
            with self.subTest(message=message):
                parcel = Parcel("a", "样例", "TEST00001234", source="pdd", latest_event=message)
                parcel.refresh_status()
                self.assertNotEqual(parcel.as_dict()["canonical_status"], "ready_for_pickup")

    async def test_manual_is_account_local_persistent_and_reversible(self):
        self.manager.store.put('b',dict(self.account,id='b'))
        await self.save(code=' 003-010 ',station='东门')
        self.assertNotIn(b'003-010',self.manager.store.db.read_bytes())
        self.manager = Manager(self.tmp.name)
        a,b = (visible(self.manager.accounts[k]) for k in ('a','b'))
        self.assertEqual(a['rows'][0]['pickup_code'],'003-010')
        self.assertEqual(a['rows'][0]['canonical_status'],'ready_for_pickup')
        self.assertNotIn('local_tickets',a)
        self.assertNotIn('003-010',str(b))
        self.assertEqual(self.manager.accounts['a']['rows'][0],self.row)
        await self.save(code='0022')
        self.assertEqual(visible(self.manager.accounts['a'])['rows'][0]['pickup_code'],'0022')
        await self.save(remove=True)
        self.assertEqual(visible(self.manager.accounts['a'])['rows'][0]['canonical_status'],'in_transit')

    async def test_validation_and_stale_form(self):
        for code in ('',None,'<script>',self.row['tracking_number'],'01\n02','A'*33):
            with self.assertRaises(Notice):
                await self.save(code=code)
        for update in [dict(pickup_withheld=True),dict(pickup_code='PROVIDER'),
                       dict(tracking_number='***123'),dict(canonical_status='picked_up'),
                       dict(canonical_status='pending_shipment'),dict(canonical_status='returned')]:
            self.manager.store.put('a',dict(self.account,rows=[dict(self.row,**update)]))
            with self.assertRaises(Notice):
                await self.save(code='0022')

    async def test_expiration_and_provider_override(self):
        await self.save(code='0012')
        a=self.manager.accounts['a']
        end=a['local_tickets']['p']['created']+MANUAL_TTL
        with patch('pickup.time.time',return_value=end):
            self.assertNotIn('0012',str(visible(a)['rows'][0].get('pickup_code')))
        for change in [dict(canonical_status='delivered'),dict(canonical_status='ready_for_pickup',pickup_code='P-03'),
                       dict(pickup_withheld=True)]:
            after=dict(a,rows=[dict(self.row,**change)])
            reconcile(after,{'p':self.row},None,True)
            self.assertFalse(after['local_tickets'])
            self.assertEqual(visible(after)['rows'][0].get('pickup_code'),change.get('pickup_code'))
        missing=dict(a,rows=[])
        reconcile(missing,{},None,True)
        self.assertIn('p',missing['local_tickets'])
        reconcile(missing,{},None,False)
        self.assertFalse(missing['local_tickets'])

    async def test_bridge_permissions_hidden_and_terminal_tie(self):
        tls(Path(self.tmp.name),'127.0.0.1')
        bridge=self.manager.bridge
        await self.save(code='QA-09',station='东门')
        bridge.issue(False)
        summary=bridge.snapshot(self.manager.accounts)
        self.assertEqual(summary['items'][0]['group'],'ready_for_pickup')
        self.assertNotIn('QA-09',str(summary))
        self.assertNotIn('东门',str(summary))
        bridge.issue(True)
        snapshot=bridge.snapshot(self.manager.accounts)
        self.assertEqual(snapshot['items'][0]['pickup_source'],'manual')
        self.assertEqual(snapshot['items'][0]['pickup_code'],'QA-09')
        self.assertNotIn('TEST00001234',json.dumps(snapshot))
        await self.manager.request('hide',dict(id='a',parcel='p',hidden=True),'fixture')
        self.assertNotIn('QA-09',str(bridge.snapshot(self.manager.accounts)))
        with self.assertRaises(Notice):
            await self.save(code='QA-10')
        await self.manager.request('hide',dict(id='a',parcel='p',hidden=False),'fixture')
        when=self.manager.accounts['a']['local_tickets']['p']['created']
        self.manager.store.put('b',dict(self.account,id='b',rows=[
            dict(self.row,canonical_status='delivered',signed_time=str(when))]))
        self.assertEqual(bridge.snapshot(self.manager.accounts)['items'][0]['group'],'done')

    async def test_older_open_copy_stays_out_of_totals_when_completion_ages_out(self):
        tls(Path(self.tmp.name),'127.0.0.1')
        bridge=self.manager.bridge
        active=dict(self.account,rows=[dict(self.row,latest_time='2023-01-01 09:00:00')])
        closed=dict(self.account,id='b',rows=[
            dict(self.row,canonical_status='delivered',signed_time='2023-01-02 09:00:00')])
        for details in (True,False):
            bridge.issue(details)
            for accounts in ({'a':active,'b':closed},{'b':closed,'a':active}):
                data=bridge.snapshot(accounts)
                self.assertEqual(data['items'],[])
                self.assertEqual(sum(len(a['items']) for a in data['accounts']),1)

    async def test_rotation_survives_client_and_process_restart(self):
        for site in ['cainiao','taobao']:
            log=[]
            async def detail(client,number):
                log.append(number)
                return {'mail_no':number,'pickup_code':'D-'+number[-2:]}
            packages=[dict(mailNo=f'XX1234567{i}',lastLogisticDetail='快件已到达驿站，请及时取件',
                           latestTime='2026-12-20 16:00:00') for i in range(9)]
            account=dict(id=site,site=site,name='示例',creds={'cookie':'unb=demo; cookie2=test'})
            with patch.object(CainiaoClient,'_async_call',return_value={'data':{'packages':packages,'totalPage':1}}), \
                    patch.object(CainiaoClient,'_async_detail',detail):
                first=await read_account(account)
                self.assertEqual(len(log),6)
                self.manager.store.put(site,first)
                second=await read_account(Manager(self.tmp.name).accounts[site])
                self.assertEqual((len(log),len(set(log))),(12,9))
                self.assertEqual(sum(bool(r['pickup_code']) for r in second['rows']),9)
                self.assertNotIn('detail_cursor',visible(second))

    async def test_skipped_detail_never_restores_a_withheld_or_changed_code(self):
        now=1800000000
        old=dict(self.row,canonical_status='ready_for_pickup',pickup_code='D-01',code_checked_at=now)
        rotation=DetailRotation()
        for change in [dict(pickup_withheld=True),dict(latest_event='新扫描'),dict(pickup_station='新站点'),
                       dict(canonical_status='picked_up'),dict(latest_time='')]:
            row=dict(old, pickup_code='')
            row.update(change)
            with patch('pickup.time.time',return_value=now+1):
                reconcile(dict(rows=[row]),{'p':old},rotation,False)
            self.assertFalse(row['pickup_code'])
        for when,checked in [(now+DETAIL_TTL,set()),(now+1,{old['tracking_number']})]:
            row=dict(old,pickup_code='')
            rotation.checked=checked
            with patch('pickup.time.time',return_value=when):
                reconcile(dict(rows=[row]),{'p':old},rotation,False)
            self.assertFalse(row['pickup_code'])

    async def test_pdd_and_xiaomi_take_turns(self):
        rows = [dict(mailNo=f'XX1234567{i}', statusDesc='运输中') for i in range(8)]
        with patch.object(PinduoduoClient,'_station_groups',return_value=[{'list':rows}]), \
                patch.object(PinduoduoClient,'_orders',return_value=[]), \
                patch.object(XiaomiClient,'_list',return_value=rows):
            for site,cls,creds in [
                ('pdd',PinduoduoClient,{'cookie':'PDDAccessToken=demo; pdd_user_id=222'}),
                ('xiaomi',XiaomiClient,{'cookie':'cUserId=demo; serviceToken=test','user_id':'demo'}),
            ]:
                a=dict(id=site,site=site,name='示例',creds=creds)
                with patch.object(cls,'_detail',return_value=[]) as detail:
                    for _ in range(2):
                        a=await read_account(a)
                    checked=[call.args[0] for call in detail.await_args_list]
                    if site=='xiaomi':
                        checked=[item['mailNo'] for item in checked]
                    self.assertEqual((len(checked),len(set(checked))),(12,8))
