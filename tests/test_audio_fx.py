from __future__ import annotations

import time

import numpy as np
import pytest

from tts_app.config import Config, ConfigStore, migrate_legacy_config
from tts_app.tts.audio_fx import PRESET_KEYS, PRESETS, _trim_silence, apply_preset, process_pcm
from tts_app.tts.audio_utils import OUTPUT_RATE

CEILING = 10.0 ** (-1.0 / 20.0)


def make_tone(seconds: float, amplitude: float, freq: float = 180.0, rate: int = OUTPUT_RATE) -> np.ndarray:
    t = np.arange(int(rate * seconds), dtype=np.float64) / rate
    # Несколько гармоник — ближе к речи, чем чистый синус.
    wave = np.sin(2 * np.pi * freq * t) + 0.4 * np.sin(2 * np.pi * freq * 2.1 * t)
    wave = wave / np.max(np.abs(wave))
    return (wave * amplitude).astype(np.float64)


def to_pcm(samples: np.ndarray) -> bytes:
    return (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def from_pcm(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768.0


def rms_db(samples: np.ndarray) -> float:
    return float(20.0 * np.log10(np.sqrt(np.mean(samples * samples) + 1e-12)))


def test_presets_catalog() -> None:
    assert PRESET_KEYS == ("level", "clean", "broadcast")
    assert all(preset.key in PRESETS for preset in PRESETS.values())


def test_process_pcm_bypass_is_bit_exact() -> None:
    pcm = to_pcm(np.concatenate([np.zeros(2400), make_tone(0.5, 0.1), np.zeros(2400)]))
    assert process_pcm(pcm, enabled=False, preset="level") == pcm
    assert process_pcm(pcm, enabled=True, preset="unknown") == pcm
    assert process_pcm(b"", enabled=True, preset="level") == b""
    # Нечётная длина не должна ронять обработку.
    odd = process_pcm(pcm + b"\x00", enabled=True, preset="level")
    assert isinstance(odd, bytes) and len(odd) > 2


def test_level_preset_normalizes_trims_and_fades() -> None:
    samples = np.concatenate([np.zeros(OUTPUT_RATE // 2), make_tone(1.0, 0.04), np.zeros(OUTPUT_RATE // 2)])
    pcm = to_pcm(samples)
    out = process_pcm(pcm, enabled=True, preset="level")
    assert out != pcm
    assert len(out) % 2 == 0
    processed = from_pcm(out)
    # Тишина по краям обрезана (остаются только предыхание и хвост).
    assert len(processed) < len(samples)
    assert len(processed) > int(OUTPUT_RATE * 0.9)
    active = processed[np.abs(processed) > 0.01]
    assert abs(rms_db(active) - (-18.0)) < 0.9
    assert float(np.max(np.abs(processed))) <= CEILING + 2.0 / 32768.0
    # Плавные края: первый и последний отсчёты около нуля.
    assert abs(processed[0]) < 0.002
    assert abs(processed[-1]) < 0.002


def test_trim_silence_keeps_quiet_word_tail() -> None:
    rate = OUTPUT_RATE
    loud = make_tone(0.5, 0.4)
    # Тихая речь в конце фразы (~-52 dBFS): старый порог 2% от пика срезал её.
    quiet_tail = make_tone(0.25, 0.003)
    samples = np.concatenate([np.zeros(int(rate * 0.2)), loud, quiet_tail, np.zeros(int(rate * 0.5))])
    trimmed = _trim_silence(samples, rate)
    # Сохраняем громкую часть, тихий хвост и паузу после него, но режем длинную тишину.
    assert len(trimmed) > int(rate * 0.85)
    assert len(trimmed) < int(rate * 1.05)
    # Тихий хвост не должен пропасть: энергия в его области осталась.
    tail_start = int(rate * 0.52)
    tail_end = int(rate * 0.75)
    assert rms_db(trimmed[tail_start:tail_end]) > -80.0


def test_quiet_and_loud_converge_to_same_level() -> None:
    quiet = to_pcm(make_tone(1.0, 0.02))
    loud = to_pcm(make_tone(1.0, 0.6))
    out_quiet = from_pcm(process_pcm(quiet, enabled=True, preset="level"))
    out_loud = from_pcm(process_pcm(loud, enabled=True, preset="level"))
    diff = abs(rms_db(out_quiet) - rms_db(out_loud))
    assert diff < 0.8
    assert abs(rms_db(out_quiet) - (-18.0)) < 0.9


def test_limiter_keeps_peak_below_ceiling() -> None:
    tone = make_tone(1.0, 0.15)
    # Громкий короткий всплеск, который без лимитера вылез бы за 0 dBFS после нормализации.
    tone[10000:10040] = 0.99
    out = from_pcm(process_pcm(to_pcm(tone), enabled=True, preset="level"))
    assert float(np.max(np.abs(out))) <= CEILING + 2.0 / 32768.0


@pytest.mark.parametrize(("preset", "target_db"), [("clean", -18.0), ("broadcast", -16.0)])
def test_clean_and_broadcast_presets(preset: str, target_db: float) -> None:
    pcm = to_pcm(make_tone(1.2, 0.05))
    out = process_pcm(pcm, enabled=True, preset=preset)
    processed = from_pcm(out)
    assert np.all(np.isfinite(processed))
    assert abs(rms_db(processed) - target_db) < 1.0
    assert float(np.max(np.abs(processed))) <= CEILING + 2.0 / 32768.0
    assert len(out) % 2 == 0


def test_clean_highpass_reduces_rumble_relative_to_speech_band() -> None:
    rate = OUTPUT_RATE
    t = np.arange(int(rate * 1.0), dtype=np.float64) / rate
    rumble = 0.35 * np.sin(2 * np.pi * 50 * t)
    speech = 0.08 * np.sin(2 * np.pi * 1000 * t)

    def ratio(samples: np.ndarray) -> float:
        middle = samples[len(samples) // 3 : 2 * len(samples) // 3]
        spectrum = np.abs(np.fft.rfft(middle * np.hanning(len(middle))))
        freqs = np.fft.rfftfreq(len(middle), 1.0 / rate)
        low = spectrum[np.argmin(np.abs(freqs - 50.0))]
        high = spectrum[np.argmin(np.abs(freqs - 1000.0))]
        return float(low / max(high, 1e-12))

    source = rumble + speech
    raw_ratio = ratio(source)
    processed = from_pcm(process_pcm(to_pcm(source), enabled=True, preset="clean"))
    assert ratio(processed) < raw_ratio * 0.5  # минимум −6 дБ по НЧ относительно 1 кГц


@pytest.mark.parametrize("preset_key", ["clean", "broadcast"])
def test_fades_applied_after_filters_zero_edges(preset_key: str) -> None:
    rate = OUTPUT_RATE
    t = np.arange(rate, dtype=np.float64) / rate
    samples = 0.2 * np.sin(2 * np.pi * 180 * t) + 0.1 * np.sin(2 * np.pi * 330 * t)
    processed = apply_preset(samples, rate, PRESETS[preset_key])
    assert abs(float(processed[0])) < 1e-6
    assert abs(float(processed[-1])) < 1e-6


@pytest.mark.parametrize("rate", [0, -1])
def test_nonpositive_sample_rate_rejected(rate: int) -> None:
    with pytest.raises(ValueError):
        apply_preset(np.zeros(32, dtype=np.float64), rate, PRESETS["level"])
    with pytest.raises(ValueError):
        process_pcm(
            b"\x00\x00" * 32,
            enabled=True,
            preset="level",
            sample_rate=rate,
        )


def test_processing_latency_is_small() -> None:
    rate = OUTPUT_RATE
    t = np.arange(rate * 10, dtype=np.float64) / rate
    samples = 0.3 * (np.sin(2 * np.pi * 170 * t) + 0.5 * np.sin(2 * np.pi * 340 * t))
    samples *= 0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)
    pcm = to_pcm(samples)
    timings: dict[str, float] = {}
    for preset in PRESET_KEYS:
        started = time.perf_counter()
        out = process_pcm(pcm, enabled=True, preset=preset)
        timings[preset] = (time.perf_counter() - started) * 1000.0
        assert len(out) > 0
    print("FX timings for 10s @24k, ms:", {k: round(v, 2) for k, v in timings.items()})
    # Даже на медленной машине обработка фразы должна быть в пределах десятков мс.
    assert max(timings.values()) < 250.0


def test_config_audio_fx_defaults_and_validation(tmp_path) -> None:
    cfg = Config()
    assert cfg.audio_fx.enabled is False
    assert cfg.audio_fx.preset == "level"

    store = ConfigStore(tmp_path / "config.json")
    store.save(cfg)
    updated = store.update({"audio_fx": {"enabled": True, "preset": "broadcast"}})
    assert updated.audio_fx.enabled is True
    assert updated.audio_fx.preset == "broadcast"

    with pytest.raises(ValueError):
        store.update({"audio_fx": {"preset": "unknown"}})

    legacy = migrate_legacy_config({"channel": "test"})
    assert legacy["audio_fx"] == {"enabled": False, "preset": "level"}
