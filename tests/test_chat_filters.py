from __future__ import annotations

import time

import httpx

from tts_app.chat_filters import ChatFilterState, normalize_message_text, strip_unicode_emojis
from tts_app.config import Config
from tts_app.emote_catalog import (
    EmoteCatalog,
    fetch_emote_codes,
    parse_7tv_emotes,
    parse_bttv_emotes,
    parse_ffz_emotes,
)
from tts_app.models import ChatMessage
from tts_app.rules import evaluate_message
from tts_app.twitch.chat import parse_chat_event

VOICES = {"f1", "irina", "natasha"}


def make_msg(**kwargs) -> ChatMessage:
    data = {
        "message_id": "m1",
        "nick": "viewer",
        "display_name": "Viewer",
        "text": "!tts привет",
    }
    data.update(kwargs)
    return ChatMessage(**data)


def make_cfg(**filters) -> Config:
    return Config.model_validate(
        {
            "channel": "testchan",
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "chat_filters": filters,
        }
    )


def span_of(text: str, token: str) -> tuple[int, int]:
    start = text.index(token)
    return start, start + len(token)


def test_parse_chat_event_extracts_fragments_and_reply() -> None:
    event = {
        "message_id": "m1",
        "chatter_user_login": "viewer",
        "chatter_user_name": "Viewer",
        "message": {
            "text": "!tts Kappa @streamer Cheer100 привет",
            "fragments": [
                {"type": "text", "text": "!tts "},
                {"type": "emote", "text": "Kappa", "emote": {"id": "25"}},
                {"type": "text", "text": " "},
                {
                    "type": "mention",
                    "text": "@streamer",
                    "mention": {"user_login": "Streamer", "user_id": "1"},
                },
                {"type": "text", "text": " "},
                {"type": "cheermote", "text": "Cheer100", "cheermote": {"bits": 100}},
                {"type": "text", "text": " привет"},
            ],
        },
        "reply": {"parent_user_login": "OtherViewer"},
        "badges": [],
    }
    msg = parse_chat_event(event, "streamer")
    assert msg is not None
    assert msg.emote_spans == [(5, 10), (21, 29)]
    assert msg.mentions == ["streamer"]
    assert msg.reply_to == "otherviewer"


def test_parse_chat_event_thread_reply_fallback_and_no_reply() -> None:
    event = {
        "message_id": "m2",
        "chatter_user_login": "viewer",
        "message": {"text": "привет", "fragments": [{"type": "text", "text": "привет"}]},
        "reply": {"thread_user_login": "ThreadUser"},
    }
    msg = parse_chat_event(event, "testchan")
    assert msg is not None
    assert msg.reply_to == "threaduser"
    assert msg.mentions == []
    assert msg.emote_spans == []


def test_reply_and_mention_filters_with_streamer_exception() -> None:
    cfg = make_cfg(
        skip_replies_to_others=True,
        skip_mentions_of_others=True,
        allow_streamer_exception=True,
    )

    reply_other = evaluate_message(
        make_msg(reply_to="other"), cfg, None, VOICES, {}, 100.0
    )
    assert not reply_other.accepted and reply_other.reason == "chat_filter"
    assert reply_other.reason_text == "Ответ другому зрителю: @other"

    for allowed in (
        make_msg(reply_to="testchan"),
        make_msg(reply_to="viewer"),
        make_msg(mentions=["testchan"]),
        make_msg(mentions=["other", "testchan"]),
        make_msg(mentions=["viewer"]),
    ):
        decision = evaluate_message(allowed, cfg, None, VOICES, {}, 100.0)
        assert decision.accepted, allowed

    mention_other = evaluate_message(
        make_msg(mentions=["other"]), cfg, None, VOICES, {}, 100.0
    )
    assert not mention_other.accepted and mention_other.reason == "chat_filter"
    assert mention_other.reason_text == "Упоминание другого зрителя: @other"

    cfg_no_exception = make_cfg(
        skip_replies_to_others=True,
        skip_mentions_of_others=True,
        allow_streamer_exception=False,
    )
    assert not evaluate_message(
        make_msg(reply_to="testchan"), cfg_no_exception, None, VOICES, {}, 100.0
    ).accepted
    assert not evaluate_message(
        make_msg(mentions=["testchan"]), cfg_no_exception, None, VOICES, {}, 100.0
    ).accepted


