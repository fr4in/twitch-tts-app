#!/usr/bin/env python3
"""Бенчмарк голосов Fish Audio: сырой звук против того, что слышно в приложении.

Запуск из корня проекта:
    .\\.venv\\Scripts\\python.exe tools\\fish_benchmark.py --data-dir dist\\TwitchTTS\\data --serve

Инструмент делает минимальное число запросов к Fish API (бесплатная модель из
настроек, последовательно, с паузами), кэширует WAV в data/fish_bench и поднимает
локальную страницу 127.0.0.1 для прослушивания, оценок и комментариев.
"""

from __future__ import annotations

import argparse
import atexit
import email.utils
import json
import os
import random
import re
import shutil
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import quote, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tts_app.tts.audio_fx import PRESETS
from tts_app.tts.audio_fx import process_pcm as process_audio_fx
from tts_app.tts.audio_utils import OUTPUT_RATE, pcm16_to_wav
from tts_app.tts.fish_auto import DEFAULT_AUTO_PROFILE
from tts_app.tts.fish_auto import process_pcm as process_fish_pcm
from tts_app.tts.providers import (
    CloudTtsStore,
    FishProvider,
    ProviderError,
    VoiceUnavailableError,
)
from tts_app.tts.providers.store import atomic_write_json, read_json_file

DEFAULT_OUT_DIR = ROOT / "data" / "fish_bench"
DEFAULT_GAP_MIN = 3.0
DEFAULT_GAP_MAX = 4.0
DEFAULT_BREATH_EVERY = 10
DEFAULT_BREATH_SEC = 20.0
DEFAULT_PORT = 8765
RETRY_AFTER_FALLBACK = 30.0
MAX_CONFIRM_REQUESTS = 60
ASSUMED_SYNTH_SEC = 2.5
MAX_COMMENT_LENGTH = 1000


@dataclass(frozen=True)
class Phrase:
    id: str
    label: str
    text: str


PHRASES: dict[str, Phrase] = {
    "p1": Phrase(
        "p1",
        "панграмма",
        "Съешь же ещё этих мягких французских булок, да выпей чаю.",
    ),
    "p2": Phrase(
        "p2",
        "шипящие",
        "Шесть щенков шуршат в чаще, слышно, как шмели жужжат над рожью.",
    ),
    "p3": Phrase(
        "p3",
        "интонация",
        "Ты действительно думаешь, что он вернулся? Позвони ему сейчас же — и спроси, где он был вчера вечером.",
    ),
    "p4": Phrase(
        "p4",
        "короткие",
        "Привет, чат! Как дела? Погнали.",
    ),
}

PHRASE_SETS: dict[str, tuple[str, ...]] = {
    "screen": ("p1",),
    "details": ("p1", "p2", "p3", "p4"),
}


@dataclass(frozen=True)
class Pacing:
    gap_min: float = DEFAULT_GAP_MIN
    gap_max: float = DEFAULT_GAP_MAX
    breath_every: int = DEFAULT_BREATH_EVERY
    breath_sec: float = DEFAULT_BREATH_SEC

    def pause_after(self, request_number: int, *, has_more: bool, rng: random.Random) -> float:
        if not has_more:
            return 0.0
        if self.breath_every > 0 and request_number % self.breath_every == 0 and self.breath_sec > 0:
            return float(self.breath_sec)
        if self.gap_max <= 0:
            return 0.0
        low = max(0.0, min(self.gap_min, self.gap_max))
        high = max(low, self.gap_max)
        return float(rng.uniform(low, high)) if high > low else float(low)


@dataclass
class BenchItem:
    voice: dict[str, Any]
    phrase: Phrase
    raw_path: Path
    app_path: Path

    @property
    def alias(self) -> str:
        return str(self.voice["alias"]).lower()

    @property
    def key(self) -> str:
        return f"{self.alias}::{self.phrase.id}"

    @property
    def cached(self) -> bool:
        return _wav_ok(self.raw_path) and _wav_ok(self.app_path)


@dataclass
class RunResult:
    generated: int = 0
    cached: int = 0
    failed: int = 0
    requests: int = 0
    errors: list[dict[str, str]] = field(default_factory=list)
    aborted: str | None = None
    unavailable: list[str] = field(default_factory=list)


def _wav_ok(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 44
    except OSError:
        return False


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def resolve_data_dir(value: Path | None) -> Path:
    if value is not None:
        return Path(value)
    for candidate in (ROOT / "data", ROOT / "dist" / "TwitchTTS" / "data"):
        if (candidate / "cloud_tts.json").is_file():
            return candidate
    return ROOT / "data"


def load_audio_fx(data_dir: Path) -> dict[str, Any]:
    cfg_path = Path(data_dir).parent / "config.json"
    raw = read_json_file(cfg_path, {})
    fx = raw.get("audio_fx") if isinstance(raw, dict) else None
    if not isinstance(fx, dict):
        return {"enabled": False, "preset": "level"}
    preset = str(fx.get("preset") or "level").strip().lower()
    if preset not in PRESETS:
        return {"enabled": False, "preset": "level"}
    return {"enabled": bool(fx.get("enabled")), "preset": preset}


def normalize_aliases(values: Iterable[str] | None) -> set[str]:
    out: set[str] = set()
    for value in values or []:
        for part in str(value).split(","):
            alias = part.strip().lower()
            if alias:
                out.add(alias)
    return out


def select_voices(
    library: list[dict[str, Any]],
    aliases: Iterable[str] | None = None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]], list[str]]:
    wanted = normalize_aliases(aliases)
    selected: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    found: set[str] = set()
    for entry in library:
        alias = str(entry.get("alias") or "").strip().lower()
        if not alias:
            continue
        if wanted and alias not in wanted:
            continue
        if wanted:
            found.add(alias)
        if entry.get("unavailable"):
            skipped.append(
                {
                    "alias": alias,
                    "name": str(entry.get("name") or alias),
                    "reason": str(entry.get("unavailable_reason") or "голос недоступен"),
                }
            )
            continue
        selected.append(entry)
    unknown = sorted(wanted - found) if wanted else []
    if limit is not None:
        selected = selected[: max(0, int(limit))]
    return selected, skipped, unknown


def build_items(
    voices: list[dict[str, Any]],
    phrases: list[Phrase],
    out_dir: Path,
) -> list[BenchItem]:
    base = Path(out_dir)
    items: list[BenchItem] = []
    for voice in voices:
        alias = str(voice["alias"]).lower()
        for phrase in phrases:
            items.append(
                BenchItem(
                    voice=voice,
                    phrase=phrase,
                    raw_path=base / "raw" / alias / f"{phrase.id}.wav",
                    app_path=base / "app" / alias / f"{phrase.id}.wav",
                )
            )
    return items


def pending_items(items: list[BenchItem], *, force: bool = False) -> list[BenchItem]:
    return [item for item in items if force or not item.cached]


