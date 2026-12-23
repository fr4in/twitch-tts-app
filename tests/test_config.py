from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tts_app.config import Config, ConfigStore, migrate_legacy_config
from tts_app.voice_aliases import normalize_voice_alias


def test_normalize_voice_alias() -> None:
    assert normalize_voice_alias("piper_irina") == "irina"
    assert normalize_voice_alias("Supertonic_F1") == "f1"
    assert normalize_voice_alias(" robot ") == ""
    assert normalize_voice_alias(None) == ""


def test_config_channel_validation_rejects_control_chars_and_bad_format() -> None:
    assert Config(channel="#TestChan").channel == "testchan"
    assert Config(channel="").channel == ""
    for bad in ("bad channel", "bad\r\nJOIN #evil", "a" * 26, "канал"):
        with pytest.raises(ValidationError):
            Config(channel=bad)


def test_config_max_chars_clamped_to_at_least_one() -> None:
    cfg = Config.model_validate({"max_chars": {"all": 0, "whitelist": -5}})
    assert cfg.max_chars["all"] == 1
    assert cfg.max_chars["whitelist"] == 1
    assert cfg.max_chars["mod"] == 300
    migrated = migrate_legacy_config({"max_chars": {"all": 0, "whitelist": -3}})
    assert migrated["max_chars"]["all"] == 1
    assert migrated["max_chars"]["whitelist"] == 1


def test_migrate_legacy_config_maps_old_fields() -> None:
    legacy = {
        "channel": "#TestChan",
        "server_port": 52741,
        "audio_output_mode": "app_capture_winsound",
        "default_voice": "piper_irina",
        "command": "!tts",
        "cooldown": {"all": 15, "subscriber": 10, "vip": 8, "mod": 0, "broadcaster": 0, "whitelist": 5},
        "max_chars": {"all": 80, "subscriber": 150, "vip": 150, "mod": 300, "broadcaster": 500, "whitelist": 200},
        "allow_roles": {"all": False, "subscriber": False, "vip": False, "mod": True},
        "speak_nick_prefix": True,
        "hotkeys": {"enabled": True, "start": "kp_5", "stop": "kp_6", "skip": "kp_3"},
        "special_rules": {"first_msg_without_command": False, "first_msg_voice": ""},
        "compute_mode": "cpu",
        "verbose": True,
    }
    out = migrate_legacy_config(legacy)
    assert out["version"] == 2
    assert out["channel"] == "testchan"
    assert out["default_voice"] == "irina"
    assert out["audio"] == {"output": "device", "device": None}
    assert out["allow_roles"]["mod"] is True
    assert out["hotkeys"]["start"] == "kp_5"
    assert out["cooldown"]["all"] == 15
    assert "compute_mode" not in out
    assert "speak_nick_prefix" not in out
    assert out["nick_prefix"] == {
        "everyone": False,
        "subscriber": False,
        "vip": False,
        "mod": False,
        "broadcaster": False,
        "whitelist": False,
    }


def test_migrate_legacy_overlay_and_vb_cable() -> None:
    assert migrate_legacy_config({"audio_output_mode": "localhost"})["audio"] == {
        "output": "overlay",
        "device": None,
    }
    assert migrate_legacy_config({"audio_output_mode": "vb_cable"})["audio"] == {
        "output": "device",
        "device": "CABLE INPUT",
    }


def test_config_store_migrates_file_on_load(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "channel": "test",
                "audio_output_mode": "app_capture",
                "default_voice": "piper_denis",
                "hotkeys": {"enabled": True, "start": "kp_5", "stop": "", "skip": "kp_3"},
            }
        ),
        encoding="utf-8",
    )
    store = ConfigStore(path)
    cfg = store.get()
    assert cfg.version == 2
    assert cfg.default_voice == "denis"
    assert cfg.hotkeys.enabled is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == 2
    assert "audio" in saved


