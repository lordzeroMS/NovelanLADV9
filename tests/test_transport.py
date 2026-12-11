"""Regression tests for protocol selection, entity identities and controls."""

import asyncio
import inspect
import struct
import time
from types import MappingProxyType
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.helpers.storage import Store

from custom_components.novelanladv9 import (
    clock_issue_id,
    connection_options,
    number,
    select,
    sensor,
    tcp,
)
from custom_components.novelanladv9.config_flow import _connection_schema
from custom_components.novelanladv9.const import CONF_TRANSPORT, DOMAIN


def make_entry(options=None, entry_id=None):
    extra = {"subentries_data": ()} if "subentries_data" in inspect.signature(ConfigEntry).parameters else {}
    return ConfigEntry(
        domain=DOMAIN,
        data={"ip_address": "pump.local", "pin": "test-pin"},
        options=options or {},
        discovery_keys=MappingProxyType({}),
        minor_version=1,
        version=1,
        source="user",
        title="Test heat pump",
        unique_id=None,
        entry_id=entry_id,
        **extra,
    )


def readings():
    values = [0] * 135
    values[10] = 318
    values[11] = 254
    values[56] = 7522 * 3600 + 3500
    values[134] = int(time.time())
    return tuple(values)


async def setup_hass(path):
    hass = HomeAssistant(str(path))
    hass.config_entries = ConfigEntries(hass, {})
    with patch.object(Store, "async_load", AsyncMock(return_value=None)):
        await hass.config_entries.async_initialize()
        if hasattr(dr, "async_setup"):
            dr.async_setup(hass)
        await dr.async_load(hass)
        await er.async_load(hass)
        await ir.async_load(hass)
    return hass


def test_legacy_config_defaults_to_tcp():
    assert connection_options(make_entry()) == ("tcp", 8889)
    assert connection_options(make_entry({"transport": "websocket", "tcp_port": 8888})) == ("websocket", 8888)
    schema = _connection_schema("tcp", 8889)
    assert {str(field.schema) for field in schema} == {"transport", "tcp_port"}


def test_read_preserves_custom_entity_id_and_other_legacy_values(tmp_path, monkeypatch):
    async def run():
        hass = await setup_hass(tmp_path)
        entry = make_entry()
        hass.config_entries._entries[entry.entry_id] = entry
        registry = er.async_get(hass)
        legacy = registry.async_get_or_create(
            "sensor", DOMAIN, f"{DOMAIN}_pump_local_temperaturen_vorlauf",
            suggested_object_id="my_custom_vorlauf", config_entry=entry,
            original_name="Temperaturen – Vorlauf",
        )
        ws_data = {
            "Temperaturen_Vorlauf": "30.1°C",
            "Temperaturen_Rücklauf": "25.4°C",
            "Eingänge_Durchfluss": "950l/h",
            "Betriebsstunden_Betriebstund. VD1": "7523h",
        }
        monkeypatch.setattr(sensor, "fetch_data", AsyncMock(return_value=ws_data))
        monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(return_value=readings()))

        for transport, value in (("tcp", 31.8), ("websocket", 30.1)):
            entry_with_option = make_entry({CONF_TRANSPORT: transport}, entry.entry_id)
            coordinator = sensor.NovelAnLADV9Coordinator(hass, entry_with_option)
            coordinator.data = await coordinator._async_update_data()
            entity = sensor.NovelAnLADV9Sensor(coordinator, "Temperaturen_Vorlauf", "temperature", {})
            assert entity.native_value == value
            assert entity.native_unit_of_measurement == "°C"
            assert entity.state_class == "measurement"
            assert registry.async_get_entity_id("sensor", DOMAIN, entity.unique_id) == legacy.entity_id
            assert coordinator.data["Eingänge_Durchfluss"] == "950l/h"
            assert coordinator.data["Betriebsstunden_Betriebstund. VD1"] == "7523h"

        monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(side_effect=ConnectionRefusedError))
        coordinator = sensor.NovelAnLADV9Coordinator(hass, entry)
        assert await coordinator._async_update_data() == ws_data

        monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(return_value=readings()))
        monkeypatch.setattr(sensor, "fetch_data", AsyncMock(side_effect=ConnectionRefusedError))
        assert (await coordinator._async_update_data())["Temperaturen_Vorlauf"] == "31.8°C"

    asyncio.run(asyncio.wait_for(run(), 10))


