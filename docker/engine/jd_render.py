"""Private one-shot Chromium renderer for the signed-in JD orders site.

The site loads orders after the static HTML. A sandboxed browser reads the
visible page. An optional private profile belongs to this HA account only.
Only the caller's selected JD session is used. No browser cookies are exported.
"""
import re
import time


# Read the visible order cards only. Do not collect addresses, contacts, order
# IDs, or a serialized copy of the page. Only real waybill labels are accepted.
_CARDS = r"""(() => {
    if (location.href === "about:blank" || document.readyState === "loading") return {state:"loading"};
    const login = ["passport.jd.com", "plogin.m.jd.com"].includes(location.hostname);
    const site = ({"order.jd.com":"desktop","trade.m.jd.com":"mobile"})[location.hostname];
    if (location.protocol !== "https:" || location.port || (!site && !login)) return {state:"unavailable"};
    const text = document.body?.innerText || "";
    if (/操作过于频繁|访问过于频繁|请求过于频繁/.test(text)) return {state:"limited"};
    if (/请完成安全验证|请先完成验证|请拖动滑块|访问受限|账号存在风险|账号异常|安全校验/.test(text) ||
        /verify|risk|challenge|captcha|safecheck/i.test(location.pathname)) return {state:"check"};
    if (login || /请(?:先|重新)?登录后查看订单|登录(?:状态)?已失效/.test(text)) return {state:"login"};
    const selector = '[class*="orderCard-"],.order-item,.order_item,.orderItem,.order-card,.order_box,.order-tb tbody[id^="tb-"]';
    const cards = Array.from(document.querySelectorAll(selector)).filter(c=>!c.querySelector(selector) && c.getClientRects().length);
    if (!cards.length) {
        const empty = document.querySelector('[class*="emptyStateWrapper"],.order-empty,.order_empty');
        const message = (empty?.innerText || text).replace(/\s+/g,"");
        if (/登录后查看|请先登录|登录后即可/.test(message)) return {state:"login"};
        if (/加载失败|重新加载|网络异常|系统繁忙|稍后重试/.test(message)) return {state:"incomplete"};
        const noOrders = /(?:暂无|没有|尚无|未找到|没找到|未查到|没有找到|没有查到|没有查询到|暂时无)(?:任何|相关的?|符合(?:筛选|搜索|查询)?条件的?|满足条件的?|此类|可显示的?)?订单/;
        const emptyCart = /还没(?:有)?(?:买过|购买|下过单|下单)|订单(?:列表)?(?:还是|是)?空空(?:如也|的)|订单列表为空/;
        const signedOut = /请登录|登录后再|点击登录|重新登录/.test(message);
        if (!signedOut && (noOrders.test(message) || (empty && emptyCart.test(message))))
            return {state:"empty", site, rows:[]};
        return {state:"loading", incomplete:Boolean(empty && empty.getClientRects().length)};
    }
    const rows = cards.slice(0,40).map((card,i) => {
        const get = (name,more) => (card.querySelector('[class*="'+name+'-"],'+more)?.innerText||"").trim();
        const title = get("productTitle",".goods-name,.goods_name,.p-name,.sku-name,.product-name,.item-name").slice(0,160);
        const pic = card.querySelector('[class*="goodImg-"] img,.goods-img img,.p-img img,.goods_img img,.sku-img img')?.src||"";
        const status = get("statusText",".order-status,.order_status,.orderStatus,.status,.state .ftx-02,.state .ftx-03").slice(0,32);
        const logistics = Array.from(card.querySelectorAll('[class*="logisticsBar-"],.logistics,.logistics-info,.track-info,.express-info,.order-track,.logistics_info'))
           .map(el=>el.innerText||"").join("\n");
        const hints = ["本人已签收","本人签收","已取件","待取件","待自提","已入柜","已入库","驿站代收","已签收","已送达","已完成","派送中","运输中","待揽收","待发货","已发货","已出库","已揽收","已取消"];
        // Match the full field before validation, never just the visible prefix of a masked ticket.
        const fields = logistics.matchAll(/(?:取件码|取货码|提货码|取件编号|取件号码?)\s*(?:[为是]\s*)?[:：]?\s*[【\[(（]?([A-Za-z0-9_*＊•●·…－\/-]+(?:[ \t]+[0-9*＊•●·…－\/-]+)*(?:\.{2,})?)/g);
        const tickets = new Set(Array.from(fields, m=>m[1].replace(/－/g,"-")));
        const ticket = tickets.size===1 ? [...tickets][0] : "";
        const plain = ticket.replace(/-/g, "");
        const validTicket = /^[A-Za-z0-9]{1,8}(?:-[A-Za-z0-9]{1,8}){0,3}$/.test(ticket)
            && plain.length>=3 && plain.length<=12 && /\d/.test(plain) && !/^\d{9,}$/.test(plain)
            && !/验证码|校验码|动态码|已失效|已作废|旧码|原取件码|取件码已隐藏/.test(logistics);
        const codes = [...new Set(Array.from(logistics.matchAll(/(?:物流单号|运单号码?|快递单号|运单编号|配送单号|货运单号)\s*[:：]?\s*([A-Za-z0-9-]{8,48})(?![A-Za-z0-9*＊-])/g),m=>m[1]))];
        const carrier = ["京东物流","京东快递","顺丰速运","顺丰快递","中通快递","圆通速递","申通快递","韵达快递","极兔速递","邮政快递","德邦快递"].find(v=>logistics.includes(v))||"";
        const eta = logistics.match(/预计(?:于|在)?\s*(?:今天|今日|明天|明日|后天|\d{1,2}月\d{1,2}日)\s*(?:(?:上午|下午|晚上)?\s*\d{1,2}(?::\d{2}|点|时)前?)?\s*(?:送达|到达|送到)/);
        const event = codes.length===1 ? hints.find(s=>logistics.includes(s)) || "" : "";
        return {i, title, image:pic.startsWith("https://")?pic.slice(0,1000):"",
                estimatedDeliveryDesc: codes.length===1 && eta ? eta[0] : "",
                status:status || event, date:get("orderTime",".order-time,.order_time,.dealtime").slice(0,30), codes,
                carrier:codes.length===1?carrier:"",
                pickupCode:codes.length===1 && validTicket && plain.toUpperCase()!==codes[0].replace(/-/g,"").toUpperCase() ? ticket : "",
                event};
    });
    return {state:"orders", site, rows};
})()"""

