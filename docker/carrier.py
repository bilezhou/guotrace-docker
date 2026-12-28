"""Adapter between the standalone vault and the parcel-only provider clients."""
import asyncio
import hashlib
import re
from pathlib import Path
import time
from urllib.parse import unquote, urlsplit

from aiohttp import ClientSession, ClientTimeout, DummyCookieJar
from engine.api import (CainiaoAuthError, CainiaoVerificationRequired, CainiaoRateLimitError, CainiaoTokenError,
                        CainiaoConnectionError, CainiaoError, parse_cookie_header)
from engine.providers import create_provider_client, JdInternationalRedirect, WebOrderClient
from engine.web_login import SessionImportError, import_session, manual_cookie
from engine.models import DetailRotation, Parcel, ParcelStatus, _parse_event_time, newest_event
from pickup import can_add, reconcile
from workspace import Notice


def http():
    return ClientSession(cookie_jar=DummyCookieJar(), timeout=ClientTimeout(total=26))


def manual(site, text, *, jd_source="auto"):
    if site == 'xiaomi':
        return {'cookie': manual_cookie(text)}
    if site == 'jd':
        try:
            return import_session(site, text, jd_source=jd_source)
        except SessionImportError as exc:
            messages = {
                'web_mixed_accounts': '京东登录字段冲突，请使用同一个账号、同一个订单页的一次请求。',
                'web_wrong_site': '请使用京东国内站「我的订单」列表页，不能使用其他站点的请求。',
                'web_jd_source': 'Cookie 来源与所选入口不匹配，请核对电脑或手机网页，并使用国内订单列表页。',
                'web_jd_incomplete': '京东 Cookie 缺少所选入口的登录字段。电脑网页需要 pin 和 thor，手机网页需要 pt_pin 和 pt_key。',
            }
            raise Notice(messages.get(exc.code, '未识别到京东 Cookie，请核对订单列表页请求头中的 Cookie 值。')) from None
    if site in ('taobao', 'cainiao', 'pdd'):
        return import_session(site, text)
    raise Notice("请选择该平台支持的登录方式。")


def failure(err):
    # A missing temporary refresh is not a platform sign-out. Keep the usual schedule.
    if isinstance(err, CainiaoTokenError):
        return 'token_refresh', '临时令牌更新未完成。已保存的账号会在下次定时同步时再试，无需反复登录。'
    if isinstance(err, CainiaoVerificationRequired):
        return 'verify', '平台要求安全验证，已暂停自动同步。请在官网完成验证。'
    if isinstance(err, CainiaoRateLimitError):
        return 'limit', '平台请求受限，已暂停自动同步，请稍后再试。'
    if isinstance(err, JdInternationalRedirect):
        return 'verify', '订单页跳转至国际站，已停止读取。请确认京东国内订单页。'
    if isinstance(err, CainiaoAuthError):
        return 'expired', '登录未通过平台校验，请核对账号或重新登录。'
    if isinstance(err, (CainiaoConnectionError, TimeoutError, OSError)):
        return 'network', '平台连接超时或不可用，已保留上次结果。'
    if isinstance(err, Notice):
        return 'error', str(err)
    if isinstance(err, CainiaoError):
        return 'error', '平台暂未返回可识别的物流数据，稍后再试。'
    return 'error', '本次读取未完成，已保留之前的状态。'


def safe_image(value):
    if not isinstance(value, str):
        return ''
    try:
        url = urlsplit(value)
        host = url.hostname or ''
        if (url.scheme == 'https' and not url.username and url.port in (443, None)
                and any(host == s or host.endswith('.' + s) for s in (
                    'alicdn.com', 'tbcdn.cn', 'taobaocdn.com', 'cainiao.com', 'jd.com', '360buyimg.com',
                    'pddpic.com', 'pinduoduo.com', 'yangkeduo.com', 'mi.com', 'mi-img.com', 'fcbox.com'))):
            return value
    except ValueError:
        pass
    return ''


def serialize(snapshot, entry):
    rows = []
    for item in snapshot.parcels:
        row = item.as_dict()
        row.pop('account_id', None)
        if item.pickup_withheld:
            row['pickup_withheld'] = True
        row['image_url'] = safe_image(row.get('image_url'))
        row['entry_id'] = entry
        rows.append(row)
    for order in snapshot.untracked_orders:
        status = str(order.get('status', ''))
        if order.get('kind') != 'pending_shipment' and not any(
                label in status for label in ('待发货', '待出库', '等待发货', '已下单', '商家备货')):
            continue
        key = order.get('order_key') or str(order)
        rows.append(dict(parcel_id='pending-' + hashlib.sha256(key.encode()).hexdigest()[:20],
                         entry_id=entry, title=order.get('title') or '待发货订单',
                         canonical_status='pending_shipment', latest_event=status,
                         latest_time=order.get('date', ''), image_url=safe_image(order.get('image_url')),
                         timeline=[], tracking_number=''))
    return rows


