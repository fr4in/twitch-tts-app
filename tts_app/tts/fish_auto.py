"""Автоматический анализ, чистка и калибровка голосов Fish Audio.

Работает над готовым PCM 16 бит моно 24 кГц. Модуль не знает про HTTP/API:
провайдер передаёт сырой ответ Fish, получает очищенный PCM и профиль
автонастройки (скорость/громкость/параметры чистки).
"""

from __future__ import annotations

import re
import time
from typing import Any

import numpy as np

from .audio_utils import OUTPUT_RATE

DEFAULT_TARGET_RMS_DB = -18.0
DEFAULT_CEILING_DB = -1.0
DEFAULT_HIGHPASS_HZ = 55.0
DEFAULT_FADE_MS = 8.0
DEFAULT_DEESS = "mild"

# Ориентиры темпа для русского TTS (буквы в секунду активной речи).
# Реальные голоса Fish на диагностической фразе дают ~9.3–15.3 букв/с,
# поэтому диапазон широкий: трогаем скорость только у явных выбросов.
RATE_SLOW = 8.5
RATE_FAST = 17.0
RATE_TARGET = 13.0
RATE_FACTOR_MIN = 0.90
RATE_FACTOR_MAX = 1.10
# Короткие реплики («Привет, чат») не годятся для оценки темпа: слишком мало данных.
MIN_RATE_SAMPLE_LETTERS = 40
MIN_CALIBRATION_LETTERS = 40

DEFAULT_CLEANUP: dict[str, Any] = {
    "highpass_hz": DEFAULT_HIGHPASS_HZ,
    "trim": True,
    "declick": True,
    "deess": DEFAULT_DEESS,
    "normalize": True,
    "target_rms_db": DEFAULT_TARGET_RMS_DB,
    "ceiling_db": DEFAULT_CEILING_DB,
    "fade_ms": DEFAULT_FADE_MS,
}

DEFAULT_AUTO_PROFILE: dict[str, Any] = {
    "version": 1,
    "cleanup": dict(DEFAULT_CLEANUP),
    "recommended": {},
    "metrics": {},
}

_LETTERS_RE = re.compile(r"[A-Za-zА-Яа-яЁё]")


def count_letters(text: str) -> int:
    return len(_LETTERS_RE.findall(text or ""))


def _db_to_linear(db: float) -> float:
    return float(10.0 ** (float(db) / 20.0))


def _linear_to_db(value: float) -> float:
    return float(20.0 * np.log10(max(float(value), 1e-12)))


def _decode_pcm(pcm: bytes) -> np.ndarray:
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return np.zeros(0, dtype=np.float64)
    return np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float64) / 32768.0


