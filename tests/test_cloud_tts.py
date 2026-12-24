from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from helpers import requires_models

from tts_app.tts.audio_utils import OUTPUT_RATE, pcm16_duration, pcm16_resample, wav_to_pcm16
from tts_app.tts.providers import (
    AzureProvider,
    CloudTtsSettings,
    CloudTtsStore,
    EdgeProvider,
    ElevenLabsProvider,
    FishProvider,
    GoogleProvider,
    LocalTtsProvider,
    OpenAIProvider,
    ProviderError,
    ProviderSettings,
    VoiceUnavailableError,
    YandexProvider,
)
from tts_app.tts.providers.base import MAX_AUDIO_BYTES
from tts_app.tts.providers.fish import DEFAULT_SETTINGS
from tts_app.tts.providers.local_tts import normalize_base_url
from tts_app.tts.registry import VoiceRegistry

FISH_ID = "7f92f8afb8ec43bf81429cc1c9199cb1"


def make_pcm(seconds: float = 0.2, rate: int = OUTPUT_RATE) -> bytes:
    t = np.linspace(0, seconds, int(rate * seconds), endpoint=False)
    samples = (np.sin(2 * np.pi * 440 * t) * 0.4 * 32767).astype("<i2")
    return samples.tobytes()


def make_wav(pcm: bytes, rate: int = OUTPUT_RATE) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm)
    return buffer.getvalue()


def make_transport(handler):
    return httpx.MockTransport(handler)


def track_created_clients(
    provider, monkeypatch: pytest.MonkeyPatch
) -> list[httpx.Client]:
    created: list[httpx.Client] = []
    original_new = provider._new_client

    def make_client():
        client = original_new()
        created.append(client)
        return client

    monkeypatch.setattr(provider, "_new_client", make_client)
    return created


def enabled(**extra) -> ProviderSettings:
    data = {"enabled": True, "api_key": "sk-test-secret-123"}
    data.update(extra)
    return ProviderSettings(**data)


def test_audio_helpers_resample_and_wav() -> None:
    pcm48 = make_pcm(0.2, 48000)
    pcm24 = pcm16_resample(pcm48, 48000, OUTPUT_RATE)
    assert abs(pcm16_duration(pcm24) - 0.2) < 0.01
    wav = make_wav(pcm24)
    assert wav_to_pcm16(wav) == pcm24


def test_cloud_provider_reuses_http_client_and_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = []
    provider = OpenAIProvider(
        tmp_path, make_transport(lambda request: httpx.Response(200, json={}))
    )
    original_new = provider._new_client

    def make_client():
        client = original_new()
        created.append(client)
        return client

    monkeypatch.setattr(provider, "_new_client", make_client)
    first = provider._request("GET", "https://example.com/1", headers={})
    second = provider._request("GET", "https://example.com/2", headers={})
    assert first.status == 200 and second.status == 200
    assert len(created) == 1
    provider.close()
    assert created[0].is_closed
    provider.close()


def test_cloud_provider_close_waits_for_parallel_health_and_synthesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = {"count": 0}
    guard = threading.Lock()
    both_entered = threading.Event()
    release = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        with guard:
            entered["count"] += 1
            if entered["count"] >= 2:
                both_entered.set()
        assert release.wait(2.0)
        if request.url.path.startswith("/v1/models/"):
            return httpx.Response(200, json={"id": "gpt-audio-1.5"})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "audio": {"data": base64.b64encode(make_pcm(0.1)).decode()}
                        }
                    }
                ]
            },
        )

    provider = OpenAIProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    created = []
    original_new = provider._new_client

    def make_client():
        client = original_new()
        created.append(client)
        return client

    monkeypatch.setattr(provider, "_new_client", make_client)
    results: dict[str, object] = {}
    health_thread = threading.Thread(
        target=lambda: results.setdefault("health", provider.check_health(force=True))
    )
    synth_thread = threading.Thread(
        target=lambda: results.setdefault(
            "synth", b"".join(provider.synthesize("Привет", "alloy", threading.Event()))
        )
    )
    health_thread.start()
    synth_thread.start()
    assert both_entered.wait(2.0)
    close_done = threading.Event()

    def do_close() -> None:
        provider.close()
        close_done.set()

    close_thread = threading.Thread(target=do_close)
    close_thread.start()
    time.sleep(0.1)
    assert not close_done.is_set()
    assert len(created) == 1 and not created[0].is_closed
    release.set()
    for thread in (health_thread, synth_thread, close_thread):
        thread.join(2.0)
        assert not thread.is_alive()
    assert results["health"]["ok"] is True
    assert results["synth"]
    assert close_done.is_set()
    assert created[0].is_closed


@pytest.mark.parametrize(
    "error_cls",
    [httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadTimeout],
)
def test_cloud_provider_resets_client_after_transport_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error_cls: type[httpx.HTTPError],
) -> None:
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] == 1:
            raise error_cls("connection broke")
        return httpx.Response(200, json={"ok": True})

    provider = OpenAIProvider(tmp_path, make_transport(handler))
    created = track_created_clients(provider, monkeypatch)

    failed = provider._request("GET", "https://example.com/1", headers={})
    assert failed.error
    assert len(created) == 1
    assert created[0].is_closed

    second = provider._request("GET", "https://example.com/2", headers={})
    third = provider._request("GET", "https://example.com/3", headers={})
    assert second.status == 200 and third.status == 200
    assert len(created) == 2
    assert not created[1].is_closed

    provider.close()
    assert created[1].is_closed


def test_cloud_provider_keeps_client_on_http_errors_and_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tts_app.tts.providers.base as base_module

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/big":
            return httpx.Response(200, content=b"x" * 64)
        if request.url.path == "/429":
            return httpx.Response(429, json={"message": "slow down"})
        if request.url.path == "/500":
            return httpx.Response(500, json={"message": "boom"})
        return httpx.Response(200, content=b"ok")

    provider = OpenAIProvider(tmp_path, make_transport(handler))
    created = track_created_clients(provider, monkeypatch)

    assert provider._request("GET", "https://example.com/429", headers={}).status == 429
    assert provider._request("GET", "https://example.com/500", headers={}).status == 500
    assert provider._request("GET", "https://example.com/ok", headers={}).status == 200
    assert len(created) == 1 and not created[0].is_closed

    monkeypatch.setattr(base_module, "MAX_AUDIO_BYTES", 16)
    big = provider._request("GET", "https://example.com/big", headers={})
    assert big.status == 200 and big.error and "слишком большой" in big.error
    assert len(created) == 1 and not created[0].is_closed

    assert provider._request("GET", "https://example.com/ok", headers={}).status == 200
    assert len(created) == 1
    provider.close()
    assert created[0].is_closed


def test_cloud_provider_reset_waits_for_parallel_request_and_ignores_stale_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow_started = threading.Event()
    release_slow = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/slow":
            slow_started.set()
            assert release_slow.wait(2.0)
            raise httpx.ConnectError("old request failed")
        if request.url.path == "/fail":
            raise httpx.ConnectError("reset shared client")
        return httpx.Response(200, content=b"ok")

    provider = OpenAIProvider(tmp_path, make_transport(handler))
    created = track_created_clients(provider, monkeypatch)
    results: dict[str, object] = {}

    def run_slow() -> None:
        results["slow"] = provider._request(
            "GET", "https://example.com/slow", headers={}
        )

    slow_thread = threading.Thread(target=run_slow)
    slow_thread.start()
    assert slow_started.wait(2.0)
    assert len(created) == 1

    failed = provider._request("GET", "https://example.com/fail", headers={})
    assert failed.error
    assert len(created) == 1
    assert not created[0].is_closed

    fresh = provider._request("GET", "https://example.com/ok", headers={})
    assert fresh.status == 200
    assert len(created) == 2
    assert not created[0].is_closed
    assert not created[1].is_closed

    release_slow.set()
    slow_thread.join(2.0)
    assert not slow_thread.is_alive()
    slow_result = results["slow"]
    assert getattr(slow_result, "error", None)
    assert created[0].is_closed
    assert not created[1].is_closed

    again = provider._request("GET", "https://example.com/ok", headers={})
    assert again.status == 200
    assert len(created) == 2

    provider.close()
    assert created[1].is_closed


def test_registry_close_closes_all_cloud_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path)
    calls: list[str] = []
    for provider_id in registry.provider_ids():
        monkeypatch.setattr(
            registry.get_provider(provider_id),
            "close",
            lambda provider_id=provider_id: calls.append(provider_id),
        )
    registry.close()
    assert sorted(calls) == sorted(registry.provider_ids())


# --------------------------------------------------------------------------- Fish


