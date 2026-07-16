"""Command registry + completion tests."""

from __future__ import annotations

import pytest

from cs2_admin.commands import BY_NAME, COMMANDS, MAPS, Risk, complete, lookup


class TestRegistry:
    def test_names_are_unique(self) -> None:
        names = [c.name for c in COMMANDS]
        assert len(names) == len(set(names))

    def test_every_command_is_indexed(self) -> None:
        for command in COMMANDS:
            assert BY_NAME[command.name] is command

    def test_usage_renders_args(self) -> None:
        assert BY_NAME["changelevel"].usage == "changelevel <map>"
        assert BY_NAME["status"].usage == "status"

    def test_optional_args_render_in_brackets(self) -> None:
        assert BY_NAME["sv_password"].usage == "sv_password [password]"

    @pytest.mark.parametrize("name", ["kickid", "banid", "quit"])
    def test_destructive_commands_need_confirmation(self, name: str) -> None:
        assert BY_NAME[name].risk is Risk.DESTRUCTIVE
        assert BY_NAME[name].needs_confirmation

    @pytest.mark.parametrize("name", ["status", "users", "bot_quota"])
    def test_safe_commands_run_without_confirmation(self, name: str) -> None:
        assert not BY_NAME[name].needs_confirmation

    def test_map_changes_are_disruptive(self) -> None:
        # Not destructive - nothing is lost - but it interrupts everyone mid-round.
        assert BY_NAME["changelevel"].risk is Risk.DISRUPTIVE


class TestLookup:
    def test_finds_command_from_a_full_line(self) -> None:
        assert lookup("changelevel de_dust2").name == "changelevel"

    def test_unknown_command_is_none(self) -> None:
        # Unknown commands must stay runnable, so lookup returning None is the signal
        # to pass the line through untouched rather than reject it.
        assert lookup("sv_some_future_cvar 1") is None

    def test_handles_empty_and_whitespace(self) -> None:
        assert lookup("") is None
        assert lookup("   ") is None


class TestComplete:
    def test_empty_input_offers_everything(self) -> None:
        assert len(complete("")) == len(COMMANDS)

    def test_prefix_narrows_commands(self) -> None:
        assert complete("bot_") == sorted(n for n in BY_NAME if n.startswith("bot_"))

    def test_completes_map_arguments(self) -> None:
        assert "changelevel de_dust2" in complete("changelevel de_")

    def test_trailing_space_offers_all_choices_for_the_next_arg(self) -> None:
        assert complete("changelevel ") == [f"changelevel {m}" for m in MAPS]

    def test_returns_whole_lines_not_fragments(self) -> None:
        # The UI assigns results straight into the Input, so they must be complete lines.
        for suggestion in complete("changelevel de_"):
            assert suggestion.startswith("changelevel ")

    def test_second_argument_completes_independently(self) -> None:
        # banid takes <minutes> <userid>; only the first has choices.
        assert "banid 30" in complete("banid 3")
        assert complete("banid 30 ") == []

    def test_no_choices_means_no_suggestions(self) -> None:
        assert complete("say ") == []

    def test_unknown_command_offers_nothing(self) -> None:
        assert complete("nonsense_command foo") == []

    def test_past_the_last_argument_offers_nothing(self) -> None:
        assert complete("changelevel de_dust2 extra ") == []
