"""Dashboard: live server status, console log, and a completing command input."""

from __future__ import annotations

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.reactive import reactive
from textual.screen import Screen
from textual.suggester import Suggester
from textual.widgets import DataTable, Footer, Header, Input, Label, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from ..client import CS2Client
from ..commands import COMMANDS, Risk, complete, lookup
from ..parsers import ServerStatus
from ..rcon import RconError

REFRESH_SECONDS = 5.0


class CommandSuggester(Suggester):
    """Inline ghost-text completion, backed by the command registry."""

    def __init__(self) -> None:
        # case_sensitive=False would lowercase suggestions; CS2 cvars are lowercase
        # anyway, and we want the suggestion echoed back verbatim.
        super().__init__(use_cache=False, case_sensitive=True)

    async def get_suggestion(self, value: str) -> str | None:
        matches = complete(value)
        return matches[0] if matches else None


class StatusPanel(Static):
    """Left-hand pane showing the most recent snapshot."""

    status: reactive[ServerStatus | None] = reactive(None)
    error: reactive[str] = reactive("")

    def render(self) -> str:
        if self.error:
            return f"[red]{self.error}[/]"
        if self.status is None:
            return "[dim]polling…[/]"

        s = self.status
        rows = [
            ("Server", s.hostname or "?"),
            ("Map", s.map or "?"),
            ("Players", str(s.humans)),
            ("Bots", str(s.bots)),
            ("Public", s.public_address or "—"),
            ("Version", (s.version or "?").split("/")[0]),
            ("OS", s.os_type or "?"),
        ]
        if s.hibernating:
            rows.append(("State", "[yellow]hibernating[/]"))
        return "\n".join(f"[dim]{k:<8}[/] {v}" for k, v in rows)


