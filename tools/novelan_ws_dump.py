"""Dump the navigation tree of a Novelan LADV9 controller for debugging."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from collections import deque
from collections.abc import Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError

import websockets
import xmltodict
from websockets.exceptions import WebSocketException

LOGGER = logging.getLogger("novelan_ws_dump")


@dataclass(slots=True)
class QueueNode:
    path: tuple[str, ...]
    node_id: str


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Traverse the websocket navigation tree exposed by a Novelan LADV9 "
            "heat pump and emit a JSON report for offline inspection."
        )
    )
    parser.add_argument("--ip", required=True, help="Heat pump IP or hostname")
    parser.add_argument("--pin", default="999999", help="Service PIN")
    parser.add_argument(
        "--json-out",
        type=Path,
        default=Path("novelan_ws_dump.json"),
        help="File to store the collected report (defaults to novelan_ws_dump.json)",
    )
    parser.add_argument(
        "--max-nodes",
        type=int,
        default=25,
        help="Maximum number of GET requests to perform",
    )
    parser.add_argument(
        "--include-raw",
        action="store_true",
        help="Include the raw XML payload for each node in the report",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Seconds to wait for each node response",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="Maximum reconnect attempts per node",
    )
    parser.add_argument(
        "--max-failures",
        type=int,
        default=200,
        help="Abort after this many nodes are skipped due to repeated failures",
    )
    parser.add_argument(
        "--overview-only",
        action="store_true",
        help="Stop after collecting the first overview node",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable debug logging",
    )
    return parser


def _label(name):
    if isinstance(name, list):
        name = next((part for part in name if part), None)
    if isinstance(name, dict):
        name = name.get("#text") or name.get("@name")
    return str(name) if name else ""


def _enumerate_children(node: Any) -> Iterable[tuple[str, str]]:
    if isinstance(node, dict):
        name = _label(node.get("name"))
        node_id = node.get("@id")
        if name and node_id:
            yield name, node_id
        for value in node.values():
            yield from _enumerate_children(value)
    elif isinstance(node, list):
        for value in node:
            yield from _enumerate_children(value)


def _extract_entries(node: Any) -> list[dict[str, Any]]:
    res: list[dict[str, Any]] = []
    if isinstance(node, dict):
        name = _label(node.get("name"))
        value = node.get("value")
        options = node.get("option")
        if name and (value is not None or options is not None):
            entry: dict[str, Any] = {"name": name}
            if value is not None:
                entry["value"] = value
            if options is not None:
                entry["options"] = _simplify_options(options)
            res.append(entry)
        for child in node.values():
            res.extend(_extract_entries(child))
    elif isinstance(node, list):
        for child in node:
            res.extend(_extract_entries(child))
    return res


def _simplify_options(options: Any) -> list[str] | None:
    if isinstance(options, list):
        simplified: list[str] = []
        for opt in options:
            if isinstance(opt, dict):
                value = opt.get("@value", opt.get("value"))
                if value is not None:
                    simplified.append(str(value))
            else:
                simplified.append(str(opt))
        return simplified
    if isinstance(options, dict):
        value = options.get("@value", options.get("value"))
        return [str(value)] if value is not None else None
    if options is not None:
        return [str(options)]
    return None


@asynccontextmanager
async def _open_connection(args: argparse.Namespace):
    host = f"[{args.ip}]" if ":" in args.ip else args.ip
    async with websockets.connect(
        f"ws://{host}:8214/",
        subprotocols=["Lux_WS"],
        open_timeout=5,
        ping_timeout=10,
        close_timeout=2,
        proxy=None,
    ) as websocket:
        async with asyncio.timeout(args.timeout):
            await websocket.send(f"LOGIN;{args.pin}")
            parsed = xmltodict.parse(await websocket.recv())
        if "Navigation" not in parsed or not isinstance(
            parsed["Navigation"], (dict, type(None))
        ):
            raise ValueError("Missing navigation response")
        yield websocket, parsed["Navigation"] or {}


async def collect_report(args: argparse.Namespace) -> dict[str, Any]:
    report = []
    skipped = []
    seen = set()
    queue = deque()
    async with AsyncExitStack() as stack:
        websocket, navigation = await stack.enter_async_context(_open_connection(args))
        items = navigation.get("item")
        for item in items if isinstance(items, list) else [items]:
            if isinstance(item, dict) and item.get("@id"):
                name = _label(item.get("name")) or "<unnamed>"
                queue.append(QueueNode((name,), item["@id"]))

        while queue and len(report) < args.max_nodes:
            node = queue.popleft()
            if node.node_id in seen:
                continue
            seen.add(node.node_id)
            path = " / ".join(node.path)
            for _ in range(args.retries + 1):
                try:
                    if websocket is None:
                        websocket, _ = await stack.enter_async_context(
                            _open_connection(args)
                        )
                    async with asyncio.timeout(args.timeout):
                        await websocket.send(f"GET;{node.node_id}")
                        payload = await websocket.recv()
                    node_dict = xmltodict.parse(payload)
                    break
                except (WebSocketException, OSError, ExpatError, ValueError) as err:
                    LOGGER.warning("Could not fetch %s: %s", node.node_id, err)
                    await stack.aclose()
                    websocket = None
            else:
                skipped.append(
                    {"path": path, "id": node.node_id, "attempts": args.retries + 1}
                )
                if args.overview_only or (
                    args.max_failures and len(skipped) >= args.max_failures
                ):
                    break
                continue

            entries = _extract_entries(node_dict)
            report_entry = {
                "path": path,
                "id": node.node_id,
                "entry_count": len(entries),
                "entries": entries if args.overview_only else entries[:20],
            }
            if args.include_raw:
                report_entry["raw_xml"] = (
                    payload.decode() if isinstance(payload, bytes) else payload
                )
            else:
                report_entry["raw_length"] = len(payload)
            report.append(report_entry)

            if args.overview_only:
                break
            for child_name, child_id in _enumerate_children(node_dict):
                if child_id not in seen:
                    queue.append(QueueNode((*node.path, child_name), child_id))

    return {"nodes": report, "skipped": skipped}


def main() -> None:
    args = build_parser().parse_args()
    if (
        args.retries < 0
        or args.max_nodes < 1
        or args.timeout <= 0
        or args.max_failures < 0
    ):
        raise SystemExit("Invalid traversal limits")
    # WebSocket debug logs include the LOGIN frame and its PIN.
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    LOGGER.setLevel(logging.DEBUG if args.verbose else logging.INFO)

    try:
        result = asyncio.run(collect_report(args))
    except KeyboardInterrupt:
        LOGGER.warning("Interrupted by user")
        raise SystemExit(130) from None
    except (WebSocketException, OSError, ValueError, ExpatError) as err:
        LOGGER.error("Failed to collect report: %s", err)
        raise SystemExit(1) from err

    args.json_out.write_text(json.dumps(result, indent=2, sort_keys=True))
    LOGGER.info(
        "Stored %d nodes (skipped %d) in %s",
        len(result.get("nodes", [])),
        len(result.get("skipped", [])),
        args.json_out,
    )


if __name__ == "__main__":
    main()
