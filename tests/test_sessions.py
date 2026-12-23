"""Use fake local sessions. No merchants or external accounts are involved."""
import hashlib
import tempfile
import time
from unittest import IsolatedAsyncioTestCase

from aiohttp.test_utils import TestClient, TestServer

from server import COOKIE, MAX_SESSION, Manager, WebSession, build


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
