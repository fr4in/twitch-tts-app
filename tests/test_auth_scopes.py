from __future__ import annotations

from pathlib import Path

from tts_app.twitch.auth import REQUIRED_SCOPES, TokenStore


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
