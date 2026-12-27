import json
import sys
from unittest.mock import AsyncMock, MagicMock, Mock, call

import pytest
from websockets.exceptions import ConnectionClosedError

from tools import novelan_ws_dump as dump

NAV = '<Navigation><item id="a"><name>Main</name></item></Navigation>'
MULTIPLE = """<Navigation>
    <item id="a"><name>A</name></item><item id="b"/><item/>
</Navigation>"""
CONTENT = """<Content>
    <item id="a"><name>Back</name></item>
    <item id="b"><name/><name>Sub</name><value>1</value>
        <option value="0">Off</option><option value="1">On</option>
    </item>
    <item id="b"><name>Duplicate</name></item>
</Content>"""


@pytest.fixture
def sockets(monkeypatch):
    def install(*sessions):
        contexts = []
        for responses in sessions:
            context = MagicMock()
            context.__aenter__.return_value = AsyncMock()
            context.__aenter__.return_value.recv.side_effect = responses
            contexts.append(context)
        monkeypatch.setattr(dump.websockets, "connect", Mock(side_effect=contexts))
        return contexts

    return install


def args(*extra):
    return dump.build_parser().parse_args(["--ip", "pump.test", *extra])


async def test_traversal_handles_cycles_duplicates_and_labels(sockets):
    sub = '<Content><item><name name="Mode"/><option value="0"/></item></Content>'
    (context,) = sockets([NAV, CONTENT, sub])
    result = await dump.collect_report(args())
    assert result["skipped"] == []
    root, child = result["nodes"]
    assert root["raw_length"] == len(CONTENT)
    assert root["entries"] == [{"name": "Sub", "value": "1", "options": ["0", "1"]}]
    assert child["path"] == "Main / Sub"
    assert child["entries"] == [{"name": "Mode", "options": ["0"]}]
    assert context.__aenter__.return_value.send.await_args_list[1:] == [
        call("GET;a"),
        call("GET;b"),
    ]
    context.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ([{"@value": 0}, {"value": "1"}, "2", {}], ["0", "1", "2"]),
        (None, None),
        ({}, None),
        ("only", ["only"]),
    ],
)
def test_option_variants(options, expected):
    assert dump._simplify_options(options) == expected


async def test_reconnect_after_closure(sockets):
    first, second = sockets(
        [NAV, ConnectionClosedError(None, None)], [NAV, CONTENT.encode()]
    )
    report = await dump.collect_report(
        args("--retries", "1", "--include-raw", "--overview-only")
    )
    assert report["nodes"][0]["raw_xml"] == CONTENT
    assert report["skipped"] == []
    for context in (first, second):
        context.__aexit__.assert_awaited_once()
        assert context.__aenter__.return_value.send.await_args_list[-1] == call("GET;a")


@pytest.mark.parametrize("limit", ["--overview-only", "--max-failures"])
async def test_skip_at_limit_does_not_reconnect(sockets, limit):
    sockets([MULTIPLE, TimeoutError()])
    extra = [limit, "1"] if limit == "--max-failures" else [limit]
    result = await dump.collect_report(args("--retries", "0", *extra))
    assert result == {"nodes": [], "skipped": [{"path": "A", "id": "a", "attempts": 1}]}
    assert dump.websockets.connect.call_count == 1


async def test_continue_after_bad_page_with_new_connection(sockets):
    sockets([MULTIPLE, "bad xml"], [NAV, "<Content/>"])
    result = await dump.collect_report(args("--retries", "0"))
    assert result["skipped"][0]["id"] == "a"
    assert result["nodes"][0]["path"] == "<unnamed>"


async def test_overview_keeps_all_entries(sockets):
    page = (
        "<Content>" + "<item><name>X</name><value>1</value></item>" * 25 + "</Content>"
    )
    sockets([NAV, page], [NAV, page])
    normal = await dump.collect_report(args())
    full = await dump.collect_report(args("--overview-only"))
    assert normal["nodes"][0]["entry_count"] == 25
    assert len(normal["nodes"][0]["entries"]) == 20
    assert len(full["nodes"][0]["entries"]) == 25


def test_cli_writes_dump(tmp_path, monkeypatch, sockets):
    out = tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["dump", "--ip", "pump.test", "--json-out", str(out), "--max-nodes", "1"],
    )
    sockets([NAV, CONTENT])
    dump.main()
    assert [node["id"] for node in json.loads(out.read_text())["nodes"]] == ["a"]


@pytest.mark.parametrize("response", ["<Error/>", "<Navigation>invalid</Navigation>"])
def test_cli_failed_login_closes_socket(monkeypatch, sockets, response):
    monkeypatch.setattr(sys, "argv", ["dump", "--ip", "pump.test"])
    (context,) = sockets([response])
    with pytest.raises(SystemExit) as exc:
        dump.main()
    assert exc.value.code == 1
    context.__aexit__.assert_awaited_once()


def test_cli_interrupt_and_invalid_limits(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["dump", "--ip", "pump.test"])
    monkeypatch.setattr(dump, "collect_report", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(SystemExit) as exc:
        dump.main()
    assert exc.value.code == 130
    monkeypatch.setattr(sys, "argv", ["dump", "--ip", "pump.test", "--retries", "-1"])
    with pytest.raises(SystemExit, match="Invalid traversal limits"):
        dump.main()
