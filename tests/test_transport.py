"""Regression tests for protocol selection, entity identities and controls."""

import asyncio
import inspect
import struct
import time
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.components.lovelace.dashboard import LovelaceStorage
from homeassistant.components.lovelace.resources import (
    ResourceStorageCollection,
    ResourceYAMLCollection,
)
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store

from custom_components.novelanladv9 import (
    async_setup,
    clock_issue_id,
    connection_options,
    number,
    select,
    sensor,
    tcp,
)
from custom_components.novelanladv9 import parameters as parameter_transport
from custom_components.novelanladv9.config_flow import _connection_schema
from custom_components.novelanladv9.const import CONF_TRANSPORT, DOMAIN


def make_entry(options=None, entry_id=None):
    extra = {"subentries_data": ()} if "subentries_data" in inspect.signature(ConfigEntry).parameters else {}
    if "discovery_keys" in inspect.signature(ConfigEntry).parameters:
        extra["discovery_keys"] = MappingProxyType({})
    return ConfigEntry(
        domain=DOMAIN,
        data={"ip_address": "pump.local", "pin": "test-pin"},
        options=options or {},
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


@pytest.mark.parametrize("resource_mode", ["storage", "existing", "yaml"])
def test_heating_curve_registers_as_lovelace_resource(tmp_path, resource_mode):
    async def run():
        hass = await setup_hass(tmp_path)
        hass.config.components.add("frontend")
        hass.http = Mock(async_register_static_paths=AsyncMock())
        card_url = "/novelanladv9/heating-curve.js"
        manual_item = {"id": "test-item", "url": f"{card_url}?v=manual", "type": "module"}
        if resource_mode == "yaml":
            resources = ResourceYAMLCollection([])
            hass.data["lovelace"] = SimpleNamespace(resources=resources)
            assert await async_setup(hass, {})
            assert resources.async_items() == []
        else:
            resources = ResourceStorageCollection(hass, LovelaceStorage(hass, None))
            stored = [manual_item] if resource_mode == "existing" else []
            hass.data["lovelace"] = {"resources": resources}
            with patch.object(resources.store, "async_load", AsyncMock(return_value={"items": stored})):
                assert await async_setup(hass, {})
            assert resources.loaded
            items = resources.async_items()
            assert len(items) == 1
            expected_url = manual_item["url"] if stored else card_url
            assert (items[0]["url"], items[0]["type"]) == (expected_url, "module")
        paths, = hass.http.async_register_static_paths.await_args.args
        assert paths[0].url_path == card_url
        assert Path(paths[0].path).read_bytes().startswith(b"const CARD_TYPE")

    asyncio.run(asyncio.wait_for(run(), 10))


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
        entry.runtime_data = parameter_transport.TemperatureSettingsCoordinator(hass, entry, 8888)
        await entry.runtime_data.async_refresh()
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
        monkeypatch.setattr(parameter_transport, "fetch_parameters", fetch)
        monkeypatch.setattr(parameter_transport, "set_parameter", write)

        add_entities = Mock()
        ws_entry = make_entry({"transport": "websocket"})
        ws_entry.runtime_data = None
        await number.async_setup_entry(hass, ws_entry, add_entities)
        add_entities.assert_not_called()
        fetch.assert_not_awaited()

        entities = []
        entry = make_entry()
        entry.runtime_data = parameter_transport.TemperatureSettingsCoordinator(hass, entry, 8889)
        await entry.runtime_data.async_refresh()
        await number.async_setup_entry(hass, entry, entities.extend)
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


def test_heating_curve_settings_and_live_point_follow_shared_coordinators(tmp_path, monkeypatch):
    async def run():
        hass = await setup_hass(tmp_path)
        entry = make_entry()
        settings = parameter_transport.TemperatureSettingsCoordinator(hass, entry, 8889)
        values = [0] * 106
        for index, value in {1: 10, 11: 320, 12: 210, 13: -40, 88: 20}.items():
            values[index] = value
        settings.data = tuple(values)
        measurement = sensor.NovelAnLADV9Coordinator(hass, entry)
        curve = sensor.HeatingCurveSensor(settings, measurement, {})

        assert curve.native_value == 2
        assert curve.extra_state_attributes["base"] == 21
        assert curve.extra_state_attributes["return_target"] is None

        calculations = list(readings())
        calculations[15], calculations[12] = 40, 279
        monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(return_value=tuple(calculations)))
        monkeypatch.setattr(sensor, "fetch_data", AsyncMock(return_value={"Temperaturen_Vorlauf": "30.1°C"}))
        await measurement._async_update_data()
        assert curve.extra_state_attributes["outdoor_temperature"] == 4
        assert curve.extra_state_attributes["return_target"] == 27.9

        values[12] = 215
        write = AsyncMock(return_value=tuple(values))
        monkeypatch.setattr(parameter_transport, "set_parameter", write)
        await settings.async_set_temperature(12, 21.5)
        write.assert_awaited_once_with("pump.local", 8889, 12, 215)
        assert curve.extra_state_attributes["base"] == 21.5

        settings.data = tuple(values[:88])
        assert curve.native_value is None
        assert curve.extra_state_attributes["night_setback"] == -4

        monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(side_effect=ConnectionRefusedError))
        await measurement._async_update_data()
        assert curve.extra_state_attributes["return_target"] is None

    asyncio.run(asyncio.wait_for(run(), 10))
