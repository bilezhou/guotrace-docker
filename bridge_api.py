"""Read-only export for a separately installed Home Assistant client."""
import hashlib
import hmac
import io
import json
from pathlib import Path
import secrets
import ssl
import time
import zipfile
from urllib.parse import urlsplit

from engine.models import _parse_event_time
from vault import replace

ACTIVE = ('ready_for_pickup', 'in_transit', 'out_for_delivery', 'pending_shipment', 'exception')
CLOSED = ('delivered', 'picked_up', 'returned', 'cancelled')
FIELDS = ('parcel_id', 'title', 'carrier', 'masked_tracking_number', 'canonical_status',
          'latest_time', 'estimated_delivery', 'origin_city', 'destination_city',
          'route_cities', 'predicted_cities', 'next_station_eta')


def bridge_zip():
    source = Path(__file__).parent / 'bridge'
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        for p in sorted(source.rglob('*')):
            if p.is_file() and p.suffix in {'.py', '.json', '.md', '.js'} and not p.is_symlink():
                archive.write(p, p.relative_to(source))
        prefix = 'custom_components/guotrace_bridge/frontend/'
        assets = source.parent / 'static'
        for name in ('guotrace-atlas.json','atlas-license.txt','guotrace-map.js','style.css'):
            data = (assets / name).read_bytes()
            if name == 'style.css':
                data = data[data.index(b'/* GuoTrace v'):]
            elif name.endswith('.js'):
                data = data.replace(b'"/guotrace/guotrace-atlas',b'"/guotrace_bridge/guotrace-atlas')
            archive.writestr(prefix + name, data)
        archive.write(source.parent / 'LICENSE', 'LICENSE')
    return out.getvalue()


class Bridge:
    def __init__(self, path):
        self.path = path / 'bridge.json'
        self.state = json.loads(self.path.read_text('utf-8')) if self.path.exists() else {}

    def info(self):
        return {'active':bool(self.state.get('digest')), 'details':bool(self.state.get('details')),
                'created':self.state.get('created',0)}

    def issue(self, details):
        cert = (self.path.parent / 'local.crt').read_text('ascii')
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest()
        key = 'gt1.' + pin + '.' + secrets.token_urlsafe(32)
        self._save({'digest':hashlib.sha256(key.encode()).hexdigest(), 'created':int(time.time()),
                    'details':details is True})
        return {**self.info(), 'key':key}

    def revoke(self):
        self._save({})
        return self.info()

    def _save(self, config):
        config['instance'] = self.state.get('instance') or secrets.token_hex(16)
        replace(self.path, json.dumps(config).encode())
        self.state = config

    def valid(self, header):
        if not header.startswith('Bearer ') or not self.state.get('digest'):
            return False
        return hmac.compare_digest(self.state['digest'],hashlib.sha256(header[7:].encode()).hexdigest())

    def snapshot(self, accounts):
        details = self.state.get('details', False)
        groups = []
        merged = {}
        cutoff = time.time() - 14*86400
        for a in accounts.values():
            group = {k:a.get(k) for k in ('id', 'name', 'site', 'last', 'state', 'enabled')}
            items = group['items'] = []
            hidden = set(a.get('hidden', ()))
            for n, row in enumerate(a.get('rows', ())):
                if row.get('parcel_id') in hidden:
                    continue
                status = row.get('canonical_status')
                label = 'done' if status in CLOSED else status if status in ACTIVE else 'other'
                dt = _parse_event_time(str(row.get('signed_time') or row.get('latest_time') or row.get('order_time') or ''))
                stamp = dt.timestamp() if dt else 0
                if label == 'done' and stamp < cutoff:
                    continue
                item = {'group':label}
                if details:
                    item.update({k:row.get(k,'') for k in FIELDS})
                    image = urlsplit(row.get('image_url') or '')
                    if image.scheme == 'https' and not image.username and not image.query:
                        item['image_url'] = image._replace(fragment='').geturl()
                    item['account'] = a['name']
                    if label == 'ready_for_pickup':
                        item.update({k:row.get(k,'') for k in ('pickup_station','pickup_code')})
                items.append(item)
                number = (row.get('tracking_number') or '').strip().upper()
                unique = number if number and '*' not in number else (a['id'],n)
                rank = (stamp, bool(row.get('pickup_code')))
                if unique not in merged or rank > merged[unique][0]:
                    merged[unique] = (rank, dict(item, entry_id=a['id']))
            groups.append(group)
        return {'schema':1, 'instance':self.state['instance'], 'details':details, 'accounts':groups,
                'items':[v[1] for v in merged.values()]}
