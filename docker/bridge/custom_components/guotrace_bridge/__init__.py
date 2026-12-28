"""Pull a single read-only snapshot for all GuoTrace Docker accounts."""
from datetime import timedelta
import logging
from pathlib import Path
import re
from urllib.parse import urlsplit

import aiohttp
from homeassistant.components import frontend
from homeassistant.components.panel_custom import async_register_panel
from homeassistant.helpers.start import async_at_started
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

DOMAIN = "guotrace_bridge"
LOG = logging.getLogger(__name__)


PANEL = "guotrace-docker"
PLATFORMS = ["sensor", "update"]


def install_blueprints(target):
    """Seed examples once. Never replace user edits or enable an automation."""
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    for src in (Path(__file__).parent / "blueprints").glob("*.yaml"):
        data = src.read_bytes()
        try:
            with (target / src.name).open("xb") as out:
                out.write(data)
        except FileExistsError:
            continue


async def add_panel(hass):
    panels = hass.data.get(frontend.DATA_PANELS, {})
    if not hass.data[DOMAIN]["entries"] or PANEL in panels:
        return
    # Keep the original 0.1 dashboard, including its URL and any local changes.
    existing = panels.get("guotrace-packages")
    if existing and existing.sidebar_title == "裹迹 Docker":
        return
    await async_register_panel(
        hass, frontend_url_path=PANEL, webcomponent_name="guotrace-docker-panel",
        sidebar_title="裹迹 Docker", sidebar_icon="mdi:map-marker-path",
        module_url="/guotrace_bridge/guotrace-card.js?v=0.4.12",
        embed_iframe=False,
    )
    hass.data[DOMAIN]["panel"] = hass.data[frontend.DATA_PANELS][PANEL]


async def async_setup(hass, config):
    from homeassistant.components.http import StaticPathConfig
    hass.data[DOMAIN] = {"entries": set()}
    await hass.http.async_register_static_paths([
        StaticPathConfig("/guotrace_bridge", str(Path(__file__).parent / "frontend"), False)
    ])
    frontend.add_extra_js_url(hass, "/guotrace_bridge/guotrace-card.js?v=0.4.12")
    try:
        await hass.async_add_executor_job(
            install_blueprints, hass.config.path("blueprints", "automation", DOMAIN)
        )
    except OSError:
        LOG.warning("Could not install the optional GuoTrace Docker blueprints")
    return True


def endpoint(address):
    address = address.strip().rstrip("/")
    parsed = urlsplit(address)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.path or parsed.query or parsed.fragment or parsed.port == 0
            or "\\" in address or any(c.isspace() for c in address)):
        raise ValueError("Invalid Docker address")
    return address + "/api/v1/parcels"


async def fetch(hass, config):
    url = endpoint(config["url"])
    token = config["token"]
    if not re.fullmatch(r"gt1\.[a-f0-9]{64}\.[a-zA-Z0-9_-]{43}", token):
        raise ConfigEntryAuthFailed("Invalid read-only token")
    pin = aiohttp.Fingerprint(bytes.fromhex(token.split(".")[1]))
    try:
        async with async_get_clientsession(hass).get(
            url, headers={"Authorization": "Bearer " + token},
            ssl=pin, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=12)
        ) as response:
            if response.status in (401, 403):
                raise ConfigEntryAuthFailed("Read-only token revoked or replaced")
            if response.status != 200:
                raise UpdateFailed("Unexpected Docker response")
            data = await response.json()
    except aiohttp.ServerFingerprintMismatch:
        raise ConfigEntryAuthFailed("Docker certificate has changed") from None
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
        raise UpdateFailed("GuoTrace Docker unavailable") from None
    if (not isinstance(data, dict) or data.get("schema") != 1 or not data.get("instance")
            or not isinstance(data.get("items"), list) or not isinstance(data.get("accounts"), list)):
        raise UpdateFailed("Unsupported response from GuoTrace Docker")
    return data


async def async_setup_entry(hass, entry):
    async def refresh():
        snapshot = await fetch(hass, entry.data)
        if snapshot["instance"] != entry.unique_id:
            raise ConfigEntryAuthFailed("Different GuoTrace Docker instance")
        return snapshot

    entry.runtime_data = coordinator = DataUpdateCoordinator(
        hass, LOG, name=DOMAIN, config_entry=entry, update_method=refresh,
        update_interval=timedelta(minutes=1), always_update=False,
    )
    await coordinator.async_config_entry_first_refresh()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entries = hass.data[DOMAIN]["entries"]
    entries.add(entry.entry_id)
    if len(entries) == 1:
        async_at_started(hass, add_panel)
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    data = hass.data[DOMAIN]
    data["entries"].discard(entry.entry_id)
    if not data["entries"]:
        panel = data.pop("panel", None)
        if panel and hass.data[frontend.DATA_PANELS].get(PANEL) is panel:
            frontend.async_remove_panel(hass, PANEL)
    return True
