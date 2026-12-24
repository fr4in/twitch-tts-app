# Архитектура Twitch TTS

Документ описывает, как устроено приложение и где проходят границы модулей.
Он полезен при доработке пайплайна, API и безопасности; пользовательская
инструкция — в [README](../README.md).

## Схема

```mermaid
flowchart LR
    Twitch["Twitch: чат и OAuth"] -->|"EventSub WebSocket"| EventSub["EventSubClient"]
    Twitch -->|"IRC (теги first-msg)"| IRC["IrcFirstMsgClient"]
    EventSub --> Runner["TwitchRunner: chat queue + состояния"]
    IRC --> Resolver["FirstMsgResolver"]
    Resolver --> Runner
    Runner -->|"handle_chat_event"| Pipeline["TtsPipeline: chat admission"]
    Pipeline --> Rules["rules.py: evaluate_message"]
    Rules --> Filters["chat_filters.py + emote_catalog.py: reply/упоминания, смайлы, стоп-слова, повторы"]
    Emotes["7TV / BTTV / FFZ public API"] -.->|"коды смайлов канала (кэш)"| Filters
    Rules --> GenQueue["gen_queue"]
    GenQueue --> GenWorker["generation worker: VoiceRegistry"]
    Registry["VoiceRegistry"] --> Local["Supertonic 3 / Piper (ONNX)"]
    Registry --> Cloud["Облачные TTS-провайдеры"]
    Local --> GenWorker
    Cloud --> GenWorker
    GenWorker --> PlayQueue["play_queue / overlay_audio"]
    PlayQueue --> PlayWorker["playback worker: sounddevice"]
    PlayQueue -->|"SSE overlay_play"| Overlay["OBS Browser Source /overlay"]
    Overlay -->|"started / played"| API["server.py (FastAPI)"]
    PlayWorker --> API
    Frontend["frontend (Svelte 5)"] -->|"REST + SSE"| API
    API --> Service["TTSService (фасад)"]
    Service --> Runner
    Service --> Pipeline
    Service --> Providers["ProviderFacade: облачные TTS"]
    Updater["updater.py"] -->|"update.json + zip"| Releases["GitHub Releases"]
```

## Компоненты

| Модуль | Ответственность |
| :--- | :--- |
| `main.py`, `tts_app/desktop.py` | Точка входа, окно WebView2, трей, single-instance, автозапуск, хоткеи, горячий перезапуск |
| `tts_app/server.py` | FastAPI на `127.0.0.1`: REST, SSE, overlay, статика панели, проверка `X-TTS-Token`/cookie, лимиты тела запроса |
| `tts_app/service.py` | Фасад: публичный API, настройки, пользователи, обновления, сборка зависимостей и compatibility-свойства |
| `tts_app/providers_facade.py` | `ProviderFacade`: настройки облачных TTS, проверка, каталоги голосов, Fish-голоса, fallback |
| `tts_app/pipeline.py` | `PipelineState` (jobs, RLock, overlay-аудио) и `TtsPipeline`: очереди, chat admission, fast-chat, воркеры синтеза и воспроизведения, fallback, тест голоса |
| `tts_app/twitch_runner.py` | `TwitchRunner`: EventSub/IRC, ограниченная очередь чата, first-msg, состояния бота, Device Code Flow, keepalive, автозапуск, аварийная остановка |
| `tts_app/rules.py`, `models.py` | Роли, кулдауны, лимиты, выбор голоса, разбор команды `!tts`, `TtsJob`; `ChatMessage` хранит mentions/reply и диапазоны смайлов из `message.fragments` |
| `tts_app/text_norm.py` | Чистая нормализация текста перед TTS: разряды чисел, даты, проценты, валюты, единицы, открытый словарь сленга (`_SLANG`, пополняется по реальным проблемам); эмодзи не удаляет |
| `tts_app/chat_filters.py` | Чистые фильтры допуска: reply/упоминания, вырезание смайлов и стоп-слов с сегментами `spoken` для зачёркивания в UI, повторы слов/смайлов и фраз подряд, одинаковые сообщения подряд (`ChatFilterState`) |
| `tts_app/emote_catalog.py` | Фоновый кэш кодов сторонних смайлов канала из публичных API 7TV, BTTV и FFZ; ошибки сети не ломают фильтрацию смайлов Twitch |
| `tts_app/users.py` | SQLite-хранилище пользователей: whitelist, персональный голос, `no_command`, запрет озвучки (`blocked`), `first-seen`, недавние чаттеры для подсказок ников |
| `tts_app/usage.py` | Месячный счётчик символов облачных TTS в SQLite (`cloud_char_usage`): расход по провайдерам, флаги порогов 80%/100%, сверка при смене лимита |
| `tts_app/tts/registry.py` | Каталог локальных и облачных голосов, выбор fallback-голоса |
| `tts_app/tts/supertonic.py`, `piper.py` | Локальный синтез через ONNX Runtime (без `torch`) |
| `tts_app/tts/audio_cache.py` | In-memory LRU-кэш коротких фраз (128 записей / ~20 МБ, по умолчанию выключен): сырой PCM до `audio_fx`, ключ с параметрами запроса |
| `tts_app/tts/providers/` | Облачные TTS-провайдеры и экспериментальный `local_tts` (OpenAI-совместимый `/v1/audio/speech`), `CloudTtsStore` (`data/cloud_tts.json`), потоковый лимит ответа |
| `tts_app/twitch/auth.py` | Device Code Flow, хранение/обновление/ротация токенов, классификация ошибок OAuth; обязательные права чата и опциональные группы (`channel_points` — `channel:read:redemptions` + `channel:manage:redemptions`), старые токены без опциональных прав остаются авторизованными |
| `tts_app/twitch/eventsub.py` | EventSub WebSocket: подписки `channel.chat.message` и опционально `channel.channel_points_custom_reward_redemption.add` на выбранную награду, keepalive, итеративный reconnect, дедупликация по `message_id` |
| `tts_app/twitch/irc_first_msg.py` | Авторизованный IRC только для тегов `first-msg`/`id`, `FirstMsgResolver` |
| `tts_app/updater.py` | Проверка `update.json`, скачивание, SHA-256, безопасная распаковка, PowerShell-установщик |
| `overlay/index.html` | OBS Browser Source: SSE-события и воспроизведение WAV |
| `frontend/` | Svelte 5 + TypeScript + Vite + Tailwind v4 |
| `tools/` | `install_models.ps1`, `release.py`, `fish_benchmark.py` |
| `docs/` | `architecture.md`, `local-tts-server.md` (контракт и ограничения локального TTS-сервера) |

