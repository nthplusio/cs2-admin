"""Connection screen: host + password, validate, hand back a live client."""

from __future__ import annotations

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Center, Middle, Vertical
from textual.screen import Screen
from textual.widgets import Button, Checkbox, Footer, Header, Input, Label

from .. import config
from ..client import CS2Client, Target
from ..rcon import RconAuthError, RconConnectionError


class ConnectScreen(Screen[CS2Client]):
    """Prompts for a server and password, and dismisses with a connected client.

    Typed as Screen[CS2Client]: the connected client IS this screen's return value, so
    the app can `await push_screen_wait(...)` and get either a client or nothing. That
    keeps connection state out of global scope.
    """

    CSS = """
    ConnectScreen { align: center middle; }

    #box {
        width: 60;
        height: auto;
        border: round $primary;
        padding: 1 2;
        background: $surface;
    }
    #title { text-style: bold; width: 100%; text-align: center; padding-bottom: 1; }
    #error { color: $error; width: 100%; text-align: center; height: auto; }
    #hint { color: $text-muted; width: 100%; text-align: center; }
    Input { margin-bottom: 1; }
    #remember { margin-bottom: 1; }
    #connect { width: 100%; }
    LoadingIndicator { height: 1; }
    """

    BINDINGS = [("escape", "app.quit", "Quit")]

    def __init__(self, host: str = "", password: str = "") -> None:
        super().__init__()
        # CLI flags win over remembered values: an explicit --host is a deliberate
        # override and should not be silently replaced by whatever was saved.
        saved = config.load()
        self._config = saved
        self._initial_host = host or saved.last_host
        self._initial_password = password or (
            config.get_password(self._initial_host) if saved.remember_password else ""
        )
        self._can_remember = config.keyring_available()

    def compose(self) -> ComposeResult:
        yield Header()
        with Middle(), Center(), Vertical(id="box"):
            yield Label("Connect to a CS2 server", id="title")
            yield Input(
                value=self._initial_host,
                placeholder="host or host:port  (e.g. cs2.example.io:27015)",
                id="host",
            )
            yield Input(
                value=self._initial_password,
                placeholder="RCON password",
                password=True,
                id="password",
            )
            yield Checkbox(
                "Remember password (OS keychain)"
                if self._can_remember
                else "Remember password (no keychain available)",
                value=self._config.remember_password and self._can_remember,
                disabled=not self._can_remember,
                id="remember",
            )
            yield Button("Connect", variant="primary", id="connect")
            yield Label("", id="error")
            yield Label("Enter to connect · Esc to quit", id="hint")
        yield Footer()

    def on_mount(self) -> None:
        # Land on the first field that still needs input.
        if not self._initial_host:
            target = "#host"
        elif not self._initial_password:
            target = "#password"
        else:
            target = "#connect"  # everything remembered - just hit Enter
        self.query_one(target).focus()

    @on(Input.Submitted)
    @on(Button.Pressed, "#connect")
    def handle_submit(self) -> None:
        self.attempt_connection()

    def _set_error(self, message: str) -> None:
        self.query_one("#error", Label).update(message)

    def _set_busy(self, busy: bool) -> None:
        self.query_one("#connect", Button).disabled = busy
        self.query_one("#host", Input).disabled = busy
        self.query_one("#password", Input).disabled = busy

    @work(exclusive=True)
    async def attempt_connection(self) -> None:
        """Validate input and connect.

        A @work worker, not a plain handler: connecting blocks on the network, and the
        UI must stay responsive (and show an error) rather than freeze. exclusive=True
        means mashing Enter cancels the in-flight attempt instead of stacking them up.
        """
        host_text = self.query_one("#host", Input).value
        password = self.query_one("#password", Input).value

        try:
            target = Target.parse(host_text)
        except ValueError as exc:
            self._set_error(str(exc))
            self.query_one("#host", Input).focus()
            return

        if not password:
            self._set_error("RCON password is required")
            self.query_one("#password", Input).focus()
            return

        self._set_error("")
        self._set_busy(True)
        client = CS2Client(target, password)
        try:
            await client.connect()
        except RconAuthError:
            self._set_error("Password rejected by the server")
            self._set_busy(False)
            self.query_one("#password", Input).focus()
            return
        except RconConnectionError as exc:
            self._set_error(str(exc))
            self._set_busy(False)
            return

        self._remember(target, password)
        self.dismiss(client)

    def _remember(self, target: Target, password: str) -> None:
        """Persist the connection - only ever called AFTER a successful connect.

        Saving on success only means a typo'd password can never be stored, and the
        keychain never accumulates junk from failed attempts.
        """
        remember = self._can_remember and self.query_one("#remember", Checkbox).value
        host = str(target)

        config.save(config.Config(last_host=host, remember_password=remember))

        if remember:
            config.set_password(host, password)
        else:
            # Unticking the box must actively erase a previously-stored password,
            # not merely stop writing a new one.
            config.forget_password(host)
