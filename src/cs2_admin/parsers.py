"""Parse CS2 console output into typed values.

CS2's `status` is a key/value block plus two tables, not CS:GO's flat player list, so
CS:GO-era parsers do not transfer. Real sample from a CS2 dedicated server (1.41.7.0),
which is what these regexes are written against:

    Server:  Running [0.0.0.0:27015]
    Client:  Disconnected
    ----- Status -----
    @ Current  :  game
    source   : console
    hostname : NthPlus CS2
    spawn    : 1
    version  : 1.41.7.0/14170 10847 secure  public
    steamid  : [G:1:1234567] (90071996842377216)
    udp/ip   : 0.0.0.0:27015 (public 203.0.113.5:27015)
    os/type  : Linux dedicated
    players  : 1 humans, 8 bots (0 max) (not hibernating) (unreserved)
    ---------spawngroups----
    loaded spawngroup(  1)  : SV:  [1: de_inferno | main lump | mapload]
    ---------players--------
      id     time ping loss      state   rate adr name
       0    36:39    1    0     active 786432 10.0.0.42:27005 'player_one'
    #end

Two things worth knowing:
  * The MAP name appears only in the spawngroup dump, tagged `mapload`. There is no
    `map :` field.
  * The players table is emitted AFTER the spawngroups, and is easy to miss if output
    is truncated at the spawngroup block. `id` is the userid `kickid`/`banid` want.

Everything is parsed defensively: a field CS2 stops emitting should degrade to None
rather than crash a running dashboard.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_KV = re.compile(r"^(?P<key>[\w/@ ]+?)\s*:\s*(?P<value>.*?)\s*$")
_PLAYERS = re.compile(
    r"(?P<humans>\d+)\s+humans?,\s*(?P<bots>\d+)\s+bots?"
    r"(?:\s*\((?P<max>\d+)\s*max\))?"
    r"(?P<hibernating>\s*\(not hibernating\)|\s*\(hibernating\))?"
)
# The map name only appears inside the spawngroup dump, tagged `mapload`.
_MAPLOAD = re.compile(r"\[\s*\d+:\s*(?P<map>[\w-]+)\s*\|[^\]]*\bmapload\b")
_PUBLIC_ADDR = re.compile(r"\(public\s+(?P<addr>[\d.]+:\d+)\)")
_CVAR = re.compile(r"^(?P<name>[\w.]+)\s*=\s*(?P<value>.*?)\s*$", re.MULTILINE)

# A row of the `---------players--------` table:
#   id     time ping loss      state   rate adr name
#    0    36:39    1    0     active 786432 10.0.0.42:27005 'player_one'
# `adr` is empty for bots, and names are single-quoted but may themselves contain
# quotes, so anchor the name to the LAST quoted run on the line.
_PLAYER_ROW = re.compile(
    r"^\s*(?P<id>\d+)\s+(?P<time>[\d:]+)\s+(?P<ping>\d+)\s+(?P<loss>\d+)\s+"
    r"(?P<state>\w+)\s+(?P<rate>\d+)\s*(?P<adr>\S*?)\s*'(?P<name>.*)'\s*$"
)


@dataclass(frozen=True)
class Player:
    """One row of the players table."""

    userid: int
    name: str
    time: str = ""
    ping: int = 0
    loss: int = 0
    state: str = ""
    address: str | None = None

    @property
    def is_bot(self) -> bool:
        # Bots have no network address; that's the only reliable tell in this table.
        return not self.address


@dataclass
class ServerStatus:
    """A point-in-time snapshot of the server."""

    hostname: str | None = None
    map: str | None = None
    humans: int = 0
    bots: int = 0
    max_players: int | None = None
    version: str | None = None
    public_address: str | None = None
    os_type: str | None = None
    hibernating: bool | None = None
    steamid: str | None = None
    players: list[Player] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)
    raw: str = ""

    @property
    def player_count(self) -> int:
        return self.humans + self.bots

    @property
    def summary(self) -> str:
        cap = f"/{self.max_players}" if self.max_players else ""
        return f"{self.humans}{cap} players, {self.bots} bots"


def parse_status(text: str) -> ServerStatus:
    """Parse `status` output. Never raises on unexpected input."""
    status = ServerStatus(raw=text)

    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("-") or line.startswith("loaded spawngroup"):
            continue
        match = _KV.match(line)
        if match:
            key = match.group("key").strip().lower()
            status.fields[key] = match.group("value")

    status.hostname = status.fields.get("hostname") or None
    status.version = status.fields.get("version") or None
    status.os_type = status.fields.get("os/type") or None
    status.steamid = status.fields.get("steamid") or None

    if udp := status.fields.get("udp/ip"):
        if addr := _PUBLIC_ADDR.search(udp):
            status.public_address = addr.group("addr")

    if players := status.fields.get("players"):
        if match := _PLAYERS.search(players):
            status.humans = int(match.group("humans"))
            status.bots = int(match.group("bots"))
            # CS2 reports "(0 max)" even on a 10-slot server, so 0 is not trustworthy.
            raw_max = match.group("max")
            if raw_max and int(raw_max) > 0:
                status.max_players = int(raw_max)
            if hib := match.group("hibernating"):
                status.hibernating = "not hibernating" not in hib

    if mapload := _MAPLOAD.search(text):
        status.map = mapload.group("map")

    status.players = parse_players(text)
    return status


def parse_players(text: str) -> list[Player]:
    """Parse the `---------players--------` table.

    Scoped to the lines after the players header so a stray line elsewhere in the dump
    (spawngroups are full of numbers) cannot masquerade as a player row.
    """
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if "players---" in line.replace(" ", ""))
    except StopIteration:
        return []

    players: list[Player] = []
    for line in lines[start + 1 :]:
        if line.startswith("#end"):
            break
        match = _PLAYER_ROW.match(line)
        if not match:
            continue  # the column header, blank lines, anything unexpected
        players.append(
            Player(
                userid=int(match.group("id")),
                name=match.group("name"),
                time=match.group("time"),
                ping=int(match.group("ping")),
                loss=int(match.group("loss")),
                state=match.group("state"),
                address=match.group("adr") or None,
            )
        )
    return players


def parse_cvar(text: str) -> str | None:
    """Pull a value out of `name = value` cvar output. None if it doesn't look like one."""
    match = _CVAR.search(text.strip())
    return match.group("value").strip() if match else None


def parse_cvar_name(text: str) -> str | None:
    """Pull the cvar's name out of `name = value` output."""
    match = _CVAR.search(text.strip())
    return match.group("name").strip() if match else None
