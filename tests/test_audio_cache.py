from __future__ import annotations

from tts_app.tts.audio_cache import AudioCache


def _key(cache: AudioCache, **overrides: object) -> str | None:
    values: dict[str, object] = {
        "provider_id": "fish",
        "model": "s3",
        "voice_id": "voice-1",
        "text": "Привет",
        "params": {"speed": 1.0},
    }
    values.update(overrides)
    return cache.build_key(**values)  # type: ignore[arg-type]


def test_cache_key_includes_request_params_and_rounds_speed() -> None:
    cache = AudioCache()
    base = _key(cache)
    assert base is not None
    assert _key(cache, params={"speed": 1.0004}) == base
    assert _key(cache, params={"speed": 1.0}) == base
    assert _key(cache, params={"speed": 1.5}) != base
    assert _key(cache, params={"speed": 1.0}, speed=1.5) != base
    assert _key(cache, params={"speed": 1.0, "volume": 1.0}) != base
    assert _key(cache, voice_id="voice-2") != base
    assert _key(cache, model="s1") != base
    assert _key(cache, provider_id="google") != base
    assert _key(cache, text="Пока") != base
    assert _key(cache, text="x" * (cache.max_text_chars + 1)) is None
    assert _key(cache, text="") is None


def test_cache_lru_eviction_and_clear() -> None:
    cache = AudioCache(max_entries=3, max_bytes=100, max_text_chars=100)
    keys = [
        cache.build_key(provider_id="p", model="m", voice_id="v", text=text)
        for text in ("a", "b", "c", "d")
    ]
    assert all(keys)
    for key, payload in zip(keys[:3], (b"a" * 4, b"b" * 4, b"c" * 4)):
        cache.put(key, payload)
    assert cache.entries == 3 and cache.total_bytes == 12
    assert cache.get(keys[0]) == b"a" * 4  # a стал самым свежим
    cache.put(keys[3], b"d" * 4)
    assert cache.entries == 3
    assert cache.get(keys[0]) == b"a" * 4
    assert cache.get(keys[1]) is None  # вытеснен b
    assert cache.get(keys[2]) == b"c" * 4
    assert cache.get(keys[3]) == b"d" * 4

    # Замена существующего ключа не удваивает байты.
    cache.put(keys[2], b"z" * 6)
    assert cache.total_bytes == 4 + 6 + 4
    assert cache.get(keys[2]) == b"z" * 6

    cache.clear()
    assert cache.entries == 0 and cache.total_bytes == 0
    assert cache.get(keys[0]) is None


def test_cache_byte_limit_and_oversized_payloads() -> None:
    cache = AudioCache(max_entries=10, max_bytes=8, max_text_chars=100)
    keys = [
        cache.build_key(provider_id="p", model="m", voice_id="v", text=text)
        for text in ("a", "b", "c")
    ]
    assert all(keys)
    cache.put(keys[0], b"a" * 4)
    cache.put(keys[1], b"b" * 4)
    assert cache.total_bytes == 8
    cache.put(keys[2], b"c" * 6)
    assert cache.total_bytes == 6
    assert cache.entries == 1
    assert cache.get(keys[0]) is None and cache.get(keys[1]) is None
    assert cache.get(keys[2]) == b"c" * 6

    cache.put(keys[0], b"x" * 9)
    assert cache.total_bytes == 6 and cache.get(keys[0]) is None
    cache.put(keys[0], b"")
    assert cache.total_bytes == 6
