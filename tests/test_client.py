"""Target parsing tests — the bit that touches whatever the user pastes in."""

from __future__ import annotations

import pytest

from cs2_admin.client import DEFAULT_PORT, Target


class TestTargetParse:
    def test_bare_host_gets_the_default_port(self) -> None:
        assert Target.parse("cs2.example.io") == Target("cs2.example.io", DEFAULT_PORT)

    def test_host_and_port(self) -> None:
        assert Target.parse("cs2.example.io:27016") == Target("cs2.example.io", 27016)

    def test_ip_address(self) -> None:
        assert Target.parse("10.0.0.14:27015") == Target("10.0.0.14", 27015)

    def test_scheme_is_stripped(self) -> None:
        # The prompt says "url", so someone will paste one eventually.
        assert Target.parse("rcon://cs2.example.io:27015") == Target("cs2.example.io", 27015)

    def test_trailing_path_is_stripped(self) -> None:
        assert Target.parse("http://cs2.example.io:27015/admin") == Target("cs2.example.io", 27015)

    def test_surrounding_whitespace(self) -> None:
        assert Target.parse("  cs2.example.io  ") == Target("cs2.example.io", DEFAULT_PORT)

    @pytest.mark.parametrize("bad", ["", "   ", ":27015"])
    def test_missing_host_is_rejected(self, bad: str) -> None:
        with pytest.raises(ValueError, match="host is required"):
            Target.parse(bad)

    def test_non_numeric_port_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="invalid port"):
            Target.parse("cs2.example.io:abc")

    @pytest.mark.parametrize("port", [0, 65536, 99999])
    def test_out_of_range_port_is_rejected(self, port: int) -> None:
        with pytest.raises(ValueError, match="out of range"):
            Target.parse(f"cs2.example.io:{port}")

    def test_str_roundtrips(self) -> None:
        assert str(Target.parse("cs2.example.io:27015")) == "cs2.example.io:27015"
