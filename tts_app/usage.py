"""Месячный счётчик символов облачных TTS-провайдеров.

Хранится в той же SQLite-базе `data/tts.db`, что и пользователи: отдельное
соединение с WAL-режимом и собственным lock. Считаются только успешные
запросы к character-billed провайдерам; месяц — локальный календарный.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


class CharUsageStore:
    def __init__(
        self,
        db_path: Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock or datetime.now
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cloud_char_usage (
                    month TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    chars INTEGER NOT NULL DEFAULT 0,
                    warned_80 INTEGER NOT NULL DEFAULT 0,
                    warned_100 INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (month, provider_id)
                )
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _month(self, month: str | None = None) -> str:
        return str(month) if month else self._clock().strftime("%Y-%m")

    @staticmethod
    def _evaluate(
        chars: int,
        limit: int,
        warned_80: bool,
        warned_100: bool,
    ) -> tuple[bool, bool, bool, bool]:
        new_80 = False
        new_100 = False
        if limit > 0:
            if chars * 5 >= limit * 4 and not warned_80:
                warned_80 = True
                new_80 = True
            if chars >= limit and not warned_100:
                warned_100 = True
                new_100 = True
        return warned_80, warned_100, new_80, new_100

    @staticmethod
    def _payload(
        month: str,
        provider_id: str,
        chars: int,
        limit: int,
        warned_80: bool,
        warned_100: bool,
        *,
        new_80: bool = False,
        new_100: bool = False,
    ) -> dict[str, Any]:
        percent = round(chars / limit * 100.0, 1) if limit > 0 else None
        remaining = max(0, limit - chars) if limit > 0 else None
        return {
            "month": month,
            "provider_id": provider_id,
            "chars": int(chars),
            "limit": int(limit),
            "percent": percent,
            "remaining": remaining,
            "over_limit": bool(limit > 0 and chars >= limit),
            "warned_80": bool(warned_80),
            "warned_100": bool(warned_100),
            "new_warn_80": bool(new_80),
            "new_warn_100": bool(new_100),
        }

    def _fetch(self, month: str, provider_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT chars, warned_80, warned_100 FROM cloud_char_usage "
            "WHERE month = ? AND provider_id = ?",
            (month, provider_id),
        ).fetchone()

    def _write(
        self,
        month: str,
        provider_id: str,
        chars: int,
        warned_80: bool,
        warned_100: bool,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO cloud_char_usage
                (month, provider_id, chars, warned_80, warned_100, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(month, provider_id) DO UPDATE SET
                chars = excluded.chars,
                warned_80 = excluded.warned_80,
                warned_100 = excluded.warned_100,
                updated_at = excluded.updated_at
            """,
            (
                month,
                provider_id,
                int(chars),
                int(bool(warned_80)),
                int(bool(warned_100)),
                time.time(),
            ),
        )
        self._conn.commit()

    def snapshot(
        self,
        provider_id: str,
        limit: int = 0,
        *,
        month: str | None = None,
    ) -> dict[str, Any]:
        month_key = self._month(month)
        with self._lock:
            row = self._fetch(month_key, provider_id)
        if row is None:
            chars, warned_80, warned_100 = 0, False, False
        else:
            chars = int(row["chars"] or 0)
            warned_80 = bool(row["warned_80"])
            warned_100 = bool(row["warned_100"])
        return self._payload(
            month_key,
            provider_id,
            chars,
            int(limit),
            warned_80,
            warned_100,
        )

    def preflight(
        self,
        provider_id: str,
        limit: int = 0,
        *,
        month: str | None = None,
    ) -> dict[str, Any]:
        """Проверить лимит; при необходимости разово зафиксировать порог."""
        month_key = self._month(month)
        with self._lock:
            row = self._fetch(month_key, provider_id)
            if row is None:
                chars, warned_80, warned_100 = 0, False, False
            else:
                chars = int(row["chars"] or 0)
                warned_80 = bool(row["warned_80"])
                warned_100 = bool(row["warned_100"])
            warned_80, warned_100, new_80, new_100 = self._evaluate(
                chars,
                int(limit),
                warned_80,
                warned_100,
            )
            if new_80 or new_100:
                self._write(month_key, provider_id, chars, warned_80, warned_100)
        return self._payload(
            month_key,
            provider_id,
            chars,
            int(limit),
            warned_80,
            warned_100,
            new_80=new_80,
            new_100=new_100,
        )

    def add_chars(
        self,
        provider_id: str,
        count: int,
        limit: int = 0,
        *,
        month: str | None = None,
    ) -> dict[str, Any]:
        chars_add = int(count)
        if chars_add < 0:
            raise ValueError("количество символов не может быть отрицательным")
        month_key = self._month(month)
        with self._lock:
            row = self._fetch(month_key, provider_id)
            if row is None:
                chars, warned_80, warned_100 = 0, False, False
            else:
                chars = int(row["chars"] or 0)
                warned_80 = bool(row["warned_80"])
                warned_100 = bool(row["warned_100"])
            chars += chars_add
            warned_80, warned_100, new_80, new_100 = self._evaluate(
                chars,
                int(limit),
                warned_80,
                warned_100,
            )
            self._write(month_key, provider_id, chars, warned_80, warned_100)
        return self._payload(
            month_key,
            provider_id,
            chars,
            int(limit),
            warned_80,
            warned_100,
            new_80=new_80,
            new_100=new_100,
        )

    def reconcile_limit(
        self,
        provider_id: str,
        limit: int,
        *,
        month: str | None = None,
    ) -> None:
        """Сбросить флаги порогов, если после смены лимита usage ниже них."""
        month_key = self._month(month)
        limit_value = int(limit)
        with self._lock:
            row = self._fetch(month_key, provider_id)
            if row is None:
                return
            chars = int(row["chars"] or 0)
            warned_80 = bool(row["warned_80"])
            warned_100 = bool(row["warned_100"])
            if limit_value <= 0:
                new_80 = False
                new_100 = False
            else:
                new_80 = warned_80 and chars * 5 >= limit_value * 4
                new_100 = warned_100 and chars >= limit_value
            if new_80 != warned_80 or new_100 != warned_100:
                self._write(month_key, provider_id, chars, new_80, new_100)