## Модель выполнения

- **Asyncio-loop:** FastAPI/uvicorn, SSE-подписки, EventSub, IRC, OAuth, фоновое продление токена, обновления.
- **Потоки:** генерация (`tts-generation`) и воспроизведение (`tts-playback`), пул `asyncio.to_thread` для блокирующих вызовов API.
- **Владение состоянием:** `TwitchRunner` ведёт Twitch-задачи, чат-очередь, OAuth и состояния бота; `TtsPipeline` — очереди, задания, воркеры, ограничение отставания воспроизведения, причины пропусков, `ChatFilterState`, `EmoteCatalog` и overlay-аудио; `TTSService` связывает их и публикует события. Локальные ONNX-модели прогреваются после старта бота и выгружаются при остановке бота или после 10 минут без локального синтеза (generation worker проверяет простой в idle-цикле). Фоновый прогрев локальных голосов больше не запускается при старте приложения.
- **Общие данные:** `PipelineState._jobs_lock` (`threading.RLock`) защищает `jobs`, `_cancel_events` и `_timing_marks`; `stats` — общий словарь без отдельного lock; очереди `gen_queue`/`play_queue` потокобезопасны (`queue.Queue`), overlay-аудио защищено отдельным `_overlay_lock`; события идут через `EventBus` (SSE).
- **Состояния бота:** `stopped`, `connecting`, `connected`, `reconnecting`, `unauthorized`, `error`. Состояния EventSub и IRC объединяются в `TwitchRunner._recompute_bot_state`.
- **Channel Points:** `EventSubClient` принимает уведомления только выбранной награды и передаёт их через `TwitchRunner` в `TtsPipeline.handle_channel_points_redemption`; редимпы дедуплицируются по `message_id` и `redemption.id`. Chat-дубль награды (`channel.chat.message` с `channel_points_custom_reward_id` выбранной награды) игнорируется, чтобы один ввод текста не создавал две записи и не тратил фильтр повторов. В `evaluate_message(channel_points=True)` обходятся команда, роли, кулдаун и fast-chat, но сохраняются фильтры текста, `max_chars`, голос пользователя и префикс ника; проверки «повторы слов/фраз» и «одинаковые сообщения подряд» для наград управляются отдельными флагами `channel_points.skip_repeated_token` / `skip_consecutive_repeats` (по умолчанию включены), а выключенные не засчитываются в общее состояние повторов чата. Награды читаются и создаются через Helix (`/api/channel_points/rewards`); созданные приложением награды помечаются `is_manageable`. При наличии `channel:manage:redemptions` и управляемой выбранной награде заявка после успешного воспроизведения получает `FULFILLED`, а при пропуске/ошибке синтеза — `CANCELED`; ошибки PATCH только логируются. Read-only токен продолжает читать награды и работать с EventSub, но не создаёт/не удаляет награды и не меняет статусы заявок.
- **Остановка и аварийный режим:** `TTSService.shutdown()` останавливает бота, затем воркеры и только потом закрывает SQLite. `TtsPipeline` при частых ошибках синтеза вызывает узкий callback через `TTSService._request_emergency_stop` → `TwitchRunner.request_emergency_stop`, который планирует `TwitchRunner.emergency_stop` в event loop без удержания `_jobs_lock`.

## Хранение данных (portable)

Все рабочие файлы лежат рядом с `TwitchTTS.exe` (или в корне репозитория при
запуске из исходников); папке нужен доступ на запись, поэтому её не стоит
класть в `Program Files`.

