"""In-process Source RCON servers for tests.

Shared by test_rcon.py and test_app.py. Real asyncio TCP servers rather than mocks: a
mock encodes assumptions about the protocol and would pass even if the framing were
wrong, whereas these exercise the genuine encode/decode path over a socket.
"""

from __future__ import annotations

import asyncio
import struct

from cs2_admin.rcon import (
    SERVERDATA_AUTH,
    SERVERDATA_AUTH_RESPONSE,
    SERVERDATA_EXECCOMMAND,
    SERVERDATA_RESPONSE_VALUE,
    encode,
)

PASSWORD = "correct-horse"


class FakeServer:
    """A well-behaved Source RCON server."""

    def __init__(self, responses: dict[str, str] | None = None, chunk: int | None = None) -> None:
        self.responses = responses or {}
        self.chunk = chunk  # split replies to force a multi-packet drain
        self.received: list[str] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _read_packet(self, reader: asyncio.StreamReader) -> tuple[int, int, str]:
        raw = await reader.readexactly(4)
        (size,) = struct.unpack("<i", raw)
        data = await reader.readexactly(size)
        pid, ptype = struct.unpack("<ii", data[:8])
        return pid, ptype, data[8:-2].decode()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                pid, ptype, body = await self._read_packet(reader)

                if ptype == SERVERDATA_AUTH:
                    ok = body == PASSWORD
                    writer.write(encode(pid if ok else -1, SERVERDATA_AUTH_RESPONSE, ""))
                    await writer.drain()
                    if not ok:
                        break
                    continue

                if ptype == SERVERDATA_EXECCOMMAND:
                    self.received.append(body)
                    reply = self.responses.get(body, "")
                    if self.chunk and reply:
                        for i in range(0, len(reply), self.chunk):
                            writer.write(
                                encode(pid, SERVERDATA_RESPONSE_VALUE, reply[i : i + self.chunk])
                            )
                    else:
                        writer.write(encode(pid, SERVERDATA_RESPONSE_VALUE, reply))
                    await writer.drain()
                    continue

                if ptype == SERVERDATA_RESPONSE_VALUE:  # the client's end-of-response sentinel
                    writer.write(encode(pid, SERVERDATA_RESPONSE_VALUE, ""))
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()


class CoalescingBugServer(FakeServer):
    """Reproduces the real CS2 1.41.7.0 defect.

    When two RCON packets arrive in one TCP segment, CS2 stamps BOTH replies with the
    LAST id it parsed, so a client that sends command+sentinel back-to-back gets its
    output wearing the sentinel's id and discards it as the end marker.

    Modelled by replying with the last-parsed id whenever more than one packet is read
    from the same segment.
    """

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        pending: list[tuple[int, int, str]] = []
        try:
            while True:
                pid, ptype, body = await self._read_packet(reader)

                if ptype == SERVERDATA_AUTH:
                    ok = body == PASSWORD
                    writer.write(encode(pid if ok else -1, SERVERDATA_AUTH_RESPONSE, ""))
                    await writer.drain()
                    if not ok:
                        break
                    continue

                pending.append((pid, ptype, body))
                # Anything still buffered arrived in the same TCP segment.
                if reader._buffer:  # noqa: SLF001 - deliberate; models the defect
                    continue

                last_id = pending[-1][0]
                for _pid, _ptype, _body in pending:
                    if _ptype == SERVERDATA_EXECCOMMAND:
                        self.received.append(_body)
                        writer.write(
                            encode(
                                last_id, SERVERDATA_RESPONSE_VALUE, self.responses.get(_body, "")
                            )
                        )
                    else:
                        writer.write(encode(last_id, SERVERDATA_RESPONSE_VALUE, ""))
                await writer.drain()
                pending.clear()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()
