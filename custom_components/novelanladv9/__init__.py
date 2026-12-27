from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.start import async_at_started

from .const import (
    CONF_IP_ADDRESS,
    CONF_PIN,
    CONF_TCP_PORT,
    CONF_TRANSPORT,
    DEFAULT_PIN,
    DEFAULT_TCP_PORT,
    DOMAIN,
    PLATFORMS,
    TRANSPORT_TCP,
)
from .parameters import NovelanConfigEntry, TemperatureSettingsCoordinator

CONFIG_SCHEMA = cv.empty_config_schema(DOMAIN)
_CARD_URL = f"/{DOMAIN}/heating-curve.js"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Make the dashboard card available in Home Assistant's card picker."""
    if "frontend" in hass.config.components:
        await _async_register_dashboard_card(hass)
    else:
        async_at_started(hass, _async_register_dashboard_card)
    return True


async def _async_register_dashboard_card(hass: HomeAssistant) -> None:
    if "frontend" not in hass.config.components:
        return

    card = Path(__file__).with_name("heating-curve.js")
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_CARD_URL, str(card), False)]
    )

    lovelace = hass.data.get("lovelace")
    # Home Assistant 2024.10 stores a dictionary rather than a LovelaceData object.
    resources = (
        lovelace.get("resources")
        if isinstance(lovelace, dict)
        else getattr(lovelace, "resources", None)
    )
    if not isinstance(resources, ResourceStorageCollection):
        return

    # Load saved items before checking for an existing manual or automatic entry.
    await resources.async_get_info()
    if not any(
        item["type"] == "module" and item["url"].partition("?")[0] == _CARD_URL
        for item in resources.async_items()
    ):
        await resources.async_create_item({"url": _CARD_URL, "res_type": "module"})


def connection_settings(entry: ConfigEntry) -> tuple[str, str]:
    """Use saved options in preference to the initial connection details."""
    config = {**entry.data, **entry.options}
    return config[CONF_IP_ADDRESS], config.get(CONF_PIN, DEFAULT_PIN)


def connection_options(entry: ConfigEntry) -> tuple[str, int]:
    transport = entry.options.get(
        CONF_TRANSPORT, entry.data.get(CONF_TRANSPORT, TRANSPORT_TCP)
    )
    port = entry.options.get(
        CONF_TCP_PORT, entry.data.get(CONF_TCP_PORT, DEFAULT_TCP_PORT)
    )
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
