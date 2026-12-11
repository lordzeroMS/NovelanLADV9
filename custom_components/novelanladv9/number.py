"""Temperature settings for the Novelan LADV9."""

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .parameters import NovelanConfigEntry, TemperatureSettingsCoordinator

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
    hass: HomeAssistant, entry: NovelanConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up temperature controls when the TCP transport is selected."""
    coordinator = entry.runtime_data
    if coordinator is None:
        return

    async_add_entities(
        NovelanTemperatureSetting(coordinator, parameter, description)
        for parameter, description in TEMPERATURE_SETTINGS.items()
    )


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
        return self.coordinator.temperature(self._parameter)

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
