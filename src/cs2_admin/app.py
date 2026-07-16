"""Textual application shell."""

from __future__ import annotations

from textual import work
from textual.app import App

from .client import CS2Client
from .screens.connect import ConnectScreen
from .screens.dashboard import DashboardScreen


class CS2AdminApp(App[None]):
    """Connect, then administer."""

    TITLE = "cs2-admin"
    theme = "textual-dark"

    def __init__(self, host: str = "", password: str = "") -> None:
        super().__init__()
        self._host = host
        self._password = password
        self.client: CS2Client | None = None

    def on_mount(self) -> None:
        self.start()

    @work
    async def start(self) -> None:
        """Show the connection screen, then hand its client to the dashboard.

        Must be a worker: push_screen_wait suspends until the screen dismisses, and
        awaiting that directly from on_mount blocks the message pump - Textual raises
        NoActiveWorker rather than deadlock.
        """
        client = await self.push_screen_wait(ConnectScreen(self._host, self._password))
        if client is None:
            self.exit()
            return
        self.client = client
        await self.push_screen(DashboardScreen(client))

    async def on_unmount(self) -> None:
        if self.client is not None:
            await self.client.close()
