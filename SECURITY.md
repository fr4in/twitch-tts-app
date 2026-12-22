# Security Policy

## Supported versions

Исправления безопасности выпускаются для последней опубликованной версии.

## Reporting a vulnerability

Не открывайте публичные issue с описанием уязвимости или секретов.
Используйте приватный GitHub Security Advisory в репозитории
(`Security` → `Report a vulnerability`) с шагами воспроизведения и версией
приложения.

## Что важно знать

- Приложение локальное: Twitch-токены и API-ключи облачных TTS хранятся
  только на компьютере пользователя (`data/`, `config.json`) и шифруются
  средствами Windows DPAPI. В репозиторий и релизные сборки они не попадают.
- `config.json`, `data/`, `logs/`, `users.json`, `models/`, `dist/` и
  `dist_clean/` исключены из git.
- Релизный архив собирается через `tools/release.py --build` (внутри —
  `build.ps1 -Clean`): в него попадают только `TwitchTTS.exe`, `_internal/`,
  `install_models.ps1`, `MODELS.txt` и `LICENSE`. Локальные модели и
  пользовательские данные в архив не включаются. Обычная сборка
  `dist\TwitchTTS` содержит пользовательские данные и не предназначена для
  распространения.
