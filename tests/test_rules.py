from __future__ import annotations

import random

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


def test_command_boundary_and_whitespace_parsing() -> None:
    cfg = Config.model_validate({"allow_roles": {"all": True}})
    not_command = evaluate_message(
        make_msg(text="!ttsfoo привет"), cfg, None, VOICES, {}, 100.0
    )
    assert not not_command.accepted and not_command.reason == "no_command"

    tabbed = evaluate_message(
        make_msg(text="!tts\tf1\tпривет"), cfg, None, VOICES, {}, 100.0
    )
    assert tabbed.accepted and tabbed.voice == "f1" and tabbed.tts_text == "привет"

    space_tab = evaluate_message(
        make_msg(text="!tts f1\tпривет"), cfg, None, VOICES, {}, 100.0
    )
    assert space_tab.accepted and space_tab.voice == "f1" and space_tab.tts_text == "привет"

    nbsp = evaluate_message(
        make_msg(text="!tts\u00a0f1\u00a0привет"), cfg, None, VOICES, {}, 100.0
    )
    assert nbsp.accepted and nbsp.voice == "f1" and nbsp.tts_text == "привет"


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
    cfg = Config.model_validate(
        {"allow_roles": {"all": True}, "special_rules": {"first_msg_voice": "denis"}}
    )
    d = evaluate_message(make_msg(is_first_msg=True), cfg, UserEntry("viewer"), VOICES, {}, 100.0)
    assert d.accepted and d.voice == "denis"

    # Явный голос в команде и персональный голос важнее спец-голоса первого сообщения.
    explicit = evaluate_message(
        make_msg(is_first_msg=True, text="!tts natasha привет"), cfg, None, VOICES, {}, 100.0
    )
    assert explicit.accepted and explicit.voice == "natasha"
    personal = evaluate_message(
        make_msg(is_first_msg=True, text="!tts привет"),
        cfg,
        UserEntry("viewer", voice="irina"),
        VOICES,
        {},
        100.0,
    )
    assert personal.accepted and personal.voice == "irina"


def test_first_msg_without_command_ignores_roles() -> None:
    cfg = Config.model_validate(
        {
            "allow_roles": {"all": False},
            "special_rules": {"first_msg_without_command": True},
        }
    )
    d = evaluate_message(make_msg(is_first_msg=True, text="привет"), cfg, None, VOICES, {}, 100.0)
    assert d.accepted and d.voice == "f1"


def test_random_default_voice_uses_all_available_voices_including_cloud() -> None:
    cfg = Config.model_validate({"allow_roles": {"all": True}, "default_voice_random": True})
    available = ["f1", "f2", "irina", "fish_cloud"]
    rng = random.Random(7)
    seen: set[str] = set()
    for index in range(60):
        decision = evaluate_message(
            make_msg(text="!tts привет", message_id=f"m{index}"),
            cfg,
            None,
            available,
            {},
            100.0,
            rng=rng,
        )
        assert decision.accepted
        assert decision.voice in available
        seen.add(decision.voice)
    assert len(seen) > 1  # это действительно случайный выбор, а не фиксированный голос
    assert "fish_cloud" in seen  # облачные голоса тоже участвуют

    # Явный голос в команде и персональный голос не рандомизируются.
    explicit = evaluate_message(
        make_msg(text="!tts fish_cloud привет"),
        cfg,
        None,
        available,
        {},
        100.0,
        rng=random.Random(1),
    )
    assert explicit.accepted and explicit.voice == "fish_cloud"
    personal = evaluate_message(
        make_msg(text="!tts привет"),
        cfg,
        UserEntry("viewer", voice="f2"),
        available,
        {},
        100.0,
        rng=random.Random(0),
    )
    assert personal.accepted and personal.voice == "f2"


