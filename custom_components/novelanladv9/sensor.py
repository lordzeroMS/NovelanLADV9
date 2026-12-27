import asyncio
import logging
import math
import re
import time
from datetime import timedelta

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from . import clock_issue_id, connection_options, connection_settings
from .const import DOMAIN, TRANSPORT_TCP
from .parameters import (
    COORDINATOR_SUPPORTS_CONFIG_ENTRY,
    NovelanConfigEntry,
    TemperatureSettingsCoordinator,
)
from .reading_data import determine_sensor_type, fetch_data
from .tcp import fetch_calculations

_LOGGER = logging.getLogger(__name__)


_SLUG_RE = re.compile(r"[^a-z0-9_]+")
_DURATION = re.compile(r"(\d+):([0-5]\d)(?::([0-5]\d))?")
_NUMERIC_TYPES = {
    "temperature": (UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE),
    "temperature.kelvin": (UnitOfTemperature.KELVIN, SensorDeviceClass.TEMPERATURE),
    "pressure": (UnitOfPressure.BAR, SensorDeviceClass.PRESSURE),
    "flow_rate": ("L/h", None),
    "energy": (UnitOfEnergy.KILO_WATT_HOUR, SensorDeviceClass.ENERGY),
    "percentage": (PERCENTAGE, None),
    "voltage": (UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE),
    "speed": ("RPM", None),
    "duration": (UnitOfTime.HOURS, SensorDeviceClass.DURATION),
    "operating_hours": (UnitOfTime.HOURS, SensorDeviceClass.DURATION),
    "power": (UnitOfPower.KILO_WATT, SensorDeviceClass.POWER),
}


def _slugify(value: str) -> str:
    normalized = (value or "").lower()
    for source, target in {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}.items():
        normalized = normalized.replace(source, target)
    normalized = _SLUG_RE.sub("_", normalized)
    return re.sub(r"_+", "_", normalized).strip("_") or "sensor"


def _format_display_name(raw: str) -> str:
    group, _, item = raw.partition("_")
    group = group.strip()
    item = item.replace("_", " ").strip()
    return f"{group} – {item}" if item else group


SCAN_INTERVAL = timedelta(minutes=1)
CLOCK_TOLERANCE_SECONDS = 300
CONTROLLER_TIMESTAMP_INDEX = 134  # Calculations (3004), not parameters (3003)
WEBSOCKET_TIMEOUT = 10

# Keep the WebSocket keys and units, since the keys form part of the unique IDs.
TCP_READINGS = {
    10: (
        ("Temperaturen_Vorlauf", "Temperatures_Flow", "Temperatures_Flow temperature"),
        "temperature",
    ),
    11: (
        (
            "Temperaturen_Rücklauf",
            "Temperatures_Return",
            "Temperatures_Return temperature",
        ),
        "temperature",
    ),
    12: (("Temperaturen_Rückl.-Soll", "Temperatures_Return target"), "temperature"),
    14: (
        ("Temperaturen_Heissgas", "Temperaturen_Heißgas", "Temperatures_Hot gas"),
        "temperature",
    ),
    15: (
        (
            "Temperaturen_Aussentemperatur",
            "Temperaturen_Außentemperatur",
            "Temperatures_Outside temperature",
        ),
        "temperature",
    ),
    16: (
        ("Temperaturen_Mitteltemperatur", "Temperatures_Average temperature"),
        "temperature",
    ),
    17: (
        ("Temperaturen_Warmwasser-Ist", "Temperatures_Hot water actual"),
        "temperature",
    ),
    18: (
        ("Temperaturen_Warmwasser-Soll", "Temperatures_Hot water target"),
        "temperature",
    ),
    56: (("Betriebsstunden_Betriebstund. VD1",), "hours"),
    63: (("Betriebsstunden_Betriebstunden WP",), "hours"),
    64: (("Betriebsstunden_Betriebstunden Heiz.",), "hours"),
    65: (("Betriebsstunden_Betriebstunden WW",), "hours"),
}


