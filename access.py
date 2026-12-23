"""Owner access for the web console. Independent of shopping accounts and HA."""
import asyncio
import hashlib
import hmac
import json
import secrets

from vault import replace
from workspace import Notice


def derive(key, salt):
    return hashlib.scrypt(key.encode(), salt=salt, n=32768, r=8, p=3,
                          maxmem=64 * 1024 * 1024, dklen=32)


class AccessCode:
    def __init__(self, path, bootstrap):
        self.path = path / 'access.json'
        self.bootstrap = bootstrap
        self.generation = hashlib.sha256(bootstrap.encode()).hexdigest()
        self.lock = asyncio.Lock()
        self.record = None
        if self.path.exists():
            # Fail closed on a damaged record. Only a deliberate configuration
            # change may re-enable the installation code.
            saved = json.loads(self.path.read_bytes())
            if saved['version'] != 1 or len(bytes.fromhex(saved['generation'])) != 32:
                raise ValueError('Invalid access configuration')
            if saved['generation'] == self.generation:
                salt, value = bytes.fromhex(saved['salt']), bytes.fromhex(saved['value'])
                if len(salt) != 16 or len(value) != 32:
                    raise ValueError('Invalid access record')
                self.record = salt, value

    async def matches(self, key):
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            return False
        if self.record is None:
            return hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), self.bootstrap)
        salt, expected = self.record
        return hmac.compare_digest(await asyncio.to_thread(derive, key, salt), expected)

    async def prepare(self, key):
        if not isinstance(key, str) or not 6 <= len(key) <= 128 or key.strip() != key or not key.isprintable():
            raise Notice('请使用 6 至 128 个可见字符，首尾不要留空格。')
        if await self.matches(key):
            raise Notice('请设置一个与当前访问码不同的新访问码。')
        salt = secrets.token_bytes(16)
        return salt, await asyncio.to_thread(derive, key, salt)

    def save(self, salt, value):
        record = dict(version=1, generation=self.generation, salt=salt.hex(), value=value.hex())
        try:
            replace(self.path, json.dumps(record).encode())
        except OSError:
            raise Notice('无法保存访问码，请检查数据卷的可用空间和写入权限。') from None
        self.record = salt, value
