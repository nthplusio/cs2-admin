"""Command registry: the single source of truth for type-ahead, help, and safety.

Everything the UI knows about a command comes from here - the completer, the help
pane, and the confirm-before-running rule all read this table. Adding a command means
adding one COMMANDS entry and nothing else; no UI code should ever hard-code a command
name.

Registry, not a parser: unknown commands are still sent verbatim, so the tool never
blocks you from running something CS2 supports that we haven't catalogued.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum

# Active-duty + reserve maps, for argument completion.
MAPS: tuple[str, ...] = (
    "de_ancient",
    "de_anubis",
    "de_dust2",
    "de_inferno",
    "de_mirage",
    "de_nuke",
    "de_overpass",
    "de_train",
    "de_vertigo",
    "cs_italy",
    "cs_office",
)


class Risk(Enum):
    """How much a command can ruin someone's evening."""

    SAFE = "safe"  # read-only or trivially reversible
    DISRUPTIVE = "disruptive"  # interrupts play (map change, restart) - confirm
    DESTRUCTIVE = "destructive"  # kicks players or kills the server - confirm loudly


@dataclass(frozen=True)
class Arg:
    """One positional argument, with optional completion choices."""

    name: str
    help: str
    choices: Sequence[str] = ()
    required: bool = True

    def render(self) -> str:
        return f"<{self.name}>" if self.required else f"[{self.name}]"


@dataclass(frozen=True)
class Command:
    name: str
    summary: str
    category: str
    args: tuple[Arg, ...] = ()
    risk: Risk = Risk.SAFE
    aliases: tuple[str, ...] = field(default_factory=tuple)

    @property
    def usage(self) -> str:
        return " ".join([self.name, *(a.render() for a in self.args)])

    @property
    def needs_confirmation(self) -> bool:
        return self.risk is not Risk.SAFE


_ON_OFF = ("0", "1")