def format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} МБ"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} КБ"
    return f"{max(0, int(num_bytes))} Б"


def cleanup_generated(out_dir: Path) -> tuple[int, int]:
    """Удалить сгенерированные WAV и страницу, оставив feedback.json."""
    base = Path(out_dir)
    removed_files = 0
    removed_bytes = 0
    for folder in ("raw", "app"):
        root = base / folder
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.is_file():
                try:
                    removed_bytes += path.stat().st_size
                    removed_files += 1
                except OSError:
                    pass
        shutil.rmtree(root, ignore_errors=True)
    page = base / "bench.html"
    if page.is_file():
        try:
            removed_bytes += page.stat().st_size
            removed_files += 1
        except OSError:
            pass
        try:
            page.unlink()
        except OSError:
            pass
    return removed_files, removed_bytes


def run_cleanup(out_dir: Path, *, echo: Callable[[str], None] = print) -> tuple[int, int]:
    removed, size = cleanup_generated(out_dir)
    if removed:
        echo(
            f"Удалены сгенерированные файлы: {removed} ({format_size(size)}); "
            f"оценки оставлены в {Path(out_dir) / 'feedback.json'}."
        )
    return removed, size


def expected_pauses(request_count: int, pacing: Pacing) -> float:
    total = 0.0
    gap = max(0.0, (max(0.0, pacing.gap_min) + max(0.0, pacing.gap_max)) / 2.0)
    for number in range(1, max(0, request_count)):
        if pacing.breath_every > 0 and number % pacing.breath_every == 0 and pacing.breath_sec > 0:
            total += float(pacing.breath_sec)
        else:
            total += gap
    return total


def format_duration(seconds: float) -> str:
    total = max(0, int(round(float(seconds))))
    minutes, rest = divmod(total, 60)
    if minutes:
        return f"{minutes} мин {rest} с"
    return f"{rest} с"


def retry_after_seconds(value: Any, default: float = RETRY_AFTER_FALLBACK) -> float:
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return default
    return float(max(1.0, min(180.0, seconds)))


def _status_of(exc: ProviderError) -> int | None:
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        return status
    match = re.search(r"\b(401|402|403|404|429)\b", str(exc))
    return int(match.group(1)) if match else None


def _call_raw(
    provider: FishProvider,
    voice: dict[str, Any],
    text: str,
    stop_event: threading.Event | None,
) -> bytes:
    raw = provider._request_pcm(
        text,
        str(voice.get("voice_id") or ""),
        str(voice.get("name") or voice.get("alias") or ""),
        dict(voice.get("settings") or {}),
        stop_event or threading.Event(),
    )
    if not raw:
        raise ProviderError("Fish Audio вернул пустой ответ")
    return raw


def render_app_pcm(
    raw: bytes,
    voice: dict[str, Any],
    audio_fx: dict[str, Any],
) -> bytes:
    profile = voice.get("auto") if isinstance(voice.get("auto"), dict) else DEFAULT_AUTO_PROFILE
    cleaned = process_fish_pcm(raw, profile, sample_rate=OUTPUT_RATE)
    if not cleaned:
        cleaned = raw
    return process_audio_fx(
        cleaned,
        enabled=bool(audio_fx.get("enabled")),
        preset=str(audio_fx.get("preset") or "level"),
        sample_rate=OUTPUT_RATE,
    )


def generate_items(
    provider: FishProvider,
    items: list[BenchItem],
    audio_fx: dict[str, Any],
    pacing: Pacing,
    *,
    force: bool = False,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    echo: Callable[[str], None] = print,
    stop_event: threading.Event | None = None,
) -> RunResult:
    rng = rng or random.Random()
    result = RunResult()
    pending = pending_items(items, force=force)
    result.cached = len(items) - len(pending)
    if not pending:
        return result
    dead_voices: set[str] = set()
    total_pending = len(pending)

    for index, item in enumerate(pending):
        alias = item.alias
        if alias in dead_voices:
            continue
        if stop_event is not None and stop_event.is_set():
            result.aborted = "остановлено пользователем"
            break

        label = f"[{index + 1:02d}/{total_pending}] {alias} · {item.phrase.id}"
        error: ProviderError | None = None
        raw: bytes | None = None
        rate_retry_used = False

        while True:
            if stop_event is not None and stop_event.is_set():
                result.aborted = "остановлено пользователем"
                break
            result.requests += 1
            try:
                raw = _call_raw(provider, item.voice, item.phrase.text, stop_event)
                error = None
                break
            except ProviderError as exc:
                error = exc
                if _status_of(exc) == 429 and not rate_retry_used:
                    rate_retry_used = True
                    wait = retry_after_seconds(getattr(exc, "retry_after", None))
                    echo(f"{label}: Fish ограничил запросы (429), жду {wait:.0f} с и повторяю")
                    sleep(wait)
                    continue
                break

        if result.aborted:
            break

        if error is not None or raw is None:
            status = _status_of(error) if error is not None else None
            message = str(error) if error is not None else "нет ответа"
            result.failed += 1
            result.errors.append({"alias": alias, "phrase": item.phrase.id, "error": message})

            if status in (401, 402) or status == 429:
                result.aborted = message
                echo(f"{label}: остановлено — {message}")
                break
            if isinstance(error, VoiceUnavailableError) or status in (403, 404):
                dead_voices.add(alias)
                if alias not in result.unavailable:
                    result.unavailable.append(alias)
                has_more = any(later.alias not in dead_voices for later in pending[index + 1 :])
                pause = pacing.pause_after(result.requests, has_more=has_more, rng=rng)
                suffix = f"; пауза {pause:.1f} с" if pause > 0 else ""
                echo(f"{label}: голос недоступен — пропускаю{suffix} ({message})")
                if pause > 0:
                    sleep(pause)
                continue

            has_more = any(later.alias not in dead_voices for later in pending[index + 1 :])
            pause = pacing.pause_after(result.requests, has_more=has_more, rng=rng)
            suffix = f"; пауза {pause:.1f} с" if pause > 0 else ""
            echo(f"{label}: ошибка{suffix} — {message}")
            if pause > 0:
                sleep(pause)
            continue

        started = time.perf_counter()
        try:
            raw_wav = pcm16_to_wav(raw, OUTPUT_RATE)
            app_pcm = render_app_pcm(raw, item.voice, audio_fx)
            app_wav = pcm16_to_wav(app_pcm, OUTPUT_RATE)
            _write_bytes_atomic(item.raw_path, raw_wav)
            _write_bytes_atomic(item.app_path, app_wav)
        except Exception as exc:  # noqa: BLE001
            result.failed += 1
            message = str(exc)
            result.errors.append({"alias": alias, "phrase": item.phrase.id, "error": message})
            echo(f"{label}: не удалось сохранить WAV — {message}")
            continue
        elapsed = time.perf_counter() - started
        result.generated += 1

        has_more = any(later.alias not in dead_voices for later in pending[index + 1 :])
        pause = pacing.pause_after(result.requests, has_more=has_more, rng=rng)
        suffix = f"; пауза {pause:.1f} с" if pause > 0 else ""
        echo(f"{label}: готово ({elapsed:.1f} с){suffix}")
        if pause > 0:
            sleep(pause)

    return result


