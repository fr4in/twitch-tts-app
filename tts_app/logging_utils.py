"""Логи: кольцевой буфер для панели, SSE и файл с ротацией."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Callable

from .secrets import MaskSecretsFilter

LOG_FORMAT = "%(asctime)s %(levelname)s %(message)s"
DATE_FORMAT = "%H:%M:%S"


class RingLogHandler(logging.Handler):
    def __init__(self, maxlen: int = 500, on_record: Callable[[dict], None] | None = None):
        super().__init__(level=logging.INFO)
        self.records: deque[dict] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self.on_record = on_record

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        item = {
            "ts": record.created,
            "time": time.strftime("%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname.lower(),
            "message": message,
        }
        with self._lock:
            self.records.append(item)
        callback = self.on_record
        if callback is not None:
            try:
                callback(item)
            except Exception:
                pass

    def snapshot(self, limit: int = 300) -> list[dict]:
        with self._lock:
            items = list(self.records)
        if limit > 0:
            items = items[-limit:]
        return items


def make_logger(ring: RingLogHandler | None = None, logs_dir: Path | None = None) -> logging.Logger:
    logger = logging.getLogger("tts_app")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    mask_filter = MaskSecretsFilter()

    if ring is not None:
        ring.setFormatter(formatter)
        ring.addFilter(mask_filter)
        logger.addHandler(ring)

    console = logging.StreamHandler()
    console.setFormatter(formatter)
    console.addFilter(mask_filter)
    logger.addHandler(console)

    if logs_dir is not None:
        logs_dir = Path(logs_dir)
        logs_dir.mkdir(parents=True, exist_ok=True)
        try:
            file_handler = RotatingFileHandler(
                logs_dir / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
            )
            file_handler.setFormatter(formatter)
            file_handler.addFilter(mask_filter)
            logger.addHandler(file_handler)
        except OSError:
            pass

    return logger