def test_fish_library_add_update_persist_and_remove(tmp_path: Path) -> None:
    provider = FishProvider(tmp_path)
    provider.configure(enabled())
    entry = provider.add_voice("Стример Вася", FISH_ID)
    assert entry["alias"] == "fish_strimer_vasya"
    assert entry["voice_id"] == FISH_ID
    assert entry["settings"] == DEFAULT_SETTINGS

    with pytest.raises(ValueError):
        provider.add_voice("Дубль", FISH_ID)
    with pytest.raises(ValueError):
        provider.add_voice("Плохой id", "not-a-voice")

    updated = provider.update_voice("fish_strimer_vasya", {"speed": 1.5, "volume": -3, "latency": "low"})
    assert updated["settings"] == {"speed": 1.5, "volume": -3.0, "latency": "low"}
    with pytest.raises(ValueError):
        provider.update_voice("fish_strimer_vasya", {"speed": 3})
    with pytest.raises(ValueError):
        provider.update_voice("fish_strimer_vasya", {"latency": "fast"})

    again = FishProvider(tmp_path)
    again.configure(enabled())
    entries = dict(again.catalog_entries())
    assert "fish_strimer_vasya" in entries
    assert entries["fish_strimer_vasya"].voice_id == FISH_ID
    assert again.describe()["library"][0]["settings"]["speed"] == 1.5
    assert "sk-test-secret-123" not in json.dumps(again.describe(), ensure_ascii=False)

    removed = again.remove_voice("fish_strimer_vasya")
    assert removed["alias"] == "fish_strimer_vasya"
    assert again.catalog_entries() == []
    with pytest.raises(ValueError):
        again.remove_voice("fish_strimer_vasya")


def test_fish_synthesize_request_and_pcm(tmp_path: Path) -> None:
    pcm = make_pcm(0.25)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, content=pcm)

    provider = FishProvider(tmp_path, make_transport(handler))
    provider.configure(enabled(model="s3-pro"))
    provider.add_voice("Вася", FISH_ID)
    provider.update_voice("fish_vasya", {"speed": 1.2, "volume": 2, "latency": "balanced"})

    chunks = list(provider.synthesize("Привет, чат!", FISH_ID, __import__("threading").Event()))
    out = b"".join(chunks)
    assert out and out != pcm  # авто-чистка применяется к сырому PCM Fish
    assert provider.stats == {"spoken": 1, "failed": 0}

    assert seen["method"] == "POST"
    assert seen["path"] == "/v1/tts"
    assert seen["headers"]["authorization"] == "Bearer sk-test-secret-123"
    assert seen["headers"]["model"] == "s3-pro"
    assert seen["body"]["text"] == "Привет, чат!"
    assert seen["body"]["reference_id"] == FISH_ID
    assert seen["body"]["format"] == "pcm"
    assert seen["body"]["sample_rate"] == 24000
    assert seen["body"]["prosody"] == {"speed": 1.2, "volume": 2.0}
    assert seen["body"]["latency"] == "balanced"


def test_fish_reuses_http_client_and_logs_timings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tts_app.tts.providers.fish as fish_module

    pcm = make_pcm(0.25)
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=pcm)

    provider = FishProvider(tmp_path, make_transport(handler))
    provider.configure(enabled(model="s3-pro-free"))
    provider.add_voice("Вася", FISH_ID)
    created = []
    original_new = provider._new_client

    def make_client():
        client = original_new()
        created.append(client)
        return client

    monkeypatch.setattr(provider, "_new_client", make_client)
    messages: list[str] = []

    class _Log:
        def info(self, message: str, *args) -> None:
            messages.append(message % args if args else message)

        def warning(self, message: str, *args) -> None:
            return None

    monkeypatch.setattr(fish_module, "log", _Log())

    for _ in range(2):
        out = b"".join(provider.synthesize("Привет", FISH_ID, threading.Event()))
        assert out
    assert len(calls) == 2
    assert len(created) == 1
    fish_logs = [message for message in messages if message.startswith("[fish]")]
    assert len(fish_logs) == 2
    assert all(
        token in fish_logs[0]
        for token in ("заголовки", "первый чанк", "поток", "финализация", "чистка", "всего")
    )
    provider.close()
    assert created[0].is_closed


@pytest.mark.parametrize(
    "scenario",
    ["stall", "stream_break", "first_chunk_timeout", "header_timeout", "header_transport"],
)
def test_fish_resets_client_on_stream_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    pcm = make_pcm(0.2)
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] == 1:
            if scenario == "stall":
                return httpx.Response(200, stream=_SlowStream())
            if scenario == "stream_break":
                return httpx.Response(200, stream=_BrokenStream())
            if scenario == "first_chunk_timeout":
                return httpx.Response(200, stream=_DelayedFirstChunkStream())
            if scenario == "header_timeout":
                raise httpx.ReadTimeout("slow headers")
            raise httpx.ConnectError("connect failed")
        return httpx.Response(200, content=pcm)

    provider = FishProvider(
        tmp_path,
        make_transport(handler),
        first_chunk_timeout=0.05 if scenario == "first_chunk_timeout" else 0.5,
        stall_timeout=0.05 if scenario == "stall" else 0.5,
        total_timeout=1.0,
    )
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    created = track_created_clients(provider, monkeypatch)

    with pytest.raises(ProviderError):
        list(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert len(created) == 1
    assert created[0].is_closed

    out = b"".join(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert out
    assert len(created) == 2
    assert not created[1].is_closed
    provider.close()
    assert created[1].is_closed


@pytest.mark.parametrize("status", [429, 500])
def test_fish_http_errors_keep_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    pcm = make_pcm(0.2)
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] == 1:
            return httpx.Response(status, json={"message": "server error"})
        return httpx.Response(200, content=pcm)

    provider = FishProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    created = track_created_clients(provider, monkeypatch)

    with pytest.raises(ProviderError):
        list(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert len(created) == 1 and not created[0].is_closed

    out = b"".join(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert out
    assert len(created) == 1
    provider.close()
    assert created[0].is_closed


def test_fish_stop_event_keeps_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pcm = make_pcm(0.2)
    provider = FishProvider(
        tmp_path, make_transport(lambda request: httpx.Response(200, content=pcm))
    )
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    created = track_created_clients(provider, monkeypatch)

    stop_event = threading.Event()
    stop_event.set()
    assert list(provider.synthesize("Привет", FISH_ID, stop_event)) == []
    assert len(created) == 1 and not created[0].is_closed

    out = b"".join(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert out
    assert len(created) == 1
    provider.close()
    assert created[0].is_closed


def test_fish_oversized_response_keeps_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tts_app.tts.providers.fish as fish_module

    pcm = make_pcm(0.2)
    state = {"calls": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"] += 1
        if state["calls"] == 1:
            return httpx.Response(200, content=b"\x00\x00" * 5001)
        return httpx.Response(200, content=pcm)

    provider = FishProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    created = track_created_clients(provider, monkeypatch)
    monkeypatch.setattr(fish_module, "MAX_AUDIO_BYTES", 10_000)

    with pytest.raises(ProviderError, match="слишком большой"):
        list(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert len(created) == 1 and not created[0].is_closed

    out = b"".join(provider.synthesize("Привет", FISH_ID, threading.Event()))
    assert out
    assert len(created) == 1
    provider.close()
    assert created[0].is_closed


def test_fish_cache_params_track_voice_settings(tmp_path: Path) -> None:
    provider = FishProvider(tmp_path)
    provider.configure(enabled())
    entry = provider.add_voice("Вася", FISH_ID)
    assert provider.cache_params(FISH_ID) == {
        "speed": 1.0,
        "volume": 0.0,
        "latency": "normal",
    }
    provider.update_voice(entry["alias"], {"speed": 1.25, "volume": -2.5})
    params = provider.cache_params(FISH_ID)
    assert params["speed"] == 1.25
    assert params["volume"] == -2.5


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (401, {"message": "Invalid Token"}, "401"),
        (402, {"message": "No credit"}, "кредит"),
        (404, {"message": "Reference not found"}, "больше нет модели"),
        (400, {"message": "reference not found"}, "больше нет модели"),
        (500, {"message": "boom sk-test-secret-123"}, "boom"),
    ],
)
def test_fish_synthesize_errors(tmp_path: Path, status: int, payload: dict, expected: str) -> None:
    provider = FishProvider(tmp_path, make_transport(lambda request: httpx.Response(status, json=payload)))
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    with pytest.raises(ProviderError) as excinfo:
        list(provider.synthesize("Привет", FISH_ID, __import__("threading").Event()))
    message = str(excinfo.value)
    assert expected in message
    assert "sk-test-secret-123" not in message
    assert "Вася" in message
    assert provider.stats["failed"] == 1


class _SlowStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"\x00\x00" * 200
        time.sleep(0.4)
        yield b"\x00\x00" * 200


class _DelayedFirstChunkStream(httpx.SyncByteStream):
    def __iter__(self):
        time.sleep(0.3)
        yield b"\x00\x00" * 200


class _GappedStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"\x00\x00" * 200
        time.sleep(0.12)
        yield b"\x00\x00" * 200


class _TrickleStream(httpx.SyncByteStream):
    def __iter__(self):
        for _ in range(10):
            time.sleep(0.02)
            yield b"\x00\x00" * 200


class _BrokenStream(httpx.SyncByteStream):
    def __iter__(self):
        yield b"\x00\x00" * 200
        raise httpx.RemoteProtocolError("peer closed connection")


def test_fish_first_chunk_timeout(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_DelayedFirstChunkStream())

    provider = FishProvider(
        tmp_path,
        make_transport(handler),
        first_chunk_timeout=0.05,
        stall_timeout=0.5,
        total_timeout=1.0,
    )
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    started = time.time()
    with pytest.raises(ProviderError, match="не начал говорить"):
        list(provider.synthesize("Привет", FISH_ID, __import__("threading").Event()))
    assert time.time() - started < 0.25


def test_fish_stall_timeout_is_separate_from_first_chunk_timeout(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_GappedStream())

    provider = FishProvider(
        tmp_path,
        make_transport(handler),
        first_chunk_timeout=0.05,
        stall_timeout=0.5,
        total_timeout=1.0,
    )
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    chunks = list(provider.synthesize("Привет", FISH_ID, __import__("threading").Event()))
    assert sum(len(chunk) for chunk in chunks) == 800


def test_fish_total_timeout(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_TrickleStream())

    provider = FishProvider(
        tmp_path,
        make_transport(handler),
        first_chunk_timeout=0.5,
        stall_timeout=0.5,
        total_timeout=0.12,
    )
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    started = time.time()
    with pytest.raises(ProviderError, match="общий лимит"):
        list(provider.synthesize("Привет", FISH_ID, __import__("threading").Event()))
    assert time.time() - started < 0.6


def test_fish_stream_stall_and_empty(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=_SlowStream())

    provider = FishProvider(tmp_path, make_transport(handler), stall_timeout=0.05)
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    started = time.time()
    with pytest.raises(ProviderError, match="замолчал"):
        list(provider.synthesize("Привет", FISH_ID, __import__("threading").Event()))
    assert time.time() - started < 0.35

    provider2 = FishProvider(tmp_path, make_transport(lambda request: httpx.Response(200, content=b"")))
    provider2.configure(enabled())
    with pytest.raises(ProviderError, match="пустой звук"):
        list(provider2.synthesize("Привет", FISH_ID, __import__("threading").Event()))


def test_fish_health_and_refresh_own_models(tmp_path: Path) -> None:
    requests_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        if request.url.path == "/wallet/self/api-credit":
            return httpx.Response(200, json={"credit": 3.5, "has_free_credit": True})
        if request.url.path == "/model":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"type": "tts", "_id": "abcdefabcdefabcdefabcdefabcdefab", "title": "Мой голос"},
                        {"type": "asr", "_id": "ffffffffffffffffffffffffffffffff", "title": "Не голос"},
                    ]
                },
            )
        return httpx.Response(404, json={"message": "not found"})

    provider = FishProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    health = provider.check_health(force=True)
    assert health["ok"] is True
    assert health["credit"] == 3.5
    assert "3.5" in health["message"]

    result = provider.refresh_voices()
    assert result["ok"] is True
    assert "1" in result["message"]
    entries = provider.catalog_entries()
    assert len(entries) == 1
    alias, voice = entries[0]
    assert alias == "fish_moy_golos"
    assert voice.voice_id == "abcdefabcdefabcdefabcdefabcdefab"
    assert provider.describe()["library"][0]["own"] is True

    provider.refresh_voices()
    assert len(provider.catalog_entries()) == 1

    assert requests_seen[0].url.params.get("check_free_credit") == "true"
    assert requests_seen[1].url.params.get("self") == "true"
    assert all(r.headers["authorization"] == "Bearer sk-test-secret-123" for r in requests_seen)


