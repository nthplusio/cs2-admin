"""High-level CS2 server client.

Wraps the raw RCON transport with typed helpers and reconnection, so the UI never
has to think about packets. Keep CS2-specific knowledge here or in `parsers`, not in
the Textual layer - that separation is what lets the TUI be swapped or scripted
against without touching protocol code.
"""

from __future__ import annotations

from dataclasses import dataclass

from .parsers import ServerStatus, parse_status
from .rcon import RconClient, RconConnectionError

DEFAULT_PORT = 27015


@dataclass(frozen=True)
class Target:
    """Where to connect, parsed from user input."""

    host: str
    port: int = DEFAULT_PORT

    @classmethod
    def parse(cls, text: str) -> Target:
        """Accept `host`, `host:port`, or a `scheme://host:port` URL.

        Users paste whatever they have - a bare hostname, the connect string from CS2,
        or something with a scheme on the front. Normalise all of it here rather than
        making every caller worry about it.
        """
        value = text.strip()
        if not value:
            raise ValueError("host is required")
        if "://" in value:
            value = value.split("://", 1)[1]
        value = value.split("/", 1)[0].strip()

        if value.count(":") == 1:
            host, _, port_text = value.partition(":")
            if not host:
                raise ValueError("host is required")
            try:
                port = int(port_text)
            except ValueError as exc:
                raise ValueError(f"invalid port: {port_text!r}") from exc
            if not 1 <= port <= 65535:
                raise ValueError(f"port out of range: {port}")
            return cls(host, port)
        if ":" in value:
            raise ValueError(f"cannot parse host: {text!r}")
        return cls(value, DEFAULT_PORT)

    def __str__(self) -> str:
        return f"{self.host}:{self.port}"


class CS2Client:
    """Connected CS2 server, addressed by commands rather than packets."""

    def __init__(self, target: Target, password: str, timeout: float = 10.0) -> None:
        self.target = target
        self._password = password
        self._rcon = RconClient(target.host, target.port, timeout=timeout)

    @property
    def connected(self) -> bool:
        return self._rcon.connected

    async def connect(self) -> None:
        await self._rcon.connect(self._password)

    async def close(self) -> None:
        await self._rcon.close()

    async def execute(self, command: str) -> str:
        """Run a raw command, reconnecting once if the socket died while idle.

        CS2 drops idle RCON connections, so a long-lived dashboard will hit a dead
        socket eventually. Retrying once turns that into a non-event instead of
        surfacing a scary error the user can do nothing about.
        """
        try:
            return await self._rcon.execute(command)
        except RconConnectionError:
            await self._rcon.close()
            await self._rcon.connect(self._password)
            return await self._rcon.execute(command)

    async def status(self) -> ServerStatus:
        return parse_status(await self.execute("status"))

    async def get_cvar(self, name: str) -> str:
        return (await self.execute(name)).strip()

    async def set_cvar(self, name: str, value: str) -> str:
        return await self.execute(f"{name} {value}")
