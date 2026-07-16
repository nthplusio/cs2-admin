"""Async Source RCON transport.

Deliberately dependency-free and asyncio-native. Textual runs an async event loop,
so a blocking socket read would freeze the whole UI during every status poll.

Protocol (Valve Source RCON, TCP):

    packet := int32 size | int32 id | int32 type | body (ASCII, NUL-terminated) | NUL

`size` counts everything after itself. Types:
    3 SERVERDATA_AUTH            client -> server, body = password
    2 SERVERDATA_AUTH_RESPONSE   server -> client, id == -1 means auth failed
    2 SERVERDATA_EXECCOMMAND     client -> server, body = command
    0 SERVERDATA_RESPONSE_VALUE  server -> client, body = output

Reference: https://developer.valvesoftware.com/wiki/Source_RCON_Protocol
"""

from __future__ import annotations

import asyncio
import struct
from dataclasses import dataclass

SERVERDATA_RESPONSE_VALUE = 0
SERVERDATA_EXECCOMMAND = 2
SERVERDATA_AUTH_RESPONSE = 2
SERVERDATA_AUTH = 3

# Source caps a single response packet at 4096 bytes; larger output is split across
# consecutive packets with no length field or terminator, so the only portable way to
# detect the end is to send a sentinel command and watch for its echo. See _drain().
MAX_PACKET_BODY = 4096


class RconError(Exception):
    """Base class for RCON failures."""


class RconAuthError(RconError):
    """The server rejected the password."""


class RconConnectionError(RconError):
    """Could not reach the server, or it went away mid-conversation."""


@dataclass(frozen=True)
class Packet:
    id: int
    type: int
    body: str


def encode(packet_id: int, packet_type: int, body: str) -> bytes:
    payload = struct.pack("<ii", packet_id, packet_type) + body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<i", len(payload)) + payload


class RconClient:
    """A single RCON connection.

    Not safe for concurrent use: RCON multiplexes on a request id, but interleaving
    reads from two tasks would let one steal the other's packets. Callers should hold
    the `lock` (or use `execute`, which does) around a request/response exchange.
    """

    def __init__(self, host: str, port: int = 27015, timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._next_id = 0
        self.lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    def _allocate_id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def connect(self, password: str) -> None:
        """Open the socket and authenticate. Raises RconAuthError on a bad password."""
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), timeout=self.timeout
            )
        except (TimeoutError, OSError) as exc:
            raise RconConnectionError(f"cannot reach {self.host}:{self.port}: {exc}") from exc

        auth_id = self._allocate_id()
        await self._send(encode(auth_id, SERVERDATA_AUTH, password))

        # The server may emit an empty RESPONSE_VALUE before AUTH_RESPONSE; ignore it.
        while True:
            packet = await self._read_packet()
            if packet.type != SERVERDATA_AUTH_RESPONSE:
                continue
            if packet.id == -1:
                await self.close()
                raise RconAuthError("RCON password rejected")
            return

    async def execute(self, command: str) -> str:
        """Run a command and return its output."""
        if not self.connected:
            raise RconConnectionError("not connected")
        async with self.lock:
            command_id = self._allocate_id()
            await self._send(encode(command_id, SERVERDATA_EXECCOMMAND, command))
            return await self._drain(command_id)

    async def _drain(self, command_id: int) -> str:
        """Collect a possibly-multi-packet response.

        Uses the standard sentinel trick - send an empty RESPONSE_VALUE after the real
        command and treat its echo as the end marker - but with one CS2-specific
        constraint that is easy to get wrong:

        DO NOT send the sentinel back-to-back with the command. If both packets land in
        a single TCP segment, CS2 stamps BOTH replies with the LAST id it parsed, so the
        real output comes back wearing the sentinel's id and a naive drain throws it
        away as the end marker. Verified against CS2 1.41.7.0:

            two separate sends  -> id=2 (1422 bytes output), id=3 (echo)   correct
            one coalesced send  -> id=3 (1422 bytes output), id=3 (echo)   WRONG

        This is why the sentinel goes out only AFTER the first response packet has
        arrived: by then the socket is quiet and the two cannot be coalesced. Note that
        asyncio's transport merges consecutive write() calls, so this is not theoretical
        - it is the default behaviour.
        """
        chunks: list[str] = []

        # Block for the first packet before the sentinel exists.
        first = await self._read_packet()
        if first.id == command_id:
            chunks.append(first.body)

        sentinel_id = self._allocate_id()
        await self._send(encode(sentinel_id, SERVERDATA_RESPONSE_VALUE, ""))

        while True:
            packet = await self._read_packet()
            if packet.id == sentinel_id:
                return "".join(chunks).strip()
            if packet.id == command_id:
                chunks.append(packet.body)

    async def _send(self, data: bytes) -> None:
        assert self._writer is not None
        try:
            self._writer.write(data)
            await asyncio.wait_for(self._writer.drain(), timeout=self.timeout)
        except (TimeoutError, OSError) as exc:
            raise RconConnectionError(f"send failed: {exc}") from exc

    async def _read_exactly(self, count: int) -> bytes:
        assert self._reader is not None
        try:
            return await asyncio.wait_for(self._reader.readexactly(count), timeout=self.timeout)
        except asyncio.IncompleteReadError as exc:
            raise RconConnectionError("server closed the connection") from exc
        except (TimeoutError, OSError) as exc:
            raise RconConnectionError(f"read failed: {exc}") from exc

    async def _read_packet(self) -> Packet:
        (size,) = struct.unpack("<i", await self._read_exactly(4))
        if not 10 <= size <= MAX_PACKET_BODY + 16:
            raise RconConnectionError(f"implausible packet size {size}; stream desynchronised")
        data = await self._read_exactly(size)
        packet_id, packet_type = struct.unpack("<ii", data[:8])
        return Packet(packet_id, packet_type, data[8:-2].decode("utf-8", "replace"))

    async def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except OSError:
                pass
        self._reader = None
        self._writer = None

    async def __aenter__(self) -> RconClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()
