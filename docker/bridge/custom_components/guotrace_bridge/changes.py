"""Compare non-sensitive parcel milestones inside one sensor scope."""
from collections import OrderedDict

EVENT = "guotrace_bridge_parcels_changed"
STATUSES = {"ready_for_pickup", "pending_shipment", "in_transit", "out_for_delivery",
            "exception", "returned", "cancelled", "delivered", "picked_up"}


def record(row):
    """Only opaque IDs, time, status and flags. No raw track text or pickup codes."""
    status = row.get("canonical_status")
    return (
        status if status in STATUSES else "other",
        row.get("entry_id"), row.get("latest_time"), row.get("scan_ref"),
        bool(row.get("pickup_code")),
    )


class Tracker:
    def __init__(self):
        self.reset()

    def reset(self):
        self.seen = OrderedDict()
        self.by_source = OrderedDict()
        self.active = set()
        self.healthy = set()
        self.scopes = set()

    def update(self, target, accounts):
        current = {a["id"] for a in accounts if a["state"] == "ok"}
        ids = {a["id"] for a in accounts}
        emit = current & self.healthy
        # New or removed sources can change which duplicate represents a shipment.
        if ids != self.scopes:
            emit = set()
        self.healthy, self.scopes = current, ids
        changes, active = [], set()
        for row in target["items"]:
            key = row.get("watch_id")
            if not key or key in active:
                continue
            active.add(key)
            status, source, time, scan, code = fresh = record(row)
            old = self.seen.pop(key, None)
            self.seen[key] = fresh
            if source not in emit:
                continue
            if old is None:
                if row["group"] == "done":
                    continue
                change = "new"
            elif key not in self.active:
                # Restoring a hidden parcel is not a new scan.
                continue
            elif source != old[1] and self.by_source.get((source, key)) == fresh:
                # Hiding/restoring a duplicate can promote an unchanged copy.
                continue
            elif status != old[0]:
                change = "status"
            elif status == "ready_for_pickup" and code and not old[4]:
                change = "code"
            elif source == old[1] and ((time and time != old[2]) or (scan and scan != old[3])):
                change = "progress"
            else:
                continue
            milestone = status
            if status == "ready_for_pickup" and row.get("pickup_station"):
                milestone = "locker" if "柜" in row["pickup_station"] else "station"
            changes.append({"id": key, "change": change, "status": status,
                            "milestone": milestone, "followed": bool(row.get("followed"))})
        if len(accounts) > 1:
            size = 0
            for account in accounts:
                for item in account.get("items", ()):
                    if key := item.get("watch_id"):
                        ref = (account["id"], key)
                        self.by_source[ref] = record(item)
                        self.by_source.move_to_end(ref)
                        size += 1
            while len(self.by_source) > size + 2048:
                self.by_source.popitem(last=False)
        else:
            self.by_source.clear()
        self.active = active
        while len(self.seen) > len(active) + 2048:
            self.seen.popitem(last=False)
        return changes