def _merge_readings(
    websocket_data: dict, tcp_values: tuple[int, ...], known_names: set[str]
) -> dict:
    readings = dict(websocket_data)
    for index, (aliases, value_type) in TCP_READINGS.items():
        if index >= len(tcp_values):
            continue
        raw = tcp_values[index]
        if value_type == "temperature":
            value = f"{raw / 10:.1f}°C"
        else:
            value = f"{round(raw / 3600)}h"
        keys = (
            aliases[:1]
            if not known_names
            else (name for name in aliases if name in known_names)
        )
        for key in keys:
            if key not in websocket_data or websocket_data[key] not in (
                None,
                "",
                "---",
                "--- ",
            ):
                readings[key] = value
    return readings


def _registry_names(hass: HomeAssistant, entry: ConfigEntry, address: str) -> set[str]:
    existing_ids = {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(
            er.async_get(hass), entry.entry_id
        )
        if entity.domain == "sensor" and entity.platform == DOMAIN
    }
    prefix = f"{DOMAIN}_{address.replace('.', '_')}_"
    return {
        key
        for aliases, _ in TCP_READINGS.values()
        for key in aliases
        if f"{prefix}{_slugify(key)}" in existing_ids
    }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NovelanConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Novelan LADV9 Heat Pump sensors from config entry."""
    coordinator = NovelAnLADV9Coordinator(hass, entry)
    ip_address = coordinator.ip_address
    # Forwarded platforms must raise PlatformNotReady for HA to retry them.
    await coordinator.async_refresh()
    if not coordinator.last_update_success:
        raise PlatformNotReady(
            "Could not read the heat pump sensors"
        ) from coordinator.last_exception

    # Create device info for this specific heat pump
    device_info = {
        "identifiers": {(DOMAIN, ip_address)},
        "name": f"Novelan LADV9 ({ip_address})",
        "manufacturer": "Novelan",
        "model": "LADV9",
    }

    added: set[str] = set()

    @callback
    def add_new_sensors() -> None:
        entities = []
        for name, value in coordinator.data.items():
            slug = _slugify(name)
            if (
                slug in added
                or name.lower() == "time"
                or name.startswith(("Fehlerspeicher", "Abschaltungen"))
            ):
                continue
            added.add(slug)
            entities.append(
                NovelAnLADV9Sensor(
                    coordinator, name, determine_sensor_type(name, value), device_info
                )
            )
        if entities:
            async_add_entities(entities)

    add_new_sensors()
    if entry.runtime_data is not None:
        async_add_entities(
            [HeatingCurveSensor(entry.runtime_data, coordinator, device_info)]
        )
    entry.async_on_unload(coordinator.async_add_listener(add_new_sensors))


class NovelAnLADV9Coordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the Novelan LADV9 Heat Pump."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        """Initialize."""
        self.ip_address, self.pin = connection_settings(entry)
        self.transport, self.tcp_port = connection_options(entry)
        self.heating_operating_point: tuple[float, float] | None = None
        self._legacy_names = _registry_names(hass, entry, self.ip_address)
        self._clock_issue_id = clock_issue_id(entry)
        coordinator_options = (
            {"config_entry": entry} if COORDINATOR_SUPPORTS_CONFIG_ENTRY else {}
        )
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
            **coordinator_options,
        )

    async def _async_update_data(self) -> dict:
        """Collect TCP data and keep WebSocket data for legacy sensors."""
        tcp_result, ws_result = await asyncio.gather(
            fetch_calculations(self.ip_address, self.tcp_port),
            asyncio.wait_for(fetch_data(self.ip_address, self.pin), WEBSOCKET_TIMEOUT),
            return_exceptions=True,
        )
        tcp_values = tcp_result if isinstance(tcp_result, tuple) else ()
        ws_data = ws_result if isinstance(ws_result, dict) else {}
        if ws_data:
            self._legacy_names.update(ws_data)
        if len(tcp_values) > CONTROLLER_TIMESTAMP_INDEX:
            self._update_clock_issue(tcp_values[CONTROLLER_TIMESTAMP_INDEX])
        measurements = ws_data
        if self.transport == TRANSPORT_TCP:
            measurements = _merge_readings(ws_data, tcp_values, self._legacy_names)
            self.heating_operating_point = (
                (tcp_values[15] / 10, tcp_values[12] / 10)
                if len(tcp_values) > 15
                else None
            )
        if not measurements.keys() - {"Time"}:
            problem = ws_result
            if self.transport == TRANSPORT_TCP and isinstance(tcp_result, Exception):
                problem = tcp_result
            if isinstance(problem, Exception):
                raise UpdateFailed(
                    f"Could not read the heat pump: {problem}"
                ) from problem
            raise UpdateFailed("The heat pump returned no sensor readings")
        return measurements

    def _update_clock_issue(self, controller_timestamp: int) -> None:
        if controller_timestamp <= 0:
            return
        offset = controller_timestamp - time.time()
        if abs(offset) >= CLOCK_TOLERANCE_SECONDS:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._clock_issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="clock_offset",
                translation_placeholders={
                    "host": self.ip_address,
                    "offset": f"{round(offset / 60):+d}",
                },
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, self._clock_issue_id)


class HeatingCurveSensor(
    CoordinatorEntity[TemperatureSettingsCoordinator], SensorEntity
):
    """Provide heating-curve settings and the controller's current operating point."""

    _attr_has_entity_name = True
    _attr_translation_key = "heating_hysteresis"
    _attr_native_unit_of_measurement = UnitOfTemperature.KELVIN
    _unrecorded_attributes = frozenset({"outdoor_temperature", "return_target"})

    def __init__(
        self,
        settings: TemperatureSettingsCoordinator,
        measurements: NovelAnLADV9Coordinator,
        device_info: dict,
    ) -> None:
        super().__init__(settings)
        self._measurements = measurements
        self._attr_device_info = device_info
        ip_id = settings.address.replace(".", "_")
        self._attr_unique_id = f"{DOMAIN}_{ip_id}_heating_hysteresis"

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._measurements.async_add_listener(self.async_write_ha_state)
        )

    @property
    def native_value(self) -> float | None:
        value = self.coordinator.temperature(88)
        return value if value is not None and value > 0 else None

    @property
    def extra_state_attributes(self) -> dict:
        point = self._measurements.heating_operating_point
        return {
            "novelan_heating_curve": True,
            "endpoint": self.coordinator.temperature(11),
            "base": self.coordinator.temperature(12),
            "correction": self.coordinator.temperature(1),
            "night_setback": self.coordinator.temperature(13),
            "outdoor_temperature": point[0] if point is not None else None,
            "return_target": point[1] if point is not None else None,
        }