def fingerprint(site, credentials):
    # Only stable, account-specific identifiers can bind a new login to an old account.
    c = parse_cookie_header(credentials.get('cookie', ''))
    if site == 'jd' and c.get('pt_pin') and c.get('pin') and unquote(c['pt_pin']) != unquote(c['pin']):
        raise Notice('京东登录字段属于不同账号，已停止读取，请在原账号重新登录。')
    value = {'cainiao': c.get('unb'), 'taobao': c.get('unb'),
             'pdd': c.get('pdd_user_id') or c.get('pdduid'),
             'jd': c.get('pt_pin') or c.get('pin'), 'xiaomi': credentials.get('user_id') or c.get('cUserId'),
             'fengchao': credentials.get('phone')}.get(site)
    if not value and site in ('taobao','cainiao') and c.get('lgc') and c.get('tracknick'):
        # Some existing desktop sessions lack unb. Bind both stable login labels.
        value = 'legacy:' + c['lgc'] + ':' + c['tracknick']
    if not value:
        raise Notice('未取得可核对的账号标识，请确认登录的是本人订单页，或换用完整 Cookie。')
    return hashlib.sha256((site + ':' + unquote(value)).encode()).hexdigest()


DETAIL_LIMIT = 6
MAP_FIELDS = ('origin_city', 'destination_city', 'route_cities')


async def backfill_history(client, account, rows, remaining, budget):
    """Rotate within this account's spare slots, without changing delivery state."""
    done = {row['parcel_id'] for row in rows if row['canonical_status'] in ('delivered', 'picked_up')}
    checked = done.intersection(account.get('map_checked', ()))
    cursor = account.get('map_after', '')
    if remaining <= 0 or account.get('import_hidden'):
        return sorted(checked), cursor, ''
    hidden = set(account.get('hidden', ()))
    # Resume by parcel ID so inserts, hidden rows and a restart cannot shift an index.
    start = next((i + 1 for i, row in enumerate(rows) if row['parcel_id'] == cursor), 0)
    issue = ''
    try:
        async with asyncio.timeout(budget):
            for row in rows[start:] + rows[:start]:
                pid = row['parcel_id']
                if pid not in done or pid in checked or pid in hidden or not row.get('tracking_number'):
                    continue
                if len(row.get('route_cities') or ()) > 1 or len(row.get('timeline') or ()) > 1:
                    continue
                # Advance before the await. A slow parcel stays eligible on the next lap.
                cursor = pid
                detail = await client.async_shipping_detail(row['tracking_number'])
                checked.add(pid)
                if detail.get('timeline'):
                    row['timeline'] = [event.as_dict() for event in detail['timeline']]
                for key in MAP_FIELDS:
                    if detail.get(key):
                        row[key] = detail[key]
                remaining -= 1
                if not remaining:
                    break
    except CainiaoTokenError:
        issue = 'token_refresh'
    except CainiaoRateLimitError:
        issue = 'limited'
    except CainiaoAuthError:
        raise
    except (TimeoutError, CainiaoError):
        # Preserve earlier successes, and leave the next attempt for a later sync.
        pass
    return sorted(checked), cursor, issue


def bound_identity(account):
    uid = fingerprint(account['site'], account['creds'])
    if account.get('uid', uid) != uid:
        raise Notice('账号身份发生变化，本次未保存。')
    return uid


