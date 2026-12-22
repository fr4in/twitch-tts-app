## Что изменено

<!-- Кратко опишите изменение и связанные issue. -->

## Проверка

- [ ] `python -m pytest` (без локальных моделей тесты синтеза пропускаются)
- [ ] `cd frontend && npm run check && npm run build` (если менялся интерфейс)

## Чек-лист

- [ ] Не добавлены секреты, `config.json`, `data/`, логи, `models/` и собранные артефакты
- [ ] Если менялось поведение приложения — версия по SemVer поднята синхронно (`VERSION`, `pyproject.toml`, `tts_app/__init__.py`, `frontend/package.json`, `frontend/package-lock.json`)