# --------------------------------------------------------------------------- ElevenLabs


def test_elevenlabs_synthesize_request_and_errors(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["format"] = request.url.params.get("output_format")
        seen["key"] = request.headers.get("xi-api-key")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, content=pcm)

    provider = ElevenLabsProvider(tmp_path, make_transport(handler))
    provider.configure(enabled(model="eleven_v4"))
    voice_id = "JBFqnCBsd6RMkjVDRZzb"
    out = list(provider.synthesize("Привет", voice_id, __import__("threading").Event()))
    assert b"".join(out) == pcm
    assert seen["path"] == f"/v1/text-to-speech/{voice_id}"
    assert seen["format"] == "pcm_24000"
    assert seen["key"] == "sk-test-secret-123"
    assert seen["body"]["model_id"] == "eleven_v4"
    assert seen["body"]["text"] == "Привет"
    assert seen["body"]["voice_settings"]["similarity_boost"] == 0.75
    assert provider.stats["spoken"] == 1

    provider401 = ElevenLabsProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(401, json={"detail": {"message": "bad key sk-test-secret-123"}})),
    )
    provider401.configure(enabled())
    with pytest.raises(ProviderError) as excinfo:
        list(provider401.synthesize("Привет", voice_id, __import__("threading").Event()))
    assert "401" in str(excinfo.value) and "sk-test-secret-123" not in str(excinfo.value)

    provider402 = ElevenLabsProvider(
        tmp_path, make_transport(lambda request: httpx.Response(402, json={"detail": {"message": "paid_plan_required"}}))
    )
    provider402.configure(enabled())
    with pytest.raises(ProviderError, match="402"):
        list(provider402.synthesize("Привет", voice_id, __import__("threading").Event()))


def test_elevenlabs_refresh_health_and_cache(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["xi-api-key"] == "sk-test-secret-123"
        if request.url.path == "/v2/voices":
            return httpx.Response(
                200,
                json={
                    "voices": [
                        {"voice_id": "voice-1", "name": "Алиса", "category": "premade"},
                        {"voice_id": "voice-2", "name": "Борис", "category": "cloned"},
                    ],
                    "has_more": False,
                },
            )
        return httpx.Response(404)

    provider = ElevenLabsProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    result = provider.refresh_voices()
    assert result["ok"] and "2" in result["message"]
    assert {v.voice_id for v in provider.catalog_voices()} == {"voice-1", "voice-2"}
    assert provider.check_health(force=True)["ok"] is True

    again = ElevenLabsProvider(tmp_path, make_transport(handler))
    assert {v.voice_id for v in again.catalog_voices()} == {"voice-1", "voice-2"}
    aliases = [alias for alias, _ in again.catalog_entries()]
    assert "elevenlabs_alisa" in aliases


def test_elevenlabs_403_has_dedicated_message_and_scrubs_secret(
    tmp_path: Path,
) -> None:
    provider = ElevenLabsProvider(
        tmp_path,
        make_transport(
            lambda request: httpx.Response(
                403, json={"detail": {"message": "region blocked sk-test-secret-123"}}
            )
        ),
    )
    provider.configure(enabled())
    with pytest.raises(ProviderError) as excinfo:
        list(
            provider.synthesize(
                "Привет", "JBFqnCBsd6RMkjVDRZzb", threading.Event()
            )
        )
    message = str(excinfo.value)
    assert "403" in message and "доступ запрещён" in message
    assert message != "ElevenLabs ответил 403"
    assert "sk-test-secret-123" not in message


def test_elevenlabs_refresh_paginates_beyond_five_pages_with_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tts_app.tts.providers.elevenlabs import (
        REFRESH_TIMEOUT,
        REFRESH_TOTAL_TIMEOUT,
    )

    assert REFRESH_TOTAL_TIMEOUT == 30.0
    pages: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("next_page_token")
        pages.append(token)
        index = int(token) if token else 0
        return httpx.Response(
            200,
            json={
                "voices": [{"voice_id": f"voice-{index}", "name": f"Voice {index}"}],
                "has_more": index < 5,
                "next_page_token": str(index + 1) if index < 5 else None,
            },
        )

    provider = ElevenLabsProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    timeouts: list[object] = []
    original_request = provider._request

    def tracking_request(method: str, url: str, **kwargs):
        timeouts.append(kwargs.get("timeout"))
        return original_request(method, url, **kwargs)

    monkeypatch.setattr(provider, "_request", tracking_request)
    result = provider.refresh_voices()
    assert result["ok"] and "6" in result["message"]
    assert [v.voice_id for v in provider.catalog_voices()] == [
        f"voice-{index}" for index in range(6)
    ]
    assert len(pages) == 6
    assert len(timeouts) == 6
    assert all(isinstance(value, float) and 0 < value <= REFRESH_TIMEOUT for value in timeouts)
    assert REFRESH_TIMEOUT >= 15.0


def test_elevenlabs_refresh_respects_total_timeout_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tts_app.tts.providers.elevenlabs as elevenlabs_module
    from tts_app.tts.providers.base import HttpResult

    clock = {"now": 1000.0}
    monkeypatch.setattr(
        elevenlabs_module,
        "time",
        SimpleNamespace(monotonic=lambda: clock["now"]),
    )
    timeouts: list[float] = []
    requested = 0

    def fake_request(method: str, url: str, **kwargs):
        nonlocal requested
        requested += 1
        timeouts.append(float(kwargs["timeout"]))
        clock["now"] += 12.0
        return HttpResult(
            status=200,
            content=json.dumps(
                {
                    "voices": [{"voice_id": f"v{requested}", "name": "Voice"}],
                    "has_more": True,
                    "next_page_token": f"p{requested}",
                }
            ).encode("utf-8"),
        )

    provider = ElevenLabsProvider(tmp_path)
    provider.configure(enabled())
    monkeypatch.setattr(provider, "_request", fake_request)
    with pytest.raises(ProviderError, match="больше 30"):
        provider.refresh_voices()
    assert requested == 3
    assert timeouts == [20.0, 18.0, 6.0]
    assert not (tmp_path / "cloud_voices.json").exists()


def test_elevenlabs_refresh_stops_at_page_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tts_app.tts.providers.elevenlabs as elevenlabs_module

    requested = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested += 1
        return httpx.Response(
            200,
            json={
                "voices": [{"voice_id": "same", "name": "Same"}],
                "has_more": True,
                "next_page_token": "next",
            },
        )

    provider = ElevenLabsProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    monkeypatch.setattr(elevenlabs_module, "REFRESH_MAX_PAGES", 3)
    with pytest.raises(ProviderError, match="страниц"):
        provider.refresh_voices()
    assert requested == 3


# --------------------------------------------------------------------------- OpenAI


def test_openai_chat_audio_synthesize_and_errors(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"audio": {"data": base64.b64encode(pcm).decode()}}}]},
        )

    provider = OpenAIProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    out = list(provider.synthesize("Привет", "alloy", __import__("threading").Event()))
    assert b"".join(out) == pcm
    assert seen["path"] == "/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-test-secret-123"
    body = seen["body"]
    assert body["model"] == "gpt-audio-1.5"
    assert body["modalities"] == ["text", "audio"]
    assert body["audio"] == {"voice": "alloy", "format": "pcm16"}
    assert body["messages"][-1] == {"role": "user", "content": "Привет"}
    assert provider.stats["spoken"] == 1

    empty = OpenAIProvider(
        tmp_path, make_transport(lambda request: httpx.Response(200, json={"choices": [{"message": {"content": "ой"}}]}))
    )
    empty.configure(enabled())
    with pytest.raises(ProviderError, match="без звука"):
        list(empty.synthesize("Привет", "alloy", __import__("threading").Event()))

    bad = OpenAIProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(401, json={"error": {"message": "bad key sk-test-secret-123"}})),
    )
    bad.configure(enabled())
    with pytest.raises(ProviderError) as excinfo:
        list(bad.synthesize("Привет", "alloy", __import__("threading").Event()))
    assert "401" in str(excinfo.value) and "sk-test-secret-123" not in str(excinfo.value)

    health_provider = OpenAIProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(200, json={"id": "gpt-audio-1.5"})),
    )
    health_provider.configure(enabled())
    assert health_provider.check_health(force=True)["ok"] is True


