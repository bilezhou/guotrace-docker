import asyncio
import hashlib
import json
import os
import tempfile
from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import TestServer, TestClient
import server
from carrier import fingerprint, manual, serialize, read_account
from engine.models import Parcel, ParcelSnapshot, ParcelStatus, TrackingEvent
from engine.api import (CainiaoSessionExpired, CainiaoTokenError, CainiaoResponseError,
                        CainiaoVerificationRequired, CainiaoRateLimitError)
from engine.providers import create_provider_client
from vault import Vault
from workspace import Notice, allowed, browser_login

DEMO_COOKIE = "unb=1000002; cookie2=TEST_ONLY"
ORIGIN = 'https://127.0.0.1:18445'


def stub(a):
    return dict(a, rows=[], state='ok', last=123)


class TestGuotrace(IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.m = server.Manager(Path(self.tmp.name))
        self.creds = manual('cainiao', DEMO_COOKIE)

    async def bind(self):
        with patch('server.read_account', new=AsyncMock(side_effect=stub)):
            return (await self.m.bind('cainiao','测试', '', self.creds, 'cookie'))['id']

    async def test_restart(self):
        aid = await self.bind()
        self.assertNotIn(b'cookie2',self.m.store.db.read_bytes())
        self.assertEqual(Vault(self.tmp.name).accounts[aid]['creds'],self.creds)
        self.assertNotIn('creds',server.visible(self.m.accounts[aid]))

    async def test_no_overwrite(self):
        aid = await self.bind()
        old = dict(self.m.accounts[aid])
        with self.assertRaises(Notice):
            await self.m.bind('cainiao','测试',aid,{'cookie':'unb=other'},'cookie')
        with patch('server.read_account',side_effect=CainiaoSessionExpired()):
            with self.assertRaises(CainiaoSessionExpired):
                await self.m.bind('cainiao','测试',aid,self.creds,'cookie')
        with self.assertRaises(Notice):
            await self.m.bind('cainiao','第二个','',self.creds,'cookie')
        self.assertEqual(self.m.accounts,{aid:old})

    async def test_failed_sync(self):
        aid = await self.bind()
        self.m.accounts[aid]['rows'] = [{'title':'old'}]
        with patch('server.read_account',side_effect=CainiaoSessionExpired()):
            await self.m.sync(aid)
        a = self.m.accounts[aid]
        self.assertEqual(a['rows'][0]['title'],'old')
        self.assertEqual(a['state'],'expired')
        self.m.deadlines[aid]=0
        self.assertFalse(self.m.schedule(aid))

    async def test_refresh_failure_recovers_on_next_scheduled_sync(self):
        aid = await self.bind()
        self.m.accounts[aid]['rows'] = [{'title':'old'}]
        with patch('server.read_account', side_effect=CainiaoTokenError("PRIVATE")) as fetch:
            await self.m.sync(aid)
            account = self.m.accounts[aid]
            self.assertEqual(account['state'], 'token_refresh')
            self.assertEqual(account['last'], 123)
            self.assertEqual(account['rows'], [{'title':'old'}])
            self.assertEqual(account['creds'], self.creds)
            self.assertNotIn('PRIVATE', account['message'])
            self.assertFalse(self.m.schedule(aid))
            fetch.assert_awaited_once()
        restarted = server.Manager(self.tmp.name)
        self.assertFalse(restarted.schedule(aid))
        due = account['attempt'] + server.INTERVAL * 60
        with patch('server.NOW', return_value=due), patch('server.read_account', side_effect=stub) as fetch:
            self.assertTrue(restarted.schedule(aid))
            await restarted.jobs[aid]
            fetch.assert_awaited_once()
            self.assertEqual(restarted.accounts[aid]['state'], 'ok')

    async def test_platform_stops_stay_paused(self):
        aid = await self.bind()
        for err, state in [(CainiaoSessionExpired,'expired'),(CainiaoVerificationRequired,'verify'),
                           (CainiaoRateLimitError,'limit')]:
            with patch('server.read_account', side_effect=err()):
                await self.m.sync(aid)
            self.assertEqual(self.m.accounts[aid]['state'],state)
            self.m.deadlines[aid] = 0
            self.assertFalse(self.m.schedule(aid))

    async def test_cainiao_and_taobao_list_recover_without_relogin(self):
        for site in ('cainiao', 'taobao'):
            empty = {'data': {'packages': [], 'totalPage': 1}}
            with patch('engine.api.CainiaoClient._async_call',
                       side_effect=[empty, CainiaoTokenError(), empty]) as request:
                aid = (await self.m.bind(site, '演示', '', self.creds, 'cookie'))['id']
                await self.m.sync(aid)
                self.assertEqual(self.m.accounts[aid]['state'], 'token_refresh')
                self.m.deadlines[aid] = 0
                self.assertTrue(self.m.schedule(aid))
                await self.m.jobs[aid]
                self.assertEqual(self.m.accounts[aid]['state'], 'ok')
                self.assertEqual(self.m.accounts[aid]['message'], '')
                self.assertEqual(request.await_count, 3)

    async def test_partial_cainiao_response(self):
        for site in ('taobao','cainiao'):
            account = dict(id="demo",site=site,creds=self.creds,name="样例")
            fake = AsyncMock(account_id='test',credential_updates={})
            parcel = Parcel('test','样例','TEST12345',title='已读包裹')
            fake.async_fetch_snapshot.return_value = ParcelSnapshot('test','样例',[parcel],'',partial=True)
            with patch('carrier.create_provider_client',return_value=fake):
                for issue, state in [('token_refresh','partial'),('limited','limit')]:
                    fake.sync_issue = issue
                    result = await read_account(account)
                    self.assertEqual(result['state'],state)
                    self.assertEqual(result['rows'][0]['title'],'已读包裹')
                    self.assertIn('临时令牌' if state=='partial' else '限流',result['message'])

    async def test_isolation(self):
        a = await self.bind()
        with patch('server.read_account',new=AsyncMock(side_effect=stub)):
            b = (await self.m.bind('cainiao','第二个','',{'cookie':'unb=other'},'cookie'))['id']
        self.m.accounts[a]['rows']=[{'parcel_id':'p'}]
        for path in ['note','hide']:
            await self.m.request(path,dict(id=a,parcel='p',text='test',hidden=True),'admin')
        self.assertNotIn('hidden',self.m.accounts[b])
        self.assertEqual(self.m.accounts[a]['notes']['p'],'test')
        await self.m.request('remove',dict(id=a),'admin')
        self.assertEqual(list(Vault(self.tmp.name).accounts),[b])

    async def test_boundaries(self):
        self.assertTrue(allowed('jd','https://passport.jd.com/new/login.aspx',True))
        for bad in ['http://jd.com','https://example.com','https://jd.com.evil.com','https://jd.com:444/',
                    'https://127.0.0.1','https://user@jd.com','file:///etc/passwd','https://order.jd.hk']:
            self.assertFalse(allowed('jd',bad))
        self.assertFalse(allowed('jd','https://taobao.com'))
        self.assertEqual(browser_login('jd',[{'name':'pin','value':'test'},{'name':'thor','value':'ok'}]),
                         {'cookie':'pin=test; thor=ok'})
        with self.assertRaises(Notice):
            fingerprint('pdd',{'cookie':'PDDAccessToken=dummy'})

    async def test_providers(self):
        from carrier import http
        async with http() as session:
            for site,creds in {'taobao':self.creds,'cainiao':self.creds,'pdd':manual('pdd','PDDAccessToken=abc; pdd_user_id=123'),
                'jd':manual('jd','pin=test; thor=test'),'fengchao':{'phone':'13800000000','access_token':'abc'},
                'xiaomi':manual('xiaomi','serviceToken=abc; cUserId=123')}.items():
                client = create_provider_client(session,site,creds)
                self.assertTrue(fingerprint(site,creds))
                self.assertTrue(client.account_id)
                self.assertEqual(fingerprint(site,creds),fingerprint(site,{**creds,**client.credential_updates}))

    async def test_on_renew(self):
        a = {'id':'fake','site':'cainiao','creds':self.creds,'name':'测试'}
        fake = AsyncMock()
        fake.account_id='test'
        fake.credential_updates={'cookie':'unb=1000002; cookie2=updated'}
        fake.async_fetch_snapshot.return_value=ParcelSnapshot('test','测试',[], '2026-12-13')
        with patch('carrier.create_provider_client',return_value=fake):
            new=await read_account(a)
            self.assertIn('updated',new['creds']['cookie'])
            fake.credential_updates={'cookie':'unb=changed; cookie2=fail'}
            with self.assertRaises(Notice):
                await read_account(a)

    async def test_orders(self):
        p=Parcel('x','测试','TEST001122',title='测试商品',canonical_status=ParcelStatus.READY_FOR_PICKUP,
                 pickup_code='A-01',timeline=[TrackingEvent(text='已入库')])
        snap=ParcelSnapshot('x','测试',[p],'',untracked_orders=[{'status':'退款成功'},{'status':'已下单','title':'测试'}])
        self.assertEqual(len(serialize(snap,'1')),2)
        self.assertEqual(serialize(snap,'1')[0]['pickup_code'],'A-01')
        p.canonical_status=ParcelStatus.PICKED_UP
        self.assertFalse(serialize(snap,'1')[0]['pickup_code'])

    async def test_staging(self):
        from workspace import Workspace
        root=Path(self.tmp.name)
        a=Workspace(root,'owner','jd','web','测试','')
        a.directory.mkdir()
        (a.directory/'profile').write_text('example')
        await a.close()
        self.assertFalse(a.directory.exists())
        b=Workspace(root,'owner','jd','web','测试','')
        b.directory.mkdir()
        b.committed=True
        await b.close()
        self.assertTrue(b.directory.exists())

    async def test_browser_owner_and_pause(self):
        from workspace import Workspace
        a=await self.bind()
        self.m.sessions['one']=server.WebSession.start(60)
        self.m.flow=Workspace(Path(self.tmp.name),'one','jd','web','示例','')
        self.assertFalse(self.m.schedule(a,True))
        with self.assertRaises(Notice):
            await self.m.auth('close',{'token':self.m.flow.token},'other')
        await self.m.end()
        self.assertIsNone(self.m.flow)

    def test_jd_profile_root_matches_login_workspace(self):
        from engine import providers, browser
        from workspace import Workspace
        key='1'*64
        for base in ('/data', '/data/guotrace'):
            with patch.dict(os.environ, {'GT_DATA':base}), patch.object(os,'geteuid',return_value=12001,create=True):
                flow=Workspace(Path(base),'owner','jd','web','示例','')
                parent=providers._profile_parent(12001,12001)
                self.assertEqual(Path(parent)/('guotrace-jd-'+flow.profile),flow.directory)
        with patch.dict(os.environ, {'GT_DATA':'/tmp'}), patch.object(os,'geteuid',return_value=12001,create=True):
            with self.assertRaises(ValueError):
                providers._profile_parent(12001,12001)
        for invalid in ('/tmp','/data/guotrace/..','/data/other'):
            with self.assertRaises(ValueError):
                browser.profile_dir(invalid,key)

    async def test_jd_save_and_sync_use_same_profile(self):
        from workspace import Workspace
        self.m.sessions['owner']=server.WebSession.start(60)
        flow=self.m.flow=Workspace(self.m.store.path,'owner','jd','web','示例','')
        flow.directory.mkdir()
        flow.context=AsyncMock()
        flow.credentials=AsyncMock(return_value=manual('jd','pin=test; thor=demo'))
        with patch('engine.providers._render_jd', return_value={'state':'empty','rows':[]}) as render:
            saved=await self.m.auth('save',{'token':flow.token},'owner')
            aid=saved['id']
            self.assertTrue(flow.directory.exists())
            self.assertEqual(self.m.accounts[aid]['state'],'ok')
            self.assertIn('暂无订单',saved['message'])
            await self.m.sync(aid)
            self.assertEqual([call.kwargs['profile'] for call in render.call_args_list],
                             [flow.profile,flow.profile])
            self.assertEqual(self.m.accounts[aid]['profile'],flow.profile)

    async def test_failed_jd_save_closes_only_finished_workspace(self):
        from workspace import Workspace
        app=server.build(self.m,hashlib.sha256(b'test').hexdigest(),'127.0.0.1','18445')
        async with TestClient(TestServer(app)) as c:
            headers={'Origin':ORIGIN,'Host':'127.0.0.1:18445','X-GuoTrace':'1'}
            self.m.sessions['owner']=server.WebSession.start(60)
            headers['Cookie']=server.COOKIE+'=owner'
            flow=self.m.flow=Workspace(self.m.store.path,'owner','jd','web','示例','')
            flow.directory.mkdir()
            flow.context=AsyncMock()
            flow.credentials=AsyncMock(side_effect=[Notice('还未确认'),{'cookie':'pin=example; thor=demo'}])
            async def post():
                resp=await c.post('/api/save',json={'token':flow.token},headers=headers)
                self.assertEqual(resp.status,422)
                return await resp.json()
            self.assertFalse((await post()).get('workspace_ended'))
            self.assertIs(self.m.flow,flow)
            with patch('server.read_account',side_effect=CainiaoResponseError('test-only')):
                result=await post()
            self.assertIsNone(self.m.flow)
            self.assertFalse(flow.directory.exists())
            self.assertFalse(self.m.accounts)
            self.assertTrue(result.get('workspace_ended'))
            self.assertIn('京东',result['error'])
            self.assertNotIn('test-only',result['error'])

    async def test_http(self):
        app=server.build(self.m,hashlib.sha256(b'test').hexdigest(),'127.0.0.1','18445')
        async with TestClient(TestServer(app)) as c:
            headers={'Origin':ORIGIN,'Host':'127.0.0.1:18445','X-GuoTrace':'1'}
            for path,status in [('health',200),('guotrace/../server.py',404),('guotrace/accounts.enc',404)]:
                self.assertEqual((await c.get('/'+path)).status,status)
            self.assertEqual((await c.post('/api/list',json={},headers=headers)).status,401)
            self.assertEqual((await c.post('/api/unlock',json={'key':'test'})).status,403)
            r=await c.post('/api/unlock',json={'key':'test'},headers=headers)
            self.assertEqual(r.status,200)
            self.assertTrue(r.cookies[server.COOKIE]['secure'])
            self.assertTrue(r.cookies[server.COOKIE]['httponly'])

    async def test_custom_host_origins(self):
        app=server.build(self.m,hashlib.sha256(b'test').hexdigest(),'127.0.0.1','18445',
                         ('gt.example.com','gt.lan:18443'))
        async with TestClient(TestServer(app)) as c:
            for origin,host,status in [
                    ('https://gt.example.com:18445','gt.example.com:18445',401),
                    ('https://gt.example.com','gt.example.com',401),
                    ('https://gt.lan:18443','gt.lan:18443',401),
                    ('https://gt.example.com:18445','gt.example.com',403),
                    ('https://other.example.com','other.example.com',403),
                    ('https://gt.lan','gt.lan',403)]:
                headers={'Origin':origin,'Host':host,'X-GuoTrace':'1'}
                self.assertEqual((await c.post('/api/list',json={},headers=headers)).status,status)

    def test_server_names(self):
        self.assertEqual(set(server.server_names(' Gt.Example.com , gt.lan:18443 ')),
                         {'gt.example.com','gt.lan:18443'})
        self.assertEqual(server.server_names(''), ())
        for bad in ('gt..example.com','gt_example.com','-gt.example.com','gt.example.com-',
                    'gt.lan:0','gt.lan:08445','gt.lan:70000','gt.lan:',':18445','gt.lan:-1'):
            with self.assertRaises(SystemExit):
                server.server_names(bad)

    def test_tls_certificate_sources(self):
        import datetime as dt
        import ssl
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from vault import tls
        root = Path(self.tmp.name)
        with patch('ssl.SSLContext.load_cert_chain', autospec=True) as chain:
            tls(root,'127.0.0.1')
            self.assertEqual(chain.call_args.args,(root/'local.crt',root/'local.key'))
            self.assertTrue((root/'local.crt').exists())
            key = ec.generate_private_key(ec.SECP256R1())
            name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,'Custom Test')])
            now = dt.datetime.now(dt.timezone.utc)
            cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
                    .public_key(key.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now-dt.timedelta(days=1)).not_valid_after(now+dt.timedelta(days=1))
                    .sign(key,hashes.SHA256()))
            (root/'custom').mkdir()
            (root/'custom'/'fullchain.pem').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            (root/'custom'/'privkey.pem').write_bytes(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
            tls(root,'127.0.0.1')
            self.assertEqual(chain.call_args.args,(root/'custom'/'fullchain.pem',root/'custom'/'privkey.pem'))
