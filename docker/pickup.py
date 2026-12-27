"""Account-local pickup codes. Keep user input separate from provider snapshots."""
import re
import time

from engine.models import _parse_event_time
from workspace import Notice

MANUAL_TTL = 7 * 86400
DETAIL_TTL = 24 * 3600
ELIGIBLE = {'in_transit', 'out_for_delivery', 'ready_for_pickup', 'unknown'}


def can_add(row):
    return (row.get('canonical_status') in ELIGIBLE and not row.get('pickup_code')
            and not row.get('pickup_withheld')
            and bool(re.fullmatch(r'[a-zA-Z0-9-]{6,48}', row.get('tracking_number') or '')))


def update_ticket(account, row, data):
    tickets = dict(account.get('local_tickets', {}))
    pid = row['parcel_id']
    if data.get('remove') is True:
        tickets.pop(pid, None)
    else:
        if pid in account.get('hidden', ()) or not can_add(row):
            raise Notice('包裹状态已变化或不支持补录，请刷新后查看。')
        code, station = data.get('code'), data.get('station', '')
        if (not isinstance(code, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9 -]{0,30}[a-zA-Z0-9]', code.strip())
                or code.strip().upper() == row['tracking_number'].upper()):
            raise Notice('请填写 2 至 32 位取件码，可用数字、字母、空格和短横线。')
        if not isinstance(station, str) or len(station) > 60 or not station.isprintable():
            raise Notice('请填写 60 字以内的驿站简称。')
        tickets[pid] = {'code':code.strip(), 'station':station.strip(), 'created':int(time.time())}
    return dict(account, local_tickets=tickets)


def current_ticket(account, row, now):
    ticket = account.get('local_tickets', {}).get(row.get('parcel_id'))
    if ticket and 0 <= now - ticket['created'] < MANUAL_TTL and can_add(row):
        return ticket
    return None


def reconcile(account, previous, rotation, partial):
    """Drop superseded codes. Only bridge skipped details for the same recent scan."""
    now = int(time.time())
    tickets = {k:v for k,v in account.get('local_tickets', {}).items()
               if now - v['created'] < MANUAL_TTL} if partial else {}
    for row in account['rows']:
        pid = row['parcel_id']
        old = previous.get(pid, {})
        if ticket := current_ticket(account, row, now):
            tickets[pid] = ticket
        else:
            tickets.pop(pid, None)
        if (not rotation or row.get('canonical_status') != 'ready_for_pickup'
                or row.get('pickup_withheld') or not row.get('tracking_number')):
            continue
        if row['tracking_number'].upper() in rotation.checked:
            if row.get('pickup_code'):
                row['code_checked_at'] = now
            continue
        checked = old.get('code_checked_at', 0)
        if (not row.get('pickup_code') and old.get('pickup_code') and row.get('latest_time')
                and 0 <= now - checked < DETAIL_TTL
                and all(row.get(k) == old.get(k) for k in
                        ('tracking_number', 'canonical_status', 'latest_time', 'latest_event', 'pickup_station'))):
            row.update(pickup_code=old['pickup_code'], code_checked_at=checked)
    account['local_tickets'] = tickets


def display_rows(account, now=None):
    """Use the same effective state for the web UI and the read-only HA export."""
    now = time.time() if now is None else now
    for original in account.get('rows', ()):
        row = dict(original)
        row['can_add_ticket'] = can_add(row)
        # A station's signature can be older than the latest pickup scan.
        keys = ('signed_time', 'latest_time') if row.get('canonical_status') in (
            'delivered', 'picked_up', 'returned', 'cancelled') else ('latest_time', 'signed_time')
        when = next((dt for k in (*keys, 'order_time') if (dt := _parse_event_time(row.get(k)))), None)
        row['sort_time'] = when.timestamp() if when else 0
        if ticket := current_ticket(account, row, now):
            row.update(canonical_status='ready_for_pickup', pickup_code=ticket['code'],
                       pickup_station=ticket['station'] or row.get('pickup_station', ''),
                       pickup_source='manual', manual_station=ticket['station'],
                       manual_until=ticket['created']+MANUAL_TTL,
                       sort_time=max(ticket['created'], row['sort_time']))
        yield row