_DETAILS = r"""(() => {
    if(location.protocol!=="https:" || location.port ||
       !["details.jd.com","trade.m.jd.com"].includes(location.hostname))return null;
    const text=document.body?.innerText||"";
    if(/操作过于频繁|访问过于频繁|请求过于频繁/.test(text)) return {limited:true};
    if(/验证身份|请完成安全验证|请先完成验证|请拖动滑块|访问受限|账号存在风险|安全校验/.test(text) ||
       /verify|risk|challenge|captcha|safecheck/i.test(location.pathname))return {check:true};
    if(!/订单跟踪|订单信息|物流详情|物流信息|订单详情/.test(text))return null;
    const codes=Array.from(text.matchAll(/(?:物流单号|运单号码?|快递单号|运单编号|配送单号|货运单号)\s*[:：]?\s*([A-Za-z0-9-]{8,48})(?![A-Za-z0-9*＊-])/g),m=>m[1]);
    const carrier=["京东物流","京东快递","顺丰速运","顺丰快递","中通快递","圆通速递","申通快递","韵达快递","极兔速递","邮政快递","德邦快递"].find(v=>text.includes(v)) || "";
    const traces=[];
    // Date headings can be shared by consecutive rows within one shipment.
    if (new Set(codes).size === 1) {
        const selectors = ['.track-list li', '#track-list li', '.track-rcol li',
            '[class*="trackList"] li', '[class*="logisticsTrack"] li', '.track-list tr', '.logistics-list li', '.track-item'];
        const clean=el=>(el?.innerText||"").replace(/\s+/g," ").trim();
        const validDay=s=>{
            const parts=s.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:\s*(?:星期|周)[一二三四五六日天])?$/);
            if(!parts) return "";
            const [y,m,d]=parts.slice(1).map(Number);
            const dt=new Date(Date.UTC(y,m-1,d));
            return y>=2000 && y<=2100 && dt.getUTCMonth()===m-1 && dt.getUTCDate()===d
                ? dt.toISOString().slice(0,10) : "";
        };
        let previous=null, day="";
        for (const el of document.querySelectorAll(selectors.join(","))) {
            if(!el.getClientRects().length) { previous=null; day=""; continue; }
            if(previous!==el.previousElementSibling || !previous || previous.parentElement!==el.parentElement) day="";
            previous=el;
            const dateNode=el.querySelector(".date");
            const stamp=clean(el.querySelector(".time"));
            const detail=clean(el.querySelector(".txt"));
            let clock, message;
            if (el.matches(".track-list li, #track-list li") && stamp && detail) {
                const date=clean(dateNode);
                if(date) day=validDay(date);
                else if(/^\d{1,4}[-/年月]/.test(clean(el))) day="";
                const status=clean(el.querySelector(".stress-txt"));
                clock=stamp;
                message=status && !detail.startsWith(status) ? status+" "+detail : detail;
            } else {
                const match=clean(el).match(/^(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s*(?:(?:星期|周)[一二三四五六日天]\s*)?(\d{1,2}:\d{2}(?::\d{2})?)\s+(.{2,500})$/);
                day=match ? validDay(match[1]) : "";
                if(!match) continue;
                clock=match[2]; message=match[3];
            }
            if (!day || !/^(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(clock)) { day=""; continue; }
            if (message.length>500 || !/快递|配送|签收|包裹|揽收|派送|取件|分拣|运送|运输|到达|发出|出库|入库|转运|妥投|已取|仓库处理/.test(message)) continue;
            const city=message.match(/(?:^|\s)[【[]([\u4e00-\u9fa5]{2,10}(?:市|州|地区|盟))[】\]]/);
            traces.push({time:day+" "+clock.replace(/^(\d):/,"0$1:"),
                         text:message,...(city?{location:city[1]}:{})});
            if (traces.length >= 100) break;
        }
    }
    return {codes:[...new Set(codes)],carrier,traces};
})()"""


