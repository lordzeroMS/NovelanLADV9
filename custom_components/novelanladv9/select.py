from __future__ import annotations

import asyncio
from dataclasses import dataclass

from homeassistant.components.select import SelectEntity
from homeassistant.exceptions import HomeAssistantError, PlatformNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory

from . import connection_options, connection_settings
from .const import DOMAIN, TRANSPORT_TCP
from .reading_data import READ_ERRORS, ControlCommandError, fetch_controls, set_control
from .tcp import TCP_ERRORS, fetch_parameters, set_parameter

TCP_MODES = ["Automatik", "Zus. Wärmeerz", "Party", "Ferien", "Aus"]
TCP_MODES_EN = ["Automatic", "Second heat source", "Party", "Holiday", "Off"]
MODE_PARAMETERS = {
    "heizkreis": 3,
    "heizung": 3,
    "heating": 3,
    "heating circuit": 3,
    "warmwasser": 4,
    "hot water": 4,
    "domestic hot water": 4,
}
CONTROL_TIMEOUT = 10
# Firmware may skip both SET and SAVE acknowledgements.
WRITE_TIMEOUT = 35
CONTROL_ERRORS = (*TCP_ERRORS, ControlCommandError)


@dataclass(slots=True)
class ControlMeta:
    name: str
    options: list[tuple[str, str]]
    values_id: str | None = None
    navigation_id: str | None = None

    @classmethod
    def from_control(cls, control):
        options = control.get("options") or control.get("option") or []
        if isinstance(options, dict):
            options = [options]
        labels = []
        for option in options:
            if not isinstance(option, dict):
                continue
            value = option.get("value", option.get("@value"))
            label = option.get("label") or option.get("#text")
            if value is not None and label:
                labels.append((str(value), label))
        return cls(
            name=control.get("name"),
            options=labels,
            values_id=control.get("values_id") or control.get("@id"),
            navigation_id=control.get("page_id") or control.get("navigation_id"),
        )

    def selected_label(self, control):
        current = control.get("value")
        for value, label in self.options:
            if current == label or str(current) == value:
                return label
        return dict(self.options).get(str(control.get("raw")))


async def _fetch_websocket_controls(ip: str, pin: str) -> list:
    return await asyncio.wait_for(fetch_controls(ip, pin), CONTROL_TIMEOUT)


async def async_setup_entry(hass, config_entry, async_add_entities):
    ip, pin = connection_settings(config_entry)
    transport, tcp_port = connection_options(config_entry)

    parameters = ()
    if transport == TRANSPORT_TCP:
        try:
            parameters = await fetch_parameters(ip, tcp_port)
        except TCP_ERRORS:
            pass

    try:
        controls = await _fetch_websocket_controls(ip, pin)
    except READ_ERRORS as error:
        if not parameters:
            raise PlatformNotReady("Could not read the heat pump controls") from error
        controls = []

    entities = []
    registered_parameters = set()
    for control in controls:
        if not control.get("name"):
            continue
        meta = ControlMeta.from_control(control)
        if not meta.options or not meta.values_id:
            continue
        parameter = None
        if transport == TRANSPORT_TCP:
            parameter = MODE_PARAMETERS.get(meta.name.strip().casefold())
        current = meta.selected_label(control)
        if parameter is not None:
            registered_parameters.add(parameter)
            if parameter < len(parameters) and 0 <= parameters[parameter] < len(
                TCP_MODES
            ):
                current = str(parameters[parameter])
        entities.append(
            NovelanLADV9SelectEntity(ip, pin, tcp_port, meta, current, parameter)
        )

    if not parameters:
        async_add_entities(entities)
        return

    registry = er.async_entries_for_config_entry(
        er.async_get(hass), config_entry.entry_id
    )
    for name in ("Heizkreis", "Warmwasser"):
        parameter = MODE_PARAMETERS[name.casefold()]
        if parameter in registered_parameters or parameter >= len(parameters):
            continue
        if not 0 <= parameters[parameter] < len(TCP_MODES):
            continue
        for entity in registry:
            if (
                entity.domain == "select"
                and entity.platform == DOMAIN
                and entity.original_name
                and MODE_PARAMETERS.get(entity.original_name.strip().casefold())
                == parameter
            ):
                name = entity.original_name
                break
        modes = (
            TCP_MODES
            if name.strip().casefold() in ("heizkreis", "heizung", "warmwasser")
            else TCP_MODES_EN
        )
        meta = ControlMeta(
            name, [(str(code), label) for code, label in enumerate(modes)]
        )
        entities.append(
            NovelanLADV9SelectEntity(
                ip, pin, tcp_port, meta, str(parameters[parameter]), parameter
            )
        )

    async_add_entities(entities)


