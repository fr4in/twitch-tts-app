"""Сохранение резервной копии повреждённого JSON-файла с настройками."""

from __future__ import annotations

import shutil
import time
from pathlib import Path


def backup_broken_file(path: Path) -> Path | None:
    """Скопировать повреждённый файл рядом как *.broken-<timestamp>."""
    path = Path(path)
    try:
        if not path.exists():
            return None
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = path.with_name(f"{path.name}.broken-{stamp}")
        target = base
        suffix = 1
        while target.exists():
            target = base.with_name(f"{base.name}-{suffix}")
            suffix += 1
        shutil.copy2(path, target)
        return target
    except OSError:
        return None