async def read_account(account):
    started = time.monotonic()
    site, creds = account['site'], account['creds']
    uid = bound_identity(account)
    async with http() as session:
        client = create_provider_client(session, site, creds)
        rotation = getattr(client, 'rotation', None)
        if isinstance(rotation, DetailRotation):
            rotation.cursor = account.get('detail_cursor', 0)
        else:
            rotation = None
        if isinstance(client, WebOrderClient) and account.get('profile') and client.site == 'desktop':
            client.browser_profile = account['profile']
        # The first real list request is also the login check. Do not request it twice.
        snapshot = await client.async_fetch_snapshot(account['name'], detail_limit=DETAIL_LIMIT)
        if snapshot.stale:
            raise Notice('平台只返回旧数据，未替换现有登录。')
        if snapshot.jd_order_state == 'international_redirect':
            raise JdInternationalRedirect('domestic only')
        if snapshot.jd_order_state in ('verification', 'security_check'):
            raise CainiaoVerificationRequired()
        issue = getattr(client, 'sync_issue', '') if site in ('taobao', 'cainiao') else ''
        if site == 'jd' and not snapshot.parcels:
            if snapshot.jd_order_state == 'no_waybill' and any(r.get('tracking_number') for r in account.get('rows', ())):
                raise Notice('京东订单暂未提供可识别的运单号，已保留上次记录。请在国内订单详情中核对发货进度。')
            messages = {
                'list_incomplete': '京东订单页未加载完整，暂时无法确认数量。请在官网核对「全部订单」，无需反复登录。',
                'mobile_no_waybill': '京东手机网页通过了账号检查，但没读到运单。请核对手机网页的订单，或使用同账号的电脑网页入口。',
                'renderer_unavailable': '京东网页需要动态加载，当前浏览器组件不可用。请检查裹迹 Docker 或 HAOS 应用版本。',
                'page_unreadable': '京东网页未显示可识别的订单列表。请核对国内订单页，稍后再同步。',
            }
            if snapshot.jd_order_state in messages:
                raise Notice(messages[snapshot.jd_order_state])
        if snapshot.partial and not (snapshot.parcels or snapshot.untracked_orders or snapshot.order_summary):
            if issue == 'limited':
                raise CainiaoRateLimitError()
            if issue == 'token_refresh':
                raise CainiaoTokenError()
            raise Notice('平台没有返回可核实的列表，已保留原数据。')
        if snapshot.account_id != client.account_id:
            raise Notice('返回的账号与绑定信息不符，已停止保存。')
        if fingerprint(site, dict(creds, **client.credential_updates)) != uid:
            raise Notice('续期返回了其他账号，已拒绝覆盖。')
        rows = serialize(snapshot, account['id'])
        # A pre-fix order lookup could cache outbound scans on a return label.
        # Rebuild that cache only after a successful read, never on login failure.
        rebuild = site == 'pdd' and not account.get('pdd_trace_checked')
        previous = {} if rebuild else {r['parcel_id']: r for r in account.get('rows', [])}
        for row in rows:
            old = previous.get(row['parcel_id'])
            if old and old.get('tracking_number') == row.get('tracking_number'):
                # A delayed list or skipped detail must not reopen a confirmed receipt.
                if (old.get('canonical_status') in ('picked_up', 'delivered')
                        and row.get('canonical_status') in ('ready_for_pickup', 'out_for_delivery', 'in_transit')
                        and (signed := _parse_event_time(old.get('signed_time')))
                        and (listed := _parse_event_time(row.get('latest_time'))) and signed > listed):
                    for key in ('canonical_status', 'raw_status', 'latest_time', 'latest_location',
                                'latest_event', 'signed_time', 'timeline'):
                        row[key] = old.get(key, [] if key == 'timeline' else '')
                    row['pickup_code'] = ''
                for key in ('timeline', *MAP_FIELDS):
                    if not row.get(key) and old.get(key):
                        row[key] = old[key]
        checked = account.get('map_checked', [])
        map_after = account.get('map_after', '')
        if site in ('cainiao', 'taobao') and rotation and not snapshot.partial:
            used = len(rotation.checked)
            spare = min(2 if used else DETAIL_LIMIT, DETAIL_LIMIT - used)
            # Keep the optional pass inside the manager's 130 s sync deadline.
            budget = min(12, 115 - (time.monotonic() - started))
            if budget > 0:
                checked, map_after, issue = await backfill_history(client, account, rows, spare, budget)
                if issue:
                    snapshot.partial = True
        updated = dict(creds, **client.credential_updates)
        if fingerprint(site, updated) != uid:
            raise Notice('续期返回了其他账号，已拒绝覆盖。')
        result = {**account, 'creds': updated, 'uid': uid, 'rows': rows, 'last': int(time.time()),
                  'state': 'partial' if snapshot.partial else 'ok',
                  'message': '部分页面未返回，仅显示本次读到的记录。' if snapshot.partial else '',
                  'changed': int(time.time()) if updated != creds else account.get('changed', 0)}
        if site == 'pdd':
            result['pdd_trace_checked'] = True
        if rotation:
            result['detail_cursor'] = rotation.cursor
            if site in ('cainiao', 'taobao'):
                result['map_checked'] = checked
                result['map_after'] = map_after
        reconcile(result, previous, rotation, snapshot.partial)
        if snapshot.partial and issue == 'token_refresh':
            result['message'] = '临时令牌更新未完成，已保留本次读到的记录。请等待下次同步。'
        elif snapshot.partial and issue == 'limited':
            result.update(state='limit', message='平台限流，已保留本次读到的记录并暂停自动同步。请稍后再试。')
        if account.get('import_hidden'):
            pending = set(account['import_hidden'])
            hidden = set(account.get('hidden', []))
            for row in rows:
                number = re.sub('[^A-Z0-9]', '', (row.get('tracking_number') or '').upper())
                digest = hashlib.sha256((number or row['parcel_id']).encode()).hexdigest()
                if digest in pending:
                    hidden.add(row['parcel_id'])
                    pending.discard(digest)
            result.update(import_hidden=sorted(pending), hidden=sorted(hidden))
        if isinstance(client, WebOrderClient):
            result['jd_site'] = client.site
            if snapshot.order_summary.get('unresolved') and rows:
                result['message'] = '京东部分订单信息不完整，只显示本次能确认的包裹和待发货商品。'
        if site == 'jd' and not rows:
            if snapshot.jd_order_state == 'empty':
                result['message'] = '京东国内订单页显示暂无订单。'
            elif snapshot.untracked_orders:
                result['message'] = '已读到订单，暂未找到可展示的运单或待发货商品。'
            else:
                result['message'] = '暂未读到可展示的京东包裹，请核对国内订单页。'
        return result