def test_native_emotes_are_stripped_by_fragment_spans() -> None:
    cfg = make_cfg(strip_emotes=True)
    text = "!tts Kappa привет"
    msg = make_msg(text=text, emote_spans=[span_of(text, "Kappa")])
    decision = evaluate_message(msg, cfg, None, VOICES, {}, 100.0)
    assert decision.accepted and decision.tts_text == "привет"
    assert decision.text_segments == [
        {"text": "Kappa", "spoken": False},
        {"text": "привет", "spoken": True},
    ]
    assert any("не озвучено — Kappa" in line for line in decision.log_lines)

    text = "!tts irina Kappa привет мир"
    msg = make_msg(text=text, emote_spans=[span_of(text, "Kappa")])
    decision = evaluate_message(msg, cfg, None, VOICES, {}, 100.0)
    assert decision.accepted and decision.voice == "irina"
    assert decision.tts_text == "привет мир"
    assert [s["spoken"] for s in decision.text_segments] == [False, True, True]

    # Выключенный фильтр оставляет смайл как обычный текст.
    off = evaluate_message(
        make_msg(text="!tts Kappa привет", emote_spans=[(5, 10)]),
        make_cfg(strip_emotes=False),
        None,
        VOICES,
        {},
        100.0,
    )
    assert off.accepted and off.tts_text == "Kappa привет"


def test_only_emotes_are_skipped_with_reason() -> None:
    cfg = make_cfg(strip_emotes=True)
    for text, token in (
        ("!tts Kappa", "Kappa"),
        ("!tts irina Kappa", "Kappa"),
    ):
        decision = evaluate_message(
            make_msg(text=text, emote_spans=[span_of(text, token)]),
            cfg,
            None,
            VOICES,
            {},
            100.0,
        )
        assert not decision.accepted and decision.reason == "chat_filter", text
        assert decision.reason_text == "Только смайлы"
        assert decision.tts_text == "Kappa"
        assert decision.text_segments == [{"text": "Kappa", "spoken": False}]

    all_cfg = Config.model_validate(
        {
            "channel": "testchan",
            "allow_roles": {"all": True},
            "all_messages": {"enabled": True},
            "chat_filters": {"strip_emotes": True},
        }
    )
    plain = evaluate_message(
        make_msg(text="Cheer100", emote_spans=[(0, 8)]),
        all_cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert not plain.accepted and plain.reason_text == "Только смайлы"


def test_third_party_emotes_respect_case_and_toggle() -> None:
    cfg = make_cfg(strip_emotes=True, third_party_emote_sets=True)
    decision = evaluate_message(
        make_msg(text="!tts pepeD привет"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"pepeD"},
    )
    assert decision.accepted and decision.tts_text == "привет"

    lower = evaluate_message(
        make_msg(text="!tts peped привет"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"pepeD"},
    )
    assert lower.accepted and lower.tts_text == "peped привет"

    only = evaluate_message(
        make_msg(text="!tts pepeD,"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"pepeD"},
    )
    assert not only.accepted and only.reason_text == "Только смайлы"

    disabled = evaluate_message(
        make_msg(text="!tts pepeD привет"),
        make_cfg(strip_emotes=True, third_party_emote_sets=False),
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"pepeD"},
    )
    assert disabled.accepted and disabled.tts_text == "pepeD привет"


def test_cyrillic_third_party_emote_codes_are_not_treated_as_emotes() -> None:
    cfg = make_cfg(strip_emotes=True, third_party_emote_sets=True)
    text = "!tts МАЯКОВСКИЙ ЧТО ВЫ ВСЁ ПОДТЯГИВАЕТЕ ШТАНЫ"
    decision = evaluate_message(
        make_msg(text=text),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"ВСЁ", "pepeD"},
    )
    assert decision.accepted
    assert decision.tts_text == "МАЯКОВСКИЙ ЧТО ВЫ ВСЁ ПОДТЯГИВАЕТЕ ШТАНЫ"
    assert decision.text_segments == []
    assert all("не озвучено" not in line for line in decision.log_lines)

    mixed = evaluate_message(
        make_msg(text="!tts pepeD ВСЁ привет"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"ВСЁ", "pepeD"},
    )
    assert mixed.accepted and mixed.tts_text == "ВСЁ привет"

    stopped = evaluate_message(
        make_msg(text=text),
        make_cfg(strip_emotes=True, stop_words=["всё"]),
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"ВСЁ"},
    )
    assert stopped.accepted and "ВСЁ" not in stopped.tts_text
    assert any(
        segment["text"] == "ВСЁ" and not segment["spoken"]
        for segment in stopped.text_segments
    )


