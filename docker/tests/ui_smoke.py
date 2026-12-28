"""Exercise the local HTTPS UI with synthetic data only. No provider is contacted."""
import asyncio, hashlib, ssl, sys, tempfile, os, secrets, socket
from pathlib import Path
from unittest.mock import call, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.async_api import async_playwright, expect
from aiohttp import web
from engine.api import CainiaoClient, CainiaoTokenError
from engine.jd_render import _CARDS
from engine.models import Parcel, ParcelSnapshot, ParcelStatus, TrackingEvent
from server import Manager, build
from carrier import fingerprint, serialize
from workspace import Workspace
from vault import tls

async def domain_login(browser):
    from domain_fixture import certificate
    with tempfile.TemporaryDirectory() as temp, socket.socket() as sock:
        # A Windows kernel-assigned port can be browser-blocked (e.g. 4045).
        for attempt in range(8):
            port = 49152 + secrets.randbelow(16384)
            try:
                sock.bind(("127.0.0.1",port))
                break
            except OSError:
                if attempt == 7:
                    raise
        key = secrets.token_urlsafe(24)
        m = Manager(temp)
        path = Path(temp)
        context = tls(path, "127.0.0.1")
        origin = f"https://parcel.localhost:{port}"
        mirror = f"https://mirror.localhost:{port}"
        local = f"https://127.0.0.1:{port}"
        web_certs = path / "website"
        web_certs.mkdir()
        certificate(web_certs, "parcel.localhost", "mirror.localhost")
        with patch.dict(os.environ, WEB_ORIGIN=origin+","+mirror, WEB_TLS_DIR=str(web_certs)):
            app = build(m, hashlib.sha256(key.encode()).hexdigest(), "127.0.0.1", port, ssl_context=context)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            await web.SockSite(runner, sock, ssl_context=context).start()
            page = await browser.new_page(ignore_https_errors=True,viewport={"width":360,"height":785},locale="zh-CN")
            page.set_default_timeout(6000)
            try:
                await page.goto(origin+"/#bridge")
                await page.fill("#password",key)
                await page.click("#unlock button[type=submit]")
                await expect(page.locator("#haAddress")).to_have_value(local)
                await expect(page.locator("#haLocalHint")).to_contain_text("内网")
                assert await page.evaluate("document.querySelector('#content').scrollWidth<=document.querySelector('#content').clientWidth+1")
                if os.getenv("GT_SCREEN"):
                    await page.screenshot(path=str(Path(os.environ["GT_SCREEN"])/"domain-mobile.png"))
                await page.click("#haCreate")
                await page.wait_for_selector("#haKey")
                await expect(page.locator("#haAddress")).to_have_value(local)
                assert (await page.locator("#haKey").input_value()).split(".")[1] == hashlib.sha256(
                    ssl.PEM_cert_to_DER_cert((path/"local.crt").read_text("ascii"))).hexdigest()
                # The original browser cookie is scoped to its own host.
                await page.goto(mirror+"/#bridge")
                await expect(page.locator("#password")).to_be_visible()
                assert not await page.context.cookies([mirror])
                await page.fill("#password",key)
                await page.click("#unlock button[type=submit]")
                await expect(page.locator("#haAddress")).to_have_value(local)
                await expect(page.locator("#haRevoke")).to_be_visible()
                await page.goto(f"https://other.localhost:{port}/")
                await page.fill("#password",key)
                await page.click("#unlock button[type=submit]")
                await expect(page.locator("#toast")).to_contain_text("WEB_ORIGIN")
                assert len(m.sessions)==2
            finally:
                await page.close()
        finally:
            await runner.cleanup()


async def delay_next_list(page):
    """Hold one background snapshot until a newer user action has finished."""
    pending, release = asyncio.Event(), asyncio.Event()

    async def hold(route):
        snapshot = await route.fetch()
        pending.set()
        await release.wait()
        await route.fulfill(response=snapshot)

    await page.route("**/api/list", hold, times=1)
    await asyncio.wait_for(pending.wait(), 12)

    async def deliver():
        async with page.expect_response("**/api/list") as response:
            release.set()
        await (await response.value).finished()
        await page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")

    return deliver