# --------------------------------------------------------------------------- страница


def load_feedback(path: Path) -> dict[str, dict[str, Any]]:
    raw = read_json_file(Path(path), {})
    items = raw.get("items") if isinstance(raw, dict) else {}
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(items, dict):
        return out
    for value in items.values():
        if not isinstance(value, dict):
            continue
        alias = str(value.get("alias") or "").strip().lower()
        phrase = str(value.get("phrase") or "").strip().lower()
        if not alias or not phrase:
            continue
        rating = str(value.get("rating") or "").strip().lower()
        if rating not in ("ok", "artifact"):
            rating = ""
        comment = str(value.get("comment") or "")[:MAX_COMMENT_LENGTH]
        if not rating and not comment:
            continue
        key = f"{alias}::{phrase}"
        out[key] = {
            "alias": alias,
            "phrase": phrase,
            "rating": rating,
            "comment": comment,
            "updated_at": value.get("updated_at"),
        }
    return out


def save_feedback(path: Path, items: dict[str, dict[str, Any]]) -> None:
    atomic_write_json(
        Path(path),
        {"version": 1, "updated_at": time.time(), "items": items},
    )


def apply_feedback_update(
    items: dict[str, dict[str, Any]],
    payload: dict[str, Any],
    valid_keys: set[str],
) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("нужен JSON-объект")
    alias = str(payload.get("alias") or "").strip().lower()
    phrase = str(payload.get("phrase") or "").strip().lower()
    key = f"{alias}::{phrase}"
    if key not in valid_keys:
        raise KeyError("неизвестная пара голос и фраза")
    rating = str(payload.get("rating") or "").strip().lower()
    if rating not in ("", "ok", "artifact"):
        raise ValueError("оценка должна быть ok, artifact или пустая")
    comment = str(payload.get("comment") or "").replace("\x00", "").strip()[:MAX_COMMENT_LENGTH]
    updated = {k: dict(v) for k, v in items.items()}
    if not rating and not comment:
        updated.pop(key, None)
    else:
        updated[key] = {
            "alias": alias,
            "phrase": phrase,
            "rating": rating,
            "comment": comment,
            "updated_at": time.time(),
        }
    return updated


def collect_page_voices(
    voices: list[dict[str, Any]],
    phrases: list[Phrase],
    out_dir: Path,
    *,
    include_pending: bool = False,
) -> list[dict[str, Any]]:
    base = Path(out_dir)
    out: list[dict[str, Any]] = []
    for voice in voices:
        if voice.get("unavailable"):
            continue
        alias = str(voice["alias"]).lower()
        rows: list[dict[str, Any]] = []
        for phrase in phrases:
            raw_path = base / "raw" / alias / f"{phrase.id}.wav"
            app_path = base / "app" / alias / f"{phrase.id}.wav"
            ready = _wav_ok(raw_path) and _wav_ok(app_path)
            if not ready and not include_pending:
                continue
            rows.append(
                {
                    "id": phrase.id,
                    "label": phrase.label,
                    "text": phrase.text,
                    "raw": f"raw/{quote(alias)}/{phrase.id}.wav",
                    "app": f"app/{quote(alias)}/{phrase.id}.wav",
                    "ready": ready,
                }
            )
        if not rows:
            continue
        settings = voice.get("settings") if isinstance(voice.get("settings"), dict) else {}
        auto = voice.get("auto") if isinstance(voice.get("auto"), dict) else {}
        cleanup = auto.get("cleanup") if isinstance(auto.get("cleanup"), dict) else {}
        metrics = auto.get("metrics") if isinstance(auto.get("metrics"), dict) else {}
        out.append(
            {
                "alias": alias,
                "name": str(voice.get("name") or alias),
                "speed": float(settings.get("speed", 1.0) or 1.0),
                "volume": float(settings.get("volume", 0.0) or 0.0),
                "deess": str(cleanup.get("deess") or "default"),
                "auto": bool(auto),
                "metrics": {
                    "letters_per_s": metrics.get("letters_per_s"),
                    "sibilance_db": metrics.get("sibilance_db"),
                },
                "phrases": rows,
            }
        )
    return out


def feedback_keys(voices_payload: list[dict[str, Any]]) -> set[str]:
    return {
        f"{voice['alias']}::{phrase['id']}"
        for voice in voices_payload
        for phrase in voice.get("phrases", [])
    }


def write_page(
    out_dir: Path,
    voices_payload: list[dict[str, Any]],
    audio_fx: dict[str, Any],
) -> Path:
    base = Path(out_dir)
    feedback_path = base / "feedback.json"
    feedback = load_feedback(feedback_path)
    if not feedback_path.exists():
        save_feedback(feedback_path, feedback)
    keys = feedback_keys(voices_payload)
    shown = {key: value for key, value in feedback.items() if key in keys}
    payload = {
        "generated_at": time.time(),
        "audio_fx": audio_fx,
        "voices": voices_payload,
        "feedback": shown,
    }
    page_path = base / "bench.html"
    _write_text_atomic(page_path, render_page(payload))
    return page_path


