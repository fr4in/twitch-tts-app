from __future__ import annotations

import asyncio
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from tts_app.pipeline import LOCAL_MODEL_IDLE_UNLOAD_SEC
from tts_app.tts.audio_utils import OUTPUT_RATE
from tts_app.tts.piper import PiperEngine
from tts_app.tts.registry import VoiceRegistry
from tts_app.tts.supertonic import SupertonicEngine


def test_warmup_local_voices_only_selected_engines(tmp_path: Path, monkeypatch) -> None:
    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path / "data")
    calls: list[str] = []
    monkeypatch.setattr(registry.supertonic, "available_voices", lambda: ["F1"])
    monkeypatch.setattr(
        registry.piper, "available_voices", lambda: ["natasha", "irina", "denis"]
    )
    monkeypatch.setattr(
        registry.supertonic, "warmup", lambda: calls.append("supertonic")
    )
    monkeypatch.setattr(registry.piper, "warmup", lambda alias: calls.append(alias))

    # Облачный голос без random и без локального резерва — не грузим модели.
    assert registry.warmup_local_voices("fish_nyusha", "", random_choice=False) == []
    assert calls == []

    # Локальный резервный Piper греется только он.
    assert registry.warmup_local_voices(
        "fish_nyusha", "natasha", random_choice=False
    ) == ["natasha"]
    assert calls == ["natasha"]

    # Случайный выбор среди доступных голосов включает Supertonic.
    calls.clear()
    assert registry.warmup_local_voices(
        "fish_nyusha", "", random_choice=True
    ) == ["supertonic"]
    assert calls == ["supertonic"]

    # Явно выбранные Piper-голоса греются без Supertonic.
    calls.clear()
    assert registry.warmup_local_voices("irina", "denis", random_choice=False) == [
        "irina",
        "denis",
    ]
    assert calls == ["irina", "denis"]

    # Явный локальный резерв Supertonic прогревает движок.
    calls.clear()
    assert registry.warmup_local_voices("fish_nyusha", "f1", random_choice=False) == [
        "supertonic"
    ]
    assert calls == ["supertonic"]


def test_supertonic_style_cache_and_unload(tmp_path: Path, monkeypatch) -> None:
    model_dir = tmp_path / "supertonic-3"
    (model_dir / "onnx").mkdir(parents=True)
    (model_dir / "onnx" / "tts.json").write_text("{}", encoding="utf-8")
    styles_dir = model_dir / "voice_styles"
    styles_dir.mkdir()
    for name in ("F1", "F2", "F3"):
        (styles_dir / f"{name}.json").write_text("{}", encoding="utf-8")

    import tts_app.tts.supertonic_helper as helper

    monkeypatch.setattr(
        helper,
        "load_voice_style",
        lambda paths: "style:" + Path(paths[0]).stem,
    )
    engine = SupertonicEngine(model_dir)
    assert engine._get_style("F1") == "style:F1"
    assert engine._get_style("F2") == "style:F2"
    assert list(engine._styles) == ["F1", "F2"]
    assert engine._get_style("F1") == "style:F1"
    assert list(engine._styles) == ["F2", "F1"]
    assert engine._get_style("F3") == "style:F3"
    assert list(engine._styles) == ["F1", "F3"]

    engine._model = object()
    engine._warmed = True
    assert engine.unload() is True
    assert engine._model is None
    assert engine._warmed is False
    assert not engine._styles
    assert engine.unload() is False


def test_piper_unload_releases_loaded_voices(tmp_path: Path) -> None:
    engine = PiperEngine(tmp_path / "piper")
    engine._loaded["irina"] = object()
    engine._loaded["natasha"] = object()
    assert engine.unload() is True
    assert engine._loaded == {}
    assert engine.unload() is False


def test_registry_idle_unload(tmp_path: Path, monkeypatch) -> None:
    import types

    import tts_app.tts.registry as registry_module

    clock = {"now": 1000.0}
    monkeypatch.setattr(
        registry_module,
        "time",
        types.SimpleNamespace(monotonic=lambda: clock["now"]),
    )

    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path / "data")
    calls: list[str] = []
    monkeypatch.setattr(
        registry.supertonic,
        "unload",
        lambda: calls.append("supertonic") or True,
    )
    monkeypatch.setattr(
        registry.piper, "unload", lambda: calls.append("piper") or True
    )

    # Модель ещё не использовалась — выгружать нечего.
    assert registry.unload_local_voices_if_idle(600) == []
    assert calls == []

    registry._last_local_use = clock["now"] - 100
    assert registry.unload_local_voices_if_idle(600) == []
    assert calls == []

    registry._warming = 1
    registry._last_local_use = clock["now"] - 700
    assert registry.unload_local_voices_if_idle(600) == []
    registry._warming = 0

    registry._local_active = 1
    assert registry.unload_local_voices_if_idle(600) == []
    registry._local_active = 0

    assert registry.unload_local_voices_if_idle(600) == ["supertonic", "piper"]
    assert calls == ["supertonic", "piper"]
    assert registry._last_local_use is None
    assert registry.unload_local_voices_if_idle(600) == []


