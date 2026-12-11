"""Temperature settings for the Novelan LADV9."""

import asyncio
import logging
from datetime import timedelta

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from . import COORDINATOR_SUPPORTS_CONFIG_ENTRY, connection_options
from .const import CONF_IP_ADDRESS, DOMAIN, TRANSPORT_TCP
from .tcp import TCP_ERRORS, fetch_parameters, set_parameter

_LOGGER = logging.getLogger(__name__)
_TEMPERATURE_STEP = 0.5

# Keep the controller's units, including Kelvin for temperature differences,
# so that Home Assistant's input steps match those offered by the controller.
TEMPERATURE_SETTINGS = {
    105: NumberEntityDescription(
        key="hot_water_target",
        translation_key="hot_water_target",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=30,
        native_max_value=65,
    ),
    1: NumberEntityDescription(
        key="heating_adjustment",
        translation_key="heating_adjustment",
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        native_min_value=-5,
        native_max_value=5,
    ),
    11: NumberEntityDescription(
        key="heating_curve_endpoint",
        translation_key="heating_curve_endpoint",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=20,
        native_max_value=70,
    ),
    12: NumberEntityDescription(
        key="heating_curve_base",
        translation_key="heating_curve_base",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        native_min_value=5,
        native_max_value=35,
    ),
    13: NumberEntityDescription(
        key="night_setback",
        translation_key="night_setback",
        entity_category=EntityCategory.CONFIG,
        native_unit_of_measurement=UnitOfTemperature.KELVIN,
        native_min_value=-15,
        native_max_value=10,
    ),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up temperature controls when the TCP transport is selected."""
    transport, port = connection_options(entry)
    if transport != TRANSPORT_TCP:
        return

    coordinator = TemperatureSettingsCoordinator(hass, entry, port)
    await coordinator.async_refresh()
    async_add_entities(
        NovelanTemperatureSetting(coordinator, parameter, description)
        for parameter, description in TEMPERATURE_SETTINGS.items()
    )


class TemperatureSettingsCoordinator(DataUpdateCoordinator[tuple[int, ...]]):
    """Share one parameter snapshot across all temperature controls."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, port: int) -> None:
        self.address = entry.data[CONF_IP_ADDRESS]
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


class NovelanTemperatureSetting(CoordinatorEntity[TemperatureSettingsCoordinator], NumberEntity):
    """An editable temperature setting on the heat pump device."""

    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_native_step = _TEMPERATURE_STEP

    def __init__(
        self,
        coordinator: TemperatureSettingsCoordinator,
        parameter: int,
        description: NumberEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._parameter = parameter
        address = coordinator.address
        ip_id = address.replace(".", "_")
        self._attr_unique_id = f"{DOMAIN}_{ip_id}_{description.key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, address)},
            "name": f"Novelan LADV9 ({address})",
            "manufacturer": "Novelan",
            "model": "LADV9",
        }

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> float | None:
        parameters = self.coordinator.data
        if parameters is not None and self._parameter < len(parameters):
            return parameters[self._parameter] / 10
        return None

    async def async_set_native_value(self, value: float) -> None:
        if not (
            self.native_min_value <= value <= self.native_max_value
            and (value / _TEMPERATURE_STEP).is_integer()
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="invalid_temperature",
                translation_placeholders={
                    "min": str(self.native_min_value),
                    "max": str(self.native_max_value),
                    "step": str(_TEMPERATURE_STEP),
                },
            )
        await self.coordinator.async_set_temperature(self._parameter, value)
