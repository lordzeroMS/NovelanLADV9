import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import connection_options
from .const import (
    CONF_IP_ADDRESS,
    CONF_PIN,
    CONF_TCP_PORT,
    CONF_TRANSPORT,
    DEFAULT_PIN,
    DEFAULT_TCP_PORT,
    DOMAIN,
    TRANSPORT_TCP,
    TRANSPORT_WEBSOCKET,
)


def _connection_schema(transport: str, port: int) -> dict:
    return {
        vol.Required(CONF_TRANSPORT, default=transport): selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[TRANSPORT_TCP, TRANSPORT_WEBSOCKET],
                translation_key="transport",
                mode=selector.SelectSelectorMode.DROPDOWN,
            )
        ),
        vol.Required(CONF_TCP_PORT, default=port): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
    }


class NovelanLADV9ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NovelanLADV9OptionsFlow(config_entry)

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(
                title=f"Novelan LADV9 ({user_input[CONF_IP_ADDRESS]})",
                data=user_input,
            )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required(CONF_IP_ADDRESS): str,
                vol.Required(CONF_PIN, default=DEFAULT_PIN): str,
                **_connection_schema(TRANSPORT_TCP, DEFAULT_TCP_PORT),
            }),
        )


class NovelanLADV9OptionsFlow(config_entries.OptionsFlow):
    def __init__(self, entry: config_entries.ConfigEntry) -> None:
        self._entry = entry

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={**self._entry.options, **user_input})

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(_connection_schema(*connection_options(self._entry))),
        )
