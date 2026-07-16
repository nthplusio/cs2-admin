"""Command-line entrypoint.

Two modes:
  cs2-admin                       launch the TUI (prompts for host + password)
  cs2-admin --exec "status"       one-shot, for scripts and pipes

--host/--password only prefill the connection screen; they are never required.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from .app import CS2AdminApp
from .client import CS2Client, Target
from .rcon import RconError


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cs2-admin",
        description="Terminal UI for administering a Counter-Strike 2 server over RCON.",
    )
    parser.add_argument(
        "--host", default="", help="host or host:port (prefills the connect screen)"
    )
    parser.add_argument(
        "--password",
        default="",
        help="RCON password (prefills the connect screen). Prefer --password-stdin.",
    )
    parser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the RCON password from stdin, keeping it out of argv/ps",
    )
    parser.add_argument(
        "--exec",
        metavar="COMMAND",
        help="run one command, print the output, and exit (no TUI)",
    )
    return parser


async def _one_shot(host: str, password: str, command: str) -> int:
    try:
        target = Target.parse(host)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    client = CS2Client(target, password)
    try:
        await client.connect()
        print(await client.execute(command))
    except RconError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        await client.close()
    return 0


def resolve_password(args: argparse.Namespace, *, interactive: bool) -> str | int:
    """Work out the password, or return an exit code explaining why we can't.

    --password-stdin never falls back to a prompt: the caller named their source, so an
    empty read is their bug and must be reported as such. Silently prompting instead
    produces `termios.error: Inappropriate ioctl for device` when stdin is a pipe -
    which is exactly what a piped-in expired credential used to do.
    """
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\n")
        if not password:
            print(
                "error: --password-stdin was given but stdin was empty "
                "(did the credential command fail?)",
                file=sys.stderr,
            )
            return 2
        return password

    if args.password:
        return args.password

    if not interactive:
        print(
            "error: no password. Pass --password-stdin, or --password, "
            "or run without --exec to use the connection screen.",
            file=sys.stderr,
        )
        return 2
    return getpass.getpass("RCON password: ")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.exec:
        if not args.host:
            print("error: --exec requires --host", file=sys.stderr)
            return 2
        password = resolve_password(args, interactive=sys.stdin.isatty())
        if isinstance(password, int):
            return password
        return asyncio.run(_one_shot(args.host, password, args.exec))

    # The TUI prompts for anything missing, so an empty password is fine here.
    password = args.password
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\n")
    CS2AdminApp(host=args.host, password=password).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
