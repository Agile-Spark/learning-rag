from __future__ import annotations

import pytest

from rag_agent.identity.names import UsernameError, normalize_username
from rag_agent.identity.passwords import (
    PasswordError,
    hash_password,
    validate_password,
    verify_password,
)


def test_username_normalization() -> None:
    display, key = normalize_username("  Admin ")
    assert display == "Admin" and key == "admin"
    with pytest.raises(UsernameError):
        normalize_username("   ")


def test_password_hash_roundtrip() -> None:
    hashed = hash_password("password12")
    assert hashed != "password12"
    assert verify_password(hashed, "password12")
    assert not verify_password(hashed, "password13")
    with pytest.raises(PasswordError):
        validate_password("short")
