from __future__ import annotations

import threading
import time

import numpy as np
import pytest
from helpers import requires_models

from tts_app.tts.audio_utils import (
    OUTPUT_RATE,
    float_to_pcm16_mono,
    pcm16_duration,
    pcm16_to_wav,
    wav_to_pcm16,
)
from tts_app.tts.registry import VoiceRegistry


def test_resample_and_wav_header() -> None:
    samples = np.sin(np.linspace(0, 2 * np.pi * 440, 44100, endpoint=False)).astype(np.float32) * 0.5
    pcm = float_to_pcm16_mono(samples, 44100, OUTPUT_RATE)
    duration = pcm16_duration(pcm, OUTPUT_RATE)
    assert abs(duration - 1.0) < 0.01
    wav = pcm16_to_wav(pcm, OUTPUT_RATE)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert len(wav) == len(pcm) + 44


def test_float_to_pcm16_sanitizes_nan_and_inf() -> None:
    samples = np.array([np.nan, np.inf, -np.inf, 0.5, -0.5], dtype=np.float32)
    pcm = float_to_pcm16_mono(samples, OUTPUT_RATE)
    values = np.frombuffer(pcm, dtype="<i2")
    assert values.tolist()[:3] == [0, 32767, -32767]


@pytest.mark.parametrize(
    ("rate", "target"),
    [(0, OUTPUT_RATE), (OUTPUT_RATE, 0), (-1, OUTPUT_RATE)],
)
def test_float_to_pcm16_rejects_nonpositive_rates(rate: int, target: int) -> None:
    with pytest.raises(ValueError):
        float_to_pcm16_mono(np.zeros(4, dtype=np.float32), rate, target)


@pytest.mark.parametrize(
    ("channels", "rate", "message"),
    [(0, OUTPUT_RATE, "каналов"), (1, 0, "частот")],
)
def test_wav_to_pcm16_rejects_invalid_header(
    monkeypatch, channels: int, rate: int, message: str
) -> None:
    import tts_app.tts.audio_utils as audio_utils

    class FakeWave:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def getnchannels(self):
            return channels

        def getsampwidth(self):
            return 2

        def getframerate(self):
            return rate

        def getnframes(self):
            return 0

        def readframes(self, count):
            return b""

    monkeypatch.setattr(audio_utils.wave, "open", lambda *args, **kwargs: FakeWave())
    with pytest.raises(ValueError, match=message):
        wav_to_pcm16(b"RIFF", OUTPUT_RATE)


@requires_models
def test_registry_catalog_lists_voices() -> None:
    registry = VoiceRegistry()
    aliases = set(registry.available_aliases())
    assert {"f1", "m5", "irina", "natasha", "denis"}.issubset(aliases)
    info = registry.resolve("piper_irina")
    assert info is not None and info.alias == "irina" and info.engine == "piper"
    info2 = registry.resolve("supertonic_f1")
    assert info2 is not None and info2.alias == "f1" and info2.engine == "supertonic"
    assert registry.resolve("robot") is None


@requires_models
def test_supertonic_synthesizes_pcm() -> None:
    registry = VoiceRegistry()
    t0 = time.time()
    pcm = registry.synthesize_pcm("f1", "Привет, это проверка.")
    elapsed = time.time() - t0
    assert len(pcm) > OUTPUT_RATE  # больше секунды звука
    assert len(pcm) % 2 == 0
    print(f"supertonic f1: {pcm16_duration(pcm):.2f}s audio за {elapsed:.2f}s")


@requires_models
def test_piper_synthesizes_pcm_and_respects_stop() -> None:
    registry = VoiceRegistry()
    t0 = time.time()
    pcm = registry.synthesize_pcm("natasha", "Привет, это проверка.")
    elapsed = time.time() - t0
    assert len(pcm) > OUTPUT_RATE // 2
    print(f"piper natasha: {pcm16_duration(pcm):.2f}s audio за {elapsed:.2f}s")

    stop = threading.Event()
    stop.set()
    stopped_pcm = registry.synthesize_pcm("natasha", "Привет, это проверка.", stop)
    assert stopped_pcm == b""


