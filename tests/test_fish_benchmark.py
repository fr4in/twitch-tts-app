from __future__ import annotations

import json
import random
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import numpy as np
import pytest

from tools import fish_benchmark as bench
from tts_app.tts.audio_utils import OUTPUT_RATE, pcm16_to_wav, wav_to_pcm16
from tts_app.tts.providers import CloudTtsStore, FishProvider, ProviderSettings

VOICE_IDS = [f"{index:032x}" for index in range(1, 8)]


def make_pcm(seconds: float = 0.25, freq: float = 330.0) -> bytes:
    t = np.linspace(0, seconds, int(OUTPUT_RATE * seconds), endpoint=False)
    samples = (np.sin(2 * np.pi * freq * t) * 0.35 * 32767).astype("<i2")
    return samples.tobytes()


def make_provider(tmp_path: Path, count: int, handler) -> FishProvider:
    provider = FishProvider(tmp_path / "data", httpx.MockTransport(handler))
    provider.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    for index in range(count):
        provider.add_voice(f"Голос {index + 1}", VOICE_IDS[index])
    return provider


def echo_library(provider: FishProvider) -> list[dict]:
    return provider.describe()["library"]


def test_select_voices_skips_unavailable_and_applies_limit() -> None:
    library = [
        {"alias": "a", "name": "A", "settings": {}, "unavailable": False},
        {"alias": "b", "name": "B", "settings": {}, "unavailable": True, "unavailable_reason": "нет"},
        {"alias": "c", "name": "C", "settings": {}, "unavailable": False},
        {"alias": "d", "name": "D", "settings": {}, "unavailable": False},
    ]
    selected, skipped, unknown = bench.select_voices(library, ["a,b,zzz"], limit=1)
    assert [item["alias"] for item in selected] == ["a"]
    assert [item["alias"] for item in skipped] == ["b"]
    assert unknown == ["zzz"]

    selected, skipped, unknown = bench.select_voices(library, None, limit=2)
    assert [item["alias"] for item in selected] == ["a", "c"]
    assert [item["alias"] for item in skipped] == ["b"]
    assert unknown == []


def test_pacing_schedule_and_expected_pauses() -> None:
    pacing = bench.Pacing(gap_min=3.0, gap_max=4.0, breath_every=2, breath_sec=20.0)
    rng = random.Random(1)
    first = pacing.pause_after(1, has_more=True, rng=rng)
    assert 3.0 <= first <= 4.0
    assert pacing.pause_after(2, has_more=True, rng=rng) == 20.0
    assert pacing.pause_after(4, has_more=True, rng=rng) == 20.0
    assert pacing.pause_after(1, has_more=False, rng=rng) == 0.0
    assert bench.expected_pauses(4, pacing) == pytest.approx(3.5 * 2 + 20.0)
    assert bench.expected_pauses(1, pacing) == 0.0


