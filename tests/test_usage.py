from __future__ import annotations

from datetime import datetime
from pathlib import Path

from tts_app.usage import CharUsageStore


def test_usage_accumulates_per_provider_month_and_persists(tmp_path: Path) -> None:
    now = {"value": datetime(2026, 12, 15, 12, 0)}
    db_path = tmp_path / "tts.db"
    store = CharUsageStore(db_path, clock=lambda: now["value"])

    initial = store.snapshot("google", 1000)
    assert initial["month"] == "2026-12"
    assert initial["chars"] == 0
    assert initial["percent"] == 0.0

    first = store.add_chars("google", 300, limit=1000)
    assert first["chars"] == 300 and first["percent"] == 30.0
    assert first["new_warn_80"] is False and first["new_warn_100"] is False

    second = store.add_chars("google", 500, limit=1000)
    assert second["chars"] == 800
    assert second["new_warn_80"] is True and second["new_warn_100"] is False

    third = store.add_chars("google", 50, limit=1000)
    assert third["chars"] == 850 and third["new_warn_80"] is False

    other = store.add_chars("yandex", 100, limit=1000)
    assert other["chars"] == 100

    now["value"] = datetime(2027, 1, 2, 9, 0)
    assert store.snapshot("google", 1000)["month"] == "2027-01"
    assert store.snapshot("google", 1000)["chars"] == 0
    assert store.snapshot("yandex", 1000)["chars"] == 0

    now["value"] = datetime(2026, 12, 20, 9, 0)
    snap = store.snapshot("google", 1000)
    assert snap["chars"] == 850 and snap["warned_80"] is True
    assert snap["warned_100"] is False
    assert snap["remaining"] == 150

    store.close()
    reopened = CharUsageStore(db_path, clock=lambda: now["value"])
    persisted = reopened.snapshot("google", 1000)
    assert persisted["chars"] == 850
    assert persisted["warned_80"] is True
    reopened.close()


def test_usage_warn_100_once_and_preflight(tmp_path: Path) -> None:
    store = CharUsageStore(tmp_path / "tts.db")
    first = store.add_chars("azure", 750, limit=1000)
    assert first["new_warn_80"] is False and first["new_warn_100"] is False

    second = store.add_chars("azure", 250, limit=1000)
    assert second["chars"] == 1000
    assert second["new_warn_80"] is True
    assert second["new_warn_100"] is True
    assert second["over_limit"] is True
    assert second["percent"] == 100.0

    third = store.add_chars("azure", 10, limit=1000)
    assert third["chars"] == 1010
    assert third["new_warn_80"] is False and third["new_warn_100"] is False
    assert third["over_limit"] is True

    check = store.preflight("azure", 1000)
    assert check["over_limit"] is True
    assert check["new_warn_80"] is False and check["new_warn_100"] is False
    store.close()


def test_usage_preflight_marks_flags_after_limit_lowered(tmp_path: Path) -> None:
    store = CharUsageStore(tmp_path / "tts.db")
    store.add_chars("google", 900, limit=0)

    check = store.preflight("google", 1000)
    assert check["over_limit"] is False
    assert check["new_warn_80"] is True
    assert check["new_warn_100"] is False

    lowered = store.preflight("google", 800)
    assert lowered["over_limit"] is True
    assert lowered["new_warn_80"] is False
    assert lowered["new_warn_100"] is True
    store.close()


def test_usage_reconcile_limit_resets_only_crossed_back_flags(tmp_path: Path) -> None:
    store = CharUsageStore(tmp_path / "tts.db")
    store.add_chars("fish", 1000, limit=1000)
    assert store.snapshot("fish", 1000)["warned_80"] is True
    assert store.snapshot("fish", 1000)["warned_100"] is True

    # 1000 из 1100 — всё ещё выше 80%, но ниже 100%: сбрасываем только 100%.
    store.reconcile_limit("fish", 1100)
    snap = store.snapshot("fish", 1100)
    assert snap["warned_80"] is True
    assert snap["warned_100"] is False

    # 1000 из 2000 — ниже обоих порогов: сбрасываем оба.
    store.reconcile_limit("fish", 2000)
    snap = store.snapshot("fish", 2000)
    assert snap["warned_80"] is False and snap["warned_100"] is False

    again = store.add_chars("fish", 600, limit=2000)
    assert again["chars"] == 1600
    assert again["new_warn_80"] is True and again["new_warn_100"] is False

    store.reconcile_limit("fish", 0)
    snap = store.snapshot("fish", 0)
    assert snap["warned_80"] is False and snap["warned_100"] is False
    store.close()