def test_first_msg_random_voice_and_usual() -> None:
    cfg = Config.model_validate(
        {
            "allow_roles": {"all": True},
            "default_voice": "irina",
            "special_rules": {"first_msg_without_command": True, "first_msg_random": True},
        }
    )
    available = ["f1", "f2", "irina", "fish_cloud"]
    rng = random.Random(3)
    first_voices: set[str] = set()
    for index in range(30):
        first = evaluate_message(
            make_msg(is_first_msg=True, text="привет", message_id=f"f{index}"),
            cfg,
            None,
            available,
            {},
            100.0,
            rng=rng,
        )
        assert first.accepted and first.voice in available
        first_voices.add(first.voice)
    assert len(first_voices) > 1

    regular = evaluate_message(
        make_msg(is_first_msg=False, text="!tts привет"),
        cfg,
        None,
        available,
        {},
        100.0,
        rng=random.Random(3),
    )
    assert regular.accepted and regular.voice == "irina"

    # «Как обычно» при глобальном случайном режиме тоже случайный.
    cfg_random = Config.model_validate({"allow_roles": {"all": True}, "default_voice_random": True})
    usual_first = evaluate_message(
        make_msg(is_first_msg=True, text="!tts привет"),
        cfg_random,
        None,
        available,
        {},
        100.0,
        rng=random.Random(4),
    )
    assert usual_first.accepted and usual_first.voice in available


def test_random_voice_without_available_voices_reports_no_voices() -> None:
    cfg = Config.model_validate(
        {"allow_roles": {"all": True}, "default_voice": "irina", "default_voice_random": True}
    )
    decision = evaluate_message(
        make_msg(text="!tts привет"),
        cfg,
        None,
        [],
        {},
        100.0,
        rng=random.Random(0),
    )
    assert not decision.accepted and decision.reason == "no_voices"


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


def test_speak_nick_prefix_individual_user() -> None:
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
    d_off = evaluate_message(
        make_msg(text="!tts привет"),
        cfg,
        UserEntry("viewer", speak_nick=False),
        VOICES,
        {},
        100.0,
    )
    assert d_off.speak_text == "привет"

    # Старое глобальное поле больше не управляет префиксом.
    legacy_cfg = Config.model_validate({"speak_nick_prefix": False})
    d_legacy = evaluate_message(
        make_msg(text="!tts привет"),
        legacy_cfg,
        UserEntry("viewer", speak_nick=True),
        VOICES,
        {},
        100.0,
    )
    assert d_legacy.speak_text == "viewer пишет: привет"


def test_speak_nick_prefix_roles_whitelist_and_everyone() -> None:
    cfg = Config.model_validate(
        {
            "allow_roles": {"all": True, "subscriber": True, "vip": True, "mod": True},
            "nick_prefix": {
                "subscriber": True,
                "vip": True,
                "broadcaster": True,
                "whitelist": True,
            },
        }
    )
    plain = evaluate_message(make_msg(text="!tts привет"), cfg, None, VOICES, {}, 100.0)
    assert plain.accepted and plain.speak_text == "привет"

    subscriber = evaluate_message(
        make_msg(text="!tts привет", is_subscriber=True), cfg, None, VOICES, {}, 100.0
    )
    assert subscriber.accepted and subscriber.speak_text == "viewer пишет: привет"

    vip = evaluate_message(
        make_msg(text="!tts привет", is_vip=True), cfg, None, VOICES, {}, 100.0
    )
    assert vip.accepted and vip.speak_text == "viewer пишет: привет"

    broadcaster = evaluate_message(
        make_msg(text="!tts привет", is_broadcaster=True), cfg, None, VOICES, {}, 100.0
    )
    assert broadcaster.accepted and broadcaster.speak_text == "viewer пишет: привет"

    # Модераторы не включены, поэтому без бейджа подписчика префикса нет.
    moderator = evaluate_message(
        make_msg(text="!tts привет", is_mod=True), cfg, None, VOICES, {}, 100.0
    )
    assert moderator.accepted and moderator.speak_text == "привет"

    # Любая включённая категория по бейджам даёт префикс.
    moderator_sub = evaluate_message(
        make_msg(text="!tts привет", is_mod=True, is_subscriber=True), cfg, None, VOICES, {}, 100.0
    )
    assert moderator_sub.accepted and moderator_sub.speak_text == "viewer пишет: привет"

    whitelist = evaluate_message(
        make_msg(text="!tts привет"),
        cfg,
        UserEntry("viewer", speak_nick=False),
        VOICES,
        {},
        100.0,
    )
    assert whitelist.speak_text == "viewer пишет: привет"

    cfg_all = Config.model_validate(
        {
            "allow_roles": {"all": True},
            "nick_prefix": {"everyone": True, "subscriber": False},
        }
    )
    everyone = evaluate_message(make_msg(text="!tts привет"), cfg_all, None, VOICES, {}, 100.0)
    assert everyone.accepted and everyone.speak_text == "viewer пишет: привет"
    everyone_user = evaluate_message(
        make_msg(text="!tts привет"),
        cfg_all,
        UserEntry("viewer", speak_nick=False),
        VOICES,
        {},
        100.0,
    )
    assert everyone_user.speak_text == "viewer пишет: привет"


