from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import numpy as np

from tts_app.tts.audio_utils import OUTPUT_RATE
from tts_app.tts.fish_auto import (
    _active_rms_db,
    _repair_clicks,
    analyze_pcm,
    build_profile,
    process_pcm,
)
from tts_app.tts.providers import FishProvider, ProviderSettings

FISH_ID = "7f92f8afb8ec43bf81429cc1c9199cb1"
CEILING = 10.0 ** (-1.0 / 20.0)


def make_tone(seconds: float, amplitude: float, freq: float = 220.0, rate: int = OUTPUT_RATE) -> np.ndarray:
    t = np.arange(int(rate * seconds), dtype=np.float64) / rate
    wave = np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(2 * np.pi * freq * 2.1 * t)
    wave = wave / np.max(np.abs(wave))
    return (wave * amplitude).astype(np.float64)


def to_pcm(samples: np.ndarray) -> bytes:
    return (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()


def from_pcm(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype="<i2").astype(np.float64) / 32768.0


def rms_db(samples: np.ndarray) -> float:
    return float(20.0 * np.log10(np.sqrt(np.mean(samples * samples) + 1e-12)))


def test_process_pcm_cleans_dc_trims_and_fades() -> None:
    speech = make_tone(0.8, 0.35)
    raw = np.concatenate([np.zeros(int(OUTPUT_RATE * 0.25)), speech, np.zeros(int(OUTPUT_RATE * 0.5))])
    raw = np.clip(raw + 0.06, -1.0, 1.0)  # постоянная составляющая
    out = from_pcm(process_pcm(to_pcm(raw)))
    assert abs(float(np.mean(out))) < 0.005
    assert abs(_active_rms_db(out, OUTPUT_RATE) - (-18.0)) < 1.0
    assert float(np.max(np.abs(out))) <= CEILING + 3.0 / 32768.0
    assert abs(out[0]) < 0.002 and abs(out[-1]) < 0.002
    # Длинная тишина обрезана, но сама речь и хвост сохранены.
    assert len(out) < len(raw)
    assert len(out) > int(OUTPUT_RATE * 0.85)


def test_process_pcm_keeps_quiet_word_tail() -> None:
    rate = OUTPUT_RATE
    loud = make_tone(0.5, 0.4)
    quiet_tail = make_tone(0.25, 0.003)
    raw = np.concatenate([np.zeros(int(rate * 0.2)), loud, quiet_tail, np.zeros(int(rate * 0.5))])
    out = from_pcm(process_pcm(to_pcm(raw)))
    assert len(out) > int(rate * 0.85)
    assert len(out) < int(rate * 1.05)
    # Тихий хвост после нормализации слышен и не срезан.
    region = out[int(rate * 0.5) : int(rate * 0.75)]
    assert rms_db(region) > -65.0


def test_declick_repairs_isolated_spike_only() -> None:
    rate = OUTPUT_RATE
    clean = make_tone(0.1, 0.2, 300.0)
    assert np.array_equal(_repair_clicks(clean, rate), clean)
    damaged = clean.copy()
    damaged[1200] = 0.95
    fixed = _repair_clicks(damaged, rate)
    assert abs(fixed[1200]) < 0.25
    assert np.array_equal(fixed[:1199], damaged[:1199])
    assert np.array_equal(fixed[1201:], damaged[1201:])


def test_deesser_reduces_high_band_without_touching_low_voice() -> None:
    from scipy.signal import butter, sosfilt

    rate = OUTPUT_RATE
    low = make_tone(0.4, 0.15, 220.0)
    high = make_tone(0.4, 0.12, 6500.0)
    source = low + high
    highpass = butter(2, 5000.0, btype="highpass", fs=rate, output="sos")
    lowpass = butter(2, 1000.0, btype="lowpass", fs=rate, output="sos")
    source_high = sosfilt(highpass, source)
    source_low = sosfilt(lowpass, source)
    processed = from_pcm(
        process_pcm(
            to_pcm(source),
            {"cleanup": {"trim": False, "normalize": False, "declick": False, "fade_ms": 0, "deess": "mild"}},
        )
    )
    processed_high = sosfilt(highpass, processed)
    processed_low = sosfilt(lowpass, processed)
    assert rms_db(processed_high) < rms_db(source_high) - 0.3
    assert abs(rms_db(processed_low) - rms_db(source_low)) < 0.2


def test_analyze_and_build_profile_detects_fast_rate_and_clipping() -> None:
    rate = OUTPUT_RATE
    samples = make_tone(1.0, 0.6, 440.0)
    pcm_array = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    pcm_array[1000:1050] = 32767  # клиппинг
    pcm_array[5000:5050] = -32768
    pcm = pcm_array.tobytes()
    text = "Съешь же ещё этих мягких французских булок, да выпей чаю."
    metrics = analyze_pcm(pcm, text)
    assert metrics["clip_ratio"] > 0
    assert metrics["letters_per_s"] > 19.0
    profile, recommended = build_profile(
        metrics, {"speed": 1.0, "volume": 0.0}, manual_settings=False
    )
    assert recommended["speed"] < 1.0
    assert recommended["volume"] == -3.0
    assert profile["calibrated_at"] > 0
    assert profile["metrics"]["letters_per_s"] == metrics["letters_per_s"]
    # Ручные настройки калибровка не перезаписывает.
    _profile, manual_recommended = build_profile(
        metrics, {"speed": 1.2, "volume": 1.0}, manual_settings=True
    )
    assert manual_recommended == {"speed": 1.2, "volume": 1.0}


def test_profile_selects_deesser_by_sibilance() -> None:
    rate = OUTPUT_RATE
    high = to_pcm(make_tone(0.5, 0.2, 7000.0))
    low = to_pcm(make_tone(0.5, 0.2, 200.0))
    high_metrics = analyze_pcm(high, "тест")
    low_metrics = analyze_pcm(low, "тест")
    high_profile, _ = build_profile(high_metrics, {"speed": 1.0, "volume": 0.0})
    low_profile, _ = build_profile(low_metrics, {"speed": 1.0, "volume": 0.0})
    assert high_metrics["sibilance_db"] > low_metrics["sibilance_db"] + 15.0
    assert high_profile["cleanup"]["deess"] == "strong"
    assert low_profile["cleanup"]["deess"] == "off"


def _fish_pcm() -> bytes:
    # Короткая «речь» с клиппингом и запасом тишины: подходит для проверки метрик.
    rate = OUTPUT_RATE
    samples = np.concatenate(
        [
            np.zeros(int(rate * 0.15)),
            make_tone(1.0, 0.55, 260.0),
            np.zeros(int(rate * 0.25)),
        ]
    )
    arr = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    arr[2000:2020] = 32767
    return arr.tobytes()


def test_fish_provider_auto_calibrates_new_voice_and_persists(tmp_path: Path) -> None:
    calls = {"tts": 0}
    pcm = _fish_pcm()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/tts":
            calls["tts"] += 1
            return httpx.Response(200, content=pcm)
        return httpx.Response(404)

    provider = FishProvider(tmp_path, httpx.MockTransport(handler))
    provider.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    entry = provider.add_voice("Вася", FISH_ID)
    assert entry["auto"] is None
    assert entry["manual_settings"] is False

    calibrated = provider.calibrate_voice("fish_vasya")
    assert calls["tts"] == 1
    assert calibrated["auto"] is not None
    assert calibrated["auto"]["cleanup"]["deess"] == "off"
    assert calibrated["settings"]["speed"] < 1.0
    assert calibrated["settings"]["volume"] == -3.0

    saved = json.loads((tmp_path / "fish_voices.json").read_text(encoding="utf-8"))
    assert saved["voices"][0]["auto_profile"]["metrics"]["clip_ratio"] > 0

    reloaded = FishProvider(tmp_path, httpx.MockTransport(handler))
    reloaded.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    public = reloaded.describe()["library"][0]
    assert public["auto"]["metrics"]["clip_ratio"] > 0
    assert public["settings"]["volume"] == -3.0

    # Ручные настройки имеют приоритет: перекалибровка их не перезаписывает.
    reloaded.update_voice("fish_vasya", {"speed": 1.15, "volume": -1, "latency": "balanced"})
    manual = reloaded.calibrate_voice("fish_vasya")
    assert manual["manual_settings"] is True
    assert manual["settings"] == {"speed": 1.15, "volume": -1.0, "latency": "balanced"}


def test_fish_provider_lazy_calibration_on_first_synthesis(tmp_path: Path) -> None:
    pcm = _fish_pcm()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=pcm)

    provider = FishProvider(tmp_path, httpx.MockTransport(handler))
    provider.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    provider.add_voice("Вася", FISH_ID)

    # Короткая реплика не должна портить авто-профиль и менять скорость.
    short_out = b"".join(provider.synthesize("Привет, чат!", FISH_ID, threading.Event()))
    assert short_out
    entry = provider.describe()["library"][0]
    assert entry["auto"] is None
    assert entry["settings"]["speed"] == 1.0

    # На длинной фразе ленивая калибровка срабатывает автоматически.
    long_text = "Съешь же ещё этих мягких французских булок, да выпей чаю."
    out = b"".join(provider.synthesize(long_text, FISH_ID, threading.Event()))
    assert out and out != pcm
    entry = provider.describe()["library"][0]
    assert entry["auto"] is not None
    assert entry["auto"]["metrics"]["letters"] >= 40
    assert entry["auto"]["metrics"]["duration_s"] > 0
    assert provider.stats == {"spoken": 2, "failed": 0}