def test_generate_items_paces_caches_and_writes_page(tmp_path: Path) -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        return httpx.Response(200, content=make_pcm())

    provider = make_provider(tmp_path, 3, handler)
    out_dir = tmp_path / "bench"
    voices = echo_library(provider)
    phrases = [bench.PHRASES["p1"]]
    items = bench.build_items(voices, phrases, out_dir)
    sleeps: list[float] = []
    pacing = bench.Pacing(gap_min=1.0, gap_max=1.0, breath_every=10, breath_sec=20.0)

    result = bench.generate_items(
        provider,
        items,
        {"enabled": False, "preset": "level"},
        pacing,
        sleep=sleeps.append,
        rng=random.Random(1),
        echo=lambda _line: None,
    )
    assert result.generated == 3 and result.cached == 0 and result.failed == 0
    assert result.requests == 3
    assert sleeps == [1.0, 1.0]
    assert len(calls) == 3
    assert all(call["text"] == phrases[0].text for call in calls)
    for item in items:
        assert item.cached
        raw_pcm = wav_to_pcm16(item.raw_path.read_bytes())
        app_pcm = wav_to_pcm16(item.app_path.read_bytes())
        assert raw_pcm and app_pcm
        assert raw_pcm != app_pcm  # авто-чистка и нормализация меняют сырой звук

    # Повторный запуск берёт всё из кэша и не трогает API.
    second = bench.generate_items(
        provider,
        items,
        {"enabled": True, "preset": "clean"},
        pacing,
        sleep=sleeps.append,
        echo=lambda _line: None,
    )
    assert second.generated == 0 and second.cached == 3 and second.requests == 0
    assert len(calls) == 3

    # --force перегенерирует.
    sleeps.clear()
    forced = bench.generate_items(
        provider,
        items,
        {"enabled": False, "preset": "level"},
        pacing,
        force=True,
        sleep=sleeps.append,
        echo=lambda _line: None,
    )
    assert forced.generated == 3 and forced.requests == 3 and len(calls) == 6

    payload = bench.collect_page_voices(voices, phrases, out_dir)
    assert len(payload) == 3
    page_path = bench.write_page(out_dir, payload, {"enabled": False, "preset": "level"})
    html = page_path.read_text(encoding="utf-8")
    assert "Сырой Fish" in html and "В приложении" in html
    marker = "window.__BENCH__ = "
    start = html.index(marker) + len(marker)
    end = html.index(";</script>", start)
    data = json.loads(html[start:end])
    assert len(data["voices"]) == 3
    assert data["voices"][0]["phrases"][0]["app"].startswith("app/")
    assert (out_dir / "feedback.json").is_file()


def test_generate_items_breath_pause_between_requests(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=make_pcm())

    provider = make_provider(tmp_path, 4, handler)
    out_dir = tmp_path / "bench"
    items = bench.build_items(echo_library(provider), [bench.PHRASES["p1"]], out_dir)
    sleeps: list[float] = []
    pacing = bench.Pacing(gap_min=1.0, gap_max=1.0, breath_every=2, breath_sec=20.0)
    result = bench.generate_items(
        provider,
        items,
        {"enabled": False, "preset": "level"},
        pacing,
        sleep=sleeps.append,
        echo=lambda _line: None,
    )
    assert result.generated == 4
    assert sleeps == [1.0, 20.0, 1.0]


def test_generate_items_retries_429_once_with_retry_after(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, json={"message": "too many requests"}, headers={"Retry-After": "7"})
        return httpx.Response(200, content=make_pcm())

    provider = make_provider(tmp_path, 2, handler)
    items = bench.build_items(echo_library(provider), [bench.PHRASES["p1"]], tmp_path / "bench")
    sleeps: list[float] = []
    pacing = bench.Pacing(gap_min=0.0, gap_max=0.0, breath_every=0, breath_sec=0.0)
    result = bench.generate_items(
        provider,
        items,
        {"enabled": False, "preset": "level"},
        pacing,
        sleep=sleeps.append,
        echo=lambda _line: None,
    )
    assert result.generated == 2 and result.failed == 0 and result.aborted is None
    assert result.requests == 3
    assert calls == 3
    assert sleeps == [7.0]


def test_generate_items_aborts_on_402_without_retry(tmp_path: Path) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(402, json={"message": "no credit"})

    provider = make_provider(tmp_path, 2, handler)
    items = bench.build_items(echo_library(provider), [bench.PHRASES["p1"]], tmp_path / "bench")
    sleeps: list[float] = []
    result = bench.generate_items(
        provider,
        items,
        {"enabled": False, "preset": "level"},
        bench.Pacing(0.0, 0.0, 0, 0.0),
        sleep=sleeps.append,
        echo=lambda _line: None,
    )
    assert result.generated == 0 and result.failed == 1
    assert result.aborted and "402" in result.aborted
    assert result.requests == 1 and calls == 1 and sleeps == []


