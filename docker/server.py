"""Standalone GuoTrace. One process, one owner, no HA dependency."""
import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass
import hmac
import logging
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import time

from aiohttp import web
from playwright.async_api import Error as BrowserError
from engine.const import PROVIDERS
from engine.api import (CainiaoError, CainiaoResponseError, CainiaoTokenError,
                        CainiaoRateLimitError, parse_cookie_header)
from carrier import failure, manual, fingerprint, http, read_account, timeline
from workspace import Workspace, Notice
from vault import Vault, tls
from bridge_api import Bridge, PickupFeed, bridge_zip
from pickup import display_rows, update_ticket
from updates import Updates, VERSION
from access import AccessCode
from web_access import DomainCertificate, authority, same_origin, web_authorities

ROOT = Path(__file__).parent / 'static'
ALLOWED = {'index.html', 'app.js', 'style.css', 'guotrace-logo.png', 'guotrace-map.js', 'guotrace-atlas.json'}
COOKIE = '__Host-gt_session'
MAX_SESSION = 30 * 86400
PASSIVE = {'list', 'frame', 'check', 'session_status'}
PAUSED = {'expired', 'verify', 'limit'}
INTERVAL = max(15, min(1440, int(os.getenv('INTERVAL', '30'))))
NOW = lambda: int(time.time())


@dataclass
class WebSession:
    """The selected idle time belongs to one browser, never to a shopping account."""
    idle: int
    expires: float
    deadline: float
    setup_token: str = ''
    setup_until: float = 0

    @classmethod
    def start(cls, minutes):
        if type(minutes) is not int or not 15 <= minutes <= MAX_SESSION // 60:
            raise Notice('自动锁定时间请填写 15 至 43200 之间的整数分钟。')
        now = time.monotonic()
        return cls(minutes * 60, now + minutes * 60, now + MAX_SESSION)

    def touch(self):
        self.expires = min(time.monotonic() + self.idle, self.deadline)

    def attach(self, response, token, *, renew=False):
        remaining = max(0, math.ceil(self.expires-time.monotonic()))
        response.headers['X-GuoTrace-Remaining'] = str(remaining)
        if renew:
            response.set_cookie(COOKIE, token, httponly=True, secure=True, samesite='Strict',
                                path='/', max_age=remaining if self.idle > 3600 else None)


def visible(account):
    result = {k: account.get(k) for k in ('id', 'name', 'site', 'last', 'state', 'message',
                                       'method', 'jd_site', 'changed', 'enabled', 'notes', 'hidden', 'attempt', 'follow_all', 'watch')}
    result['rows'] = list(display_rows(account))
    return result


