from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady

from custom_components.novelanladv9 import select

HEAT = {
    "name": "Heizkreis",
    "value": "Automatik",
    "page_id": "page",
    "@id": "heat",
    "options": [{"value": "0", "label": "Automatik"}, {"value": "2", "label": "Party"}],
}
WATER = {
    "name": "Warmwasser",
    "value": "4",
    "values_id": "water",
    "navigation_id": "nav",
    "option": {"@value": "4", "#text": "Aus"},
}


@pytest.fixture
async def heating(hass, entry, monkeypatch):
    fetch = AsyncMock(
        return_value=[HEAT, WATER, {}, {"name": "bad", "options": ["bad", {}]}]
    )
    monkeypatch.setattr(select, "fetch_controls", fetch)
    add = Mock()
    await select.async_setup_entry(hass, entry, add)
    fetch.assert_awaited_once_with("pump.test", "test-pin")
    entity, water = add.call_args.args[0]
    assert water.state == "Aus"
    assert entity.options == ["Automatik", "Party"]
    assert entity.state == "Automatik"
    assert entity.unique_id == "novelanladv9_pump_test_heizkreis"
    assert entity.device_info["identifiers"] == {("novelanladv9", "pump.test")}
    write = AsyncMock()
    monkeypatch.setattr(select, "set_control", write)
    monkeypatch.setattr(entity, "async_write_ha_state", Mock())
    return entity, fetch, write


async def test_confirm_command_and_refresh_options(heating):
    entity, fetch, write = heating
    fetch.return_value = [
        WATER,
        {
            **HEAT,
            "@id": "new",
            "value": None,
            "raw": "2",
            "options": [*HEAT["options"], {"value": "4", "label": "Aus"}],
        },
    ]
    await entity.async_select_option("Party")
    write.assert_awaited_once_with(
        "pump.test",
        "test-pin",
        control_id="heat",
        value="2",
        page_id="page",
        label="Heizkreis",
    )
    assert entity.options == ["Automatik", "Party", "Aus"]
    assert entity.state == "Party"
    entity.async_write_ha_state.assert_called_once()
    fetch.return_value = [HEAT]
    await entity.async_select_option("Automatik")
    assert write.await_args.kwargs["control_id"] == "new"


async def test_unknown_option_does_not_send(heating):
    entity, _, write = heating
    with pytest.raises(HomeAssistantError, match="not available"):
        await entity.async_select_option("bogus")
    write.assert_not_awaited()


async def test_command_error_keeps_state(heating):
    entity, _, write = heating
    write.side_effect = select.ControlCommandError("rejected")
    with pytest.raises(HomeAssistantError, match="rejected"):
        await entity.async_select_option("Party")
    assert entity.state == "Automatik"
    entity.async_write_ha_state.assert_not_called()


async def test_failed_confirmation_reports_actual_mode(heating):
    entity, _, _ = heating
    with pytest.raises(HomeAssistantError, match="did not confirm"):
        await entity.async_select_option("Party")
    assert entity.state == "Automatik"


@pytest.mark.parametrize("failure", [OSError(), [WATER]])
async def test_missing_or_unreachable_controls_recover(heating, failure):
    entity, fetch, write = heating
    fetch.side_effect = [failure, [HEAT]]
    await entity.async_update()
    assert not entity.available
    assert entity.state is None
    with pytest.raises(HomeAssistantError, match="unavailable"):
        await entity.async_select_option("Party")
    write.assert_not_awaited()
    await entity.async_update()
    assert entity.available
    assert entity.state == "Automatik"


async def test_missing_device_at_setup(hass, entry, monkeypatch):
    monkeypatch.setattr(select, "fetch_controls", AsyncMock(side_effect=TimeoutError()))
    with pytest.raises(PlatformNotReady):
        await select.async_setup_entry(hass, entry, Mock())