def test_clock_repair_works_with_websocket_selected(tmp_path, monkeypatch):
    async def run():
        hass = await setup_hass(tmp_path)
        entry = make_entry({CONF_TRANSPORT: "websocket"})
        ws_data = {"Temperaturen_Vorlauf": "30.1°C"}
        monkeypatch.setattr(sensor, "fetch_data", AsyncMock(return_value=ws_data))
        values = list(readings())
        values[134] += 3552
        fetch = AsyncMock(side_effect=[tuple(values), (), readings()])
        monkeypatch.setattr(sensor, "fetch_calculations", fetch)
        coordinator = sensor.NovelAnLADV9Coordinator(hass, entry)
        issue = clock_issue_id(entry)
        registry = ir.async_get(hass)

        assert await coordinator._async_update_data() == ws_data
        warning = registry.async_get_issue(DOMAIN, issue)
        assert warning and warning.severity == ir.IssueSeverity.WARNING
        assert warning.translation_placeholders["offset"] == "+59"

        await coordinator._async_update_data()
        assert registry.async_get_issue(DOMAIN, issue) is not None
        await coordinator._async_update_data()
        assert registry.async_get_issue(DOMAIN, issue) is None

    asyncio.run(asyncio.wait_for(run(), 10))


def test_tcp_frames_and_confirms_write_without_resending(monkeypatch):
    async def run():
        packets = [
            struct.pack(">ii", 3002, 4),
            struct.pack(">7i", 3003, 5, 0, 0, 0, 0, 2),
        ]
        writers = []

        async def open_connection(host, port):
            reader = asyncio.StreamReader()
            reply = packets.pop(0)
            for i in range(0, len(reply), 3):
                asyncio.get_running_loop().call_soon(reader.feed_data, reply[i:i + 3])
            writer = Mock()
            writer.drain = AsyncMock()
            writer.wait_closed = AsyncMock()
            writers.append(writer)
            return reader, writer

        monkeypatch.setattr(asyncio, "open_connection", open_connection)
        await tcp.set_parameter("pump.local", 8889, 4, 2)
        writers[0].write.assert_called_once_with(struct.pack(">iii", 3002, 4, 2))
        writers[1].write.assert_called_once_with(struct.pack(">ii", 3003, 0))
        assert not packets

    asyncio.run(run())


def test_select_does_not_retry_rejected_tcp_write_over_websocket(monkeypatch):
    async def run():
        control = select.ControlMeta("Warmwasser", [("0", "Automatik"), ("2", "Party")], "existing-id")
        entity = select.NovelanLADV9SelectEntity("pump.local", "test-pin", 8889, control, "0", 4)
        assert entity.unique_id == f"{DOMAIN}_pump_local_warmwasser"
        assert entity.current_option == "Automatik"

        ws_write = AsyncMock()
        monkeypatch.setattr(select, "set_control", ws_write)
        monkeypatch.setattr(select, "fetch_parameters", AsyncMock(return_value=(0, 0, 0, 0, 0)))
        write = AsyncMock(side_effect=tcp.TcpProtocolError("write rejected"))
        monkeypatch.setattr(select, "set_parameter", write)
        with pytest.raises(HomeAssistantError, match="write rejected"):
            await entity.async_select_option("Party")
        write.assert_awaited_once_with("pump.local", 8889, 4, 2)
        ws_write.assert_not_awaited()
        assert entity.current_option == "Automatik"

    asyncio.run(run())


