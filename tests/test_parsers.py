"""Parser tests.

REAL_STATUS is genuine output captured from a CS2 1.41.7.0 dedicated server, not a
hand-written guess. That matters: CS2's `status` differs from CS:GO's, so a fabricated
fixture would happily validate a parser that fails against real servers.
"""

from __future__ import annotations

from cs2_admin.parsers import parse_cvar, parse_cvar_name, parse_players, parse_status

REAL_STATUS = """Server:  Running [0.0.0.0:27015]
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
loaded spawngroup(  2)  : SV:  [2: maps/prefabs/de_inferno/inferno_skybox | main lump | mapload | point_prefab]
---------players--------
  id     time ping loss      state   rate adr name
   0    36:39    1    0     active 786432 10.0.0.42:27005 'player_one'
#end
"""


class TestParseStatus:
    def test_extracts_core_fields(self) -> None:
        s = parse_status(REAL_STATUS)
        assert s.hostname == "NthPlus CS2"
        assert s.humans == 1
        assert s.bots == 8
        assert s.os_type == "Linux dedicated"
        assert s.version == "1.41.7.0/14170 10847 secure  public"

    def test_map_comes_from_the_spawngroup_dump(self) -> None:
        # CS2 has no `map :` field; the name is only in the mapload spawngroup line.
        # The skybox prefab line also says `mapload`, so the first match must win.
        assert parse_status(REAL_STATUS).map == "de_inferno"

    def test_public_address_extracted_from_udp_ip(self) -> None:
        assert parse_status(REAL_STATUS).public_address == "203.0.113.5:27015"

    def test_zero_max_is_treated_as_unknown(self) -> None:
        # CS2 reports "(0 max)" on a 10-slot server, so 0 must not be shown as capacity.
        assert parse_status(REAL_STATUS).max_players is None

    def test_hibernating_flag(self) -> None:
        assert parse_status(REAL_STATUS).hibernating is False
        hibernating = REAL_STATUS.replace("(not hibernating)", "(hibernating)")
        assert parse_status(hibernating).hibernating is True

    def test_player_count_and_summary(self) -> None:
        s = parse_status(REAL_STATUS)
        assert s.player_count == 9
        assert "1" in s.summary and "8 bots" in s.summary

    def test_empty_server(self) -> None:
        text = REAL_STATUS.replace("1 humans, 8 bots", "0 humans, 0 bots")
        s = parse_status(text)
        assert (s.humans, s.bots) == (0, 0)

    def test_garbage_does_not_raise(self) -> None:
        # A dashboard polling every 5s must never crash on unexpected output.
        s = parse_status("total nonsense\n\n!!!")
        assert s.hostname is None
        assert s.humans == 0

    def test_empty_string(self) -> None:
        assert parse_status("").hostname is None

    def test_raw_is_preserved(self) -> None:
        assert parse_status(REAL_STATUS).raw == REAL_STATUS


class TestParsePlayers:
    """The players table lives AFTER the spawngroups and is easy to miss when output
    is truncated - which is how it got mistakenly documented as absent in CS2."""

    def test_parses_the_real_row(self) -> None:
        players = parse_status(REAL_STATUS).players
        assert len(players) == 1
        p = players[0]
        assert p.userid == 0
        assert p.name == "player_one"
        assert p.ping == 1
        assert p.loss == 0
        assert p.state == "active"
        assert p.address == "10.0.0.42:27005"
        assert not p.is_bot

    def test_header_row_is_not_a_player(self) -> None:
        assert all(p.name != "name" for p in parse_status(REAL_STATUS).players)

    def test_stops_at_end_marker(self) -> None:
        text = REAL_STATUS + "   1    00:01    5    0     active 786432 10.0.0.1:1 'ghost'\n"
        # The extra row is past `#end`, so it must be ignored.
        assert len(parse_status(text).players) == 1

    def test_bots_have_no_address(self) -> None:
        row = "   3    01:00    0    0     active 786432  'Bot Dave'"
        players = parse_players(f"---------players--------\n{row}\n#end")
        assert len(players) == 1
        assert players[0].is_bot
        assert players[0].name == "Bot Dave"

    def test_multiple_players(self) -> None:
        text = REAL_STATUS.replace(
            "#end",
            "   1    02:11   24    0     active 786432 10.0.0.9:27005 'someone else'\n#end",
        )
        players = parse_status(text).players
        assert [p.userid for p in players] == [0, 1]
        assert players[1].ping == 24

    def test_name_containing_quotes(self) -> None:
        row = "   0    00:05    1    0     active 786432 10.0.0.1:1 'it's me'"
        players = parse_players(f"---------players--------\n{row}\n#end")
        assert players[0].name == "it's me"

    def test_no_players_section(self) -> None:
        assert parse_players("nothing here") == []

    def test_empty_server_has_no_rows(self) -> None:
        text = "---------players--------\n  id     time ping loss      state   rate adr name\n#end"
        assert parse_players(text) == []

    def test_spawngroup_lines_are_not_mistaken_for_players(self) -> None:
        # The spawngroup dump is full of numbers; scoping to the players section
        # is what stops it being parsed as rows.
        assert len(parse_status(REAL_STATUS).players) == 1


class TestParseCvar:
    def test_reads_value_and_name(self) -> None:
        assert parse_cvar("bot_quota = 0") == "0"
        assert parse_cvar_name("bot_quota = 0") == "bot_quota"

    def test_quoted_string_value(self) -> None:
        assert parse_cvar('hostname = "NthPlus CS2"') == '"NthPlus CS2"'

    def test_non_cvar_output_is_none(self) -> None:
        assert parse_cvar("Unknown command") is None
