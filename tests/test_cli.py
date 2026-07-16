"""CLI argument-resolution tests.

Regression coverage for a real bug: piping an *expired* credential in via
--password-stdin produced an empty password, fell through to getpass(), and crashed
with `termios.error: Inappropriate ioctl for device` because stdin was a pipe. The
user saw a traceback instead of "your password was empty".
"""

from __future__ import annotations

import io

import pytest

from cs2_admin.cli import build_parser, main, resolve_password


def parse(*argv: str):
    return build_parser().parse_args(list(argv))


class TestResolvePassword:
    def test_reads_from_stdin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO("hunter2\n"))
        assert resolve_password(parse("--password-stdin"), interactive=False) == "hunter2"

    def test_empty_stdin_is_an_error_not_a_prompt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        # Must NOT reach getpass: that raises termios.error on a pipe.
        monkeypatch.setattr("getpass.getpass", lambda *_: pytest.fail("getpass must not be called"))
        assert resolve_password(parse("--password-stdin"), interactive=False) == 2

    def test_stdin_beats_the_password_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO("from-stdin\n"))
        args = parse("--password-stdin", "--password", "from-flag")
        assert resolve_password(args, interactive=False) == "from-stdin"

    def test_password_flag(self) -> None:
        assert resolve_password(parse("--password", "hunter2"), interactive=False) == "hunter2"

    def test_no_password_non_interactive_is_an_error(self) -> None:
        assert resolve_password(parse(), interactive=False) == 2

    def test_no_password_interactive_prompts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("getpass.getpass", lambda *_: "typed")
        assert resolve_password(parse(), interactive=True) == "typed"

    def test_trailing_newline_is_stripped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("sys.stdin", io.StringIO("hunter2\n"))
        assert resolve_password(parse("--password-stdin"), interactive=False) == "hunter2"


class TestMain:
    def test_exec_without_host_is_rejected(self) -> None:
        assert main(["--exec", "status"]) == 2

    def test_exec_with_empty_stdin_password_exits_cleanly(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The exact scenario that used to produce a termios traceback.
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        assert main(["--host", "example.io", "--password-stdin", "--exec", "status"]) == 2