def test_service_warms_after_bot_start_and_unloads_after_stop(
    service, monkeypatch
) -> None:
    svc = service
    calls: list[str] = []

    async def fake_start() -> None:
        calls.append("start")

    async def fake_stop() -> None:
        calls.append("stop")

    async def fake_unload() -> None:
        calls.append("unload")

    monkeypatch.setattr(svc._twitch, "start_bot", fake_start)
    monkeypatch.setattr(svc._twitch, "stop_bot", fake_stop)
    monkeypatch.setattr(svc, "start_local_warmup", lambda: calls.append("warmup"))
    monkeypatch.setattr(svc, "_unload_local_models", fake_unload)

    asyncio.run(svc.start_bot())
    assert calls == ["start", "warmup"]

    calls.clear()
    asyncio.run(svc.stop_bot())
    assert calls == ["stop", "unload"]


def test_start_local_warmup_passes_random_choice(service, monkeypatch) -> None:
    svc = service
    svc.store.update({"default_voice": "fish_nyusha", "default_voice_random": True})
    got: dict[str, object] = {}

    def fake_warm(
        preferred: str, fallback: str, *, random_choice: bool = False
    ) -> list[str]:
        got.update(
            preferred=preferred,
            fallback=fallback,
            random_choice=random_choice,
        )
        return ["supertonic"]

    monkeypatch.setattr(svc.registry, "warmup_local_voices", fake_warm)
    svc.start_local_warmup()
    deadline = time.time() + 2.0
    while not got and time.time() < deadline:
        time.sleep(0.01)
    assert got == {
        "preferred": "fish_nyusha",
        "fallback": "",
        "random_choice": True,
    }


def test_pipeline_idle_unload_logs_and_throttles(service, monkeypatch) -> None:
    pipeline = service._pipeline
    calls: list[float] = []

    def fake_unload(idle_sec: float) -> list[str]:
        calls.append(idle_sec)
        return ["supertonic"]

    monkeypatch.setattr(
        pipeline.registry, "unload_local_voices_if_idle", fake_unload
    )
    pipeline._next_local_idle_check = 0.0
    pipeline._maybe_unload_idle_local_models()
    pipeline._maybe_unload_idle_local_models()
    assert calls == [LOCAL_MODEL_IDLE_UNLOAD_SEC]
    logs = [item["message"] for item in service.ring_log.snapshot(100)]
    assert any("выгружены после простоя: supertonic" in line for line in logs)


def _make_supertonic_engine(tmp_path: Path, monkeypatch, infer):
    model_dir = tmp_path / "supertonic-3"
    (model_dir / "onnx").mkdir(parents=True)
    (model_dir / "onnx" / "tts.json").write_text("{}", encoding="utf-8")
    styles_dir = model_dir / "voice_styles"
    styles_dir.mkdir()
    (styles_dir / "F1.json").write_text("{}", encoding="utf-8")
    import tts_app.tts.supertonic_helper as helper

    monkeypatch.setattr(
        helper, "load_voice_style", lambda paths: "style:" + Path(paths[0]).stem
    )
    monkeypatch.setattr(helper, "chunk_text", lambda text, max_len=300: [text])
    engine = SupertonicEngine(model_dir)

    class FakeModel:
        sample_rate = OUTPUT_RATE

        def _infer(self, *args, **kwargs):
            return infer()

    engine._model = FakeModel()
    engine._sample_rate = OUTPUT_RATE
    return engine


