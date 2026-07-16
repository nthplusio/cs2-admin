# cs2-admin

A terminal UI for administering a **Counter-Strike 2** dedicated server over RCON — live status, a command console with type-ahead, and confirmation prompts for the commands that can ruin someone's round.

> **Why this exists:** CS2's in-game console *cannot* run RCON. Valve never reimplemented the client-side `rcon` command for Source 2. The `rcon_password` cvar still exists, so it silently accepts your password and does nothing — there is no `rcon` command to consume it. The **server's** RCON works fine; it just needs a client. This is that client.

```
┌ STATUS ─────────┬──────────────────────────────────────────────┐
│ Server  NthPlus │ > changelevel de_mirage                      │
│ Map     inferno │ disruptive: Change map, keeping scores       │
│ Players 3       │ run changelevel de_mirage? (y/n)             │
│ Bots    0       │                                              │
│ Public  71.x:27015                                             │
├ COMMANDS ───────┤                                              │
│ inspect         │                                              │
│   status        ├──────────────────────────────────────────────┤
│   users         │ changelevel de_│                             │
└─────────────────┴──────────────────────────────────────────────┘
```

## Install

Requires Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/nthplusio/cs2-admin
cd cs2-admin
uv sync
```

## Use

Launch the TUI and fill in the connection screen:

```bash
uv run cs2-admin
```

Prefill it (both optional — the screen still appears):

```bash
uv run cs2-admin --host cs2.example.io:27015
```

One-shot, for scripts and pipes — no TUI:

```bash
uv run cs2-admin --host cs2.example.io --exec "status"
echo "$RCON_PW" | uv run cs2-admin --host cs2.example.io --password-stdin --exec "bot_quota 0"
```

Prefer `--password-stdin` over `--password` in anything automated: `--password` puts the
secret in `argv`, where `ps` can see it.

### Remembering a connection

The connection screen remembers the **last host** automatically, and the **password** if
you tick *Remember password*. Next launch, both are prefilled — press Enter to connect.

The two are stored differently, on purpose:

| What | Where | Why |
|---|---|---|
| Host | `~/.config/cs2-admin/config.json` (`0600`) | Not a secret. Readable, editable, safe to sync. |
| Password | **OS keychain**, keyed by host | macOS Keychain / Windows Credential Locker / Linux Secret Service, via `keyring`. |

**The password is never written to the config file** — not even at `chmod 600`. Any
process running as you could read it, it would land in backups, and a synced config
directory would push it to the cloud. Because it is keyed by host, several servers can be
remembered at once.

Saving happens **only after a successful connect**, so a typo'd password is never stored.
Unticking the box **erases** any password already saved for that host. `--host`/`--password`
override remembered values without overwriting them.

On a machine with no keychain backend (typically headless Linux), the checkbox is disabled
and reads *"no keychain available"* — it degrades to not remembering rather than silently
writing plaintext. The host is still remembered.

To clear everything:

```bash
rm ~/.config/cs2-admin/config.json
python -c "import keyring; keyring.delete_password('cs2-admin', 'cs2.example.io:27015')"
```

### Keys

| Key | Action |
|---|---|
| `Tab` | Complete; opens the list when ambiguous |
| `→` | Accept the inline (ghost-text) suggestion |
| `↑` / `↓` | Command history |
| `Ctrl-R` | Refresh status now |
| `Ctrl-L` | Clear the log |
| `?` or `help` | Full command reference |
| `Esc` | Hide completions |
| `Ctrl-C` | Quit |

Status auto-refreshes every 5s, and immediately after any state-changing command.

Commands marked **disruptive** (map changes, restarts) or **destructive** (`kickid`,
`banid`, `quit`) ask for `y/n` first. Anything not in the registry is still sent
through verbatim — the tool never blocks a command CS2 supports.

## Layout

Each module has one job, so the TUI can be replaced or scripted against without
touching protocol code:

| Module | Responsibility |
|---|---|
| `rcon.py` | Async Source RCON transport. Framing, auth, multi-packet reassembly. No CS2 knowledge, no deps. |
| `parsers.py` | CS2 console output → dataclasses. All the regex lives here. |
| `client.py` | `Target` parsing + typed helpers (`status()`, `get_cvar()`) + reconnect. |
| `config.py` | Remembered host (JSON) + password (OS keychain). Never mixes the two. |
| `commands.py` | The command registry — **single source of truth** for completion, help, and risk. |
| `screens/` | Textual UI. Reads the registry; hard-codes no command names. |
| `cli.py` | Argument parsing; TUI vs one-shot. |

**Adding a command** means adding one `Command` to `COMMANDS` in `commands.py`.
Completion, help, and the confirmation prompt all follow automatically.

```python
Command(
    "mp_timelimit",
    "Match time limit in minutes",
    "rules",
    (Arg("minutes", "0 = unlimited"),),
)
```

## Notable CS2 quirks

Documented because they're non-obvious and cost real debugging time:

- **Never send the sentinel back-to-back with the command.** This one is nasty: CS2's
  RCON reads a TCP *stream*, and if the command and the end-of-response sentinel land in
  the **same TCP segment**, it stamps **both** replies with the **last** id it parsed.
  The real output then comes back wearing the sentinel's id, and an id-matching drain
  discards it as the end marker — every command silently returns `""`. Verified against
  CS2 1.41.7.0:

  | how the two packets are sent | server's reply ids |
  |---|---|
  | two separate `send()`s | `id=2` (1422 B output), `id=3` (echo) ✅ |
  | coalesced into one segment | **`id=3` (1422 B output)**, `id=3` (echo) ❌ |

  `asyncio` merges consecutive `write()` calls by default, so this is the *normal* case,
  not an edge case. `rcon._drain` therefore sends the sentinel only **after** the first
  response packet arrives.
- **`status` output has two tables after the key/value block.** The **map name appears
  only in the spawngroup dump**, tagged `mapload` — there is no `map :` field. The
  **players table comes after the spawngroups**, so truncating output at the spawngroup
  block hides it entirely (which is how it briefly got documented here as absent). `id`
  in that table is the userid `kickid`/`banid` want.
- **`(0 max)` is a lie.** CS2 reports zero max players even on a 10-slot server, so
  `max_players` is treated as unknown rather than displayed as 0.
- **A2S reports `password not required`** on a password-protected server. That's a
  known Valve bug, not a misconfiguration.
- **Idle RCON connections get dropped**, so `CS2Client.execute` reconnects once and
  retries rather than surfacing an error the user can't act on.

## Develop

```bash
uv run pytest          # tests
uv run ruff check .    # lint
```

The RCON tests run against a **real in-process asyncio RCON server**, not mocks — a
mock would encode assumptions about the protocol and pass even if the framing were
wrong. The parser tests use **genuine captured output** from a CS2 1.41.7.0 server for
the same reason.

## License

MIT