def test_invisible_twitch_padding_is_ignored() -> None:
    cfg = make_cfg(strip_emotes=True, third_party_emote_sets=True)
    # Twitch добавляет U+034F к повторным сообщениям; он не должен попадать в TTS.
    only = evaluate_message(
        make_msg(text="!tts LOL \u034f"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"LOL"},
    )
    assert not only.accepted and only.reason_text == "Только смайлы"
    assert only.tts_text == "LOL"
    assert only.text_segments == [{"text": "LOL", "spoken": False}]

    attached = evaluate_message(
        make_msg(text="!tts LOL\u034f"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"LOL"},
    )
    assert not attached.accepted and attached.reason_text == "Только смайлы"
    assert attached.text_segments == [{"text": "LOL", "spoken": False}]

    mixed = evaluate_message(
        make_msg(text="!tts LOL \u034f привет"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        emote_codes={"LOL"},
    )
    assert mixed.accepted and mixed.tts_text == "привет"
    assert mixed.text_segments == [
        {"text": "LOL", "spoken": False},
        {"text": "привет", "spoken": True},
    ]
    assert all("\u034f" not in line for line in mixed.log_lines)

    # Без включённых фильтров служебный символ тоже вычищается из текста.
    plain = evaluate_message(
        make_msg(text="!tts привет\u034f"), make_cfg(), None, VOICES, {}, 100.0
    )
    assert plain.accepted and plain.tts_text == "привет"

    assert normalize_message_text("привет \u034f") == "привет"


def test_stop_words_are_removed_case_insensitively_and_skip_empty_text() -> None:
    cfg = make_cfg(stop_words=["Привет", "привет", "эх"])
    assert cfg.chat_filters.stop_words == ["привет", "эх"]

    decision = evaluate_message(
        make_msg(text="!tts Привет, как дела"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert decision.accepted and decision.tts_text == "как дела"
    assert decision.text_segments == [
        {"text": "Привет,", "spoken": False},
        {"text": "как", "spoken": True},
        {"text": "дела", "spoken": True},
    ]
    assert any("не озвучено — Привет," in line for line in decision.log_lines)

    # Стоп-слова внутри другого токена не трогаем.
    inside = evaluate_message(
        make_msg(text="!tts приветик"), cfg, None, VOICES, {}, 100.0
    )
    assert inside.accepted and inside.tts_text == "приветик"

    only = evaluate_message(
        make_msg(text="!tts привет эх"), cfg, None, VOICES, {}, 100.0
    )
    assert not only.accepted and only.reason_text == "Только стоп-слова"

    text = "!tts Kappa привет"
    both = evaluate_message(
        make_msg(text=text, emote_spans=[span_of(text, "Kappa")]),
        make_cfg(strip_emotes=True, stop_words=["привет"]),
        None,
        VOICES,
        {},
        100.0,
    )
    assert not both.accepted and both.reason_text == "Только смайлы и стоп-слова"


def test_repeated_token_filter() -> None:
    cfg = make_cfg(skip_repeated_token=True, repeat_token_limit=3)
    for text in (
        "!tts привет привет привет",
        "!tts Привет, привет, привет!",
        "!tts Kappa Kappa Kappa",
    ):
        decision = evaluate_message(make_msg(text=text), cfg, None, VOICES, {}, 100.0)
        assert not decision.accepted and decision.reason == "chat_filter", text
        assert decision.reason_text == "Повтор слова/смайла подряд (3 раза)"

    two = evaluate_message(
        make_msg(text="!tts привет привет"), cfg, None, VOICES, {}, 100.0
    )
    assert two.accepted
    different = evaluate_message(
        make_msg(text="!tts привет пока привет"), cfg, None, VOICES, {}, 100.0
    )
    assert different.accepted


def test_repeated_phrase_filter() -> None:
    cfg = make_cfg(skip_repeated_token=True, repeat_token_limit=3)
    four = evaluate_message(
        make_msg(text="!tts " + " ".join(["привет как дела"] * 4)),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert not four.accepted and four.reason == "chat_filter"
    assert four.reason_text == "Повтор фразы «привет как дела» (4 раза)"

    three = evaluate_message(
        make_msg(text="!tts Привет, как дела! привет как дела\u034f привет как дела"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert not three.accepted
    assert three.reason_text == "Повтор фразы «привет как дела» (3 раза)"

    embedded = evaluate_message(
        make_msg(
            text="!tts ну привет как дела привет как дела привет как дела пока"
        ),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert not embedded.accepted
    assert embedded.reason_text == "Повтор фразы «привет как дела» (3 раза)"

    two = evaluate_message(
        make_msg(text="!tts привет как дела привет как дела"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert two.accepted

    cfg_two = make_cfg(skip_repeated_token=True, repeat_token_limit=2)
    two_limited = evaluate_message(
        make_msg(text="!tts привет как дела привет как дела"),
        cfg_two,
        None,
        VOICES,
        {},
        100.0,
    )
    assert not two_limited.accepted
    assert two_limited.reason_text == "Повтор фразы «привет как дела» (2 раза)"


def test_repeated_phrase_normalizes_long_phrase_reason() -> None:
    cfg = make_cfg(skip_repeated_token=True, repeat_token_limit=3)
    phrase = " ".join(f"слово{i}" for i in range(1, 15))
    decision = evaluate_message(
        make_msg(text="!tts " + " ".join([phrase] * 3)),
        cfg,
        None,
        VOICES,
        {},
        100.0,
    )
    assert not decision.accepted
    assert decision.reason_text is not None
    assert decision.reason_text.startswith("Повтор фразы «")
    assert decision.reason_text.endswith("…» (3 раза)")


def test_consecutive_repeat_filter_normalizes_phrase_chain() -> None:
    cfg = make_cfg(
        skip_consecutive_repeats=True,
        repeat_message_limit=2,
        repeat_window_sec=30,
    )
    state = ChatFilterState()
    assert normalize_message_text(
        "привет как дела привет как дела"
    ) == "привет как дела"
    assert normalize_message_text(
        "привет как дела привет как дела привет как дела"
    ) == "привет как дела"

    first = evaluate_message(
        make_msg(text="!tts привет как дела"),
        cfg,
        None,
        VOICES,
        {},
        100.0,
        filter_state=state,
    )
    assert first.accepted

    second = evaluate_message(
        make_msg(text="!tts привет как дела привет как дела"),
        cfg,
        None,
        VOICES,
        {},
        101.0,
        filter_state=state,
    )
    assert not second.accepted
    assert second.reason_text == "Повтор сообщения подряд (2-й раз)"

    third = evaluate_message(
        make_msg(text="!tts привет как дела привет как дела привет как дела"),
        cfg,
        None,
        VOICES,
        {},
        102.0,
        filter_state=state,
    )
    assert not third.accepted
    assert third.reason_text == "Повтор сообщения подряд (3-й раз)"


def test_normalize_message_text_collapses_mixed_and_long_repeats() -> None:
    assert normalize_message_text("a a b b a a b b a a b b") == "a b"
    assert normalize_message_text(" ".join(["слово"] * 500)) == "слово"
    assert (
        normalize_message_text(" ".join(["привет как дела"] * 40))
        == "привет как дела"
    )


def test_consecutive_repeat_filter_normalizes_series_and_window() -> None:
    cfg = make_cfg(
        skip_consecutive_repeats=True,
        repeat_message_limit=2,
        repeat_window_sec=30,
    )
    state = ChatFilterState()

    first = evaluate_message(
        make_msg(text="!tts привет"), cfg, None, VOICES, {}, 100.0, filter_state=state
    )
    assert first.accepted

    second = evaluate_message(
        make_msg(text="!tts привет привет"),
        cfg,
        None,
        VOICES,
        {},
        101.0,
        filter_state=state,
    )
    assert not second.accepted
    assert second.reason_text == "Повтор сообщения подряд (2-й раз)"

    third = evaluate_message(
        make_msg(text="!tts привет привет привет"),
        cfg,
        None,
        VOICES,
        {},
        102.0,
        filter_state=state,
    )
    assert not third.accepted
    assert third.reason_text == "Повтор сообщения подряд (3-й раз)"

    other_text = evaluate_message(
        make_msg(text="!tts пока"), cfg, None, VOICES, {}, 103.0, filter_state=state
    )
    assert other_text.accepted
    other_twice = evaluate_message(
        make_msg(text="!tts пока"), cfg, None, VOICES, {}, 104.0, filter_state=state
    )
    assert not other_twice.accepted

    other_nick = evaluate_message(
        make_msg(nick="viewer2", text="!tts пока"),
        cfg,
        None,
        VOICES,
        {},
        105.0,
        filter_state=state,
    )
    assert other_nick.accepted

    expired = evaluate_message(
        make_msg(text="!tts пока"),
        cfg,
        None,
        VOICES,
        {},
        200.0,
        filter_state=state,
    )
    assert expired.accepted

    state.reset()
    after_reset = evaluate_message(
        make_msg(text="!tts пока"),
        cfg,
        None,
        VOICES,
        {},
        201.0,
        filter_state=state,
    )
    assert after_reset.accepted


def _pipeline_event(
    text: str,
    message_id: str,
    nick: str = "viewer",
    *,
    fragments: list[dict] | None = None,
    reply_to: str | None = None,
) -> dict:
    event: dict = {
        "message_id": message_id,
        "chatter_user_login": nick,
        "chatter_user_name": nick,
        "message": {"text": text, "fragments": fragments or []},
        "badges": [],
    }
    if reply_to is not None:
        event["reply"] = {"parent_user_login": reply_to}
    return event


def test_pipeline_records_filter_skip_before_cooldown_and_does_not_consume_it(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 100},
            "fast_chat": {"enabled": False},
            "chat_filters": {
                "strip_emotes": True,
                "skip_replies_to_others": True,
                "allow_streamer_exception": True,
            },
        }
    )

    emote_event = _pipeline_event(
        "!tts Kappa",
        "flt-1",
        fragments=[
            {"type": "text", "text": "!tts "},
            {"type": "emote", "text": "Kappa", "emote": {"id": "25"}},
        ],
    )
    svc.handle_chat_event(emote_event)
    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert [job["skip_reason"] for job in skipped] == ["Только смайлы"]
    assert svc.stats["skipped"] == 1
    assert svc.last_used == {}

    svc.handle_chat_event(_pipeline_event("!tts привет", "flt-2"))
    assert svc.gen_queue.qsize() == 1
    accepted = svc.gen_queue.get_nowait()
    assert accepted.text == "привет"

    svc.handle_chat_event(
        _pipeline_event("!tts снова", "flt-3", reply_to="other")
    )
    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert [job["skip_reason"] for job in skipped] == [
        "Только смайлы",
        "Ответ другому зрителю: @other",
    ]
    assert svc.stats["skipped"] == 2

    logs = [item["message"] for item in svc.ring_log.snapshot(500)]
    filter_logs = [line for line in logs if "фильтр сообщений" in line]
    assert len(filter_logs) == 1
    assert "Только смайлы" in filter_logs[0]


def test_pipeline_skips_blocked_user_with_history_and_rate_limited_log(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 100},
            "fast_chat": {"enabled": False},
            "all_messages": {"enabled": False},
        }
    )
    svc.users.set_user("viewer", level="whitelist", blocked=True, no_command=True)

    svc.handle_chat_event(_pipeline_event("привет", "blk-1"))
    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["id"] == "blk-1"]
    assert len(skipped) == 1
    assert skipped[0]["status"] == "skipped"
    assert skipped[0]["skip_reason"] == "Озвучка запрещена (настройка пользователя)"
    assert svc.stats["skipped"] == 1
    assert svc.last_used == {}

    svc.handle_chat_event(_pipeline_event("!tts снова", "blk-2"))
    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["status"] == "skipped"]
    assert [job["id"] for job in skipped] == ["blk-1", "blk-2"]
    assert svc.stats["skipped"] == 2
    logs = [item["message"] for item in svc.ring_log.snapshot(500)]
    blocked_logs = [line for line in logs if "запрет озвучки" in line]
    assert len(blocked_logs) == 1
    assert "пропущено 1" in blocked_logs[0]
    assert "viewer" in blocked_logs[0]

    svc.users.set_user("viewer", level="whitelist", blocked=False, no_command=True)
    svc.handle_chat_event(_pipeline_event("можно", "blk-3"))
    assert svc.gen_queue.qsize() == 1
    job = svc.gen_queue.get_nowait()
    assert job.text == "можно"


def test_pipeline_skips_repeated_phrase_and_logs_reason(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {"enabled": False},
            "chat_filters": {"skip_repeated_token": True, "repeat_token_limit": 3},
        }
    )
    text = "!tts " + " ".join(["привет как дела"] * 4)
    svc.handle_chat_event(_pipeline_event(text, "phr-1"))
    assert svc.gen_queue.qsize() == 0
    skipped = [job for job in svc.jobs_snapshot() if job["id"] == "phr-1"]
    assert len(skipped) == 1
    assert skipped[0]["status"] == "skipped"
    assert skipped[0]["skip_reason"] == "Повтор фразы «привет как дела» (4 раза)"
    assert svc.stats["skipped"] == 1
    assert svc.last_used == {}
    logs = [item["message"] for item in svc.ring_log.snapshot(500)]
    assert any(
        "фильтр сообщений" in line
        and "Повтор фразы «привет как дела» (4 раза)" in line
        for line in logs
    )

    svc.handle_chat_event(_pipeline_event("!tts привет как дела", "phr-2"))
    assert svc.gen_queue.qsize() == 1
    job = svc.gen_queue.get_nowait()
    assert job.text == "привет как дела"


def test_pipeline_stores_text_segments_and_logs_dropped_words(service) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {"enabled": False},
            "chat_filters": {"strip_emotes": True, "stop_words": ["эх"]},
        }
    )

    svc.handle_chat_event(
        _pipeline_event(
            "!tts Kappa эх привет",
            "seg-1",
            fragments=[
                {"type": "text", "text": "!tts "},
                {"type": "emote", "text": "Kappa", "emote": {"id": "25"}},
                {"type": "text", "text": " эх привет"},
            ],
        )
    )
    assert svc.gen_queue.qsize() == 1
    job = svc.gen_queue.get_nowait()
    assert job.text == "привет"
    snapshot = svc.jobs_snapshot()[0]
    assert snapshot["text"] == "привет"
    assert snapshot["text_segments"] == [
        {"text": "Kappa", "spoken": False},
        {"text": "эх", "spoken": False},
        {"text": "привет", "spoken": True},
    ]
    logs = [item["message"] for item in svc.ring_log.snapshot(500)]
    assert any("не озвучено — Kappa, эх" in line for line in logs)

    svc.handle_chat_event(
        _pipeline_event(
            "!tts Kappa",
            "seg-2",
            fragments=[
                {"type": "text", "text": "!tts "},
                {"type": "emote", "text": "Kappa", "emote": {"id": "25"}},
            ],
        )
    )
    skipped = [j for j in svc.jobs_snapshot() if j["id"] == "seg-2"]
    assert len(skipped) == 1
    assert skipped[0]["status"] == "skipped"
    assert skipped[0]["skip_reason"] == "Только смайлы"
    assert skipped[0]["text"] == "Kappa"
    assert skipped[0]["text_segments"] == [{"text": "Kappa", "spoken": False}]
    logs = [item["message"] for item in svc.ring_log.snapshot(500)]
    assert any(
        "фильтр сообщений" in line and "Только смайлы" in line and "!tts Kappa" in line
        for line in logs
    )


