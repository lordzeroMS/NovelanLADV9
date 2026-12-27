"""Drive full Lux_WS sessions with scripted responses and real XML parsing."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock, call
from xml.parsers.expat import ExpatError

import pytest
from websockets.exceptions import ConnectionClosedError

from custom_components.novelanladv9 import reading_data as rd

NAV = """<Navigation>
    <item id="info"><name>Informationen</name></item>
    <item id="settings"><name>Settings</name>
        <item id="mode"><name>Betriebsart</name></item>
    </item>
</Navigation>"""
MODES = """<Content>
    <item id="heat"><name>Heizkreis</name><value>Automatik</value><raw>0</raw>
        <option value="0">Automatik</option>
        <option value="2"><value>Party</value></option>
        <option>invalid</option><option value="4"/>
    </item>
    <item id="water"><name>Warmwasser</name><value>Aus</value>
        <option value="4">Aus</option>
    </item>
    <item id="skip"/><item>invalid</item>
</Content>"""


@pytest.fixture
def session(monkeypatch):
    def script(*responses):
        ws = AsyncMock()
        ws.recv.side_effect = responses
        context = MagicMock()
        context.__aenter__.return_value = ws
        connect = Mock(return_value=context)
        monkeypatch.setattr(rd.websockets, "connect", connect)
        return ws, connect

    return script


async def test_readings(session):
    xml = """<Content>
      <item><name>Temperaturen</name>
        <item><name> Außen </name><value unit="temp">-3,0 °C</value></item>
        <item><name>Vorlauf</name><value/></item>
        <item><name/><value>skip</value></item>
        <item><name>skip</name></item><item>malformed</item>
      </item>
      <item><name name="Eingänge"/>
        <item><name/><name>HD</name><value>4 bar</value></item>
      </item>
      <item><name/><name/></item>
    </Content>"""
    ws, connect = session(NAV, xml)
    data = await rd.fetch_data("pump.test", "demo")
    assert data.pop("Time")
    assert data == {
        "Temperaturen_Außen": "-3,0 °C",
        "Temperaturen_Vorlauf": None,
        "Eingänge_HD": "4 bar",
    }
    connect.assert_called_once_with(
        "ws://pump.test:8214/",
        subprotocols=["Lux_WS"],
        open_timeout=5,
        ping_timeout=10,
        close_timeout=2,
        proxy=None,
    )
    assert ws.send.await_args_list == [call("LOGIN;demo"), call("GET;info")]
    connect.return_value.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("messages", "error"),
    [
        (["<Navigation/>"], ValueError),
        (["<Error>Invalid login</Error>"], ValueError),
        (["<Navigation>failure</Navigation>"], ValueError),
        ([NAV, "<Content/>"], ValueError),
        ([NAV, "invalid xml"], ExpatError),
        ([NAV, ConnectionClosedError(None, None)], ConnectionClosedError),
    ],
)
async def test_invalid_or_missing_readings_close_connection(session, messages, error):
    _, connect = session(*messages)
    with pytest.raises(error):
        await rd.fetch_data("pump.test")
    connect.return_value.__aexit__.assert_awaited_once()


async def test_silent_pump_times_out(session, monkeypatch):
    ws, connect = session()
    ws.recv.side_effect = asyncio.Event().wait
    monkeypatch.setattr(rd, "RESPONSE_TIMEOUT", 0.01)
    with pytest.raises(TimeoutError):
        await rd.fetch_data("pump.test")
    connect.return_value.__aexit__.assert_awaited_once()


async def test_controls(session):
    ws, connect = session(NAV, MODES)
    controls = await rd.fetch_controls("2001:db8::1")
    assert connect.call_args.args[0] == "ws://[2001:db8::1]:8214/"
    assert ws.send.await_args_list[-1] == call("GET;mode")
    heating, water = controls
    assert heating == {
        "name": "Heizkreis",
        "value": "Automatik",
        "raw": "0",
        "page_id": "mode",
        "@id": "heat",
        "options": [
            {"value": "0", "label": "Automatik"},
            {"value": "2", "label": "Party"},
        ],
    }
    assert water["options"] == [{"value": "4", "label": "Aus"}]


async def test_missing_optional_pages(session):
    nav = "<Navigation><item><name>Other</name></item></Navigation>"
    session(nav)
    assert await rd.fetch_controls("pump.test") == []
    session(nav)
    assert await rd.fetch_setpoints("pump.test") == {}


async def test_nested_setpoints_prefer_settings(session):
    settings = """<Content><item id="temperatures">
      <item id="a"><name>Warmwasser-Soll</name><value>45 °C</value><raw>450</raw></item>
      <item id="b"><name>Other</name><value>0</value></item>
    </item></Content>"""
    info = """<Content>
      <item id="c"><name>Warmwasser-Soll</name><value>40 °C</value></item>
      <item id="d"><name>Rückl.-Begr.</name><option value="1">One</option></item>
    </Content>"""
    ws, _ = session(NAV, settings, info)
    points = await rd.fetch_setpoints("pump.test")
    assert set(points) == {"Warmwasser-Soll", "Rückl.-Begr."}
    assert points["Warmwasser-Soll"] == {
        "id": "a",
        "name": "Warmwasser-Soll",
        "value": "45 °C",
        "raw": "450",
        "page_id": "temperatures",
        "options": None,
    }
    assert points["Rückl.-Begr."]["page_id"] == "info"
    assert ws.send.await_args_list[1:] == [call("GET;settings"), call("GET;info")]


async def test_write_uses_new_session_ids_and_saves(session):
    ws, _ = session(NAV, MODES, "ok", "before", "ok", "after", "final")
    result = await rd.set_control(
        "pump.test", "demo", "stale", "2", "old-page", "Heizkreis"
    )
    assert result == "final"
    assert ws.send.await_args_list == [
        call(command)
        for command in [
            "LOGIN;demo",
            "GET;mode",
            "SET;set_heat;2",
            "REFRESH",
            "SAVE;1",
            "REFRESH",
            "REFRESH",
        ]
    ]


async def test_refresh_lookup_and_optional_acknowledgements(session):
    lookup = '<values><item id="set_abc"><name>Heizkreis</name></item></values>'
    ws, _ = session(
        "<Navigation/>",
        "<Content/>",
        lookup,
        TimeoutError(),
        "before",
        TimeoutError(),
        "saved",
        TimeoutError(),
    )
    assert (
        await rd.set_control("pump.test", "demo", None, 2, "fallback", "Heizkreis")
        == "saved"
    )
    assert ws.send.await_args_list[1:4] == [
        call("GET;fallback"),
        call("REFRESH"),
        call("SET;set_abc;2"),
    ]


async def test_missing_target_never_writes_to_stale_id(session):
    ws, _ = session(NAV, MODES, "<values/>")
    with pytest.raises(rd.ControlCommandError, match="Missing control id"):
        await rd.set_control("pump.test", "demo", "stale", "0", label="Unknown")
    assert ws.send.await_args_list == [
        call("LOGIN;demo"),
        call("GET;mode"),
        call("REFRESH"),
    ]


@pytest.mark.parametrize(
    "responses",
    [
        [ConnectionClosedError(None, None)],
        [NAV, "invalid xml"],
        [NAV, MODES, ConnectionClosedError(None, None)],
        [
            "<Navigation/>",
            "accepted",
            "before",
            "saved",
            TimeoutError(),
            TimeoutError(),
        ],
        [OSError("offline")],
    ],
)
async def test_no_false_success_on_write_failure(session, responses):
    session(*responses)
    with pytest.raises(rd.ControlCommandError):
        await rd.set_control("pump.test", "demo", "heat", 2)


async def test_stalled_write_aborts_before_save(session, monkeypatch):
    ws, _ = session(NAV, MODES)
    monkeypatch.setattr(rd, "RESPONSE_TIMEOUT", 0.02)

    async def send(command):
        if command.startswith("SET;"):
            await asyncio.Event().wait()

    ws.send.side_effect = send
    with pytest.raises(rd.ControlCommandError) as failure:
        await rd.set_control("pump.test", "demo", "heat", 2, label="Heizkreis")
    assert isinstance(failure.value.__cause__, TimeoutError)
    assert ws.send.await_args_list[-1] == call("SET;set_heat;2")
