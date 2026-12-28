"""Separate read-only grants for Home Assistant and pickup reminders."""
import hashlib
import hmac
import io
import json
from pathlib import Path
import re
import secrets
import time
import zipfile
from urllib.parse import urlsplit

from engine.models import _parse_event_time
from pickup import display_rows
from vault import certificate_pin, replace

HISTORY_DAYS = (0, 3, 7, 14, 30, -1)
ACTIVE = ('ready_for_pickup', 'in_transit', 'out_for_delivery', 'pending_shipment', 'exception')
CLOSED = ('delivered', 'picked_up', 'returned', 'cancelled')
FIELDS = ('parcel_id', 'title', 'carrier', 'masked_tracking_number', 'canonical_status',
          'latest_time', 'estimated_delivery', 'origin_city', 'destination_city',
          'route_cities', 'predicted_cities', 'next_station_eta')


# Reuse the offline map index. Never send raw location or route text to HA.
_CITIES = json.loads((Path(__file__).parent / "static/guotrace-atlas.json").read_text("utf-8"))["cities"]
_PLACE = re.compile("|".join(re.escape(n) for n in sorted(_CITIES, key=len, reverse=True)
                              if re.fullmatch("[一-鿿]+", n)))
_ONWARD = re.compile("发往|前往|开往|寄往|去往|运往|送往|将到达|即将|目的地|目的城市|下一站|预计|预估")
_END = re.compile("地址|电话|收件|发件人|寄件人|联系|热线|客服|如有|签收人")


def city(text, structured=False):
    line = _END.split(str(text or "")[:180], 1)[0].strip()
    for match in _PLACE.finditer(line):
        before, after = line[:match.start()], line[match.end():]
        if re.match("大道|大街|街|路|公路|巷|小区|大学|银行|酒店|公寓|花园|大厦|公司|航空|商城", after):
            continue
        if ((structured and not before and not after)
                or re.match(r"市|分拨|转运|中转|物流|分拣|集散|处理|快递|网点|中心|机场|站|港|仓|】|\]", after)
                or re.search(r"(离开|抵达|到达了?|发自|运抵|已到|寄自)[\s【\[（(]*$", before)):
            return match[0]
    return ""


def _scan(event):
    # A copied destination in the location field is not evidence of arrival.
    text = str(event.get("text") or "")[:280]
    location = str(event.get("location") or "")[:180]
    current = city(_ONWARD.split(text, 1)[0])
    if not current and not _ONWARD.search(location) and not re.search("预计|预估|即将", text):
        parts = _ONWARD.split(text, 1)
        target = city(parts[1].strip(), True) if len(parts) > 1 else ""
        fallback = city(location, True)
        if len(parts) == 1 or (target and target != fallback):
            current = fallback
    when = _parse_event_time(str(event.get("time") or "")[:48])
    return current, when


def city_route(row):
    """Merge observed cities with structured stops. Never export the scan text."""
    scans = []
    for name in (row.get("route_cities") or [])[:64]:
        if place := city(name, True):
            if not scans or scans[-1] != place:
                scans.append(place)

    events = [_scan(event) for event in (row.get("timeline") or [])[:100] if isinstance(event, dict)]
    latest = _scan({"text": row.get("latest_event"), "location": row.get("latest_location"),
                    "time": row.get("latest_time")})
    # Retain the provider's newest-first order if dates are incomplete.
    if events and all(t for _, t in events):
        events.sort(key=lambda event: event[1], reverse=True)
    include_latest = not events or not events[0][1] or (latest[1] and latest[1] >= events[0][1])
    if include_latest:
        events.insert(0, latest)
    points = []
    dated = set()
    for place, when in reversed(events):
        if place and (not points or points[-1] != place):
            points.append(place)
        if place and when:
            dated.add(len(points) - 1)
    if not scans or not points:
        return (scans or points)[-64:]

    origin = city(row.get("origin_city"), True)
    if len(scans) > 1 and scans[0] != scans[-1] and (
        origin == scans[-1] or (not origin and points[0] == scans[-1] and points[-1] == scans[0])
    ):
        scans.reverse()
    # Only insert intermediate cities between matching stops, preserving order.
    path = []
    cursor = -1
    for place in scans:
        index = next((i for i in range(cursor + 1, len(points)) if points[i] == place), None)
        if index is not None:
            if cursor >= 0 or points[0] == origin or len(scans) == 1:
                path.extend(p for p in points[cursor+1:index] if p not in scans)
            cursor = index
        path.append(place)
    # A disconnected old timeline must not move a structured pin backwards.
    anchored = cursor >= 0 and points[cursor] == scans[-1]
    fresh = include_latest and latest[1] and latest[0] == points[-1]
    if (anchored or fresh) and points[-1] not in scans and len(points) - 1 in dated:
        start = cursor + 1 if anchored else len(points) - 1
        for i in range(start, len(points)):
            if i in dated and path[-1] != points[i]:
                path.append(points[i])
    return path[-64:]


