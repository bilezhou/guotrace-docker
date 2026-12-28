"""One short-lived, owner-bound workspace for interactive authorization."""
import asyncio
import base64
import io
import os
import secrets
import shutil
import time
from urllib.parse import urlsplit, quote

import qrcode
from PIL import Image
from playwright.async_api import async_playwright, Error as BrowserError, TimeoutError as BrowserTimeout
from engine.api import CainiaoRateLimitError, CainiaoTokenError, CainiaoVerificationRequired
from engine.const import PROVIDERS
from engine.providers import FengchaoClient
from engine.qr_login import TaobaoQrLogin
from engine.xiaomi_qr import XiaomiQrLogin
from engine.web_login import import_session, SessionImportError

SITES = {
    'jd': ('jd.com', '360buyimg.com', 'jdstatic.com', 'jdpay.com', 'jdcdn.com'),
    'pdd': ('yangkeduo.com', 'pinduoduo.com', 'pinduoduo.net', 'pddpic.com', 'pddstatic.com'),
    'taobao': ('taobao.com', 'tmall.com', 'alicdn.com', 'alibaba.com', 'alipay.com', 'tbcdn.cn', 'taobao.net'),
}
SITES['cainiao'] = SITES['taobao'] + ('cainiao.com',)


class Notice(Exception):
    """Only fixed, non-sensitive text may cross the API boundary."""


def allowed(site, url, top=False):
    try:
        u = urlsplit(url)
        if u.scheme != 'https' or u.port not in (443, None) or u.username is not None:
            return False
        host = u.hostname or ''
        domains = SITES[site]
        if top:
            domains = {'jd': ('jd.com',), 'taobao': ('taobao.com', 'tmall.com'),
                       'cainiao': ('taobao.com', 'tmall.com', 'cainiao.com'),
                       'pdd': ('yangkeduo.com', 'pinduoduo.com')}[site]
        return any(host == d or host.endswith('.' + d) for d in domains)
    except (KeyError, ValueError):
        return False


def portal(site):
    return PROVIDERS[site]['configuration_url']


def encode(data):
    return base64.b64encode(data).decode('ascii')


def frame_ready(raw):
    """Chromium can paint only the blank background during a redirect."""
    with Image.open(io.BytesIO(raw)) as frame:
        frame.draft('L', (180, 120))
        low, high = frame.convert('L').getextrema()
        return high - low > 12


# Report only the visible official image's position, never its source or contents.
JD_BOX = """() => {
    const img = document.getElementById("passport-main-qrcode-img");
    if (!img?.complete || !img.naturalWidth ||
        new URL(img.currentSrc || img.src, location.href).origin !== "https://qr.m.jd.com") return null;
    const {x,y,width,height} = img.getBoundingClientRect();
    if (width<72 || Math.abs(width-height)>4 || x<0 || y<0 ||
        x+width>innerWidth || y+height>innerHeight ||
        ![0.2,0.8].every(i=>{
            const cover = document.elementFromPoint(x+width*i,y+height*i);
            return cover===img || (cover?.closest('.qrcode-jd-logo-warp') &&
                document.elementsFromPoint(x+width*i,y+height*i).includes(img));
        })) return null;
    return [x,y,width,height];
}"""


def browser_login(site, rows):
    # Only cookies matching the official order URL from this login's isolated context.
    fields = {}
    for c in rows:
        if c['name'] not in fields and not any(k in c['value'] for k in '\r\n;'):
            fields[c['name']] = c['value']
    return import_session(site, '; '.join(k + '=' + v for k, v in fields.items()))


