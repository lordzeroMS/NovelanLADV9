"""Shared controller parameters for TCP temperature settings."""

import asyncio
import logging
from datetime import timedelta
from inspect import signature

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_IP_ADDRESS, DOMAIN
from .tcp import TCP_ERRORS, fetch_parameters, set_parameter

_LOGGER = logging.getLogger(__name__)
# Older Home Assistant releases obtain the entry from the setup context.
COORDINATOR_SUPPORTS_CONFIG_ENTRY = "config_entry" in signature(DataUpdateCoordinator).parameters


class TemperatureSettingsCoordinator(DataUpdateCoordinator[tuple[int, ...]]):
    """Share one parameter snapshot across all temperature controls."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, port: int) -> None:
        self.address = entry.options.get(CONF_IP_ADDRESS, entry.data[CONF_IP_ADDRESS])
        self.port = port
        self._lock = asyncio.Lock()
        coordinator_options = (
            {"config_entry": entry} if COORDINATOR_SUPPORTS_CONFIG_ENTRY else {}
        )
        super().__init__(
            hass,
            _LOGGER,
            name="Novelan temperature settings",
            update_interval=timedelta(minutes=1),
            **coordinator_options,
        )

    async def _async_update_data(self) -> tuple[int, ...]:
        async with self._lock:
            try:
                return await fetch_parameters(self.address, self.port)
            except TCP_ERRORS as error:
                raise UpdateFailed(
                    f"Could not read the heat pump settings: {error}"
                ) from error

    async def async_set_temperature(self, parameter: int, value: float) -> None:
        """Publish the confirmed controller settings after a write."""
        async with self._lock:
            if (
                not self.last_update_success
                or self.data is None
                or parameter >= len(self.data)
            ):
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="temperature_unavailable"
                )
            try:
                parameters = await set_parameter(
                    self.address, self.port, parameter, round(value * 10)
                )
            except TCP_ERRORS as error:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="temperature_write_failed"
                ) from error
            self.async_set_updated_data(parameters)

    def temperature(self, index: int) -> float | None:
        """Read a temperature or offset from the latest parameter block."""
        if self.data is not None and index < len(self.data):
            return self.data[index] / 10
        return None


NovelanConfigEntry = ConfigEntry[TemperatureSettingsCoordinator | None]
