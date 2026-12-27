from types import SimpleNamespace

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.data_entry_flow import FlowManagerIndexView

from custom_components.novelanladv9 import (
    async_setup_entry,
    async_unload_entry,
    connection_settings,
)
from custom_components.novelanladv9.config_flow import NovelanLADV9ConfigFlow
from custom_components.novelanladv9.const import DEFAULT_PIN


async def test_platform_lifecycle_and_reload(hass, entry):
    assert await async_setup_entry(hass, entry)
    manager = hass.config_entries
    manager.async_forward_entry_setups.assert_awaited_once_with(
        entry, ["sensor", "select", "number"]
    )
    (listener,) = entry.update_listeners
    await listener(hass, entry)
    manager.async_reload.assert_awaited_once_with(entry.entry_id)
    manager.async_unload_platforms.return_value = False
    assert not await async_unload_entry(hass, entry)
    manager.async_unload_platforms.return_value = True
    assert await async_unload_entry(hass, entry)
    manager.async_unload_platforms.assert_awaited_with(
        entry, ["sensor", "select", "number"]
    )
    await entry._async_process_on_unload(hass)
    assert not entry.update_listeners


def assert_form(form, step):
    assert form["type"] is FlowResultType.FORM
    assert form["step_id"] == step
    # Exercise HA's actual serializer as used by the configuration UI.
    fields = FlowManagerIndexView(None)._prepare_result_json(form)["data_schema"]
    assert [field["name"] for field in fields] == [
        "ip_address",
        "pin",
        "transport",
        "tcp_port",
    ]
    assert fields[1]["selector"]["text"]["type"] == "password"


async def test_configure_with_default_pin(hass):
    flow = NovelanLADV9ConfigFlow()
    flow.hass = hass
    form = await flow.async_step_user()
    assert_form(form, "user")
    data = form["data_schema"]({"ip_address": " pump.test "})
    created = await flow.async_step_user(data)
    assert created["type"] is FlowResultType.CREATE_ENTRY
    assert created["title"] == "Novelan LADV9 (pump.test)"
    assert created["data"] == {
        "ip_address": "pump.test",
        "pin": DEFAULT_PIN,
        "transport": "tcp",
        "tcp_port": 8889,
    }
    legacy = SimpleNamespace(data={"ip_address": "pump.test"}, options={})
    assert connection_settings(legacy) == ("pump.test", DEFAULT_PIN)


@pytest.mark.parametrize(
    ("host", "pin", "error"),
    [
        ("  ", "test", {"ip_address": "invalid_host"}),
        ("999.0.0.1", "test", {"ip_address": "invalid_host"}),
        ("ws://pump.test/path", "test", {"ip_address": "invalid_host"}),
        ("heat.test", " ", {"pin": "invalid_pin"}),
        ("heat.test", "x;y", {"pin": "invalid_pin"}),
        ("PUMP.TEST", "test", {"ip_address": "already_configured"}),
    ],
)
async def test_invalid_config(hass, entry, host, pin, error):
    flow = NovelanLADV9ConfigFlow()
    flow.hass = hass
    hass.config_entries.async_entries.return_value = [entry]
    result = await flow.async_step_user({"ip_address": host, "pin": pin})
    assert result["errors"] == error


async def test_options_show_effective_settings_and_allow_pin_change(hass, entry):
    flow = NovelanLADV9ConfigFlow.async_get_options_flow(entry)
    flow.hass = hass
    hass.config_entries.async_entries.return_value = [entry]
    form = await flow.async_step_init()
    assert_form(form, "init")
    assert form["data_schema"]({}) == entry.options
    invalid = await flow.async_step_init({"ip_address": "", "pin": "new"})
    assert invalid["errors"] == {"ip_address": "invalid_host"}
    saved = await flow.async_step_init(form["data_schema"]({"pin": "new"}))
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    assert saved["data"] == {**entry.options, "pin": "new"}
    changed = await flow.async_step_init(
        form["data_schema"]({"ip_address": "2001:db8::1"})
    )
    assert changed["data"]["ip_address"] == "2001:db8::1"
