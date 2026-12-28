"""Only synthetic shipments. No account, browser session or carrier network needed."""
import json
from datetime import datetime, timedelta, timezone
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

    async def refresh(self, message, at="2026-12-20 17:00:00", **fields):
        detail = dict(mail_no=self.row['tracking_number'], timeline=[TrackingEvent(time=at, text=message)])
        with patch.object(CainiaoClient, '_async_detail', return_value={**detail, **fields}):
            return await self.manager.request('timeline', {'id':'a','parcel':'p'}, 'fixture')

    async def test_manual_refresh_reconciles_collection_and_ha(self):
        self.manager.store.put('a', dict(self.account, site='cainiao', creds={'cookie':'unb=demo; cookie2=test'}))
        await self.save(code='03-003')
        await self.refresh("本人已签收")
        saved = Manager(self.tmp.name)
        account = saved.accounts['a']
        row = visible(account)['rows'][0]
        self.assertEqual(row['canonical_status'], 'delivered')
        self.assertEqual(row['signed_time'], '2026-12-20 17:00:00')
        self.assertEqual(row['latest_event'], '本人已签收')
        self.assertNotIn('03-003', str(account))
        saved.bridge.state = dict(instance='demo', digest='x', details=True, completed_days=-1)
        self.assertEqual(saved.bridge.snapshot(saved.accounts)['items'][0]['group'], 'done')

    async def test_newer_receipt_survives_automatic_sync_with_stale_list(self):
        package = dict(mailNo=self.row['tracking_number'], lastLogisticDetail='已到达驿站，请及时取件',
                       latestTime='2026-12-20 16:00:00', pickUpCode='03-181')
        source = dict(self.account, site='cainiao', creds={'cookie':'unb=demo; cookie2=test'})
        with patch.object(CainiaoClient, '_async_call', return_value={'data':{'packages':[package],'totalPage':1}}), \
                patch.object(CainiaoClient, '_async_detail', return_value={}):
            first = await read_account(source)
            pid = first['rows'][0]['parcel_id']
            self.assertEqual(first['rows'][0]['canonical_status'], 'ready_for_pickup')
            self.manager.store.put('a', first)
            detail = dict(mail_no=package['mailNo'], timeline=[TrackingEvent('2026-12-20 17:00:00+08:00', '本人已签收')])
            with patch.object(CainiaoClient, '_async_detail', return_value=detail):
                await self.manager.request('timeline', {'id':'a','parcel':pid}, 'fixture')
            synced = await read_account(self.manager.accounts['a'])
            row = synced['rows'][0]
            self.assertEqual(row['canonical_status'], 'delivered')
            self.assertEqual(row['latest_event'], '本人已签收')
            self.assertFalse(row['pickup_code'])
            package['latestTime'] = '2026-12-20 19:00:00'
            package['lastLogisticDetail'] = '退回发件人'
            self.assertNotEqual((await read_account(synced))['rows'][0]['canonical_status'], 'delivered')

    async def test_manual_refresh_shows_only_verified_current_code(self):
        for withheld, old_code, expected in ((False, '', 'D-07'), (True, 'D-06', '')):
            with self.subTest(withheld=withheld):
                self.manager = Manager(self.tmp.name)
                row = dict(self.row, canonical_status='ready_for_pickup', pickup_code=old_code)
                self.manager.store.put('a', dict(self.account, site='taobao', rows=[row],
                                                 creds={'cookie':'unb=demo; cookie2=test'}, last=123))
                result = await self.refresh("快件已到达驿站，请及时取件，取件码 D-07",
                                            pickup_withheld=withheld, pickup_code='D-07')
                self.assertNotIn('D-07', str(result))
                account = self.manager.accounts['a']
                self.assertEqual(account['last'], 123)
                row = visible(account)['rows'][0]
                self.assertEqual(row['pickup_code'], expected)
                self.assertEqual(row['can_add_ticket'], False)
                self.assertNotIn('D-07', row['latest_event'])
                self.assertNotIn('D-06', str(account))

    async def test_manual_refresh_rejects_mismatch_and_older_scans(self):
        for change in (dict(at='2026-12-19 07:00:00'), dict(at=''), dict(mail_no='TEST99999999')):
            with self.subTest(**change):
                self.manager = Manager(self.tmp.name)
                self.manager.store.put('a', dict(self.account, site='cainiao', creds={'cookie':'unb=demo; cookie2=test'}))
                with self.assertRaises(Notice):
                    await self.refresh('本人已签收', **change)
                self.assertEqual(self.manager.accounts['a']['rows'], [self.row])

    async def test_manual_refresh_keeps_delivery_when_loading_historical_route(self):
        row = dict(self.row, canonical_status='delivered', latest_event='本人已签收', signed_time=self.row['latest_time'])
        self.manager.store.put('a', dict(self.account, rows=[row], site='cainiao',
                                         creds={'cookie':'unb=demo; cookie2=test'}))
        result = await self.refresh('已到达杭州市驿站，取件码 03-003', at='2026-12-19 17:00:00',
                                    mail_no='', pickup_code='03-003')
        self.assertIn('杭州市', result['events'][0]['text'])
        refreshed = visible(self.manager.accounts['a'])['rows'][0]
        self.assertNotIn('03-003', str(refreshed))
        self.assertEqual(refreshed['latest_event'], '本人已签收')
        self.assertEqual(refreshed['canonical_status'], 'delivered')

    async def test_full_sync_with_a_generic_station_signature_does_not_clear_waiting(self):
        row = dict(mailNo='TEST00001234', statusDesc='已签收', lastLogisticDetail='已到达驿站，请及时取件',
                   latestTime='2026-12-20 16:00:00', pickUpCode='D-03')
        detail = dict(mail_no=row['mailNo'], timeline=[TrackingEvent('2026-12-20 17:00:00+08:00', '已签收')])
        with patch.object(CainiaoClient, '_async_call', return_value={'data':{'packages':[row],'totalPage':1}}), \
                patch.object(CainiaoClient, '_async_detail', return_value=detail):
            account = dict(self.account, site='cainiao', creds={'cookie':'unb=demo; cookie2=test'})
            first = await read_account(account)
            self.assertEqual(first['rows'][0]['canonical_status'], 'ready_for_pickup')
            self.assertEqual(first['rows'][0]['pickup_code'], 'D-03')
            detail['pickup_withheld'] = True
            second = await read_account(first)
            self.assertTrue(second['rows'][0]['pickup_withheld'])
            self.assertFalse(second['rows'][0]['pickup_code'])

    async def test_manual_refresh_station_signature_alone_is_not_collection(self):
        row = dict(self.row, canonical_status='ready_for_pickup', pickup_code='D-03',
                   raw_status='已签收', latest_event='已到达驿站，请及时取件')
        self.manager.store.put('a', dict(self.account, rows=[row], site='cainiao',
                                         creds={'cookie':'unb=demo; cookie2=test'}))
        await self.refresh('已签收')
        current = visible(self.manager.accounts['a'])['rows'][0]
        self.assertEqual(current['canonical_status'], 'ready_for_pickup')
        self.assertEqual(current['pickup_code'], 'D-03')

    async def test_manual_refresh_withheld_supersedes_previous_code_even_without_events(self):
        row = dict(self.row, canonical_status='ready_for_pickup', pickup_code='D-03',
                   timeline=[{'text':'已到达驿站，请及时取件'}])
        self.manager.store.put('a', dict(self.account, rows=[row], site='cainiao',
                                         creds={'cookie':'unb=demo; cookie2=test'}))
        await self.refresh('', pickup_withheld=True, timeline=[])
        current = visible(self.manager.accounts['a'])['rows'][0]
        self.assertTrue(current['pickup_withheld'])
        self.assertFalse(current['can_add_ticket'])
        self.assertNotIn('D-03', str(current))
        self.assertEqual(current['timeline'], row['timeline'])

    async def test_manual_refresh_adds_same_waybill_code_without_new_scans(self):
        row = dict(self.row, canonical_status='ready_for_pickup', latest_event='快件已到达驿站，请及时取件',
                   timeline=[{'text':'快件已到达驿站，请及时取件'}])
        self.manager.store.put('a', dict(self.account, rows=[row], site='cainiao',
                                         creds={'cookie':'unb=demo; cookie2=test'}))
        await self.refresh('', pickup_code='D-07', timeline=[])
        current = visible(self.manager.accounts['a'])['rows'][0]
        self.assertEqual(current['pickup_code'], 'D-07')
        self.assertEqual(current['latest_time'], row['latest_time'])
        self.assertEqual(current['timeline'], row['timeline'])

    async def test_manual_refresh_rejects_changed_account_without_writing(self):
        account = dict(self.account, site='cainiao', creds={'cookie':'unb=demo; cookie2=test'})
        self.manager.store.put('a', account)
        async def changed(client, number):
            client._cookies['unb'] = 'other'
            return dict(mail_no=number, timeline=[TrackingEvent('2026-12-20 17:00:00','本人已签收')])
        with patch.object(CainiaoClient,'_async_detail',changed), self.assertRaises(Notice):
            await self.manager.request('timeline', {'id':'a','parcel':'p'}, 'fixture')
        self.assertEqual(Manager(self.tmp.name).accounts['a'], account)

    async def test_pdd_return_does_not_accept_order_only_outbound_history(self):
        client = PinduoduoClient(None, {"cookie":"PDDAccessToken=demo; pdd_user_id=222"})
        ref = _OrderLookup("BACK00000001", "240101-555555", None)
        outbound = dict(time="2026-12-19 10:10:10", text="发货包裹已签收")
        returned = dict(time="2026-12-22 16:30:00", text="退货包裹运输中")
        for part in [dict(traces=[outbound]), dict(shipping=dict(traces=[outbound])),
                     dict(shipping=dict(trackingNumber=ref.tracking), traces=[outbound])]:
            reply = {"data":dict(part, orderSn=ref.order_sn)}
            with patch.object(client, "_call", side_effect=[{},reply]) as call:
                self.assertEqual(await client._detail(ref.tracking, ref), [])
                self.assertEqual(call.await_count, 2)
        # An exact waybill on the trace container or the individual node is sufficient.
        for shipping in (dict(waybillNo=ref.tracking, traces=[returned]),
                         dict(traces=[dict(returned,tracking_number=ref.tracking)])):
            reply = dict(result=dict(orderSn=ref.order_sn, shipping=shipping))
            with patch.object(client, "_call", side_effect=[{},reply]):
                self.assertEqual([e.text for e in await client._detail(ref.tracking,ref)], [returned["text"]])
        with patch.object(client, "_call", return_value=dict(traces=[returned])) as call:
            self.assertEqual(len(await client._detail(ref.tracking)), 1)
            self.assertEqual(call.await_count, 1)

    async def test_pdd_mixed_nodes_cannot_override_the_return_or_leak_pickup(self):
        client = PinduoduoClient(None, {"cookie":"PDDAccessToken=demo; pdd_user_id=222"})
        ref = _OrderLookup("BACK00000001", "240101-555555", None)
        good = dict(time="2026-12-22 13:00:00", text="已发往商家", trackingNumber=ref.tracking)
        wrong = dict(time="2026-12-23 15:00:00", text="待取件，取件码 33-888", mailNo="OUT00000002")
        row = dict(orderSn=ref.order_sn, trackingNumber=ref.tracking, orderStatusPrompt="退货中",
                   traces=[wrong, dict(wrong,mailNo=ref.tracking,orderSn="240101-666666"), good])
        events = client._trace_events(row, ref.tracking, ref)
        self.assertEqual([e.text for e in events],[good["text"]])
        parcels = []
        client._merge_orders(parcels,[row],"样例")
        self.assertEqual([e.text for e in parcels[0].timeline],[good["text"]])
        self.assertFalse(parcels[0].pickup_code)
        parcels = []
        row = dict(row, traces=[], shipping=dict(mailNo="OUT00000002",traces=[wrong]))
        client._merge_orders(parcels,[row],"样例")
        self.assertFalse(parcels[0].timeline)
        self.assertIsNone(client._parse_order_shipment("window.rawData="+json.dumps({
            'store':dict(orderSn=ref.order_sn,traceData=dict(shipping=dict(
                trackingNumber=ref.tracking,traces=[wrong])))}),parcels[0],ref))

    async def test_pdd_return_inherits_only_its_own_parent_number(self):
        ref = _OrderLookup("BACK00000001", "240101-555555", None)
        scans = dict(traces=[dict(text="已发往商家")])
        read = PinduoduoClient._trace_events
        row = dict(orderSn=ref.order_sn, mail_no=ref.tracking, data=dict(result=scans))
        self.assertEqual([e.text for e in read(row,ref.tracking,ref)], ["已发往商家"])
        sibling = dict(orderSn=ref.order_sn, data=dict(mail_no=ref.tracking), result=scans)
        self.assertEqual(read(sibling,ref.tracking,ref), [])

    async def test_pdd_outbound_destination_does_not_move_return_pin(self):
        client = PinduoduoClient(None, {"cookie":"PDDAccessToken=demo; pdd_user_id=222"})
        parcels = []
        row = dict(trackingNumber="BACK00000001", senderCity="杭州",
                   shipping=dict(waybill_no="OUT00000002", receiverCity="宁波"))
        client._merge_orders(parcels,[row],"样例")
        self.assertEqual(parcels[0].origin_city,"杭州")
        self.assertFalse(parcels[0].destination_city)

    async def test_pdd_legacy_trace_not_recycled_after_first_success(self):
        creds = {'cookie':'PDDAccessToken=demo; pdd_user_id=222'}
        account = dict(self.account, creds=creds)
        raw = dict(orderSn="240101-555555", trackingNumber="BACK00000001", orderStatusPrompt="退货中")
        with patch.object(PinduoduoClient,'_station_groups',return_value=[]), \
                patch.object(PinduoduoClient,'_orders',return_value=[raw]), \
                patch.object(PinduoduoClient,'_detail',return_value=[]), \
                patch.object(PinduoduoClient,'async_order_shipment',return_value=None), \
                patch.object(PinduoduoClient,'_assistant_tickets',return_value=None):
            first = await read_account(account)
            row = dict(first['rows'][0],timeline=[{'text':'原发货记录'}], route_cities=['旧站点'])
            fresh = await read_account(dict(account,rows=[row]))
            self.assertFalse(fresh['rows'][0]['timeline'])
            self.assertFalse(fresh['rows'][0].get('route_cities'))
            # Later detail rotation can reuse a trace from the corrected reader.
            row = dict(fresh['rows'][0],timeline=[{'text':'已核对的退货轨迹'}])
            again = await read_account(dict(fresh,rows=[row]))
            self.assertEqual(again['rows'][0]['timeline'],row['timeline'])

    async def test_manual_refresh_pdd_keeps_new_ticket_out_of_text(self):
        self.manager.store.put('a', dict(self.account, creds={'cookie':'PDDAccessToken=demo; pdd_user_id=222'}))
        events = [TrackingEvent('2026-12-20 16:04:00', '快件已到达驿站，请及时取件，取件码 03-271'),
                  TrackingEvent('2026-12-20 15:55:00', '正在派送')]
        with patch.object(PinduoduoClient, '_detail', return_value=events):
            result = await self.manager.request('timeline', {'id':'a','parcel':'p'}, 'fixture')
        row = visible(self.manager.accounts['a'])['rows'][0]
        self.assertEqual(row['canonical_status'], 'ready_for_pickup')
        self.assertEqual(row['pickup_code'], '03-271')
        self.assertNotIn('03-271', str(result))
        self.assertNotIn('03-271', row['latest_event'])

    async def test_latest_scan_beats_station_signature_and_missing_dates(self):
        newer = dict(self.row, canonical_status='ready_for_pickup', pickup_code='D-02',
                     latest_time='2026-12-20 17:04:00', signed_time='2026-12-19 07:00:00')
        bridge = self.manager.bridge
        bridge.state = dict(instance='demo', digest='x', details=True, completed_days=-1)
        a = dict(self.account, rows=[newer])
        b = dict(self.account, id='b')
        self.assertGreater(visible(a)['rows'][0]['sort_time'], visible(b)['rows'][0]['sort_time'])
        self.assertEqual(bridge.snapshot({'b':b,'a':a})['items'][0]['pickup_code'], 'D-02')
        for invalid in ('0','--','时间未知'):
            done = dict(newer, pickup_code='', canonical_status='delivered', signed_time=invalid)
            self.assertEqual(bridge.snapshot({'b':b,'a':dict(a, rows=[done])})['items'][0]['group'], 'done')

    async def test_yearless_scans_across_midnight(self):
        shanghai = timezone(timedelta(hours=8))
        class NewYear(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2027,1,1,0,6,tzinfo=shanghai).astimezone(tz)
        with patch("engine.models.datetime", NewYear):
            parcel = Parcel("a", "样例", "TEST00001234", timeline=[
                TrackingEvent('12-31 23:58', '已到达驿站，请及时取件'),
                TrackingEvent('01-01 00:02', '本人已签收'),
            ])
            parcel.refresh_status()
            self.assertEqual(parcel.canonical_status, 'delivered')
            row = visible(dict(self.account, rows=[parcel.as_dict()]))['rows'][0]
            self.assertEqual(row['sort_time'], datetime(2027,1,1,0,2,tzinfo=shanghai).timestamp())
            self.assertTrue(row['timeline'][0]['time'].startswith('2026-12-31'))
            self.assertTrue(row['latest_time'].startswith('2027-01-01'))
            client = CainiaoClient(None, 'unb=demo; cookie2=test')
            package = client._parse_package(dict(mailNo=parcel.tracking_number, latestTime='12-31 23:58',
                                                 lastLogisticDetail='已到达驿站，请及时取件'), '样例')
            data = dict(mailNo=parcel.tracking_number, traceList=[
                dict(time='12-31 23:58', desc='已到达驿站，请及时取件'),
                dict(occurTimeStr='01-01 00:02', desc='本人已签收'),
                dict(time='12-31 23:00', gmtCreate='2026-12-31 23:00:26', desc='正在派送'),
            ])
            detail = client._parse_detail({'data':data}, parcel.tracking_number)
            self.assertEqual(package.latest_time, '2026-12-31T23:58:00+08:00')
            self.assertEqual(detail['timeline'][2].time, '2026-12-31T23:00:26+08:00')
            client._apply_detail(package, detail)
            self.assertEqual(package.canonical_status, 'delivered')
            self.assertEqual(package.signed_time, '2027-01-01T00:02:00+08:00')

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

    async def test_arrival_with_explicit_pickup_instruction_and_code(self):
        for text in ("已送达【示例门店】，请凭取件码 03-002 取件", "已存放， 请您出示取货码【03-002】领取"):
            parcel = Parcel("a","样例","TEST00001234",source="pdd",raw_status="已签收",latest_event=text)
            parcel.refresh_status()
            self.assertEqual(parcel.canonical_status, "ready_for_pickup")
            self.assertEqual(parcel.as_dict()["pickup_code"], "03-002")
            self.assertNotIn("03-002", parcel.as_dict()["latest_event"])

    async def test_complete_ticket_survives_masked_contact_in_scan_and_ha(self):
        for text in (
            "已送达【示例门店】，请凭取件码 03-002 取件，联系电话 138****0000",
            "已到达驿站，收件人示＊＊，取件号【03－002】，请及时取件",
            "已到达驿站，取件码为03-002。取件码：03-002",
            "已到达驿站，您的取件码为：【03-002】，请及时取件",
        ):
            with self.subTest(text=text):
                event = TrackingEvent("2026-12-26 17:00:00", text)
                parcel = Parcel("a", "样例", "TEST00001234", source="pdd", raw_status="已签收", timeline=[event])
                parcel.refresh_status()
                row = parcel.as_dict()
                self.assertEqual(row["canonical_status"], "ready_for_pickup")
                self.assertEqual(row["pickup_code"], "03-002")
                for value in ("03-002", "03－002"):
                    self.assertNotIn(value, str(parcel.as_dict(include_sensitive=False)))
                    self.assertNotIn(value, row["latest_event"])
                    self.assertNotIn(value, str(row["timeline"]))
                data = {"a": dict(self.account, rows=[row])}
                bridge = self.manager.bridge
                bridge.state = dict(instance="demo", digest="x", details=False, completed_days=-1)
                self.assertNotIn("03-002", str(bridge.snapshot(data)))
                bridge.state["details"] = True
                self.assertEqual(bridge.snapshot(data)["items"][0]["pickup_code"], "03-002")

    async def test_ambiguous_or_partly_hidden_tickets_are_never_completed(self):
        for hint in (
            "取件码03-002••", "取件号03-002 ***", "取货码03-002…", "取件码03-002－＊＊",
            "取件码03-002，取件号**-***", "取件码03-002，取货码04-005",
            "取件码03-002，验证码1234", "原取件码03-002已作废", "取件号是手机号尾号",
            "取件码03-002 123", "取件码03-002-1-2-3", "取件号13800000000",
        ):
            with self.subTest(hint=hint):
                p = Parcel("a", "样例", "TEST00001234", source="pdd", latest_event="已到达驿站，"+hint)
                p.refresh_status()
                self.assertEqual(p.canonical_status, "ready_for_pickup")
                self.assertEqual(p.pickup_code, "")
                self.assertNotIn("03-002", str(p.as_dict()))

    async def test_labeled_ticket_respects_source_visibility_and_completion(self):
        for fields in (dict(pickup_withheld=True), dict(timeline_source="supplement"), dict(raw_status="本人已签收")):
            p = Parcel("a", "样例", "TEST00001234", source="pdd",
                       latest_event="已到达驿站，取件号：03-002，联系电话 138****0000", **fields)
            p.refresh_status()
            self.assertEqual(p.as_dict()["pickup_code"], "")
            self.assertNotIn("03-002", str(p.as_dict()))

    async def test_station_fields_ignore_masked_values_and_normalize_explicit_numbers(self):
        provider = CainiaoClient(None, "unb=demo; cookie2=test")
        for code in ("03-002●●", "03-002…", "03-002••", "03-002***", "03-002＊＊", "03-002··"):
            with self.subTest(code=code):
                parcel = provider._parse_package(dict(mailNo="TEST00001234", statusDesc="待取件",
                    lastLogisticDetail="已到达驿站，请及时取件", pickUpCode=code), "样例")
                self.assertEqual(parcel.as_dict()["pickup_code"], "")
        client = PinduoduoClient(None, {"cookie":"PDDAccessToken=demo; pdd_user_id=222"})
        ref = _OrderLookup("TEST00001234", "demo", None)
        parcel = Parcel("a", "样例", ref.tracking, source="pdd", raw_status="待取件")
        client._apply_cabinet(parcel, dict(status="3", code="取件号为：03－002"), ref, "pdd_detail")
        parcel.refresh_status()
        self.assertEqual(parcel.as_dict()["pickup_code"], "03-002")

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
            async def detail(client,number,log=log):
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
