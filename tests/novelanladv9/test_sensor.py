from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.novelanladv9 import async_setup_entry, sensor
from custom_components.novelanladv9.reading_data import determine_sensor_type


def make_entity(name, value, kind):
    coordinator = SimpleNamespace(
        ip_address="pump.test", data={name: value}, last_update_success=True
    )
    return sensor.NovelAnLADV9Sensor(coordinator, name, kind, {})


@pytest.mark.parametrize(
    ("name", "raw", "kind", "value", "unit", "device"),
    [
        ("Temperaturen_Außen", "-1,5 °C", "temperature", -1.5, "°C", "temperature"),
        (
            "Temperaturen_Spreizung",
            "3.5 K",
            "temperature.kelvin",
            3.5,
            "K",
            "temperature",
        ),
        ("Eingänge_HD", "24 bar", "pressure", 24, "bar", "pressure"),
        ("Eingänge_Volumen", "1200 l/h", "flow_rate", 1200, "L/h", None),
        ("Eingänge_Volumen", "12,5 L/h", "flow_rate", 12.5, "L/h", None),
        ("Eingänge_EV", "Ein", "binary_sensor", "Ein", None, None),
        ("Ausgänge_Pumpe", "Aus", "binary_sensor", "Aus", None, None),
        ("Ausgänge_Pumpe", "47 %", "percentage", 47, "%", None),
        ("Ausgänge_Ventil", "4.5V", "voltage", 4.5, "V", "voltage"),
        ("Ausgänge_Drehzahl", "860 RPM", "speed", 860, "RPM", None),
        ("Ablaufzeiten_Sperre", "01:30:18", "duration", 1.505, "h", "duration"),
        ("Ablaufzeiten_Vorlauf", "00:45", "duration", 0.75, "h", "duration"),
        ("Betriebsstunden_VD", "2266h", "operating_hours", 2266, "h", "duration"),
        ("Betriebsstunden_VD", 0, "operating_hours", 0, "h", "duration"),
        ("Anlagenstatus_Leistung", "3,2 kW", "power", 3.2, "kW", "power"),
        ("Leistung", 2.5, "power", 2.5, "kW", "power"),
        ("Sonstiges", "2 kW", "power", 2, "kW", "power"),
        ("Wärmemenge_Gesamt", "421 kWh", "energy", 421, "kWh", "energy"),
        ("Leistung_Gesamt", "100 kWh", "energy", 100, "kWh", "energy"),
        ("Anlagenstatus_Version", "V3.85.6", "system_status", "V3.85.6", None, None),
        ("Anlagenstatus_Modus", "Kühlen", "system_status", "Kühlen", None, None),
        ("Fehlerspeicher_1", "Kein Fehler", "error_log", "Kein Fehler", None, None),
        ("Abschaltungen_1", "EVU", "error_log", "EVU", None, None),
        ("Temperaturen_Test", None, "Unknown", None, None, None),
        ("Eingänge_Test", "unbekannt", "Unknown", "unbekannt", None, None),
        ("Ausgänge_Test", "Vorlauf", "Unknown", "Vorlauf", None, None),
        ("Sonstiges", "OK", "Unknown", "OK", None, None),
    ],
)
async def test_sensor_type_and_ha_state(hass, name, raw, kind, value, unit, device):
    assert determine_sensor_type(name, raw) == kind
    entity = make_entity(name, raw, kind)
    entity.hass = hass
    assert entity.native_unit_of_measurement == unit
    assert entity.device_class == device
    expected_class = (
        "total_increasing" if device == "energy" else "measurement" if device else None
    )
    assert entity.state_class == expected_class
    if isinstance(value, float):
        value = pytest.approx(value)
    assert entity.native_value == value
    assert entity.state == value


@pytest.mark.parametrize(
    ("kind", "raw"),
    [
        ("temperature", "--- °C"),
        ("voltage", "V3.85.6"),
        ("power", "3 kWh"),
        ("energy", "inf"),
        ("pressure", float("nan")),
        ("flow_rate", "-- l/h"),
        ("flow_rate", "--- l/h"),
        ("speed", "broken RPM"),
        ("duration", "01:60"),
        ("duration", "1:23:70"),
        ("duration", "h:m:s"),
        ("percentage", None),
    ],
)
async def test_invalid_numeric_states_are_unknown(hass, kind, raw):
    entity = make_entity("test", raw, kind)
    entity.hass = hass
    assert entity.native_value is None
    assert entity.state is None


async def test_platform_filters_and_refreshes_once(hass, entry, monkeypatch):
    key = "Temperaturen_Äußere_Öl-Temperatur (°C)"
    initial = {
        key: "10 °C",
        "Time": "now",
        "Fehlerspeicher_0": "X",
        "Abschaltungen_1": "Y",
        "Unbekannt": None,
    }
    fetch = AsyncMock(side_effect=[initial, {key: "12 °C"}, {"other": 1}])
    monkeypatch.setattr(sensor, "fetch_data", fetch)
    add = Mock()
    await async_setup_entry(hass, entry)
    await sensor.async_setup_entry(hass, entry, add)
    fetch.assert_awaited_once_with("pump.test", "test-pin")
    entity, unknown = add.call_args.args[0]
    assert unknown.name == "Unbekannt"
    assert entity.name == "Temperaturen – Äußere Öl-Temperatur (°C)"
    assert (
        entity.unique_id
        == "novelanladv9_pump_test_temperaturen_aeussere_oel_temperatur_c"
    )
    assert entity.device_info["identifiers"] == {("novelanladv9", "pump.test")}
    assert entity.coordinator.update_interval == timedelta(minutes=1)
    assert entity.native_value == 10
    await entity.coordinator.async_refresh()
    assert entity.native_value == 12
    await entity.coordinator.async_refresh()
    assert entity.native_value is None


@pytest.mark.parametrize("failure", [OSError("offline"), ValueError("invalid"), [], {}])
async def test_first_poll_failure_retries_setup(hass, entry, monkeypatch, failure):
    monkeypatch.setattr(sensor, "fetch_data", AsyncMock(side_effect=[failure]))
    add = Mock()
    with pytest.raises(PlatformNotReady) as exc:
        await sensor.async_setup_entry(hass, entry, add)
    assert isinstance(exc.value.__cause__, UpdateFailed)
    add.assert_not_called()


def test_slug_fallback_and_umlauts():
    assert sensor._slugify("?!") == "sensor"
    assert sensor._slugify("  Über--Größe__Ä  ") == "ueber_groesse_ae"
