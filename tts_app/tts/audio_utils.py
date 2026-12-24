"""Общие функции аудио: ресемплинг, PCM ↔ WAV."""

from __future__ import annotations

import io
import wave
from math import gcd

import numpy as np

OUTPUT_RATE = 24000


def float_to_pcm16_mono(samples: np.ndarray, sample_rate: int, target_rate: int = OUTPUT_RATE) -> bytes:
    """Float-массив [-1..1] любой частоты → PCM 16 бит моно target_rate."""
    rate = int(sample_rate)
    target = int(target_rate)
    if rate <= 0 or target <= 0:
        raise ValueError("sample_rate и target_rate должны быть положительными")
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if len(audio):
        audio = np.nan_to_num(audio, nan=0.0, posinf=1.0, neginf=-1.0)
    if rate != target and len(audio):
        from scipy.signal import resample_poly

        divisor = gcd(rate, target)
        audio = resample_poly(audio, target // divisor, rate // divisor).astype(np.float32)
        audio = np.nan_to_num(audio, nan=0.0, posinf=1.0, neginf=-1.0)
    audio = np.clip(audio, -1.0, 1.0)
    return (audio * 32767.0).astype("<i2").tobytes()


def silence_pcm(seconds: float, rate: int = OUTPUT_RATE) -> bytes:
    return b"\x00\x00" * max(0, int(seconds * rate))


def pcm16_to_wav(pcm: bytes, rate: int = OUTPUT_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(int(rate))
        wav.writeframes(pcm)
    return buffer.getvalue()


def pcm16_duration(pcm: bytes, rate: int = OUTPUT_RATE) -> float:
    return len(pcm) / 2.0 / float(rate)


def pcm16_resample(pcm: bytes, sample_rate: int, target_rate: int = OUTPUT_RATE) -> bytes:
    """PCM 16 бит моно любой частоты → PCM 16 бит моно target_rate."""
    if int(sample_rate) == int(target_rate):
        return bytes(pcm)
    if len(pcm) < 2:
        return b""
    usable = len(pcm) - (len(pcm) % 2)
    samples = np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float32) / 32768.0
    return float_to_pcm16_mono(samples, int(sample_rate), int(target_rate))


def wav_to_pcm16(data: bytes, target_rate: int = OUTPUT_RATE) -> bytes:
    """WAV (RIFF, 16 бит PCM) → PCM 16 бит моно target_rate."""
    if not data:
        return b""
    with wave.open(io.BytesIO(data), "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        frames = wav.readframes(wav.getnframes())
    if width != 2:
        raise ValueError(f"неподдерживаемая разрядность WAV: {width * 8} бит")
    if channels <= 0:
        raise ValueError("некорректное число каналов WAV")
    if rate <= 0:
        raise ValueError("некорректная частота дискретизации WAV")
    if channels == 1:
        mono = frames
    else:
        usable = len(frames) - (len(frames) % (2 * channels))
        samples = np.frombuffer(frames[:usable], dtype="<i2").reshape(-1, channels)
        mono = samples.astype(np.float32).mean(axis=1).astype("<i2").tobytes()
    return pcm16_resample(mono, rate, target_rate)
