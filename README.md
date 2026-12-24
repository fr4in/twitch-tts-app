<div align="center">

# Twitch TTS

**Локальная и облачная озвучка чата Twitch для Windows**

EventSub WebSocket · Supertonic 3 & Piper (ONNX) · OBS Overlay · WebView2

![Windows](https://img.shields.io/badge/Windows-10%2F11-0078D6?style=flat-square&logo=windows&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)
![Frontend](https://img.shields.io/badge/Frontend-Svelte%205-FF3E00?style=flat-square&logo=svelte&logoColor=white)
[![CI](https://github.com/fr4in/twitch-tts-app/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/fr4in/twitch-tts-app/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/demo-GitHub%20Pages-9146ff?style=flat-square&logo=github)](https://fr4in.github.io/twitch-tts-app/)

</div>

![Интерфейс Twitch TTS](docs/screenshot.png)

---

Утилита для озвучки чата Twitch. Читает сообщения через **EventSub WebSocket** (плюс авторизованный IRC для точного тега `first-msg`), синтезирует речь локально (**Supertonic 3** или **Piper** через ONNX Runtime, без `torch`) либо через облачные сервисы и выводит звук на устройство Windows или в **OBS Browser Source**. Управляется через панель в окне WebView2 с иконкой в трее.

Архитектура и потоки данных: [docs/architecture.md](docs/architecture.md).

**Живая демка панели:** [fr4in.github.io/twitch-tts-app](https://fr4in.github.io/twitch-tts-app/) — интерактивный интерфейс с демо-данными в браузере (без реального Twitch и облачного TTS; кнопка проверки голоса использует системный синтез браузера).

## Быстрый старт

1. Откройте [Releases](https://github.com/fr4in/twitch-tts-app/releases/latest) и скачайте `TwitchTTS-vX.Y.Z-win64.zip`.
2. Распакуйте архив в отдельную папку с доступом на запись (не в `Program Files`) и запустите `TwitchTTS.exe` — Python и Node.js не нужны.
3. В приложении откройте **Настройки → Вход в Twitch** и нажмите **«Войти с Twitch»**, затем подтвердите вход на `twitch.tv/activate`.
4. Локальные голоса необязательны: без них работают облачные TTS-сервисы, а для 15 локальных голосов выполните команду из раздела **«Модели и облачный TTS»** ниже (подсказка также появится в разделе «Голоса»).

`TwitchTTS.exe` не подписан цифровым сертификатом, поэтому Windows SmartScreen может показать предупреждение — выберите «Подробнее» → «Выполнить в любом случае».

## Возможности

| Раздел | Что внутри |
| :--- | :--- |
| **Чат и правила** | Команда `!tts` (настраивается), `!tts <голос> текст`, роли (`all`, `subscriber`, `vip`, `mod`, `broadcaster`; «Все зрители» открывает доступ всем, остальные тумблеры — отдельным ролям), whitelist, персональные голоса, префикс «ник пишет:» (лично, по ролям или всем), запрет озвучки отдельным пользователям (с командой и без, сильнее ролей/whitelist), подсказки ников из чата с дополнением по Tab в «Пользователях», фильтры сообщений: ответы и @упоминания других зрителей (с исключением для стримера), смайлы Twitch и наборов 7TV/BTTV/FFZ (коды из одних кириллических букв вроде «ВСЁ» считаются словами), Unicode-эмодзи при включённом фильтре смайлов, стоп-слова, спам повторами слов, смайлов, фраз и сообщений; неозвученные слова в очереди и истории зачёркнуты, в логе — пометка «не озвучено» |
| **Режимы** | Озвучка по команде, все сообщения без команды (с учётом доступа ролей) или только первое сообщение зрителя (в обход ролей); голос первого сообщения не перекрывает явный `!tts <голос>` и персональный голос |
| **Защита** | Кулдауны, лимиты длины и очереди, фильтры спама и нежелательных сообщений до кулдауна и очереди, пауза и ограничение отставания при быстром чате, видимые причины намеренных пропусков, автоостановка при серии ошибок синтеза |
| **Голоса** | 15 локальных голосов (10 Supertonic 3 с настройкой скорости + 5 Piper) и случайный выбор из всех доступных; подсказка с командой установки, если модели ещё не скачаны |
| **Облачный TTS** | Подключение внешних провайдеров с резервным переключением на локальный голос при сбое |
| **Звук и контроль** | Пост-обработка речи (по умолчанию выключена), A/B-прослушивание, замеры синтеза и очереди, предупреждения о медленном синтезе (очередь показывается пассивно) |
| **Приложение** | Панель (обзор, голоса, пользователи, очередь, логи SSE, настройки), защита от второго экземпляра, проверка и установка обновлений с GitHub, миграция `config.json` / `users.json` |

## Запуск из исходников

Требования: **Windows 10/11**, **Python 3.12**, **Node.js 22+** (нужен только для сборки панели).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# сборка фронтенда (один раз и после правок в frontend/)
cd frontend
npm install
npm run build
cd ..

# запуск
.\.venv\Scripts\python.exe main.py
```

Локальные модели TTS в репозиторий не входят — как их поставить, см. раздел **«Модели и облачный TTS»** ниже. После запуска откроется окно приложения; та же панель доступна в браузере по адресу `http://127.0.0.1:52741/`.

| Команда | Режим |
| :--- | :--- |
| `.\.venv\Scripts\python.exe main.py` | Окно приложения + трей |
| `.\.venv\Scripts\pythonw.exe main.py --autostart` | Тихий старт в трей (для автозапуска Windows) |
| `.\.venv\Scripts\python.exe main.py --no-window` | Только сервер (отладка) |
| `.\.venv\Scripts\python.exe main.py --version` | Вывести версию приложения |

## Вход в Twitch

Авторизация работает через **Device Code Flow** — Redirect URL и локальный callback не нужны.

1. Откройте **Настройки → Вход в Twitch** и нажмите **«Войти с Twitch»**.
2. В браузере откроется `twitch.tv/activate` — подтвердите вход с правами `user:read:chat` (EventSub) и `chat:read` (IRC для тега `first-msg`).

По умолчанию используется публичный Client ID проекта (без Client Secret). Токены хранятся в `data/tokens.json` в зашифрованном виде (Windows DPAPI). Refresh-токен у публичного клиента живёт 30 дней и продлевается при каждом обновлении, пока приложение запущено (в том числе в трее).

<details>
<summary><b>Своё конфиденциальное приложение (опционально)</b></summary>

<br>

Публичный Client ID виден всем, поэтому при желании можно подключить собственное приложение с Client Secret — без секрета чужой подтверждённый код устройства не обменяется на токен.

1. Создайте приложение в [Twitch Developer Console](https://dev.twitch.tv/console/apps) с типом **Confidential**. Redirect URL консоль может требовать для сохранения — подойдёт любой HTTPS-адрес. Создайте Client Secret.
2. Укажите Client ID и Client Secret в **Настройки → Вход в Twitch → «Своё приложение (для разработчиков)»** и сохраните.
3. Войдите заново. Секрет хранится в `config.json` (DPAPI) и не возвращается в API и логи.

Кнопка **«Использовать приложение проекта»** возвращает публичный Client ID и удаляет секрет.

</details>

Статус подключения отображается в панели и в трее. При обрыве переподключение идёт автоматически с backoff (пропущенные за время офлайна сообщения Twitch не доставляет).

## Вывод звука и OBS

- **OBS Overlay (рекомендуется):** выберите в **Настройки → Звук** режим **OBS Overlay** и добавьте в OBS источник **Browser Source** с адресом `http://127.0.0.1:52741/overlay` (синхронизация с панелью по SSE).
- **Устройство вывода / VB-Cable:** выберите системные колонки, наушники или `CABLE Input`. Для VB-Cable добавьте в OBS **Audio Input Capture** (`CABLE Output`); для прямого захвата — **Application Audio Capture** (`TwitchTTS.exe` или `python.exe`).

## Хоткеи и автозапуск

- **Хоткеи** (`RegisterHotKey`): по умолчанию выключены, комбинации пустые. Включите их в **Настройки → Глобальные хоткеи** и назначьте свои сочетания (например, `kp_5` — старт, `kp_6` — стоп, `kp_3` — пропуск); конфликты с другими программами пишутся в лог.
- **Автозапуск:** тумблер в **Настройки → Автозапуск** добавляет запись в `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` с флагом `--autostart` (права администратора не нужны).

## Модели и облачный TTS

Локальные модели в релизный архив и git **не входят** (около 0,7 ГБ). Без них доступны только облачные TTS-сервисы. Чтобы включить 15 локальных голосов, откройте PowerShell в папке с `TwitchTTS.exe` (или в корне репозитория при запуске из исходников) и выполните одну команду:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install_models.ps1
```

В репозитории скрипт лежит в `tools\install_models.ps1`:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\install_models.ps1
```

Скрипт работает на встроенном Windows PowerShell 5.1 и не требует Python: скачивает закреплённые версии файлов с Hugging Face, проверяет SHA-256 каждого файла, кладёт их в `models\` рядом с exe и пропускает уже установленные файлы. Если существующий файл не совпадает с закреплённой версией, скрипт перечислит его и завершится с ненулевым кодом — перекачайте такой файл с `-Force` (текущие файлы будут заменены). После установки перезапустите приложение. Параметры: `-Only supertonic`, `-Only piper`, `-Force`, `-ModelsDir <путь>`.

На тестовом CPU медиана синтеза Piper составила ~98 мс против ~1368 мс у Supertonic 3 на одних и тех же 20 фразах (~14×). Piper лучше подходит для активного чата; Supertonic 3 остаётся альтернативным набором голосов. Цифры зависят от машины.

**Почему это безопасно:**

- Модели необязательны и скачиваются только вручную. `install_models.ps1` — обычный текстовый скрипт из комплекта; из официальных репозиториев Hugging Face ([Supertonic 3](https://huggingface.co/supertone-oss-archive/supertonic-3), [Piper](https://huggingface.co/rhasspy/piper-voices)) загружаются только файлы моделей (ONNX/JSON и карточки лицензий/`LICENSE`), среди них нет `.exe`, `.dll` и установщиков. Каждый файл сверяется по SHA-256.
- В систему и реестр ничего не устанавливается, данные никуда не отправляются: файлы сохраняются в папку `models\` рядом с приложением, её можно удалить в любой момент.
- `-ExecutionPolicy Bypass` разрешает запуск только этой команды и не меняет политику PowerShell в системе.

Если модели не найдены или не хватает части голосов, в разделе **«Голоса»** показывается компактный блок с той же командой, кнопкой **«Скопировать»**, списком недостающих голосов, кратким пояснением безопасности и ссылками на источники. Когда все 15 голосов на месте, блок скрывается.

Итоговая структура:

```text
models/
├─ supertonic-3/   # config.json, LICENSE, onnx/ (tts.json, unicode_indexer.json, 4 ONNX-модели), voice_styles/F1..F5, M1..M5 (~383 МБ)
└─ piper/          # ru_RU-{natasha,irina,ruslan,dmitri,denis}-medium.onnx (+ .onnx.json, .MODEL_CARD) (~60 МБ на голос)
```

| Модель / голос | Источник | Лицензия (по файлам в источнике) |
| :--- | :--- | :--- |
| Supertonic 3 (10 голосов) | [supertone-oss-archive/supertonic-3](https://huggingface.co/supertone-oss-archive/supertonic-3) | OpenRAIL-M (`models\supertonic-3\LICENSE`) |
| Piper `natasha` | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main/ru/ru_RU/natasha/medium) | CC BY 4.0 (SOVA TTS) |
| Piper `dmitri`, `denis` | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main/ru/ru_RU) | CC0 |
| Piper `ruslan` | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main/ru/ru_RU/ruslan/medium) | CC BY-NC-SA 4.0 |
| Piper `irina` | [rhasspy/piper-voices](https://huggingface.co/rhasspy/piper-voices/tree/main/ru/ru_RU/irina/medium) | в `MODEL_CARD` не указана (`Unknown`) |

Точные URL с закреплёнными коммитами и SHA-256 перечислены в `tools\install_models.ps1`; полные карточки голосов Piper сохраняются рядом с моделями (`*.MODEL_CARD`).

**Облачные сервисы** (Fish Audio, ElevenLabs, OpenAI, Google Cloud TTS, Azure Speech, Edge TTS, Yandex SpeechKit) настраиваются в **Настройки → Облачные TTS-сервисы**. Ключи хранятся локально в `data/cloud_tts.json` и не попадают в `config.json`, логи и ответы API. Голоса подключаются в разделе **Голоса** (алиасы вида `fish_<имя>`, `elevenlabs_<имя>`, `openai_alloy`). Перед синтезом текст сообщения нормализуется: склеиваются разряды чисел (`1 500` → `1500`), раскрываются даты, проценты, валюты, единицы и популярные сокращения; в «Очереди» и «Логах» остаётся исходный текст. Словарь сокращений (`_SLANG` в `tts_app/text_norm.py`) открытый — пополняется только теми словами, которые TTS реально читает неправильно.

Для провайдеров с оплатой по символам (Fish, ElevenLabs, Google, Azure, Yandex) можно задать месячный лимит символов и видеть текущий расход за локальный календарный месяц. На 80% лимита пишется разовое предупреждение в лог; на 100% при включённом автопереходе фраза звучит выбранным бесплатным голосом (локальным или Edge), без автоперехода — предупреждение и продолжение работы. Опциональный in-memory кэш коротких фраз (до 128 фраз / ~20 МБ, по умолчанию выключен) экономит квоты платных провайдеров и сбрасывается при перезапуске и смене настроек.

Бесплатные лимиты (на декабрь 2026; актуальные условия проверяйте в личном кабинете):

- **Google Cloud TTS** — 4 млн символов Standard и 4 млн WaveNet, 1 млн Chirp 3: HD в месяц; нужен включённый биллинг, сверх лимита списывается плата.
- **ElevenLabs** — на бесплатном тарифе 10 тыс. кредитов в месяц; коммерческое использование ограничено условиями сервиса.
- **Edge TTS** — бесплатно, без ключа и регистрации (неофициальный протокол).

**Локальный TTS-сервер (экспериментально)** — отдельно запущенный сервер с OpenAI-совместимым `POST /v1/audio/speech` (например, VoxCPM2 или ZONOS3-Mini GGUF). Настраивается в **Настройки → Облачные TTS-сервисы → Локальный TTS-сервер**: адрес (`http://127.0.0.1`/`http://localhost` или внешний `https://`), модель, голос и необязательный API-ключ. Приложение не содержит `torch`/CUDA и не запускает модель само; при недоступности сервера сработает резервный локальный голос. Контракт API, ограничения и рекомендации — в [docs/local-tts-server.md](docs/local-tts-server.md).

<details>
<summary><b>Утилита бенчмарка голосов Fish Audio</b></summary>

<br>

Для Fish Audio включена авто-чистка и калибровка голосов (ручные настройки имеют приоритет); недоступные модели автоматически скрываются в отдельный список. Чтобы сравнить сырой и обработанный звук Fish:

```powershell
# план без обращений к API
.\.venv\Scripts\python.exe tools\fish_benchmark.py --data-dir dist\TwitchTTS\data --dry-run

# скрининг и локальная страница прослушивания
.\.venv\Scripts\python.exe tools\fish_benchmark.py --data-dir dist\TwitchTTS\data --serve
```

</details>

## Сборка и тесты

```powershell
.\build.ps1                           # сборка dist\TwitchTTS\TwitchTTS.exe (frontend + PyInstaller)
.\build.ps1 -Clean                    # чистая сборка dist_clean\TwitchTTS без config/data/logs/models
.\.venv\Scripts\python.exe tools\release.py --build --notes-ru "Что нового"  # релизный архив + update.json
.\.venv\Scripts\python.exe -m ruff check .  # линтер Python
.\.venv\Scripts\python.exe -m pytest  # тесты (без models/ тесты реального синтеза пропускаются)
cd frontend; npm test; cd ..          # Vitest на чистых функциях фронтенда
```

Для тестов и сборки exe нужны dev-зависимости из `requirements-dev.txt` — `build.ps1` устанавливает их сам.

Релизный архив `dist_release\TwitchTTS-vX.Y.Z-win64.zip` содержит `TwitchTTS.exe`, `_internal\`, `install_models.ps1`, `MODELS.txt` и `LICENSE`; локальные модели в него не попадают. CI (`.github/workflows/ci.yml`) на `windows-latest` собирает фронтенд, запускает `svelte-check` и `pytest` без локальных моделей.

<details>
<summary><b>Структура проекта</b></summary>

<br>

```text
main.py                     # точка входа
tts_app/
  config.py                 # Pydantic-настройки, миграция v1 → v2, атомарная запись
  users.py                  # SQLite: whitelist, персональные голоса, first-seen
  rules.py                  # роли, кулдауны, лимиты, выбор голоса
  text_norm.py              # нормализация текста перед TTS: числа, даты, единицы, сленг
  service.py                # ядро: EventSub → правила → очередь → синтез → звук
  updater.py                # проверка/загрузка/установка обновлений
  server.py                 # FastAPI: REST, SSE, overlay, статика панели
  desktop.py                # окно WebView2, трей, single-instance
  autostart.py              # HKCU\...\Run
  hotkeys.py                # Win32 RegisterHotKey
  events.py                 # шина событий (SSE)
  logging_utils.py          # кольцевой буфер логов + файл
  tts/                      # обёртки Supertonic 3, Piper, реестр голосов, воспроизведение
  twitch/                   # Device Code Flow, EventSub/Helix, IRC first-msg, парсинг чата
frontend/                   # Svelte 5 + TS + Vite + Tailwind v4
overlay/index.html          # OBS Browser Source (vanilla JS + SSE)
tools/fish_benchmark.py     # стенд для прослушивания и оценки голосов Fish Audio
tools/install_models.ps1    # закреплённая загрузка моделей TTS с проверкой SHA-256
tools/MODELS.txt            # краткая инструкция по моделям (кладётся в релизный архив)
tools/release.py            # сборка релизного архива и update.json
docs/screenshot.png         # скриншот интерфейса для README
docs/architecture.md        # схема пайплайна, API и модель безопасности
.github/                    # CI, шаблоны issue/PR
update.json                 # манифест последней версии для автообновления
models/                     # локальные модели TTS (не в git)
tests/                      # pytest
```

</details>

## Обновления

Приложение проверяет наличие новой версии по манифесту `update.json` в репозитории проекта и может скачать и установить обновление:

- автоматическая проверка при запуске (отключается в **Настройки → Обновления**);
- если при обычном запуске найдена новая версия, поверх окна показывается предложение обновиться; автозапуск бота откладывается до выбора «Скачать и установить» или «Позже» (при `--autostart` в трее бот запускается как обычно);
- опция **«Устанавливать обновления автоматически при выходе»**: обновление скачивается в фоне при запуске и устанавливается после полного закрытия приложения; плашка в этом режиме не показывается;
- ручная кнопка **«Проверить обновления»** и заметки к новой версии;
- загрузка релизного архива `TwitchTTS-vX.Y.Z-win64.zip` с проверкой SHA-256, распаковка во временную папку и замена `TwitchTTS.exe` / `_internal` после выхода приложения (пользовательские `config.json`, `data/`, `logs/` и `models/` сохраняются; `install_models.ps1`, `MODELS.txt` и `LICENSE` обновляются);
- установка доступна только в собранной версии приложения (не при запуске из исходников).

Манифест обновления лежит в корне репозитория (`update.json`), релизный архив публикуется на странице Releases. Для подготовки релиза используйте `tools/release.py`. Для локальной проверки обновления можно указать другой URL манифеста через переменную окружения `TTS_UPDATE_URL`.

Хеш SHA-256 из `update.json` защищает от повреждения или подмены архива отдельно от манифеста, но не заменяет цифровую подпись издателя: при компрометации репозитория могут быть изменены и манифест, и архив.

## Статус и лицензия

- Это личный проект; код развивается с помощью ИИ-ассистента. API и внутренние форматы могут меняться без обратной совместимости, гарантии поддержки нет. Issues и pull requests рассматриваются по возможности (best effort).
- Код распространяется по лицензии **MIT** (см. `LICENSE`).
- Локальные TTS-модели в репозиторий и релизный архив не входят; их можно скачать скриптом `install_models.ps1`. Модели распространяются по своим лицензиям (Supertonic 3 — OpenRAIL-M, Piper — лицензии соответствующих голосов, см. `*.MODEL_CARD`).
- Сообщения об уязвимостях — через приватный GitHub Security Advisory (см. `SECURITY.md`).