def test_pipeline_uses_loaded_third_party_emote_codes(service, monkeypatch) -> None:
    svc = service
    svc.store.update(
        {
            "allow_roles": {"all": True},
            "cooldown": {"all": 0},
            "fast_chat": {"enabled": False},
            "chat_filters": {
                "strip_emotes": True,
                "third_party_emote_sets": True,
            },
        }
    )

    class FakeCatalog:
        def __init__(self) -> None:
            self.refresh_calls = 0

        def set_broadcaster_id(self, broadcaster_id: str) -> None:
            pass

        def ensure_refresh(self) -> None:
            self.refresh_calls += 1

        def codes(self) -> frozenset[str]:
            return frozenset({"pepeD"})

    fake = FakeCatalog()
    monkeypatch.setattr(svc._pipeline, "emote_catalog", fake)

    svc.handle_chat_event(_pipeline_event("!tts pepeD привет", "tp-1"))
    assert svc.gen_queue.qsize() == 1
    job = svc.gen_queue.get_nowait()
    assert job.text == "привет"
    assert fake.refresh_calls >= 1

    svc.handle_chat_event(_pipeline_event("!tts pepeD", "tp-2"))
    skipped = [j for j in svc.jobs_snapshot() if j["status"] == "skipped"]
    assert skipped and skipped[-1]["skip_reason"] == "Только смайлы"

    svc.handle_chat_event(_pipeline_event("!tts pepeD \u034f", "tp-3"))
    assert svc.gen_queue.qsize() == 0
    skipped = [j for j in svc.jobs_snapshot() if j["status"] == "skipped"]
    assert skipped[-1]["id"] == "tp-3"
    assert skipped[-1]["skip_reason"] == "Только смайлы"
    assert skipped[-1]["text"] == "pepeD"
    assert skipped[-1]["text_segments"] == [{"text": "pepeD", "spoken": False}]

    svc.handle_chat_event(_pipeline_event("!tts pepeD \u034f привет", "tp-4"))
    assert svc.gen_queue.qsize() == 1
    job = svc.gen_queue.get_nowait()
    assert job.text == "привет"
    accepted = [j for j in svc.jobs_snapshot() if j["id"] == "tp-4"][0]
    assert accepted["text_segments"] == [
        {"text": "pepeD", "spoken": False},
        {"text": "привет", "spoken": True},
    ]
    logs = [item["message"] for item in svc.ring_log.snapshot(500)]
    assert all("\u034f" not in line for line in logs)


