"""Config flow for Parkside X20V Smart BMS."""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

from .const import (
    CONF_ADDRESS,
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_POLL_INTERVAL,
    CONF_UUID,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
)


class ParksideBmsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Parkside X20V Smart BMS."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle manual credential entry."""
        errors: dict[str, str] = {}

        if user_input is not None:
            address = user_input[CONF_ADDRESS].strip().upper()
            user_input[CONF_ADDRESS] = address
            user_input[CONF_DEVICE_ID] = user_input[CONF_DEVICE_ID].strip()
            user_input[CONF_UUID] = user_input[CONF_UUID].strip()
            user_input[CONF_LOCAL_KEY] = user_input[CONF_LOCAL_KEY].strip()

            await self.async_set_unique_id(user_input[CONF_DEVICE_ID])
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title=user_input[CONF_NAME],
                data=user_input,
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default="Parkside 4Ah Battery"): str,
                vol.Required(CONF_ADDRESS): str,
                vol.Required(CONF_DEVICE_ID): str,
                vol.Required(CONF_UUID): str,
                vol.Required(CONF_LOCAL_KEY): str,
                vol.Optional(CONF_POLL_INTERVAL, default=DEFAULT_POLL_INTERVAL): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=86400)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> ParksideBmsOptionsFlow:
        """Return the options flow handler."""
        return ParksideBmsOptionsFlow(config_entry)


class ParksideBmsOptionsFlow(config_entries.OptionsFlow):
    """Handle options for Parkside X20V Smart BMS."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage integration options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        current_interval = self._config_entry.options.get(
            CONF_POLL_INTERVAL,
            self._config_entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_POLL_INTERVAL, default=current_interval): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=86400)
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