class Workspace:
    def __init__(self, base, owner, site, action, name, replace_id):
        self.owner, self.site, self.action = owner, site, action
        self.name, self.replace_id = name, replace_id
        self.token = secrets.token_hex(20)
        self.profile = secrets.token_hex(32)
        self.directory = base / ('guotrace-jd-' + self.profile)
        self.deadline = time.monotonic() + 300
        self.pw = self.context = self.qr = self.challenge = None
        self.capture = self.target = None
        self.started_with = None
        self.returned = False
        self.redirects = 0
        self.session = None
        self.verified = None
        self.last_check = 0
        self.committed = False
        self.orders_only = False
        self.size = (1220, 790) if site != 'pdd' else (430, 820)

    async def open(self, session, phone, previous=None):
        self.session = session
        if self.action == 'web' and self.site in SITES:
            if previous:
                # Only reuse this account's own private directory. Work on a copy so
                # closing a login attempt cannot invalidate the previous version.
                source = self.directory.parent / ('guotrace-jd-' + previous)
                if not source.is_dir() or source.is_symlink():
                    raise Notice('旧浏览器目录不可用，请选择新窗口登录。')
                await asyncio.to_thread(shutil.copytree, source, self.directory,
                    symlinks=True, ignore=shutil.ignore_patterns('Singleton*','Cache','Code Cache',
                        'GPUCache','ShaderCache','Crashpad','BrowserMetrics*','*.tmp','*.lock'))
                self.directory.chmod(0o700)
            else:
                self.directory.mkdir(mode=0o700)
            self.pw = await async_playwright().start()
            w, h = self.size
            self.context = await self.pw.chromium.launch_persistent_context(
                str(self.directory), executable_path=os.environ.get('BROWSER_BIN', '/usr/bin/chromium'),
                headless=True, timeout=85000, accept_downloads=False, service_workers='block', locale='zh-CN',
                timezone_id='Asia/Shanghai', viewport={'width': w, 'height': h},
                is_mobile=self.site == 'pdd', has_touch=self.site == 'pdd',
                args=['--disable-sync', '--disable-background-networking', '--disable-extensions',
                      '--disk-cache-size=33554432', '--disable-features=Translate'],
            )
            await self.context.route('**/*', self._filter)
            if self.site == 'jd' and previous:
                self.started_with = await self._jd_binding()
            if self.site in ('taobao', 'cainiao') and not previous:
                login = 'https://login.taobao.com/havanaone/login/login.htm?bizName=taobao&f=top&redirectURL='
                await self.page().goto(login+quote(portal(self.site), safe=''), wait_until='commit', timeout=32000)
            else:
                await self.home()
            self.deadline = time.monotonic() + 300
            return {'width': w, 'height': h}
        if self.action == 'qr' and self.site in ('taobao', 'cainiao', 'xiaomi'):
            self.qr = (XiaomiQrLogin if self.site == 'xiaomi' else TaobaoQrLogin)(session)
            state = await self.qr.async_start()
            buf = io.BytesIO()
            qrcode.make(state.code_content).save(buf, format='PNG')
            return {'image': encode(buf.getvalue())}
        if self.action == 'sms' and self.site == 'fengchao':
            self.challenge = await FengchaoClient.async_send_code(session, phone)
            return {'sent': True}
        raise Notice('该平台不支持这个登录方式。')

    async def _filter(self, route):
        req = route.request
        top = req.is_navigation_request() and req.frame.parent_frame is None
        if top and self.orders_only and not self._order_page(req.url):
            return await route.abort()
        if not allowed(self.site, req.url, top):
            return await route.abort()
        await route.continue_()

    def page(self):
        pages = self.context.pages if self.context else []
        if not pages:
            raise Notice('登录窗口已关闭，请重新打开。')
        return pages[-1]

    async def home(self):
        page = self.page()
        response = await page.goto(portal(self.site), wait_until='commit', timeout=32000)
        if self.orders_only:
            if response and response.status == 429:
                raise CainiaoRateLimitError()
            if response and response.status in (401, 403):
                raise CainiaoVerificationRequired()
            if not response or response.status != 200:
                raise CainiaoTokenError()

    def _order_page(self, url):
        return urlsplit(url)[:3] == urlsplit(portal(self.site))[:3]

    async def resume_orders(self, previous):
        """Use a copy of an existing web login. Never interact with a challenge."""
        if not previous or self.site not in ('cainiao', 'taobao') or self.action != 'web':
            raise CainiaoTokenError()
        self.orders_only = True
        try:
            async with asyncio.timeout(30):
                await self.open(None, '', previous)
                page = self.page()
                await page.wait_for_load_state('domcontentloaded')
                # Allow the portal to finish its normal asynchronous session updates.
                try:
                    await page.wait_for_load_state('networkidle', timeout=5000)
                except BrowserTimeout:
                    pass
                if not self._order_page(page.url) or len(self.context.pages) != 1:
                    raise CainiaoTokenError()
                if await page.evaluate("""() => Boolean(
                    document.querySelector('input[type="password"]')?.getClientRects().length ||
                    /请完成安全验证|请进行安全验证|滑动验证|扫码登录|密码登录|短信登录|登录后继续/.test(document.body?.innerText||'')
                )"""):
                    raise CainiaoVerificationRequired()
                creds = await self.credentials({})
                if not self._order_page(page.url) or self.page() is not page:
                    raise CainiaoTokenError()
                await self.close_browser()
                return creds
        except (BrowserError, TimeoutError, OSError, Notice, SessionImportError):
            raise CainiaoTokenError() from None

    async def _jd_binding(self):
        # Only inspect credentials already scoped to the chosen domestic order page.
        rows = await self.context.cookies([portal('jd')])
        try:
            browser_login('jd', rows)
        except SessionImportError:
            return None
        return {c['name']:c['value'] for c in rows if c['name'] in ('thor','pin','pt_pin','pt_key')}

    async def _jd_progress(self, page):
        valid = allowed('jd', page.url, True)
        host = urlsplit(page.url).hostname if valid else ''
        binding = await self._jd_binding()
        if binding and (host == 'order.jd.com' or
                        (binding != self.started_with and host in ('','passport.jd.com','www.jd.com'))):
            # A cross-site SSO tab can be blank or blocked even though JD has
            # finished. Saving still requires a verified domestic order request.
            return {'stage':'authorized','url':'order.jd.com'}
        if valid:
            return None
        self.redirects += 1
        if self.redirects <= 2:
            return {'pending':True, 'redirect':True}
        if not self.returned:
            self.returned = True
            await self.home()
            return {'pending':True, 'redirect':True}
        raise Notice('京东还未完成国内站授权，请确认手机提示，再点返回订单页。')

    async def screen(self, data):
        try:
            async with asyncio.timeout(50 if data.get('home') else 18):
                return await self._screen(data)
        except (BrowserError, TimeoutError):
            # A slow paint or a redirect must not permanently stop the live view.
            # The client can ask for the next frame without replaying a click.
            if not self.context or not self.context.pages:
                raise Notice('浏览器已关闭，请关闭弹窗重新登录。') from None
            return {'pending': True, 'slow': True}

    async def _screen(self, data):
        page = self.page()
        if data.get('home'):
            await self.home()
        if self.site == 'jd':
            progress = await self._jd_progress(page)
            if progress:
                return progress
        if not allowed(self.site, page.url, True):
            raise Notice('登录页跳转到了不支持的地址。可返回订单页或改用其他方式。')
        if 'x' in data:
            x, y = int(data['x']), int(data['y'])
            if not (0 <= x < self.size[0] and 0 <= y < self.size[1]):
                raise Notice('点击位置无效。')
            await page.mouse.click(x, y)
        if data.get('wheel'):
            await page.mouse.wheel(0, max(-540, min(540, int(data['wheel']))))
        # Capture the current viewport without waiting for web fonts or page load.
        if self.target != page:
            self.capture = await self.context.new_cdp_session(page)
            self.target = page
        url = page.url
        if not allowed(self.site, url, True):
            if self.site == 'jd':
                return {'pending':True, 'redirect':True}
            raise Notice('请返回订单页后重试。')
        host = urlsplit(url).hostname
        jd = self.site == 'jd' and host == 'passport.jd.com'
        box = await page.evaluate(JD_BOX) if jd else None
        frame = await self.capture.send('Page.captureScreenshot', {
            'format':'jpeg', 'quality':92, 'optimizeForSpeed':True,
        })
        if not allowed(self.site, page.url, True):
            if self.site == 'jd':
                return {'pending':True, 'redirect':True}
            raise Notice('请返回订单页后重试。')
        if page.url != url or not await asyncio.to_thread(frame_ready, base64.b64decode(frame['data'])):
            return {'pending':True, 'url':host}
        if box and box != await page.evaluate(JD_BOX):
            box = None
        if page.url != url:
            return {'pending':True}
        scanned = jd and not box and await page.evaluate(
            "() => /扫描成功|扫码成功|在手机上.*确认登录/.test(document.body?.innerText||'')")
        return {'url':host, 'image':frame['data'], 'box':box, 'scanned':scanned}

    async def check(self):
        if self.verified:
            return {'status': 'CONFIRMED'}
        if not self.qr:
            raise Notice('当前没有扫码任务。')
        if time.monotonic() - self.last_check < 2:
            return {'status': 'NEW'}
        self.last_check = time.monotonic()
        state = await self.qr.async_check()
        if state.status == 'CONFIRMED':
            self.verified = dict(self.qr.credentials)
        return {'status': state.status}

    async def credentials(self, data):
        if self.context:
            # Do not visit or read any profile outside the one created for this transaction.
            rows = await self.context.cookies([portal(self.site)])
            return browser_login(self.site, rows)
        if self.verified:
            return self.verified
        if self.challenge:
            self.verified = await FengchaoClient.async_complete_login(self.session, self.challenge,
                                                                    str(data.get('code', '')).strip())
            return self.verified
        raise Notice('请先在手机上完成扫码确认。')

    async def close_browser(self):
        try:
            if self.context:
                await self.context.close()
        finally:
            self.context = None
            self.capture = self.target = None
            if self.pw:
                await self.pw.stop()
                self.pw = None

    async def close(self):
        try:
            if self.qr and hasattr(self.qr, 'close'):
                self.qr.close()
            await self.close_browser()
        finally:
            if self.session:
                await self.session.close()
            if not self.committed and self.directory.exists():
                await asyncio.to_thread(shutil.rmtree, self.directory, True)