class NovelAnLADV9Sensor(CoordinatorEntity, SensorEntity):
    """One reading from the shared heat pump snapshot."""

    def __init__(self, coordinator, name, sensor_type, device_info):
        super().__init__(coordinator)
        self._name = name
        ip_id = coordinator.ip_address.replace(".", "_")
        self._attr_unique_id = f"{DOMAIN}_{ip_id}_{_slugify(name)}"
        self._attr_name = _format_display_name(name)
        self._attr_device_info = device_info
        self._attr_native_unit_of_measurement, self._attr_device_class = (
            _NUMERIC_TYPES.get(sensor_type, (None, None))
        )
        if self._attr_device_class == SensorDeviceClass.ENERGY:
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        elif self._attr_device_class is not None:
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self):
        """Return text unchanged and report invalid numeric readings as unknown."""
        value = self.coordinator.data.get(self._name)
        unit = self._attr_native_unit_of_measurement
        if value is None or unit is None:
            return value
        text = str(value).strip()
        if self._attr_device_class == SensorDeviceClass.DURATION and ":" in text:
            match = _DURATION.fullmatch(text)
            if not match:
                return None
            hours, minutes, seconds = match.groups(default="0")
            return int(hours) + int(minutes) / 60 + int(seconds) / 3600

        if text.lower().endswith(unit.lower()):
            text = text[: -len(unit)].strip()
        try:
            number = float(text.replace(",", "."))
        except ValueError:
            return None
        if not math.isfinite(number):
            return None
        if unit in ("L/h", "RPM") and number.is_integer():
            return int(number)
        return number
