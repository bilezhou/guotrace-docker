"""One summary device plus a separate device for each NAS account."""
from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN
from .changes import EVENT, Tracker

GROUPS = {
    "all": ("全部包裹", "mdi:package-variant-closed"),
    "ready_for_pickup": ("待取件", "mdi:package-variant"),
    "in_transit": ("运输中", "mdi:truck-outline"),
    "out_for_delivery": ("派送中", "mdi:truck-delivery-outline"),
    "pending_shipment": ("待发货", "mdi:clock-outline"),
    "exception": ("异常", "mdi:alert-circle-outline"),
    "done": ("已完成", "mdi:check-circle-outline"),
    "other": ("其他", "mdi:dots-horizontal"),
}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    known = set()

    @callback
    def add_accounts():
        for aid in ["all", *(a["id"] for a in coordinator.data["accounts"])]:
            if aid not in known:
                known.add(aid)
                async_add_entities([ParcelCount(coordinator, entry, aid, group) for group in GROUPS])

    add_accounts()
    entry.async_on_unload(coordinator.async_add_listener(add_accounts))


class ParcelCount(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "件"
    _unrecorded_attributes = frozenset({"parcels"})

    def __init__(self, coordinator, entry, aid, group):
        super().__init__(coordinator)
        self.aid, self.group = aid, group
        self._attr_name, self._attr_icon = GROUPS[group]
        device = f"{entry.unique_id}_{aid}"
        self._attr_unique_id = f"{device}_{group}"
        self.server = entry.data["url"]
        self.tracker = Tracker() if group == "all" else None
        label = "全部账号" if aid == "all" else self.target["name"]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device)}, name="裹迹 Docker · " + label,
            manufacturer="GuoTrace", model="Docker Bridge",
        )

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self._track()

    @callback
    def _handle_coordinator_update(self):
        super()._handle_coordinator_update()
        changes = self._track()
        if changes:
            self.hass.bus.async_fire(EVENT, {"scope_sensor": self.entity_id, "changes": changes})

    def _track(self):
        if not self.tracker:
            return None
        if not self.available or not self.coordinator.data["details"]:
            self.tracker.reset()
            return None
        target = self.target
        return self.tracker.update(target, target["accounts"] if self.aid == "all" else [target])

    @property
    def target(self):
        data = self.coordinator.data
        if self.aid == "all":
            return data
        return next((a for a in data["accounts"] if a["id"] == self.aid), None)

    @property
    def available(self):
        return super().available and self.target is not None

    def rows(self):
        items = (self.target or {}).get("items", [])
        if self.group == "all":
            return items
        return [r for r in items if r["group"] == self.group]

    @property
    def native_value(self):
        return len(self.rows())

    @property
    def extra_state_attributes(self):
        target = self.target
        if not self.available:
            return {}
        if self.aid == "all":
            attrs = {"account_count":len(target["accounts"]),
                     "attention_count":sum(a["state"] != "ok" for a in target["accounts"])}
        else:
            attrs = {"account":target["name"], "platform":target["site"], "sync_state":target["state"],
                     "last_sync":target["last"], "sync_enabled":target["enabled"]}
        attrs.update(guotrace_docker=self.server, account_ref=self.aid, group=self.group,
                     has_details=self.coordinator.data["details"],
                     has_full_tracking=self.coordinator.data.get("full_tracking") is True,
                     completed_days=self.coordinator.data.get("completed_days", 14))
        if self.coordinator.data["details"] and self.group != "all":
            attrs["parcels"] = self.rows()
        return attrs
