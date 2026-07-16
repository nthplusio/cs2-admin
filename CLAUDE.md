# CLAUDE.md

Guidance for Claude Code (claude.ai/code) working in this repository.

## What This Is

`cs2-admin` — a Textual TUI for administering a Counter-Strike 2 dedicated server over
RCON. Standalone tool; it has no dependency on any particular server.

Related: the server it was written against is deployed from `nthplusio/homelab-proxmox`
(`docker/cs2-server/`). That repo is documentation + infra-as-code only, which is why
this lives here instead.

## Commands

```bash
uv sync                       # install (incl. dev extras via --all-extras)
uv run cs2-admin              # launch the TUI
uv run pytest -q              # tests
uv run ruff check . && uv run ruff format --check .
```

One-shot against a live server, for manual verification:

```bash
op item get 'Counter-Strike 2 Server' --vault Homelab --account my.1password.com \
  --field rcon-password --reveal \
  | uv run cs2-admin --host cs2.example.io:27015 --password-stdin --exec "status"
```

## Architecture

Strict layering — CS2 knowledge lives in `rcon`/`parsers`/`commands`, never in the UI:

| Module | Responsibility |
|---|---|
| `rcon.py` | Async Source RCON transport. Framing, auth, multi-packet drain. No CS2 knowledge, no deps. |
| `parsers.py` | CS2 console output → dataclasses. All regex lives here. |
| `client.py` | `Target` parsing, typed helpers, reconnect-once-on-idle-drop. |
| `config.py` | Remembered host (JSON, XDG) + password (OS keychain via `keyring`). |
| `commands.py` | Command registry — **single source of truth** for completion, help, and risk. |
| `screens/` | Textual UI. Reads the registry; **hard-codes no command names**. |
| `cli.py` | Arg parsing; TUI vs `--exec` one-shot. |

**Adding a command** = one `Command` entry in `COMMANDS`. Completion, help, and the
confirm prompt all follow. Do not special-case commands in the UI.

### Why the RCON transport is hand-rolled rather than a dependency

Asked and answered before building, so don't re-litigate it without new information:

- **`rcon` (conqp/rcon)** is the only PyPI lib with documented Source-RCON + CS2 support,
  but it was **archived by its owner in July 2025** — read-only, no future fixes, no
  confirmed successor fork. Depending on it means vendoring it anyway.
- **`python-valve`** is explicitly dead per its own README. `pysrcds` last released 2017.
- Generic clients are exactly where CS2's packet-coalescing id bug bites (multi-packet
  framing defects in Source RCON clients are a known, reported class of problem). We'd
  have had to patch a frozen dependency to fix it.
- Our transport is ~170 lines, dependency-free, and directly tested against a real socket.

**`python-a2s`** is a reasonable *addition* if richer player data is ever wanted (score,
duration, no text parsing). It cannot replace the `status` parser: **A2S does not expose
`userid`**, which is what `kickid`/`banid` need. Player-list parsing has to stay on RCON.

Unknown commands are deliberately passed through verbatim — the registry drives help and
safety, it is not an allow-list.

## Hard-won gotchas

- **CS2 mis-attributes RCON ids when packets are coalesced.** If the command and the
  end-of-response sentinel arrive in one TCP segment, CS2 stamps BOTH replies with the
  LAST id it parsed → the output wears the sentinel's id and an id-matching drain throws
  it away, returning `""` for every command. `asyncio` coalesces consecutive `write()`s
  by default, so this is the default behaviour, not an edge case. **`_drain` must send
  the sentinel only after the first response packet arrives.** Verified on 1.41.7.0; see
  the table in README.md. A synchronous client with two `sendall()`s never hits this,
  which is why porting one to asyncio *introduces* the bug.
- **The fake server in tests is well-behaved and will NOT catch that.** `CoalescingBugServer`
  in `tests/fake_server.py` deliberately models the defect. Keep it.
- **`status` has two tables after the key/values.** Map name only appears in the
  spawngroup dump tagged `mapload` (there is no `map :` field). The players table comes
  **after** the spawngroups — truncating output at spawngroups hides it, which is how it
  was briefly mis-documented as "CS2 dropped the player table". It did not.
- **`(0 max)` in the players line is wrong** even on a 10-slot server → treat 0 as unknown.
- **Textual `$variables` work in CSS, not in Rich markup.** `[$success]…[/]` inside a
  `RichLog.write` or `Static.render` raises `MarkupError`. Use `[green]`/`[red]`/`[dim]`
  in markup; keep `$primary`/`$accent` for CSS only.
- **`push_screen_wait` must run inside a worker.** Awaiting it directly from `on_mount`
  raises `NoActiveWorker` and the app dies on launch. `App.start` is `@work` for this
  reason. Unit tests will not catch it — the Pilot tests in `test_app.py` do.
- **Textual is 8.x here, not 1.x.** `Label.content`, not `.renderable`. Much online
  guidance targets 1.x/2.x.
- **CS2's in-game console cannot run RCON at all.** Valve never reimplemented the
  client-side `rcon` command for Source 2; `rcon_password` still exists and silently does
  nothing. That gap is this tool's entire reason to exist — don't "fix" it by telling
  users to use the game console.

## Credential storage rules

- **A password NEVER goes in the config file**, even at chmod 600. Host → JSON; password
  → OS keychain via `keyring`, keyed by host. `test_config.py` asserts this explicitly;
  don't relax it for convenience.
- **Only persist after a successful connect.** Saving earlier would store typos and fill
  the keychain with junk from failed attempts.
- **Unticking "remember" must actively erase**, not just stop writing.
- **No keychain backend (headless Linux) must degrade, not crash and not go plaintext.**
  Every `keyring` call is guarded; `keyring_available()` identifies the fail backend by
  module name rather than importing `keyring.backends.fail` (that private path couples us
  to internals and is awkward to fake).
- Tests MUST redirect `XDG_CONFIG_HOME` to a tmp dir and fake `sys.modules["keyring"]`.
  Never touch the developer's real config or actual keychain from a test.

## Testing philosophy

- RCON tests run against a **real in-process asyncio server**, not mocks. A mock encodes
  assumptions about the protocol and passes even when the framing is wrong.
- Parser fixtures are **genuine captured output** from a real CS2 server. Do not hand-write
  them; do not reformat them (hence the `E501` per-file ignore on `test_parsers.py`).
- TUI tests use Textual's **Pilot** and drive the real widgets against a real socket.
  Both real bugs found during initial development (`NoActiveWorker`, `MarkupError`) were
  invisible to unit tests and to the linter.
- **Verify against the live server before claiming something works.** The coalescing bug
  passed 60 unit tests, a clean lint, and a working `--exec` path before a real server
  exposed it.
