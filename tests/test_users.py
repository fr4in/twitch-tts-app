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

    store.set_user("NewUser", level="vip", voice="natasha", speak_nick=True, no_command=False, blocked=True)
    assert store.get_user("newuser").voice == "natasha"
    assert store.get_user("newuser").blocked is True
    assert store.get_user("newuser").to_dict()["blocked"] is True
    assert len(store.list_users()) == 3
    assert store.remove_user("newuser") is True
    assert store.remove_user("newuser") is False
    store.close()


def test_existing_db_without_blocked_column_is_migrated(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "tts.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        """
        CREATE TABLE whitelist (
            nick TEXT PRIMARY KEY,
            level TEXT NOT NULL DEFAULT 'whitelist',
            voice TEXT,
            speak_nick INTEGER NOT NULL DEFAULT 0,
            no_command INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute("INSERT INTO whitelist(nick, level) VALUES ('old', 'vip')")
    conn.commit()
    conn.close()

    store = UserStore(db)
    old = store.get_user("old")
    assert old is not None and old.level == "vip" and old.blocked is False
    store.set_user("old", level="vip", blocked=True)
    assert store.get_user("old").blocked is True
    store.close()

    reopened = UserStore(db)
    saved = reopened.get_user("old")
    assert saved is not None and saved.blocked is True
    reopened.close()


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


def test_recent_chatters_order_and_limit(tmp_path: Path) -> None:
    store = UserStore(tmp_path / "tts.db")
    store.mark_chatter_seen("Viewer", now=10.0)
    store.mark_chatter_seen("Other", now=30.0)
    store.mark_chatter_seen("Viewer", now=40.0)
    assert store.list_recent_chatters() == ["viewer", "other"]
    assert store.list_recent_chatters(1) == ["viewer"]
    assert store.list_recent_chatters(0) == ["viewer"]
    assert store.list_recent_chatters(99999) == ["viewer", "other"]
    store.close()
