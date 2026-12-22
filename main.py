"""Точка входа Twitch TTS.

Запуск из исходников:    python main.py
Тихий старт в трей:      pythonw main.py --autostart
Только сервер (отладка): python main.py --no-window
Версия:                  python main.py --version
"""

from __future__ import annotations

import sys


def main() -> int:
    from tts_app.desktop import run_main

    return run_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