# --------------------------------------------------------------------------- Google


def test_google_synthesize_refresh_and_errors(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["key"] = request.headers.get("x-goog-api-key")
        if request.url.path == "/v1/text:synthesize":
            seen["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200, json={"audioContent": base64.b64encode(make_wav(pcm)).decode()}
            )
        if request.url.path == "/v1/voices":
            return httpx.Response(
                200, json={"voices": [{"name": "ru-RU-Wavenet-A"}, {"name": "ru-RU-Standard-B"}]}
            )
        return httpx.Response(404)

    provider = GoogleProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    out = list(provider.synthesize("Привет", "ru-RU-Wavenet-A", __import__("threading").Event()))
    assert b"".join(out) == pcm
    assert seen["key"] == "sk-test-secret-123"
    assert seen["body"]["audioConfig"] == {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000}
    assert seen["body"]["voice"] == {"languageCode": "ru-RU", "name": "ru-RU-Wavenet-A"}
    assert seen["body"]["input"] == {"text": "Привет"}
    assert provider.stats["spoken"] == 1

    refreshed = provider.refresh_voices()
    assert refreshed["ok"] and "2" in refreshed["message"]
    assert [v.voice_id for v in provider.catalog_voices()] == ["ru-RU-Standard-B", "ru-RU-Wavenet-A"] or {
        v.voice_id for v in provider.catalog_voices()
    } == {"ru-RU-Wavenet-A", "ru-RU-Standard-B"}
    assert provider.check_health(force=True)["ok"] is True

    denied = GoogleProvider(
        tmp_path, make_transport(lambda request: httpx.Response(403, json={"error": {"message": "API disabled sk-test-secret-123"}}))
    )
    denied.configure(enabled())
    with pytest.raises(ProviderError) as excinfo:
        list(denied.synthesize("Привет", "ru-RU-Wavenet-A", __import__("threading").Event()))
    message = str(excinfo.value)
    assert "403" in message and "Text-to-Speech API" in message and "sk-test-secret-123" not in message


def test_google_rejects_invalid_base64_characters(tmp_path: Path) -> None:
    encoded = base64.b64encode(make_wav(make_pcm(0.1))).decode()
    bad = encoded[:8] + "!" + encoded[8:]
    provider = GoogleProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(200, json={"audioContent": bad})),
    )
    provider.configure(enabled())
    with pytest.raises(ProviderError, match="base64"):
        list(provider.synthesize("Привет", "ru-RU-Wavenet-A", __import__("threading").Event()))
    assert provider.stats["failed"] == 1


# --------------------------------------------------------------------------- Azure


def test_azure_synthesize_refresh_and_region(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.url.host
        seen["path"] = request.url.path
        seen["key"] = request.headers.get("ocp-apim-subscription-key")
        seen["format"] = request.headers.get("x-microsoft-outputformat")
        if request.url.path == "/cognitiveservices/v1":
            seen["body"] = request.content.decode("utf-8")
            return httpx.Response(200, content=make_wav(pcm))
        if request.url.path == "/cognitiveservices/voices/list":
            return httpx.Response(
                200,
                json=[
                    {"ShortName": "ru-RU-SvetlanaNeural", "Locale": "ru-RU", "Gender": "Female"},
                    {"ShortName": "en-US-JennyNeural", "Locale": "en-US", "Gender": "Female"},
                ],
            )
        return httpx.Response(404)

    provider = AzureProvider(tmp_path, make_transport(handler))
    provider.configure(enabled(region="westeurope"))
    assert provider.is_configured() is True
    out = list(provider.synthesize("Привет <чат>", "ru-RU-SvetlanaNeural", __import__("threading").Event()))
    assert b"".join(out) == pcm
    assert seen["host"] == "westeurope.tts.speech.microsoft.com"
    assert seen["key"] == "sk-test-secret-123"
    assert seen["format"] == "riff-24khz-16bit-mono-pcm"
    assert 'xml:lang="ru-RU"' in seen["body"]
    assert "Привет &lt;чат&gt;" in seen["body"]

    refreshed = provider.refresh_voices()
    assert refreshed["ok"] and "1" in refreshed["message"]
    assert [v.voice_id for v in provider.catalog_voices()] == ["ru-RU-SvetlanaNeural"]
    assert provider.check_health(force=True)["ok"] is True

    no_region = AzureProvider(tmp_path, make_transport(handler))
    no_region.configure(enabled(region=""))
    assert no_region.is_configured() is False
    assert no_region.describe()["status"] == "needs_setup"
    with pytest.raises(ProviderError, match="регион"):
        list(no_region.synthesize("Привет", "ru-RU-SvetlanaNeural", __import__("threading").Event()))


def test_azure_ssml_escapes_quotes_and_strips_invalid_xml_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import xml.etree.ElementTree as ET

    from tts_app.tts.providers import CloudVoice

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode("utf-8")
        return httpx.Response(200, content=make_wav(make_pcm(0.2)))

    voice_id = 'ru"x-RU\'&'
    provider = AzureProvider(tmp_path, make_transport(handler))
    provider.configure(enabled(region="westeurope"))
    monkeypatch.setattr(provider, "catalog_voices", lambda: [CloudVoice(voice_id, "Test")])
    text = 'Привет <чат> "ок" \'да\'\x00\x08\x0b\x0c\x0e\x1f\t\n'
    out = b"".join(
        provider.synthesize(text, voice_id, __import__("threading").Event())
    )
    assert out
    body = seen["body"]
    for char in "\x00\x08\x0b\x0c\x0e\x1f":
        assert char not in body
    root = ET.fromstring(body)
    assert root.attrib["{http://www.w3.org/XML/1998/namespace}lang"] == voice_id
    voice_el = root.find("{http://www.w3.org/2001/10/synthesis}voice")
    assert voice_el is not None
    assert voice_el.attrib["name"] == voice_id
    assert voice_el.text == 'Привет <чат> "ок" \'да\'\t\n'


def test_azure_missing_region_uses_note_failure(tmp_path: Path) -> None:
    provider = AzureProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(200, content=make_wav(make_pcm(0.2)))),
    )
    provider.configure(enabled(region=""))
    with pytest.raises(ProviderError, match="регион"):
        list(provider.synthesize("Привет", "ru-RU-SvetlanaNeural", __import__("threading").Event()))
    assert provider.stats["failed"] == 1


