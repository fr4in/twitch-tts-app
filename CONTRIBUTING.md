# Contributing

Проект личный и развивается с использованием ИИ-ассистента. Issues и pull
requests рассматриваются по возможности, без гарантий сроков и поддержки.

## Локальная проверка

```powershell
# зависимости для тестов и сборки
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt

# Python-тесты и линтер
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe -m ruff check .

# фронтенд
cd frontend
npm run check
npm test
npm run build
```

Тесты, которым нужны реальные модели для синтеза, автоматически пропускаются,
если локальные модели не установлены. Для полного прогона скачайте модели:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\install_models.ps1
```

## Правила изменений

- Один логический коммит — одно изменение; сообщения в conventional-стиле
  (`feat:`, `fix:`, `docs:`, ...).
- Версия по SemVer: `PATCH` — багфиксы, `MINOR` — новые возможности,
  `MAJOR` — несовместимые изменения. Версия меняется синхронно в `VERSION`,
  `tts_app/__init__.py`, `pyproject.toml`, `frontend/package.json` и
  `frontend/package-lock.json`; после бампа пересобираются фронтенд и EXE.
- Релизный коммит получает тег `vX.Y.Z`.
- Не добавляйте секреты, `config.json`, `data/`, логи, модели и собранные
  артефакты в git.
- Релизный архив и `update.json` готовятся через
  `.\.venv\Scripts\python.exe tools\release.py --build`; локальные модели в
  архив не попадают.
