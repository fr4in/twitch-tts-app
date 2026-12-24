from __future__ import annotations

from pathlib import Path

import pytest

from tts_app.twitch.auth import (
    REQUIRED_SCOPES,
    TokenStore,
    normalize_scope_groups,
    requested_scopes,
)


def test_token_store_separates_required_and_extra_scopes(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "login": "tester",
            "scopes": [
                "user:read:chat",
                "chat:read",
                "channel:manage:broadcast",
                "moderator:manage:chat_messages",
            ],
        }
    )
    info = store.info()
    assert info["authorized"] is True
    assert info["required_scopes"] == REQUIRED_SCOPES == ["user:read:chat", "chat:read"]
    assert info["extra_scopes"] == [
        "channel:manage:broadcast",
        "moderator:manage:chat_messages",
    ]
    assert info["scope_groups"]["chat"]["granted"] is True
    assert info["scope_groups"]["channel_points"]["granted"] is False
    assert info["scope_groups"]["channel_points"]["missing"] == ["channel:read:redemptions"]

    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "scopes": ["user:read:chat", "chat:read"],
        }
    )
    clean = store.info()
    assert clean["authorized"] is True
    assert clean["extra_scopes"] == []

    # Без chat:read (нужен для IRC-first-msg) токен не считается готовым.
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "scopes": ["user:read:chat"],
        }
    )
    assert store.info()["authorized"] is False


def test_optional_channel_points_scope_keeps_token_authorized(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens.json")
    store.save(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "scopes": ["user:read:chat", "chat:read", "channel:read:redemptions"],
        }
    )
    info = store.info()
    assert info["authorized"] is True
    assert info["scope_groups"]["channel_points"]["granted"] is True
    assert info["scope_groups"]["channel_points"]["missing"] == []
    # Известный опциональный скоуп не считается чужим «лишним».
    assert info["extra_scopes"] == []


def test_scope_group_helpers() -> None:
    assert normalize_scope_groups(["channel_points", " Channel_Points ", ""]) == [
        "channel_points"
    ]
    assert requested_scopes(["channel_points"]) == [
        "user:read:chat",
        "chat:read",
        "channel:read:redemptions",
    ]
    assert requested_scopes() == REQUIRED_SCOPES
    with pytest.raises(ValueError, match="Неизвестная группа"):
        requested_scopes(["unknown_group"])