async def timeline(account, row):
    """Refresh one waybill under the manager's account lock. Never advance the list sync time."""
    site, creds = account['site'], account['creds']
    number = row.get('tracking_number')
    if not number or site not in ('cainiao', 'taobao', 'pdd'):
        raise Notice('请刷新当前账号查看平台提供的物流信息。')
    uid = bound_identity(account)
    async with http() as session:
        client = create_provider_client(session, site, creds)
        parcel = Parcel(
            client.account_id, account['name'], number, source=site,
            canonical_status=ParcelStatus(row['canonical_status']),
            raw_status=row.get('raw_status') or '', latest_time=row.get('latest_time') or '',
            latest_event=row.get('latest_event') or '', latest_location=row.get('latest_location') or '',
            signed_time=row.get('signed_time') or '', pickup_withheld=bool(row.get('pickup_withheld')),
            pickup_code=row.get('pickup_code') or '', pickup_station=row.get('pickup_station') or '',
            carrier=row.get('carrier') or '', carrier_code=row.get('carrier_code') or '',
        )
        verified = await client.async_refresh_parcel(parcel)
        updated = dict(creds, **client.credential_updates)
        if fingerprint(site, updated) != uid:
            raise Notice('续期返回了其他账号，已拒绝覆盖。')
    refreshed = merge_tracking(row, parcel, verified)
    tickets = dict(account.get('local_tickets', {}))
    if not can_add(refreshed):
        tickets.pop(row['parcel_id'], None)
    rows = [refreshed if r['parcel_id'] == row['parcel_id'] else r for r in account['rows']]
    return dict(account, rows=rows, creds=updated, local_tickets=tickets,
                changed=int(time.time()) if updated != creds else account.get('changed', 0))


def merge_tracking(row, parcel, verified):
    """Protect newer evidence while allowing completed parcels to gain historical scans."""
    latest = newest_event(parcel.timeline)
    revoked = parcel.pickup_withheld and not row.get('pickup_withheld')
    # The station can publish a ticket after the arrival scan, without a new node.
    if (not latest and verified and not revoked and not parcel.pickup_withheld and parcel.pickup_code
            and row['canonical_status'] == parcel.canonical_status == ParcelStatus.READY_FOR_PICKUP
            and not row.get('pickup_code')):
        return dict(row, pickup_code=parcel.pickup_code, pickup_station=parcel.pickup_station,
                    code_checked_at=int(time.time()))
    if not latest and not revoked:
        raise Notice('平台没有提供更多可核实的轨迹。')
    scanned = _parse_event_time(latest.time) if latest else None
    known = _parse_event_time(row.get('latest_time'))
    closed = row['canonical_status'] in ('delivered', 'picked_up', 'cancelled', 'returned')
    stale = known and (not scanned or scanned < known)
    if not closed and stale and not revoked:
        raise Notice('平台轨迹早于当前记录或缺少时间，已保留原记录。')
    fields = parcel.as_dict()
    refreshed = dict(row)
    if latest and (closed or not stale):
        refreshed['timeline'] = fields['timeline']
        for key in (*MAP_FIELDS, 'next_station_eta', 'predicted_cities', 'estimated_delivery', 'carrier', 'carrier_code'):
            if fields.get(key):
                refreshed[key] = fields[key]
    if verified and scanned and not stale and not closed and parcel.canonical_status != ParcelStatus.UNKNOWN:
        for key in ('canonical_status', 'raw_status', 'latest_event', 'latest_location', 'latest_time',
                    'signed_time', 'pickup_code', 'pickup_station'):
            refreshed[key] = fields[key]
        if refreshed['pickup_code']:
            refreshed['code_checked_at'] = int(time.time())
    if revoked:
        refreshed.update(pickup_code='', pickup_withheld=True)
    return refreshed
