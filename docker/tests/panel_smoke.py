"""Browser test against the packaged dashboard with only synthetic HA states."""
import asyncio
import io
import os
from pathlib import Path
import sys
import zipfile

from aiohttp import web
from playwright.async_api import async_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge_api import bridge_zip

HTML = """<!doctype html><html lang="zh"><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<style>body{margin:0;background:#edf3f8;font:15px/1.55 sans-serif;--primary-color:#036a86;
--card-background-color:white;--divider-color:#dae5eb;--primary-text-color:#173345;--secondary-text-color:#526b79}
guotrace-docker-panel{height:100vh}</style>
<script type="module" src="/guotrace_bridge/guotrace-card.js"></script>
<guotrace-docker-panel></guotrace-docker-panel>
<script type="module">
const box=document.querySelector('guotrace-docker-panel');
const list=[{title:'折叠收纳箱',route_cities:['南京','上海','杭州'],group:'ready_for_pickup',
  pickup_code:'示例 01',pickup_source:'manual',pickup_station:'示例驿站',followed:true},
  {title:'笔记本',route_cities:['广州','南昌'],predicted_cities:['杭州'],group:'in_transit'},
  {title:'露营水杯',route_cities:['苏州','上海'],group:'out_for_delivery'}];
const groups=['all','in_transit','ready_for_pickup','out_for_delivery','pending_shipment','exception','other','done'];
window.draw=(details=true,dark=false,issue='ok',tracking=true)=>{
 const states={};
 for(const aid of ['all','demo']){
  for(const group of groups){
   const attrs={guotrace_docker:'https://localhost:18445',account_ref:aid,group,has_details:details,has_full_tracking:tracking&&details,completed_days:30};
   if(aid==='demo')Object.assign(attrs,{account:'演示账号',sync_state:issue,last_sync:1800000000,sync_enabled:true});
   else attrs.attention_count=issue==='ok'?0:1;
   const parcels=list.map((p,i)=>({...p,account:'演示账号',parcel_id:String(i),entry_id:'demo',
    tracking_number:tracking?'ABC123XYZ':undefined,masked_tracking_number:'ABC***XYZ',watch_id:'gt_example'+i,carrier:'示例速递'})).filter(p=>group==='all'||p.group===group);
   if(details&&group!=='all')attrs.parcels=parcels;
   states[aid+group]={attributes:attrs,state:String(parcels.length)};
  }
 }
 box.hass={states,themes:{darkMode:dark}}
};
draw();
</script></html>"""


