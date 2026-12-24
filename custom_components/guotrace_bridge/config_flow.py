"""Create or reconnect a local, read-only bridge."""
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import DOMAIN, fetch


class GuoTraceFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        return await self._form("user", None, user_input)

    async def async_step_reauth(self, entry_data):
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None):
        return await self._form("reauth_confirm", self._get_reauth_entry(), user_input)

    async def async_step_reconfigure(self, user_input=None):
        return await self._form("reconfigure", self._get_reconfigure_entry(), user_input)

    async def _form(self, step, entry, user_input):
        errors = {}
        address = entry.data["url"] if entry else ""
        if user_input is not None:
            address = user_input["url"].strip().rstrip("/")
            data = {"url": address, "token": user_input["token"].strip()}
            try:
                snapshot = await fetch(self.hass, data)
            except ValueError:
                errors["url"] = "invalid_url"
            except ConfigEntryAuthFailed:
                errors["base"] = "invalid_auth"
            except UpdateFailed:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(snapshot["instance"])
                title = "裹迹 Docker · " + urlsplit(address).hostname
                if entry:
                    self._abort_if_unique_id_mismatch()
                    return self.async_update_reload_and_abort(entry, data=data, title=title)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=title, data=data)
        return self.async_show_form(step_id=step, errors=errors, data_schema=vol.Schema({
            vol.Required("url", default=address):str,
            vol.Required("token"):TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        }))
