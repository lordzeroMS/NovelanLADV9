"""Configure the heat pump connection."""

import re
from ipaddress import ip_address

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import connection_options, connection_settings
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
        vol.Required(CONF_TCP_PORT, default=port): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=65535)
        ),
    }


def _schema(
    ip=vol.UNDEFINED, pin=DEFAULT_PIN, transport=TRANSPORT_TCP, port=DEFAULT_TCP_PORT
):
    return vol.Schema(
        {
            vol.Required(CONF_IP_ADDRESS, default=ip): str,
            vol.Required(CONF_PIN, default=pin): TextSelector(
                TextSelectorConfig(type=TextSelectorType.PASSWORD)
            ),
            **_connection_schema(transport, port),
        }
    )


def _validate(hass, data, current_entry=None):
    """Validate form input without connecting to or changing the controller."""
    host = data[CONF_IP_ADDRESS].strip()
    try:
        host = str(ip_address(host))
    except ValueError:
        if not re.fullmatch(r"[\w.-]+", host) or re.fullmatch(r"[\d.]+", host):
            return {CONF_IP_ADDRESS: "invalid_host"}
    data[CONF_IP_ADDRESS] = host
    if not data[CONF_PIN].strip() or ";" in data[CONF_PIN]:
        return {CONF_PIN: "invalid_pin"}
    if any(
        entry is not current_entry
        and connection_settings(entry)[0].casefold() == host.casefold()
        for entry in hass.config_entries.async_entries(DOMAIN)
    ):
        return {CONF_IP_ADDRESS: "already_configured"}
    return {}


class NovelanLADV9ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return NovelanLADV9OptionsFlow(config_entry)

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = _validate(self.hass, user_input)
            if not errors:
                return self.async_create_entry(
                    title=f"Novelan LADV9 ({user_input[CONF_IP_ADDRESS]})",
                    data=user_input,
                )
        return self.async_show_form(
            step_id="user", data_schema=_schema(), errors=errors
        )


class NovelanLADV9OptionsFlow(config_entries.OptionsFlow):
    def __init__(self, entry):
        self._entry = entry

    async def async_step_init(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = _validate(self.hass, user_input, self._entry)
            if not errors:
                return self.async_create_entry(
                    title="", data={**self._entry.options, **user_input}
                )
        return self.async_show_form(
            step_id="init",
            data_schema=_schema(
                *connection_settings(self._entry), *connection_options(self._entry)
            ),
            errors=errors,
        )
