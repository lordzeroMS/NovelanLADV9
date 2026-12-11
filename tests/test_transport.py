"""Regression tests for the protocol switch and existing entity identities."""

import asyncio
import inspect
import struct
import time
from types import MappingProxyType
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.helpers.storage import Store

from custom_components.novelanladv9 import clock_issue_id, connection_options, select, sensor, tcp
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
