"""Нормализация текста перед TTS: разряды, единицы/валюты и сленг.

Чистые функции без сети, настроек и движков. Эмодзи не удаляются: при
включённом фильтре «Не читать смайлы» их вырезает `chat_filters.filter_text`.
"""

from __future__ import annotations

import re

# Полные последовательности групп цифр через пробел: «1 500», «8 800 555 35 35».
# Склеиваем только валидные разряды, иначе телефон или дата остаются как есть.
_DIGIT_RUN_RE = re.compile(r"(?<![0-9])[0-9]{1,3}(?: [0-9]+)+(?![0-9]| [0-9])")

# (one, few, many, fractional) — для дробных всегда родительный единственного.
_UNIT_FORMS: dict[str, tuple[str, str, str, str]] = {
    "%": ("процент", "процента", "процентов", "процента"),
    "₽": ("рубль", "рубля", "рублей", "рубля"),
    "РУБ": ("рубль", "рубля", "рублей", "рубля"),
    "РУБ.": ("рубль", "рубля", "рублей", "рубля"),
    "$": ("доллар", "доллара", "долларов", "доллара"),
    "€": ("евро", "евро", "евро", "евро"),
    "ГБ": ("гигабайт", "гигабайта", "гигабайт", "гигабайта"),
    "ТБ": ("терабайт", "терабайта", "терабайт", "терабайта"),
    "МБ": ("мегабайт", "мегабайта", "мегабайт", "мегабайта"),
    "КБ": ("килобайт", "килобайта", "килобайт", "килобайта"),
}

_UNIT_PATTERN = re.compile(
    r"(?<![0-9.,])([0-9]+(?:[.,][0-9]+)?)\s*("
    + "|".join(re.escape(key) for key in sorted(_UNIT_FORMS, key=len, reverse=True))
    + r")(?![\w])",
    re.IGNORECASE,
)

_USD_PREFIX_RE = re.compile(
    r"(?<![0-9A-Za-zА-Яа-яЁё])\$\s*([0-9]+(?:[.,][0-9]+)?)"
)

# Аббревиатуры не переводим по смыслу (FPS — не всегда «кадры в секунду»),
# а проговариваем русскими названиями букв.
_ACRONYM_RE = re.compile(r"(?<!\w)FPS(?!\w)", re.IGNORECASE)

_MONTHS = (
    "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
)
_DATE_RANGE_RE = re.compile(
    rf"(?<![0-9а-яё])с\s+([0-9]{{1,2}})\s+по\s+([0-9]{{1,2}})\s+({_MONTHS})(?!\w)",
    re.IGNORECASE,
)
_DATE_RE = re.compile(rf"(?<![0-9])([0-9]{{1,2}})\s+({_MONTHS})(?!\w)", re.IGNORECASE)

# (родительный, дательный, именительный/винительный средний) для чисел месяца.
_DAY_ORDINALS: dict[int, tuple[str, str, str]] = {
    1: ("первого", "первому", "первое"),
    2: ("второго", "второму", "второе"),
    3: ("третьего", "третьему", "третье"),
    4: ("четвёртого", "четвёртому", "четвёртое"),
    5: ("пятого", "пятому", "пятое"),
    6: ("шестого", "шестому", "шестое"),
    7: ("седьмого", "седьмому", "седьмое"),
    8: ("восьмого", "восьмому", "восьмое"),
    9: ("девятого", "девятому", "девятое"),
    10: ("десятого", "десятому", "десятое"),
    11: ("одиннадцатого", "одиннадцатому", "одиннадцатое"),
    12: ("двенадцатого", "двенадцатому", "двенадцатое"),
    13: ("тринадцатого", "тринадцатому", "тринадцатое"),
    14: ("четырнадцатого", "четырнадцатому", "четырнадцатое"),
    15: ("пятнадцатого", "пятнадцатому", "пятнадцатое"),
    16: ("шестнадцатого", "шестнадцатому", "шестнадцатое"),
    17: ("семнадцатого", "семнадцатому", "семнадцатое"),
    18: ("восемнадцатого", "восемнадцатому", "восемнадцатое"),
    19: ("девятнадцатого", "девятнадцатому", "девятнадцатое"),
    20: ("двадцатого", "двадцатому", "двадцатое"),
    30: ("тридцатого", "тридцатому", "тридцатое"),
}
_TENS_CARDINAL = {20: "двадцать", 30: "тридцать"}
_DATE_DATIVE_PREV = {"к", "ко"}
_DATE_NEUTER_PREV = {"сегодня", "завтра", "вчера", "число", "дата", "праздник", "по"}

