"""Advertise connector releases from the existing read-only Docker snapshot."""
import re

from homeassistant.components.update import UpdateEntity
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.loader import async_get_integration

from . import DOMAIN


def version(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", value):
        return value
    return None


def parts(value):
    return tuple(map(int, value.split(".")))


async def async_setup_entry(hass, entry, async_add_entities):
    installed = str((await async_get_integration(hass, DOMAIN)).version)
    async_add_entities([BridgeUpdate(entry, installed)])


class BridgeUpdate(CoordinatorEntity, UpdateEntity):
    """The bridge does not download or execute code from the connected server."""

    _attr_has_entity_name = True
    _attr_name = "连接器更新"
    _attr_title = "裹迹 Docker 连接器"

    def __init__(self, entry, installed):
        super().__init__(entry.runtime_data)
        self._attr_installed_version = version(installed)
        self._attr_unique_id = f"{entry.unique_id}_bridge_update"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{entry.unique_id}_all")},
            name="裹迹 Docker · 全部账号", manufacturer="GuoTrace", model="Docker Bridge",
            configuration_url=entry.data["url"].rstrip("/") + "/#bridge",
        )

    @property
    def versions(self):
        data = self.coordinator.data.get("versions")
        return data if isinstance(data, dict) else {}

    @property
    def _check_source(self):
        # These are the two frozen releases. A version alone cannot identify the host.
        return version(self.versions.get("current")) in ("0.3.3", "0.4.1")

    @property
    def release_url(self):
        document = "UPDATING.md" if self._check_source else "CHANGELOG.md"
        return f"https://github.com/bilezhou/guotrace-docker/blob/main/{document}"

    @property
    def latest_version(self):
        info = self.versions
        bundled = version(info.get("current"))
        if not bundled:
            return None
        # Retain a previously confirmed upgrade if the last GitHub request failed.
        remote = version(info.get("latest")) if info.get("checked") else None
        newest = max(bundled, remote or bundled, key=parts)
        if self.installed_version and parts(newest) > parts(self.installed_version):
            return newest
        if info.get("failed") or (not remote and info.get("auto")):
            return None
        return self.installed_version or newest

    @property
    def release_summary(self):
        info = self.versions
        bundled = version(info.get("current"))
        if not bundled:
            return "请先更新裹迹 Docker 服务，以便读取连接器版本。"
        if self._check_source:
            status = "上次检查失败。" if info.get("failed") else ""
            return (
                f"{status}服务版本 {bundled}。若用 HAOS，请核对应用仓库。"
                "换仓库前请备份并保留旧应用。仅更新连接器不会升级服务。"
            )
        if self.latest_version and parts(self.latest_version) > parts(bundled):
            return "请先更新 Docker 服务，再到全部账号设备的「访问」页面下载配套连接器。"
        if self.installed_version and parts(bundled) > parts(self.installed_version):
            return "在全部账号设备的「访问」页面下载连接器，备份并覆盖原目录后重启 HA。"
        if info.get("failed"):
            return "上次检查失败，请在 Docker 网页的「版本更新」中重试。"
        if not info.get("auto"):
            return "已比较本机版本。可在 Docker 网页的「版本更新」中开启每日检查。"
        return "版本信息来自裹迹 Docker 的更新检查。"

    @property
    def extra_state_attributes(self):
        info = self.versions
        return {
            "bundled_version": version(info.get("current")),
            "daily_check": info.get("auto") is True,
            "check_failed": info.get("failed") is True,
        }