def test_max_chars_limits_message_text_not_nick_prefix() -> None:
    cfg = Config.model_validate({"max_chars": {"whitelist": 5}})
    d = evaluate_message(
        make_msg(text="!tts привет мир"),
        cfg,
        UserEntry("viewer", speak_nick=True),
        VOICES,
        {},
        100.0,
    )
    assert d.accepted and d.tts_text == "приве" and d.truncated is True
    assert d.speak_text == "viewer пишет: приве"

def test_all_messages_mode_voices_plain_messages_and_keeps_command_voice() -> None:
    cfg = Config.model_validate(
        {"all_messages": {"enabled": True}, "allow_roles": {"all": True}}
    )
    plain = evaluate_message(make_msg(text="?????? ?????????"), cfg, None, VOICES, {}, 100.0)
    assert plain.accepted and plain.tts_text == "?????? ?????????" and plain.voice == "f1"

    explicit = evaluate_message(
        make_msg(text="!tts natasha ?????? ???"), cfg, None, VOICES, {}, 100.0
    )
    assert explicit.accepted and explicit.voice == "natasha" and explicit.tts_text == "?????? ???"

    off = Config.model_validate({"allow_roles": {"all": True}})
    ignored = evaluate_message(make_msg(text="?????? ?????????"), off, None, VOICES, {}, 100.0)
    assert not ignored.accepted and ignored.reason == "no_command" and ignored.silent


def test_all_messages_mode_keeps_roles_cooldown_and_limits() -> None:
    cfg = Config.model_validate({"all_messages": {"enabled": True}})
    denied = evaluate_message(make_msg(text="??????"), cfg, None, VOICES, {}, 100.0)
    assert not denied.accepted and denied.reason == "no_permission" and denied.silent
    assert denied.reason_text == "Нет доступа: зритель без роли"

    broadcaster = evaluate_message(
        make_msg(text="??????", is_broadcaster=True), cfg, None, VOICES, {}, 100.0
    )
    assert broadcaster.accepted and broadcaster.level == "broadcaster"
    assert broadcaster.tts_text == "??????"

    whitelist = evaluate_message(make_msg(text="??????"), cfg, UserEntry("viewer"), VOICES, {}, 100.0)
    assert whitelist.accepted and whitelist.level == "whitelist"

    cfg_all = Config.model_validate(
        {
            "all_messages": {"enabled": True},
            "allow_roles": {"all": True},
            "max_chars": {"all": 5},
        }
    )
    cool = evaluate_message(
        make_msg(text="?????? ???"), cfg_all, None, VOICES, {"viewer": 95.0}, 100.0
    )
    assert not cool.accepted and cool.reason == "cooldown"
    assert cool.reason_text.startswith("Кулдаун: осталось")

    truncated = evaluate_message(make_msg(text="?????? ???"), cfg_all, None, VOICES, {}, 100.0)
    assert truncated.accepted and truncated.tts_text == "?????" and truncated.truncated