def bridge_zip():
    source = Path(__file__).parent / 'bridge'
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for p in sorted(source.rglob('*')):
            if p.is_file() and p.suffix in {'.py', '.json', '.md', '.js', '.yaml'} and not p.is_symlink():
                archive.write(p, p.relative_to(source))
        prefix = 'custom_components/guotrace_bridge/frontend/'
        assets = source.parent / 'static'
        brand = 'custom_components/guotrace_bridge/brand/'
        archive.write(source / brand / 'icon.png', brand + 'icon.png')
        archive.write(assets / 'guotrace-logo.png', brand + 'icon@2x.png')
        for name in ('guotrace-atlas.json','atlas-license.txt','guotrace-map.js','style.css'):
            data = (assets / name).read_bytes()
            if name == 'style.css':
                data = data[data.index(b'/* GuoTrace v'):]
            elif name.endswith('.js'):
                data = data.replace(b'"/guotrace/guotrace-atlas',b'"/guotrace_bridge/guotrace-atlas')
            archive.writestr(prefix + name, data)
        archive.write(source.parent / 'LICENSE', 'LICENSE')
    return out.getvalue()


class _Grant:
    filename: str

    def __init__(self, path):
        self.path = path / self.filename
        self.state = json.loads(self.path.read_text('utf-8')) if self.path.exists() else {}

    def _save(self, config):
        config['instance'] = self.state.get('instance') or secrets.token_hex(16)
        replace(self.path, json.dumps(config).encode())
        self.state = config

    def valid(self, header):
        if not header.startswith('Bearer ') or not self.state.get('digest'):
            return False
        return hmac.compare_digest(self.state['digest'],hashlib.sha256(header[7:].encode()).hexdigest())


def _waybill(row):
    number = (row.get('tracking_number') or '').strip().upper()
    return number if re.fullmatch(r'[A-Z0-9_-]{1,128}', number) else None


def _rank(row):
    return (row['sort_time'], row.get('canonical_status') in CLOSED, bool(row.get('pickup_code')))


class PickupFeed(_Grant):
    """One independent read-only shortcut token. Never grant HA or management access."""
    filename = 'pickup-feed.json'

    def info(self):
        expires = self.state.get('expires', 0)
        return {'active':bool(self.state.get('digest')) and (not expires or expires > time.time()),
                'created':self.state.get('created', 0), 'expires':expires}

    def issue(self, days):
        if type(days) is not int or not 0 <= days <= 365:
            raise ValueError('Invalid pickup duration')
        now = int(time.time())
        key = 'gtp.' + secrets.token_urlsafe(32)
        self._save({'digest':hashlib.sha256(key.encode()).hexdigest(), 'created':now,
                    'expires':now + days * 86400 if days else 0})
        return {**self.info(), 'key':key}

    def revoke(self):
        self._save({})
        return self.info()

    def valid(self, header):
        return self.info()['active'] and super().valid(header)

    def snapshot(self, accounts):
        now = time.time()
        merged = {}
        for account in accounts.values():
            if not account.get('enabled') or account.get('state') not in ('ok', 'partial'):
                continue
            hidden = set(account.get('hidden', ()))
            for row in display_rows(account, now):
                pid = row.get('parcel_id')
                if not pid or pid in hidden:
                    continue
                number = _waybill(row)
                identity = 'track:' + number if number else f"row:{account['id']}:{pid}"
                rank = _rank(row)
                if identity not in merged or rank > merged[identity][0]:
                    merged[identity] = rank, row
        items = []
        for identity, (_, row) in merged.items():
            if (row.get('canonical_status') != 'ready_for_pickup' or row.get('pickup_withheld')
                    or not row.get('pickup_code')):
                continue
            alias = hmac.new(self.state['digest'].encode(), identity.encode(), 'sha256').hexdigest()[:24]
            items.append({'id':alias, 'pickup_code':row['pickup_code']})
        return {'count':len(items), 'items':items}