# --------------------------------------------------------------------------- Yandex


def test_yandex_synthesize_resamples_and_health(tmp_path: Path) -> None:
    pcm48 = make_pcm(0.2, 48000)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            {
                "path": request.url.path,
                "auth": request.headers.get("authorization"),
                "form": dict(httpx.QueryParams(request.content.decode("utf-8"))),
            }
        )
        return httpx.Response(200, content=pcm48)

    provider = YandexProvider(tmp_path, make_transport(handler))
    provider.configure(enabled(folder_id="b1gtestfolder"))
    out = list(provider.synthesize("Привет", "alena", __import__("threading").Event()))
    pcm = b"".join(out)
    assert abs(pcm16_duration(pcm) - 0.2) < 0.01
    assert seen[0]["path"] == "/speech/v1/tts:synthesize"
    assert seen[0]["auth"] == "Api-Key sk-test-secret-123"
    assert seen[0]["form"]["voice"] == "alena"
    assert seen[0]["form"]["format"] == "lpcm"
    assert seen[0]["form"]["sampleRateHertz"] == "48000"
    assert seen[0]["form"]["folderId"] == "b1gtestfolder"
    assert seen[0]["form"]["lang"] == "ru-RU"
    assert provider.stats["spoken"] == 1

    health = provider.check_health(force=True)
    assert health["ok"] is True
    assert seen[-1]["form"]["text"] == "Проверка связи"

    bad = YandexProvider(
        tmp_path, make_transport(lambda request: httpx.Response(401, json={"message": "bad key sk-test-secret-123"}))
    )
    bad.configure(enabled())
    with pytest.raises(ProviderError) as excinfo:
        list(bad.synthesize("Привет", "alena", __import__("threading").Event()))
    assert "401" in str(excinfo.value) and "sk-test-secret-123" not in str(excinfo.value)


def test_yandex_resample_failure_uses_note_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_resample(*args, **kwargs):
        raise ValueError("odd lpcm")

    monkeypatch.setattr("tts_app.tts.providers.yandex.pcm16_resample", broken_resample)
    provider = YandexProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(200, content=b"\x01\x02\x03")),
    )
    provider.configure(enabled())
    with pytest.raises(ProviderError, match="LPCM"):
        list(provider.synthesize("Привет", "alena", __import__("threading").Event()))
    assert provider.stats["failed"] == 1


def test_yandex_health_empty_200_body_message(tmp_path: Path) -> None:
    provider = YandexProvider(
        tmp_path,
        make_transport(lambda request: httpx.Response(200, content=b"")),
    )
    provider.configure(enabled())
    health = provider.check_health(force=True)
    assert health["ok"] is False
    assert "пустой ответ" in health["message"]
    assert health["message"] != "Yandex SpeechKit ответил 200"


# --------------------------------------------------------------------------- Edge


def test_edge_refresh_and_mp3_decode_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import soundfile as sf

    pcm = make_pcm(0.2)

    class FakeCommunicate:
        def __init__(self, text: str, voice: str) -> None:
            self.text = text
            self.voice = voice

        async def stream(self):
            yield {"type": "audio", "data": make_wav(pcm, OUTPUT_RATE)}

    fake_edge = SimpleNamespace(Communicate=FakeCommunicate)
    provider = EdgeProvider(tmp_path)
    provider.configure(enabled())
    monkeypatch.setattr(
        provider,
        "_ensure_packages",
        lambda: (fake_edge, sf, np),
    )
    monkeypatch.setattr(
        provider,
        "_fetch_remote_voices",
        lambda: [
            {"ShortName": "ru-RU-TestNeural", "Locale": "ru-RU", "Gender": "Female"},
            {"ShortName": "en-US-JennyNeural", "Locale": "en-US", "Gender": "Female"},
        ],
    )
    result = provider.refresh_voices()
    assert result["ok"] and "1" in result["message"]
    assert provider.catalog_voices()[0].voice_id == "ru-RU-TestNeural"
    aliases = [alias for alias, _ in provider.catalog_entries()]
    assert aliases == ["edge_test"]

    out = list(provider.synthesize("Привет", "ru-RU-TestNeural", __import__("threading").Event()))
    decoded = b"".join(out)
    assert len(decoded) == len(pcm)
    assert abs(pcm16_duration(decoded) - 0.2) < 0.01
    assert provider.check_health(force=True)["ok"] is True


def test_edge_stream_aborts_when_audio_exceeds_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import soundfile as sf

    streams: list = []

    class FakeStream:
        def __init__(self) -> None:
            self.closed = False
            self.chunks = [
                {"type": "audio", "data": b"a" * 6},
                {"type": "audio", "data": b"b" * 6},
                {"type": "audio", "data": b"c" * 6},
            ]

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self.chunks:
                raise StopAsyncIteration
            return self.chunks.pop(0)

        async def aclose(self) -> None:
            self.closed = True

    class FakeCommunicate:
        def __init__(self, text: str, voice: str) -> None:
            pass

        def stream(self):
            stream = FakeStream()
            streams.append(stream)
            return stream

    fake_edge = SimpleNamespace(Communicate=FakeCommunicate)
    monkeypatch.setattr("tts_app.tts.providers.edge.MAX_AUDIO_BYTES", 10)
    provider = EdgeProvider(tmp_path)
    provider.configure(enabled())
    monkeypatch.setattr(provider, "_ensure_packages", lambda: (fake_edge, sf, np))
    with pytest.raises(ProviderError, match="слишком большой"):
        list(
            provider.synthesize(
                "Привет", "ru-RU-SvetlanaNeural", __import__("threading").Event()
            )
        )
    assert streams and streams[0].closed is True
    assert provider.stats["failed"] == 1


def test_edge_stream_checks_stop_event_each_chunk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import soundfile as sf

    stop = __import__("threading").Event()
    streams: list = []

    class FakeStream:
        def __init__(self) -> None:
            self.closed = False
            self.index = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.index >= 2:
                raise StopAsyncIteration
            self.index += 1
            if self.index == 2:
                stop.set()
            return {"type": "audio", "data": b"x" * 16}

        async def aclose(self) -> None:
            self.closed = True

    class FakeCommunicate:
        def __init__(self, text: str, voice: str) -> None:
            pass

        def stream(self):
            stream = FakeStream()
            streams.append(stream)
            return stream

    fake_edge = SimpleNamespace(Communicate=FakeCommunicate)
    provider = EdgeProvider(tmp_path)
    provider.configure(enabled())
    monkeypatch.setattr(provider, "_ensure_packages", lambda: (fake_edge, sf, np))
    assert list(provider.synthesize("Привет", "ru-RU-SvetlanaNeural", stop)) == []
    assert streams and streams[0].closed is True
    assert provider.stats == {"spoken": 0, "failed": 0}


# --------------------------------------------------------------------------- Local TTS server


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://127.0.0.1:8001", "http://127.0.0.1:8001"),
        ("http://localhost:8001/v1/", "http://localhost:8001"),
        ("http://[::1]:8001/v1/audio/speech", "http://[::1]:8001"),
        ("https://tts.example.com/base/v1", "https://tts.example.com/base"),
        ("https://tts.example.com/", "https://tts.example.com"),
        ("  http://127.0.0.1:8001/prefix/  ", "http://127.0.0.1:8001/prefix"),
    ],
)
def test_local_tts_url_normalization(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "ftp://localhost:8001",
        "http://example.com:8001",
        "http://192.168.1.5:8001",
        "https://user:pass@example.com",
        "https://example.com?x=1",
        "https://example.com#x",
        "http://127.0.0.1:notaport",
        "http://127.0.0.1:8001/a b",
        "https://",
    ],
)
def test_local_tts_url_policy_rejects_unsafe_values(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_base_url(raw)


def test_local_tts_synthesize_request_and_health(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "demo-model"}]})
        if request.url.path == "/v1/audio/speech":
            return httpx.Response(200, content=make_wav(pcm))
        return httpx.Response(404, json={"error": {"message": "not found sk-test-secret-123"}})

    provider = LocalTtsProvider(tmp_path, make_transport(handler))
    provider.configure(
        ProviderSettings(
            enabled=True,
            base_url="http://127.0.0.1:8001/v1/",
            model="demo-model",
            voice="ru_voice",
            api_key="sk-test-secret-123",
        )
    )
    assert provider.is_configured() is True
    desc = provider.describe()
    assert desc["experimental"] is True
    assert desc["needs_base_url"] is True
    assert desc["key_optional"] is True
    assert desc["base_url"] == "http://127.0.0.1:8001/v1/"
    assert [voice.voice_id for voice in provider.catalog_voices()] == ["ru_voice"]

    out = b"".join(provider.synthesize("Привет", "ru_voice", __import__("threading").Event()))
    assert abs(pcm16_duration(out) - 0.2) < 0.01
    request = seen[-1]
    assert str(request.url) == "http://127.0.0.1:8001/v1/audio/speech"
    assert request.headers["authorization"] == "Bearer sk-test-secret-123"
    assert json.loads(request.content) == {
        "model": "demo-model",
        "input": "Привет",
        "voice": "ru_voice",
        "response_format": "wav",
    }

    health = provider.check_health(force=True)
    assert health["ok"] is True
    assert str(seen[-1].url) == "http://127.0.0.1:8001/v1/models"
    assert seen[-1].headers["authorization"] == "Bearer sk-test-secret-123"
    assert provider.stats["spoken"] == 1


