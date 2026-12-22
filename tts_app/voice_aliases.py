"""Канонические имена голосов и совместимость со старыми алиасами."""

from __future__ import annotations

SUPERTONIC_VOICES = [f"F{i}" for i in range(1, 6)] + [f"M{i}" for i in range(1, 6)]
PIPER_VOICES = ["natasha", "irina", "ruslan", "dmitri", "denis"]

# Старые алиасы из voices.py. Пустая строка — голос удалён (онлайн gTTS).
LEGACY_ALIASES = {
    "piper_natasha": "natasha",
    "piper_irina": "irina",
    "piper_ruslan": "ruslan",
    "piper_dmitri": "dmitri",
    "piper_denis": "denis",
    "robot": "",
    "slowbot": "",
}


def normalize_voice_alias(raw: str | None) -> str:
    """Привести алиас голоса к каноническому виду (или '' для удалённых)."""
    value = str(raw or "").strip().lower()
    if not value:
        return ""
    if value in LEGACY_ALIASES:
        return LEGACY_ALIASES[value]
    if value.startswith("supertonic_"):
        value = value[len("supertonic_"):]
    elif value.startswith("piper_"):
        value = value[len("piper_"):]
    return value.strip()
