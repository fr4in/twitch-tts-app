from __future__ import annotations

from tts_app.config import Config
from tts_app.models import ChatMessage, UserEntry
from tts_app.rules import evaluate_message

VOICES = {"f1", "f2", "irina", "natasha", "denis"}


def make_msg(**kwargs) -> ChatMessage:
    data = {
        "message_id": "m1",
        "nick": "viewer",
        "display_name": "Viewer",
        "text": "!tts привет",
    }
    data.update(kwargs)
    return ChatMessage(**data)


def test_ignores_message_without_command() -> None:
    cfg = Config()
    decision = evaluate_message(make_msg(text="просто сообщение"), cfg, None, VOICES, {}, 100.0)
    assert not decision.accepted
    assert decision.reason == "no_command"
    assert decision.silent


def test_permission_denied_by_default() -> None:
    cfg = Config()
    decision = evaluate_message(make_msg(), cfg, None, VOICES, {}, 100.0)
    assert not decision.accepted
    assert decision.reason == "no_permission"


def test_broadcaster_and_whitelist_allowed() -> None:
    cfg = Config()
    d1 = evaluate_message(make_msg(is_broadcaster=True), cfg, None, VOICES, {}, 100.0)
    assert d1.accepted and d1.level == "broadcaster" and d1.voice == "f1"
    d2 = evaluate_message(make_msg(), cfg, UserEntry("viewer"), VOICES, {}, 100.0)
    assert d2.accepted and d2.level == "whitelist"


def test_allow_roles_and_first_message() -> None:
    cfg = Config.model_validate({"allow_roles": {"all": True}})
    d = evaluate_message(make_msg(is_first_msg=True, text="привет без команды"), cfg, None, VOICES, {}, 100.0)
    assert not d.accepted and d.reason == "no_command"

    cfg = Config.model_validate(
        {"allow_roles": {"all": True}, "special_rules": {"first_msg_without_command": True}}
    )
    d = evaluate_message(make_msg(is_first_msg=True, text="привет без команды"), cfg, None, VOICES, {}, 100.0)
    assert d.accepted and d.tts_text == "привет без команды"


def test_voice_prefix_and_user_voice() -> None:
    cfg = Config()
    d = evaluate_message(make_msg(text="!tts natasha привет мир"), cfg, UserEntry("viewer", voice="irina"), VOICES, {}, 100.0)
    assert d.accepted and d.voice == "natasha" and d.tts_text == "привет мир"

    d2 = evaluate_message(make_msg(text="!tts привет"), cfg, UserEntry("viewer", voice="irina"), VOICES, {}, 100.0)
    assert d2.voice == "irina"

    d3 = evaluate_message(make_msg(text="!tts привет"), cfg, UserEntry("viewer", voice="missing"), VOICES, {}, 100.0)
    assert d3.voice == "f1"
    assert any("недоступен" in line for line in d3.log_lines)


def test_first_msg_voice_override() -> None:
    cfg = Config.model_validate({"special_rules": {"first_msg_voice": "denis"}})
    d = evaluate_message(make_msg(is_first_msg=True), cfg, UserEntry("viewer"), VOICES, {}, 100.0)
    assert d.accepted and d.voice == "denis"


def test_cooldown_and_max_chars() -> None:
    cfg = Config()
    d = evaluate_message(make_msg(text="!tts " + "а" * 260), cfg, UserEntry("viewer"), VOICES, {}, 100.0)
    assert d.accepted and len(d.tts_text) == 200  # лимит whitelist = 200
    assert d.truncated is True
    assert any("обрезан" in line for line in d.log_lines)

    cfg2 = Config()
    d_cd = evaluate_message(make_msg(text="!tts раз"), cfg2, UserEntry("viewer"), VOICES, {"viewer": 98.0}, 100.0)
    assert not d_cd.accepted and d_cd.reason == "cooldown"
    d_ok = evaluate_message(make_msg(text="!tts раз"), cfg2, UserEntry("viewer"), VOICES, {"viewer": 90.0}, 100.0)
    assert d_ok.accepted


def test_speak_nick_prefix() -> None:
    cfg = Config()
    d = evaluate_message(
        make_msg(text="!tts привет"),
        cfg,
        UserEntry("viewer", speak_nick=True),
        VOICES,
        {},
        100.0,
    )
    assert d.accepted and d.speak_text == "viewer пишет: привет"
    cfg_off = Config.model_validate({"speak_nick_prefix": False})
    d2 = evaluate_message(
        make_msg(text="!tts привет"),
        cfg_off,
        UserEntry("viewer", speak_nick=True),
        VOICES,
        {},
        100.0,
    )
    assert d2.speak_text == "привет"