def test_generate_items_skips_voice_that_became_unavailable(tmp_path: Path) -> None:
    dead_id = VOICE_IDS[0]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body.get("reference_id") == dead_id:
            return httpx.Response(400, json={"message": "Reference not found"})
        return httpx.Response(200, content=make_pcm())

    provider = make_provider(tmp_path, 2, handler)
    voices = echo_library(provider)
    dead_alias = voices[0]["alias"]
    items = bench.build_items(voices, [bench.PHRASES["p1"]], tmp_path / "bench")
    result = bench.generate_items(
        provider,
        items,
        {"enabled": False, "preset": "level"},
        bench.Pacing(0.0, 0.0, 0, 0.0),
        sleep=lambda _seconds: None,
        echo=lambda _line: None,
    )
    assert result.generated == 1 and result.failed == 1
    assert result.unavailable == [dead_alias]
    assert result.aborted is None
    library = echo_library(provider)
    assert library[0]["unavailable"] is True
    assert library[1]["unavailable"] is False


def test_feedback_update_validation_and_clearing() -> None:
    items: dict = {}
    valid = {"fish_a::p1"}
    updated = bench.apply_feedback_update(
        items, {"alias": "Fish_A", "phrase": "P1", "rating": "artifact", "comment": "щелчок"}, valid
    )
    assert list(updated) == ["fish_a::p1"]
    assert updated["fish_a::p1"]["rating"] == "artifact"
    assert updated["fish_a::p1"]["comment"] == "щелчок"
    assert items == {}  # исходный словарь не мутируется

    cleared = bench.apply_feedback_update(
        updated, {"alias": "fish_a", "phrase": "p1", "rating": "", "comment": "  "}, valid
    )
    assert cleared == {}
    with pytest.raises(KeyError):
        bench.apply_feedback_update(items, {"alias": "x", "phrase": "p1"}, valid)
    with pytest.raises(ValueError):
        bench.apply_feedback_update(items, {"alias": "fish_a", "phrase": "p1", "rating": "bad"}, valid)


