"""Движок Piper (piper-tts, локальный ONNX, CPU)."""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Iterator

import numpy as np

from .audio_utils import OUTPUT_RATE, float_to_pcm16_mono

_ALIAS_RE = re.compile(r"^[a-z]{2}_[A-Z]{2}-([^-]+)-", re.IGNORECASE)


def _alias_from_model(path: Path) -> str:
    stem = path.stem  # ru_RU-natasha-medium
    match = _ALIAS_RE.match(stem)
    if match:
        return match.group(1).lower()
    return re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_")


class PiperEngine:
    engine_id = "piper"

    def __init__(self, models_dir: Path) -> None:
        self.models_dir = Path(models_dir)
        self._voices: dict[str, Path] = {}
        self._loaded: dict[str, object] = {}
        self._lock = threading.RLock()
        self._discover()

    def _discover(self) -> None:
        self._voices.clear()
        if not self.models_dir.is_dir():
            return
        for onnx_path in sorted(self.models_dir.glob("*.onnx")):
            config_path = onnx_path.with_name(onnx_path.name + ".json")
            if not config_path.is_file():
                continue
            alias = _alias_from_model(onnx_path)
            if alias:
                self._voices.setdefault(alias, onnx_path)

    def available_voices(self) -> list[str]:
        return sorted(self._voices.keys())

    def _get_voice(self, voice_id: str):
        key = voice_id.lower()
        with self._lock:
            cached = self._loaded.get(key)
            if cached is not None:
                return cached
            model_path = self._voices.get(key)
            if model_path is None:
                raise ValueError(f"нет такого голоса Piper: {voice_id}. Есть: {', '.join(self.available_voices())}")
            try:
                from piper_tts import PiperVoice, SynthesisConfig
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"piper-tts недоступен: {exc}") from exc
            voice = PiperVoice.load(str(model_path), config_path=str(model_path) + ".json")
            # Прогреваем модель короткой фразой, чтобы первая озвучка не ждала
            # инициализации. Генератор дочитываем до конца: ранний break оставляет
            # синтез незавершённым и первый реальный запрос может вернуть пусто.
            try:
                synth = SynthesisConfig(noise_scale=0.5, noise_w_scale=0.333)
                for _ in voice.synthesize("Привет", synth):
                    pass
            except Exception:
                pass
            self._loaded[key] = voice
            return voice

    def warmup(self, voice_id: str) -> None:
        """Загрузить и прогреть голос Piper, чтобы первая фраза не ждала загрузки."""
        self._get_voice(voice_id)

    def unload(self) -> bool:
        """Выгрузить загруженные голоса Piper; при следующем синтезе загрузятся заново."""
        with self._lock:
            had_loaded = bool(self._loaded)
            self._loaded.clear()
            return had_loaded

    def synthesize(self, text: str, voice_id: str, stop_event: threading.Event) -> Iterator[bytes]:
        chunks: list[bytes] = []
        with self._lock:
            voice = self._get_voice(voice_id)
            try:
                from piper_tts import SynthesisConfig
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(f"piper-tts недоступен: {exc}") from exc
            synth = SynthesisConfig(noise_scale=0.5, noise_w_scale=0.333)
            for chunk in voice.synthesize(text, synth):
                if stop_event.is_set():
                    return
                audio = np.frombuffer(chunk.audio_int16_bytes, dtype="<i2").astype(np.float32) / 32768.0
                if len(audio):
                    chunks.append(float_to_pcm16_mono(audio, int(chunk.sample_rate), OUTPUT_RATE))
        for pcm in chunks:
            if stop_event.is_set():
                return
            yield pcm