def _details(page, index):
    """Open only the site's read-only order detail link for this card."""
    primary = page.session
    tab = None
    try:
        page.session = None
        existing = {t["targetId"] for t in page.command("Target.getTargets")["targetInfos"]}
        page.session = primary
        opened = page.view("""(() => {
            if(location.protocol!=="https:" || location.port ||
               !["order.jd.com","trade.m.jd.com"].includes(location.hostname))return false;
            const selector = '[class*="orderCard-"],.order-item,.order_item,.orderItem,.order-card,.order_box,.order-tb tbody[id^="tb-"]';
            const card=Array.from(document.querySelectorAll(selector)).filter(c=>!c.querySelector(selector) && c.getClientRects().length)[%d];
            if(!card)return false;
            const links=Array.from(card.querySelectorAll('a[href]')).filter(el=>/^(订单详情|查看物流|物流详情)$/.test(el.innerText.trim()));
            for (const el of links){
                const u=new URL(el.href);
                if (u.protocol!=="https:" || u.username || u.password || u.port) continue;
                const expected={"order.jd.com":"details.jd.com","trade.m.jd.com":"trade.m.jd.com"};
                if(u.hostname!==expected[location.hostname] || !(/orderdetail|orderdetails|ordertrack|logistic|order_tracking|order_detail/i.test(u.pathname)
                   || (u.hostname==="details.jd.com" && u.pathname==="/normal/item.action")))continue;
                window.open(u.href,"_blank","noopener");return true;
            }
            const el=card.querySelector('[class*="detailLink-"]');
            if(!el || el.innerText.trim()!=="订单详情" || el.href)return false;
            el.click();return true;
        })()""" % index)
        if not opened:
            return {}
        page.session = None
        for _ in range(8):
            time.sleep(.3)
            targets = page.command("Target.getTargets")["targetInfos"]
            tab = next((t["targetId"] for t in targets if t["targetId"] not in existing
                        and t["type"] == "page" and t["url"].startswith((
                            "https://details.jd.com/", "https://trade.m.jd.com/order/",
                        ))), None)
            if tab:
                break
        if not tab:
            return {}
        page.session = page.command("Target.attachToTarget", targetId=tab, flatten=True)["sessionId"]
        for _ in range(7):
            time.sleep(.5)
            result = page.view(_DETAILS)
            if result and (result.get("codes") or result.get("check") or result.get("limited")):
                return result
        return {}
    finally:
        page.session = None
        if tab:
            page.command("Target.closeTarget", targetId=tab)
        page.session = primary


