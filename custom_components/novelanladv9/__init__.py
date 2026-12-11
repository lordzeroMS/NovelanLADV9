from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import (
    CONF_TCP_PORT,
    CONF_TRANSPORT,
    DEFAULT_TCP_PORT,
    DOMAIN,
    PLATFORMS,
    TRANSPORT_TCP,
)
from .parameters import NovelanConfigEntry, TemperatureSettingsCoordinator

_CARD_URL = f"/{DOMAIN}/heating-curve.js"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Make the dashboard card available in Home Assistant's card picker."""
    if "frontend" in hass.config.components:
        card = Path(__file__).with_name("heating-curve.js")
        await hass.http.async_register_static_paths(
            [StaticPathConfig(_CARD_URL, str(card), False)]
        )
        add_extra_js_url(hass, _CARD_URL)
    return True


def connection_options(entry: ConfigEntry) -> tuple[str, int]:
    transport = entry.options.get(CONF_TRANSPORT, entry.data.get(CONF_TRANSPORT, TRANSPORT_TCP))
    port = entry.options.get(CONF_TCP_PORT, entry.data.get(CONF_TCP_PORT, DEFAULT_TCP_PORT))
    return transport, port


def clock_issue_id(entry: ConfigEntry) -> str:
    return f"clock_offset_{entry.entry_id}"


async def async_setup_entry(hass: HomeAssistant, entry: NovelanConfigEntry) -> bool:
    transport, port = connection_options(entry)
    settings = None
    if transport == TRANSPORT_TCP:
        settings = TemperatureSettingsCoordinator(hass, entry, port)
        await settings.async_refresh()
    entry.runtime_data = settings
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    ir.async_delete_issue(hass, DOMAIN, clock_issue_id(entry))


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
