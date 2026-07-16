"""Config + credential-storage tests.

Every test redirects XDG_CONFIG_HOME to a tmp dir and fakes the keyring, so nothing
here touches the developer's real config or their actual OS keychain.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cs2_admin import config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path


class FakeKeyring:
    """Stands in for the OS keychain."""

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
        del self.store[(service, key)]  # raises when absent, like the real thing


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> FakeKeyring:
    import sys

    fake = FakeKeyring()
    monkeypatch.setitem(sys.modules, "keyring", fake)
    return fake


class TestConfigFile:
    def test_defaults_when_absent(self) -> None:
        assert config.load() == config.Config()

    def test_roundtrip(self) -> None:
        config.save(config.Config(last_host="a.example:27015", remember_password=True))
        loaded = config.load()
        assert loaded.last_host == "a.example:27015"
        assert loaded.remember_password is True

    def test_lives_under_xdg_config_home(self, isolated_config: Path) -> None:
        config.save(config.Config(last_host="x"))
        assert (isolated_config / "cs2-admin" / "config.json").exists()

    def test_file_is_owner_only(self) -> None:
        config.save(config.Config(last_host="x"))
        assert config.config_file().stat().st_mode & 0o077 == 0

    def test_corrupt_file_degrades_to_defaults(self) -> None:
        config.config_dir().mkdir(parents=True, exist_ok=True)
        config.config_file().write_text("{not json")
        # A hand-edited typo must cost you the saved host, not the whole app.
        assert config.load() == config.Config()

    def test_non_dict_json_degrades(self) -> None:
        config.config_dir().mkdir(parents=True, exist_ok=True)
        config.config_file().write_text("[1, 2, 3]")
        assert config.load() == config.Config()

    def test_unknown_keys_are_ignored(self) -> None:
        config.config_dir().mkdir(parents=True, exist_ok=True)
        config.config_file().write_text(json.dumps({"last_host": "h", "from_future": 1}))
        assert config.load().last_host == "h"

    def test_password_is_never_written_to_the_config_file(self, fake_keyring: FakeKeyring) -> None:
        """The whole point of the split. Guard it explicitly."""
        config.save(config.Config(last_host="h.example:27015", remember_password=True))
        config.set_password("h.example:27015", "super-secret-value")
        assert "super-secret-value" not in config.config_file().read_text()


class TestPasswordStore:
    def test_roundtrip(self, fake_keyring: FakeKeyring) -> None:
        assert config.set_password("h:27015", "pw") is True
        assert config.get_password("h:27015") == "pw"

    def test_keyed_by_host(self, fake_keyring: FakeKeyring) -> None:
        config.set_password("a:27015", "pw-a")
        config.set_password("b:27015", "pw-b")
        assert config.get_password("a:27015") == "pw-a"
        assert config.get_password("b:27015") == "pw-b"

    def test_missing_host_is_none(self, fake_keyring: FakeKeyring) -> None:
        assert config.get_password("never-stored") is None

    def test_forget_removes_it(self, fake_keyring: FakeKeyring) -> None:
        config.set_password("h:27015", "pw")
        config.forget_password("h:27015")
        assert config.get_password("h:27015") is None

    def test_forget_is_safe_when_nothing_stored(self, fake_keyring: FakeKeyring) -> None:
        config.forget_password("h:27015")  # must not raise

    def test_empty_inputs_are_rejected(self, fake_keyring: FakeKeyring) -> None:
        assert config.set_password("", "pw") is False
        assert config.set_password("h", "") is False
        assert config.get_password("") is None


class TestNoKeyringBackend:
    """Headless Linux has no Secret Service. Degrade, don't crash, don't go plaintext."""

    @pytest.fixture(autouse=True)
    def broken_keyring(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import sys

        class Exploding:
            def get_password(self, *_: object) -> str:
                raise RuntimeError("no backend")

            def set_password(self, *_: object) -> None:
                raise RuntimeError("no backend")

            def delete_password(self, *_: object) -> None:
                raise RuntimeError("no backend")

        monkeypatch.setitem(sys.modules, "keyring", Exploding())

    def test_set_reports_failure_rather_than_raising(self) -> None:
        assert config.set_password("h", "pw") is False

    def test_get_returns_none(self) -> None:
        assert config.get_password("h") is None

    def test_forget_does_not_raise(self) -> None:
        config.forget_password("h")

    def test_config_file_still_works(self) -> None:
        config.save(config.Config(last_host="h"))
        assert config.load().last_host == "h"
