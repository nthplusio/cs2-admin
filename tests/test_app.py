"""End-to-end TUI tests driven through Textual's Pilot against a real fake server.

These exercise the whole stack - Textual widgets, the async RCON client, and a live
TCP socket - so a regression anywhere between a keystroke and the wire shows up here.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fake_server import PASSWORD, FakeServer
from textual.widgets import Checkbox, DataTable, Input, OptionList, RichLog

from cs2_admin import config
from cs2_admin.app import CS2AdminApp
from cs2_admin.screens.dashboard import DashboardScreen


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Never touch the developer's real config or OS keychain from a test."""

    class FakeKeyring:
        def __init__(self) -> None:
            self.store: dict[tuple[str, str], str] = {}

        def get_keyring(self):
            # Not keyring.backends.fail, so config.keyring_available() sees a real backend.
            return self

        def get_password(self, service: str, key: str) -> str | None:
            return self.store.get((service, key))

        def set_password(self, service: str, key: str, value: str) -> None:
            self.store[(service, key)] = value

        def delete_password(self, service: str, key: str) -> None:
            del self.store[(service, key)]

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    fake = FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


STATUS_OUTPUT = """----- Status -----
hostname : Test Server
udp/ip   : 0.0.0.0:27015 (public 203.0.113.5:27015)
os/type  : Linux dedicated
players  : 1 humans, 0 bots (0 max) (not hibernating)
---------spawngroups----
loaded spawngroup(  1)  : SV:  [1: de_dust2 | main lump | mapload]
---------players--------
  id     time ping loss      state   rate adr name
   4    01:23    9    0     active 786432 10.0.0.2:27005 'tester'
#end
"""


@pytest.fixture
async def server():
    s = FakeServer({"status": STATUS_OUTPUT, "bot_quota": "bot_quota = 0"})
    await s.start()
    yield s
    await s.stop()


async def connected_app(server: FakeServer):
    app = CS2AdminApp(host=f"127.0.0.1:{server.port}", password=PASSWORD)
    return app


class TestConnectScreen:
    async def test_bad_password_shows_an_error_and_stays_put(self, server: FakeServer) -> None:
        app = CS2AdminApp(host=f"127.0.0.1:{server.port}", password="wrong")
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            assert "rejected" in str(app.screen.query_one("#error").content).lower()

    async def test_invalid_host_is_reported(self, server: FakeServer) -> None:
        app = CS2AdminApp(host="host:notaport", password=PASSWORD)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            assert "port" in str(app.screen.query_one("#error").content).lower()

    async def test_successful_connect_reaches_the_dashboard(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, DashboardScreen)


