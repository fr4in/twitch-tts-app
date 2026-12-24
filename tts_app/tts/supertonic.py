"""Движок Supertonic 3 (локальный ONNX Runtime, CPU).

Обёртка над supertonic_helper.py (MIT, официальный пример Supertonic),
логика синтеза повторяет voice/light_service.py из Twitch AI Moderator:
чанки текста, нормализация пика, ресемплинг в 24 кГц PCM.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path
from typing import Iterator

import numpy as np

from ..voice_aliases import SUPERTONIC_VOICES
from .audio_utils import OUTPUT_RATE, float_to_pcm16_mono, silence_pcm


class SupertonicEngine:
    engine_id = "supertonic"

    def __init__(
        self,
        model_dir: Path,
        *,
        lang: str = "ru",
        steps: int = 8,
        speed: float = 1.0,
    ) -> None:
        self.model_dir = Path(model_dir)
        self.lang = lang
        self.steps = steps
        self.speed = speed
        # Индивидуальные скорости голосов: {"F1": 0.85, ...}; иначе используется self.speed.
        self.voice_speeds: dict[str, float] = {}
        self._onnx_dir = self.model_dir / "onnx" if (self.model_dir / "onnx").is_dir() else self.model_dir
        self._styles_dir = self.model_dir / "voice_styles"
        self._model = None
        self._sample_rate = OUTPUT_RATE
        self._styles: OrderedDict[str, object] = OrderedDict()
        self._max_style_cache = 2
        self._lock = threading.RLock()
        self._warmed = False
        self._load_failed: str | None = None

    def available_voices(self) -> list[str]:
        voices = []
        for voice in SUPERTONIC_VOICES:
            if (self._styles_dir / f"{voice}.json").is_file() and (self._onnx_dir / "tts.json").is_file():
                voices.append(voice)
        return voices

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        with self._lock:
            if self._model is not None:
                return
            if self._load_failed:
                raise RuntimeError(self._load_failed)
            if not self.available_voices():
                raise RuntimeError(f"модель Supertonic 3 не найдена: {self.model_dir}")
            try:
                from .supertonic_helper import load_text_to_speech

                self._model = load_text_to_speech(str(self._onnx_dir), use_gpu=False)
                self._sample_rate = int(self._model.sample_rate)
            except Exception as exc:  # noqa: BLE001
                self._load_failed = f"не удалось загрузить Supertonic 3: {exc}"
                raise RuntimeError(self._load_failed) from exc

    def _get_style(self, voice_id: str):
        key = voice_id.upper()
        with self._lock:
            cached = self._styles.get(key)
            if cached is not None:
                self._styles.move_to_end(key)
                return cached
            from .supertonic_helper import load_voice_style

            path = self._styles_dir / f"{key}.json"
            if key not in self.available_voices() or not path.is_file():
                raise ValueError(f"нет такого голоса Supertonic: {voice_id}. Есть: {', '.join(self.available_voices())}")
            style = load_voice_style([str(path)])
            self._styles[key] = style
            while len(self._styles) > self._max_style_cache:
                self._styles.popitem(last=False)
            return style

    def _synthesize_impl(self, text: str, voice_id: str, stop_event: threading.Event) -> Iterator[bytes]:
        from .supertonic_helper import chunk_text

        style = self._get_style(voice_id)
        parts = chunk_text(text, max_len=300)
        rate = self._sample_rate
        for index, part in enumerate(parts):
            if stop_event.is_set():
                return
            if index > 0:
                yield silence_pcm(0.18, OUTPUT_RATE)
            speed = float(self.voice_speeds.get(str(voice_id).upper(), self.speed))
            wav, duration = self._model._infer([part], [self.lang], style, self.steps, speed)
            audio = np.asarray(wav).squeeze().astype(np.float32)
            dur_value = float(duration[0]) if hasattr(duration, "__len__") else float(duration)
            end = min(len(audio), max(0, int(dur_value * rate)))
            audio = audio[:end]
            peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
            if peak > 1e-6:
                audio = (audio / peak) * 0.9
            pcm = float_to_pcm16_mono(audio, rate, OUTPUT_RATE)
            if pcm:
                yield pcm

    def warmup(self) -> None:
        """Заранее загрузить модель и прогреть первый синтез (в фоне при старте бота)."""
        with self._lock:
            self._ensure_loaded()
            if self._warmed:
                return
            voices = self.available_voices()
            if not voices:
                return
            try:
                for _ in self._synthesize_impl("Привет", voices[0], threading.Event()):
                    pass
            except Exception:  # noqa: BLE001
                return
            self._warmed = True

    def unload(self) -> bool:
        """Освободить ONNX-модель и кэш стилей; при следующем синтезе загрузятся заново."""
        with self._lock:
            had_model = self._model is not None
            had_resources = bool(self._styles) or self._warmed
            self._model = None
            self._styles.clear()
            self._warmed = False
            self._load_failed = None
            return had_model or had_resources

    def synthesize(self, text: str, voice_id: str, stop_event: threading.Event) -> Iterator[bytes]:
        chunks: list[bytes] = []
        with self._lock:
            self.warmup()
            for chunk in self._synthesize_impl(text, voice_id, stop_event):
                chunks.append(chunk)
        for chunk in chunks:
            if stop_event.is_set():
                return
            yield chunk