| Путь | Содержимое |
| :--- | :--- |
| `config.json` | Настройки; `twitch_client_secret` шифруется Windows DPAPI |
| `data/api_token` | Локальный API-токен (DPAPI) |
| `data/tokens.json` | Токены Twitch (DPAPI), при повреждении уходит в `*.broken-*` |
| `data/cloud_tts.json` | Настройки облачных провайдеров и ключи (DPAPI), при повреждении уходит в `*.broken-*` |
| `data/tts.db` | SQLite: пользователи, whitelist, персональные голоса, запрет озвучки, месячный расход символов облачных TTS (`cloud_char_usage`) |
| `data/fish_voices.json`, `data/cloud_voices.json` | Локальные библиотеки голосов/кэш каталогов |
| `models/` | Локальные ONNX-модели Supertonic 3 / Piper (в git и релиз не входят) |
| `logs/` | Логи приложения (с маскированием секретов) |

## Локальный API

Все маршруты `/api/*` требуют заголовок `X-TTS-Token` или cookie `tts_session`
(`HttpOnly`, `SameSite=Strict`), которая выдаётся при загрузке `/` или `/overlay`.
`/docs`, `/redoc` и `/openapi.json` отключены.

| Группа | Основные маршруты |
| :--- | :--- |
| Состояние | `GET /api/status`, `GET /api/jobs`, `GET /api/logs`, `GET /api/config`, `PATCH /api/config` |
| Бот и очередь | `POST /api/bot/start`, `POST /api/bot/stop`, `POST /api/skip`, `POST /api/window/show` |
| Голоса и аудио | `GET /api/voices`, `POST /api/voices/test`, `GET /api/audio/devices` (выбор устройства — через `PATCH /api/config`, поле `audio`) |
| Облачные TTS | `GET /api/tts/providers`, `PATCH /api/tts/providers/{id}`, `POST .../check`, `POST .../refresh-voices`, `PATCH /api/tts/fallback`, `PATCH /api/tts/cache`, `POST/PATCH/DELETE /api/tts/providers/fish/voices/...` |
| Пользователи | `GET/POST /api/users`, `DELETE /api/users/{nick}`, `GET /api/chatters` (недавние ники из чата для подсказок) |
| Авторизация | `GET /api/auth/status`, `POST /api/auth/start`, `POST /api/auth/cancel`, `POST /api/auth/logout` |
| Обновления | `GET /api/updates`, `POST /api/updates/check`, `POST /api/updates/download`, `POST /api/updates/install`, `POST /api/updates/dismiss` |
| Overlay | `GET /api/overlay/events` (SSE), `GET /api/overlay/audio/{job_id}`, `POST /api/overlay/started`, `POST /api/overlay/played` |
| Автозапуск | `GET/POST /api/autostart` |

SSE `/api/events` отдаёт события `status`, `jobs`, `log`, `auth`, `config`,
`users`, `providers`, `update`, `latency`.

## Безопасность и ограничения

- Сервер слушает только `127.0.0.1`; запросы к `/api/*` без токена/cookie получают `401`.
- Для изменяющих запросов `/api/*` действует лимит `MAX_REQUEST_BODY = 1 000 000`
  байт по фактически полученным байтам (включая `chunked`).
- CSP и защитные заголовки выставляются в `server.py`; панель не использует inline-скрипты.
- Секреты шифруются DPAPI на Windows; в логах маскируются `MaskSecretsFilter` и `_scrub`.
- Наружу ходят только: Twitch OAuth/Helix/EventSub/IRC, выбранные облачные TTS-провайдеры,
  локальный TTS-сервер из настроек `local_tts` (loopback `http://` или внешний `https://`, без редиректов),
  публичные API 7TV/BTTV/FFZ (коды смайлов канала при включённом фильтре смайлов, без авторизации),
  Hugging Face (скрипт моделей) и GitHub (обновления). Ссылка Device Code Flow
  проверяется на `https://` и домен Twitch, IRC-команды очищаются от CR/LF/NUL.
- `update.json` проверяется по SHA-256, но это не подпись издателя: манифест и архив
  лежат в одном репозитории, при его компрометации могут быть изменены оба.
- Локальные модели не входят в архив и ставятся отдельно `install_models.ps1`
  (закреплённые версии с Hugging Face, проверка SHA-256).

## Проверки

- Python: `pytest` (тесты синтеза пропускаются без `models/`), `ruff check .`.
- Frontend: `npm run check` (svelte-check), `npm test` (Vitest), `npm run build`.
- CI: `.github/workflows/ci.yml` на `windows-latest`.

## Куда добавлять изменения

- Новый облачный провайдер — `tts_app/tts/providers/<name>.py`, регистрация в `providers/__init__.py`, настройки в `ProviderSettings`.
- Новое поле конфига — `tts_app/config.py` (+ миграция/дефолты), при необходимости `config.example.json` и `frontend/src/lib/types.ts`.
- Новый API-маршрут — `tts_app/server.py` (помнить про `_safe_errors` и лимиты), метод в `TTSService`, затем `frontend/src/lib/api.ts`/`state.svelte.ts`.
- Новая версия релиза — синхронный бамп версии в `VERSION`, `__init__.py`, `pyproject.toml`, `frontend/package*.json`, `update.json`; сборка `tools/release.py --build`.
