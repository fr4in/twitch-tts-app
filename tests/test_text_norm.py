from __future__ import annotations

import pytest

from tts_app.text_norm import normalize_for_tts


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Сегодня донат 1 500 рублей", "Сегодня донат 1500 рублей"),
        ("всего 1 500 000 символов", "всего 1500000 символов"),
        ("1\u00a0500 ₽", "1500 рублей"),
        ("скидка 2 499 руб.", "скидка 2499 рублей"),
        ("цена 4 990 ₽", "цена 4990 рублей"),
        ("1 500,50 ₽", "1500,50 рубля"),
    ],
)
def test_normalize_digit_groups(raw: str, expected: str) -> None:
    assert normalize_for_tts(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "8 800 555 35 35",
        "Звони 8 800 555 35 35 после 19 30",
        "1 2",
        "1 23",
        "1234 567",
        "версия 1.2.3",
        "встреча в 19:30",
    ],
)
def test_normalize_digit_groups_keeps_phones_dates_and_versions(raw: str) -> None:
    assert normalize_for_tts(raw) == raw


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("25%", "25 процентов"),
        ("25 %", "25 процентов"),
        ("1%", "1 процент"),
        ("2%", "2 процента"),
        ("5%", "5 процентов"),
        ("11%", "11 процентов"),
        ("12%", "12 процентов"),
        ("13%", "13 процентов"),
        ("14%", "14 процентов"),
        ("21%", "21 процент"),
        ("22%", "22 процента"),
        ("1,5%", "1,5 процента"),
        ("2,5%", "2,5 процента"),
        ("1500₽", "1500 рублей"),
        ("1500 ₽", "1500 рублей"),
        ("1 ₽", "1 рубль"),
        ("2 ₽", "2 рубля"),
        ("5 ₽", "5 рублей"),
        ("1,5 ₽", "1,5 рубля"),
        ("$10", "10 долларов"),
        ("$ 10", "10 долларов"),
        ("1$", "1 доллар"),
        ("2$", "2 доллара"),
        ("5$", "5 долларов"),
        ("1,5$", "1,5 доллара"),
        ("16ГБ", "16 гигабайт"),
        ("16 ГБ", "16 гигабайт"),
        ("1 ГБ", "1 гигабайт"),
        ("2 ГБ", "2 гигабайта"),
        ("5 ГБ", "5 гигабайт"),
        ("11 ГБ", "11 гигабайт"),
        ("16 ГБ", "16 гигабайт"),
        ("21 ГБ", "21 гигабайт"),
        ("22 ГБ", "22 гигабайта"),
        ("1,5 ГБ", "1,5 гигабайта"),
        ("1 ТБ", "1 терабайт"),
        ("2 ТБ", "2 терабайта"),
        ("5 ТБ", "5 терабайт"),
        ("1,5 ТБ", "1,5 терабайта"),
        ("144 FPS", "144 эф-пи-эс"),
        ("60 fps", "60 эф-пи-эс"),
        ("1 FPS", "1 эф-пи-эс"),
        ("1,5 FPS", "1,5 эф-пи-эс"),
    ],
)
def test_normalize_units_currency_and_percent(raw: str, expected: str) -> None:
    assert normalize_for_tts(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("спс", "спасибо"),
        ("Спс", "Спасибо"),
        ("СПС", "Спасибо"),
        ("пж", "пожалуйста"),
        ("плс", "пожалуйста"),
        ("щас", "щас"),
        ("чё", "чё"),
        ("Чё там по планам?", "Чё там по планам?"),
        ("gg wp", "джи джи вэ пэ"),
        ("GG WP", "Джи джи вэ пэ"),
        ("gg", "джи джи"),
        ("wp", "вэ пэ"),
        ("FPS", "эф-пи-эс"),
        ("играю в fps", "играю в эф-пи-эс"),
        ("спсб Kappa го", "спсб Kappa го"),
    ],
)
def test_normalize_slang_dictionary(raw: str, expected: str) -> None:
    assert normalize_for_tts(raw) == expected


def test_normalize_keeps_emojis() -> None:
    assert normalize_for_tts("Привет 👋 1 500 ₽") == "Привет 👋 1500 рублей"
    assert normalize_for_tts("👨‍👩‍👧 25%") == "👨‍👩‍👧 25 процентов"
    assert normalize_for_tts("😀🔥") == "😀🔥"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("до 31 декабря", "до тридцать первого декабря"),
        ("с 1 января", "с первого января"),
        ("после 23 февраля", "после двадцать третьего февраля"),
        ("к 8 марта", "к восьмому марта"),
        ("сегодня 31 декабря", "сегодня тридцать первое декабря"),
        ("завтра 1 мая", "завтра первое мая"),
        ("по 5 января", "по пятое января"),
        ("с 1 по 5 января", "с первого по пятое января"),
        ("Скидка действует до 31 декабря.", "Скидка действует до тридцать первого декабря."),
    ],
)
def test_normalize_dates(raw: str, expected: str) -> None:
    assert normalize_for_tts(raw) == expected


def test_normalize_dates_keeps_invalid_days_and_numbers() -> None:
    assert normalize_for_tts("32 декабря") == "32 декабря"
    assert normalize_for_tts("1 500 декабря") == "1500 декабря"
    assert normalize_for_tts("в 19:30 31 декабря") == "в 19:30 тридцать первого декабря"


def test_normalize_combined_phrases_and_idempotence() -> None:
    raw = "Скидка 40%: 2 499 ₽, 16ГБ и 144 FPS, спс 😀"
    expected = "Скидка 40 процентов: 2499 рублей, 16 гигабайт и 144 эф-пи-эс, спасибо 😀"
    assert normalize_for_tts(raw) == expected
    assert normalize_for_tts(expected) == expected
    assert normalize_for_tts("  Привет   мир  ") == "Привет мир"
    assert normalize_for_tts("") == ""

    dated = "Скидка 40% действует до 31 декабря, 2 499 ₽ вместо 4 990 ₽."
    normalized = normalize_for_tts(dated)
    assert normalized == (
        "Скидка 40 процентов действует до тридцать первого декабря, "
        "2499 рублей вместо 4990 рублей."
    )
    assert normalize_for_tts(normalized) == normalized