def test_local_tts_optional_key_and_errors(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=make_wav(pcm))

    no_key = LocalTtsProvider(tmp_path, make_transport(ok_handler))
    no_key.configure(
        ProviderSettings(enabled=True, base_url="http://localhost:8001", model="m", voice="v")
    )
    out = b"".join(no_key.synthesize("Привет", "v", __import__("threading").Event()))
    assert out
    assert "authorization" not in seen[-1].headers

    bad_key = LocalTtsProvider(
        tmp_path,
        make_transport(
            lambda request: httpx.Response(401, json={"error": {"message": "bad key sk-secret-123"}})
        ),
    )
    bad_key.configure(
        ProviderSettings(
            enabled=True,
            base_url="https://tts.example.com",
            model="m",
            voice="v",
            api_key="sk-secret-123",
        )
    )
    with pytest.raises(ProviderError) as excinfo:
        list(bad_key.synthesize("Привет", "v", __import__("threading").Event()))
    message = str(excinfo.value)
    assert "401" in message and "sk-secret-123" not in message
    assert bad_key.stats["failed"] == 1

    broken = LocalTtsProvider(
        tmp_path, make_transport(lambda request: httpx.Response(200, content=b"not an audio file"))
    )
    broken.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="m", voice="v")
    )
    with pytest.raises(ProviderError, match="аудио"):
        list(broken.synthesize("Привет", "v", __import__("threading").Event()))
    assert broken.stats["failed"] == 1


def test_local_tts_strips_emojis_and_collapses_spaces(tmp_path: Path) -> None:
    pcm = make_pcm(0.2)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=make_wav(pcm))

    provider = LocalTtsProvider(tmp_path, make_transport(handler))
    provider.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="demo", voice="v")
    )
    text = "  Привет 👋😄\t  мир! 👨‍👩‍👧 1️⃣ ❤️  "
    out = b"".join(provider.synthesize(text, "v", __import__("threading").Event()))
    assert out
    assert json.loads(seen[-1].content)["input"] == "Привет мир!"
    assert provider.stats["spoken"] == 1


@pytest.mark.parametrize("text", ["👋😄", "  \n\t ", "👨‍👩‍👧 1️⃣ ❤️"])
def test_local_tts_emoji_only_skips_without_request_or_failure(
    tmp_path: Path, text: str
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise AssertionError("HTTP-запрос не должен отправляться")

    provider = LocalTtsProvider(tmp_path, make_transport(handler))
    provider.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="demo", voice="v")
    )
    assert list(provider.synthesize(text, "v", __import__("threading").Event())) == []
    assert seen == []
    assert provider.stats == {"spoken": 0, "failed": 0}
    assert provider.failures == []


def test_local_tts_decodes_mp3_response(tmp_path: Path) -> None:
    import soundfile as sf

    samples = (np.sin(2 * np.pi * 440 * np.arange(int(OUTPUT_RATE * 0.2)) / OUTPUT_RATE) * 0.2).astype(
        "float32"
    )
    buffer = io.BytesIO()
    sf.write(buffer, samples, OUTPUT_RATE, format="MP3")
    provider = LocalTtsProvider(
        tmp_path, make_transport(lambda request: httpx.Response(200, content=buffer.getvalue()))
    )
    provider.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="m", voice="v")
    )
    out = b"".join(provider.synthesize("Привет", "v", __import__("threading").Event()))
    assert abs(pcm16_duration(out) - 0.2) < 0.05


def test_local_tts_does_not_follow_redirects(tmp_path: Path) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8001/redirected"})
        return httpx.Response(200, content=make_wav(make_pcm(0.2)))

    provider = LocalTtsProvider(tmp_path, make_transport(handler))
    provider.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="m", voice="v")
    )
    with pytest.raises(ProviderError, match="302"):
        list(provider.synthesize("Привет", "v", __import__("threading").Event()))
    assert seen == ["http://127.0.0.1:8001/v1/audio/speech"]


def test_local_tts_download_and_decoded_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def too_large_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-length": str(MAX_AUDIO_BYTES + 1)},
            content=b"",
        )

    oversized = LocalTtsProvider(tmp_path, make_transport(too_large_handler))
    oversized.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="m", voice="v")
    )
    with pytest.raises(ProviderError, match="слишком большой"):
        list(oversized.synthesize("Привет", "v", __import__("threading").Event()))

    pcm = make_pcm(0.2)
    provider = LocalTtsProvider(
        tmp_path, make_transport(lambda request: httpx.Response(200, content=make_wav(pcm)))
    )
    provider.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="m", voice="v")
    )
    monkeypatch.setattr("tts_app.tts.providers.local_tts.MAX_DECODED_PCM_BYTES", 4000)
    with pytest.raises(ProviderError, match="слишком большое"):
        list(provider.synthesize("Привет", "v", __import__("threading").Event()))


def test_local_tts_validation_and_config_problem(tmp_path: Path) -> None:
    provider = LocalTtsProvider(tmp_path)
    assert provider.is_configured() is False
    assert provider.credentials_problem() == "не задан адрес сервера"

    provider.configure(
        ProviderSettings(
            enabled=True,
            base_url="http://example.com:8001",
            model="m",
            voice="v",
        )
    )
    assert provider.is_configured() is False
    assert "только https://" in (provider.credentials_problem() or "")
    assert provider.describe()["status"] == "needs_setup"
    with pytest.raises(ProviderError):
        list(provider.synthesize("Привет", "v", __import__("threading").Event()))

    with pytest.raises(ValueError):
        provider.validate_patch({"base_url": "http://example.com:8001"})
    with pytest.raises(ValueError):
        provider.validate_patch({"base_url": "https://example.com", "voice": "x" * 201})
    provider.validate_patch({"base_url": "https://example.com/v1", "model": "m", "voice": "v"})
    provider.validate_patch({"base_url": ""})

    missing = LocalTtsProvider(tmp_path)
    missing.configure(ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", model="m"))
    assert missing.credentials_problem() == "не задан голос"
    missing.configure(
        ProviderSettings(enabled=True, base_url="http://127.0.0.1:8001", voice="v")
    )
    assert missing.credentials_problem() == "не задана модель"


def test_registry_includes_local_tts_voice_when_configured(tmp_path: Path) -> None:
    pcm = make_pcm(0.1)
    registry = VoiceRegistry(
        tmp_path / "models",
        data_dir=tmp_path,
        transport=make_transport(lambda request: httpx.Response(200, content=make_wav(pcm))),
    )
    assert "local_tts_ru_voice" not in registry.catalog()
    settings = CloudTtsSettings.model_validate(
        {
            "providers": {
                "local_tts": {
                    "enabled": True,
                    "base_url": "http://127.0.0.1:8001",
                    "model": "demo",
                    "voice": "ru_voice",
                }
            }
        }
    )
    registry.configure_cloud(settings)
    info = registry.resolve("local_tts_ru_voice")
    assert info is not None
    assert info.engine == "local_tts" and info.voice_id == "ru_voice"
    assert registry.is_cloud_alias("local_tts_ru_voice") is True
    out = registry.synthesize_pcm("local_tts_ru_voice", "Привет")
    assert out and abs(pcm16_duration(out) - 0.1) < 0.01


def test_registry_configure_cloud_holds_lock_during_reconfigure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path)
    provider = registry.get_provider("local_tts")
    started = threading.Event()
    release = threading.Event()
    original_configure = provider.configure

    def slow_configure(settings):
        started.set()
        assert release.wait(2.0)
        original_configure(settings)

    monkeypatch.setattr(provider, "configure", slow_configure)
    settings = CloudTtsSettings.model_validate(
        {
            "providers": {
                "local_tts": {
                    "enabled": True,
                    "base_url": "http://127.0.0.1:8001",
                    "model": "demo",
                    "voice": "ru_voice",
                }
            }
        }
    )
    worker = threading.Thread(target=lambda: registry.configure_cloud(settings))
    worker.start()
    assert started.wait(2.0)
    lock_free = registry._lock.acquire(blocking=False)
    if lock_free:
        registry._lock.release()
    release.set()
    worker.join(2.0)
    assert not worker.is_alive()
    assert lock_free is False
    assert registry.resolve("local_tts_ru_voice") is not None


