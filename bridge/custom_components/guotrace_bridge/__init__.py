"""Pull a single read-only snapshot for all GuoTrace Docker accounts."""
from datetime import timedelta
import logging
from pathlib import Path
import re
from urllib.parse import urlsplit

import aiohttp
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

DOMAIN = "guotrace_bridge"
LOG = logging.getLogger(__name__)


async def async_setup(hass, config):
    from homeassistant.components import frontend
    from homeassistant.components.http import StaticPathConfig
    await hass.http.async_register_static_paths([
        StaticPathConfig("/guotrace_bridge", str(Path(__file__).parent / "frontend"), False)
    ])
    frontend.add_extra_js_url(hass, "/guotrace_bridge/guotrace-card.js?v=0.1.1")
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
    await hass.config_entries.async_forward_entry_setups(entry, ["sensor"])
    return True


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, ["sensor"])
