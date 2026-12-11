from inspect import signature

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_TCP_PORT, CONF_TRANSPORT, DEFAULT_TCP_PORT, DOMAIN, PLATFORMS, TRANSPORT_TCP

# Older Home Assistant releases obtain the entry from the setup context.
COORDINATOR_SUPPORTS_CONFIG_ENTRY = "config_entry" in signature(DataUpdateCoordinator).parameters


def connection_options(entry: ConfigEntry) -> tuple[str, int]:
    transport = entry.options.get(CONF_TRANSPORT, entry.data.get(CONF_TRANSPORT, TRANSPORT_TCP))
    port = entry.options.get(CONF_TCP_PORT, entry.data.get(CONF_TCP_PORT, DEFAULT_TCP_PORT))
    return transport, port


def clock_issue_id(entry: ConfigEntry) -> str:
    return f"clock_offset_{entry.entry_id}"


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, clock_issue_id(entry))


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
