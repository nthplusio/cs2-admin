"""RCON transport tests.

These run against a real asyncio TCP server speaking real Source RCON (see
fake_server.py), rather than a mocked socket. A mock would encode my *assumptions*
about the protocol and pass even if the framing were wrong; a real socket exercises the
actual encode/decode path, including the multi-packet drain.
"""

from __future__ import annotations

import asyncio
import struct

import pytest
from fake_server import PASSWORD, CoalescingBugServer, FakeServer

from cs2_admin.rcon import (
    SERVERDATA_EXECCOMMAND,
    RconAuthError,
    RconClient,
    RconConnectionError,
    encode,
)


@pytest.fixture
async def server():
    s = FakeServer({"status": "hostname : test\n", "bot_quota": "bot_quota = 0"})
    await s.start()
    yield s
    await s.stop()


class TestEncode:
    def test_framing_matches_the_spec(self) -> None:
        packet = encode(7, SERVERDATA_EXECCOMMAND, "status")
        (size,) = struct.unpack("<i", packet[:4])
        assert size == len(packet) - 4  # size counts everything after itself
        pid, ptype = struct.unpack("<ii", packet[4:12])
        assert (pid, ptype) == (7, SERVERDATA_EXECCOMMAND)
        assert packet.endswith(b"\x00\x00")  # body NUL + packet NUL


class TestAuth:
    async def test_correct_password_connects(self, server: FakeServer) -> None:
        client = RconClient("127.0.0.1", server.port)
        await client.connect(PASSWORD)
        assert client.connected
        await client.close()

    async def test_wrong_password_raises_auth_error(self, server: FakeServer) -> None:
        client = RconClient("127.0.0.1", server.port)
        with pytest.raises(RconAuthError):
            await client.connect("wrong")
        assert not client.connected

    async def test_unreachable_host_raises_connection_error(self) -> None:
        client = RconClient("127.0.0.1", 1, timeout=2.0)
        with pytest.raises(RconConnectionError):
            await client.connect(PASSWORD)


class TestExecute:
    async def test_returns_output(self, server: FakeServer) -> None:
        client = RconClient("127.0.0.1", server.port)
        await client.connect(PASSWORD)
        assert "hostname : test" in await client.execute("status")
        assert server.received == ["status"]
        await client.close()

    async def test_execute_before_connect_raises(self) -> None:
        with pytest.raises(RconConnectionError):
            await RconClient("127.0.0.1", 9).execute("status")

    async def test_empty_response(self, server: FakeServer) -> None:
        client = RconClient("127.0.0.1", server.port)
        await client.connect(PASSWORD)
        assert await client.execute("unknown_command") == ""
        await client.close()

    async def test_sequential_commands_do_not_desynchronise(self, server: FakeServer) -> None:
        client = RconClient("127.0.0.1", server.port)
        await client.connect(PASSWORD)
        assert "hostname : test" in await client.execute("status")
        assert "bot_quota = 0" in await client.execute("bot_quota")
        assert "hostname : test" in await client.execute("status")
        await client.close()


class TestMultiPacket:
    async def test_long_response_is_reassembled(self) -> None:
        """A reply split across packets must come back as one string.

        This is the case a naive single-read client gets wrong, and `status` on a busy
        server is long enough to hit it.
        """
        long_reply = "x" * 5000
        s = FakeServer({"status": long_reply}, chunk=1000)
        await s.start()
        try:
            client = RconClient("127.0.0.1", s.port)
            await client.connect(PASSWORD)
            assert await client.execute("status") == long_reply
            await client.close()
        finally:
            await s.stop()


class TestCS2CoalescingBug:
    async def test_output_survives_a_server_that_misattributes_ids(self) -> None:
        """The drain must not lose output on a CS2-buggy server.

        Regression test for a real failure: against CS2 1.41.7.0 the client returned an
        empty string for every command because asyncio coalesced the command and the
        sentinel into one segment. Sending the sentinel only after the first response
        packet keeps them in separate segments and sidesteps the defect entirely.
        """
        s = CoalescingBugServer({"status": "hostname : test\n"})
        await s.start()
        try:
            client = RconClient("127.0.0.1", s.port)
            await client.connect(PASSWORD)
            assert "hostname : test" in await client.execute("status")
            await client.close()
        finally:
            await s.stop()


class TestConcurrency:
    async def test_lock_serialises_concurrent_callers(self, server: FakeServer) -> None:
        """Two tasks issuing commands at once must not steal each other's packets."""
        client = RconClient("127.0.0.1", server.port)
        await client.connect(PASSWORD)
        results = await asyncio.gather(
            client.execute("status"), client.execute("bot_quota"), client.execute("status")
        )
        assert "hostname : test" in results[0]
        assert "bot_quota = 0" in results[1]
        assert "hostname : test" in results[2]
        await client.close()
