"""Хранилище пользователей: whitelist, персональные голоса, «кто уже писал».

SQLite (stdlib) вместо users.json: переживает перезапуск, транзакции,
не перезаписывается целиком при каждом изменении.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

from .models import UserEntry
from .voice_aliases import normalize_voice_alias

log = logging.getLogger("tts_app")

VALID_LEVELS = ("whitelist", "all", "subscriber", "vip", "mod", "broadcaster")


def _clean_nick(nick: str) -> str:
    return str(nick or "").strip().lstrip("#@").lower()


class UserStore:
    def __init__(self, db_path: Path):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS whitelist (
                    nick TEXT PRIMARY KEY,
                    level TEXT NOT NULL DEFAULT 'whitelist',
                    voice TEXT,
                    speak_nick INTEGER NOT NULL DEFAULT 0,
                    no_command INTEGER NOT NULL DEFAULT 0,
                    blocked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            columns = {
                str(row["name"])
                for row in self._conn.execute("PRAGMA table_info(whitelist)").fetchall()
            }
            if "blocked" not in columns:
                self._conn.execute(
                    "ALTER TABLE whitelist ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chatters (
                    nick TEXT PRIMARY KEY,
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL
                )
                """
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    @staticmethod
    def _row_to_user(row: sqlite3.Row) -> UserEntry:
        return UserEntry(
            nick=row["nick"],
            level=row["level"] or "whitelist",
            voice=row["voice"],
            speak_nick=bool(row["speak_nick"]),
            no_command=bool(row["no_command"]),
            blocked=bool(row["blocked"]),
        )

    def list_users(self) -> list[UserEntry]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM whitelist ORDER BY nick").fetchall()
        return [self._row_to_user(row) for row in rows]

    def list_recent_chatters(self, limit: int = 300) -> list[str]:
        """Ники из чата, сначала недавно активные (для подсказок при вводе)."""
        safe_limit = max(1, min(int(limit), 1000))
        with self._lock:
            rows = self._conn.execute(
                "SELECT nick FROM chatters ORDER BY last_seen DESC, nick ASC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [str(row["nick"]) for row in rows]

    def get_user(self, nick: str) -> Optional[UserEntry]:
        key = _clean_nick(nick)
        if not key:
            return None
        with self._lock:
            row = self._conn.execute("SELECT * FROM whitelist WHERE nick = ?", (key,)).fetchone()
        return self._row_to_user(row) if row else None

    def set_user(
        self,
        nick: str,
        level: str = "whitelist",
        voice: Optional[str] = None,
        speak_nick: bool = False,
        no_command: bool = False,
        blocked: bool = False,
    ) -> UserEntry:
        key = _clean_nick(nick)
        if not key:
            raise ValueError("пустой ник")
        level = str(level or "whitelist").strip().lower()
        if level not in VALID_LEVELS:
            raise ValueError(f"неизвестный уровень: {level}")
        voice_value = normalize_voice_alias(voice) or None
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO whitelist(nick, level, voice, speak_nick, no_command, blocked)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(nick) DO UPDATE SET
                    level = excluded.level,
                    voice = excluded.voice,
                    speak_nick = excluded.speak_nick,
                    no_command = excluded.no_command,
                    blocked = excluded.blocked
                """,
                (
                    key,
                    level,
                    voice_value,
                    int(bool(speak_nick)),
                    int(bool(no_command)),
                    int(bool(blocked)),
                ),
            )
            self._conn.commit()
        return UserEntry(
            key,
            level,
            voice_value,
            bool(speak_nick),
            bool(no_command),
            bool(blocked),
        )

    def remove_user(self, nick: str) -> bool:
        key = _clean_nick(nick)
        if not key:
            return False
        with self._lock:
            cur = self._conn.execute("DELETE FROM whitelist WHERE nick = ?", (key,))
            self._conn.commit()
        return cur.rowcount > 0

    def mark_chatter_seen(self, nick: str, now: float | None = None) -> bool:
        """Отметить сообщение зрителя. True — если этот ник видим впервые."""
        key = _clean_nick(nick)
        if not key:
            return False
        ts = time.time() if now is None else float(now)
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO chatters(nick, first_seen, last_seen) VALUES (?, ?, ?)",
                (key, ts, ts),
            )
            if cur.rowcount > 0:
                self._conn.commit()
                return True
            self._conn.execute("UPDATE chatters SET last_seen = ? WHERE nick = ?", (ts, key))
            self._conn.commit()
            return False

    def _meta_get(self, key: str) -> Optional[str]:
        row = self._conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def _meta_set(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()

    def migrate_legacy(self, legacy_path: Path) -> int:
        """Один раз импортировать старый users.json (whitelist)."""
        with self._lock:
            if self._meta_get("legacy_users_migrated") == "1":
                return 0
            path = Path(legacy_path)
            if not path.exists():
                self._meta_set("legacy_users_migrated", "1")
                return 0
            imported = 0
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                whitelist = raw.get("whitelist", {}) if isinstance(raw, dict) else {}
                if isinstance(whitelist, dict):
                    for nick, entry in whitelist.items():
                        key = _clean_nick(nick)
                        if not key:
                            continue
                        if isinstance(entry, dict):
                            level = str(entry.get("level") or "whitelist").lower()
                            if level not in VALID_LEVELS:
                                level = "whitelist"
                            voice_raw = entry.get("voice")
                            if voice_raw is None and isinstance(entry.get("voices"), list) and entry["voices"]:
                                voice_raw = entry["voices"][0]
                            voice = normalize_voice_alias(voice_raw) or None
                            speak_nick = bool(entry.get("speak_nick", False))
                            no_command = bool(entry.get("no_command", False))
                        else:
                            level, voice, speak_nick, no_command = "whitelist", None, False, False
                        cur = self._conn.execute(
                            """
                            INSERT OR IGNORE INTO whitelist(nick, level, voice, speak_nick, no_command)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (key, level, voice, int(speak_nick), int(no_command)),
                        )
                        if cur.rowcount > 0:
                            imported += 1
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    ("legacy_users_migrated", "1"),
                )
                self._conn.commit()
            except Exception as exc:  # noqa: BLE001
                self._conn.rollback()
                log.warning("[пользователи] не удалось импортировать %s: %s", path.name, exc)
                return 0
            return imported