def test_supertonic_warmup_retries_after_failure(tmp_path: Path, monkeypatch) -> None:
    attempts = {"count": 0}

    def infer():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("transient")
        return np.full(OUTPUT_RATE // 10, 0.1, dtype=np.float32), [0.1]

    engine = _make_supertonic_engine(tmp_path, monkeypatch, infer)
    engine.warmup()
    assert engine._warmed is False
    engine.warmup()
    assert engine._warmed is True
    assert attempts["count"] == 2


def test_supertonic_zero_duration_does_not_emit_full_buffer(
    tmp_path: Path, monkeypatch
) -> None:
    duration = {"value": 0.0}

    def infer():
        return np.full(OUTPUT_RATE // 10, 0.5, dtype=np.float32), [duration["value"]]

    engine = _make_supertonic_engine(tmp_path, monkeypatch, infer)
    assert list(engine._synthesize_impl("Привет", "F1", threading.Event())) == []
    duration["value"] = 0.05
    out = b"".join(engine._synthesize_impl("Привет", "F1", threading.Event()))
    assert len(out) == int(0.05 * OUTPUT_RATE) * 2


def test_supertonic_synthesize_releases_lock_before_yield(
    tmp_path: Path, monkeypatch
) -> None:
    engine = _make_supertonic_engine(
        tmp_path,
        monkeypatch,
        lambda: (np.full(OUTPUT_RATE // 10, 0.2, dtype=np.float32), [0.1]),
    )
    engine._warmed = True
    gen = engine.synthesize("Привет", "F1", threading.Event())
    first = next(gen)
    assert first
    errors: list[BaseException] = []

    def close_generator() -> None:
        try:
            gen.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=close_generator)
    thread.start()
    thread.join(2.0)
    assert not thread.is_alive()
    assert errors == []


def test_registry_idle_unload_holds_lifecycle_lock_during_engine_unload(
    tmp_path: Path, monkeypatch
) -> None:
    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path / "data")
    started = threading.Event()
    release = threading.Event()

    def fake_supertonic_unload() -> bool:
        started.set()
        assert release.wait(2.0)
        return True

    monkeypatch.setattr(registry.supertonic, "unload", fake_supertonic_unload)
    monkeypatch.setattr(registry.piper, "unload", lambda: False)
    registry._last_local_use = time.monotonic() - 700.0
    results: list[list[str]] = []
    worker = threading.Thread(
        target=lambda: results.append(registry.unload_local_voices_if_idle(600))
    )
    worker.start()
    assert started.wait(2.0)
    lock_free = registry._lifecycle_lock.acquire(blocking=False)
    if lock_free:
        registry._lifecycle_lock.release()
    release.set()
    worker.join(2.0)
    assert not worker.is_alive()
    assert lock_free is False
    assert results == [["supertonic"]]


def test_piper_missing_package_raises_runtime_error(tmp_path: Path, monkeypatch) -> None:
    model_dir = tmp_path / "piper"
    model_dir.mkdir()
    onnx = model_dir / "ru_RU-test-medium.onnx"
    onnx.write_bytes(b"")
    onnx.with_name(onnx.name + ".json").write_text("{}", encoding="utf-8")
    engine = PiperEngine(model_dir)
    assert engine.available_voices() == ["test"]
    monkeypatch.setitem(sys.modules, "piper_tts", None)
    with pytest.raises(RuntimeError, match="piper-tts недоступен"):
        list(engine.synthesize("Привет", "test", threading.Event()))


def test_piper_synthesize_releases_lock_before_yield(
    tmp_path: Path, monkeypatch
) -> None:
    class FakeSynthesisConfig:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs

    class FakeChunk:
        audio_int16_bytes = np.zeros(2400, dtype="<i2").tobytes()
        sample_rate = OUTPUT_RATE

    class FakeVoice:
        @classmethod
        def load(cls, path, config_path=None):
            return cls()

        def synthesize(self, text, config):
            yield FakeChunk()
            yield FakeChunk()

    fake_module = types.ModuleType("piper_tts")
    fake_module.PiperVoice = FakeVoice
    fake_module.SynthesisConfig = FakeSynthesisConfig
    monkeypatch.setitem(sys.modules, "piper_tts", fake_module)

    model_dir = tmp_path / "piper"
    model_dir.mkdir()
    onnx = model_dir / "ru_RU-test-medium.onnx"
    onnx.write_bytes(b"")
    onnx.with_name(onnx.name + ".json").write_text("{}", encoding="utf-8")
    engine = PiperEngine(model_dir)
    gen = engine.synthesize("Привет", "test", threading.Event())
    first = next(gen)
    assert first
    errors: list[BaseException] = []

    def close_generator() -> None:
        try:
            gen.close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=close_generator)
    thread.start()
    thread.join(2.0)
    assert not thread.is_alive()
    assert errors == []