class Manager:
    def __init__(self, path):
        self.store = Vault(path)
        self.bridge = Bridge(self.store.path)
        self.feed = PickupFeed(self.store.path)
        self.updates = Updates(self.store.path)
        self.flow = None
        self.sessions = {}
        self.attempts = defaultdict(list)
        self.locks = defaultdict(asyncio.Lock)
        self.workspace_lock = asyncio.Lock()
        self.sync_gate = asyncio.Semaphore(1)
        self.deadlines = {}
        self.jobs = {}


    @property
    def accounts(self):
        return self.store.accounts

    def session(self, token):
        session = self.sessions.get(token)
        if session and session.expires > time.monotonic():
            return session
        self.sessions.pop(token, None)
        raise web.HTTPUnauthorized()

    def limit(self, key, maximum, seconds):
        recent = [t for t in self.attempts[key] if time.monotonic()-t < seconds]
        if len(recent) >= maximum:
            raise Notice('操作太频繁，请稍后再试。')
        self.attempts[key] = recent + [time.monotonic()]

    async def clean_profile(self, key):
        if key and re.fullmatch('[a-f0-9]{64}', key):
            path = self.store.path / ('guotrace-jd-' + key)
            if path.is_dir() and not path.is_symlink():
                await asyncio.to_thread(shutil.rmtree, path, True)

    async def end(self):
        flow, self.flow = self.flow, None
        if flow:
            await flow.close()

    async def auth(self, action, data, user):
        async with self.workspace_lock:
            if self.flow and (self.flow.deadline <= time.monotonic() or self.flow.owner not in self.sessions):
                await self.end()
            if action in ('begin', 'import'):
                self.limit(('auth', user), 12, 300)
                if self.flow and self.flow.owner != user:
                    raise Notice('另一个管理窗口正在登录，完成或超时后再试。')
                await self.end()
                site, name, aid = data.get('site'), str(data.get('name','')).strip()[:36], data.get('id','')
                if site not in PROVIDERS or not name:
                    raise Notice('请选择平台并填写账号名称。')
                if aid and (aid not in self.accounts or self.accounts[aid]['site'] != site):
                    raise Notice('原账号不存在或平台不匹配。')
                if not aid and len(self.accounts) >= 30:
                    raise Notice('当前已达到 30 个账号上限。')
                if action == 'import':
                    creds = manual(site, str(data.get('text', '')), jd_source=data.get('jd_source', 'auto'))
                    return await self.bind(site, name, aid, creds, 'cookie')
                method = data.get('method')
                if method == 'web' and self.jobs:
                    raise Notice('正在同步账号，请稍后打开网页登录窗口。')
                if method == 'sms':
                    self.limit('sms', 1, 90)
                    self.limit('smsday', 5, 86400)
                flow = self.flow = Workspace(self.store.path, user, site, method, name, aid)
                try:
                    if aid and method == 'web' and not data.get('clean'):
                        async with self.locks[aid]:
                            result = await flow.open(http(), '', self.accounts[aid].get('profile'))
                    else:
                        result = await flow.open(http(), str(data.get('phone','')).strip())
                    return {**result, 'token': flow.token}
                except BaseException:
                    await self.end()
                    raise
            flow = self.flow
            if not flow or user != flow.owner or flow.token != data.get('token'):
                raise Notice('登录工作区已结束，请重新打开。')
            if action == 'close':
                await self.end()
                return {}
            if action == 'frame':
                return await flow.screen(data)
            if action == 'check':
                return await flow.check()
            if action == 'save':
                self.limit(('bind', flow.token), 5, 300)
                creds = await flow.credentials(data)
                profile = flow.profile if flow.context else ''
                try:
                    if profile:
                        await flow.close_browser()
                    return await self.bind(flow.site, flow.name, flow.replace_id, creds, flow.action, profile)
                except CainiaoResponseError:
                    if flow.site == 'jd' and profile:
                        raise Notice('已收到京东授权，但未能核实国内订单列表。请稍后查看京东官网「我的订单」，无需连续扫码。') from None
                    raise
                finally:
                    await self.end()
            raise Notice('不支持此操作。')

    async def bind(self, site, name, old_id, creds, method, profile=''):
        uid = fingerprint(site, creds)
        if any(k != old_id and a['uid'] == uid for k,a in self.accounts.items()):
            raise Notice('这个账号已经添加，请在原账号上选择重新登录。')
        aid = old_id or secrets.token_hex(12)
        async with self.locks[aid]:
            old = self.accounts.get(aid, {})
            if old_id and old.get('uid') != uid:
                raise Notice('与原账号身份不一致，已保留原账号。请核对后再试。')
            candidate = {**old, 'id': aid, 'name': name, 'uid': uid, 'site': site,
                         'creds': creds, 'profile':profile, 'method':method, 'attempt':NOW(),
                         'changed':0, 'web_retry_at':0, 'enabled':old.get('enabled',True)}
            async with self.sync_gate:
                async with asyncio.timeout(130):
                    fresh = await read_account(candidate)
            if fresh['uid'] != uid:
                raise Notice('平台账号核对失败，原数据未改动。')
            self.store.put(aid, fresh)
            if profile:
                self.flow.committed = True
            self.deadlines[aid] = NOW() + INTERVAL * 60
            await self.clean_profile(old.get('profile'))
            return {'id': aid, 'count': len(fresh['rows']), 'message':fresh.get('message','')}

    def can_resume(self, account):
        return (
            not self.flow and account.get('enabled') and account.get('state') not in PAUSED
            and account['site'] in ('cainiao', 'taobao') and account.get('method') == 'web'
            and re.fullmatch('[a-f0-9]{64}', account.get('profile') or '')
            and NOW() - account.get('web_retry_at', 0) >= 3600
        )

    async def resume_account(self, old, flow):
        creds = await flow.resume_orders(old['profile'])
        before = parse_cookie_header(old['creds']['cookie'])
        after = parse_cookie_header(creds['cookie'])
        # Only retry with a changed login from the same account, never for a UI preference.
        if not any(after.get(k) and after[k] != before.get(k)
                   for k in ('_m_h5_tk', '_m_h5_tk_enc', 'cookie2', 'sgcookie')):
            raise CainiaoTokenError()
        if fingerprint(old['site'], creds) != old['uid']:
            raise Notice('官网会话与原账号不符，已保留原账号和包裹。请在原账号上重新登录。')
        fresh = await read_account({**old, 'creds': creds, 'profile': flow.profile})
        if fresh['state'] == 'limit':
            raise CainiaoRateLimitError()
        if fresh['state'] != 'ok' or fresh['uid'] != old['uid']:
            raise CainiaoTokenError()
        return {**fresh, 'changed': NOW()}

    async def sync(self, aid):
        async with self.locks[aid], self.sync_gate, AsyncExitStack() as cleanup:
            old = self.accounts.get(aid)
            if not old:
                return
            recovery = None
            try:
                async with asyncio.timeout(130):
                    try:
                        fresh = await read_account(old)
                    except CainiaoTokenError:
                        if not self.can_resume(old):
                            raise
                        old = {**old, 'web_retry_at': NOW()}
                        recovery = Workspace(self.store.path, None, old['site'], 'web', old['name'], aid)
                        cleanup.push_async_callback(recovery.close)
                        fresh = await self.resume_account(old, recovery)
            except Exception as exc:
                state, message = failure(exc)
                if recovery and state == 'token_refresh':
                    message = '原官网会话未能恢复，已保留上次结果。仍按原间隔同步，官网恢复每小时最多尝试一次。'
                fresh = {**old, 'state':state, 'message':message}
                logging.warning('Sync %s / %s / %s',old['site'],state,type(exc).__name__)
            self.deadlines[aid] = NOW()+INTERVAL*60
            self.store.put(aid, {**fresh, 'attempt':NOW()})
            # Keep the old browser directory until the encrypted account write succeeds.
            if recovery and fresh.get('profile') == recovery.profile:
                recovery.committed = True
                await self.clean_profile(old['profile'])

    def schedule(self, aid, force=False):
        a = self.accounts[aid]
        if aid in self.jobs or (self.flow and (self.flow.action == 'web' or aid == self.flow.replace_id)):
            return False
        if force:
            if NOW() - a.get('attempt',0) < 60:
                return False
        elif (not a['enabled'] or a['state'] in PAUSED or
              self.deadlines.get(aid, a.get('attempt',0)+INTERVAL*60)>NOW()):
            return False
        job = self.jobs[aid] = asyncio.create_task(self.sync(aid))
        def complete(task):
            self.jobs.pop(aid, None)
            if not task.cancelled() and task.exception():
                logging.error('Storage error %s', type(task.exception()).__name__)
        job.add_done_callback(complete)
        return True

    async def request(self, action, data, user):
        if action in ('activity','session_status'):
            return {}
        if action == 'check_version':
            return await self.updates.check()
        if action == 'auto_version':
            if not isinstance(data.get('enabled'), bool):
                raise Notice('请确认是否开启每日检查。')
            return await self.updates.check(enabled=data['enabled'])
        if action == 'pickup_status':
            return self.feed.info()
        if action == 'pickup_create':
            self.limit(('pickups', user), 6, 90)
            try:
                return self.feed.issue(data.get('days'))
            except ValueError as exc:
                raise Notice('请选择有效期，或填写 1 至 365 之间的整数天数。') from exc
        if action == 'pickup_revoke':
            return self.feed.revoke()
        if action == 'ha_status':
            return self.bridge.info()
        if action == 'ha_create':
            self.limit(('ha', user), 6, 90)
            try:
                return self.bridge.issue(data.get('details'), full_tracking=data.get('full_tracking'),
                                         completed_days=data.get('completed_days', 14))
            except ValueError as exc:
                raise Notice('请重新选择 HA 已完成包裹的时间范围。') from exc
        if action == 'ha_revoke':
            return self.bridge.revoke()
        if action == 'list':
            return {'accounts':[visible(a) for a in self.accounts.values()], 'busy':list(self.jobs),
                    'interval':INTERVAL, 'updates':self.updates.info()}
        if action == 'logout':
            self.sessions.pop(user, None)
            async with self.workspace_lock:
                if self.flow and self.flow.owner == user:
                    await self.end()
            return {}
        if action in ('begin','import','close','check','frame','save'):
            return await self.auth(action, data, user)
        aid = data.get('id')
        if action == 'sync':
            keys = [aid] if aid in self.accounts else [] if aid else list(self.accounts)
            count = sum(self.schedule(k, True) for k in keys if aid or (
                self.accounts[k]['enabled'] and self.accounts[k]['state'] not in PAUSED))
            if not count:
                raise Notice('暂无可刷新的账号。请检查登录状态，或在上次同步一分钟后重试。')
            return {'started':count}
        if aid not in self.accounts:
            raise Notice('找不到这个账号。')
        async with self.locks[aid]:
            account = self.accounts.get(aid)
            if account is None:
                raise Notice('账号已移除。')
            if action == 'remove':
                if self.flow and self.flow.replace_id == aid:
                    raise Notice('请先结束该账号的登录工作区。')
                self.store.put(aid, None)
                await self.clean_profile(account.get('profile'))
                return {}
            if action == 'edit':
                name = str(data.get('name', '')).strip()[:36] or account['name']
                enabled = data.get('enabled',account['enabled']) is True
                follow = data.get('follow_all',account.get('follow_all',False)) is True
                self.store.put(aid, {**account, 'name':name, 'enabled':enabled, 'follow_all':follow})
                return {}
            pid = data.get('parcel')
            row = next((r for r in account['rows'] if r['parcel_id']==pid), None)
            if row is None:
                raise Notice('该包裹已更新，请刷新列表。')
            if action == 'ticket':
                updated = update_ticket(account, row, data)
                self.store.put(aid, updated)
                return {}
            if action == 'timeline':
                if account['state'] in PAUSED:
                    raise Notice('请先恢复账号登录。')
                self.limit(('track',aid,pid),1,60)
                async with asyncio.timeout(35):
                    updated = await timeline(account, row)
                self.store.put(aid, updated)
                return {'events':next(r.get('timeline', []) for r in updated['rows'] if r['parcel_id']==pid)}
            if action == 'watch':
                watch = dict(account.get('watch', {}))
                value = data.get('value')
                if value is None:
                    watch.pop(pid, None)
                elif isinstance(value, bool):
                    watch[pid] = value
                else:
                    raise Notice('无效的关注设置。')
                self.store.put(aid, {**account, 'watch':watch})
                return {}
            if action == 'note':
                notes = dict(account.get('notes', {}))
                text = str(data.get('text', '')).strip()[:100]
                if text: notes[pid] = text
                else: notes.pop(pid,None)
                self.store.put(aid, {**account, 'notes':notes})
                return {}
            if action == 'hide':
                hidden = set(account.get('hidden', []))
                if data.get('hidden') is True: hidden.add(pid)
                else: hidden.discard(pid)
                self.store.put(aid, {**account,'hidden':sorted(hidden)})
                return {}
            raise Notice('无效请求。')

    async def loop(self):
        while True:
            await asyncio.sleep(12)
            for token, session in list(self.sessions.items()):
                if time.monotonic() >= session.expires:
                    self.sessions.pop(token, None)
            if self.flow and not self.workspace_lock.locked() and (
                self.flow.deadline <= time.monotonic() or self.flow.owner not in self.sessions):
                async with self.workspace_lock:
                    with suppress(BrowserError, OSError):
                        await self.end()
            for aid in list(self.accounts):
                self.schedule(aid)

    async def lifecycle(self, app):
        live = {a.get('profile') for a in self.accounts.values()}
        for path in self.store.path.glob('guotrace-jd-*'):
            key = path.name.removeprefix('guotrace-jd-')
            if key not in live:
                await self.clean_profile(key)
        task = asyncio.create_task(self.loop())
        check = asyncio.create_task(self.updates.loop())
        yield
        check.cancel()
        with suppress(asyncio.CancelledError):
            await check
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await self.end()
        if self.jobs:
            await asyncio.gather(*self.jobs.values(), return_exceptions=True)