def test_cloud_store_persists_local_tts_fields(tmp_path: Path) -> None:
    path = tmp_path / "cloud_tts.json"
    store = CloudTtsStore(path)
    store.update_provider(
        "local_tts",
        {
            "enabled": True,
            "base_url": "https://tts.example.com",
            "model": "demo-model",
            "voice": "ru_voice",
            "api_key": "sk-test-secret-123",
        },
    )
    raw = path.read_text(encoding="utf-8")
    assert "sk-test-secret-123" not in raw
    settings = CloudTtsStore(path).get().providers["local_tts"]
    assert settings.base_url == "https://tts.example.com"
    assert settings.model == "demo-model"
    assert settings.voice == "ru_voice"
    assert settings.api_key == "sk-test-secret-123"


# --------------------------------------------------------------------------- Registry


def test_registry_includes_cloud_voices_only_when_configured(tmp_path: Path) -> None:
    fish = FishProvider(tmp_path)
    fish.configure(ProviderSettings())
    fish.add_voice("Вася", FISH_ID)

    pcm = make_pcm(0.15)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=pcm)

    disabled = CloudTtsSettings()
    registry = VoiceRegistry(tmp_path / "models", data_dir=tmp_path, transport=make_transport(handler), provider_settings=disabled)
    assert "fish_vasya" not in registry.catalog()

    settings = CloudTtsSettings.model_validate(
        {"providers": {"fish": {"enabled": True, "api_key": "sk-test-secret-123"}}}
    )
    registry.configure_cloud(settings)
    info = registry.resolve("fish_vasya")
    assert info is not None
    assert info.engine == "fish" and info.voice_id == FISH_ID
    assert registry.resolve("fish_vasya").label.startswith("Fish Audio")
    listed = registry.catalog_list()
    assert any(item["alias"] == "fish_vasya" for item in listed)
    assert registry.is_cloud_alias("fish_vasya") is True
    assert registry.is_cloud_alias("natasha") is False

    long_text = "Съешь же ещё этих мягких французских булок, да выпей чаю."
    out = registry.synthesize_pcm("fish_vasya", long_text)
    assert out and out != pcm  # ленивая автокалибровка на длинной фразе + авто-чистка
    fish_provider = registry.get_provider("fish")
    assert fish_provider.latency_stats["last_ms"] > 0
    assert fish_provider.latency_stats["avg_ms"] > 0
    described = registry.provider_describe("fish")
    assert described["latency"]["last_ms"] > 0
    assert described["library"][0]["auto"] is not None


# --------------------------------------------------------------------------- Service / API


def _cloud_service(tmp_path: Path, handler, *, fallback: bool = True):
    from tts_app.config import Config, ConfigStore
    from tts_app.events import EventBus
    from tts_app.service import TTSService

    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            default_voice="natasha",
            audio={"output": "overlay", "device": None},
        )
    )
    FishProvider(tmp_path).add_voice("Вася", FISH_ID)
    cloud_store = CloudTtsStore(tmp_path / "cloud_tts.json")
    cloud_store.update_provider("fish", {"enabled": True, "api_key": "sk-test-secret-123"})
    cloud_store.update_fallback({"fallback_to_local": fallback, "fallback_voice": "natasha"})
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        data_dir=tmp_path,
        http_transport=make_transport(handler),
        cloud_store=cloud_store,
    )
    return svc


def _chat_event(text: str, message_id: str) -> dict:
    return {
        "message_id": message_id,
        "chatter_user_login": "testchan",
        "chatter_user_name": "TestChan",
        "message": {"text": text, "fragments": []},
        "badges": [{"set_id": "broadcaster", "id": "1", "info": ""}],
    }


def test_service_skips_emoji_only_local_tts_without_fallback(tmp_path: Path) -> None:
    from tts_app.config import Config, ConfigStore
    from tts_app.events import EventBus
    from tts_app.service import TTSService

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=make_wav(make_pcm(0.2)))

    store = ConfigStore(tmp_path / "config.json")
    store.save(
        Config(
            auto_start=False,
            channel="testchan",
            default_voice="natasha",
            audio={"output": "overlay", "device": None},
        )
    )
    cloud_store = CloudTtsStore(tmp_path / "cloud_tts.json")
    cloud_store.update_provider(
        "local_tts",
        {
            "enabled": True,
            "base_url": "http://127.0.0.1:8001",
            "model": "demo",
            "voice": "ru_voice",
        },
    )
    cloud_store.update_fallback({"fallback_to_local": True, "fallback_voice": "natasha"})
    svc = TTSService(
        config_path=tmp_path / "config.json",
        db_path=tmp_path / "tts.db",
        tokens_path=tmp_path / "tokens.json",
        logs_dir=tmp_path / "logs",
        legacy_users_path=tmp_path / "missing.json",
        bus=EventBus(),
        data_dir=tmp_path,
        http_transport=make_transport(handler),
        cloud_store=cloud_store,
    )

    async def scenario() -> None:
        await svc.startup()
        try:
            svc.handle_chat_event(_chat_event("!tts local_tts_ru_voice 👋😄", "msg-emoji-only"))
            deadline = time.time() + 10.0
            job = None
            while time.time() < deadline:
                job = next(
                    (j for j in svc.jobs_snapshot() if j["id"] == "msg-emoji-only"), None
                )
                if job and job["status"] == "skipped":
                    break
                time.sleep(0.05)
            assert job is not None and job["status"] == "skipped", job
            assert job.get("skip_reason") == "Синтез не дал звука"
            assert not job.get("fallback_from")
            assert not job.get("fallback_voice")
            assert svc.stats["errors"] == 0
            assert seen == []
            provider = svc.registry.get_provider("local_tts")
            assert provider.stats == {"spoken": 0, "failed": 0}
        finally:
            await svc.shutdown()

    asyncio.run(scenario())


@requires_models
def test_service_falls_back_to_local_when_cloud_fails(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "fish exploded"})

    svc = _cloud_service(tmp_path, handler)

    async def scenario() -> None:
        await svc.startup()
        try:
            svc.handle_chat_event(_chat_event("!tts fish_vasya привет", "msg-cloud-1"))
            deadline = time.time() + 20.0
            job = None
            while time.time() < deadline:
                job = next((j for j in svc.jobs_snapshot() if j["id"] == "msg-cloud-1"), None)
                if job and job["status"] == "playing":
                    break
                time.sleep(0.05)
            assert job is not None and job["status"] == "playing", job
            assert job.get("fallback_from") == "fish_vasya"
            assert job.get("fallback_voice") == "natasha"
            assert "fish exploded" in (job.get("fallback_error") or "")
            wav = svc.get_overlay_audio("msg-cloud-1")
            assert wav is not None and wav[:4] == b"RIFF"
            assert pcm16_duration(wav[44:]) > 0.2
            svc.overlay_played("msg-cloud-1")
            logs = [item["message"] for item in svc.ring_log.snapshot(200)]
            assert any("говорю локальным natasha" in line for line in logs)
            assert svc.stats["errors"] == 0
        finally:
            await svc.shutdown()

    asyncio.run(scenario())


def test_fish_unavailable_voice_hidden_but_kept_and_revived_by_calibration(tmp_path: Path) -> None:
    state = {"missing": True}
    pcm = make_pcm(0.2)

    def handler(request: httpx.Request) -> httpx.Response:
        if state["missing"]:
            return httpx.Response(400, json={"message": "Reference not found"})
        return httpx.Response(200, content=pcm)

    provider = FishProvider(tmp_path, make_transport(handler))
    provider.configure(enabled())
    provider.add_voice("Вася", FISH_ID)
    assert len(provider.catalog_entries()) == 1

    with pytest.raises(VoiceUnavailableError):
        list(provider.synthesize("Привет", FISH_ID, __import__("threading").Event()))

    # Голос не удалён из библиотеки, но скрыт из каталога и помечен недоступным.
    assert provider.catalog_entries() == []
    entry = provider.describe()["library"][0]
    assert entry["unavailable"] is True
    assert "Reference not found" in entry["unavailable_reason"]
    assert entry["alias"] == "fish_vasya"

    # После перезапуска флаг сохраняется.
    reloaded = FishProvider(tmp_path, make_transport(handler))
    reloaded.configure(enabled())
    assert reloaded.catalog_entries() == []
    assert reloaded.describe()["library"][0]["unavailable"] is True

    # Успешная калибровка возвращает голос в каталог.
    state["missing"] = False
    revived = reloaded.calibrate_voice("fish_vasya")
    assert revived["unavailable"] is False
    assert revived["unavailable_reason"] == ""
    assert len(reloaded.catalog_entries()) == 1


