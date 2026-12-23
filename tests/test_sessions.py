"""Use fake local sessions. No merchants or external accounts are involved."""
import hashlib
import asyncio
import tempfile
import time
from unittest import IsolatedAsyncioTestCase

from aiohttp.test_utils import TestClient, TestServer

from server import COOKIE, MAX_SESSION, Manager, WebSession, build
from access import AccessCode
from vault import tls
from unittest.mock import patch


class TestSessions(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        self.manager = Manager(data.name)
        self.client = TestClient(TestServer(build(
            self.manager, hashlib.sha256(b'test').hexdigest(), '127.0.0.1', 18445)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, action, token='', **body):
        headers = {'Origin':'https://127.0.0.1:18445', 'Host':'127.0.0.1:18445', 'X-GuoTrace':'1'}
        if token:
            headers['Cookie'] = COOKIE+'='+token
        return await self.client.post('/api/'+action, json=body, headers=headers)

    async def test_custom_idle_and_old_client(self):
        old = (await self.post('unlock', key='test')).cookies[COOKIE]
        self.assertFalse(old['max-age'])
        self.assertEqual(self.manager.sessions[old.value].idle,3600)
        for minutes in [15, 137, 43200]:
            cookie = (await self.post('unlock', key='test', idle_minutes=minutes)).cookies[COOKIE]
            self.assertEqual(self.manager.sessions[cookie.value].idle, minutes*60)
            self.assertTrue(cookie['secure'] and cookie['httponly'])
            self.assertEqual(cookie['samesite'], 'Strict')
            if minutes > 60:
                self.assertAlmostEqual(int(cookie['max-age']), minutes*60, delta=1)
            else:
                self.assertFalse(cookie['max-age'])
        self.assertEqual(self.manager.sessions[old.value].idle,3600)

    async def test_invalid_duration_cannot_create_session(self):
        for bad in [0, 14, -1, 43201, True, '480', 80.5, None]:
            response = await self.post('unlock', key='test', idle_minutes=bad)
            self.assertEqual(response.status,422)
            self.assertNotIn(COOKIE,response.cookies)
        self.assertFalse(self.manager.sessions)

    async def test_setup_and_change_survive_restart_without_breaking_bridge(self):
        tls(self.manager.store.path,'127.0.0.1')
        bearer = 'Bearer '+self.manager.bridge.issue(True)['key']
        first = await self.post('unlock',key='test')
        proof = (await first.json())['setup_token']
        user = first.cookies[COOKIE].value
        other = (await self.post('unlock',key='test')).cookies[COOKIE].value
        new = '测试新口令一'
        for token in ('',other):
            self.assertIn((await self.post('change_access',token,setup_token=proof,new_key=new)).status,(401,422))
        result = await self.post('change_access',user,setup_token=proof,new_key=new)
        self.assertEqual(result.status,200)
        token = result.cookies[COOKIE].value
        for old in (user,other):
            self.assertEqual((await self.post('list',old)).status,401)
        self.assertEqual((await self.post('unlock',key='test')).status,422)
        self.assertNotIn('setup_token',await (await self.post('unlock',key=new)).json())
        self.assertEqual((await self.post('change_access',token,setup_token=proof,new_key='replayed')).status,422)
        self.assertEqual((await self.post('change_access',token,current='test',new_key='replayed')).status,422)
        self.assertEqual((await self.post('change_access',token,current=new,new_key='next-key')).status,200)
        fresh = Manager(self.manager.store.path)
        self.assertTrue(fresh.bridge.valid(bearer))
        access = AccessCode(fresh.store.path,hashlib.sha256(b'test').hexdigest())
        self.assertTrue(await access.matches('next-key'))
        self.assertFalse(await access.matches(new))
        self.assertNotIn(b'next-key',access.path.read_bytes())
        reset = AccessCode(fresh.store.path,hashlib.sha256(b'new-bootstrap').hexdigest())
        self.assertTrue(await reset.matches('new-bootstrap'))
        self.assertFalse(await reset.matches('next-key'))

    async def test_failed_setup_keeps_sessions_and_original_code(self):
        first = await self.post('unlock',key='test')
        user = first.cookies[COOKIE].value
        proof = (await first.json())['setup_token']
        self.manager.sessions[user].setup_until = 0
        self.assertEqual((await self.post('change_access',user,setup_token=proof,new_key='new-code')).status,422)
        for value in (None, 'short', ' leading', 'a'*129, 'test\nline'):
            self.assertEqual((await self.post('change_access',user,current='test',new_key=value)).status,422)
        with patch('access.replace',side_effect=OSError()):
            resp = await self.post('change_access',user,current='test',new_key='new-code')
            self.assertEqual(resp.status,422)
        self.assertEqual((await self.post('list',user)).status,200)
        self.assertEqual((await self.post('unlock',key='test')).status,200)

    async def test_only_one_concurrent_change_wins(self):
        tokens = [(await self.post('unlock',key='test')).cookies[COOKIE].value for _ in range(2)]
        responses = await asyncio.gather(*(self.post('change_access',t,current='test',new_key='test-new-'+str(i))
                                           for i,t in enumerate(tokens)))
        self.assertEqual(sorted(r.status for r in responses),[200,401])
        self.assertEqual(len(self.manager.sessions),1)

    async def test_passive_reads_no_renewal_and_hard_limit(self):
        user = (await self.post('unlock',key='test',idle_minutes=480)).cookies[COOKIE].value
        session = self.manager.sessions[user]
        session.expires = before = time.monotonic()+15
        for path in ('list','session_status'):
            response = await self.post(path,user)
            self.assertEqual(response.status,200)
            self.assertNotIn(COOKIE,response.cookies)
            self.assertEqual(session.expires,before)
        response = await self.post('activity',user)
        self.assertGreater(int(response.cookies[COOKIE]['max-age']),28798)
        self.assertLessEqual(session.deadline-time.monotonic(),MAX_SESSION)
        session.deadline = time.monotonic()+5
        response = await self.post('activity',user)
        self.assertLessEqual(int(response.cookies[COOKIE]['max-age']),5)
        self.assertEqual(session.expires,session.deadline)
        session.expires = time.monotonic()-1
        self.assertEqual((await self.post('activity',user)).status,401)
        self.assertNotIn(user,self.manager.sessions)

    async def test_logout_and_rotation(self):
        self.manager.sessions['first'] = WebSession.start(480)
        self.manager.sessions['other'] = WebSession.start(60)
        second = (await self.post('unlock','first',key='test',idle_minutes=120)).cookies[COOKIE].value
        self.assertEqual((await self.post('list','first')).status,401)
        response = await self.post('logout',second)
        self.assertEqual(int(response.cookies[COOKIE]['max-age']),0)
        self.assertEqual((await self.post('list',second)).status,401)
        self.assertEqual((await self.post('list','other')).status,200)