def render_page(payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return PAGE_HTML.replace("__PAYLOAD__", data)


PAGE_HTML = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fish Audio — прослушивание</title>
<style>
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body { margin: 0; background: #09090b; color: #e4e4e7; font: 14px/1.45 "Segoe UI", system-ui, -apple-system, sans-serif; }
button, input { font: inherit; color: inherit; }
.mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.wrap { max-width: 980px; margin: 0 auto; padding: 20px 16px 48px; }
header.top { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px 16px; padding-bottom: 12px; border-bottom: 1px solid rgba(255,255,255,.08); }
h1 { margin: 0; font-size: 17px; font-weight: 600; letter-spacing: -0.01em; }
.meta { margin: 4px 0 0; color: #71717a; font-size: 12px; }
.save { font-size: 12px; color: #a1a1aa; }
.save.error { color: #fca5a5; }
.toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px 20px; padding: 12px 0; }
.tabs { display: inline-flex; border: 1px solid rgba(255,255,255,.1); border-radius: 6px; overflow: hidden; }
.tabs button { background: transparent; border: 0; padding: 5px 10px; font-size: 12px; color: #a1a1aa; cursor: pointer; display: inline-flex; gap: 6px; align-items: center; }
.tabs button + button { border-left: 1px solid rgba(255,255,255,.1); }
.tabs button.active { background: rgba(255,255,255,.08); color: #f4f4f5; }
.count { color: #71717a; font-variant-numeric: tabular-nums; }
.tabs button.active .count { color: #a1a1aa; }
.progress { display: flex; align-items: center; gap: 10px; font-size: 12px; color: #a1a1aa; font-variant-numeric: tabular-nums; }
.bar { width: 120px; height: 4px; background: rgba(255,255,255,.08); border-radius: 2px; overflow: hidden; }
.bar > span { display: block; height: 100%; width: 0; background: #a1a1aa; }
main { display: flex; flex-direction: column; }
.voice { border-top: 1px solid rgba(255,255,255,.08); padding: 14px 0 4px; }
.voice-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 14px; margin-bottom: 6px; }
.voice-title { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 10px; min-width: 0; }
.voice-title h2 { margin: 0; font-size: 14px; font-weight: 600; }
.voice-title .alias { color: #71717a; font-size: 11px; }
.voice-meta { color: #71717a; font-size: 11px; font-variant-numeric: tabular-nums; }
.phrase { padding: 9px 0 11px; border-top: 1px solid rgba(255,255,255,.05); }
.phrase:first-child { border-top: 0; }
.phrase-text { margin: 0 0 8px; color: #d4d4d8; font-size: 13px; overflow-wrap: anywhere; }
.phrase-label { color: #71717a; font-size: 11px; margin-right: 6px; text-transform: uppercase; letter-spacing: .04em; }
.player { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; }
.seg { display: inline-flex; border: 1px solid rgba(255,255,255,.1); border-radius: 6px; overflow: hidden; flex: none; }
.seg button { background: transparent; border: 0; padding: 4px 8px; font-size: 12px; color: #a1a1aa; cursor: pointer; }
.seg button + button { border-left: 1px solid rgba(255,255,255,.1); }
.seg button.active { background: rgba(255,255,255,.08); color: #f4f4f5; }
audio { height: 32px; max-width: 100%; min-width: 210px; flex: 1 1 210px; }
.rating { display: inline-flex; border: 1px solid rgba(255,255,255,.1); border-radius: 6px; overflow: hidden; flex: none; margin-left: auto; }
.rating button { background: transparent; border: 0; padding: 4px 10px; font-size: 12px; color: #a1a1aa; cursor: pointer; }
.rating button + button { border-left: 1px solid rgba(255,255,255,.1); }
.rating button.ok.active { background: rgba(74,222,128,.14); color: #86efac; }
.rating button.artifact.active { background: rgba(251,191,36,.14); color: #fcd34d; }
.comment { width: 100%; margin-top: 7px; background: rgba(255,255,255,.03); border: 1px solid rgba(255,255,255,.09); border-radius: 5px; padding: 5px 8px; font-size: 12px; color: #e4e4e7; }
.comment::placeholder { color: #52525b; }
.comment:focus { outline: 1px solid rgba(255,255,255,.25); outline-offset: -1px; }
.audio-error { color: #fca5a5; font-size: 11px; flex-basis: 100%; }
.pending { padding: 3px 0; color: #71717a; font-size: 12px; }
.empty { padding: 28px 0; color: #71717a; font-size: 13px; }
@media (max-width: 560px) {
  .wrap { padding: 14px 12px 32px; }
  .rating { margin-left: 0; }
  audio { flex-basis: 100%; order: 5; }
  .bar { width: 80px; }
}
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <h1>Fish Audio — прослушивание</h1>
      <p class="meta" id="meta"></p>
    </div>
    <div class="save" id="saveState"></div>
  </header>
  <div class="toolbar">
    <div class="tabs" id="tabs" role="tablist" aria-label="Фильтр оценок">
      <button type="button" data-filter="all" class="active">Все <span class="count" id="countAll">0</span></button>
      <button type="button" data-filter="unrated">Без оценки <span class="count" id="countUnrated">0</span></button>
      <button type="button" data-filter="artifact">Артефакты <span class="count" id="countArtifact">0</span></button>
    </div>
    <div class="progress">
      <span id="progressText">Оценено 0 из 0</span>
      <span class="bar" aria-hidden="true"><span id="progressBar"></span></span>
    </div>
  </div>
  <main id="list"></main>
  <div class="empty" id="empty" hidden></div>
</div>
<script>window.__BENCH__ = __PAYLOAD__;</script>
<script>
(function () {
  'use strict';
  var DATA = window.__BENCH__ || { voices: [], feedback: {}, audio_fx: {} };
  var feedback = DATA.feedback || {};
  var voices = DATA.voices || [];
  var allItems = [];
  var itemByKey = {};
  var filter = 'all';
  var canSave = location.protocol === 'http:' || location.protocol === 'https:';
  var saveEl = document.getElementById('saveState');
  var listEl = document.getElementById('list');
  var emptyEl = document.getElementById('empty');
  var metaEl = document.getElementById('meta');
  var progressText = document.getElementById('progressText');
  var progressBar = document.getElementById('progressBar');
  var countAll = document.getElementById('countAll');
  var countUnrated = document.getElementById('countUnrated');
  var countArtifact = document.getElementById('countArtifact');
  var saveTimer = null;
  var dirty = new Set();
  var saving = false;
  var saveStateTimer = null;

  var fx = DATA.audio_fx || {};
  var phraseCount = voices.length ? voices[0].phrases.length : 0;
  var metaParts = [voices.length + ' голосов', phraseCount + ' фраз'];
  metaParts.push(fx.enabled ? ('Fish-авточистка + FX ' + fx.preset) : 'Fish-авточистка (FX выкл.)');
  metaEl.textContent = metaParts.join(' · ');

  function baseSaveText() {
    return canSave ? 'Оценки сохраняются в feedback.json' : 'Открыто без --serve: оценки не сохраняются';
  }
  function setSaveState(text, isError, transient) {
    saveEl.textContent = text;
    saveEl.className = 'save' + (isError ? ' error' : '');
    if (saveStateTimer) { clearTimeout(saveStateTimer); saveStateTimer = null; }
    if (transient) {
      saveStateTimer = setTimeout(function () {
        saveEl.textContent = baseSaveText();
        saveEl.className = 'save';
      }, 2500);
    }
  }
  setSaveState(baseSaveText(), false, false);

  function keyOf(alias, phrase) { return alias + '::' + phrase; }
  function currentEntry(key) {
    var fb = feedback[key];
    return { rating: (fb && fb.rating) || '', comment: (fb && fb.comment) || '' };
  }

  function updateCounters() {
    var ready = 0, rated = 0, artifacts = 0, pending = 0;
    allItems.forEach(function (item) {
      if (item.ready) {
        ready += 1;
        var r = currentEntry(item.key).rating;
        if (r) rated += 1;
        if (r === 'artifact') artifacts += 1;
      } else if (!item.failed) {
        pending += 1;
      }
    });
    countAll.textContent = String(ready);
    countUnrated.textContent = String(ready - rated);
    countArtifact.textContent = String(artifacts);
    progressText.textContent = 'Оценено ' + rated + ' из ' + ready + (pending ? ' · готовится ' + pending : '');
    progressBar.style.width = ready ? (100 * rated / ready).toFixed(1) + '%' : '0%';
  }

  function visible(key) {
    var item = itemByKey[key];
    if (!item || !item.ready) return filter === 'all';
    if (filter === 'all') return true;
    var rating = currentEntry(key).rating;
    if (filter === 'unrated') return !rating;
    return rating === 'artifact';
  }

  function applyFilter() {
    var visibleCount = 0, readyCount = 0;
    var pendingActive = allItems.some(function (item) { return !item.ready && !item.failed; });
    allItems.forEach(function (item) {
      if (item.ready) readyCount += 1;
      var show = visible(item.key);
      item.article.hidden = !show;
      if (show) visibleCount += 1;
    });
    voices.forEach(function (voice) {
      var any = voice.phrases.some(function (p) {
        return !itemByKey[keyOf(voice.alias, p.id)].article.hidden;
      });
      voice.section.hidden = !any;
    });
    if (!allItems.length) {
      emptyEl.hidden = false;
      emptyEl.textContent = 'Нет озвученных материалов — запустите бенчмарк с доступными голосами Fish.';
    } else if (!visibleCount) {
      emptyEl.hidden = false;
      if (!readyCount && pendingActive) {
        emptyEl.textContent = 'Первый голос ещё генерируется…';
      } else if (filter === 'artifact') {
        emptyEl.textContent = 'Пока нет отмеченных артефактов.';
      } else if (filter === 'unrated' && pendingActive) {
        emptyEl.textContent = 'Готовые материалы уже оценены; остальные ещё генерируются.';
      } else if (filter === 'unrated') {
        emptyEl.textContent = 'Все материалы уже оценены.';
      } else {
        emptyEl.textContent = 'Нет готовых материалов.';
      }
    } else {
      emptyEl.hidden = true;
    }
  }

  function markDirty(key) {
    dirty.add(key);
    if (!canSave) return;
    setSaveState('Сохранение…', false, false);
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(pump, 250);
  }

  function scheduleCommentSave(key) {
    dirty.add(key);
    if (!canSave) return;
    setSaveState('Сохранение…', false, false);
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(pump, 450);
  }

  function pump() {
    saveTimer = null;
    if (saving || !canSave || !dirty.size) return;
    saving = true;
    var key = dirty.values().next().value;
    dirty.delete(key);
    var item = itemByKey[key];
    var entry = currentEntry(key);
    fetch('/api/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ alias: item.alias, phrase: item.phrase, rating: entry.rating, comment: entry.comment })
    }).then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    }).then(function () {
      saving = false;
      if (dirty.size) { pump(); return; }
      var now = new Date();
      var stamp = String(now.getHours()).padStart(2, '0') + ':' + String(now.getMinutes()).padStart(2, '0') + ':' + String(now.getSeconds()).padStart(2, '0');
      setSaveState('Сохранено ' + stamp, false, true);
    }).catch(function (err) {
      saving = false;
      dirty.add(key);
      setSaveState('Не удалось сохранить: ' + (err && err.message ? err.message : 'ошибка сети'), true, false);
      saveTimer = setTimeout(pump, 2500);
    });
  }

  function buildItem(voice, phrase) {
    var key = keyOf(voice.alias, phrase.id);
    var article = document.createElement('article');
    article.className = 'phrase';

    var text = document.createElement('p');
    text.className = 'phrase-text';
    var label = document.createElement('span');
    label.className = 'phrase-label';
    label.textContent = phrase.label + ' · ' + phrase.id;
    text.appendChild(label);
    text.appendChild(document.createTextNode(phrase.text));
    article.appendChild(text);

    var item = {
      key: key,
      alias: voice.alias,
      phrase: phrase.id,
      article: article,
      ready: false,
      failed: false,
      pendingEl: null,
      sync: function () {},
      mount: null
    };

    function mountControls() {
      if (item.ready) return;
      item.ready = true;
      item.failed = false;
      if (item.pendingEl) {
        item.pendingEl.remove();
        item.pendingEl = null;
      }

      var player = document.createElement('div');
      player.className = 'player';

      var seg = document.createElement('div');
      seg.className = 'seg';
      var appBtn = document.createElement('button');
      appBtn.type = 'button';
      appBtn.textContent = 'В приложении';
      appBtn.className = 'active';
      var rawBtn = document.createElement('button');
      rawBtn.type = 'button';
      rawBtn.textContent = 'Сырой Fish';
      seg.appendChild(appBtn);
      seg.appendChild(rawBtn);
      player.appendChild(seg);

      var audio = document.createElement('audio');
      audio.controls = true;
      audio.preload = 'none';
      audio.src = phrase.app;
      player.appendChild(audio);

      var audioError = document.createElement('span');
      audioError.className = 'audio-error';
      audioError.hidden = true;
      audio.addEventListener('error', function () {
        audioError.textContent = 'Не удалось загрузить WAV: ' + audio.getAttribute('src');
        audioError.hidden = false;
      });
      audio.addEventListener('loadeddata', function () { audioError.hidden = true; });

      function setMode(mode) {
        var wasPlaying = !audio.paused;
        appBtn.classList.toggle('active', mode === 'app');
        rawBtn.classList.toggle('active', mode === 'raw');
        audio.src = mode === 'app' ? phrase.app : phrase.raw;
        audio.load();
        if (wasPlaying) { audio.play().catch(function () {}); }
      }
      appBtn.addEventListener('click', function () { setMode('app'); });
      rawBtn.addEventListener('click', function () { setMode('raw'); });

      var rating = document.createElement('div');
      rating.className = 'rating';
      var okBtn = document.createElement('button');
      okBtn.type = 'button';
      okBtn.className = 'ok';
      okBtn.textContent = 'Норма';
      var badBtn = document.createElement('button');
      badBtn.type = 'button';
      badBtn.className = 'artifact';
      badBtn.textContent = 'Артефакт';
      rating.appendChild(okBtn);
      rating.appendChild(badBtn);
      player.appendChild(rating);

      var comment = document.createElement('input');
      comment.type = 'text';
      comment.className = 'comment';
      comment.maxLength = 1000;
      comment.placeholder = 'Комментарий: что слышно и где (например, «0:01.2 — щелчок»)';

      function syncItem() {
        var entry = currentEntry(key);
        okBtn.classList.toggle('active', entry.rating === 'ok');
        badBtn.classList.toggle('active', entry.rating === 'artifact');
        okBtn.setAttribute('aria-pressed', entry.rating === 'ok' ? 'true' : 'false');
        badBtn.setAttribute('aria-pressed', entry.rating === 'artifact' ? 'true' : 'false');
        if (document.activeElement !== comment && comment.value !== entry.comment) {
          comment.value = entry.comment;
        }
      }
      function setRating(value) {
        var entry = currentEntry(key);
        var next = entry.rating === value ? '' : value;
        if (next || entry.comment) {
          feedback[key] = { alias: voice.alias, phrase: phrase.id, rating: next, comment: entry.comment };
        } else {
          delete feedback[key];
        }
        syncItem();
        updateCounters();
        applyFilter();
        markDirty(key);
      }
      okBtn.addEventListener('click', function () { setRating('ok'); });
      badBtn.addEventListener('click', function () { setRating('artifact'); });
      comment.addEventListener('input', function () {
        var value = comment.value.trim();
        var entry = currentEntry(key);
        if (!entry.rating && !value) delete feedback[key];
        else feedback[key] = { alias: voice.alias, phrase: phrase.id, rating: entry.rating, comment: value };
        scheduleCommentSave(key);
      });
      comment.addEventListener('blur', function () {
        var entry = currentEntry(key);
        var value = comment.value.trim();
        if (entry.comment !== value) {
          if (!entry.rating && !value) delete feedback[key];
          else feedback[key] = { alias: voice.alias, phrase: phrase.id, rating: entry.rating, comment: value };
          markDirty(key);
        }
      });

      article.appendChild(player);
      article.appendChild(audioError);
      article.appendChild(comment);

      item.sync = syncItem;
      syncItem();
    }

    item.mount = mountControls;
    if (phrase.ready) {
      mountControls();
    } else {
      var pending = document.createElement('div');
      pending.className = 'pending';
      pending.textContent = 'Готовится…';
      item.pendingEl = pending;
      article.appendChild(pending);
    }
    return item;
  }

  var readyPollTimer = null;

  function scheduleReadyPoll(delay) {
    if (!canSave || readyPollTimer) return;
    readyPollTimer = setTimeout(function () {
      readyPollTimer = null;
      pollReady();
    }, delay);
  }

  function pollReady() {
    if (!canSave) return;
    var waiting = allItems.some(function (item) { return !item.ready && !item.failed; });
    if (!waiting) return;
    fetch('/api/ready').then(function (res) {
      if (!res.ok) throw new Error('HTTP ' + res.status);
      return res.json();
    }).then(function (state) {
      var readySet = new Set(state.ready || []);
      var unavailable = new Set((state.unavailable || []).map(function (alias) {
        return String(alias).toLowerCase();
      }));
      var changed = false;
      allItems.forEach(function (item) {
        if (item.ready) return;
        if (readySet.has(item.key)) {
          if (item.mount) item.mount();
          changed = true;
        } else if (!item.failed) {
          if (unavailable.has(item.alias)) {
            item.failed = true;
            if (item.pendingEl) item.pendingEl.textContent = 'Голос недоступен в Fish Audio';
            changed = true;
          } else if (state.finished) {
            item.failed = true;
            if (item.pendingEl) item.pendingEl.textContent = 'Не сгенерировано';
            changed = true;
          }
        }
      });
      if (changed) {
        updateCounters();
        applyFilter();
      }
      var stillWaiting = allItems.some(function (item) { return !item.ready && !item.failed; });
      if (stillWaiting && !state.finished) scheduleReadyPoll(1500);
    }).catch(function () {
      var stillWaiting = allItems.some(function (item) { return !item.ready && !item.failed; });
      if (stillWaiting) scheduleReadyPoll(3000);
    });
  }

  function render() {
    voices.forEach(function (voice) {
      var section = document.createElement('section');
      section.className = 'voice';
      var head = document.createElement('div');
      head.className = 'voice-head';
      var title = document.createElement('div');
      title.className = 'voice-title';
      var h2 = document.createElement('h2');
      h2.textContent = voice.name;
      var alias = document.createElement('span');
      alias.className = 'alias mono';
      alias.textContent = voice.alias;
      title.appendChild(h2);
      title.appendChild(alias);
      var meta = document.createElement('div');
      meta.className = 'voice-meta';
      var metaBits = [Number(voice.speed).toFixed(2) + '×', Number(voice.volume).toFixed(1) + ' дБ', 'de-esser ' + voice.deess];
      if (voice.metrics && voice.metrics.letters_per_s) metaBits.push(voice.metrics.letters_per_s + ' букв/с');
      if (voice.metrics && voice.metrics.sibilance_db !== undefined && voice.metrics.sibilance_db !== null) {
        metaBits.push(voice.metrics.sibilance_db + ' дБ шип.');
      }
      meta.textContent = metaBits.join(' · ');
      head.appendChild(title);
      head.appendChild(meta);
      section.appendChild(head);
      voice.phrases.forEach(function (phrase) {
        var item = buildItem(voice, phrase);
        allItems.push(item);
        itemByKey[item.key] = item;
        section.appendChild(item.article);
      });
      voice.section = section;
      listEl.appendChild(section);
    });
    updateCounters();
    applyFilter();
    if (canSave && allItems.some(function (item) { return !item.ready; })) {
      scheduleReadyPoll(700);
    }
  }

  document.getElementById('tabs').addEventListener('click', function (event) {
    var btn = event.target.closest ? event.target.closest('button[data-filter]') : null;
    if (!btn) return;
    filter = btn.getAttribute('data-filter');
    Array.prototype.forEach.call(document.querySelectorAll('#tabs button'), function (el) {
      el.classList.toggle('active', el === btn);
    });
    applyFilter();
  });

  render();
})();
</script>
</body>
</html>
"""


# --------------------------------------------------------------------------- сервер


def _wav_lookup(base: Path, rel: str) -> Path | None:
    """Найти разрешённый WAV по относительному пути через обход файлов (без сборки пути из URL)."""
    folder, sep, rest = rel.partition("/")
    if folder not in ("app", "raw") or not sep:
        return None
    voice, sep2, filename = rest.partition("/")
    if (
        not sep2
        or not voice
        or voice in (".", "..")
        or not filename
        or filename in (".", "..")
        or "/" in filename
        or "\\" in rel
        or not filename.endswith(".wav")
    ):
        return None
    root = base / folder
    if not root.is_dir():
        return None
    for candidate in root.glob("*/*.wav"):
        if candidate.parent.name != voice or candidate.name != filename:
            continue
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if base in resolved.parents and resolved.is_file():
            return resolved
        return None
    return None


def make_handler(
    out_dir: Path,
    valid_keys: set[str] | None = None,
    *,
    run_state: dict[str, Any] | None = None,
):
    base = Path(out_dir).resolve()
    feedback_path = base / "feedback.json"
    lock = threading.Lock()
    feedback = load_feedback(feedback_path)
    page_path = base / "bench.html"

    class Handler(BaseHTTPRequestHandler):
        server_version = "FishBench/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(
            self,
            status: int,
            body: bytes = b"",
            content_type: str = "text/plain; charset=utf-8",
            headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if body:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/", "/bench.html"):
                try:
                    data = page_path.read_bytes()
                except OSError:
                    self._send(404, b"bench.html not found")
                    return
                self._send(200, data, "text/html; charset=utf-8")
                return
            if path == "/api/feedback":
                with lock:
                    items = {key: dict(value) for key, value in feedback.items()}
                self._send_json(200, {"ok": True, "items": items})
                return
            if path == "/api/ready":
                state = run_state or {}
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "ready": sorted(existing_feedback_keys(base)),
                        "finished": bool(state.get("finished")),
                        "unavailable": sorted(state.get("unavailable") or []),
                    },
                )
                return
            if path == "/feedback.json":
                try:
                    data = feedback_path.read_bytes()
                except OSError:
                    data = json.dumps({"version": 1, "items": {}}, ensure_ascii=False).encode("utf-8")
                self._send(200, data, "application/json; charset=utf-8")
                return
            rel = unquote(path).lstrip("/")
            target = _wav_lookup(base, rel)
            if target is not None:
                self._serve_wav(target)
                return
            self._send(404, b"not found")

        def _serve_wav(self, target: Path) -> None:
            try:
                data = target.read_bytes()
            except OSError:
                self._send(404, b"not found")
                return
            size = len(data)
            start = 0
            end = size - 1
            status = 200
            range_header = self.headers.get("Range")
            if range_header and range_header.startswith("bytes=") and size:
                spec = range_header[6:].split(",", 1)[0].strip()
                if "-" in spec:
                    first, last = spec.split("-", 1)
                    try:
                        if first == "":
                            suffix = int(last)
                            start = max(0, size - suffix)
                        else:
                            start = int(first)
                            end = int(last) if last else size - 1
                    except ValueError:
                        start, end = 0, size - 1
                    if start < 0 or start > end or start >= size:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, size - 1)
                    status = 206
            body = data[start : end + 1] if size else b""
            headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
            if status == 206:
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._send(status, body, "audio/wav", headers)

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path != "/api/feedback":
                self._send_json(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            if length <= 0 or length > 32768:
                self._send_json(400, {"ok": False, "error": "некорректный размер запроса"})
                return
            try:
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                self._send_json(400, {"ok": False, "error": "нужен JSON"})
                return
            nonlocal feedback
            allowed = valid_keys if valid_keys is not None else existing_feedback_keys(base)
            with lock:
                try:
                    updated = apply_feedback_update(feedback, payload, allowed)
                except KeyError as exc:
                    self._send_json(404, {"ok": False, "error": str(exc)})
                    return
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                    return
                try:
                    save_feedback(feedback_path, updated)
                except OSError as exc:
                    self._send_json(500, {"ok": False, "error": str(exc)})
                    return
                feedback = updated
                key = f"{str(payload.get('alias') or '').strip().lower()}::{str(payload.get('phrase') or '').strip().lower()}"
                item = feedback.get(key)
            self._send_json(200, {"ok": True, "item": item})

    return Handler


def existing_feedback_keys(out_dir: Path) -> set[str]:
    base = Path(out_dir)
    keys: set[str] = set()
    app_dir = base / "app"
    if not app_dir.is_dir():
        return keys
    for alias_dir in app_dir.iterdir():
        if not alias_dir.is_dir():
            continue
        alias = alias_dir.name.lower()
        for wav in alias_dir.glob("*.wav"):
            phrase = wav.stem.lower()
            if _wav_ok(wav) and _wav_ok(base / "raw" / alias / f"{phrase}.wav"):
                keys.add(f"{alias}::{phrase}")
    return keys


def start_bench_server(
    out_dir: Path,
    port: int,
    *,
    open_browser: bool = False,
    run_state: dict[str, Any] | None = None,
) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    base = Path(out_dir)
    handler = make_handler(base, None, run_state=run_state)
    server = ThreadingHTTPServer(("127.0.0.1", int(port)), handler)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.3},
        name="fish-bench-server",
        daemon=True,
    )
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001
            print(f"Не удалось открыть браузер: {exc}")
    return server, thread, url


def stop_bench_server(server: ThreadingHTTPServer, thread: threading.Thread) -> None:
    try:
        server.shutdown()
    finally:
        server.server_close()
        thread.join(timeout=3.0)


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Прослушивание голосов Fish Audio: сырой звук против звука приложения. "
            "Запросы идут последовательно с паузами, результаты кэшируются."
        )
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="папка с fish_voices.json и cloud_tts.json")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="куда складывать WAV, страницу и оценки")
    parser.add_argument("--aliases", action="append", default=[], help="алиасы голосов через запятую (можно несколько раз)")
    parser.add_argument("--limit", type=int, default=None, help="взять только первые N доступных голосов")
    parser.add_argument(
        "--set",
        dest="phrase_set",
        choices=sorted(PHRASE_SETS),
        default="screen",
        help="screen — 1 фраза на голос; details — панграмма + 3 фразы (шипящие, интонация, короткие)",
    )
    parser.add_argument("--force", action="store_true", help="перегенерировать, игнорируя кэш WAV")
    parser.add_argument("--dry-run", action="store_true", help="показать план и время без обращений к API")
    parser.add_argument("--gap-min", type=float, default=DEFAULT_GAP_MIN, help="минимальная пауза между запросами, с")
    parser.add_argument("--gap-max", type=float, default=DEFAULT_GAP_MAX, help="максимальная пауза между запросами, с")
    parser.add_argument("--breath-every", type=int, default=DEFAULT_BREATH_EVERY, help="через сколько запросов делать длинную паузу")
    parser.add_argument("--breath-sec", type=float, default=DEFAULT_BREATH_SEC, help="длинная пауза, с")
    parser.add_argument("--yes", action="store_true", help=f"не спрашивать подтверждение при >{MAX_CONFIRM_REQUESTS} запросах")
    parser.add_argument(
        "--keep-audio",
        action="store_true",
        help="не удалять сгенерированные WAV и bench.html после закрытия сервера",
    )
    parser.add_argument("--serve", action="store_true", help="поднять локальную страницу прослушивания и сохранять оценки")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="порт страницы прослушивания (127.0.0.1)")
    parser.add_argument("--open", action="store_true", help="открыть страницу в браузере (только с --serve)")
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.limit is not None and args.limit < 1:
        parser.error("--limit должен быть положительным")
    if args.gap_min < 0 or args.gap_max < 0:
        parser.error("--gap-min и --gap-max не могут быть отрицательными")
    if args.gap_max < args.gap_min:
        parser.error("--gap-max меньше --gap-min")
    if args.breath_every < 0 or args.breath_sec < 0:
        parser.error("--breath-every и --breath-sec не могут быть отрицательными")
    if not (0 <= args.port <= 65535):
        parser.error("--port должен быть от 0 до 65535")
    if args.open and not args.serve:
        parser.error("--open работает только вместе с --serve")


def _print_skipped(skipped: list[dict[str, str]], unknown: list[str]) -> None:
    if unknown:
        print(f"Нет в библиотеке Fish: {', '.join(unknown)}")
    if skipped:
        names = ", ".join(item["alias"] for item in skipped)
        print(f"Пропущены недоступные: {names}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)

    data_dir = resolve_data_dir(args.data_dir)
    cloud_path = data_dir / "cloud_tts.json"
    if not cloud_path.is_file():
        print(f"Не найден {cloud_path} — укажите --data-dir с настройками Fish Audio.")
        return 1
    cloud = CloudTtsStore(cloud_path).get()
    fish_settings = cloud.providers["fish"]

    provider = FishProvider(data_dir)
    provider.configure(fish_settings)
    out_dir = Path(args.out_dir)

    library = provider.describe()["library"]
    voices, skipped, unknown = select_voices(library, args.aliases, args.limit)
    _print_skipped(skipped, unknown)
    if not voices:
        print("Нет доступных голосов Fish для бенчмарка.")
        return 1

    phrases = [PHRASES[phrase_id] for phrase_id in PHRASE_SETS[args.phrase_set]]
    items = build_items(voices, phrases, out_dir)
    pending = pending_items(items, force=args.force)
    request_count = len(pending)
    pacing = Pacing(args.gap_min, args.gap_max, args.breath_every, args.breath_sec)
    audio_fx = load_audio_fx(data_dir)

    fx_note = f"FX {audio_fx['preset']}" if audio_fx["enabled"] else "FX выкл."
    pause_total = expected_pauses(request_count, pacing)
    total_estimate = pause_total + request_count * ASSUMED_SYNTH_SEC
    print(
        f"Fish Audio · модель {provider.model} · голосов {len(voices)} · фраз {len(phrases)} · "
        f"запросов к API {request_count} · из кэша {len(items) - request_count}"
    )
    print(
        f"Авточистка Fish + {fx_note} · пауза {args.gap_min:g}–{args.gap_max:g} с, "
        f"дыхание {args.breath_sec:g} с каждые {args.breath_every} запросов"
    )

    if args.dry_run:
        print(
            f"План: {request_count} запрос(ов) к Fish API; паузы ~{format_duration(pause_total)}; "
            f"с синтезом (~{ASSUMED_SYNTH_SEC:g} с/запрос) ~{format_duration(total_estimate)}"
        )
        print(f"Результаты: {out_dir}")
        print("Dry-run: обращения к API и запись файлов не выполнялись.")
        return 0

    if not provider.is_configured():
        print(f"Fish Audio не настроен: {provider.config_problem()}")
        return 1

    if request_count > MAX_CONFIRM_REQUESTS and not args.yes:
        print(
            f"Внимание: планируется {request_count} запросов к Fish API "
            f"(больше {MAX_CONFIRM_REQUESTS}) — это долго и расходует fair use."
        )
        try:
            answer = input("Продолжить? [y/N] ").strip().lower()
        except EOFError:
            answer = ""
        if answer not in ("y", "yes", "д", "да"):
            print("Отменено. Кэш не изменён.")
            return 1

    result: RunResult | None = None
    interrupted = False
    server: ThreadingHTTPServer | None = None
    server_thread: threading.Thread | None = None
    run_state: dict[str, Any] = {"finished": False, "unavailable": []}
    cleanup_pending = False
    cleanup_hook: Callable[[], None] | None = None

    if args.serve:
        # Страница и сервер поднимаются сразу: готовые голоса появляются на ней
        # по мере генерации, а не только после окончания всего прогона.
        initial_payload = collect_page_voices(voices, phrases, out_dir, include_pending=True)
        write_page(out_dir, initial_payload, audio_fx)
        try:
            server, server_thread, url = start_bench_server(
                out_dir, args.port, open_browser=args.open, run_state=run_state
            )
        except OSError as exc:
            print(f"Не удалось запустить сервер на 127.0.0.1:{args.port}: {exc}")
            return 1
        print(f"Страница прослушивания: {url}")
        print("Страница доступна сразу; готовые голоса появляются по мере генерации.")
        print("Ctrl+C — остановить бенчмарк и сервер.")
        if not args.keep_audio:
            cleanup_pending = True

            def _cleanup_on_exit() -> None:
                nonlocal cleanup_pending
                if cleanup_pending:
                    cleanup_pending = False
                    run_cleanup(out_dir)

            cleanup_hook = _cleanup_on_exit
            atexit.register(cleanup_hook)

    if request_count:
        try:
            result = generate_items(
                provider,
                items,
                audio_fx,
                pacing,
                force=args.force,
                rng=random.Random(),
            )
        except KeyboardInterrupt:
            interrupted = True
            print("\nПрервано; уже готовые WAV остались в кэше.")
    else:
        result = RunResult(cached=len(items))
        print("Все материалы уже в кэше — новые запросы к API не нужны.")

    if result is not None and result.unavailable:
        run_state["unavailable"] = list(result.unavailable)
    run_state["finished"] = True

    # К моменту окончания часть голосов могла стать недоступной — берём свежие
    # записи библиотеки, чтобы не оставлять их в списке как «готовится».
    fresh_library = {
        str(entry.get("alias") or "").lower(): entry
        for entry in provider.describe()["library"]
    }
    page_voices = [fresh_library.get(str(voice["alias"]).lower(), voice) for voice in voices]
    voices_payload = collect_page_voices(page_voices, phrases, out_dir, include_pending=True)
    page_path = write_page(out_dir, voices_payload, audio_fx)
    feedback_path = out_dir / "feedback.json"
    print(f"Страница: {page_path}")
    print(f"Оценки: {feedback_path}")
    if result is not None:
        print(
            f"Итого: сгенерировано {result.generated}, из кэша {result.cached}, "
            f"ошибок {result.failed}, запросов к API {result.requests}."
        )
        if result.aborted:
            print(f"Остановлено: {result.aborted}")

    if interrupted:
        cleanup_pending = False
        if cleanup_hook is not None:
            atexit.unregister(cleanup_hook)
            cleanup_hook = None
        if server is not None and server_thread is not None:
            stop_bench_server(server, server_thread)
        if args.serve:
            print(
                "Прерванная генерация: кэш WAV сохранён для продолжения; "
                "файлы удалятся при закрытии следующего сервера."
            )
        return 130

    exit_code = 1 if (result is not None and result.aborted) else 0
    if args.serve and server is not None and server_thread is not None:
        try:
            while server_thread.is_alive():
                server_thread.join(0.3)
        except KeyboardInterrupt:
            print("\nСервер остановлен.")
        finally:
            try:
                stop_bench_server(server, server_thread)
            finally:
                if cleanup_pending:
                    cleanup_pending = False
                    run_cleanup(out_dir)
                elif args.keep_audio:
                    print(f"Файлы оставлены (--keep-audio): {out_dir}")
                if cleanup_hook is not None:
                    atexit.unregister(cleanup_hook)
                    cleanup_hook = None
        return exit_code

    print("Для прослушивания и сохранения оценок запустите с --serve.")
    return exit_code


def cli() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    try:
        return main()
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(cli())