def test_synthesize_unknown_voice_raises() -> None:
    registry = VoiceRegistry()
    with pytest.raises(ValueError):
        registry.synthesize_pcm("no_such_voice", "привет")


def test_play_pcm_closes_stream_when_start_fails(monkeypatch) -> None:
    from tts_app.tts import audio

    closed: list[bool] = []

    class FakeStream:
        def start(self) -> None:
            raise RuntimeError("start failed")

        def stop(self) -> None:
            pass

        def abort(self) -> None:
            pass

        def close(self) -> None:
            closed.append(True)

    class FakeSd:
        @staticmethod
        def OutputStream(**kwargs):
            return FakeStream()

    monkeypatch.setattr(audio, "_sounddevice", lambda: FakeSd)
    monkeypatch.setattr(audio, "resolve_output_device", lambda name: None)
    with pytest.raises(RuntimeError, match="start failed"):
        audio.play_pcm(b"\x00\x00" * 64, OUTPUT_RATE, threading.Event())
    assert closed == [True]


def test_scale_pcm16_gain() -> None:
    from tts_app.tts.audio import scale_pcm16

    raw = np.array([1000, -1000, 32767, -32768], dtype="<i2").tobytes()
    assert scale_pcm16(raw, 1.0) == raw
    assert scale_pcm16(raw, 2.0) == raw
    assert scale_pcm16(raw, 0.0) == b"\x00" * len(raw)
    assert scale_pcm16(raw, -0.5) == b"\x00" * len(raw)
    half = np.frombuffer(scale_pcm16(raw, 0.5), dtype="<i2").tolist()
    assert half == [500, -500, 16384, -16384]


def test_play_pcm_applies_gain_per_chunk(monkeypatch) -> None:
    from tts_app.tts import audio

    written: list[list[int]] = []

    class FakeStream:
        def start(self) -> None:
            pass

        def write(self, data) -> None:
            written.append(np.asarray(data).tolist())

        def stop(self) -> None:
            pass

        def abort(self) -> None:
            pass

        def close(self) -> None:
            pass

    class FakeSd:
        @staticmethod
        def OutputStream(**kwargs):
            return FakeStream()

    monkeypatch.setattr(audio, "_sounddevice", lambda: FakeSd)
    monkeypatch.setattr(audio, "resolve_output_device", lambda name: None)
    frames = audio.CHUNK_FRAMES + 8
    raw = np.full(frames, 1000, dtype="<i2").tobytes()
    levels = iter([1.0, 0.0])
    result = audio.play_pcm(
        raw,
        OUTPUT_RATE,
        threading.Event(),
        gain_getter=lambda: next(levels),
    )
    assert result is True
    assert len(written) == 2
    assert written[0][0] == 1000
    assert all(value == 0 for value in written[1])


def test_play_pcm_ignores_whitespace_device_name(monkeypatch) -> None:
    from tts_app.tts import audio

    events: list[str] = []

    class FakeStream:
        def start(self) -> None:
            events.append("start")

        def write(self, data) -> None:
            events.append("write")

        def stop(self) -> None:
            events.append("stop")

        def abort(self) -> None:
            events.append("abort")

        def close(self) -> None:
            events.append("close")

    class FakeSd:
        @staticmethod
        def OutputStream(**kwargs):
            return FakeStream()

    monkeypatch.setattr(audio, "_sounddevice", lambda: FakeSd)
    monkeypatch.setattr(audio, "resolve_output_device", lambda name: None)
    errors: list[str] = []
    result = audio.play_pcm(
        b"\x00\x00" * 64,
        OUTPUT_RATE,
        threading.Event(),
        device_name="   ",
        on_error=errors.append,
    )
    assert result is True
    assert errors == []
    assert events[0] == "start" and events[-1] == "close"