def read_orders(page, limit):
    last = None
    incomplete = False
    for attempt in range(25):
        time.sleep(.6)
        view = page.view(_CARDS)
        if not view or view.get("state") == "loading":
            incomplete = bool((view or {}).get("incomplete"))
            last = None
            continue
        if view.get("state") == "orders" and not all(r.get("status") for r in view["rows"]):
            # Allow lazy cards to load. One incomplete card must not discard
            # the others. Keep the original DOM indices for their detail links.
            usable = [row for row in view["rows"] if row.get("status")]
            if attempt < 5 or not usable:
                incomplete = True
                last = None
                continue
            view = dict(view, rows=usable, skipped_cards=len(view["rows"]) - len(usable))
        if view == last:
            # The empty placeholder can precede the asynchronous card list.
            if view.get("state") != "empty" or attempt >= 5:
                break
        last = view
    if not last or last.get("state") not in {"orders", "empty"}:
        return {"state": (last or {}).get("state", "incomplete" if incomplete else "unavailable")}
    rows = last["rows"]
    if not all(row.get("status") for row in rows):
        return {"state": "unavailable"}
    # Bound the work per refresh. Prioritize open orders and follow no other links.
    completed = {"已完成", "已收货", "已签收", "交易成功", "已评价"}
    candidates = [row for row in rows if len(row["codes"]) <= 1 and row["status"] not in
                  {"已取消", "交易关闭", "等待付款", "待付款", "待发货", "等待发货", "待出库"}
                  and not (row["codes"] and row["status"] in completed)]
    candidates.sort(key=lambda row: (row["status"] in completed, bool(row["codes"])))
    for row in candidates[:min(limit, 5)]:
        if page.deadline - time.monotonic() < 8:
            break
        try:
            detail = _details(page, row["i"])
        except (RuntimeError, TimeoutError, KeyError):
            break
        if detail.get("limited"):
            return {"state":"limited"}
        if detail.get("check"):
            last["details_blocked"] = True
            break
        if detail.get("codes"):
            if row["codes"] and set(row["codes"]) != set(detail["codes"]):
                continue
            if len(detail["codes"]) > 1:
                detail.update(carrier="", traces=[])
            row.update({k: v for k, v in detail.items() if v})
    return last