def build(manager, digest, host, port, *, ssl_context=None):
    access = AccessCode(manager.store.path, digest)
    allowed = {authority(x, port) for x in (host, '127.0.0.1', 'localhost')}
    websites = web_authorities(os.getenv('WEB_ORIGIN', ''))
    allowed.update(websites)

    @web.middleware
    async def protect(request, handler):
        def problem(message, status):
            body = {'error':message}
            if request.get('workspace_ended'):
                body['workspace_ended'] = True
            return web.json_response(body,status=status)

        try:
            result = await handler(request)
        except web.HTTPException as e:
            result = problem('请求被拒绝。',e.status)
        except (ValueError, TypeError, KeyError):
            result = problem('资料不完整，请核对登录方式和输入。',400)
        except BrowserError:
            result = problem('无法打开官方网页，请检查网络或改用其他登录方式。',422)
        except (Notice, CainiaoError, TimeoutError, OSError) as exc:
            result = problem(failure(exc)[1],422)
        except Exception as exc:
            logging.error('API failed: %s',type(exc).__name__)
            result = problem('操作未完成，原有数据已保留。',500)
        result.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff',
            'Referrer-Policy':'no-referrer','X-Frame-Options':'DENY',
            'Content-Security-Policy':"default-src 'self'; img-src 'self' data: https:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'"})
        return result

    async def static(request):
        name = request.match_info.get('file','index.html')
        if name not in ALLOWED:
            raise web.HTTPNotFound()
        return web.FileResponse(ROOT/name)

    async def api(request):
        if not same_origin(request.headers, allowed):
            return web.json_response({'error':'网页地址不匹配，请核对 WEB_ORIGIN、浏览器端口和代理转发的 Host。'},
                                     status=403)
        if request.content_type!='application/json' or request.headers.get('X-GuoTrace')!='1':
            raise web.HTTPForbidden()
        data = await request.json()
        if not isinstance(data,dict):
            raise web.HTTPBadRequest()
        action = request.match_info['action']
        user = request.cookies.get(COOKIE,'')
        if action in ('unlock', 'change_access'):
            if action == 'change_access':
                manager.session(user)
            manager.limit((action,request.remote), 10, 90)
            async with access.lock:
                body = {'ok':True}
                if action == 'unlock':
                    if not await access.matches(data.get('key')):
                        raise Notice('访问码不正确。')
                    session = WebSession.start(data.get('idle_minutes', 60))
                    if access.record is None:
                        session.setup_token = body['setup_token'] = secrets.token_urlsafe(32)
                        session.setup_until = time.monotonic() + 300
                    manager.sessions.pop(user, None)
                else:
                    session = manager.session(user)
                    if 'setup_token' in data:
                        proof = data['setup_token']
                        if (access.record is not None or not session.setup_token or
                                session.setup_until <= time.monotonic() or not isinstance(proof, str)
                                or not proof.isascii() or not hmac.compare_digest(session.setup_token, proof)):
                            raise Notice('设置时间已过，请关闭窗口，从右上角「访问码」重新修改。')
                    elif not await access.matches(data.get('current')):
                        raise Notice('当前访问码不正确。')
                    record = await access.prepare(data.get('new_key'))
                    manager.session(user)  # The browser could have locked while deriving the new key.
                    access.save(*record)
                    manager.sessions.clear()
                    session.setup_token = ''
                    session.touch()
                token = secrets.token_urlsafe(32)
                manager.sessions[token] = session
                result = web.json_response(body)
                session.attach(result, token, renew=True)
            return result
        session = manager.session(user)
        active = action not in PASSIVE
        if active:
            session.touch()
        try:
            payload = await manager.request(action, data, user)
            if websites and action in ('ha_status', 'ha_create', 'ha_revoke'):
                payload['local_address'] = 'https://' + authority(host, port)
            result = web.json_response(payload)
        except Exception:
            if action in ('save','frame','check'):
                flow = manager.flow
                request['workspace_ended'] = not (flow and flow.owner == user and flow.token == data.get('token'))
            raise
        if action=='logout':
            result.set_cookie(COOKIE, '', max_age=0, httponly=True, secure=True, samesite='Strict',path='/')
        elif manager.sessions.get(user) is session:
            session.attach(result, user, renew=active)
        else:
            raise web.HTTPUnauthorized()
        return result

    async def health(request):
        return web.json_response({'status':'ok','version':VERSION})

    async def pickup_read(request):
        if request.query or not manager.feed.valid(request.headers.get('Authorization', '')):
            raise web.HTTPUnauthorized()
        return web.json_response(manager.feed.snapshot(manager.accounts))

    async def ha_read(request):
        if not manager.bridge.valid(request.headers.get('Authorization','')):
            raise web.HTTPUnauthorized()
        snapshot = manager.bridge.snapshot(manager.accounts)
        info = manager.updates.info()
        snapshot['versions'] = {k:info[k] for k in ('current','latest','checked','failed','auto')}
        return web.json_response(snapshot)

    async def ha_download(request):
        manager.session(request.cookies.get(COOKIE,''))
        return web.Response(body=await asyncio.to_thread(bridge_zip), content_type='application/zip',
                            headers={'Content-Disposition':f'attachment; filename="GuoTrace-Bridge-{VERSION}.zip"'})

    app = web.Application(client_max_size=120000,middlewares=[protect])
    if directory := os.getenv('WEB_TLS_DIR'):
        cert = DomainCertificate(ssl_context, websites, directory)
        app.cleanup_ctx.append(cert.lifecycle)
    app.cleanup_ctx.append(manager.lifecycle)
    app.router.add_get('/health',health)
    app.router.add_get('/api/v1/parcels',ha_read)
    app.router.add_get('/api/v1/pickups',pickup_read)
    app.router.add_get('/ha-bridge.zip',ha_download)
    app.router.add_get('/',static)
    app.router.add_get('/guotrace/{file}',static)
    app.router.add_post('/api/{action}',api)
    return app


if __name__=='__main__':
    os.umask(0o077)
    Path.home().mkdir(exist_ok=True, parents=True)
    host, port, digest = os.getenv('BIND_IP','127.0.0.1'), os.getenv('PORT','18445'), os.getenv('ADMIN_SHA256','')
    if not re.fullmatch('[a-f0-9]{64}',digest):
        raise SystemExit('Missing admin key. Run setup_local.py before starting.')
    manager = Manager(os.getenv('GT_DATA','/data'))
    for logger in ('engine','aiohttp.access'):
        logging.getLogger(logger).setLevel(logging.CRITICAL)
    context = tls(manager.store.path, host)
    try:
        app = build(manager, digest, host, port, ssl_context=context)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    web.run_app(app, host='0.0.0.0', port=8443,
                access_log=None, ssl_context=context, shutdown_timeout=20)
