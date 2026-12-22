from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from tts_app.users import UserStore


def test_legacy_migration_and_crud(tmp_path: Path) -> None:
    legacy = tmp_path / "users.json"
    legacy.write_text(
        json.dumps(
            {
                "whitelist": {
                    "TestViewer": {
                        "level": "whitelist",
                        "voice": "piper_denis",
                        "speak_nick": False,
                        "no_command": True,
                    },
                    "Other": {"voices": ["irina"], "speak_nick": True},
                }
            }
        ),
        encoding="utf-8",
    )
    store = UserStore(tmp_path / "tts.db")
    assert store.migrate_legacy(legacy) == 2
    # повторный вызов ничего не дублирует
    assert store.migrate_legacy(legacy) == 0
    viewer = store.get_user("testviewer")
    assert viewer is not None
    assert viewer.voice == "denis"
    assert viewer.no_command is True
    other = store.get_user("other")
    assert other is not None
    assert other.voice == "irina"
    assert other.speak_nick is True
    assert other.level == "whitelist"

    store.set_user("NewUser", level="vip", voice="natasha", speak_nick=True, no_command=False)
    assert store.get_user("newuser").voice == "natasha"
    assert len(store.list_users()) == 3
    assert store.remove_user("newuser") is True
    assert store.remove_user("newuser") is False
    store.close()


def test_legacy_migration_failure_does_not_mark_done_and_retries(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    legacy = tmp_path / "users.json"
    legacy.write_text("{broken", encoding="utf-8")
    store = UserStore(tmp_path / "tts.db")
    with caplog.at_level(logging.WARNING):
        assert store.migrate_legacy(legacy) == 0
    assert store._meta_get("legacy_users_migrated") is None
    assert "не удалось импортировать" in caplog.text

    legacy.write_text(json.dumps({"whitelist": {"Viewer": {"level": "vip"}}}), encoding="utf-8")
    assert store.migrate_legacy(legacy) == 1
    user = store.get_user("viewer")
    assert user is not None and user.level == "vip"
    assert store._meta_get("legacy_users_migrated") == "1"
    store.close()


def test_legacy_migration_counts_only_new_rows(tmp_path: Path) -> None:
    store = UserStore(tmp_path / "tts.db")
    store.set_user("existing", level="mod")
    legacy = tmp_path / "users.json"
    legacy.write_text(
        json.dumps(
            {
                "whitelist": {
                    "Existing": {"level": "whitelist"},
                    "New": {"level": "vip"},
                }
            }
        ),
        encoding="utf-8",
    )
    assert store.migrate_legacy(legacy) == 1
    existing = store.get_user("existing")
    assert existing is not None and existing.level == "mod"
    added = store.get_user("new")
    assert added is not None and added.level == "vip"
    assert store.migrate_legacy(legacy) == 0
    store.close()


def test_first_seen_tracker(tmp_path: Path) -> None:
    store = UserStore(tmp_path / "tts.db")
    assert store.mark_chatter_seen("Viewer", now=10.0) is True
    assert store.mark_chatter_seen("viewer", now=20.0) is False
    assert store.mark_chatter_seen("Another", now=30.0) is True
    store.close()
