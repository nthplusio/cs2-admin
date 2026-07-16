"""Remembering the last connection.

Split deliberately by sensitivity:

  * The host goes in a plain JSON file under XDG config. It is not a secret, and
    keeping it in a readable file makes it easy to inspect, edit, or sync.
  * The password goes in the OS keychain (macOS Keychain / Windows Credential
    Locker / Linux Secret Service), keyed by host, via `keyring`.

A password is deliberately NEVER written to the config file, even at chmod 600: any
process running as the user could read it, it would land in backups, and a synced
config directory would push it to the cloud. If no keychain backend is available -
common on headless Linux - we degrade to not remembering, and say so, rather than
silently falling back to plaintext.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

SERVICE = "cs2-admin"


def config_dir() -> Path:
    """XDG config dir, honouring XDG_CONFIG_HOME (which also makes this testable)."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    return root / "cs2-admin"


def config_file() -> Path:
    return config_dir() / "config.json"


@dataclass
class Config:
    """What we remember between runs. Never contains a password."""

    last_host: str = ""
    remember_password: bool = False


def load() -> Config:
    """Read the config. A missing or corrupt file is not an error - we just forget.

    Config is a convenience, so it must never be able to stop the app starting; a
    hand-edited file with a typo should cost you your saved host, nothing more.
    """
    try:
        data = json.loads(config_file().read_text())
    except (OSError, json.JSONDecodeError):
        return Config()
    if not isinstance(data, dict):
        return Config()
    known = {f: data[f] for f in Config.__dataclass_fields__ if f in data}
    try:
        return Config(**known)
    except TypeError:
        return Config()


def save(config: Config) -> None:
    """Persist the config, best-effort. Never raises."""
    try:
        config_dir().mkdir(parents=True, exist_ok=True)
        path = config_file()
        path.write_text(json.dumps(asdict(config), indent=2) + "\n")
        path.chmod(0o600)  # no secrets in here, but it is still the user's business
    except OSError:
        pass


# -- password storage -------------------------------------------------------------
#
# keyring is imported lazily and every call is guarded: the library raises when no
# backend exists (headless Linux), and that must degrade to "can't remember" rather
# than taking the app down.


def keyring_available() -> bool:
    """True if a real keychain backend is present.

    Identified by module name rather than `isinstance` against
    `keyring.backends.fail.Keyring`: importing that private path couples us to
    keyring's internals and makes the backend awkward to substitute in tests.
    """
    try:
        import keyring

        backend = keyring.get_keyring()
    except Exception:
        return False
    return type(backend).__module__ != "keyring.backends.fail"


def get_password(host: str) -> str | None:
    if not host:
        return None
    try:
        import keyring

        return keyring.get_password(SERVICE, host)
    except Exception:
        return None


def set_password(host: str, password: str) -> bool:
    """Store the password for `host`. False if no keychain accepted it."""
    if not host or not password:
        return False
    try:
        import keyring

        keyring.set_password(SERVICE, host, password)
        return True
    except Exception:
        return False


def forget_password(host: str) -> None:
    if not host:
        return
    try:
        import keyring

        keyring.delete_password(SERVICE, host)
    except Exception:
        pass  # nothing stored, or no backend - either way there's nothing to do
