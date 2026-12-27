"""Run setup, a service call, options reload and unload using HA's registries."""

from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
from homeassistant import bootstrap, loader
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry

from custom_components.novelanladv9 import parameters, reading_data, select, sensor
from custom_components.novelanladv9.const import DOMAIN


class Pump:
    """Controller with one temperature and one writable mode."""

    mode = "Automatik"

    def __init__(self):
        self.logins = []

    async def send(self, command):
        self.command = command
        if command.startswith("LOGIN;"):
            self.logins.append(command)
        if command == "SET;set_heat;2":
            self.mode = "Party"

    async def recv(self):
        if self.command.startswith("LOGIN;"):
            return """<Navigation>
                <item id="info"><name>Information</name></item>
                <item><name>Einstellungen</name><item id="mode">
                    <name>Betriebsart</name></item></item>
                </Navigation>"""
        if self.command == "GET;info":
            return """<Content><item><name>Temperaturen</name>
              <item><name>Vorlauf</name><value>30,5 °C</value></item>
            </item></Content>"""
        if self.command == "GET;mode":
            return f"""<Content><item id="heat"><name>Heizkreis</name>
                <value>{self.mode}</value>
                <option value="0">Automatik</option><option value="2">Party</option>
            </item></Content>"""
        return "<values/>"


@pytest.mark.parametrize("transport", ["tcp", "websocket"])
async def test_integration_lifecycle(tmp_path, monkeypatch, transport):
    pump = Pump()

    @asynccontextmanager
    async def connect(url, **kwargs):
        assert url == "ws://pump.test:8214/"
        yield pump

    monkeypatch.setattr(reading_data.websockets, "connect", connect)
    calculations = [0] * 16
    calculations[10] = 330
    block = [0] * 106
    block[88], block[105] = 20, 485
    monkeypatch.setattr(
        sensor, "fetch_calculations", AsyncMock(return_value=tuple(calculations))
    )
    monkeypatch.setattr(
        parameters, "fetch_parameters", AsyncMock(return_value=tuple(block))
    )

    async def read_modes(*args):
        return tuple(block)

    async def change_mode(address, port, index, mode):
        assert (address, port, index, mode) == ("pump.test", 8888, 3, 2)
        block[index] = mode
        return tuple(block)

    monkeypatch.setattr(select, "fetch_parameters", read_modes)
    monkeypatch.setattr(select, "set_parameter", change_mode)
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    try:
        hass.config_entries = ConfigEntries(hass, {})
        await loader.async_get_custom_components(hass)
        await bootstrap.async_load_base_functionality(hass)
        created = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": "user"},
            data={
                "ip_address": "pump.test",
                "pin": "initial",
                "transport": transport,
                "tcp_port": 8888,
            },
        )
        assert created["type"] is FlowResultType.CREATE_ENTRY
        entry = created["result"]
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        registry = entity_registry.async_get(hass)
        temperature = registry.async_get_entity_id(
            "sensor", DOMAIN, "novelanladv9_pump_test_temperaturen_vorlauf"
        )
        heating = registry.async_get_entity_id(
            "select", DOMAIN, "novelanladv9_pump_test_heizkreis"
        )
        assert hass.states.get(temperature).state == (
            "33.0" if transport == "tcp" else "30.5"
        )
        if transport == "tcp":
            hot_water = registry.async_get_entity_id(
                "number", DOMAIN, "novelanladv9_pump_test_hot_water_target"
            )
            assert float(hass.states.get(hot_water).state) == 48.5
            curve = registry.async_get_entity_id(
                "sensor", DOMAIN, "novelanladv9_pump_test_heating_hysteresis"
            )
            assert float(hass.states.get(curve).state) == 2
        assert hass.states.get(heating).state == "Automatik"

        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": heating, "option": "Party"},
            blocking=True,
        )
        assert hass.states.get(heating).state == "Party"

        options = await hass.config_entries.options.async_init(
            entry.entry_id,
            data={
                "ip_address": "pump.test",
                "pin": "changed",
                "transport": transport,
                "tcp_port": 8888,
            },
        )
        assert options["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert pump.logins[-2:] == ["LOGIN;changed", "LOGIN;changed"]
        assert hass.states.get(heating).state == "Party"
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert entry.state is ConfigEntryState.NOT_LOADED
        await hass.config_entries.async_remove(entry.entry_id)
    finally:
        await hass.async_stop(force=True)