def test_bench_server_serves_audio_and_saves_feedback(tmp_path: Path) -> None:
    out_dir = tmp_path / "bench"
    pcm = make_pcm()
    for folder in ("raw", "app"):
        path = out_dir / folder / "fish_a" / "p1.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pcm16_to_wav(pcm, OUTPUT_RATE))
    voices_payload = [
        {
            "alias": "fish_a",
            "name": "Голос A",
            "speed": 1.0,
            "volume": 0.0,
            "deess": "mild",
            "auto": True,
            "metrics": {"letters_per_s": 12.5, "sibilance_db": -18.0},
            "phrases": [
                {
                    "id": "p1",
                    "label": "панграмма",
                    "text": "Тестовая фраза.",
                    "raw": "raw/fish_a/p1.wav",
                    "app": "app/fish_a/p1.wav",
                }
            ],
        }
    ]
    bench.write_page(out_dir, voices_payload, {"enabled": False, "preset": "level"})
    handler = bench.make_handler(out_dir, bench.feedback_keys(voices_payload))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            page = client.get(f"{base}/")
            assert page.status_code == 200 and "Голос A" in page.text
            audio = client.get(f"{base}/app/fish_a/p1.wav")
            assert audio.status_code == 200
            assert audio.headers["content-type"].startswith("audio/wav")
            assert audio.content[:4] == b"RIFF"
            partial = client.get(f"{base}/app/fish_a/p1.wav", headers={"Range": "bytes=0-9"})
            assert partial.status_code == 206 and len(partial.content) == 10
            assert partial.headers["content-range"].startswith("bytes 0-9/")

            saved = client.post(
                f"{base}/api/feedback",
                json={"alias": "fish_a", "phrase": "p1", "rating": "ok", "comment": "чисто"},
            )
            assert saved.status_code == 200 and saved.json()["ok"] is True
            stored = json.loads((out_dir / "feedback.json").read_text(encoding="utf-8"))
            assert stored["items"]["fish_a::p1"]["rating"] == "ok"
            assert stored["items"]["fish_a::p1"]["comment"] == "чисто"

            state = client.get(f"{base}/api/feedback").json()
            assert state["items"]["fish_a::p1"]["rating"] == "ok"
            bad_key = client.post(
                f"{base}/api/feedback", json={"alias": "nope", "phrase": "p1", "rating": "ok"}
            )
            assert bad_key.status_code == 404
            bad_rating = client.post(
                f"{base}/api/feedback", json={"alias": "fish_a", "phrase": "p1", "rating": "weird"}
            )
            assert bad_rating.status_code == 400
            traversal = client.get(f"{base}/app/%2e%2e/bench.html")
            assert traversal.status_code == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_progressive_page_marks_pending_and_ready_endpoint(tmp_path: Path) -> None:
    out_dir = tmp_path / "bench"
    voices = [
        {
            "alias": "fish_a",
            "name": "Голос A",
            "settings": {"speed": 1.0, "volume": 0.0},
            "auto": None,
        },
        {
            "alias": "fish_b",
            "name": "Голос B",
            "settings": {"speed": 1.0, "volume": 0.0},
            "auto": None,
            "unavailable": True,
        },
    ]
    phrases = [bench.PHRASES["p1"]]
    before = bench.collect_page_voices(voices, phrases, out_dir, include_pending=True)
    assert len(before) == 1  # недоступный голос не попадает на страницу
    assert before[0]["phrases"][0]["ready"] is False
    assert bench.collect_page_voices(voices, phrases, out_dir) == []

    for folder in ("raw", "app"):
        path = out_dir / folder / "fish_a" / "p1.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(pcm16_to_wav(make_pcm(), OUTPUT_RATE))

    after = bench.collect_page_voices(voices, phrases, out_dir, include_pending=True)
    assert after[0]["phrases"][0]["ready"] is True
    bench.write_page(out_dir, after, {"enabled": False, "preset": "level"})
    run_state = {"finished": False, "unavailable": []}
    handler = bench.make_handler(out_dir, None, run_state=run_state)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(trust_env=False, timeout=5.0) as client:
            state = client.get(f"{base}/api/ready").json()
            assert state["ready"] == ["fish_a::p1"]
            assert state["finished"] is False and state["unavailable"] == []
            # Ключи проверяются по реально готовым файлам: новый голос можно оценить,
            # как только появились его WAV, без перезапуска сервера.
            unknown = client.post(
                f"{base}/api/feedback", json={"alias": "fish_new", "phrase": "p1", "rating": "ok"}
            )
            assert unknown.status_code == 404
            for folder in ("raw", "app"):
                path = out_dir / folder / "fish_new" / "p1.wav"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(pcm16_to_wav(make_pcm(), OUTPUT_RATE))
            saved = client.post(
                f"{base}/api/feedback", json={"alias": "fish_new", "phrase": "p1", "rating": "ok"}
            )
            assert saved.status_code == 200
            run_state["finished"] = True
            run_state["unavailable"] = ["fish_dead"]
            done = client.get(f"{base}/api/ready").json()
            assert done["finished"] is True and done["unavailable"] == ["fish_dead"]
            assert "fish_a::p1" in done["ready"] and "fish_new::p1" in done["ready"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_cleanup_generated_removes_audio_and_page_keeps_feedback(tmp_path: Path) -> None:
    out_dir = tmp_path / "bench"
    pcm_files = []
    for folder in ("raw", "app"):
        for name in ("p1.wav", "p2.wav"):
            path = out_dir / folder / "fish_a" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            data = pcm16_to_wav(make_pcm(), OUTPUT_RATE)
            path.write_bytes(data)
            pcm_files.append((path, len(data)))
    page = out_dir / "bench.html"
    page.write_text("<html>page</html>", encoding="utf-8")
    feedback = out_dir / "feedback.json"
    feedback.write_text('{"version": 1, "items": {}}', encoding="utf-8")
    keep = out_dir / "notes.txt"
    keep.write_text("keep", encoding="utf-8")
    expected_bytes = sum(size for _, size in pcm_files) + page.stat().st_size

    removed, size = bench.cleanup_generated(out_dir)
    assert removed == 5
    assert size == expected_bytes
    assert not (out_dir / "raw").exists()
    assert not (out_dir / "app").exists()
    assert not page.exists()
    assert feedback.exists() and keep.exists()
    assert bench.cleanup_generated(out_dir) == (0, 0)


def test_main_serve_cleans_up_after_stop_unless_keep_audio(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    data_dir = tmp_path / "data"
    provider = FishProvider(data_dir)
    provider.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    provider.add_voice("Первый", VOICE_IDS[0])
    alias = provider.describe()["library"][0]["alias"]
    store = CloudTtsStore(data_dir / "cloud_tts.json")
    store.update_provider(
        "fish", {"enabled": True, "api_key": "sk-test-secret-123", "model": "s3-pro-free"}
    )
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")

    class DummyThread:
        def is_alive(self) -> bool:
            return False

        def join(self, timeout: float | None = None) -> None:
            return None

    def fake_start(out_dir, port, *, open_browser=False, run_state=None):
        return object(), DummyThread(), "http://127.0.0.1:8765/"

    monkeypatch.setattr(bench, "start_bench_server", fake_start)
    monkeypatch.setattr(bench, "stop_bench_server", lambda server, thread: None)

    out_dir = tmp_path / "out"
    wav = pcm16_to_wav(make_pcm(), OUTPUT_RATE)
    args = [
        "--data-dir",
        str(data_dir),
        "--out-dir",
        str(out_dir),
        "--serve",
    ]

    def seed_audio() -> None:
        for folder in ("raw", "app"):
            path = out_dir / folder / alias / "p1.wav"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(wav)

    seed_audio()
    assert bench.main(args) == 0
    captured = capsys.readouterr().out
    assert "Удалены сгенерированные файлы" in captured
    assert not (out_dir / "raw").exists() and not (out_dir / "app").exists()
    assert not (out_dir / "bench.html").exists()
    assert (out_dir / "feedback.json").is_file()

    seed_audio()
    assert bench.main(args + ["--keep-audio"]) == 0
    captured = capsys.readouterr().out
    assert "Файлы оставлены (--keep-audio)" in captured
    assert (out_dir / "raw" / alias / "p1.wav").is_file()
    assert (out_dir / "app" / alias / "p1.wav").is_file()
    assert (out_dir / "bench.html").is_file()
    assert (out_dir / "feedback.json").is_file()


def test_main_dry_run_makes_no_requests_or_files(tmp_path: Path, capsys) -> None:
    data_dir = tmp_path / "data"
    provider = FishProvider(data_dir)
    provider.configure(ProviderSettings(enabled=True, api_key="sk-test-secret-123"))
    provider.add_voice("Первый", VOICE_IDS[0])
    provider.add_voice("Второй", VOICE_IDS[1])
    store = CloudTtsStore(data_dir / "cloud_tts.json")
    store.update_provider(
        "fish", {"enabled": True, "api_key": "sk-test-secret-123", "model": "s3-pro-free"}
    )
    (tmp_path / "config.json").write_text(
        json.dumps({"audio_fx": {"enabled": True, "preset": "clean"}}), encoding="utf-8"
    )
    out_dir = tmp_path / "out"
    code = bench.main(
        [
            "--data-dir",
            str(data_dir),
            "--out-dir",
            str(out_dir),
            "--limit",
            "2",
            "--dry-run",
        ]
    )
    assert code == 0
    captured = capsys.readouterr().out
    assert "запросов к API 2" in captured
    assert "Dry-run" in captured
    assert "FX clean" in captured
    assert not out_dir.exists()