async def test():
    with zipfile.ZipFile(io.BytesIO(bridge_zip())) as z:
        assets = {Path(k).name:z.read(k) for k in z.namelist() if "/frontend/" in k}
    async def asset(request):
        name = request.match_info["file"]
        types = {".css":"text/css",".js":"application/javascript",".json":"application/json"}
        return web.Response(body=assets[name],content_type=types[Path(name).suffix])
    async def index(request):
        return web.Response(text=HTML,content_type="text/html")
    app = web.Application()
    app.router.add_get("/",index)
    app.router.add_get("/guotrace_bridge/{file}",asset)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner,"127.0.0.1",0).start()
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.environ.get(
                "TEST_BROWSER_BIN",r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe" if os.name=="nt" else "/usr/bin/chromium"))
            page = await browser.new_page(viewport={"width":1280,"height":790})
            page.set_default_timeout(5500)
            errors=[]
            page.on("pageerror",lambda e:errors.append(str(e)))
            await page.goto("http://127.0.0.1:"+str(runner.addresses[0][1]))
            await page.wait_for_selector(".gt-pin")
            routes = await page.evaluate("""async () => {
              const {cityIndex,routeFor}=await import('/guotrace_bridge/guotrace-map.js');
              const find=cityIndex({上海:[0,0],苏州:[1,1],杭州:[2,2]});
              const timeline=['上海','苏州','杭州'].map((name,i)=>({time:String(i+1),text:'到达'+name+'市'}));
              return [{route_cities:['上海','杭州'],timeline},
                      {route_cities:['杭州'],timeline},
                      {route_cities:['杭州'],timeline:[timeline[0]],latest_event:'本人已签收',latest_time:'4'},
                      {latest_event:'预计明天抵达杭州市',latest_location:'杭州'}]
                .map(p=>routeFor(p,find,Number).points.map(c=>c.name));
            }""")
            assert routes == [["上海","苏州","杭州"],["上海","苏州","杭州"],["杭州"],[]],routes
            await expect(page.locator('article strong')).to_have_text('补录取件码 示例 01')
            if os.getenv("GT_PANEL_SCREEN"):
                await page.screenshot(path=os.environ["GT_PANEL_SCREEN"])
            await page.click("article h4")
            await expect(page.locator(".gt-selected")).to_have_count(1)
            await expect(page.locator(".gt-map-info")).to_contain_text("南京 → 上海 → 杭州")
            await expect(page.locator("dialog")).to_have_count(0)
            await page.click(".gt-map-info button:has-text('查看物流')")
            await expect(page.locator("dialog input")).to_have_value("gt_example0")
            await expect(page.locator("dialog")).to_contain_text("补录取件码")
            await expect(page.locator("dialog")).not_to_contain_text("ABC123XYZ")
            await page.click(".reveal")
            await expect(page.locator("dialog")).to_contain_text("ABC123XYZ")
            await page.keyboard.press("Escape")
            await page.select_option("#account","demo")
            await page.click("[data-k=in_transit]")
            await expect(page.locator("article")).to_have_count(1)
            await page.click(".summary")
            await expect(page.locator("dialog")).to_contain_text("广州 → 南昌")
            await page.click("dialog button")
            for width in (375,768,1010,1280):
                await page.set_viewport_size({"width":width,"height":760})
                await page.wait_for_timeout(90)
                assert await page.evaluate("document.documentElement.scrollWidth<=innerWidth"),width
                await expect(page.locator("canvas")).to_be_visible()
            await page.click("#map")
            await expect(page.locator("canvas")).to_have_count(0)
            await page.click("#map")
            await page.evaluate("draw(false)")
            await expect(page.locator("canvas")).to_have_count(0)
            await expect(page.locator("section")).to_contain_text("仅显示数量")
            await page.evaluate("draw(true,true)")
            await page.wait_for_selector(".gt-pin")
            await page.select_option("#account","all")
            await page.set_viewport_size({"width":375,"height":760})
            await page.evaluate("draw(false,false,'token_refresh')")
            await expect(page.locator(".note")).to_contain_text("临时令牌更新未完成 1 个")
            await expect(page.locator("#account option[value=demo]")).to_contain_text("临时令牌")
            await page.select_option("#account","demo")
            await expect(page.locator(".note")).to_contain_text("等下次同步")
            await expect(page.locator(".note")).to_contain_text("上次成功")
            for state, reason in [('expired','需重新登录'),('verify','需要验证'),('partial','部分同步'),
                                  ('network','连接异常'),('limit','平台限流'),('PRIVATE','同步异常')]:
                await page.evaluate("state=>draw(false,false,state)",state)
                await expect(page.locator(".note")).to_contain_text(reason)
                await expect(page.locator(".note")).not_to_contain_text("PRIVATE")
                assert await page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            await page.evaluate("draw(false)")
            await expect(page.locator(".note")).to_have_count(0)
            await page.evaluate("""() => {
              const card=document.querySelector('guotrace-docker-panel').card;
              card.setConfig({show_pickup:false,show_images:false});draw()
            }""")
            await page.click('[data-k=ready_for_pickup]')
            await expect(page.locator('article')).not_to_contain_text('示例 01')
            await expect(page.locator('article')).not_to_contain_text('示例驿站')
            await page.click('.summary')
            await expect(page.locator('dialog')).not_to_contain_text('示例 01')
            await expect(page.locator('dialog')).not_to_contain_text('示例驿站')
            await page.keyboard.press('Escape')
            await page.click('[data-k=all]')
            await page.evaluate("""() => {
              const card=document.querySelector('guotrace-docker-panel').card;
              card.setConfig({show_tracking_number:true,card_height:360});draw()
            }""")
            await expect(page.locator('article').first).to_contain_text("ABC123XYZ")
            await page.evaluate("draw(true,false,'ok',false)")
            await expect(page.locator('section')).not_to_contain_text("ABC123XYZ")
            await expect(page.locator('article').first).to_contain_text("ABC***XYZ")
            await expect(page.locator('ha-card')).to_contain_text("额外授权")
            await page.click('[data-k=done]')
            await expect(page.locator('ha-card')).to_contain_text('近 30 天')
            assert not errors,errors
            await browser.close()
    finally:
        await runner.cleanup()
    print("Panel mobile + desktop map, account/status selectors, details and summary-only mode OK")


if __name__=="__main__":
    asyncio.run(test())
