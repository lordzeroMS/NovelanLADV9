"""Read and update the heat pump over the Lux_WS protocol."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
from xml.parsers.expat import ExpatError

import websockets
import xmltodict
from websockets.exceptions import WebSocketException

from .const import DEFAULT_PIN

INFORMATION = ("Informationen", "Information")
SETTINGS = ("Einstellungen", "Settings")
SETPOINTS = {
    "Warmwasser-Soll",
    "Rückl.-Begr.",
    "Min. Rückl.Solltemp.",
    "Max.Warmwassertemp.",
}
RESPONSE_TIMEOUT = 5
READ_ERRORS = (OSError, WebSocketException, ValueError, ExpatError)


class ControlCommandError(Exception):
    """Raised when a control command could not be completed."""


def _normalize_label(raw) -> str:
    """Extract the first non-empty label from nested XML fragments."""
    if isinstance(raw, dict):
        raw = [raw.get(key) for key in ("#text", "@name", "name")]
    if isinstance(raw, list):
        for item in raw:
            if text := _normalize_label(item):
                return text
        return ""
    return "" if raw is None else str(raw).strip()


def determine_sensor_type(reading_name: str, reading_value) -> str:
    """Classify a reading even when the controller omits its value."""
    value = str(reading_value).strip()
    if "Temperaturen" in reading_name:
        if value.endswith("°C"):
            return "temperature"
        if value.endswith("K"):
            return "temperature.kelvin"
    elif "Eingänge" in reading_name:
        if value in ("Ein", "Aus"):
            return "binary_sensor"
        if value.endswith("bar"):
            return "pressure"
        if value.lower().endswith("l/h"):
            return "flow_rate"
    elif "Ausgänge" in reading_name:
        if value in ("Ein", "Aus"):
            return "binary_sensor"
        if value.endswith("V"):
            return "voltage"
        if value.endswith("%"):
            return "percentage"
        if value.upper().endswith("RPM"):
            return "speed"
    elif "Ablaufzeiten" in reading_name:
        return "duration"
    elif "Betriebsstunden" in reading_name:
        return "operating_hours"
    elif "Fehlerspeicher" in reading_name or "Abschaltungen" in reading_name:
        return "error_log"
    elif value.endswith("kWh") or "Wärmemenge" in reading_name:
        return "energy"
    elif "Leistung" in reading_name or value.endswith("kW"):
        return "power"
    elif "Anlagenstatus" in reading_name:
        return "system_status"
    return "Unknown"


def _nodes(raw):
    """xmltodict returns a dict for one item and a list for several."""
    if not isinstance(raw, list):
        raw = [raw]
    return [item for item in raw if isinstance(item, dict)]


def _find(parent, *names):
    for item in _nodes(parent.get("item")):
        if _normalize_label(item.get("name")) in names:
            return item
    return {}


def _operating_page(nav):
    return _find(_find(nav, *SETTINGS), "Betriebsart").get("@id")


async def _request(websocket, command, root):
    async with asyncio.timeout(RESPONSE_TIMEOUT):
        await websocket.send(command)
        parsed = xmltodict.parse(await websocket.recv())
    if root not in parsed or not isinstance(parsed[root], (dict, type(None))):
        raise ValueError(f"Expected {root} from heat pump")
    return parsed[root] or {}


@asynccontextmanager
async def _session(ip_address, pin):
    host = (
        f"[{ip_address}]"
        if ":" in ip_address and not ip_address.startswith("[")
        else ip_address
    )
    async with websockets.connect(
        f"ws://{host}:8214/",
        subprotocols=["Lux_WS"],
        open_timeout=5,
        ping_timeout=10,
        close_timeout=2,
        proxy=None,
    ) as websocket:
        navigation = await _request(websocket, f"LOGIN;{pin}", "Navigation")
        yield websocket, navigation


async def fetch_data(ip_address, pin=DEFAULT_PIN):
    """Fetch current readings keyed by group and name."""
    async with _session(ip_address, pin) as (ws, nav):
        page_id = _find(nav, *INFORMATION).get("@id")
        if not page_id:
            raise ValueError("Information page missing")
        content = await _request(ws, f"GET;{page_id}", "Content")

    readings = {}
    for group in _nodes(content.get("item")):
        group_name = _normalize_label(group.get("name"))
        for item in _nodes(group.get("item")):
            name = _normalize_label(item.get("name"))
            if group_name and name and "value" in item:
                readings[f"{group_name}_{name}"] = (
                    _normalize_label(item["value"]) or None
                )
    if not readings:
        raise ValueError("No readings on information page")
    readings["Time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return readings


async def fetch_controls(ip_address, pin=DEFAULT_PIN):
    """Read available operating modes and the current selection."""
    async with _session(ip_address, pin) as (ws, nav):
        page_id = _operating_page(nav)
        if not page_id:
            return []
        content = await _request(ws, f"GET;{page_id}", "Content")

    controls = []
    for item in _nodes(content.get("item")):
        name = _normalize_label(item.get("name"))
        if not name:
            continue
        options = []
        for option in _nodes(item.get("option")):
            label = _normalize_label(option.get("#text") or option.get("value"))
            if label and option.get("@value") is not None:
                options.append({"value": option["@value"], "label": label})
        controls.append(
            {
                "@id": item.get("@id"),
                "name": name,
                "value": _normalize_label(item.get("value")) or None,
                "raw": item.get("raw"),
                "options": options,
                "page_id": page_id,
            }
        )
    return controls


async def fetch_setpoints(ip_address, pin=DEFAULT_PIN):
    """Read known temperature setpoints, preferring the editable settings page."""
    results = {}

    def collect(node, parent_id):
        if isinstance(node, dict):
            label = _normalize_label(node.get("name"))
            if (
                label in SETPOINTS
                and node.get("@id")
                and ("value" in node or "option" in node)
            ):
                results.setdefault(
                    label,
                    {
                        "id": node["@id"],
                        "name": label,
                        "value": node.get("value"),
                        "raw": node.get("raw"),
                        "options": node.get("option"),
                        "page_id": parent_id,
                    },
                )
            for child in node.values():
                collect(child, node.get("@id") or parent_id)
        elif isinstance(node, list):
            for child in node:
                collect(child, parent_id)

    async with _session(ip_address, pin) as (ws, nav):
        for names in (SETTINGS, INFORMATION):
            if page_id := _find(nav, *names).get("@id"):
                collect(await _request(ws, f"GET;{page_id}", "Content"), page_id)
    return results


async def set_control(ip_address, pin, control_id, value, page_id=None, label=None):
    """Resolve session-dependent IDs before sending the write and save sequence."""
    try:
        async with _session(ip_address, pin) as (ws, nav):
            page_id = _operating_page(nav) or page_id
            content = {}
            if page_id:
                content = await _request(ws, f"GET;{page_id}", "Content")
            if label:
                # A cached ID may refer to a different control after reconnecting.
                control_id = _find(content, label).get("@id")
                if not control_id:
                    values = await _request(ws, "REFRESH", "values")
                    control_id = _find(values, label).get("@id")
            if not control_id:
                raise ControlCommandError("Missing control id for set_control")

            target = str(control_id).removeprefix("set_")
            response = None
            for command in (
                f"SET;set_{target};{value}",
                "REFRESH",
                "SAVE;1",
                "REFRESH",
                "REFRESH",
            ):
                if command == "SAVE;1":
                    response = None
                async with asyncio.timeout(RESPONSE_TIMEOUT):
                    await ws.send(command)
                # Some firmware versions do not acknowledge SET or SAVE.
                try:
                    reply = await asyncio.wait_for(ws.recv(), timeout=RESPONSE_TIMEOUT)
                except TimeoutError:
                    continue
                if command.startswith("SET;"):
                    await asyncio.sleep(0.05)
                if reply and command == "REFRESH":
                    response = reply
            if response is None:
                raise ControlCommandError("No response to control refresh")
            return response
    except READ_ERRORS as err:
        raise ControlCommandError(f"Could not update control: {err}") from err
