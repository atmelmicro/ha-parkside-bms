"""The Parkside X20V Smart BMS integration."""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant

from .const import (
    CONF_ADDRESS,
    CONF_DEVICE_ID,
    CONF_LOCAL_KEY,
    CONF_POLL_INTERVAL,
    CONF_UUID,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import ParksideBmsCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Parkside X20V Smart BMS from a config entry."""
    poll_interval = entry.options.get(
        CONF_POLL_INTERVAL,
        entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
    )

    coordinator = ParksideBmsCoordinator(
        hass=hass,
        entry=entry,
        name=entry.data[CONF_NAME],
        address=entry.data.get(CONF_ADDRESS, ""),
        device_id=entry.data[CONF_DEVICE_ID],
        uuid=entry.data[CONF_UUID],
        local_key=entry.data[CONF_LOCAL_KEY],
        poll_interval=poll_interval,
    )

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Attempt a non-blocking initial read when periodic polling is enabled OR
    # when the battery is currently awake and advertising (e.g. right after pairing).
    ble_device, _ = coordinator.resolve_ble_device()
    if poll_interval > 0 or ble_device is not None:
        hass.async_create_task(_async_initial_refresh(coordinator))

    return True


async def _async_initial_refresh(coordinator: ParksideBmsCoordinator) -> None:
    """Populate initial readings without blocking setup if battery goes to sleep."""
    try:
        await coordinator.async_refresh()
    except Exception as err:  # noqa: BLE001
        _LOGGER.debug(
            "Initial BLE read for %s skipped/failed (battery may be asleep): %s",
            coordinator.device_name,
            err,
        )


async def _async_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload entry when options or credentials change (skip auto-healed MAC updates)."""
    coordinator: ParksideBmsCoordinator | None = hass.data.get(DOMAIN, {}).get(
        entry.entry_id
    )
    if coordinator is not None:
        new_interval = entry.options.get(
            CONF_POLL_INTERVAL,
            entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
        )
        if (
            coordinator.address == entry.data.get(CONF_ADDRESS, "").strip().upper()
            and coordinator.device_name == entry.data.get(CONF_NAME)
            and coordinator.poll_interval == new_interval
            and coordinator.client.device_id == entry.data.get(CONF_DEVICE_ID)
            and coordinator.client.uuid == entry.data.get(CONF_UUID)
            and coordinator.client.local_key == entry.data.get(CONF_LOCAL_KEY)
        ):
            # Only CONF_ADDRESS was silently persisted by auto-matching; no reload needed.
            return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unload_ok
