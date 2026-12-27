"""Protocol and fallback regressions for controllers with partial connectivity."""

import asyncio
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.novelanladv9 import (
    _async_register_dashboard_card,
    select,
    sensor,
    tcp,
)


@pytest.fixture
def tcp_entry():
    return SimpleNamespace(
        data={"ip_address": "pump.test"},
        options={},
        entry_id="test",
        async_on_unload=Mock(),
    )


@pytest.fixture
async def connection(monkeypatch):
    reader = asyncio.StreamReader()
    writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
    monkeypatch.setattr(
        asyncio, "open_connection", AsyncMock(return_value=(reader, writer))
    )
    return reader, writer


async def test_calculations_frame(connection):
    reader, writer = connection
    reader.feed_data(struct.pack(">5i", 3004, 17, 2, -120, 450))
    assert await tcp.fetch_calculations("pump.test", 8888) == (-120, 450)
    writer.write.assert_called_once_with(struct.pack(">ii", 3004, 0))
    writer.close.assert_called_once()


@pytest.mark.parametrize("operation,size", [(3003, 2), (3004, 0), (3004, 16385)])
async def test_invalid_calculation_headers_close_connection(
    connection, operation, size
):
    reader, writer = connection
    reader.feed_data(struct.pack(">3i", operation, 0, size))
    with pytest.raises(tcp.TcpProtocolError, match="header"):
        await tcp.fetch_calculations("pump.test", 8889)
    writer.wait_closed.assert_awaited_once()


async def test_wrong_parameter_ack_stops_write(connection):
    reader, writer = connection
    reader.feed_data(struct.pack(">2i", 3002, 4))
    with pytest.raises(tcp.TcpProtocolError, match="acknowledgement"):
        await tcp.set_parameter("pump.test", 8889, 3, 0)
    writer.write.assert_called_once()


async def test_write_mismatch_retries_reads_only(connection, monkeypatch):
    reader, writer = connection
    reader.feed_data(struct.pack(">2i", 3002, 3))
    fetch = AsyncMock(return_value=(0, 0, 0, 2))
    monkeypatch.setattr(tcp, "fetch_parameters", fetch)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    with pytest.raises(tcp.TcpProtocolError, match="did not match"):
        await tcp.set_parameter("pump.test", 8889, 3, 0)
    writer.write.assert_called_once()
    assert fetch.await_count == 3


async def test_tcp_mode_uses_existing_english_entity(hass, tcp_entry, monkeypatch):
    registry = [
        SimpleNamespace(domain="sensor"),
        SimpleNamespace(
            domain="select", platform="novelanladv9", original_name="Heating"
        ),
    ]
    monkeypatch.setattr(select.er, "async_get", Mock())
    monkeypatch.setattr(
        select.er, "async_entries_for_config_entry", Mock(return_value=registry)
    )
    monkeypatch.setattr(select, "fetch_controls", AsyncMock(side_effect=TimeoutError()))
    monkeypatch.setattr(
        select,
        "fetch_parameters",
        AsyncMock(side_effect=[(0, 0, 0, 4, 99), (0, 0, 0, 99)]),
    )
    entities = []
    await select.async_setup_entry(hass, tcp_entry, entities.extend)
    (heating,) = entities
    assert heating.state == "Off"
    assert heating.unique_id == "novelanladv9_pump_test_heating"
    with pytest.raises(HomeAssistantError, match="No reachable control"):
        await heating.async_select_option("Party")


async def test_unreachable_tcp_reads_modes_via_websocket(hass, tcp_entry, monkeypatch):
    control = {
        "name": "Warmwasser",
        "@id": "water",
        "value": "Aus",
        "options": [{"value": "4", "label": "Aus"}],
    }
    monkeypatch.setattr(
        select, "fetch_parameters", AsyncMock(side_effect=ConnectionRefusedError())
    )
    monkeypatch.setattr(select, "fetch_controls", AsyncMock(return_value=[control]))
    entities = []
    await select.async_setup_entry(hass, tcp_entry, entities.extend)
    (water,) = entities
    assert water.state == "Aus"
    await water.async_update()
    assert water.available and water.state == "Aus"


async def test_no_readings_reports_tcp_failure(hass, tcp_entry, monkeypatch):
    monkeypatch.setattr(
        sensor,
        "fetch_calculations",
        AsyncMock(side_effect=ConnectionError("TCP offline")),
    )
    monkeypatch.setattr(sensor, "fetch_data", AsyncMock(return_value={"Time": "now"}))
    coordinator = sensor.NovelAnLADV9Coordinator(hass, tcp_entry)
    with pytest.raises(UpdateFailed, match="TCP offline"):
        await coordinator._async_update_data()


async def test_missing_timestamp_and_disabled_measurement(hass, tcp_entry, monkeypatch):
    values = (0,) * 135
    monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(return_value=values))
    data = {"Temperaturen_Vorlauf": "---"}
    monkeypatch.setattr(sensor, "fetch_data", AsyncMock(return_value=data))
    monkeypatch.setattr(sensor.ir, "async_create_issue", Mock())
    coordinator = sensor.NovelAnLADV9Coordinator(hass, tcp_entry)
    assert await coordinator._async_update_data() == data
    sensor.ir.async_create_issue.assert_not_called()


async def test_dashboard_registration_without_frontend(hass):
    hass.http = Mock()
    await _async_register_dashboard_card(hass)
    hass.http.async_register_static_paths.assert_not_called()
