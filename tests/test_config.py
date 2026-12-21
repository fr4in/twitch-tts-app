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