def test_temperature_entities_read_settings_and_verify_signed_tcp_writes(tmp_path, monkeypatch):
    async def run():
        hass = await setup_hass(tmp_path)
        entry = make_entry({"tcp_port": 8888})
        parameters = [0] * 106
        initial = {105: 550, 1: 50, 11: 320, 12: 210, 13: -40}
        for index, value in initial.items():
            parameters[index] = value
        requests = []

        async def open_connection(host, port):
            assert (host, port) == ("pump.local", 8888)
            reader = asyncio.StreamReader()
            writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())

            def respond(payload):
                request = struct.unpack(f">{len(payload) // 4}i", payload)
                requests.append(request)
                if request == (3003, 0):
                    reader.feed_data(struct.pack(">108i", 3003, len(parameters), *parameters))
                else:
                    operation, parameter, value = request
                    assert operation == 3002
                    parameters[parameter] = value
                    reader.feed_data(struct.pack(">ii", operation, parameter))

            writer.write.side_effect = respond
            return reader, writer

        monkeypatch.setattr(asyncio, "open_connection", open_connection)
        entities = []
        await number.async_setup_entry(hass, entry, entities.extend)
        by_key = {entity.entity_description.key: entity for entity in entities}
        assert requests == [(3003, 0)]

        settings = [
            ("hot_water_target", 105, 50.0, "°C"),
            ("heating_adjustment", 1, 4.5, "K"),
            ("heating_curve_endpoint", 11, 31.5, "°C"),
            ("heating_curve_base", 12, 20.5, "°C"),
            ("night_setback", 13, -4.5, "K"),
        ]
        assert set(by_key) == {key for key, *_ in settings}
        for key, parameter, value, unit in settings:
            entity = by_key[key]
            assert entity.available
            assert entity.native_value == initial[parameter] / 10
            assert entity.native_step == 0.5
            assert entity.native_unit_of_measurement == unit
            assert entity.translation_key == key
            assert entity.unique_id == f"{DOMAIN}_pump_local_{key}"
            assert entity.device_info["identifiers"] == {(DOMAIN, "pump.local")}
            await entity.async_set_native_value(value)
            assert entity.native_value == value
            assert requests[-2:] == [(3002, parameter, round(value * 10)), (3003, 0)]

        hot_water = by_key["hot_water_target"]
        for invalid in (29.5, 65.5, 50.2, float("nan"), float("inf")):
            with pytest.raises(ServiceValidationError):
                await hot_water.async_set_native_value(invalid)
        assert len(requests) == 1 + 2 * len(settings)

    asyncio.run(asyncio.wait_for(run(), 10))


def test_temperature_controls_require_tcp_and_recover_after_a_failed_read(tmp_path, monkeypatch):
    async def run():
        hass = await setup_hass(tmp_path)
        parameters = [0] * 106
        parameters[105] = 550
        fetch = AsyncMock(side_effect=[ConnectionRefusedError, tuple(parameters), (0,)])
        write = AsyncMock(side_effect=tcp.TcpProtocolError("write rejected"))
        monkeypatch.setattr(number, "fetch_parameters", fetch)
        monkeypatch.setattr(number, "set_parameter", write)

        add_entities = Mock()
        await number.async_setup_entry(hass, make_entry({"transport": "websocket"}), add_entities)
        add_entities.assert_not_called()
        fetch.assert_not_awaited()

        entities = []
        await number.async_setup_entry(hass, make_entry(), entities.extend)
        hot_water = next(entity for entity in entities if entity.translation_key == "hot_water_target")
        assert not hot_water.available
        with pytest.raises(HomeAssistantError) as error:
            await hot_water.async_set_native_value(50)
        assert error.value.translation_key == "temperature_unavailable"
        write.assert_not_awaited()

        await hot_water.coordinator.async_refresh()
        assert hot_water.available and hot_water.native_value == 55
        with pytest.raises(HomeAssistantError) as error:
            await hot_water.async_set_native_value(50)
        assert error.value.translation_key == "temperature_write_failed"
        write.assert_awaited_once_with("pump.local", 8889, 105, 500)
        assert hot_water.native_value == 55

        await hot_water.coordinator.async_refresh()
        assert not hot_water.available
        assert hot_water.native_value is None

    asyncio.run(asyncio.wait_for(run(), 10))