async def portal_recovery(pw, binary):
    """A local-only copy of the account opens a simulated order page, never a login form."""
    url = "https://orders.example.invalid/list"
    creds = {"cookie": "unb=fixture; cookie2=initial"}
    with tempfile.TemporaryDirectory() as root:
        manager = Manager(root)
        key = "b" * 64
        folder = Path(root) / ("guotrace-jd-" + key)
        ctx = await pw.chromium.launch_persistent_context(str(folder), executable_path=binary)
        try:
            await ctx.add_cookies([dict(name="unb", value="fixture", url=url, expires=2145916800)])
        finally:
            await ctx.close()
        manager.store.put("sample", dict(site="cainiao", id="sample", name="测试", enabled=True,
            method="web", uid=fingerprint("cainiao", creds), creds=creds, profile=key, state="ok"))
        requests = []
        status = 200

        async def serve(flow, route):
            if route.request.url != url:
                return await route.abort()
            requests.append(url)
            await route.fulfill(status=status, content_type="text/html; charset=utf-8", body=html)

        with patch.dict(os.environ, BROWSER_BIN=binary), patch("workspace.portal", return_value=url), \
                patch.object(Workspace, "_filter", serve):
            html = """<body>我的订单<input hidden type="password"><script>
              setTimeout(()=>document.cookie="cookie2=renewed; Path=/; Secure; Max-Age=3600",100)
            </script></body>"""
            with patch.object(CainiaoClient, "_async_call", side_effect=[
                    CainiaoTokenError(), {"data":{"packages":[], "totalPage":1}}]) as api:
                await manager.sync("sample")
                saved = Manager(root).accounts["sample"]
                assert saved["state"] == "ok", saved["state"]
                assert api.await_count == 2 and requests == [url]
                assert "cookie2=renewed" in saved["creds"]["cookie"]
                assert not folder.exists() and saved["profile"] != key
            for status, body, expected in ((200, "请完成安全验证", "verify"), (429, "请求过多", "limit")):
                html = '<body>' + body + '<script>document.cookie="cookie2=invalid; Path=/"</script></body>'
                manager.store.put("sample", {**saved, "web_retry_at": 0})
                with patch.object(CainiaoClient, "_async_call", side_effect=CainiaoTokenError()) as api:
                    await manager.sync("sample")
                    paused = Manager(root).accounts["sample"]
                    assert paused["state"] == expected and api.await_count == 1, (status, paused["state"], api.await_count)
                    assert paused["profile"] == saved["profile"] and paused["creds"] == saved["creds"]
                    assert len(list(Path(root).glob("guotrace-jd-*"))) == 1
    print("Isolated order session restored, verification and throttling paused, original retained")


async def display_preferences(page, m, sample, snap):
    """Keep display settings local. Never revive an older scan after a newer completion."""
    original = m.accounts['shop']
    def item(i, status='ready_for_pickup', **kw):
        return dict(sample, entry_id='shop', parcel_id=f'item{i}', tracking_number=f'TEST3344000{i}',
                    title=f'测试快递 {i}', canonical_status=status, **kw)
    extra = [item(1, pickup_station='示例驿站'), item(2, pickup_withheld=True),
             item(3, 'pending_shipment'), item(4, pickup_code='STALE'),
             dict(item(4, 'picked_up'), parcel_id='completed', latest_time='2026-12-21 15:00:00')]
    m.store.put('shop', dict(original, rows=original['rows']+extra))
    await page.evaluate("localStorage.setItem('gt.display', '{bad')")
    await page.reload()
    await page.select_option('#retention', '-1')
    await expect(page.locator('#display')).to_be_visible()
    await page.click('[data-group=ready_for_pickup]')
    await expect(page.locator('.parcel')).to_have_count(3)
    await expect(page.locator('.station > .line > h3')).to_have_count(2)
    await expect(page.locator('.station > .line > h3').first).to_contain_text('示例驿站')
    await expect(page.locator('.pickup b')).to_have_text('DEMO-15')
    await expect(page.locator('#list')).not_to_contain_text('STALE')
    await expect(page.locator('.add-ticket')).to_have_count(1)
    await expect(page.locator('#list')).to_contain_text('请在原平台查看')
    await snap('pickup-list')
    await page.click('.add-ticket')
    await expect(page.locator('#ticketCode')).to_be_visible()
    await page.click('#close')
    await page.click('#display')
    for option in await page.locator('#prefs [name="sites"]').all():
        await option.uncheck()
    await page.click('#applyDisplay')
    await expect(page.locator('#toast')).to_contain_text('至少选择一个平台')
    await page.click('#close')
    await expect(page.locator('.parcel')).to_have_count(3)
    await page.click('#display')
    await page.uncheck('#prefs [value="pdd"]')
    await page.uncheck('#prefs [value="pending_shipment"]')
    await page.uncheck('#prefs [value="done"]')
    await page.click('#applyDisplay')
    await expect(page.locator('.parcel h3')).to_have_text('快递包裹')
    await expect(page.locator('.parcel img')).to_have_count(0)
    await expect(page.locator('#account option[value=shop]')).to_have_count(0)
    prefs = await page.evaluate("JSON.parse(localStorage.getItem('gt.display'))")
    assert prefs == {'sites':['pdd'], 'groups':['pending_shipment','done']}
    await expect(page.locator('#retention')).to_be_hidden()
    await page.reload()
    await expect(page.locator('.parcel')).to_have_count(1)
    await expect(page.locator('[data-group=pending_shipment], [data-group=done]')).to_have_count(0)
    await page.click('[data-page=map]')
    await expect(page.locator('.parcel')).to_have_count(1)
    await page.click('[data-page=accounts]')
    await expect(page.locator('#accounts')).to_contain_text('shop')
    await page.click('[data-page=list]')
    await page.set_viewport_size({'width':360,'height':740})
    await page.click('#display')
    await page.check('#prefs [value="pdd"]')
    await snap('settings-mobile')
    await page.click('#applyDisplay')
    await expect(page.locator('.parcel')).to_have_count(3)
    await expect(page.locator('#list')).not_to_contain_text('STALE')
    await page.click('[data-group=ready_for_pickup]')
    await snap('pickup-mobile')
    await page.click('#display')
    await page.uncheck('#prefs [value="ready_for_pickup"]')
    await page.click('#applyDisplay')
    await expect(page.locator('[data-group=ready_for_pickup]')).to_have_count(0)
    await expect(page.locator('.empty')).to_contain_text('显示设置')
    await page.set_viewport_size({'width':320, 'height':640})
    await page.emulate_media(color_scheme='dark')
    await page.click('#display')
    await snap('settings-small-dark')
    assert await page.locator('#content').evaluate('el => el.scrollWidth <= el.clientWidth')
    await page.click('#close')
    await page.emulate_media(color_scheme='light')
    assert await page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    await page.click('#display')
    await page.click('#resetDisplay')
    await page.click('#applyDisplay')
    await expect(page.locator('.parcel')).to_have_count(5)
    await expect(page.locator('[data-group=done] strong')).to_have_text('1')
    await page.set_viewport_size({'width':1280,'height':850})
    await page.select_option('#retention', '14')
    m.store.put('shop', original)
    await page.reload()