# Each stage reads only public, visible elements of the user's signed-in page.
# Never inspect private app state or send order IDs or navigation URLs to HA.
_HK_LIST = r"""(() => {
    if(location.href==="about:blank" || document.readyState==="loading") return {state:"loading"};
    const text=document.body?.innerText||"";
    if(/操作过于频繁|访问过于频繁|请求过于频繁/.test(text)) return {state:"limited"};
    if(/验证身份|安全验证|请先完成验证|请拖动滑块|访问受限|账号存在风险|安全校验/.test(text)
       || /verify|risk|challenge|captcha|safecheck/i.test(location.pathname)) return {state:"check"};
    if(/^(?:passport|plogin)\.jd\.(?:com|hk)$/.test(location.hostname) ||
       /请(?:先|重新)?登录后查看订单|登录状态已失效/.test(text)) return {state:"login"};
    if(location.origin!=="https://order.jd.hk" || location.pathname!=="/center/list.action")
        return {state:"unavailable"};
    const ids=new Map(), routes=new Map();
    const card="tbody[id],.order-item,.order-card,[class*='orderItem'],[class*='order-card'],[class*='orderCard'],[class*='order-item']";
    const add=(id,hint,url)=>{
        if(/交易关闭|已取消|待付款/.test(hint)) return;
        const priority=/待收货|等待收货|已发货|运输中|派送中/.test(hint)?0:
                       /待发货|等待发货|待出库|等待出库/.test(hint)?2:1;
        ids.set(id,Math.min(priority,ids.get(id)??1));
        // A card can have both an order-number link and a richer details link.
        if(url && (!routes.has(id) || (!routes.get(id).includes("&") && url.includes("&")))){
            routes.set(id,url);
        }
    };
    for(const a of document.querySelectorAll("a[href], [data-href]")) {
        if(!a.getClientRects().length || getComputedStyle(a).visibility!=="visible" ||
           a.closest("[disabled],[aria-disabled=true],[hidden],[aria-hidden=true],form")) continue;
        let u;
        try { u=new URL(a.href || a.dataset.href,location.origin); } catch { continue; }
        if(u.origin!=="https://details.jd.com" || u.username || u.password || u.hash ||
           u.pathname!=="/normal/item.action" || u.href.length>2048) continue;
        const keys=[...u.searchParams].filter(([k])=>k.toLowerCase()==="orderid");
        if(keys.length!==1 || !/^[0-9]{6,24}$/.test(keys[0][1])) continue;
        const id=keys[0][1];
        const label=(a.innerText||"").replace(/\s+/g,"");
        if(!/^(?:订单详情|查看订单详情|查看订单|查看详情|查看物流|物流详情|訂單詳情|訂單詳細)$/.test(label)
           && label.replace(/^(订单编号|订单号|訂單編號|訂單號)[:：]?/,"")!==id) continue;
        const hint=a.closest(card)?.innerText||"";
        const visible=[...hint.matchAll(/(?:订单编号|订单号码?|訂單編號|訂單號)\s*[:：]?\s*([0-9*＊]+)/g)];
        if(visible.some(m=>m[1]!==id)) continue;
        add(id,hint,u.href);
        if(ids.size===40) break;
    }
    // Some listings display a button instead of a details URL. Require one
    // complete, labelled ID in that same visible card. Never click an action,
    // inspect private framework state, or read an adjacent order.
    const buttons="button,[role='button'],a:not([href]),[class*='detail'],[class*='Detail'],[class*='btn'],span,div";
    for(const el of document.querySelectorAll(buttons)) {
        if(ids.size>=40) break;
        if(el.childElementCount && el.matches("div,span") && !el.matches("[role='button']")) continue;
        if(!/^(?:订单详情|查看订单详情|訂單詳情)$/.test((el.textContent||"").replace(/\s+/g,""))
           || !el.getClientRects().length || getComputedStyle(el).visibility!=="visible"
           || el.closest("a[href],[data-href],[disabled],[aria-disabled=true],[hidden],[aria-hidden=true],form")) continue;
        for(let row=el.closest(card);row;row=row.parentElement?.closest(card)) {
            const hint=row.innerText||"";
            const labels=[...hint.matchAll(/(?:订单编号|订单号码?|訂單編號|訂單號)\s*[:：]?\s*/g)];
            if(!labels.length) continue;
            if(labels.length>1) break;
            const text=hint.slice(labels[0].index+labels[0][0].length);
            const id=text.match(/^([0-9]{6,24})(?=$|\s|复制|複製)/);
            if(id) add(id[1],hint);
            break;
        }
    }
    if(!ids.size)return {state:"loading"};
    const sorted=[...ids].sort((a,b)=>a[1]-b[1]).map(a=>a[0]);
    const selected=sorted.slice(0,3).filter(id=>routes.has(id));
    return {state:"links", ids:sorted, ...(selected.length ? {
        routes:Object.fromEntries(selected.map(id=>[id,routes.get(id)]))
    } : {})};
})()"""


_VERIFIED_DETAIL = r"""(() => {
    if(location.href==="about:blank" || document.readyState==="loading")return {state:"loading"};
    const text=document.body?.innerText||"";
    if(/操作过于频繁|访问过于频繁|请求过于频繁/.test(text))return {state:"limited"};
    if(/安全验证|请先完成验证|请拖动滑块|访问受限|账号存在风险|安全校验/.test(text) ||
       /verify|risk|challenge|captcha|safecheck/i.test(location.pathname))return {state:"check"};
    if(/^(?:passport|plogin)\.jd\.(?:com|hk)$/.test(location.hostname) ||
        /请(?:先|重新)?登录后查看订单|登录状态已失效/.test(text))return {state:"login"};
    if(location.origin!=="https://details.jd.com" || location.pathname!=="/normal/item.action")
        return {state:"detail_redirect"};
    const expected="__ORDER__";
    const visible=new Set(Array.from(text.matchAll(/(?:订单编号|订单号码?|訂單編號|訂單號)\s*[:：]?\s*([0-9*＊]+)/g),m=>m[1]));
    if(visible.size!==1 || !visible.has(expected)) return {state:"loading"};
    const result=__DETAIL_READER__;
    if(result?.check)return {state:"check"};
    if(!result?.codes?.length) return {state:result?"no_waybill":"loading"};
    const field=selector=>Array.from(document.querySelectorAll(selector))
                    .find(el=>el.getClientRects().length);
    const title=field(".goods-name,.p-name,.sku-name,.item-name,.product-name")?.innerText||"";
    const image=field(".goods-img img,.p-img img,.sku-img img")?.src||"";
    const status=field(".order-status,.state-txt,.orderStatus")?.innerText||"";
    return {state:"orders",row:{...result,title:title.trim().slice(0,160),
        image:/^https:\/\/img\d+\.360buyimg\.com\//.test(image)?image.slice(0,1000):"",
        status:status.trim().slice(0,32)}};
})()""".replace("__DETAIL_READER__", _DETAILS)