def _encode_pcm(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return np.rint(clipped * 32767.0).astype("<i2").tobytes()


def _frame_rms(samples: np.ndarray, rate: int, frame_ms: float = 10.0) -> tuple[np.ndarray, int]:
    frame = max(1, int(rate * float(frame_ms) / 1000.0))
    count = len(samples) // frame
    if count < 1:
        return np.zeros(0, dtype=np.float64), frame
    frames = samples[: count * frame].reshape(count, frame)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    return rms, frame


def _trim_bounds(samples: np.ndarray, rate: int) -> tuple[int, int]:
    """Границы активной речи с запасом на предыхание и естественный хвост."""
    if len(samples) < rate // 10:
        return 0, len(samples)
    rms, frame = _frame_rms(samples, rate, 10.0)
    if len(rms) < 2:
        return 0, len(samples)
    peak_rms = float(np.max(rms))
    if peak_rms <= 1e-7:
        return 0, len(samples)
    threshold = max(peak_rms * 0.003, _db_to_linear(-70.0))
    active = np.flatnonzero(rms >= threshold)
    if len(active) == 0:
        return 0, len(samples)
    lead = int(rate * 0.040)
    tail = int(rate * 0.150)
    start = max(0, int(active[0]) * frame - lead)
    end = min(len(samples), (int(active[-1]) + 1) * frame + tail)
    if end - start < frame:
        return 0, len(samples)
    return start, end


def _active_rms_db(samples: np.ndarray, rate: int) -> float:
    rms, _ = _frame_rms(samples, rate, 20.0)
    if len(rms) == 0:
        return _linear_to_db(float(np.sqrt(np.mean(samples * samples) + 1e-12)))
    peak = float(np.max(rms))
    if peak <= 1e-7:
        return -120.0
    gate = max(peak * 0.08, _db_to_linear(-45.0))
    active = rms[rms >= gate]
    if len(active) == 0:
        active = rms
    return _linear_to_db(float(np.sqrt(np.mean(active * active))))


def _highpass(samples: np.ndarray, rate: int, cutoff_hz: float) -> np.ndarray:
    cutoff = float(cutoff_hz or 0.0)
    if cutoff <= 0 or rate <= cutoff * 4 or len(samples) < 8:
        return samples
    from scipy.signal import butter, sosfilt

    sos = butter(2, cutoff, btype="highpass", fs=rate, output="sos")
    return sosfilt(sos, samples)


def _apply_fades(samples: np.ndarray, rate: int, fade_ms: float) -> np.ndarray:
    length = int(rate * max(0.0, float(fade_ms)) / 1000.0)
    if length <= 1 or len(samples) < 4:
        return samples
    length = min(length, len(samples) // 2)
    if length <= 1:
        return samples
    ramp = np.linspace(0.0, 1.0, length, endpoint=False, dtype=np.float64)
    result = samples.copy()
    result[:length] *= ramp
    result[-length:] *= ramp[::-1]
    return result


def _repair_clicks(samples: np.ndarray, rate: int) -> np.ndarray:
    """Осторожно убрать одиночные импульсные щелчки, не трогая речь."""
    if len(samples) < 8:
        return samples
    from scipy.ndimage import uniform_filter1d

    window = max(3, int(rate * 0.005))
    local_rms = np.sqrt(uniform_filter1d(samples * samples, size=window, mode="nearest") + 1e-12)
    average = 0.5 * (samples[:-2] + samples[2:])
    deviation = np.abs(samples[1:-1] - average)
    threshold = np.maximum(0.12, local_rms[1:-1] * 4.0)
    hits = np.flatnonzero(deviation > threshold)
    if len(hits) == 0:
        return samples
    result = samples.copy()
    for offset in hits:
        index = int(offset) + 1
        result[index] = 0.5 * (result[index - 1] + result[index + 1])
    return result


def _deess(samples: np.ndarray, rate: int, strength: str) -> np.ndarray:
    mode = str(strength or "off").lower()
    if mode not in ("mild", "strong") or len(samples) < 32 or rate < 12000:
        return samples
    if mode == "strong":
        ratio_threshold = 0.10
        max_reduction_db = 5.0
    else:
        ratio_threshold = 0.16
        max_reduction_db = 3.0
    if rate <= 10000:
        return samples
    from scipy.ndimage import uniform_filter1d
    from scipy.signal import butter, sosfilt

    sos = butter(2, 5000.0, btype="lowpass", fs=rate, output="sos")
    low = sosfilt(sos, samples)
    high = samples - low
    frame = max(1, int(rate * 0.005))
    count = len(samples) // frame
    if count < 2:
        return samples
    total_frames = samples[: count * frame].reshape(count, frame)
    high_frames = high[: count * frame].reshape(count, frame)
    total_rms = np.sqrt(np.mean(total_frames * total_frames, axis=1) + 1e-12)
    high_rms = np.sqrt(np.mean(high_frames * high_frames, axis=1) + 1e-12)
    ratio = high_rms / (total_rms + 1e-9)
    high_db = 20.0 * np.log10(np.maximum(high_rms, 1e-12))
    excess = np.clip((ratio - ratio_threshold) / max(ratio_threshold, 1e-6), 0.0, 1.0)
    reduction = np.where((high_db > -42.0) & (ratio > ratio_threshold), excess * max_reduction_db, 0.0)
    if not np.any(reduction > 0.05):
        return samples
    # Плавные огибающие, чтобы не создавать новых щелчков.
    smoothed = uniform_filter1d(reduction, size=3, mode="nearest")
    centers = (np.arange(count, dtype=np.float64) + 0.5) * frame
    per_sample = np.interp(np.arange(len(samples), dtype=np.float64), centers, smoothed)
    gain = 10.0 ** (-per_sample / 20.0)
    return low + high * gain


def _normalize_and_limit(
    samples: np.ndarray,
    rate: int,
    *,
    enabled: bool,
    target_rms_db: float,
    ceiling_db: float,
) -> np.ndarray:
    result = samples
    if enabled:
        current = _active_rms_db(result, rate)
        if current > -100.0:
            gain_db = float(np.clip(target_rms_db - current, -12.0, 12.0))
            result = result * _db_to_linear(gain_db)
    ceiling = _db_to_linear(ceiling_db)
    peak = float(np.max(np.abs(result))) if len(result) else 0.0
    if peak > ceiling and peak > 0:
        result = result * (ceiling / peak)
    return np.clip(result, -1.0, 1.0)


def _cleanup_settings(profile: dict[str, Any] | None) -> dict[str, Any]:
    result = dict(DEFAULT_CLEANUP)
    raw = profile.get("cleanup") if isinstance(profile, dict) else None
    if isinstance(raw, dict):
        if raw.get("highpass_hz") is not None:
            result["highpass_hz"] = float(raw["highpass_hz"])
        if raw.get("trim") is not None:
            result["trim"] = bool(raw["trim"])
        if raw.get("declick") is not None:
            result["declick"] = bool(raw["declick"])
        deess = str(raw.get("deess") or result["deess"]).lower()
        result["deess"] = deess if deess in ("off", "mild", "strong") else "mild"
        if raw.get("normalize") is not None:
            result["normalize"] = bool(raw["normalize"])
        if raw.get("target_rms_db") is not None:
            result["target_rms_db"] = float(raw["target_rms_db"])
        if raw.get("ceiling_db") is not None:
            result["ceiling_db"] = float(raw["ceiling_db"])
        if raw.get("fade_ms") is not None:
            result["fade_ms"] = float(raw["fade_ms"])
    return result


def process_pcm(
    pcm: bytes,
    profile: dict[str, Any] | None = None,
    *,
    sample_rate: int = OUTPUT_RATE,
) -> bytes:
    """Автоматическая чистка сырого PCM Fish Audio по профилю голоса."""
    if not pcm:
        return pcm
    cfg = _cleanup_settings(profile)
    samples = _decode_pcm(pcm)
    if len(samples) == 0:
        return b""
    samples = samples - float(np.mean(samples))
    samples = _highpass(samples, sample_rate, float(cfg["highpass_hz"]))
    if cfg["trim"]:
        start, end = _trim_bounds(samples, sample_rate)
        samples = samples[start:end]
    if cfg["declick"]:
        samples = _repair_clicks(samples, sample_rate)
    if cfg["deess"] != "off":
        samples = _deess(samples, sample_rate, str(cfg["deess"]))
    samples = _normalize_and_limit(
        samples,
        sample_rate,
        enabled=bool(cfg["normalize"]),
        target_rms_db=float(cfg["target_rms_db"]),
        ceiling_db=float(cfg["ceiling_db"]),
    )
    samples = _apply_fades(samples, sample_rate, float(cfg["fade_ms"]))
    return _encode_pcm(samples)


def _sibilance_db(samples: np.ndarray, rate: int) -> float:
    if len(samples) < 64 or rate < 12000:
        return -120.0
    from scipy.signal import butter, sosfilt

    sos = butter(2, 5000.0, btype="highpass", fs=rate, output="sos")
    high = sosfilt(sos, samples)
    rms, _ = _frame_rms(samples, rate, 10.0)
    high_rms, _ = _frame_rms(high, rate, 10.0)
    count = min(len(rms), len(high_rms))
    if count == 0:
        return -120.0
    rms = rms[:count]
    high_rms = high_rms[:count]
    peak = float(np.max(rms))
    if peak <= 1e-7:
        return -120.0
    gate = max(peak * 0.08, _db_to_linear(-45.0))
    mask = rms >= gate
    if not np.any(mask):
        return -120.0
    total = float(np.sqrt(np.mean(rms[mask] ** 2)))
    high_level = float(np.sqrt(np.mean(high_rms[mask] ** 2)))
    return _linear_to_db(high_level / (total + 1e-9))


def analyze_pcm(
    pcm: bytes,
    text: str = "",
    *,
    sample_rate: int = OUTPUT_RATE,
) -> dict[str, Any]:
    samples = _decode_pcm(pcm)
    if len(samples) == 0:
        return {
            "duration_s": 0.0,
            "speech_s": 0.0,
            "letters": 0,
            "letters_per_s": 0.0,
            "peak_dbfs": -120.0,
            "rms_dbfs": -120.0,
            "active_rms_dbfs": -120.0,
            "clip_ratio": 0.0,
            "dc_offset": 0.0,
            "sibilance_db": -120.0,
        }
    peak = float(np.max(np.abs(samples)))
    rms = float(np.sqrt(np.mean(samples * samples) + 1e-12))
    centered = samples - float(np.mean(samples))
    rms_frames, frame = _frame_rms(centered, sample_rate, 10.0)
    speech_s = 0.0
    if len(rms_frames):
        peak_frame = float(np.max(rms_frames))
        if peak_frame > 1e-7:
            threshold = max(peak_frame * 0.003, _db_to_linear(-70.0))
            active = np.flatnonzero(rms_frames >= threshold)
            if len(active):
                # Суммируем только активные кадры речи, чтобы паузы между словами
                # не занижали измеренный темп.
                speech_s = len(active) * frame / float(sample_rate)
    letters = count_letters(text)
    letters_per_s = letters / speech_s if speech_s > 0 else 0.0
    return {
        "duration_s": round(len(samples) / float(sample_rate), 3),
        "speech_s": round(speech_s, 3),
        "letters": letters,
        "letters_per_s": round(letters_per_s, 2),
        "peak_dbfs": round(_linear_to_db(peak), 2),
        "rms_dbfs": round(_linear_to_db(rms), 2),
        "active_rms_dbfs": round(_active_rms_db(samples, sample_rate), 2),
        "clip_ratio": round(float(np.mean(np.abs(samples) >= 0.999)), 6),
        "dc_offset": round(float(np.mean(samples)), 6),
        "sibilance_db": round(_sibilance_db(centered, sample_rate), 2),
    }


def _combine_metrics(items: list[dict[str, Any]], texts: list[str]) -> dict[str, Any]:
    if not items:
        return analyze_pcm(b"", "", sample_rate=OUTPUT_RATE)
    if len(items) == 1:
        return dict(items[0])
    total_duration = sum(float(m.get("duration_s") or 0.0) for m in items)
    total_speech = sum(float(m.get("speech_s") or 0.0) for m in items)
    total_letters = sum(count_letters(t) for t in texts)
    weights = [max(float(m.get("speech_s") or 0.0), 1e-6) for m in items]

    def weighted(key: str, default: float) -> float:
        total_w = sum(weights)
        return sum(float(m.get(key, default)) * w for m, w in zip(items, weights)) / total_w

    return {
        "duration_s": round(total_duration, 3),
        "speech_s": round(total_speech, 3),
        "letters": total_letters,
        "letters_per_s": round(total_letters / total_speech, 2) if total_speech > 0 else 0.0,
        "peak_dbfs": round(max(float(m.get("peak_dbfs", -120.0)) for m in items), 2),
        "rms_dbfs": round(weighted("rms_dbfs", -120.0), 2),
        "active_rms_dbfs": round(weighted("active_rms_dbfs", -120.0), 2),
        "clip_ratio": round(max(float(m.get("clip_ratio", 0.0)) for m in items), 6),
        "dc_offset": round(weighted("dc_offset", 0.0), 6),
        "sibilance_db": round(weighted("sibilance_db", -120.0), 2),
    }


def _deess_from_sibilance(sibilance_db: float) -> str:
    if sibilance_db <= -24.0:
        return "off"
    if sibilance_db >= -14.0:
        return "strong"
    return "mild"


def build_profile(
    metrics: dict[str, Any],
    current_settings: dict[str, Any],
    *,
    manual_settings: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """По метрикам сырого голоса вернуть (auto_profile, рекомендованные настройки)."""
    cleanup = dict(DEFAULT_CLEANUP)
    cleanup["deess"] = _deess_from_sibilance(float(metrics.get("sibilance_db", -120.0)))
    speed = float(current_settings.get("speed", 1.0) or 1.0)
    volume = float(current_settings.get("volume", 0.0) or 0.0)
    recommended = {"speed": round(speed, 2), "volume": round(volume, 2)}
    if not manual_settings:
        rate = float(metrics.get("letters_per_s") or 0.0)
        letters = int(metrics.get("letters") or 0)
        if letters >= MIN_RATE_SAMPLE_LETTERS and rate > 0 and (rate > RATE_FAST or rate < RATE_SLOW):
            factor = float(np.clip(RATE_TARGET / rate, RATE_FACTOR_MIN, RATE_FACTOR_MAX))
            speed = float(np.clip(speed * factor, 0.5, 2.0))
            recommended["speed"] = round(speed, 2)
        if float(metrics.get("clip_ratio") or 0.0) > 0.0002 or float(metrics.get("peak_dbfs") or -120.0) > -0.2:
            volume = float(max(-12.0, volume - 3.0))
            recommended["volume"] = round(volume, 2)
    profile = {
        "version": 1,
        "cleanup": cleanup,
        "recommended": dict(recommended),
        "metrics": dict(metrics),
        "calibrated_at": time.time(),
    }
    return profile, recommended


def calibrate_from_pcm(
    pcm_items: list[bytes],
    texts: list[str],
    current_settings: dict[str, Any],
    *,
    manual_settings: bool = False,
    sample_rate: int = OUTPUT_RATE,
) -> tuple[dict[str, Any], dict[str, Any]]:
    analyzed = [analyze_pcm(pcm, text, sample_rate=sample_rate) for pcm, text in zip(pcm_items, texts)]
    metrics = _combine_metrics(analyzed, texts)
    return build_profile(metrics, current_settings, manual_settings=manual_settings)