async def check():
    with tempfile.TemporaryDirectory() as temp:
        m = Manager(temp)
        key = secrets.token_urlsafe(24)
        runner = web.AppRunner(build(m,hashlib.sha256(key.encode()).hexdigest(),'127.0.0.1',19274))
        await runner.setup()
        await web.TCPSite(runner,'127.0.0.1',19274,ssl_context=tls(Path(temp),'127.0.0.1')).start()
        async with async_playwright() as pw:
            binary = os.environ.get('TEST_BROWSER_BIN',r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe' if os.name=='nt' else '/usr/bin/chromium')
            await portal_recovery(pw, binary)
            browser = await pw.chromium.launch(executable_path=binary)
            page=await browser.new_page(ignore_https_errors=True,viewport={'width':1280,'height':850},locale='zh-CN')
            page.set_default_timeout(6500)
            errors=[]
            page.on('pageerror',lambda err:errors.append(type(err).__name__+': '+str(err)[:120]))
            async def snap(name):
                if os.getenv('GT_SCREEN'):
                    await page.screenshot(path=str(Path(os.environ['GT_SCREEN'])/(name+'.png')))
            await page.goto('https://127.0.0.1:19274/')
            await page.wait_for_selector('#password')
            await snap('gate')
            await expect(page.locator('#idle')).to_have_value('60')
            await expect(page.locator('#customIdle')).to_be_hidden()
            await page.set_viewport_size({'width':360,'height':760})
            await page.select_option('#idle','custom')
            await page.fill('#idleMinutes','180')
            await expect(page.locator('#idleHint')).to_contain_text('私人设备')
            assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth+1')
            await page.fill('#password',key)
            await page.click('[data-reveal=password]')
            await expect(page.locator('#password')).to_have_attribute('type','text')
            await page.click('[data-reveal=password]')
            await page.click('#unlock button[type=submit]')
            await page.wait_for_selector('.empty')
            await page.wait_for_selector('#accessForm')
            await snap('first-login')
            await expect(page.locator('#currentKey')).to_have_count(0)
            key=secrets.token_urlsafe(12)
            await page.fill('#newKey',key)
            await page.fill('#confirmKey','mismatch')
            await page.click('#accessForm .primary')
            await expect(page.locator('#accessError')).to_contain_text('不一致')
            await page.fill('#confirmKey',key)
            await page.click('#accessForm .primary')
            await expect(page.locator('#modal')).not_to_be_visible()
            await page.click('#security')
            await expect(page.locator('#currentKey')).to_be_visible()
            await page.click('#later')
            assert next(iter(m.sessions.values())).idle == 180*60
            current=(await page.context.cookies())[0]
            assert current["httpOnly"] and current["secure"] and current['expires']>0
            # Reopen using the private device cookie. Never write it to a test artifact.
            resumed=await browser.new_context(ignore_https_errors=True,
                storage_state={'cookies':[current],'origins':[]})
            another=await resumed.new_page()
            await another.goto('https://127.0.0.1:19274/')
            await another.wait_for_selector('.empty', timeout=6500)
            await resumed.close()
            await page.set_viewport_size({'width':1280,'height':850})
            await snap('empty')
            await page.goto('about:blank')
            await page.goto('https://127.0.0.1:19274/#bridge')
            await page.wait_for_selector('#haCreate')
            await expect(page.locator('a[href="/ha-bridge.zip"]')).to_contain_text('下载')
            await page.click('#close')
            await page.click('[data-page=list]')
            with patch('updates.latest_version',return_value='1.10.0') as fetch:
                await page.click('#versionFoot')
                await expect(page.locator('#daily')).not_to_be_checked()
                await expect(page.locator('.release a[href*="supervisor_app"]')).to_have_count(0)
                await expect(page.locator('.release')).to_contain_text("NAS")
                await page.click('#checkNow')
                await expect(page.locator('.release h3')).to_contain_text('发现新版本 1.10.0')
                await page.check('#daily')
                await expect(page.locator('#daily')).to_be_enabled()
                assert m.updates.auto
                await page.click('#close')
                await page.reload()
                await expect(page.locator('#versions')).to_contain_text('1.10.0')
                await page.set_viewport_size({'width':360,'height':750})
                await page.click('#versions')
                await expect(page.locator('#daily')).to_be_checked()
                assert await page.evaluate("document.querySelector('#content').scrollWidth<=document.querySelector('#content').clientWidth+1")
                await page.uncheck('#daily')
                await expect(page.locator('#daily')).to_be_enabled()
                assert not m.updates.auto
                fetch.assert_awaited_once()
                await page.click('#close')
                await page.set_viewport_size({'width':1280,'height':850})
                m.updates.latest = ''
                m.updates.attempt = m.updates.checked = 0
                await page.reload()
                await page.wait_for_selector('.empty')
            # A version check does not install anything or open Home Assistant.
            with patch.dict(os.environ, GT_SUPERVISOR='1'):
                await page.set_viewport_size({'width':360,'height':740})
                await page.reload()
                await page.click('#versionFoot')
                release = page.locator('.release')
                await expect(release).to_contain_text('应用商店')
                await expect(release).not_to_contain_text('NAS')
                app = release.locator('a[href*="supervisor_app"]')
                await expect(app).to_have_attribute('href','https://my.home-assistant.io/redirect/supervisor_app/?app=94242326_guotrace')
                await expect(app).to_have_attribute('rel','noopener noreferrer')
                await expect(release.locator('a[href$="UPDATING.md#haos-应用"]')).to_have_count(1)
                assert await app.evaluate("a => a.getBoundingClientRect().height >= 44")
                assert await release.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                await snap('haos-version')
                await page.click('#close')
                await page.set_viewport_size({'width':1280,'height':850})
            await page.reload()
            await page.wait_for_selector('.empty')
            # A local fixture, with no navigation or requests to the provider.
            fixture = await browser.new_page()
            await fixture.set_content('<article class="order-item">加载中</article>'
                '<article class="order-item"><span class="order-status">已发货</span>'
                '<div class="logistics">京东物流 运单号：TEST123456</div></article>'
                '<article class="order-item"><div class="logistics">运输中 快递单号：TEST765432</div></article>')
            cards = await fixture.evaluate("location => " + _CARDS, {
                "protocol": "https:", "hostname": "order.jd.com", "href": "https://order.jd.com/center/list.action"
            })
            # A contact mask outside the field is harmless. A masked or conflicting ticket is not usable.
            messages = ("取件号：【03－002】，联系电话 138****0000", "取件码：03-002••", "取件码：03-002 ***",
                        "取件码：03-002，取件码：04-003", "取件码：03-002，验证码已发送", "取件码：03-002",
                        "您的取件码为：【03-002】，请及时取件")
            await fixture.set_content("".join(
                f'<article class="order-item"><div class="logistics">待取件 运单号：TEST00001234 {text}</div></article>'
                for text in messages))
            tickets = await fixture.evaluate("location => " + _CARDS, {
                "protocol": "https:", "hostname": "order.jd.com", "href": "https://order.jd.com/center/list.action"
            })
            assert [row["pickupCode"] for row in tickets["rows"]] == ["03-002", "", "", "", "", "03-002", "03-002"]
            assert "138" not in str(tickets)
            await fixture.close()
            assert cards["rows"][2]["status"] == "运输中" and cards["rows"][2]["codes"] == ["TEST765432"]
            assert cards["rows"][0]["status"] == "" and cards["rows"][1]["codes"] == ["TEST123456"]
            await page.click('#add')
            await page.select_option('#site','jd')
            await page.click('[data-mode=cookie]')
            await expect(page.locator('#jdSource')).to_have_value('auto')
            await expect(page.locator('#method a')).to_have_count(2)
            await page.set_viewport_size({'width':360,'height':760})
            await page.select_option('#jdSource','mobile')
            await page.fill('#cookie','pin=sample; thor=TEST_ONLY')
            await page.click('#start')
            await expect(page.locator('#toast')).to_contain_text('所选入口')
            assert not m.accounts and await page.locator('#cookie').is_visible()
            assert await page.evaluate('document.querySelector("dialog").scrollWidth<=document.querySelector("dialog").clientWidth+1')
            await page.set_viewport_size({'width':1280,'height':850})
            await page.click('[data-mode=web]')
            for platform in ['jd','pdd','cainiao','fengchao','xiaomi','taobao']:
                await page.select_option('#site',platform)
                assert await page.is_visible('#start')
            await page.click('#close')
            await page.click('[data-page=accounts]')
            await page.click('#ha')
            await expect(page.locator('#haTracking')).to_be_disabled()
            await expect(page.locator('#haHistory')).to_have_value("14")
            await page.check('#haDetails')
            await page.check('#haTracking')
            await page.uncheck('#haDetails')
            await expect(page.locator('#haTracking')).not_to_be_checked()
            await page.check('#haDetails')
            await page.check('#haTracking')
            await page.select_option('#haHistory','-1')
            await page.click('#haCreate')
            await page.wait_for_selector('#haKey')
            assert (await page.input_value('#haKey')).startswith('gt1.')
            await page.click('#close')
            await page.click('#ha')
            await page.wait_for_selector('#haRevoke')
            await expect(page.locator('#haHistory')).to_have_value("-1")
            await expect(page.locator('#haTracking')).to_be_checked()
            assert not await page.locator('#haKey').count()
            page.once("dialog", lambda d: asyncio.create_task(d.accept()))
            await page.click('#haRevoke')
            await expect(page.locator('#haRevoke')).to_have_count(0)
            await page.click('#close')
            await page.click('[data-page=list]')
            # A dedicated reader survives lock and does not expose the management session.
            await page.click('[data-page=accounts]')
            await page.set_viewport_size({'width':360,'height':720})
            await page.click('#shortcuts')
            await expect(page.locator('#feedDays')).to_have_value('365')
            await page.click('#feedCreate')
            await expect(page.locator('#feedKey')).to_be_visible()
            assert (await page.input_value('#feedKey')).startswith('Bearer gtp.')
            assert (await page.input_value('#feedUrl')).endswith('/api/v1/pickups')
            await page.click('#close')
            await page.click('#shortcuts')
            await expect(page.locator('#feedKey')).to_have_count(0)
            await snap('shortcuts-mobile')
            page.once("dialog", lambda d: asyncio.create_task(d.accept()))
            await page.click('#feedRevoke')
            await expect(page.locator('#feedRevoke')).to_have_count(0)
            await page.click('#close')
            await page.set_viewport_size({'width':1280,'height':850})
            await page.click('[data-page=list]')
            # A blank frame followed by a transient server failure must self-heal.
            import base64, io
            from PIL import Image
            buf=io.BytesIO()
            Image.new("RGB",(1220,790),"#79b8c1").save(buf,format="JPEG")
            calls=[]
            async def mock(route):
                action=route.request.url.split('/')[-1]
                if action=='begin':
                    return await route.fulfill(json={"width":1220,"height":790,"token":"test"})
                if action=='frame':
                    calls.append(route.request.post_data_json)
                    if len(calls)==1:return await route.fulfill(json={"pending":True})
                    if len(calls)==2:return await route.fulfill(status=503,json={"error":"network"})
                    return await route.fulfill(json={"image":base64.b64encode(buf.getvalue()).decode(),
                        "url":"passport.jd.com","box":[320,385,172,172]})
                return await route.fulfill(json={})
            await page.route("**/api/{begin,frame,close}",mock)
            await page.click('#add')
            await page.select_option('#site','jd')
            await page.click('#start')
            await page.wait_for_selector('#loading')
            await page.wait_for_selector('#frame',timeout=9500)
            assert len(calls)>=3 and all(set(v)=={'token'} for v in calls)
            await page.click('#zoomQr')
            await page.wait_for_selector('#bigQr')
            await page.set_viewport_size({'width':375,'height':800})
            assert await page.evaluate("document.querySelector('#content').scrollWidth<=document.querySelector('#content').clientWidth+1")
            await page.click('#zoomQr')
            await page.wait_for_selector('#frame')
            await page.click('#close')
            await page.wait_for_timeout(200)
            await page.unroute("**/api/{begin,frame,close}",mock)
            # A failed bind consumes the workspace. Do not overwrite its cause with a late frame.
            events=[]
            async def authorized(route):
                action=route.request.url.split('/')[-1]
                events.append(action)
                if action=='begin':
                    return await route.fulfill(json={'token':'mock-jd'})
                if action=='frame':
                    return await route.fulfill(json={'stage':'authorized','url':'order.jd.com'})
                return await route.fulfill(status=422,json={'workspace_ended':True,'error':'未能核实国内订单列表。'})
            await page.route('**/api/{begin,frame,save}',authorized)
            await page.click('#add')
            await page.select_option('#site','jd')
            await page.fill('#name','京东测试')
            await page.click('#start')
            await expect(page.locator('#loading')).to_contain_text('已收到京东登录授权')
            await page.click('#commit')
            await page.wait_for_selector('#backToLogin')
            await page.wait_for_timeout(1750)
            await expect(page.locator('#status')).to_contain_text('未能核实国内订单列表')
            await expect(page.locator('#retry')).to_have_count(0)
            await page.click('#backToLogin')
            await expect(page.locator('#site')).to_have_value('jd')
            await expect(page.locator('#name')).to_have_value('京东测试')
            assert events==['begin','frame','save'],events
            await page.click('#close')
            await page.unroute('**/api/{begin,frame,save}',authorized)
            # A recoverable pre-confirmation error must leave the original login usable.
            async def bind_success(route):
                action=route.request.url.split('/')[-1]
                events.append(action)
                if action=='begin':
                    return await route.fulfill(json={'width':1220,'height':790,'token':'mock-'+platform})
                if action=='frame':
                    if platform=='jd':
                        return await route.fulfill(json={'stage':'authorized','url':'order.jd.com'})
                    return await route.fulfill(json={'image':base64.b64encode(buf.getvalue()).decode(),
                                                     'url':'mobile.yangkeduo.com'})
                if platform=='pdd' and events.count('save')==1:
                    return await route.fulfill(status=422,json={'error':'请先在手机上确认'})
                return await route.fulfill(json={'count':0})
            await page.route('**/api/{begin,frame,save}',bind_success)
            for platform in ('jd','pdd'):
                events.clear()
                await page.click('#add')
                await page.select_option('#site',platform)
                await page.click('#start')
                await page.click('#commit')
                if platform=='pdd':
                    await expect(page.locator('#status')).to_contain_text('请先在手机上确认')
                    await expect(page.locator('#frame')).to_be_visible()
                    await expect(page.locator('#backToLogin')).to_have_count(0)
                    await page.click('#commit')
                await expect(page.locator('#modal')).not_to_be_visible()
                await expect(page.locator('#toast')).to_contain_text('账号已保存')
                assert events.count('begin')==1 and events.count('save')==(1 if platform=='jd' else 2)
            await page.unroute('**/api/{begin,frame,save}',bind_success)
            await page.set_viewport_size({'width':1280,'height':850})
            # One parcel across two platforms. Enrich only the overview, never the original rows.
            photo = 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()
            sample = dict(parcel_id='p',tracking_number='TEST00001234',canonical_status='ready_for_pickup',
                          latest_time='2026-12-20 16:00:00',title='示例商品',image_url=photo)
            scan = dict(sample,title='快递包裹',image_url='',pickup_code='DEMO-15',pickup_station='示例驿站')
            for aid,site,item in [('shop','pdd',sample),('station','cainiao',scan)]:
                m.store.put(aid,dict(id=aid,site=site,name=aid,last=1800000000,rows=[dict(item,entry_id=aid)],
                                     enabled=False,method='web',state='ok'))
            await page.reload()
            await expect(page.locator('.parcel')).to_have_count(1)
            await expect(page.locator('.parcel h3')).to_have_text('示例商品')
            await expect(page.locator('.parcel img')).to_have_attribute('src',photo)
            await expect(page.locator('.parcel .pickup b')).to_have_text('DEMO-15')
            await page.select_option('#account','station')
            await expect(page.locator('.parcel h3')).to_have_text('快递包裹')
            await expect(page.locator('.parcel img')).to_have_count(0)
            await page.select_option('#account','shop')
            await expect(page.locator('.parcel .pickup')).to_have_count(0)
            await page.select_option('#account','')
            await display_preferences(page, m, sample, snap)
            # Refresh in place. Keep draft text and clear the old ticket on collection.
            m.store.put('station', dict(m.accounts['station'], creds={'cookie':'unb=demo; cookie2=test'}))
            at = '2026-12-20 17:00:00'
            reply = dict(mail_no=scan['tracking_number'], timeline=[TrackingEvent(time=at, text='本人已签收')])
            await page.select_option('#retention','-1')
            await page.click('.parcel .link')
            await page.fill('#note', '正在编辑')
            with patch.object(CainiaoClient, '_async_detail', return_value=reply):
                await page.click('#track')
                await expect(page.locator('#timeline')).to_contain_text('本人已签收')
            await expect(page.locator('#modal .pair')).to_contain_text('已签收')
            await expect(page.locator('#modal #code')).to_have_count(0)
            await expect(page.locator('#note')).to_have_value('正在编辑')
            await expect(page.locator('.parcel')).to_have_count(1)
            await expect(page.locator('.parcel p')).to_have_text('本人已签收')
            await page.click('#close')
            await page.select_option('#retention','14')
            for aid in ('shop','station'):
                m.store.put(aid, dict(m.accounts[aid], rows=[dict(sample, entry_id=aid, tracking_number='TEST＊＊＊234')]))
            await page.reload()
            await expect(page.locator('.parcel')).to_have_count(2)
            exceptions = [dict(sample, entry_id='shop', parcel_id=state, canonical_status=state,
                               title=title, tracking_number=f'TEST0022000{i}') for i,(state,title) in enumerate(
                               [('exception','派送异常的包裹'), ('unknown','暂无状态的包裹')])]
            m.store.put('shop', dict(m.accounts['shop'], rows=exceptions))
            await page.set_viewport_size({'width':360,'height':810})
            await page.reload()
            await expect(page.locator('[data-group=exception] strong')).to_have_text('1')
            await page.click('[data-group=exception]')
            await expect(page.locator('.parcel h3')).to_have_text('派送异常的包裹')
            assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            await snap('mobile-exception')
            await page.click('[data-group=other]')
            await expect(page.locator('.parcel h3')).to_have_text('暂无状态的包裹')
            await page.set_viewport_size({'width':1280,'height':850})
            m.store.put('shop',None)
            m.store.put('station',None)
            parcels=[]
            for i,status in enumerate((ParcelStatus.READY_FOR_PICKUP, ParcelStatus.IN_TRANSIT,ParcelStatus.OUT_FOR_DELIVERY)):
                p=Parcel('sample','样例账号','TEST00000'+str(i),title=['帆布通勤包','便携蓝牙音箱','马克杯'][i],canonical_status=status,
                    pickup_code='A-01' if i==0 else '',carrier='示例速递',latest_location='杭州市',
                    latest_event=['已送至小区东门驿站，请及时取件','快件到达杭州转运中心','快递员正在派送'][i],
                    timeline=[TrackingEvent(text='快件到达杭州市',location='杭州市'),TrackingEvent(text='上海市已发出',location='上海市')])
                parcels.append(p)
            rows=serialize(ParcelSnapshot('sample','样例账号',parcels,''),'demo')
            m.store.put('demo',dict(id='demo',site='jd',name='样例账号',last=1800000000,rows=rows,enabled=False,method='web',state='ok'))
            await page.reload()
            await page.wait_for_selector('.parcel')
            await snap('parcels')
            await page.set_viewport_size({'width':375,'height':810})
            await expect(page.locator('#account')).not_to_be_visible()
            await page.click('#moreFilters')
            await expect(page.locator('#account')).to_be_visible()
            await page.click('#moreFilters')
            await snap('mobile-pickup')
            await page.click('.parcel:has-text("便携蓝牙音箱") .link')
            await expect(page.locator('#track')).to_have_text('刷新当前账号')
            await page.click('.ticket summary')
            await page.fill('#ticketCode','03-008')
            await page.fill('#ticketStation','示例东门')
            # Keep the real scheduler so its 12-second poll skips this disabled account.
            with patch.object(m, 'sync') as sync:
                assert not m.schedule('demo')
                await page.click('#track')
                await expect(page.locator('#toast')).to_contain_text('保留了未保存的输入')
                sync.assert_awaited_once_with('demo')
                await expect(page.locator('#ticketCode')).to_be_visible()
                await expect(page.locator('#ticketCode')).to_have_value('03-008')
                await expect(page.locator('#ticketStation')).to_have_value('示例东门')
            assert await page.evaluate("document.querySelector('#content').scrollWidth<=document.querySelector('#content').clientWidth+1")
            await page.click('#ticketForm button.primary')
            await expect(page.locator('#modal')).not_to_be_visible()
            await expect(page.locator('[data-group=ready_for_pickup] strong')).to_have_text('2')
            await page.reload()
            await page.fill('#search','03-008')
            await expect(page.locator('.parcel')).to_have_count(1)
            await expect(page.locator('.parcel .pickup')).to_contain_text('补录取件码')
            await expect(page.locator('.parcel')).to_contain_text('示例东门')
            await page.context.grant_permissions(['clipboard-read','clipboard-write'])
            await page.click('.parcel .pickup')
            await expect(page.locator('#modal')).not_to_be_visible()
            assert await page.evaluate('navigator.clipboard.readText()')=='03-008'
            await page.click('.parcel .link')
            await page.click('.ticket summary')
            await expect(page.locator('#ticketCode')).to_have_value('03-008')
            await page.click('#clearTicket')
            await expect(page.locator('.parcel')).to_have_count(0)
            await page.fill('#search','')
            await expect(page.locator('[data-group=ready_for_pickup] strong')).to_have_text('1')
            await page.set_viewport_size({'width':1280,'height':850})
            await page.click('.parcel .link')
            await page.select_option('#watch','yes')
            await expect(page.locator('.parcel h3').first).to_contain_text('★')
            await page.fill('#note','测试备注')
            with patch.object(m, 'sync') as sync:
                await page.click('#track')
                await expect(page.locator('#toast')).to_contain_text('保留了未保存的输入')
                await expect(page.locator('#note')).to_have_value('测试备注')
                await page.click('#saveNote')
                await expect(page.locator('.parcel').first).to_contain_text('测试备注')
                await page.click('#track')
                await expect(page.locator('#modal')).not_to_be_visible()
                assert sync.await_args_list == [call('demo'), call('demo')]
            old_list = await delay_next_list(page)
            await page.click('.parcel .link')
            await page.click('#hide')
            await expect(page.locator('.parcel')).to_have_count(2)
            await old_list()
            assert await page.locator('.parcel').count() == 2, 'Late refresh undid hide'
            await page.click('#hidden')
            await expect(page.locator('.parcel')).to_have_count(1)
            await page.click('#hidden')
            await page.select_option('#retention','7')
            await page.click('#followed')
            await expect(page.locator('.parcel')).to_have_count(0)
            await page.click('.empty button')
            await expect(page.locator('#retention')).to_have_value('7')
            await expect(page.locator('.parcel')).to_have_count(2)
            await page.click('[data-page=accounts]')
            m.deadlines['demo']=float('inf')
            m.store.put('demo',dict(m.accounts['demo'],state='token_refresh',enabled=True))
            await page.reload()
            await expect(page.locator('#alert')).to_contain_text('临时令牌更新未完成')
            await page.click('#alert')
            await expect(page.locator('.account .badge')).to_have_text('临时令牌更新未完成')
            m.store.put('demo',dict(m.accounts['demo'],state='ok',enabled=False))
            await page.reload()
            await page.click('[data-page=accounts]')
            await page.click('[data-do=edit]')
            await page.check('#followAll')
            await page.click('#save')
            await page.click('[data-page=map]')
            await expect(page.locator('.parcel h3').filter(has_text='★')).to_have_count(2)
            await page.wait_for_selector('.gt-pin')
            await page.click('.parcel .gt-locate')
            await expect(page.locator('.gt-map-info')).to_contain_text('上海 → 杭州')
            await snap('map')
            for width in [320,375,390,768,1400]:
                await page.set_viewport_size({'width':width,'height':844})
                for tab in ['list','accounts','map']:
                    await page.click('[data-page='+tab+']')
                    await page.wait_for_timeout(120)
                    assert await page.evaluate('document.documentElement.scrollWidth<=window.innerWidth+1'),(width,tab)
                    assert await page.evaluate('[...document.querySelectorAll(".actions button:not([hidden])")].every(b=>b.scrollWidth<=b.clientWidth+1)'),(width,tab)
                    if width==390:await snap('mobile-'+tab)
            await page.click('#lock')
            await page.wait_for_selector('#gate')
            await expect(page.locator('#idle')).to_have_value('60')
            assert not m.sessions
            await page.fill('#password',key)
            await page.click('#unlock button[type=submit]')
            await page.wait_for_selector('#main')
            await expect(page.locator('#accessForm')).to_have_count(0)
            await page.click('#security')
            await page.fill('#currentKey',key)
            await page.fill('#newKey','new-code-demo')
            await page.fill('#confirmKey','new-code-demo')
            await page.click('#accessForm .primary')
            await expect(page.locator('#modal')).not_to_be_visible()
            assert next(iter(m.sessions.values())).idle == 3600
            assert (await page.context.cookies())[0]['expires'] == -1
            old_list = await delay_next_list(page)
            await page.click('#versionFoot')
            await page.wait_for_selector('#daily')
            next(iter(m.sessions.values())).expires=0
            await page.click('#checkNow')
            await page.wait_for_selector('#gate')
            await expect(page.locator('#modal')).not_to_be_visible()
            await old_list()
            assert await page.locator('#main').is_hidden(), 'Late refresh undid lock'
            assert not errors,errors
            await domain_login(browser)
            await browser.close()
        await runner.cleanup()
        print('UI smoke passed')
if __name__=='__main__':asyncio.run(check())