class Bridge(_Grant):
    filename = 'bridge.json'

    @property
    def completed_days(self):
        days = self.state.get('completed_days')
        return days if type(days) is int and days in HISTORY_DAYS else 14

    @property
    def full_tracking(self):
        return self.state.get('details') is True and self.state.get('full_tracking') is True

    def info(self):
        return {'active':bool(self.state.get('digest')), 'details':bool(self.state.get('details')),
                'completed_days':self.completed_days, 'full_tracking':self.full_tracking,
                'created':self.state.get('created',0)}

    def issue(self, details, *, full_tracking=False, completed_days=14):
        if type(completed_days) is not int or completed_days not in HISTORY_DAYS:
            raise ValueError('Invalid HA history window')
        pin = certificate_pin(self.path.parent / 'local.crt')
        key = 'gt1.' + pin + '.' + secrets.token_urlsafe(32)
        self._save({'digest':hashlib.sha256(key.encode()).hexdigest(), 'created':int(time.time()),
                    'details':details is True, 'completed_days':completed_days,
                    'full_tracking':details is True and full_tracking is True})
        return {**self.info(), 'key':key}

    def revoke(self):
        self._save({})
        return self.info()

    def snapshot(self, accounts):
        details = self.state.get('details', False)
        def alias(value):
            # Same shipment across accounts gets one opaque ID for this access grant.
            return hmac.new(self.state['digest'].encode(), value.encode(), 'sha256').hexdigest()[:24]

        groups = []
        merged = {}
        now = time.time()
        days = self.completed_days
        cutoff = now - days * 86400
        for a in accounts.values():
            group = {k:a.get(k) for k in ('id', 'name', 'site', 'last', 'state', 'enabled')}
            items = group['items'] = []
            hidden = set(a.get('hidden', ()))
            for n, row in enumerate(display_rows(a, now)):
                if row.get('parcel_id') in hidden:
                    continue
                status = row.get('canonical_status')
                label = 'done' if status in CLOSED else status if status in ACTIVE else 'other'
                stamp = row['sort_time']
                expired = label == 'done' and (days == 0 or (days > 0 and stamp < cutoff))
                unique = _waybill(row)
                item = {'group':label}
                if details and not expired:
                    item.update({k:row.get(k,'') for k in FIELDS})
                    if self.full_tracking and unique:
                        item['tracking_number'] = row['tracking_number'].strip()
                    item['route_cities'] = city_route(row)
                    for key in ("origin_city", "destination_city"):
                        item[key] = city(row.get(key), True)
                    item['predicted_cities'] = [name for x in (row.get("predicted_cities") or [])[:64]
                                                if (name := city(x, True))]
                    image = urlsplit(row.get('image_url') or '')
                    if image.scheme == 'https' and not image.username and not image.query:
                        item['image_url'] = image._replace(fragment='').geturl()
                    item['account'] = a['name']
                    item['entry_id'] = a['id']
                    pid = row.get('parcel_id') or str(n)
                    item['watch_id'] = 'gt_' + alias("track:" + unique if unique else f"row:{a['id']}:{pid}")
                    item['followed'] = a.get('watch', {}).get(pid, a.get('follow_all', False)) is True
                    if row.get('latest_event'):
                        item['scan_ref'] = alias("scan:" + row['latest_event'])
                    if label == 'ready_for_pickup':
                        item.update({k:row.get(k,'') for k in ('pickup_station','pickup_code')})
                        if row.get('pickup_source') == 'manual':
                            item['pickup_source'] = 'manual'
                if not expired:
                    items.append(item)
                unique = unique or (a['id'], n)
                rank = _rank(row)
                previous = merged.get(unique)
                wins = not previous or rank > previous[0]
                if wins:
                    # A completed copy outside the window still supersedes older scans.
                    merged[unique] = (rank, None if expired else dict(item, entry_id=a['id']))
                if details and previous and previous[1] and not expired:
                    winner = merged[unique][1]
                    other = previous[1] if wins else item
                    winner['followed'] = winner['followed'] or other['followed']
                    # Fill display gaps only on the overview copy, using the scoped fields above.
                    if (winner['entry_id'] != other['entry_id'] and isinstance(unique, str)
                            and re.fullmatch(r'(?=.*[0-9])[A-Z0-9-]{8,48}', unique)):
                        if (not winner.get('title') or winner['title'] == '快递包裹') and other.get('title'):
                            winner['title'] = other['title']
                        if not winner.get('image_url') and other.get('image_url'):
                            winner['image_url'] = other['image_url']
            groups.append(group)
        return {'schema':1, 'instance':self.state['instance'], 'details':details, 'accounts':groups,
                'full_tracking':self.full_tracking, 'completed_days':days,
                'items':[v[1] for v in merged.values() if v[1] is not None]}