def test_emote_catalog_parses_provider_payloads() -> None:
    assert parse_7tv_emotes(
        {"emote_set": {"emotes": [{"name": "pepeD"}, {"name": ""}, "bad"]}}
    ) == {"pepeD"}
    assert parse_7tv_emotes({}) == set()
    assert parse_bttv_emotes(
        {
            "channelEmotes": [{"code": "LULW"}],
            "sharedEmotes": [{"code": "KEKW"}, {"name": "catJAM"}],
        }
    ) == {"LULW", "KEKW", "catJAM"}
    assert parse_ffz_emotes(
        {"sets": {"1": {"emoticons": [{"name": "catJAM"}, {"name": ""}]}, "2": {}}}
    ) == {"catJAM"}
    assert parse_ffz_emotes({"sets": []}) == set()


def _provider_transport(*, fail: set[str] | None = None) -> httpx.MockTransport:
    failing = fail or set()

    def handler(request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").lower()
        if host == "7tv.io":
            if "7tv" in failing:
                return httpx.Response(500, text="down")
            return httpx.Response(
                200,
                json={"emote_set": {"emotes": [{"name": "pepeD"}, {"name": "Kappa"}]}},
            )
        if host == "api.betterttv.net":
            if "bttv" in failing:
                return httpx.Response(503, text="down")
            return httpx.Response(
                200,
                json={
                    "channelEmotes": [{"code": "LULW"}],
                    "sharedEmotes": [{"code": "KEKW"}],
                },
            )
        if host == "api.frankerfacez.com":
            if "ffz" in failing:
                return httpx.Response(502, text="down")
            return httpx.Response(
                200, json={"sets": {"1": {"emoticons": [{"name": "catJAM"}]}}}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_fetch_emote_codes_ignores_redirects_and_oversized_responses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").lower()
        if host == "7tv.io":
            return httpx.Response(
                302, headers={"Location": "https://evil.example/emotes.json"}
            )
        if host == "api.betterttv.net":
            return httpx.Response(200, content=b'{"x":"' + b"a" * 200 + b'"}')
        if host == "api.frankerfacez.com":
            return httpx.Response(
                200, json={"sets": {"1": {"emoticons": [{"name": "catJAM"}]}}}
            )
        return httpx.Response(404)

    codes, succeeded, errors = fetch_emote_codes(
        "12345", transport=httpx.MockTransport(handler), max_bytes=100
    )
    assert codes == {"catJAM"}
    assert succeeded == 1
    assert any(error == "7TV: HTTP 302" for error in errors)
    assert any(error.startswith("BTTV:") for error in errors)
    assert not any("FFZ" in error for error in errors)


def test_fetch_emote_codes_queries_providers_in_parallel() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = (request.url.host or "").lower()
        time.sleep(0.15)
        if host == "7tv.io":
            return httpx.Response(
                200, json={"emote_set": {"emotes": [{"name": "A"}]}}
            )
        if host == "api.betterttv.net":
            return httpx.Response(200, json={"channelEmotes": [{"code": "B"}]})
        if host == "api.frankerfacez.com":
            return httpx.Response(
                200, json={"sets": {"1": {"emoticons": [{"name": "C"}]}}}
            )
        return httpx.Response(404)

    started = time.perf_counter()
    codes, succeeded, errors = fetch_emote_codes(
        "12345", timeout=2.0, transport=httpx.MockTransport(handler)
    )
    elapsed = time.perf_counter() - started
    assert codes == {"A", "B", "C"}
    assert succeeded == 3 and errors == []
    assert elapsed < 0.3


def test_fetch_emote_codes_combines_providers_and_keeps_partial_success() -> None:
    codes, succeeded, errors = fetch_emote_codes(
        "12345", transport=_provider_transport()
    )
    assert codes == {"pepeD", "Kappa", "LULW", "KEKW", "catJAM"}
    assert succeeded == 3 and errors == []

    partial_codes, partial_ok, partial_errors = fetch_emote_codes(
        "12345", transport=_provider_transport(fail={"bttv"})
    )
    assert partial_ok == 2
    assert partial_errors == ["BTTV: HTTP 503"]
    assert partial_codes == {"pepeD", "Kappa", "catJAM"}
    assert "LULW" not in partial_codes


def test_emote_catalog_fail_open_and_background_refresh() -> None:
    catalog = EmoteCatalog(transport=_provider_transport(fail={"7tv", "bttv", "ffz"}))
    catalog.set_broadcaster_id("123")
    assert catalog.refresh_now() == frozenset()

    working = EmoteCatalog(transport=_provider_transport())
    working.set_broadcaster_id("123")
    working.ensure_refresh()
    deadline = time.time() + 3.0
    while not working.codes() and time.time() < deadline:
        time.sleep(0.01)
    assert "pepeD" in working.codes()

    working.set_broadcaster_id("456")
    assert working.codes() == frozenset()


def test_chat_filters_config_defaults_and_stop_words_normalization() -> None:
    cfg = Config.model_validate(
        {"chat_filters": {"stop_words": [" Привет ", "привет, эх", "Kappa"]}}
    )
    assert cfg.chat_filters.stop_words == ["привет", "эх", "kappa"]
    assert cfg.chat_filters.skip_replies_to_others is False
    assert cfg.chat_filters.allow_streamer_exception is True
    assert cfg.chat_filters.strip_emotes is False
    assert cfg.chat_filters.third_party_emote_sets is True
    assert cfg.chat_filters.repeat_token_limit == 3
    assert cfg.chat_filters.repeat_message_limit == 2
    assert cfg.chat_filters.repeat_window_sec == 30


def test_unicode_emojis_are_stripped_only_with_strip_emotes() -> None:
    assert strip_unicode_emojis("привет 👋😀🔥") == "привет "
    assert strip_unicode_emojis("x🇷🇺y") == "xy"
    assert strip_unicode_emojis("👨‍👩‍👧") == ""
    assert strip_unicode_emojis("1️⃣ ок") == " ок"
    assert strip_unicode_emojis("обычный текст № 5 + 2") == "обычный текст № 5 + 2"

    enabled = evaluate_message(
        make_msg(text="!tts Привет 😀 чат"),
        make_cfg(strip_emotes=True),
        None,
        VOICES,
        {},
        100.0,
    )
    assert enabled.accepted
    assert enabled.tts_text == "Привет чат"
    assert enabled.speak_text == "Привет чат"
    assert enabled.text_segments == [
        {"text": "Привет", "spoken": True},
        {"text": "😀", "spoken": False},
        {"text": "чат", "spoken": True},
    ]
    assert any("😀" in line and "не озвучено" in line for line in enabled.log_lines)

    disabled = evaluate_message(
        make_msg(text="!tts Привет 😀 чат"),
        make_cfg(strip_emotes=False),
        None,
        VOICES,
        {},
        100.0,
    )
    assert disabled.accepted
    assert disabled.tts_text == "Привет 😀 чат"
    assert disabled.speak_text == "Привет 😀 чат"


def test_unicode_emoji_only_message_is_skipped_when_strip_emotes() -> None:
    decision = evaluate_message(
        make_msg(text="!tts 😀🔥"),
        make_cfg(strip_emotes=True),
        None,
        VOICES,
        {},
        100.0,
    )
    assert not decision.accepted
    assert decision.reason == "chat_filter"
    assert decision.reason_text == "Только смайлы"
    assert decision.tts_text == "😀🔥"
    assert decision.text_segments == [{"text": "😀🔥", "spoken": False}]


def test_attached_unicode_emoji_is_not_spoken_but_stays_in_segments() -> None:
    decision = evaluate_message(
        make_msg(text="!tts привет😀!"),
        make_cfg(strip_emotes=True),
        None,
        VOICES,
        {},
        100.0,
    )
    assert decision.accepted
    assert decision.tts_text == "привет!"
    assert decision.speak_text == "привет!"
    assert decision.text_segments == [{"text": "привет😀!", "spoken": True}]
    assert any("😀" in line and "не озвучено" in line for line in decision.log_lines)


def test_unicode_emoji_filter_combines_with_text_normalization() -> None:
    decision = evaluate_message(
        make_msg(text="!tts 1 500 ₽ 😀"),
        make_cfg(strip_emotes=True),
        None,
        VOICES,
        {},
        100.0,
    )
    assert decision.accepted
    assert decision.tts_text == "1 500 ₽"
    assert decision.speak_text == "1500 рублей"
    assert decision.text_segments == [
        {"text": "1", "spoken": True},
        {"text": "500", "spoken": True},
        {"text": "₽", "spoken": True},
        {"text": "😀", "spoken": False},
    ]
