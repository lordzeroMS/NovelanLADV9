"""CLI tests use fake controller calls and temporary files only."""

import ast
import json
import logging
import runpy
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from tools import novelan_control_test as control
from tools import novelan_probe as probe
from tools import novelan_select_poll as poll

HEAT = {
    "name": "Heizkreis",
    "value": "Automatik",
    "raw": "0",
    "@id": "heat",
    "options": [{"value": "2", "label": "Party"}],
    "page_id": "page",
}
UPDATED = {**HEAT, "raw": "2", "value": "Party"}


@pytest.mark.parametrize(
    "filename",
    [
        "novelan_probe",
        "novelan_control_test",
        "novelan_select_poll",
        "novelan_ws_dump",
        "parse_demo_dta",
    ],
)
def test_command_help(filename, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [filename, "--help"])
    source = Path(__file__).parents[2] / "tools" / f"{filename}.py"
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(source), run_name="__main__")
    assert exc.value.code == 0
    assert "--help" in capsys.readouterr().out


@pytest.fixture
def diagnostic(monkeypatch):
    for name, result in [
        ("fetch_controls", [HEAT]),
        ("fetch_setpoints", {"Warmwasser-Soll": {"id": "a", "value": "40 °C"}}),
        (
            "fetch_data",
            {"Temperaturen_Rücklauf": "30 °C", **{str(i): i for i in range(10)}},
        ),
    ]:
        monkeypatch.setattr(probe, name, AsyncMock(return_value=result))


def test_probe_summary_and_json(tmp_path, diagnostic, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    out = tmp_path / "report.json"
    monkeypatch.setattr(
        sys, "argv", ["probe", "--ip", "pump.test", "--json-out", str(out), "--verbose"]
    )
    probe.main()
    data = json.loads(out.read_text())
    assert data["readings"]["Temperaturen_Rücklauf"] == "30 °C"
    assert data["controls"] == [HEAT]
    assert data["setpoints"]["Warmwasser-Soll"]["id"] == "a"
    assert data["failures"] is None
    assert "1 additional readings omitted" in caplog.text
    assert "completed successfully" in caplog.text


def test_probe_only_controls(diagnostic, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(
        sys, "argv", ["probe", "--ip", "pump.test", "--sections", "controls"]
    )
    probe.fetch_controls.return_value = {"heat": HEAT}
    probe.main()
    probe.fetch_data.assert_not_awaited()
    probe.fetch_setpoints.assert_not_awaited()
    assert "Keys available" in caplog.text
    probe.print_summary(probe.ProbeResult(readings={}, controls="invalid"))
    assert "Controls type" in caplog.text


async def test_probe_collects_failures_independently(diagnostic, caplog):
    probe.fetch_data.side_effect = TimeoutError("no response")
    probe.fetch_setpoints.side_effect = OSError("offline")
    probe.fetch_controls.side_effect = probe.ControlCommandError("denied")
    args = probe.build_arg_parser().parse_args(["--ip", "pump.test"])
    result = await probe.run_probe(args)
    assert result.failures == [
        "readings: no response",
        "setpoints: offline",
        "controls rejected: denied",
    ]
    probe.print_summary(result)
    assert "Failures:" in caplog.text
    probe.fetch_controls.side_effect = OSError("unreachable")
    args.sections = "controls"
    assert (await probe.run_probe(args)).failures == ["controls: unreachable"]
    args.sections = "readings"
    assert (await probe.run_probe(args)).failures == ["readings: no response"]


def test_probe_interrupted(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["probe", "--ip", "pump.test"])
    monkeypatch.setattr(probe, "run_probe", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(SystemExit) as exc:
        probe.main()
    assert exc.value.code == 130


@pytest.fixture
def controller(monkeypatch):
    fetch = AsyncMock(side_effect=[[HEAT], [UPDATED]])
    write = AsyncMock(return_value="ok")
    monkeypatch.setattr(control, "fetch_controls", fetch)
    monkeypatch.setattr(control, "set_control", write)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "control",
            "--ip",
            "pump.test",
            "--pin",
            "demo",
            "--control",
            "Heizkreis",
            "--value",
            "2",
            "--sleep",
            "0.001",
        ],
    )
    return fetch, write


def test_control_command(controller, caplog):
    caplog.set_level(logging.DEBUG)
    fetch, write = controller
    control.main()
    write.assert_awaited_once_with(
        "pump.test",
        "demo",
        control_id="heat",
        value="2",
        page_id="page",
        label="Heizkreis",
    )
    assert fetch.await_count == 2
    assert "Updated state: raw=2 value=Party" in caplog.text


async def test_legacy_control_format(controller):
    fetch, write = controller
    fetch.side_effect = [{"Heizkreis": HEAT}, {"Heizkreis": {"raw": "2"}}]
    write.return_value = None
    await control._set_mode("pump.test", "demo", "Heizkreis", "2", 0)
    write.assert_awaited_once()


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ([], "not found"),
        ([{"name": "Heizkreis", "options": []}], "Unknown option"),
        (OSError("offline"), "Could not read controls"),
    ],
)
def test_control_invalid_selection_never_writes(controller, payload, message):
    fetch, write = controller
    fetch.side_effect = [payload]
    with pytest.raises(SystemExit, match=message):
        control.main()
    write.assert_not_awaited()


async def test_unexpected_payload(controller):
    fetch, write = controller
    fetch.side_effect = [42]
    with pytest.raises(TypeError, match="Unexpected controls"):
        await control._set_mode("pump.test", "demo", "Heizkreis", "2", 0)
    write.assert_not_awaited()


@pytest.mark.parametrize(
    ("refreshed", "message"), [([], "missing"), ([HEAT], "did not confirm")]
)
def test_control_missing_confirmation(controller, refreshed, message):
    fetch, _ = controller
    fetch.side_effect = [[HEAT], refreshed]
    with pytest.raises(SystemExit, match=message):
        control.main()


def test_control_rejected(controller):
    _, write = controller
    write.side_effect = control.ControlCommandError("offline")
    with pytest.raises(SystemExit, match="Failed to set control"):
        control.main()


async def test_poll_output_and_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["poll", "--ip", "pump.test"])
    monkeypatch.setattr(
        poll, "fetch_controls", AsyncMock(side_effect=[[HEAT], TimeoutError()])
    )
    await poll.main()
    (result,) = ast.literal_eval(capsys.readouterr().out)
    assert result["values_id"] == "heat"
    assert result["navigation_id"] == "page"
    assert result["options"] == HEAT["options"]
    with pytest.raises(SystemExit, match="Could not read controls"):
        await poll.main()


async def test_controller_returns_option_code_instead_of_label(controller):
    fetch, write = controller
    fetch.side_effect = [[HEAT], [{"name": "Heizkreis", "value": "2"}]]
    await control._set_mode("pump.test", "demo", "Heizkreis", "2", 0)
    write.assert_awaited_once()