def test_config_store_update_deep_merge_and_validation(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    store = ConfigStore(path)
    cfg = store.get()
    store.save(cfg)
    updated = store.update({"audio": {"output": "overlay"}, "channel": "#SomeOne", "command": "!say"})
    assert updated.audio.output == "overlay"
    assert updated.audio.device is None
    assert updated.channel == "someone"
    assert updated.command == "!say"
    # default cooldown должен остаться после частичного патча
    assert updated.cooldown["all"] == 15
    assert "version" in json.loads(path.read_text(encoding="utf-8"))
    with pytest.raises(ValidationError):
        store.update({"server_port": 99999})


def test_config_latency_defaults_and_validation(tmp_path: Path) -> None:
    cfg = Config()
    assert cfg.latency.warn_enabled is True
    assert cfg.latency.warn_ms == 3000
    assert cfg.latency.show_after_each is False

    store = ConfigStore(tmp_path / "config.json")
    store.save(cfg)
    updated = store.update({"latency": {"warn_ms": 5000, "show_after_each": True}})
    assert updated.latency.warn_ms == 5000
    assert updated.latency.show_after_each is True
    assert updated.latency.warn_enabled is True

    with pytest.raises(ValidationError):
        store.update({"latency": {"warn_ms": 50}})
    with pytest.raises(ValidationError):
        store.update({"latency": {"warn_ms": 70000}})

    legacy = migrate_legacy_config({"channel": "test"})
    assert legacy["latency"] == {"warn_enabled": True, "warn_ms": 3000, "show_after_each": False}


def test_supertonic_speed_setting_defaults_and_validation(tmp_path: Path) -> None:
    cfg = Config()
    assert cfg.supertonic_speed == 0.9
    assert cfg.supertonic_speeds == {}

    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.save(cfg)
    updated = store.update({"supertonic_speed": 0.85})
    assert updated.supertonic_speed == 0.85
    updated = store.update({"supertonic_speeds": {"F1": 0.8, "m2": 1.05}})
    assert updated.supertonic_speeds == {"f1": 0.8, "m2": 1.05}
    assert ConfigStore(path).get().supertonic_speeds == {"f1": 0.8, "m2": 1.05}
    with pytest.raises(ValidationError):
        store.update({"supertonic_speed": 0.5})
    with pytest.raises(ValidationError):
        store.update({"supertonic_speed": 2.0})
    with pytest.raises(ValidationError):
        store.update({"supertonic_speeds": {"f1": 2.0}})

    migrated = migrate_legacy_config({"supertonic_speed": 0.8})
    assert migrated["supertonic_speed"] == 0.8
    migrated_high = migrate_legacy_config({"supertonic_speed": 9.0})
    assert migrated_high["supertonic_speed"] == 1.25
    migrated_map = migrate_legacy_config({"supertonic_speeds": {"f1": 0.85}})
    assert migrated_map["supertonic_speeds"] == {"f1": 0.85}


def test_all_messages_and_fast_chat_settings(tmp_path: Path) -> None:
    cfg = Config()
    assert cfg.all_messages.enabled is False
    assert cfg.fast_chat.enabled is True
    assert cfg.fast_chat.threshold == 5
    assert cfg.fast_chat.window_sec == 10
    assert cfg.fast_chat.pause_sec == 3
    assert cfg.fast_chat.max_queue == 5
    assert cfg.fast_chat.max_backlog_sec == 3.0

    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.save(cfg)
    updated = store.update(
        {
            "all_messages": {"enabled": True},
            "fast_chat": {"threshold": 8, "pause_sec": 4, "max_backlog_sec": 4.5},
        }
    )
    assert updated.all_messages.enabled is True
    assert updated.fast_chat.model_dump() == {
        "enabled": True,
        "threshold": 8,
        "window_sec": 10,
        "pause_sec": 4,
        "max_queue": 5,
        "max_backlog_sec": 4.5,
    }
    reloaded = ConfigStore(path).get()
    assert reloaded.all_messages.enabled is True
    assert reloaded.fast_chat.threshold == 8 and reloaded.fast_chat.pause_sec == 4
    assert reloaded.fast_chat.max_backlog_sec == 4.5

    for bad in (
        {"fast_chat": {"threshold": 0}},
        {"fast_chat": {"window_sec": 0}},
        {"fast_chat": {"pause_sec": -1}},
        {"fast_chat": {"max_queue": 0}},
        {"fast_chat": {"max_backlog_sec": -1}},
        {"fast_chat": {"max_backlog_sec": 121}},
    ):
        with pytest.raises(ValidationError):
            store.update(bad)

    migrated = migrate_legacy_config({"channel": "test"})
    assert migrated["all_messages"] == {"enabled": False}
    assert migrated["fast_chat"] == {
        "enabled": True,
        "threshold": 5,
        "window_sec": 10,
        "pause_sec": 3,
        "max_queue": 5,
        "max_backlog_sec": 3.0,
    }


def test_random_voice_settings_defaults_and_roundtrip(tmp_path: Path) -> None:
    cfg = Config()
    assert cfg.default_voice_random is False
    assert cfg.special_rules.first_msg_random is False

    path = tmp_path / "config.json"
    store = ConfigStore(path)
    store.save(cfg)
    updated = store.update(
        {"default_voice_random": True, "special_rules": {"first_msg_random": True}}
    )
    assert updated.default_voice_random is True
    assert updated.special_rules.first_msg_random is True
    assert ConfigStore(path).get().special_rules.first_msg_random is True

    # Старый config без новых полей читается как фиксированный голос.
    path.write_text(json.dumps({"version": 2, "channel": "test", "default_voice": "f1"}), encoding="utf-8")
    loaded = ConfigStore(path).get()
    assert loaded.default_voice_random is False
    assert loaded.special_rules.first_msg_random is False

    migrated = migrate_legacy_config(
        {"default_voice_random": True, "special_rules": {"first_msg_random": True}}
    )
    assert migrated["default_voice_random"] is True
    assert migrated["special_rules"]["first_msg_random"] is True


def test_nick_prefix_config_defaults_partial_update_and_legacy_key_ignored(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "version": 2,
                "speak_nick_prefix": False,
                "nick_prefix": {"subscriber": True},
            }
        ),
        encoding="utf-8",
    )
    store = ConfigStore(path)
    cfg = store.get()
    assert cfg.nick_prefix.subscriber is True
    assert cfg.nick_prefix.everyone is False
    assert "speak_nick_prefix" not in cfg.model_dump()

    updated = store.update({"nick_prefix": {"vip": True}})
    assert updated.nick_prefix.subscriber is True
    assert updated.nick_prefix.vip is True
    assert updated.nick_prefix.everyone is False
    assert ConfigStore(path).get().nick_prefix.vip is True


def test_config_migrates_from_repo_old_json(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "channel": "testchan",
                "server_port": 52741,
                "audio_output_mode": "app_capture_winsound",
                "default_voice": "piper_irina",
                "command": "!tts",
                "allow_roles": {"all": False, "subscriber": False, "vip": False, "mod": False},
            }
        ),
        encoding="utf-8",
    )
    cfg = ConfigStore(path).get()
    assert cfg.default_voice == "irina"
    assert cfg.audio.output == "device"
    assert cfg.channel == "testchan"