def _jd_page_result(page, script, attempts):
    """Wait for a stable rendered row, including delayed logistics blocks."""
    previous = None
    pending, frames = None, 0
    for _ in range(attempts):
        if page.deadline - time.monotonic() < 2:
            break
        time.sleep(.5)
        view = page.view(script)
        # A browser redirect can briefly display a sign-in page. Observe the
        # original navigation only. A challenge or rate limit still stops now.
        state = view.get("state") if view else None
        if state in ("login", "detail_redirect", "no_waybill"):
            previous = None
            frames = frames + 1 if pending == state else 1
            pending = state
            continue
        pending, frames = None, 0
        if not view or view.get("state") == "loading":
            previous = None
            continue
        # Link parameters may change while the same rows remain visible.
        stable = view.get("ids") if state == "links" else view
        if state not in {"links", "orders"} or (previous is not None and stable == previous):
            return view
        previous = stable
    if frames >= 2:
        return {"state": pending}
    return {"state": "incomplete"}


def _hk_detail_target(key, routes):
    """Follow the visible site's original route only on the fixed read-only endpoint."""
    base = "https://details.jd.com/normal/item.action?"
    if not re.fullmatch(r"[0-9]{6,24}", key) or not isinstance(routes, dict):
        return None
    if key not in routes:
        # A button may expose only the visible order number.
        return base + "orderid=" + key
    url = routes[key]
    if not isinstance(url, str) or len(url) > 2048 or not url.startswith(base):
        return None
    seen = set()
    for item in url[len(base):].split("&"):
        name, sep, value = item.partition("=")
        name = name.lower()
        if name not in {"orderid", "source", "from", "passkey"} or name in seen or not sep:
            return None
        if name == "orderid" and value != key:
            return None
        if not re.fullmatch(r"(?:[A-Za-z0-9._~+=/-]|%[0-9A-Fa-f]{2})+", value):
            return None
        if re.search(r"%(?:0[0-9A-F]|1[0-9A-F]|7F)", value, re.I):
            return None
        seen.add(name)
    return url if "orderid" in seen else None


def read_hk_orders(page, options):
    """Use the separate HK list only to locate a user's own domestic details."""
    limit = min(3, max(0, options["limit"]))
    if not limit or not options.get("hk_list") or not options.get("cookies"):
        return {"state": "incomplete"}
    context = page.open_jd_isolated("order.jd.hk", options["hk_list"])
    try:
        page.command("Page.navigate", url="https://order.jd.hk/center/list.action")
        listing = _jd_page_result(page, _HK_LIST, 20)
    finally:
        page.discard_jd_context(context)
    if listing.get("state") == "login":
        return {"state": "login", "stage": "list"}
    if listing.get("state") != "links":
        return {"state": listing.get("state", "incomplete")}
    ids = list(dict.fromkeys(k for k in listing["ids"] if isinstance(k, str) and re.fullmatch(r"[0-9]{6,24}", k)))
    rows, outcomes = [], set()
    for key in ids[:limit]:
        if page.deadline - time.monotonic() < 6:
            break
        target = _hk_detail_target(key, listing.get("routes", {}))
        if not target:
            continue
        context = page.open_jd_isolated("details.jd.com", options["cookies"])
        try:
            page.command("Page.navigate", url=target)
            detail = _jd_page_result(page, _VERIFIED_DETAIL.replace("__ORDER__", key), 15)
        finally:
            page.discard_jd_context(context)
        if detail["state"] == "login":
            return {"state": "login", "stage": "detail"}
        if detail["state"] in {"check", "limited"}:
            return {"state": detail["state"]}
        if detail["state"] == "orders":
            rows.append(detail["row"])
        outcomes.add(detail["state"])
    if rows:
        return {"state":"orders", "rows":rows}
    for reason in ("detail_redirect", "no_waybill"):
        if reason in outcomes:
            return {"state":reason}
    return {"state":"incomplete"}


def read_site(page, options):
    if options.get("site") == "hk_desktop":
        return read_hk_orders(page, options)
    page.open_jd(options["cookies"], options.get("site", "desktop"))
    return read_orders(page, options["limit"])
