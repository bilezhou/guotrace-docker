"""Opt-in checks against the stable release. No parcel data, auth or install path."""
import asyncio
import json
import os
from pathlib import Path
import re
import time

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar
from vault import replace

VERSION = json.loads((Path(__file__).parent / 'bridge/custom_components/guotrace_bridge/manifest.json').read_bytes())['version']
SOURCE = ('https://raw.githubusercontent.com/bilezhou/guotrace-docker/'
          'stable/custom_components/guotrace_bridge/manifest.json')
REPO = "bilezhou/guotrace-docker"
RELEASE = f"https://api.github.com/repos/{REPO}/releases/latest"
DAY = 86400
RETRY = 900


def numbers(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}', value):
        raise ValueError
    return tuple(map(int, value.split('.')))


async def _json(session, url, timeout, limit):
    async with session.get(url, headers={'Accept-Encoding': 'identity'}, allow_redirects=False,
                           timeout=ClientTimeout(total=timeout, ceil_threshold=15)) as response:
        if response.status != 200:
            if response.status in (403, 404, 408, 429) or response.status >= 500:
                raise ClientError("Version endpoint unavailable")
            raise ValueError
        body = bytearray()
        async for chunk in response.content.iter_chunked(8192):
            if len(body) + len(chunk) > limit:
                raise ValueError
            body.extend(chunk)
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError
    return data


async def latest_version():
    async with ClientSession(cookie_jar=DummyCookieJar(), trust_env=False,
                             auto_decompress=False) as session:
        try:
            data = await _json(session, SOURCE, 3, 8192)
        except (ClientError, OSError, TimeoutError):
            data = await _json(session, RELEASE, 6, 262144)
            tag = data.get("tag_name")
            if (data.get("draft") is not False or data.get("prerelease") is not False
                    or not isinstance(tag, str) or not tag.startswith("v")
                    or data.get("html_url") != f"https://github.com/{REPO}/releases/tag/{tag}"):
                raise ValueError
            version = tag[1:]
        else:
            if data.get("domain") != "guotrace_bridge":
                raise ValueError
            version = data.get("version")
        numbers(version)
        return version


class Updates:
    def __init__(self, directory):
        self.path = Path(directory) / 'version-check.json'
        self.lock = asyncio.Lock()
        self.auto = False
        self.latest = ''
        self.checked = self.attempt = self.failures = 0
        try:
            saved = json.loads(self.path.read_bytes())
            if isinstance(saved, dict):
                self.auto = saved.get('auto') is True
                if saved.get('latest'):
                    numbers(saved['latest'])
                    self.latest = saved['latest']
                self.checked = int(saved.get('checked',0))
                self.attempt = int(saved.get('attempt',0))
                self.failures = int(saved.get('failures', 0))
        except (OSError,TypeError,ValueError,OverflowError,RecursionError):
            pass

    def info(self):
        return dict(current=VERSION,latest=self.latest,checked=self.checked,auto=self.auto,
                    supervisor=os.getenv('GT_SUPERVISOR')=='1',failed=self.attempt>self.checked,
                    available=bool(self.latest) and numbers(self.latest)>numbers(VERSION))

    def save(self):
        state = dict(auto=self.auto, latest=self.latest, checked=self.checked, attempt=self.attempt, failures=self.failures)
        replace(self.path,json.dumps(state).encode())

    async def check(self, *, scheduled=False, enabled=None):
        async with self.lock:
            if enabled is not None:
                self.auto = enabled
                self.save()
                if not enabled:
                    return self.info()
            now = int(time.time())
            wait = 60
            if scheduled or enabled:
                wait = RETRY if self.attempt > self.checked and self.failures < 3 else DAY
            if (scheduled and not self.auto) or (self.attempt and 0 <= now-self.attempt < wait):
                return self.info()
            self.attempt = now
            try:
                self.latest = await latest_version()
            except (ClientError,OSError,ValueError,TimeoutError,RecursionError):
                self.failures = self.failures + 1 if self.failures < 3 else 1
            else:
                self.failures = 0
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