@requires_models
def test_service_revoices_unavailable_voice_even_with_fallback_disabled(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "Reference not found"})

    svc = _cloud_service(tmp_path, handler, fallback=False)

    async def scenario() -> None:
        await svc.startup()
        try:
            svc.handle_chat_event(_chat_event("!tts fish_vasya привет", "msg-unavailable-1"))
            deadline = time.time() + 20.0
            job = None
            while time.time() < deadline:
                job = next((j for j in svc.jobs_snapshot() if j["id"] == "msg-unavailable-1"), None)
                if job and job["status"] == "playing":
                    break
                time.sleep(0.05)
            assert job is not None and job["status"] == "playing", job
            assert job.get("fallback_from") == "fish_vasya"
            assert job.get("fallback_voice")
            assert "Reference not found" in (job.get("fallback_error") or "")
            wav = svc.get_overlay_audio("msg-unavailable-1")
            assert wav is not None and wav[:4] == b"RIFF"
            # Голос скрыт из доступного каталога и случайного выбора, но остался в библиотеке.
            assert "fish_vasya" not in svc.registry.available_aliases()
            library = svc.registry.get_provider("fish").describe()["library"]
            assert any(item["alias"] == "fish_vasya" and item["unavailable"] for item in library)
            logs = [item["message"] for item in svc.ring_log.snapshot(200)]
            assert any("недоступен" in line and "переозвучиваю" in line for line in logs)
            svc.overlay_played("msg-unavailable-1")
        finally:
            await svc.shutdown()

    asyncio.run(scenario())


def test_service_reports_error_when_fallback_disabled(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"message": "fish exploded"})

    svc = _cloud_service(tmp_path, handler, fallback=False)

    async def scenario() -> None:
        await svc.startup()
        try:
            svc.handle_chat_event(_chat_event("!tts fish_vasya привет", "msg-cloud-2"))
            deadline = time.time() + 10.0
            job = None
            while time.time() < deadline:
                job = next((j for j in svc.jobs_snapshot() if j["id"] == "msg-cloud-2"), None)
                if job and job["status"] == "error":
                    break
                time.sleep(0.05)
            assert job is not None and job["status"] == "error", job
            assert "fish exploded" in (job.get("error") or "")
            assert not job.get("fallback_from")
            assert svc.stats["errors"] == 1
        finally:
            await svc.shutdown()

    asyncio.run(scenario())


@requires_models
def test_server_provider_endpoints(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from tts_app.server import create_app

    pcm = make_pcm(0.2)
    state = {"fail": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if state["fail"]:
            return httpx.Response(500, json={"message": "upstream down"})
        if request.url.path == "/wallet/self/api-credit":
            return httpx.Response(200, json={"credit": 1.0, "has_free_credit": True})
        if request.url.path == "/v1/tts":
            return httpx.Response(200, content=pcm)
        if request.url.path == "/model":
            return httpx.Response(200, json={"items": [{"type": "tts", "_id": "abcdefabcdefabcdefabcdefabcdefab", "title": "Свой"}]})
        return httpx.Response(404)

    svc = _cloud_service(tmp_path, handler)

    with TestClient(create_app(svc), headers={"X-TTS-Token": svc.api_token}) as client:
        snapshot = client.get("/api/tts/providers").json()
        ids = [item["id"] for item in snapshot["providers"]]
        assert ids == [
            "fish",
            "elevenlabs",
            "openai",
            "google",
            "azure",
            "edge",
            "yandex",
            "local_tts",
        ]
        fish = next(item for item in snapshot["providers"] if item["id"] == "fish")
        assert fish["configured"] is True and fish["has_key"] is True
        assert "sk-test-secret-123" not in json.dumps(snapshot, ensure_ascii=False)
        assert "api_key" not in json.dumps(snapshot)
        assert snapshot["fallback"]["voice"] == "natasha"
        assert any(v["alias"] == "natasha" for v in snapshot["local_voices"])

        # /api/config не содержит облачных ключей
        cfg = client.get("/api/config").json()
        assert "sk-test-secret-123" not in json.dumps(cfg, ensure_ascii=False)

        patched = client.patch("/api/tts/providers/fish", json={"model": "s3-pro", "enabled": True})
        assert patched.status_code == 200, patched.text
        body = patched.json()
        assert body["model"] == "s3-pro"
        assert "sk-test-secret-123" not in patched.text
        assert "api_key" not in patched.text

        bad_model = client.patch("/api/tts/providers/fish", json={"model": "nope"})
        assert bad_model.status_code == 422
        bad_key = client.patch("/api/tts/providers/fish", json={"api_key": "ключ с пробелом"})
        assert bad_key.status_code == 422
        assert "ключ с пробелом" not in bad_key.text
        unknown = client.patch("/api/tts/providers/nope", json={"enabled": True})
        assert unknown.status_code == 404

        local_tts = client.patch(
            "/api/tts/providers/local_tts",
            json={
                "enabled": True,
                "base_url": "http://127.0.0.1:8001/v1",
                "model": "demo-model",
                "voice": "ru_voice",
            },
        )
        assert local_tts.status_code == 200, local_tts.text
        local_body = local_tts.json()
        assert local_body["experimental"] is True
        assert local_body["configured"] is True
        assert local_body["base_url"] == "http://127.0.0.1:8001/v1"
        assert local_body["voice"] == "ru_voice"
        assert any(item["alias"] == "local_tts_ru_voice" for item in local_body["voices"])
        bad_local = client.patch(
            "/api/tts/providers/local_tts", json={"base_url": "http://example.com:8001"}
        )
        assert bad_local.status_code == 422
        assert "https://" in bad_local.json()["detail"]

        checked = client.post("/api/tts/providers/fish/check")
        assert checked.status_code == 200
        assert checked.json()["health"]["ok"] is True
        assert checked.json()["health"]["credit"] == 1.0

        refreshed = client.post("/api/tts/providers/fish/refresh-voices")
        assert refreshed.status_code == 200
        assert refreshed.json()["message"]
        lib_aliases = {item["alias"] for item in refreshed.json()["library"]}
        assert {"fish_vasya", "fish_svoy"}.issubset(lib_aliases)

        added = client.post(
            "/api/tts/providers/fish/voices",
            json={"name": "Новый Голос", "voice_id": "1234567890abcdef1234567890abcdef"},
        )
        assert added.status_code == 200
        added_entry = next(item for item in added.json()["library"] if item["alias"] == "fish_novyy_golos")
        assert added_entry["auto"] is not None  # калибровка выполняется сразу при добавлении
        calibrated = client.post("/api/tts/providers/fish/voices/fish_novyy_golos/calibrate")
        assert calibrated.status_code == 200
        assert client.post("/api/tts/providers/fish/voices/missing/calibrate").status_code == 404
        dup = client.post(
            "/api/tts/providers/fish/voices",
            json={"name": "Дубль", "voice_id": "1234567890abcdef1234567890abcdef"},
        )
        assert dup.status_code == 400

        voices = client.get("/api/voices").json()["voices"]
        assert any(v["alias"] == "fish_novyy_golos" for v in voices)

        test_ok = client.post("/api/voices/test", json={"voice": "fish_novyy_golos", "text": "Привет"})
        assert test_ok.status_code == 200
        assert test_ok.content[:4] == b"RIFF"

        state["fail"] = True
        test_fail = client.post("/api/voices/test", json={"voice": "fish_novyy_golos", "text": "Привет"})
        assert test_fail.status_code == 502
        assert "upstream down" in test_fail.json()["detail"]
        state["fail"] = False

        settings = client.patch(
            "/api/tts/providers/fish/voices/fish_novyy_golos",
            json={"speed": 1.25, "volume": -2, "latency": "low"},
        )
        assert settings.status_code == 200
        entry = next(item for item in settings.json()["library"] if item["alias"] == "fish_novyy_golos")
        assert entry["settings"] == {"speed": 1.25, "volume": -2.0, "latency": "low"}
        bad_settings = client.patch("/api/tts/providers/fish/voices/fish_novyy_golos", json={"speed": 9})
        assert bad_settings.status_code == 400

        removed = client.delete("/api/tts/providers/fish/voices/fish_novyy_golos")
        assert removed.status_code == 200
        assert all(item["alias"] != "fish_novyy_golos" for item in removed.json()["library"])
        voices_after = client.get("/api/voices").json()["voices"]
        assert all(v["alias"] != "fish_novyy_golos" for v in voices_after)
        missing = client.delete("/api/tts/providers/fish/voices/fish_novyy_golos")
        assert missing.status_code == 404

        fb = client.patch("/api/tts/fallback", json={"to_local": False, "voice": "irina"})
        assert fb.status_code == 200 and fb.json() == {"to_local": False, "voice": "irina"}
        bad_fb = client.patch("/api/tts/fallback", json={"voice": "fish_vasya"})
        assert bad_fb.status_code == 400