class TestRemember:
    """Saving happens only on a successful connect, and only in the right place."""

    async def test_host_is_remembered_after_connecting(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            assert config.load().last_host == f"127.0.0.1:{server.port}"

    async def test_password_saved_to_keychain_when_box_ticked(
        self, server: FakeServer, isolated_config
    ) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            app.screen.query_one("#remember", Checkbox).value = True
            await pilot.press("enter")
            await pilot.pause()
        host = f"127.0.0.1:{server.port}"
        assert isolated_config.store[("cs2-admin", host)] == PASSWORD
        assert config.load().remember_password is True

    async def test_password_never_lands_in_the_config_file(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            app.screen.query_one("#remember", Checkbox).value = True
            await pilot.press("enter")
            await pilot.pause()
        assert PASSWORD not in config.config_file().read_text()

    async def test_unticking_erases_a_stored_password(
        self, server: FakeServer, isolated_config
    ) -> None:
        host = f"127.0.0.1:{server.port}"
        isolated_config.store[("cs2-admin", host)] = "stale-password"
        app = await connected_app(server)
        async with app.run_test() as pilot:
            app.screen.query_one("#remember", Checkbox).value = False
            await pilot.press("enter")
            await pilot.pause()
        # Unticking must actively erase, not merely stop writing.
        assert ("cs2-admin", host) not in isolated_config.store

    async def test_rejected_password_is_not_remembered(
        self, server: FakeServer, isolated_config
    ) -> None:
        """A failed connect must never persist anything - host or password."""
        app = CS2AdminApp(host=f"127.0.0.1:{server.port}", password="wrong")
        async with app.run_test() as pilot:
            app.screen.query_one("#remember", Checkbox).value = True
            await pilot.press("enter")
            await pilot.pause()
        assert isolated_config.store == {}
        assert config.load().last_host == ""

    async def test_saved_values_prefill_the_next_launch(
        self, server: FakeServer, isolated_config
    ) -> None:
        host = f"127.0.0.1:{server.port}"
        config.save(config.Config(last_host=host, remember_password=True))
        isolated_config.store[("cs2-admin", host)] = PASSWORD

        app = CS2AdminApp()  # no flags at all
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.screen.query_one("#host", Input).value == host
            assert app.screen.query_one("#password", Input).value == PASSWORD
            # Everything remembered -> Enter alone should connect.
            await pilot.press("enter")
            await pilot.pause()
            assert isinstance(app.screen, DashboardScreen)

    async def test_cli_flags_override_saved_values(self, server: FakeServer) -> None:
        config.save(config.Config(last_host="saved.example:1234", remember_password=True))
        app = CS2AdminApp(host=f"127.0.0.1:{server.port}", password=PASSWORD)
        async with app.run_test() as pilot:
            await pilot.pause()
            # An explicit --host is deliberate; it must win over whatever was saved.
            assert app.screen.query_one("#host", Input).value == f"127.0.0.1:{server.port}"


class TestDashboard:
    async def test_status_populates_the_players_table(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#players", DataTable)
            assert table.row_count == 1
            assert table.get_row_at(0)[0] == "4"

    async def test_selecting_a_player_prefills_kick_without_running_it(
        self, server: FakeServer
    ) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            await pilot.pause()
            table = app.screen.query_one("#players", DataTable)
            # Focus the table first: enter goes to whatever has focus, and the prompt
            # holds it by default.
            table.focus()
            table.move_cursor(row=0)
            await pilot.press("enter")
            await pilot.pause()
            # Prefilled only - a destructive command must not fire from a click.
            assert app.screen.query_one("#prompt", Input).value == "kickid 4"
            assert "kickid" not in server.received

    async def test_running_a_safe_command_sends_it(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            app.screen.query_one("#prompt", Input).value = "bot_quota"
            await pilot.press("enter")
            await pilot.pause()
            assert "bot_quota" in server.received

    async def test_destructive_command_requires_confirmation(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            app.screen.query_one("#prompt", Input).value = "kickid 4"
            await pilot.press("enter")
            await pilot.pause()
            assert "kickid 4" not in server.received  # waiting on y/n

            app.screen.query_one("#prompt", Input).value = "y"
            await pilot.press("enter")
            await pilot.pause()
            assert "kickid 4" in server.received

    async def test_declining_confirmation_does_not_run(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            app.screen.query_one("#prompt", Input).value = "kickid 4"
            await pilot.press("enter")
            await pilot.pause()
            app.screen.query_one("#prompt", Input).value = "n"
            await pilot.press("enter")
            await pilot.pause()
            assert "kickid 4" not in server.received

    async def test_arrow_keys_drive_the_completion_list(self, server: FakeServer) -> None:
        """↑/↓ must navigate completions without touching the mouse.

        The OptionList never takes focus (the prompt keeps it so you can keep typing),
        so the screen routes ↑/↓ by hand. Regression test: this was mouse-only.
        """
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            options = app.screen.query_one("#completions", OptionList)

            app.screen.query_one("#prompt", Input).value = "bot_"
            await pilot.pause()
            assert options.has_class("visible")
            assert options.highlighted is None  # nothing selected until ↓

            await pilot.press("down")
            await pilot.pause()
            assert options.highlighted == 0

            await pilot.press("down")
            await pilot.pause()
            assert options.highlighted == 1

            await pilot.press("up")
            await pilot.pause()
            assert options.highlighted == 0

    async def test_enter_accepts_the_highlighted_completion(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            app.screen.query_one("#prompt", Input).value = "bot_"
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            # Applied into the prompt, not executed.
            assert app.screen.query_one("#prompt", Input).value.startswith("bot_")
            assert not app.screen.query_one("#completions", OptionList).has_class("visible")

    async def test_enter_without_highlight_runs_the_typed_command(self, server: FakeServer) -> None:
        """Type-and-Enter must not be hijacked by an open completion list."""
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            app.screen.query_one("#prompt", Input).value = "bot_quota"
            await pilot.pause()
            await pilot.press("enter")  # no ↓ first, so it should execute
            await pilot.pause()
            assert "bot_quota" in server.received

    async def test_up_still_walks_history_when_completions_are_closed(
        self, server: FakeServer
    ) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            prompt = app.screen.query_one("#prompt", Input)
            prompt.value = "bot_quota"
            await pilot.press("enter")
            await pilot.pause()
            assert not app.screen.query_one("#completions", OptionList).has_class("visible")
            await pilot.press("up")
            await pilot.pause()
            assert prompt.value == "bot_quota"

    async def test_help_does_not_hit_the_server(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            before = list(server.received)
            app.screen.query_one("#prompt", Input).value = "?"
            await pilot.press("enter")
            await pilot.pause()
            assert server.received == before

    async def test_history_recalls_the_last_command(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            prompt = app.screen.query_one("#prompt", Input)
            prompt.value = "bot_quota"
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("up")
            await pilot.pause()
            assert prompt.value == "bot_quota"

    async def test_clear_log_empties_it(self, server: FakeServer) -> None:
        app = await connected_app(server)
        async with app.run_test() as pilot:
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press("ctrl+l")
            await pilot.pause()
            assert app.screen.query_one("#log", RichLog).lines == []
