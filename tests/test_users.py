from __future__ import annotations

import json
from pathlib import Path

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


def test_first_seen_tracker(tmp_path: Path) -> None:
    store = UserStore(tmp_path / "tts.db")
    assert store.mark_chatter_seen("Viewer", now=10.0) is True
    assert store.mark_chatter_seen("viewer", now=20.0) is False
    assert store.mark_chatter_seen("Another", now=30.0) is True
    store.close()