COMMANDS: tuple[Command, ...] = (
    # --- inspect ------------------------------------------------------------
    Command("status", "Server state: map, players, public address", "inspect"),
    Command("users", "List connected players", "inspect"),
    Command("stats", "CPU / network / frame stats", "inspect"),
    Command("version", "Server version", "inspect"),
    # --- match control ------------------------------------------------------
    Command(
        "changelevel",
        "Change map, keeping the current scores",
        "match",
        (Arg("map", "Map to load", MAPS),),
        Risk.DISRUPTIVE,
    ),
    Command(
        "map",
        "Change map and fully reset the match",
        "match",
        (Arg("map", "Map to load", MAPS),),
        Risk.DISRUPTIVE,
    ),
    Command(
        "mp_restartgame",
        "Restart the round after N seconds",
        "match",
        (Arg("seconds", "Delay before restart", ("1", "3", "5")),),
        Risk.DISRUPTIVE,
    ),
    Command("mp_warmup_end", "End warmup immediately", "match", risk=Risk.DISRUPTIVE),
    Command("mp_pause_match", "Pause the match", "match", risk=Risk.DISRUPTIVE),
    Command("mp_unpause_match", "Resume a paused match", "match"),
    # --- bots ---------------------------------------------------------------
    Command(
        "bot_quota",
        "Number of bots to keep in the server (0 = none)",
        "bots",
        (Arg("count", "Bot count", tuple(str(n) for n in range(0, 11))),),
    ),
    Command(
        "bot_difficulty",
        "Bot skill: 0 easy .. 3 expert",
        "bots",
        (Arg("level", "Difficulty", ("0", "1", "2", "3")),),
    ),
    Command("bot_kick", "Remove all bots right now", "bots", risk=Risk.DISRUPTIVE),
    # --- players ------------------------------------------------------------
    Command(
        "say",
        "Broadcast a message to everyone",
        "players",
        (Arg("message", "Text to send"),),
    ),
    Command(
        "kickid",
        "Kick a player by userid (get it from `status`)",
        "players",
        (Arg("userid", "Player userid"),),
        Risk.DESTRUCTIVE,
    ),
    Command(
        "banid",
        "Ban a userid for N minutes (0 = permanent)",
        "players",
        (
            Arg("minutes", "Duration; 0 is forever", ("0", "5", "30", "60")),
            Arg("userid", "Player userid"),
        ),
        Risk.DESTRUCTIVE,
    ),
    # --- rules --------------------------------------------------------------
    Command(
        "mp_autoteambalance", "Force even teams", "rules", (Arg("enabled", "0 or 1", _ON_OFF),)
    ),
    Command(
        "mp_limitteams",
        "Max team size difference (0 = unlimited)",
        "rules",
        (Arg("diff", "Difference"),),
    ),
    Command("mp_roundtime", "Round length in minutes", "rules", (Arg("minutes", "e.g. 1.92"),)),
    Command("mp_maxrounds", "Rounds before the match ends", "rules", (Arg("rounds", "e.g. 16"),)),
    Command("mp_startmoney", "Starting cash", "rules", (Arg("amount", "e.g. 16000"),)),
    Command("mp_buytime", "Buy window, in seconds", "rules", (Arg("seconds", "e.g. 60"),)),
    Command(
        "mp_free_armor",
        "Free armor: 0 none, 1 vest, 2 vest+helmet",
        "rules",
        (Arg("mode", "0/1/2", ("0", "1", "2")),),
    ),
    Command("mp_friendlyfire", "Friendly fire", "rules", (Arg("enabled", "0 or 1", _ON_OFF),)),
    # --- server -------------------------------------------------------------
    Command(
        "sv_password",
        "Change the join password (empty = public)",
        "server",
        (Arg("password", "New password", required=False),),
        Risk.DISRUPTIVE,
    ),
    Command(
        "sv_cheats",
        "Enable cheat cvars (your server only; not VAC-bannable)",
        "server",
        (Arg("enabled", "0 or 1", _ON_OFF),),
        Risk.DISRUPTIVE,
    ),
    Command(
        "sv_gravity",
        "Gravity; needs sv_cheats 1 (default 800)",
        "server",
        (Arg("value", "e.g. 200"),),
    ),
    Command(
        "sv_alltalk", "Everyone hears everyone", "server", (Arg("enabled", "0 or 1", _ON_OFF),)
    ),
    Command(
        "quit",
        "Shut the server process down (Docker restart:always will bring it back)",
        "server",
        risk=Risk.DESTRUCTIVE,
    ),
)

BY_NAME: dict[str, Command] = {}
for _command in COMMANDS:
    BY_NAME[_command.name] = _command
    for _alias in _command.aliases:
        BY_NAME[_alias] = _command

CATEGORIES: tuple[str, ...] = tuple(dict.fromkeys(c.category for c in COMMANDS))


def lookup(line: str) -> Command | None:
    """Find the command a raw input line invokes, if we know it."""
    head = line.strip().split(" ", 1)[0]
    return BY_NAME.get(head)


def complete(line: str) -> list[str]:
    """Full-line completions for `line`.

    Completes the command name on the first word, then that command's argument
    choices. Returns whole lines (not fragments) so the UI can offer them directly.
    """
    stripped = line.lstrip()
    if not stripped:
        return [c.name for c in COMMANDS]

    parts = stripped.split(" ")

    # Still typing the command name (no trailing space yet).
    if len(parts) == 1 and not stripped.endswith(" "):
        return sorted(name for name in BY_NAME if name.startswith(parts[0]))

    command = BY_NAME.get(parts[0])
    if command is None:
        return []

    # Which argument are we on? split(" ") leaves a trailing "" when the line ends in a
    # space, so that case and a half-typed word both land on len(typed) - 1 - the
    # trailing empty string IS the argument being started.
    typed = parts[1:]
    index = len(typed) - 1
    if index < 0 or index >= len(command.args):
        return []

    arg = command.args[index]
    if not arg.choices:
        return []

    fragment = typed[index]
    prefix = " ".join([parts[0], *typed[:index]])
    return [f"{prefix} {choice}" for choice in arg.choices if choice.startswith(fragment)]
