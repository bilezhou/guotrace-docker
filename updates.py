"""Opt-in checks against the Docker branch. No parcel data, auth or install path."""
import asyncio
import json
import os
from pathlib import Path
import re
import time

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar
from vault import replace

VERSION = json.loads((Path(__file__).parent / 'bridge/custom_components/guotrace_bridge/manifest.json').read_bytes())['version']
SOURCE = ('https://raw.githubusercontent.com/bilezhou/homeassistant-guotrace/'
          'docker/bridge/custom_components/guotrace_bridge/manifest.json')
DAY = 86400


def numbers(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}', value):
        raise ValueError
    return tuple(map(int, value.split('.')))


async def latest_version():
    async with ClientSession(cookie_jar=DummyCookieJar(), trust_env=False,
                             timeout=ClientTimeout(total=10), auto_decompress=False) as session:
        async with session.get(SOURCE, headers={'Accept-Encoding':'identity'}, allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError
            body = bytearray()
            async for chunk in response.content.iter_chunked(2048):
                if len(body) + len(chunk) > 8192:
                    raise ValueError
                body.extend(chunk)
    data = json.loads(body)
    if not isinstance(data, dict) or data.get('domain') != 'guotrace_bridge':
        raise ValueError
    numbers(data.get('version'))
    return data['version']


class Updates:
    def __init__(self, directory):
        self.path = Path(directory) / 'version-check.json'
        self.lock = asyncio.Lock()
        self.auto = False
        self.latest = ''
        self.checked = self.attempt = 0
        try:
            saved = json.loads(self.path.read_bytes())
            if isinstance(saved, dict):
                self.auto = saved.get('auto') is True
                if saved.get('latest'):
                    numbers(saved['latest'])
                    self.latest = saved['latest']
                self.checked = int(saved.get('checked',0))
                self.attempt = int(saved.get('attempt',0))
        except (OSError,TypeError,ValueError,OverflowError,RecursionError):
            pass

    def info(self):
        return dict(current=VERSION,latest=self.latest,checked=self.checked,auto=self.auto,
                    supervisor=os.getenv('GT_SUPERVISOR')=='1',failed=self.attempt>self.checked,
                    available=bool(self.latest) and numbers(self.latest)>numbers(VERSION))

    def save(self):
        state = dict(auto=self.auto, latest=self.latest, checked=self.checked, attempt=self.attempt)
        replace(self.path,json.dumps(state).encode())

    async def check(self, *, scheduled=False, enabled=None):
        async with self.lock:
            if enabled is not None:
                self.auto = enabled
                self.save()
                if not enabled:
                    return self.info()
            now = int(time.time())
            wait = DAY if scheduled or enabled else 60
            if (scheduled and not self.auto) or (self.attempt and 0 <= now-self.attempt < wait):
                return self.info()
            self.attempt = now
            try:
                self.latest = await latest_version()
            except (ClientError,OSError,ValueError,TimeoutError,RecursionError):
                pass
            else:
                self.checked = now
            self.save()
            return self.info()

    async def loop(self):
        while True:
            try:
                await self.check(scheduled=True)
            except OSError:
                # A full data volume must not stop the independent parcel scheduler.
                pass
            await asyncio.sleep(900)