class DashboardScreen(Screen[None]):
    """Main admin view."""

    CSS = """
    #body { height: 1fr; }
    #sidebar {
        width: 34;
        border-right: solid $primary;
        padding: 1;
        /* The command list is long, so the sidebar scrolls. Keep the scrollbar at 1
           column: the default 2-col block glyphs are visually noisy in a narrow pane. */
        overflow-y: auto;
        scrollbar-size-vertical: 1;
    }
    #sidebar-title, #help-title, #players-title { text-style: bold; color: $accent; }
    StatusPanel { height: auto; padding-bottom: 1; }
    /* overflow-x hidden: a long player name would otherwise grow a horizontal
       scrollbar inside the narrow sidebar, whose glyphs read as screen corruption. */
    #players { height: auto; max-height: 12; overflow-x: hidden; }
    #help { height: auto; color: $text-muted; }
    #main { width: 1fr; }
    RichLog { height: 1fr; padding: 0 1; }

    /* Two rules here, both learned the hard way:
       1. Never set a PARTIAL border (border-top: ...) on Input or OptionList. Both
          ship a full `border: tall ...`, so overriding one edge mixes border styles
          and renders as corruption.
       2. Prefer `round` over Textual's default `tall`. `tall` draws with half-block
          glyphs (▊ ▎ ▔ ▁) which seam or leave gaps in many terminal fonts; `round`
          uses ordinary box-drawing characters that render cleanly everywhere. */
    #completions {
        height: auto;
        max-height: 8;
        display: none;
        border: round $primary;
    }
    #completions.visible { display: block; }
    #prompt { border: round $primary; }
    #prompt:focus { border: round $accent; }
    """

    BINDINGS = [
        ("ctrl+r", "refresh", "Refresh"),
        ("ctrl+l", "clear_log", "Clear"),
        ("escape", "hide_completions", "Hide completions"),
        ("ctrl+c", "app.quit", "Quit"),
    ]

    def __init__(self, client: CS2Client) -> None:
        super().__init__()
        self.client = client
        self._history: list[str] = []
        self._history_index = 0
        self._pending_confirm: str | None = None
        # Set when WE change the prompt (accepting a completion, recalling history) so
        # the resulting Input.Changed doesn't re-open the list we just closed. Consumed
        # by the handler rather than cleared inline: Textual delivers Changed
        # asynchronously, so an inline reset would already have happened by then.
        self._suppress_completions = False

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Label("STATUS", id="sidebar-title")
                yield StatusPanel()
                yield Label("PLAYERS", id="players-title")
                yield DataTable(id="players", cursor_type="row", zebra_stripes=True)
                yield Label("COMMANDS", id="help-title")
                yield Static(self._help_text(), id="help")
            with Vertical(id="main"):
                yield RichLog(highlight=True, markup=True, wrap=True, id="log")
                yield OptionList(id="completions")
                yield Input(
                    placeholder="command…  (Tab completes, ↑/↓ history, ? for help)",
                    suggester=CommandSuggester(),
                    id="prompt",
                )
        yield Footer()

    def _help_text(self) -> str:
        lines: list[str] = []
        for category in dict.fromkeys(c.category for c in COMMANDS):
            lines.append(f"\n[cyan]{category}[/]")
            for command in (c for c in COMMANDS if c.category == category):
                mark = "!" if command.risk is Risk.DESTRUCTIVE else ""
                lines.append(f"  {command.name}{mark}")
        return "\n".join(lines)

    def on_mount(self) -> None:
        self.sub_title = str(self.client.target)
        table = self.query_one("#players", DataTable)
        # Fixed widths: the sidebar is 34 cols, so let the name column absorb the space
        # and be truncated rather than letting the table overflow into a scrollbar.
        table.add_column("id", width=6)
        table.add_column("name", width=17)
        table.add_column("ping", width=4)
        log = self.query_one("#log", RichLog)
        log.write(f"[green]connected[/] to {self.client.target}")
        log.write("[dim]type a command, or `?` for help. Ctrl-R refreshes.[/]")
        log.write("[dim]click a player to prefill `kickid <userid>`.[/]")
        self.query_one("#prompt", Input).focus()
        self.refresh_status()
        self.set_interval(REFRESH_SECONDS, self.refresh_status)

    def _update_players(self, status: ServerStatus) -> None:
        """Repaint the players table.

        Rebuilt wholesale each poll rather than diffed - at 10 slots the cost is
        irrelevant, and it keeps the table honest when players leave.
        """
        table = self.query_one("#players", DataTable)
        table.clear()
        for player in status.players:
            name = f"{player.name} [dim](bot)[/]" if player.is_bot else player.name
            table.add_row(str(player.userid), name, str(player.ping), key=str(player.userid))

    @on(DataTable.RowSelected, "#players")
    def prefill_kick(self, event: DataTable.RowSelected) -> None:
        """Selecting a player prefills a kick rather than running one.

        `kickid` is destructive, so this deliberately stops one step short: it puts the
        command in the prompt and lets the confirm flow do its job.
        """
        if event.row_key.value is None:
            return
        prompt = self.query_one("#prompt", Input)
        prompt.value = f"kickid {event.row_key.value}"
        prompt.action_end()
        prompt.focus()

    # -- status polling ------------------------------------------------------

    @work(exclusive=True, group="status")
    async def refresh_status(self) -> None:
        """Poll `status` in the background.

        exclusive+group means a slow poll can't pile up behind the interval timer: a
        new tick cancels the previous one rather than queueing another round-trip.
        """
        panel = self.query_one(StatusPanel)
        try:
            status = await self.client.status()
        except RconError as exc:
            panel.error = str(exc)
            return
        panel.status = status
        panel.error = ""
        self._update_players(status)

    def action_refresh(self) -> None:
        self.refresh_status()

    def action_clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()

    # -- completions ---------------------------------------------------------

    def _completions(self) -> OptionList:
        return self.query_one("#completions", OptionList)

    @property
    def _completions_open(self) -> bool:
        return self._completions().has_class("visible")

    def _show_completions(self, matches: list[str]) -> None:
        options = self._completions()
        options.clear_options()
        if not matches:
            options.remove_class("visible")
            return
        options.add_options([Option(m, id=m) for m in matches[:20]])
        options.add_class("visible")
        # Start with NOTHING highlighted so Enter still submits what was typed.
        # add_options auto-highlights index 0, which would otherwise hijack Enter and
        # force a second press to actually run the command.
        options.highlighted = None

    def action_hide_completions(self) -> None:
        self._completions().remove_class("visible")

    @on(Input.Changed, "#prompt")
    def update_completions(self, event: Input.Changed) -> None:
        if self._suppress_completions:
            self._suppress_completions = False
            self.action_hide_completions()
            return
        if not event.value.strip():
            self.action_hide_completions()
            return
        self._show_completions(complete(event.value))

    def _apply_completion(self, text: str) -> None:
        prompt = self.query_one("#prompt", Input)
        self._suppress_completions = True
        prompt.value = text
        prompt.action_end()
        self.action_hide_completions()
        prompt.focus()

    @on(OptionList.OptionSelected, "#completions")
    def apply_completion(self, event: OptionList.OptionSelected) -> None:
        self._apply_completion(str(event.option.prompt))

    def _accept_highlighted(self) -> bool:
        """Apply the highlighted completion. False if nothing was highlighted."""
        options = self._completions()
        if options.highlighted is None:
            return False
        option = options.get_option_at_index(options.highlighted)
        self._apply_completion(str(option.prompt))
        return True

    def key_tab(self) -> None:
        """Tab completes to the single best match, or opens the list when ambiguous."""
        prompt = self.query_one("#prompt", Input)
        if not prompt.has_focus:
            return
        matches = complete(prompt.value)
        if len(matches) == 1:
            prompt.value = matches[0] + " "
            prompt.action_end()
            self.action_hide_completions()
        elif matches:
            self._show_completions(matches)

    # -- history / completion navigation --------------------------------------
    #
    # The OptionList never takes focus - the prompt keeps it so you can keep typing -
    # so ↑/↓ are routed here by hand. When the list is open they drive it; otherwise
    # they walk history. Without this the list is mouse-only.

    def key_up(self) -> None:
        if not self.query_one("#prompt", Input).has_focus:
            return
        if self._completions_open:
            self._completions().action_cursor_up()
            return
        if not self._history:
            return
        self._history_index = max(0, self._history_index - 1)
        self._set_prompt(self._history[self._history_index])

    def key_down(self) -> None:
        prompt = self.query_one("#prompt", Input)
        if not prompt.has_focus:
            return
        if self._completions_open:
            self._completions().action_cursor_down()
            return
        if not self._history:
            return
        self._history_index += 1
        if self._history_index >= len(self._history):
            self._history_index = len(self._history)
            self._set_prompt("")
            return
        self._set_prompt(self._history[self._history_index])

    def _set_prompt(self, value: str) -> None:
        prompt = self.query_one("#prompt", Input)
        # Recalling history shouldn't pop the completion list open either.
        self._suppress_completions = True
        prompt.value = value
        prompt.action_end()

    # -- running commands ----------------------------------------------------

    @on(Input.Submitted, "#prompt")
    def submit(self, event: Input.Submitted) -> None:
        # Enter means "take the highlighted completion" only if the user actually
        # arrowed onto one; otherwise it runs what they typed. Nothing is highlighted
        # until ↓ is pressed, so plain type-and-Enter is never intercepted.
        if self._completions_open and self._accept_highlighted():
            return

        line = event.value.strip()
        self.query_one("#prompt", Input).value = ""
        self.action_hide_completions()
        if not line:
            return

        self._history.append(line)
        self._history_index = len(self._history)

        if line in ("?", "help"):
            self._write_help()
            return

        log = self.query_one("#log", RichLog)

        # Confirmation is a plain y/n round-trip through the same prompt: no modal to
        # dismiss, and it keeps the whole interaction in the log where it's auditable.
        if self._pending_confirm is not None:
            pending, self._pending_confirm = self._pending_confirm, None
            if line.lower() in ("y", "yes"):
                self.run_command(pending)
            else:
                log.write("[dim]cancelled[/]")
            return

        command = lookup(line)
        if command is not None and command.needs_confirmation:
            colour = "red" if command.risk is Risk.DESTRUCTIVE else "yellow"
            log.write(f"[{colour}]{command.risk.value}[/]: {command.summary}")
            log.write(f"run [b]{line}[/b]? [dim](y/n)[/]")
            self._pending_confirm = line
            return

        self.run_command(line)

    def _write_help(self) -> None:
        log = self.query_one("#log", RichLog)
        log.write("")
        for category in dict.fromkeys(c.category for c in COMMANDS):
            log.write(f"[cyan]{category}[/]")
            for command in (c for c in COMMANDS if c.category == category):
                mark = " [red](confirm)[/]" if command.needs_confirmation else ""
                log.write(f"  [b]{command.usage}[/b]{mark}\n    [dim]{command.summary}[/]")
        log.write("\n[dim]Unlisted commands are sent through as-is.[/]")

    @work(group="command")
    async def run_command(self, line: str) -> None:
        log = self.query_one("#log", RichLog)
        log.write(f"\n[cyan]>[/] {line}")
        try:
            output = await self.client.execute(line)
        except RconError as exc:
            log.write(f"[red]{exc}[/]")
            return
        log.write(output or "[dim](no output)[/]")

        # A command that changes server state should be reflected immediately rather
        # than up to REFRESH_SECONDS later.
        if lookup(line) is not None and line.split(" ", 1)[0] not in (
            "status",
            "users",
            "version",
            "stats",
        ):
            self.refresh_status()