class NovelanLADV9SelectEntity(SelectEntity):
    def __init__(
        self,
        ip: str,
        pin: str,
        tcp_port: int,
        meta: ControlMeta,
        current_value: str | None,
        tcp_parameter: int | None,
    ) -> None:
        self._ip = ip
        self._pin = pin
        self._tcp_port = tcp_port
        self._tcp_parameter = tcp_parameter
        self._meta = meta
        self._value = self._label_for_value(current_value)
        self._write_lock = asyncio.Lock()

        self._attr_name = meta.name
        self._attr_options = [label for _, label in meta.options]
        ip_id = ip.replace(".", "_")
        slug = meta.name.lower().replace(" ", "_")
        self._attr_unique_id = f"{DOMAIN}_{ip_id}_{slug}"
        self._attr_entity_category = EntityCategory.CONFIG
        self._attr_device_info = {
            "identifiers": {(DOMAIN, ip)},
            "name": f"Novelan LADV9 ({ip})",
            "manufacturer": "Novelan",
            "model": "LADV9",
        }

    def _label_for_value(self, value: str | None) -> str | None:
        return next(
            (
                label
                for code, label in self._meta.options
                if code == value or label == value
            ),
            None,
        )

    @property
    def current_option(self) -> str | None:
        return self._value

    async def _read_tcp_mode(self) -> int | None:
        if self._tcp_parameter is None:
            return None
        try:
            parameters = await fetch_parameters(self._ip, self._tcp_port)
        except TCP_ERRORS:
            return None
        if self._tcp_parameter < len(parameters) and 0 <= parameters[
            self._tcp_parameter
        ] < len(TCP_MODES):
            return parameters[self._tcp_parameter]
        return None

    async def async_select_option(self, option: str) -> None:
        value = next(
            (code for code, label in self._meta.options if label == option), None
        )
        if value is None:
            raise HomeAssistantError(
                f"Option {option!r} not available for {self._attr_name}"
            )

        async with self._write_lock:
            if not self.available:
                raise HomeAssistantError(f"Control {self._attr_name} is unavailable")
            try:
                if (
                    self._tcp_parameter is not None
                    and value in ("0", "1", "2", "3", "4")
                    and await self._read_tcp_mode() is not None
                ):
                    await set_parameter(
                        self._ip, self._tcp_port, self._tcp_parameter, int(value)
                    )
                    self._value = option
                elif self._meta.values_id is not None:
                    await asyncio.wait_for(
                        set_control(
                            self._ip,
                            self._pin,
                            control_id=self._meta.values_id,
                            value=value,
                            page_id=self._meta.navigation_id,
                            label=self._meta.name,
                        ),
                        WRITE_TIMEOUT,
                    )
                    await self._refresh_websocket()
                else:
                    raise HomeAssistantError(
                        f"No reachable control for {self._attr_name}"
                    )
            except CONTROL_ERRORS as error:
                raise HomeAssistantError(
                    f"Could not set {self._attr_name} to {option}: {error}"
                ) from error

            self.async_write_ha_state()
            if self.current_option != option:
                raise HomeAssistantError(
                    f"Controller did not confirm {option} for {self._attr_name}"
                )

    async def async_update(self) -> None:
        async with self._write_lock:
            mode = await self._read_tcp_mode()
            if mode is not None:
                self._value = self._label_for_value(str(mode))
                self._attr_available = self._value is not None
                return

            await self._refresh_websocket()

    async def _refresh_websocket(self) -> None:
        try:
            controls = await _fetch_websocket_controls(self._ip, self._pin)
        except READ_ERRORS:
            controls = []
        for control in controls:
            if control.get("name") != self._meta.name:
                continue
            self._meta = ControlMeta.from_control(control)
            self._attr_options = [label for _, label in self._meta.options]
            self._value = self._meta.selected_label(control)
            self._attr_available = self._value is not None
            return
        self._attr_available = False
        self._value = None
