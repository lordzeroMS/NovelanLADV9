import asyncio
import logging
import re
import time
from datetime import timedelta
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.components.sensor import (
    SensorEntity, SensorDeviceClass, SensorStateClass
)
from homeassistant.const import (
    PERCENTAGE,
    UnitOfTemperature,
    UnitOfPressure,
    UnitOfEnergy,
    UnitOfElectricPotential,
    UnitOfPower,
    UnitOfTime,
)

from . import clock_issue_id, connection_options
from .const import DOMAIN, CONF_IP_ADDRESS, CONF_PIN, DEFAULT_PIN, TRANSPORT_TCP
from .parameters import (
    COORDINATOR_SUPPORTS_CONFIG_ENTRY,
    NovelanConfigEntry,
    TemperatureSettingsCoordinator,
)
from .reading_data import determine_sensor_type, fetch_data
from .tcp import fetch_calculations

_LOGGER = logging.getLogger(__name__)


_SLUG_RE = re.compile(r"[^a-z0-9_]+")


def _slugify(value: str) -> str:
    if not value:
        return "sensor"
    normalized = value.lower()
    replacements = {
        "ä": "ae",
        "ö": "oe",
        "ü": "ue",
        "ß": "ss",
    }
    for source, target in replacements.items():
        normalized = normalized.replace(source, target)
    normalized = normalized.replace(" ", "_")
    normalized = _SLUG_RE.sub("_", normalized)
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized or "sensor"


def _format_display_name(raw: str) -> str:
    if not raw:
        return raw
    group, sep, item = raw.partition("_")
    group_label = group.replace("_", " ").strip()
    item_label = item.replace("_", " ").strip() if sep else ""
    if item_label:
        return f"{group_label} – {item_label}"
    return group_label

SCAN_INTERVAL = timedelta(minutes=1)
CLOCK_TOLERANCE_SECONDS = 300
CONTROLLER_TIMESTAMP_INDEX = 134  # Calculations (3004), not parameters (3003)
WEBSOCKET_TIMEOUT = 10

