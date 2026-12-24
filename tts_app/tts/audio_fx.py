"""Обработка синтезированной речи (выравнивание громкости, чистка тембра).

Работает офлайн над готовым PCM 16 бит моно 24 кГц: в приложении фраза
всегда синтезируется целиком до воспроизведения, поэтому обработка не
добавляет потоковой задержки — только единицы миллисекунд на фразу.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np

from .audio_utils import OUTPUT_RATE

SAMPLE_WIDTH = 2
DEFAULT_CEILING_DB = -1.0


@dataclass(frozen=True)
class AudioFxPreset:
    key: str
    title: str
    description: str
    target_rms_db: float
    ceiling_db: float = DEFAULT_CEILING_DB
    trim_silence: bool = True
    fade_ms: float = 8.0
    highpass_hz: float = 0.0
    # (частота Гц, добротность Q, усиление дБ) — параметрические пики RBJ.
    eq: tuple[tuple[float, float, float], ...] = ()
    compressor: bool = False
    comp_threshold_db: float = -18.0
    comp_ratio: float = 2.0
    comp_attack_ms: float = 10.0
    comp_release_ms: float = 120.0


PRESETS: dict[str, AudioFxPreset] = {
    "level": AudioFxPreset(
        key="level",
        title="Ровная громкость",
        description=(
            "Обрезка тишины по краям, плавные края, выравнивание громкости "
            "и ограничитель пиков. Ничего не меняет в тембре."
        ),
        target_rms_db=-18.0,
    ),
    "clean": AudioFxPreset(
        key="clean",
        title="Чистый голос",
        description=(
            "Ровная громкость + срез гула ниже 90 Гц, лёгкое уменьшение бубнения, "
            "чуть больше присутствия и мягкий компрессор 2:1."
        ),
        target_rms_db=-18.0,
        highpass_hz=90.0,
        eq=((300.0, 1.0, -2.0), (3000.0, 0.9, 1.5)),
        compressor=True,
        comp_threshold_db=-20.0,
        comp_ratio=2.0,
        comp_attack_ms=10.0,
        comp_release_ms=120.0,
    ),
    "broadcast": AudioFxPreset(
        key="broadcast",
        title="Эфирный",
        description=(
            "Плотнее и громче: срез гула, подъём присутствия, компрессор 3:1 "
            "и более высокая целевая громкость. Заметнее меняет исходный тембр."
        ),
        target_rms_db=-16.0,
        highpass_hz=90.0,
        eq=((300.0, 1.0, -2.5), (3200.0, 0.9, 2.5)),
        compressor=True,
        comp_threshold_db=-22.0,
        comp_ratio=3.0,
        comp_attack_ms=8.0,
        comp_release_ms=100.0,
    ),
}

PRESET_KEYS = tuple(PRESETS.keys())


def _db_to_linear(db: float) -> float:
    return float(10.0 ** (db / 20.0))


def _linear_to_db(value: float) -> float:
    return float(20.0 * np.log10(max(float(value), 1e-12)))


def _peaking_sos(sample_rate: int, freq: float, q: float, gain_db: float) -> np.ndarray:
    """Одна секция RBJ peaking EQ."""
    a = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * np.pi * freq / float(sample_rate)
    cos_w0 = float(np.cos(w0))
    alpha = float(np.sin(w0)) / (2.0 * max(q, 1e-3))
    b0 = 1.0 + alpha * a
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a
    a0 = 1.0 + alpha / a
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a
    return np.array([b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0], dtype=np.float64)


def _apply_eq(samples: np.ndarray, sample_rate: int, eq: Iterable[tuple[float, float, float]]) -> np.ndarray:
    from scipy.signal import sosfilt

    result = samples
    nyquist = sample_rate / 2.0
    for freq, q, gain_db in eq:
        if abs(gain_db) < 1e-6 or not (0.0 < freq < nyquist) or q <= 0:
            continue
        result = sosfilt(_peaking_sos(sample_rate, freq, q, gain_db), result)
    return result


def _trim_silence(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    """Срезать тишину по краям, оставив небольшие предыхание и хвост."""
    if len(samples) < sample_rate // 10:
        return samples
    frame = max(1, int(sample_rate * 0.010))  # 10 мс
    count = len(samples) // frame
    if count < 2:
        return samples
    frames = samples[: count * frame].reshape(count, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    peak_rms = float(np.max(rms))
    if peak_rms <= 1e-7:
        return samples
    # Порог должен ловить тихие окончания слов: 2% от пика (~-34 дБ)
    # обрезали тихие хвосты фраз. Берём ~-50 дБ от пика и пол -70 dBFS,
    # а после последнего активного кадра оставляем 150 мс естественного хвоста.
    threshold = max(peak_rms * 0.003, _db_to_linear(-70.0))
    active = np.flatnonzero(rms >= threshold)
    if len(active) == 0:
        return samples
    lead = int(sample_rate * 0.040)
    tail = int(sample_rate * 0.150)
    start = max(0, int(active[0]) * frame - lead)
    end = min(len(samples), (int(active[-1]) + 1) * frame + tail)
    if end - start < frame:
        return samples
    return samples[start:end]


def _apply_fades(samples: np.ndarray, sample_rate: int, fade_ms: float) -> np.ndarray:
    if fade_ms <= 0 or len(samples) < 4:
        return samples
    length = min(int(sample_rate * fade_ms / 1000.0), len(samples) // 2)
    if length <= 1:
        return samples
    ramp = np.linspace(0.0, 1.0, length, endpoint=False, dtype=np.float64)
    result = samples.copy()
    result[:length] *= ramp
    result[-length:] *= ramp[::-1]
    return result


def _compress(samples: np.ndarray, sample_rate: int, preset: AudioFxPreset) -> np.ndarray:
    """Компрессор по фреймам 5 мс: быстрая атака, плавное восстановление."""
    frame = max(1, int(sample_rate * 0.005))
    if len(samples) < frame * 2:
        return samples
    count = int(np.ceil(len(samples) / frame))
    padded = np.zeros(count * frame, dtype=np.float64)
    padded[: len(samples)] = samples
    frames = padded.reshape(count, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    level_db = 20.0 * np.log10(np.maximum(rms, 1e-12))
    threshold = preset.comp_threshold_db
    ratio = max(preset.comp_ratio, 1.0)
    over = np.maximum(level_db - threshold, 0.0)
    target_gain_db = -over * (1.0 - 1.0 / ratio)
    frame_seconds = frame / float(sample_rate)
    attack = float(np.exp(-frame_seconds / max(preset.comp_attack_ms / 1000.0, 1e-4)))
    release = float(np.exp(-frame_seconds / max(preset.comp_release_ms / 1000.0, 1e-4)))
    gain_db = np.empty(count, dtype=np.float64)
    current = 0.0
    for index in range(count):
        target = float(target_gain_db[index])
        if target < current:
            current = attack * current + (1.0 - attack) * target
        else:
            current = release * current + (1.0 - release) * target
        gain_db[index] = current
    centers = (np.arange(count, dtype=np.float64) + 0.5) * frame
    per_sample = np.interp(np.arange(len(samples), dtype=np.float64), centers, gain_db)
    gain = 10.0 ** (per_sample / 20.0)
    return samples * gain


def _active_rms_db(samples: np.ndarray, sample_rate: int) -> float:
    """RMS активной речи (без длинных пауз), дБFS."""
    frame = max(1, int(sample_rate * 0.020))
    if len(samples) < frame:
        rms = float(np.sqrt(np.mean(samples * samples) + 1e-12))
        return _linear_to_db(rms)
    count = len(samples) // frame
    frames = samples[: count * frame].reshape(count, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    peak_rms = float(np.max(rms))
    if peak_rms <= 1e-7:
        return -120.0
    gate = max(peak_rms * 0.08, _db_to_linear(-45.0))
    active = rms[rms >= gate]
    if len(active) == 0:
        active = rms
    return _linear_to_db(float(np.sqrt(np.mean(active * active))))


def _limit_peak(samples: np.ndarray, ceiling_db: float) -> np.ndarray:
    ceiling = _db_to_linear(ceiling_db)
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    if peak > ceiling and peak > 0:
        samples = samples * (ceiling / peak)
    return samples


def apply_preset(samples: np.ndarray, sample_rate: int, preset: AudioFxPreset) -> np.ndarray:
    """Применить пресет к float-массиву [-1..1]; возвращает float-массив."""
    rate = int(sample_rate)
    if rate <= 0:
        raise ValueError("sample_rate должен быть положительным")
    x = np.asarray(samples, dtype=np.float64).reshape(-1)
    if len(x) == 0:
        return x
    if preset.trim_silence:
        x = _trim_silence(x, rate)
    if preset.highpass_hz > 0 and rate > preset.highpass_hz * 4:
        from scipy.signal import butter, sosfilt

        sos = butter(2, preset.highpass_hz, btype="highpass", fs=rate, output="sos")
        x = sosfilt(sos, x)
    if preset.eq:
        x = _apply_eq(x, rate, preset.eq)
    if preset.compressor:
        x = _compress(x, rate, preset)
    # Выравнивание громкости по активной речи.
    current_db = _active_rms_db(x, rate)
    if current_db > -100.0:
        gain_db = float(np.clip(preset.target_rms_db - current_db, -24.0, 24.0))
        x = x * _db_to_linear(gain_db)
    x = _limit_peak(x, preset.ceiling_db)
    x = _apply_fades(x, rate, preset.fade_ms)
    return np.clip(x, -1.0, 1.0)


def process_pcm(
    pcm: bytes,
    *,
    enabled: bool = False,
    preset: str = "level",
    sample_rate: int = OUTPUT_RATE,
) -> bytes:
    """PCM 16 бит моно → PCM 16 бит моно после обработки. Выключено = байт-в-байт."""
    rate = int(sample_rate)
    if rate <= 0:
        raise ValueError("sample_rate должен быть положительным")
    if not enabled or not pcm:
        return pcm
    config = PRESETS.get(str(preset or "").strip().lower())
    if config is None:
        return pcm
    usable = len(pcm) - (len(pcm) % SAMPLE_WIDTH)
    if usable <= 0:
        return pcm
    source = np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float64) / 32768.0
    processed = apply_preset(source, rate, config)
    result = np.clip(processed, -1.0, 1.0)
    output = np.rint(result * 32767.0).astype("<i2").tobytes()
    if len(pcm) % SAMPLE_WIDTH:
        output += pcm[usable:]
    return output