def test_allow_roles_all_covers_every_role_and_role_toggles_are_independent() -> None:
    cfg_all = Config.model_validate({"allow_roles": {"all": True}})
    for kwargs in (
        {},
        {"is_subscriber": True},
        {"is_vip": True},
        {"is_mod": True},
        {"is_broadcaster": True},
    ):
        decision = evaluate_message(
            make_msg(text="!tts привет", **kwargs), cfg_all, None, VOICES, {}, 100.0
        )
        assert decision.accepted, kwargs

    cfg_roles = Config.model_validate(
        {"allow_roles": {"all": False, "subscriber": True, "vip": False, "mod": True}}
    )
    assert evaluate_message(
        make_msg(text="!tts привет"), cfg_roles, None, VOICES, {}, 100.0
    ).reason == "no_permission"
    assert evaluate_message(
        make_msg(text="!tts привет", is_subscriber=True), cfg_roles, None, VOICES, {}, 100.0
    ).accepted
    assert evaluate_message(
        make_msg(text="!tts привет", is_vip=True), cfg_roles, None, VOICES, {}, 100.0
    ).reason == "no_permission"
    assert evaluate_message(
        make_msg(text="!tts привет", is_mod=True), cfg_roles, None, VOICES, {}, 100.0
    ).accepted


def test_blocked_user_is_not_voiced_even_if_roles_allow() -> None:
    cfg = Config.model_validate(
        {
            "allow_roles": {"all": True},
            "all_messages": {"enabled": True},
            "special_rules": {"first_msg_without_command": True},
        }
    )
    blocked = UserEntry("viewer", level="whitelist", blocked=True)
    expected = "Озвучка запрещена (настройка пользователя)"
    for msg in (
        make_msg(text="!tts привет"),
        make_msg(text="привет"),
        make_msg(text="!tts привет", is_broadcaster=True),
        make_msg(text="привет", is_first_msg=True),
    ):
        decision = evaluate_message(msg, cfg, blocked, VOICES, {}, 100.0)
        assert not decision.accepted and decision.reason == "blocked", msg
        assert decision.reason_text == expected

    # Без all_messages обычное сообщение без команды игнорируется как раньше.
    cfg_command_only = Config.model_validate({"allow_roles": {"all": True}})
    silent = evaluate_message(
        make_msg(text="привет"), cfg_command_only, blocked, VOICES, {}, 100.0
    )
    assert not silent.accepted and silent.reason == "no_command" and silent.silent
    command = evaluate_message(
        make_msg(text="!tts привет"), cfg_command_only, blocked, VOICES, {}, 100.0
    )
    assert not command.accepted and command.reason == "blocked"
    no_command_cfg = Config.model_validate({"allow_roles": {"all": True}})
    no_command_blocked = evaluate_message(
        make_msg(text="привет"),
        no_command_cfg,
        UserEntry("viewer", no_command=True, blocked=True),
        VOICES,
        {},
        100.0,
    )
    assert not no_command_blocked.accepted and no_command_blocked.reason == "blocked"

    allowed = UserEntry("viewer", level="whitelist", blocked=False)
    assert evaluate_message(
        make_msg(text="!tts привет"), cfg_command_only, allowed, VOICES, {}, 100.0
    ).accepted


def test_speak_text_is_normalized_while_display_text_is_kept() -> None:
    cfg = Config.model_validate({"allow_roles": {"all": True}})
    decision = evaluate_message(
        make_msg(text="!tts Привет 👋 1 500 ₽, спс"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert decision.accepted
    assert decision.tts_text == "Привет 👋 1 500 ₽, спс"
    assert decision.speak_text == "Привет 👋 1500 рублей, спасибо"
    assert decision.text_segments == []
    assert any("Привет 👋 1 500 ₽, спс" in line for line in decision.log_lines)

    prefixed = evaluate_message(
        make_msg(text="!tts 1 500 ₽"),
        cfg,
        UserEntry("viewer", speak_nick=True),
        VOICES,
        {},
        100.0,
    )
    assert prefixed.accepted
    assert prefixed.tts_text == "1 500 ₽"
    assert prefixed.speak_text == "viewer пишет: 1500 рублей"