# Keep the WebSocket keys and units, since the keys form part of the unique IDs.
TCP_READINGS = {
    10: (("Temperaturen_Vorlauf", "Temperatures_Flow", "Temperatures_Flow temperature"),
         "temperature"),
    11: (("Temperaturen_Rücklauf", "Temperatures_Return", "Temperatures_Return temperature"),
         "temperature"),
    12: (("Temperaturen_Rückl.-Soll", "Temperatures_Return target"), "temperature"),
    14: (("Temperaturen_Heissgas", "Temperaturen_Heißgas", "Temperatures_Hot gas"), "temperature"),
    15: (("Temperaturen_Aussentemperatur", "Temperaturen_Außentemperatur",
          "Temperatures_Outside temperature"), "temperature"),
    16: (("Temperaturen_Mitteltemperatur", "Temperatures_Average temperature"), "temperature"),
    17: (("Temperaturen_Warmwasser-Ist", "Temperatures_Hot water actual"), "temperature"),
    18: (("Temperaturen_Warmwasser-Soll", "Temperatures_Hot water target"), "temperature"),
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
        keys = aliases[:1] if not known_names else (name for name in aliases if name in known_names)
        for key in keys:
            if key not in websocket_data or websocket_data[key] not in (None, "", "---", "--- "):
                readings[key] = value
    return readings


def _registry_names(hass: HomeAssistant, entry: ConfigEntry, address: str) -> set[str]:
    existing_ids = {
        entity.unique_id
        for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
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
    hass: HomeAssistant, entry: NovelanConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up the Novelan LADV9 Heat Pump sensors from config entry."""
    ip_address = entry.data[CONF_IP_ADDRESS]
    coordinator = NovelAnLADV9Coordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()

    # Create device info for this specific heat pump
    device_info = {
        "identifiers": {(DOMAIN, ip_address)},
        "name": f"Novelan LADV9 ({ip_address})",
        "manufacturer": "Novelan",
        "model": "LADV9"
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
            entities.append(NovelAnLADV9Sensor(
                coordinator, name, determine_sensor_type(name, value), device_info
            ))
        if entities:
            async_add_entities(entities)

    add_new_sensors()
    if entry.runtime_data is not None:
        async_add_entities([HeatingCurveSensor(entry.runtime_data, coordinator, device_info)])
    entry.async_on_unload(coordinator.async_add_listener(add_new_sensors))


class NovelAnLADV9Coordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the Novelan LADV9 Heat Pump."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        """Initialize."""
        self.ip_address = entry.data[CONF_IP_ADDRESS]
        self.pin = entry.data.get(CONF_PIN, DEFAULT_PIN)
        self.transport, self.tcp_port = connection_options(entry)
        self.heating_operating_point: tuple[float, float] | None = None
        self._legacy_names = _registry_names(hass, entry, self.ip_address)
        self._clock_issue_id = clock_issue_id(entry)
        coordinator_options = {"config_entry": entry} if COORDINATOR_SUPPORTS_CONFIG_ENTRY else {}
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
                (tcp_values[15] / 10, tcp_values[12] / 10) if len(tcp_values) > 15 else None
            )
        if not measurements.keys() - {"Time"}:
            problem = ws_result
            if self.transport == TRANSPORT_TCP and isinstance(tcp_result, Exception):
                problem = tcp_result
            if isinstance(problem, Exception):
                raise UpdateFailed(f"Could not read the heat pump: {problem}") from problem
            raise UpdateFailed("The heat pump returned no sensor readings")
        return measurements

    def _update_clock_issue(self, controller_timestamp: int) -> None:
        if controller_timestamp <= 0:
            return
        offset = controller_timestamp - time.time()
        if abs(offset) >= CLOCK_TOLERANCE_SECONDS:
            ir.async_create_issue(
                self.hass, DOMAIN, self._clock_issue_id,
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


class HeatingCurveSensor(CoordinatorEntity[TemperatureSettingsCoordinator], SensorEntity):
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
        self.async_on_remove(self._measurements.async_add_listener(self.async_write_ha_state))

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
    """Representation of a Novelan LADV9 Heat Pump sensor."""

    def __init__(self, coordinator, name, sensor_type, device_info):
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._name = name
        self._sensor_type = sensor_type

        # Make unique ID specific to this IP
        ip_id = coordinator.ip_address.replace('.', '_')
        self._attr_unique_id = f"{DOMAIN}_{ip_id}_{_slugify(name)}"
        self._attr_name = _format_display_name(name)

        # Assign device info
        self._attr_device_info = device_info
        _LOGGER.debug(f"Creating sensor: {name} with type {sensor_type}")

        # Map sensor types to Home Assistant device classes (using lowercase comparison)
        sensor_type_lower = sensor_type.lower()

        if "temperatur" in sensor_type_lower or sensor_type_lower == "temperature":
            if "kelvin" in sensor_type_lower or "k" in sensor_type_lower:
                self._attr_native_unit_of_measurement = "K"
                self._attr_device_class = SensorDeviceClass.TEMPERATURE
            else:
                # Default for all temperature sensors (including those with °C)
                self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
                self._attr_device_class = SensorDeviceClass.TEMPERATURE
        elif "pressure" in sensor_type_lower:
            self._attr_native_unit_of_measurement = UnitOfPressure.BAR
            self._attr_device_class = SensorDeviceClass.PRESSURE
        elif "flow_rate" in sensor_type_lower:
            # Report native unit as liters per hour.
            self._attr_native_unit_of_measurement = "L/h"
            self._attr_device_class = None
        elif "energy" in sensor_type_lower:
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            self._attr_device_class = SensorDeviceClass.ENERGY
        elif "percentage" in sensor_type_lower:
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_device_class = None
        elif "binary_sensor" in sensor_type_lower:
            self._attr_device_class = None
        elif "voltage" in sensor_type_lower:
            self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
            self._attr_device_class = SensorDeviceClass.VOLTAGE
        elif "speed" in sensor_type_lower:
            # The device reports RPM values
            self._attr_native_unit_of_measurement = "RPM"
            self._attr_device_class = None
        elif "duration" in sensor_type_lower:
            self._attr_native_unit_of_measurement = UnitOfTime.HOURS
            self._attr_device_class = SensorDeviceClass.DURATION
        elif "operating_hours" in sensor_type_lower:
            self._attr_native_unit_of_measurement = UnitOfTime.HOURS
            self._attr_device_class = SensorDeviceClass.DURATION
        elif "power" in sensor_type_lower:
            self._attr_native_unit_of_measurement = UnitOfPower.KILO_WATT
            self._attr_device_class = SensorDeviceClass.POWER
        elif "error_log" in sensor_type_lower or "system_status" in sensor_type_lower:
            # Text-based sensors
            self._attr_device_class = None
        else:
            self._attr_device_class = None
            self._attr_native_unit_of_measurement = None
            _LOGGER.warning(f"Unknown sensor type '{sensor_type}' for {name}")

        # Set appropriate state class based on device class
        if self._attr_device_class in [
            SensorDeviceClass.TEMPERATURE, SensorDeviceClass.PRESSURE,
            SensorDeviceClass.VOLTAGE, SensorDeviceClass.SPEED,
            SensorDeviceClass.POWER_FACTOR, SensorDeviceClass.VOLUME_FLOW_RATE,
            SensorDeviceClass.DURATION, SensorDeviceClass.POWER
        ]:
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif self._attr_device_class == SensorDeviceClass.ENERGY:
            self._attr_state_class = SensorStateClass.TOTAL_INCREASING

        _LOGGER.debug(f"Sensor {name} configured with device_class: {getattr(self, '_attr_device_class', None)}, "
                     f"unit: {getattr(self, '_attr_native_unit_of_measurement', None)}, "
                     f"state_class: {getattr(self, '_attr_state_class', None)}")

    @property
    def available(self) -> bool:
        return super().available and self._reading_key is not None

    @property
    def _reading_key(self) -> str | None:
        data = self.coordinator.data
        if self._name in data:
            return self._name
        slug = _slugify(self._name)
        return next((key for key in data if _slugify(key) == slug), None)

    @property
    def native_value(self):
        """Return the state of the sensor."""
        value = self.coordinator.data.get(self._reading_key)

        # Handle None values
        if value is None:
            return None

        try:
            # Clean up the value for displaying in Home Assistant
            if isinstance(value, str):
                if "°C" in value:
                    return float(value.replace("°C", "").strip())
                elif "K" in value:
                    return float(value.replace("K", "").strip())
                elif "bar" in value:
                    return float(value.replace("bar", "").strip())
                elif "l/h" in value:
                    # Handle special case like '--- '
                    cleaned_value = value.replace("l/h", "").strip()
                    return int(cleaned_value) if cleaned_value not in ["---", "-- ", "--- "] else None
                elif "%" in value:
                    return float(value.replace("%", "").strip())
                elif "V" in value:
                    # Check if value could be a version number
                    if "V" in value and any(c.isalpha() for c in value.replace("V", "")):
                        return value  # It's likely a version string, return as is
                    cleaned_value = value.replace("V", "").strip()
                    try:
                        return float(cleaned_value)
                    except ValueError:
                        return cleaned_value  # Return as string if not a valid float
                elif "RPM" in value:
                    return int(value.replace("RPM", "").strip())
                elif "kWh" in value:
                    return float(value.replace("kWh", "").strip())
                elif "kW" in value:
                    return float(value.replace("kW", "").strip())
                elif value.endswith("h") and self._attr_device_class == SensorDeviceClass.DURATION:
                    # Handle hour durations like '2266h'
                    return float(value.replace("h", "").strip())
                elif ":" in value and self._attr_device_class == SensorDeviceClass.DURATION:
                    # Handle time format HH:MM:SS or HH:MM
                    parts = value.split(":")
                    if len(parts) == 3:  # HH:MM:SS
                        hours = int(parts[0])
                        minutes = int(parts[1])
                        seconds = int(parts[2])
                        return hours + minutes/60 + seconds/3600
                    elif len(parts) == 2:  # HH:MM
                        hours = int(parts[0])
                        minutes = int(parts[1])
                        return hours + minutes/60

            return value
        except (ValueError, TypeError) as e:
            _LOGGER.warning(f"Error processing value '{value}' for {self._name}: {e}")
            return value  # Return the original string value if conversion fails
