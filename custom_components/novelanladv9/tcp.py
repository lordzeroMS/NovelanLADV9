"""Local Luxtronik TCP transport."""

import asyncio
import struct
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

READ_PARAMETERS = 3003
READ_CALCULATIONS = 3004
WRITE_PARAMETER = 3002
MAX_VALUES = 16384
IO_TIMEOUT = 5


class TcpProtocolError(Exception):
    """The controller returned an unexpected TCP response."""


TCP_ERRORS = (OSError, EOFError, TcpProtocolError)


@asynccontextmanager
async def _connection(host: str, port: int) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    async with asyncio.timeout(IO_TIMEOUT):
        reader, writer = await asyncio.open_connection(host, port)
        try:
            yield reader, writer
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()


async def _read_block(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, operation: int
) -> tuple[int, ...]:
    writer.write(struct.pack(">ii", operation, 0))
    await writer.drain()

    header = ">iii" if operation == READ_CALCULATIONS else ">ii"
    reply = struct.unpack(header, await reader.readexactly(struct.calcsize(header)))
    size = reply[-1]
    if reply[0] != operation or not 1 <= size <= MAX_VALUES:
        raise TcpProtocolError(f"Unexpected response header for command {operation}")
    return struct.unpack(f">{size}i", await reader.readexactly(size * 4))


async def fetch_calculations(host: str, port: int) -> tuple[int, ...]:
    async with _connection(host, port) as (reader, writer):
        return await _read_block(reader, writer, READ_CALCULATIONS)


async def fetch_parameters(host: str, port: int) -> tuple[int, ...]:
    async with _connection(host, port) as (reader, writer):
        return await _read_block(reader, writer, READ_PARAMETERS)


async def set_parameter(host: str, port: int, parameter: int, value: int) -> tuple[int, ...]:
    """Write once and return the parameter block that confirms the change."""
    async with _connection(host, port) as (reader, writer):
        writer.write(struct.pack(">iii", WRITE_PARAMETER, parameter, value))
        await writer.drain()
        reply = struct.unpack(">ii", await reader.readexactly(8))
        if reply != (WRITE_PARAMETER, parameter):
            raise TcpProtocolError(f"Unexpected write acknowledgement for parameter {parameter}")

    for delay in (0, 0.25, 0.5):
        if delay:
            await asyncio.sleep(delay)
        parameters = await fetch_parameters(host, port)
        if parameter < len(parameters) and parameters[parameter] == value:
            return parameters
    raise TcpProtocolError(f"Parameter {parameter} did not match the requested value")
