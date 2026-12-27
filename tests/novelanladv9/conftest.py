"""Use HA's real entry and entities, substituting only the platform manager."""

import inspect
from types import MappingProxyType
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.novelanladv9.const import DOMAIN


@pytest.fixture
async def hass(tmp_path, monkeypatch):
    instance = HomeAssistant(str(tmp_path))
    instance.config_entries = Mock(
        async_forward_entry_setups=AsyncMock(),
        async_unload_platforms=AsyncMock(return_value=True),
        async_reload=AsyncMock(),
    )
    instance.config_entries.async_entries.return_value = []
    from custom_components.novelanladv9 import sensor

    monkeypatch.setattr(sensor, "_registry_names", lambda *args: set())
    monkeypatch.setattr(sensor, "fetch_calculations", AsyncMock(return_value=()))
    return instance


@pytest.fixture
def entry():
    kwargs = {}
    parameters = inspect.signature(ConfigEntry).parameters
    if "discovery_keys" in parameters:
        kwargs["discovery_keys"] = MappingProxyType({})
    if "subentries_data" in parameters:
        kwargs["subentries_data"] = []
    return ConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        unique_id=None,
        title="Test heat pump",
        source="user",
        state=ConfigEntryState.SETUP_IN_PROGRESS,
        data={"ip_address": "old.test"},
        options={
            "ip_address": "pump.test",
            "pin": "test-pin",
            "transport": "websocket",
            "tcp_port": 8888,
        },
        **kwargs,
    )