# Открытый словарь: список не окончательный и пополняется по мере реальных
# проблем с произношением. Сюда попадают только аббревиатуры и латиница,
# которые TTS читает плохо; обычный разговорный текст и сленг не заменяем.
_SLANG: dict[str, str] = {
    "gg wp": "джи джи вэ пэ",
    "спс": "спасибо",
    "пж": "пожалуйста",
    "плс": "пожалуйста",
    "gg": "джи джи",
    "wp": "вэ пэ",
}


def _slang_fragment(phrase: str) -> str:
    return r"\s+".join(re.escape(part) for part in phrase.split())


_SLANG_RE = re.compile(
    r"(?<!\w)(?:"
    + "|".join(
        _slang_fragment(key) for key in sorted(_SLANG, key=len, reverse=True)
    )
    + r")(?!\w)",
    re.IGNORECASE,
)


def _ru_plural(number: int, one: str, few: str, many: str) -> str:
    """Русская форма существительного после числа (11–14 — всегда many)."""
    value = abs(int(number))
    if value % 100 in (11, 12, 13, 14):
        return many
    last = value % 10
    if last == 1:
        return one
    if 2 <= last <= 4:
        return few
    return many


def _unit_form(number_text: str, forms: tuple[str, str, str, str]) -> str:
    if "." in number_text or "," in number_text:
        return forms[3]
    return _ru_plural(int(number_text), forms[0], forms[1], forms[2])


def _join_digit_groups(match: re.Match[str]) -> str:
    groups = match.group(0).split(" ")
    valid = (
        len(groups) >= 2
        and 1 <= len(groups[0]) <= 3
        and all(len(group) == 3 for group in groups[1:])
    )
    return "".join(groups) if valid else match.group(0)


def _replace_unit(match: re.Match[str]) -> str:
    number_text, unit = match.group(1), match.group(2)
    forms = _UNIT_FORMS.get(unit.upper())
    if forms is None:
        return match.group(0)
    return f"{number_text} {_unit_form(number_text, forms)}"


def _replace_usd_prefix(match: re.Match[str]) -> str:
    number_text = match.group(1)
    return f"{number_text} {_unit_form(number_text, _UNIT_FORMS['$'])}"


def _match_case(source: str, target: str) -> str:
    if source[:1].isupper() and target[:1].islower():
        return target[:1].upper() + target[1:]
    return target


def _replace_slang(match: re.Match[str]) -> str:
    found = " ".join(match.group(0).lower().split())
    target = _SLANG.get(found)
    if target is None:
        return match.group(0)
    return _match_case(match.group(0), target)


def _ordinal_day(day: int, form: int) -> str:
    direct = _DAY_ORDINALS.get(day)
    if direct is not None:
        return direct[form]
    tens, unit = divmod(day, 10)
    tens_word = _TENS_CARDINAL.get(tens * 10)
    unit_form = _DAY_ORDINALS.get(unit)
    if tens_word and unit_form:
        return f"{tens_word} {unit_form[form]}"
    return str(day)


def _replace_date_range(match: re.Match[str]) -> str:
    first, last = int(match.group(1)), int(match.group(2))
    if not (1 <= first <= 31 and 1 <= last <= 31):
        return match.group(0)
    month = match.group(3).lower()
    return f"с {_ordinal_day(first, 0)} по {_ordinal_day(last, 2)} {month}"


def _replace_date(match: re.Match[str]) -> str:
    day = int(match.group(1))
    if not 1 <= day <= 31:
        return match.group(0)
    month = match.group(2).lower()
    prefix = match.string[: match.start()].rstrip()
    prev_match = re.search(r"([A-Za-zА-Яа-яЁё]+)$", prefix)
    prev = prev_match.group(1).lower() if prev_match else ""
    if prev in _DATE_DATIVE_PREV:
        form = 1
    elif prev in _DATE_NEUTER_PREV:
        form = 2
    else:
        form = 0
    return f"{_ordinal_day(day, form)} {month}"


def normalize_for_tts(text: str) -> str:
    """Подготовить текст сообщения к озвучке, не меняя эмодзи и пунктуацию."""
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if not value:
        return ""
    value = _DIGIT_RUN_RE.sub(_join_digit_groups, value)
    value = _DATE_RANGE_RE.sub(_replace_date_range, value)
    value = _DATE_RE.sub(_replace_date, value)
    value = _USD_PREFIX_RE.sub(_replace_usd_prefix, value)
    value = _UNIT_PATTERN.sub(_replace_unit, value)
    value = _ACRONYM_RE.sub("эф-пи-эс", value)
    value = _SLANG_RE.sub(_replace_slang, value)
    return re.sub(r"\s+", " ", value).strip()
