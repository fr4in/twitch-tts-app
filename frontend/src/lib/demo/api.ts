import type {
  AuthStatus,
  AutostartStatus,
  CacheSettings,
  ChannelPointReward,
  Config,
  Device,
  FallbackSettings,
  Job,
  JobTextSegment,
  LocalVoiceOption,
  LogItem,
  ModelsStatus,
  ProviderInfo,
  ProviderVoice,
  ProvidersResponse,
  Status,
  UpdateStatus,
  UserEntry,
  Voice,
} from '../types'
import type { EventStreamOptions, EventStreamSubscription } from '../api'

const DEMO_VERSION = '0.7.0-demo'
const ACTIVE_STATUSES: Job['status'][] = ['queued', 'synthesizing', 'ready', 'playing']

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

function nowSec(): number {
  return Date.now() / 1000
}

function timeText(ts: number): string {
  return new Date(ts).toLocaleTimeString('ru-RU', { hour12: false })
}

const LOCAL_VOICES: Voice[] = [
  ...['F1', 'F2', 'F3', 'F4', 'F5', 'M1', 'M2', 'M3', 'M4', 'M5'].map((id): Voice => ({
    alias: id.toLowerCase(),
    engine: 'supertonic',
    voice_id: id,
    label: `Supertonic ${id}`,
    description: 'Supertonic 3 · локальный ONNX · 24 кГц',
    available: true,
  })),
  ...[
    ['natasha', 'Natasha'],
    ['irina', 'Irina'],
    ['ruslan', 'Ruslan'],
    ['dmitri', 'Dmitri'],
    ['denis', 'Denis'],
  ].map(([alias, label]): Voice => ({
    alias,
    engine: 'piper',
    voice_id: alias,
    label: `Piper ${label}`,
    description: 'Piper · локальный ONNX · 24 кГц',
    available: true,
  })),
]

const initialConfig: Config = {
  version: 2,
  channel: 'demo_channel',
  command: '!tts',
  default_voice: 'fish_nyusha',
  default_voice_random: true,
  supertonic_speed: 0.9,
  supertonic_speeds: {},
  server_port: 52741,
  twitch_client_id: 'demo_client',
  twitch_client_secret: '',
  twitch_client_secret_set: false,
  auto_start: false,
  allow_roles: { all: true, subscriber: false, vip: true, mod: true },
  cooldown: { all: 15, subscriber: 10, vip: 8, mod: 0, broadcaster: 0, whitelist: 5 },
  max_chars: { all: 80, subscriber: 150, vip: 150, mod: 300, broadcaster: 500, whitelist: 200 },
  nick_prefix: {
    everyone: false,
    subscriber: false,
    vip: false,
    mod: false,
    broadcaster: false,
    whitelist: false,
  },
  audio: { output: 'device', device: null },
  audio_fx: { enabled: false, preset: 'level' },
  latency: { warn_enabled: true, warn_ms: 3000, show_after_each: false },
  chat_filters: {
    skip_replies_to_others: true,
    skip_mentions_of_others: true,
    allow_streamer_exception: true,
    strip_emotes: true,
    third_party_emote_sets: true,
    stop_words: [],
    skip_repeated_token: true,
    repeat_token_limit: 3,
    skip_consecutive_repeats: true,
    repeat_message_limit: 2,
    repeat_window_sec: 30,
  },
  special_rules: {
    first_msg_without_command: false,
    first_msg_voice: '',
    first_msg_random: false,
  },
  all_messages: { enabled: true },
  fast_chat: {
    enabled: true,
    threshold: 5,
    window_sec: 10,
    pause_sec: 3,
    max_queue: 5,
    max_backlog_sec: 3,
  },
  updates: { auto_check: false, auto_install: false },
  hotkeys: { enabled: true, start: 'ctrl+kp_5', stop: 'ctrl+kp_6', skip: 'ctrl+kp_3' },
  channel_points: {
    enabled: false,
    reward_id: 'demo-tts',
    reward_title: 'Озвучка сообщения',
    skip_repeated_token: true,
    skip_consecutive_repeats: true,
  },
  max_queue: 30,
}

let demoRewards: ChannelPointReward[] = [
  {
    id: 'demo-tts',
    title: 'Озвучка сообщения',
    cost: 500,
    prompt: 'Введите текст, который озвучит бот',
    is_user_input_required: true,
    is_enabled: true,
    is_paused: false,
    should_redemptions_skip_request_queue: false,
    is_manageable: true,
  },
  {
    id: 'demo-manual-tts',
    title: 'Вопрос в эфир',
    cost: 750,
    prompt: 'Введите вопрос для озвучки',
    is_user_input_required: true,
    is_enabled: true,
    is_paused: false,
    should_redemptions_skip_request_queue: false,
    is_manageable: false,
  },
  {
    id: 'demo-shout',
    title: 'Крик в эфир',
    cost: 1000,
    prompt: 'Без ввода текста',
    is_user_input_required: false,
    is_enabled: true,
    is_paused: false,
    should_redemptions_skip_request_queue: false,
    is_manageable: false,
  },
]
let demoRewardSequence = 0

let config: Config = clone(initialConfig)
let demoChannelPointsGranted = false

function demoAuth(authorized = true, channelPointsGranted = demoChannelPointsGranted): AuthStatus {
  const scopes = authorized ? ['user:read:chat', 'chat:read'] : []
  if (authorized && channelPointsGranted) {
    scopes.push('channel:read:redemptions', 'channel:manage:redemptions')
  }
  const chatGranted = scopes.includes('user:read:chat') && scopes.includes('chat:read')
  const readGranted = scopes.includes('channel:read:redemptions')
  const manageGranted = scopes.includes('channel:manage:redemptions')
  const pointsGranted = readGranted && manageGranted
  return {
    tokens: {
      authorized,
      login: authorized ? 'demo_channel' : '',
      user_id: authorized ? '100001' : '',
      scopes,
      required_scopes: ['user:read:chat', 'chat:read'],
      scope_groups: {
        chat: {
          scopes: ['user:read:chat', 'chat:read'],
          missing: chatGranted ? [] : ['user:read:chat', 'chat:read'],
          granted: chatGranted,
          required: true,
        },
        channel_points: {
          scopes: ['channel:read:redemptions', 'channel:manage:redemptions'],
          missing: [
            ...(readGranted ? [] : ['channel:read:redemptions']),
            ...(manageGranted ? [] : ['channel:manage:redemptions']),
          ],
          granted: pointsGranted,
          required: false,
        },
      },
      extra_scopes: [],
      expires_at: authorized ? nowSec() + 30 * 86400 : null,
      has_tokens: authorized,
      client_bound: true,
      client_mismatch: false,
      client_missing: false,
    },
    flow: {
      state: 'idle',
      message: '',
      user_code: '',
      verification_uri: '',
      login: '',
      mode: 'public',
    },
    client_id: 'demo_client',
    default_client_id: 'demo_client',
    client_mode: 'public',
    client_configured: true,
  }
}

let auth: AuthStatus = demoAuth(true, false)

function makeProvider(
  id: string,
  name: string,
  voices: ProviderVoice[],
  options: Partial<ProviderInfo> = {},
): ProviderInfo {
  return {
    id,
    name,
    enabled: false,
    configured: false,
    status: 'disabled',
    status_text: 'Демо-режим',
    has_key: false,
    requires_key: true,
    key_optional: false,
    needs_region: false,
    needs_folder: false,
    needs_base_url: false,
    model_editable: false,
    voice_editable: false,
    experimental: false,
    character_billed: false,
    monthly_char_limit: 0,
    usage: null,
    model: '',
    models: [],
    region: '',
    base_url: '',
    voice: '',
    language: 'ru',
    language_editable: false,
    folder_id: '',
    supports_refresh: false,
    hint: 'Демонстрационный провайдер',
    voices,
    health: null,
    checked_at: null,
    stats: { spoken: 0, failed: 0 },
    latency: { last_ms: 0, avg_ms: 0 },
    failures: [],
    ...options,
  }
}

let providers: ProviderInfo[] = [
  makeProvider(
    'fish',
    'Fish Audio',
    [
      { alias: 'fish_nyusha', voice_id: 'demo-nyusha', name: 'Fish Nyusha', description: 'Тёплый демо-голос' },
      { alias: 'fish_zolik', voice_id: 'demo-zolik', name: 'Fish Zolik', description: 'Бодрый демо-голос' },
    ],
    {
      enabled: true,
      configured: true,
      status: 'ready',
      status_text: 'Готов (демо)',
      has_key: true,
      requires_key: true,
      character_billed: true,
      monthly_char_limit: 0,
      usage: {
        month: new Date().toISOString().slice(0, 7),
        provider_id: 'fish',
        chars: 12840,
        limit: 0,
        percent: null,
        remaining: null,
        over_limit: false,
        warned_80: false,
        warned_100: false,
      },
      model: 's3-pro-free',
      models: [
        { id: 's3-pro-free', label: 'Fish Audio S3 Pro Free', note: 'демо-модель' },
        { id: 's1', label: 'Fish Audio S1', note: 'демо-модель' },
      ],
      supports_refresh: true,
      health: { ok: true, message: 'Демо: соединение не требуется', credit: 1200, has_free_credit: true },
      checked_at: nowSec(),
      stats: { spoken: 2, failed: 0 },
      latency: { last_ms: 1180, avg_ms: 1120 },
    },
  ),
  makeProvider(
    'edge',
    'Edge TTS',
    [{ alias: 'edge_svetlana', voice_id: 'ru-RU-SvetlanaNeural', name: 'Svetlana', description: 'Бесплатный онлайн-голос' }],
    {
      enabled: true,
      configured: true,
      status: 'ready',
      status_text: 'Готов (демо)',
      requires_key: false,
      supports_refresh: true,
      health: { ok: true, message: 'Демо: соединение не требуется' },
      checked_at: nowSec(),
    },
  ),
  makeProvider(
    'openai',
    'OpenAI TTS',
    [{ alias: 'openai_alloy', voice_id: 'alloy', name: 'Alloy', description: 'Демо-голос OpenAI' }],
    {
      enabled: false,
      configured: false,
      status: 'needs_setup',
      status_text: 'Нужен API-ключ',
      hint: 'В демо-режиме ключ не требуется — можно включить тумблером',
    },
  ),
  makeProvider(
    'local_tts',
    'Локальный TTS-сервер',
    [
      {
        alias: 'local_tts_default',
        voice_id: 'default',
        name: 'default',
        description: 'Локальный TTS-сервер · demo-model · экспериментально',
      },
    ],
    {
      enabled: false,
      configured: false,
      status: 'needs_setup',
      status_text: 'Демо-режим',
      requires_key: false,
      key_optional: true,
      needs_base_url: true,
      model_editable: true,
      voice_editable: true,
      experimental: true,
      base_url: 'http://127.0.0.1:8001',
      model: 'demo-model',
      voice: 'default',
      hint: 'Экспериментально: отдельно запущенный сервер с OpenAI-совместимым POST /v1/audio/speech.',
    },
  ),
]

let fallback: FallbackSettings = { to_local: true, voice: '' }
let cache: CacheSettings = {
  enabled: false,
  max_entries: 128,
  max_bytes: 20 * 1024 * 1024,
  max_text_chars: 160,
}
let users: UserEntry[] = [
  { nick: 'viewer', level: 'whitelist', voice: 'irina', speak_nick: true, no_command: false, blocked: false },
  { nick: 'streamfan', level: 'all', voice: null, speak_nick: false, no_command: true, blocked: false },
  { nick: 'troll', level: 'all', voice: null, speak_nick: false, no_command: true, blocked: true },
]
let chatters: string[] = [
  'viewer',
  'streamfan',
  'troll',
  'moderator_ru',
  'subscriber_42',
  'guest_1337',
  'night_owl',
  'just_chatting',
]

let devices: Device[] = [
  { index: 0, name: 'Динамики (демо)', channels: 2, default: true },
  { index: 1, name: 'Наушники (демо)', channels: 2, default: false },
]

let autostart: AutostartStatus = {
  enabled: false,
  command: 'TwitchTTS.exe --autostart',
  supported: true,
}

const modelsStatus: ModelsStatus = {
  installed: true,
  command: '',
  missing_supertonic: [],
  missing_piper: [],
  total_supertonic: 10,
  total_piper: 5,
  total_voices: 15,
  sources: [],
}

let updates: UpdateStatus = {
  state: 'up_to_date',
  current_version: DEMO_VERSION,
  latest_version: DEMO_VERSION,
  notes_ru: '',
  notes_en: '',
  message: 'Демо-режим: обновления не требуются',
  progress: 100,
  downloaded_bytes: 0,
  total_bytes: 0,
  can_install: false,
  install_supported: false,
  checked_at: nowSec(),
}

const stats = {
  accepted: 2,
  spoken: 2,
  skipped: 1,
  errors: 0,
  started_at: nowSec(),
}

let botRunning = false
let audioVolume = 100
let audioMuted = false
let logs: LogItem[] = []
let jobs: Job[] = []

function addLog(level: string, message: string): void {
  const ts = Date.now()
  const item: LogItem = { ts, time: timeText(ts), level, message }
  logs = [...logs.slice(-499), item]
  emit('log', item)
}

function makeTimings(synthMs: number, queueMs = 120): Job['timings'] {
  return {
    queue_ms: queueMs,
    synth_ms: synthMs,
    fx_ms: 2,
    play_wait_ms: 25,
    total_ms: queueMs + synthMs + 2 + 25,
    first_sound_ms: queueMs + synthMs + 2 + 25,
  }
}

function seedDemoData(): void {
  const now = Date.now()
  const base = now / 1000
  jobs = [
    {
      id: 'demo-job-1',
      message_id: 'demo-msg-1',
      nick: 'streamfan',
      display_name: 'StreamFan',
      level: 'all',
      voice: 'fish_nyusha',
      text: 'привет, как дела у чата?',
      speak_text: 'привет, как дела у чата?',
      text_segments: [],
      status: 'done',
      error: null,
      skip_reason: null,
      engine: 'fish/s3-pro-free',
      timings: makeTimings(1150),
      duration_ms: 2300,
      play_started_at: base - 58,
      created_at: base - 60,
      updated_at: base - 58,
    },
    {
      id: 'demo-job-2',
      message_id: 'demo-msg-2',
      nick: 'viewer',
      display_name: 'Viewer',
      level: 'whitelist',
      voice: 'irina',
      text: 'привет',
      speak_text: 'viewer пишет: привет',
      text_segments: [
        { text: 'Kappa', spoken: false },
        { text: 'привет', spoken: true },
      ],
      status: 'done',
      error: null,
      skip_reason: null,
      engine: 'piper',
      timings: makeTimings(430, 80),
      duration_ms: 1500,
      play_started_at: base - 28,
      created_at: base - 30,
      updated_at: base - 28,
    },
    {
      id: 'demo-job-3',
      message_id: 'demo-msg-3',
      nick: 'troll',
      display_name: 'Troll',
      level: 'all',
      voice: '',
      text: 'Kappa',
      speak_text: 'Kappa',
      text_segments: [{ text: 'Kappa', spoken: false }],
      status: 'skipped',
      error: null,
      skip_reason: 'Только смайлы',
      created_at: base - 10,
      updated_at: base - 10,
    },
    {
      id: 'demo-job-4',
      message_id: 'demo-redemption-1',
      source: 'channel_points',
      nick: 'streamfan',
      display_name: 'StreamFan',
      level: 'all',
      voice: 'fish_nyusha',
      text: 'Передай привет Васе, он на втором мониторе смотрит',
      speak_text: 'Передай привет Васе, он на втором мониторе смотрит',
      text_segments: [],
      status: 'done',
      error: null,
      skip_reason: null,
      engine: 'fish/s3-pro-free',
      timings: makeTimings(980),
      duration_ms: 2100,
      play_started_at: base - 4,
      created_at: base - 6,
      updated_at: base - 4,
    },
  ]
  logs = []
  addLog('INFO', `[app] Twitch TTS ${DEMO_VERSION}: демо-режим, данные хранятся только в браузере`)
  addLog('INFO', '[бот] ожидает запуска — нажмите «Запустить бота»')
}

function currentVoices(): Voice[] {
  const cloud = providers
    .filter((provider) => provider.enabled && provider.configured)
    .flatMap((provider) =>
      provider.voices.map((voice): Voice => ({
        alias: voice.alias,
        engine: provider.id,
        voice_id: voice.voice_id,
        label: `${provider.name} · ${voice.name}`,
        description: voice.description || `${provider.name} · облако (демо)`,
        available: true,
      })),
    )
  return [...LOCAL_VOICES, ...cloud]
}

function activeJobs(): Job[] {
  return jobs.filter((job) => ACTIVE_STATUSES.includes(job.status))
}

function buildStatus(): Status {
  const active = activeJobs()
  const current = active.find((job) => job.status === 'playing') ?? null
  const now = Date.now()
  let backlogMs = 0
  for (const job of active) {
    if (job.status === 'playing') {
      const duration = job.duration_ms ?? 2500
      const started = (job.play_started_at ?? now / 1000) * 1000
      backlogMs += Math.max(0, duration - (now - started))
    } else if (job.status === 'ready') {
      backlogMs += job.duration_ms ?? 2000
    } else {
      backlogMs += Math.min(6000, Math.max(1200, (job.text?.length ?? 0) * 90))
    }
  }
  return {
    version: DEMO_VERSION,
    running: botRunning,
    bot_state: botRunning ? 'connected' : 'stopped',
    bot_message: botRunning ? `Чат #${config.channel} подключён (демо)` : 'Бот остановлен',
    channel: config.channel,
    overlay_url: `http://127.0.0.1:${config.server_port}/overlay`,
    dock_url: `http://127.0.0.1:${config.server_port}/dock`,
    auth: {
      authorized: auth.tokens.authorized,
      login: auth.tokens.login,
      flow_state: auth.flow.state,
      flow_message: auth.flow.message,
    },
    audio: {
      output: config.audio.output,
      device: config.audio.device,
      volume: audioVolume,
      muted: audioMuted,
    },
    queue: {
      generation: active.filter((job) => job.status === 'queued' || job.status === 'synthesizing').length,
      playback: active.filter((job) => job.status === 'ready' || job.status === 'playing').length,
      active: active.length,
      backlog_ms: Math.max(0, Math.round(backlogMs)),
      fast_chat_active: Boolean(config.fast_chat.enabled && active.length > 1),
    },
    active_jobs: clone(active),
    current_job: current ? clone(current) : null,
    stats: { ...stats },
    voices: currentVoices().length,
    default_voice: config.default_voice,
    hotkeys: { ...config.hotkeys },
  }
}

let streamOptions: EventStreamOptions | null = null

function emit(type: string, data: unknown): void {
  const handler = streamOptions?.events?.[type]
  if (!handler) return
  try {
    handler({ data: JSON.stringify(data) } as MessageEvent)
  } catch {
    /* ignore */
  }
}

function emitJobsAndStatus(): void {
  emit('jobs', clone(jobs))
  emit('status', buildStatus())
}

type TimerHandle = ReturnType<typeof setTimeout>
const timers = new Set<TimerHandle>()

function later(ms: number, callback: () => void): void {
  const handle = setTimeout(() => {
    timers.delete(handle)
    callback()
  }, ms)
  timers.add(handle)
}

function clearTimers(): void {
  for (const handle of timers) clearTimeout(handle)
  timers.clear()
}

interface DemoMessage {
  nick: string
  level: string
  text: string
  spoken?: string
  voice?: string
  segments?: JobTextSegment[]
  skipReason?: string
}

const DEMO_MESSAGES: DemoMessage[] = [
  { nick: 'streamfan', level: 'all', text: 'Ку, только зашёл, что тут сегодня проходим?', voice: 'fish_nyusha' },
  {
    nick: 'viewer',
    level: 'whitelist',
    text: 'Kappa привет',
    spoken: 'привет',
    voice: 'irina',
    segments: [
      { text: 'Kappa', spoken: false },
      { text: 'привет', spoken: true },
    ],
  },
  {
    nick: 'moderator_ru',
    level: 'mod',
    text: 'так, чат, без спойлеров — я ещё не смотрел',
    voice: 'fish_zolik',
  },
  {
    nick: 'troll',
    level: 'all',
    text: 'Kappa',
    skipReason: 'Только смайлы',
    segments: [{ text: 'Kappa', spoken: false }],
  },
  { nick: 'guest_1337', level: 'all', text: 'О, вот это сейчас красиво было', voice: 'f1' },
  {
    nick: 'subscriber_42',
    level: 'subscriber',
    text: 'привет привет привет',
    skipReason: 'Повтор слова/смайла подряд (3 раза)',
  },
  {
    nick: 'night_owl',
    level: 'all',
    text: 'А громкость микрофона норм, или мне кажется тихо?',
    voice: 'fish_nyusha',
  },
  { nick: 'streamfan', level: 'all', text: 'гг вп, в этот раз без шансов', voice: 'fish_nyusha' },
]
let messageIndex = 0

function trimJobs(): void {
  while (jobs.length > 60) {
    const index = jobs.findIndex((job) => !ACTIVE_STATUSES.includes(job.status))
    if (index < 0) break
    jobs.splice(index, 1)
  }
}

function updateActiveJob(
  id: string,
  expected: Job['status'],
  patch: Partial<Job>,
): Job | null {
  const job = jobs.find((item) => item.id === id)
  if (!job || job.status !== expected) return null
  Object.assign(job, patch, { updated_at: nowSec() })
  return job
}

function spawnDemoMessage(): void {
  if (!botRunning) return
  const message = DEMO_MESSAGES[messageIndex % DEMO_MESSAGES.length]
  messageIndex += 1
  if (!chatters.includes(message.nick)) chatters.push(message.nick)
  const ts = nowSec()
  const jobId = `demo-job-${Date.now()}-${messageIndex}`
  if (message.skipReason) {
    const skipped: Job = {
      id: jobId,
      message_id: jobId,
      nick: message.nick,
      display_name: message.nick,
      level: message.level,
      voice: '',
      text: message.text,
      speak_text: message.text,
      text_segments: message.segments ?? [],
      status: 'skipped',
      error: null,
      skip_reason: message.skipReason,
      created_at: ts,
      updated_at: ts,
    }
    jobs.push(skipped)
    stats.skipped += 1
    trimJobs()
    addLog(
      'INFO',
      `[бот] фильтр сообщений: пропущено 1 (последняя причина: ${message.skipReason} — «${message.nick}: ${message.text}»)`,
    )
    emitJobsAndStatus()
    return
  }
  const available = currentVoices().filter((voice) => voice.available)
  const requested = message.voice && available.some((voice) => voice.alias === message.voice)
    ? message.voice
    : config.default_voice
  const chosen = available.some((voice) => voice.alias === requested)
    ? requested
    : available.find((voice) => voice.alias === 'f1')?.alias ?? available[0]?.alias ?? 'f1'
  const spoken = message.spoken ?? message.text
  const job: Job = {
    id: jobId,
    message_id: jobId,
    nick: message.nick,
    display_name: message.nick,
    level: message.level,
    voice: chosen,
    text: spoken,
    speak_text: spoken,
    text_segments: message.segments ?? [],
    status: 'queued',
    error: null,
    skip_reason: null,
    engine: null,
    timings: null,
    duration_ms: null,
    created_at: ts,
    updated_at: ts,
  }
  jobs.push(job)
  stats.accepted += 1
  trimJobs()
  const voiceInfo = available.find((voice) => voice.alias === chosen)
  const engine = voiceInfo ? `${voiceInfo.engine}/${voiceInfo.voice_id}` : chosen
  addLog('INFO', `[бот] ${message.nick} [${message.level}]: ${chosen} — ${spoken}`)
  if (message.segments?.some((segment) => !segment.spoken)) {
    const dropped = message.segments.filter((segment) => !segment.spoken).map((segment) => segment.text)
    addLog('INFO', `[бот] ${message.nick}: не озвучено — ${dropped.join(', ')}`)
  }
  emitJobsAndStatus()

  later(650, () => {
    if (!updateActiveJob(jobId, 'queued', { status: 'synthesizing' })) return
    emitJobsAndStatus()
  })
  later(1550, () => {
    const durationMs = Math.max(1500, Math.min(6000, 1200 + spoken.length * 80))
    if (!updateActiveJob(jobId, 'synthesizing', { status: 'ready', duration_ms: durationMs })) return
    emitJobsAndStatus()
  })
  later(1820, () => {
    const timings = makeTimings(900 + (spoken.length % 7) * 90)
    const playing = updateActiveJob(jobId, 'ready', {
      status: 'playing',
      engine,
      timings,
      play_started_at: nowSec(),
    })
    if (!playing) return
    addLog('INFO', `[задержка] ${message.nick} → ${engine}: синтез ${timings?.synth_ms ?? 0} мс · всего ${timings?.total_ms ?? 0} мс`)
    emitJobsAndStatus()
    const duration = playing.duration_ms ?? 2500
    later(duration, () => {
      if (!updateActiveJob(jobId, 'playing', { status: 'done' })) return
      stats.spoken += 1
      addLog('INFO', `[озвучка] ✓ ${message.nick}: ${spoken}`)
      emitJobsAndStatus()
    })
  })
}

function scheduleNextMessage(): void {
  if (!botRunning) return
  spawnDemoMessage()
  later(4600, scheduleNextMessage)
}

function startDemoBot(): void {
  if (botRunning) return
  botRunning = true
  addLog('INFO', `[бот] запуск для канала #${config.channel} (демо)`)
  addLog('INFO', `[twitch] Чат #${config.channel} подключён (демо)`)
  emit('status', buildStatus())
  later(1200, scheduleNextMessage)
}

function stopDemoBot(): void {
  clearTimers()
  botRunning = false
  const ts = nowSec()
  for (const job of jobs) {
    if (ACTIVE_STATUSES.includes(job.status)) {
      job.status = 'skipped'
      job.skip_reason = 'Бот остановлен'
      job.updated_at = ts
      stats.skipped += 1
    }
  }
  addLog('INFO', '[бот] остановлен')
  emitJobsAndStatus()
}

function skipDemo(): void {
  const ts = nowSec()
  let skipped = 0
  for (const job of jobs) {
    if (ACTIVE_STATUSES.includes(job.status)) {
      job.status = 'skipped'
      job.skip_reason = 'Пропуск вручную'
      job.updated_at = ts
      skipped += 1
    }
  }
  if (skipped) {
    stats.skipped += skipped
    addLog('INFO', `[бот] пропуск: очищено задач — ${skipped}`)
    emitJobsAndStatus()
  }
}

function deepMerge<T extends Record<string, unknown>>(base: T, patch: Record<string, unknown>): T {
  const result: Record<string, unknown> = { ...base }
  for (const [key, value] of Object.entries(patch)) {
    const previous = result[key]
    if (value && typeof value === 'object' && !Array.isArray(value) && previous && typeof previous === 'object' && !Array.isArray(previous)) {
      result[key] = deepMerge(previous as Record<string, unknown>, value as Record<string, unknown>)
    } else {
      result[key] = value
    }
  }
  return result as T
}

function freeVoices(): LocalVoiceOption[] {
  const voices: LocalVoiceOption[] = LOCAL_VOICES.map((voice) => ({
    alias: voice.alias,
    label: voice.label,
  }))
  const edge = providers.find((item) => item.id === 'edge')
  if (edge?.enabled && edge.configured) {
    const seen = new Set(voices.map((voice) => voice.alias))
    for (const voice of edge.voices) {
      if (seen.has(voice.alias)) continue
      voices.push({ alias: voice.alias, label: `Edge TTS · ${voice.name}` })
    }
  }
  return voices
}

function patchProvider(id: string, patch: Record<string, unknown>): ProviderInfo {
  let provider = providers.find((item) => item.id === id)
  if (!provider) throw new Error(`Демо: провайдер ${id} не найден`)
  const next = { ...provider } as ProviderInfo & Record<string, unknown>
  for (const key of ['enabled', 'model', 'region', 'language', 'folder_id']) {
    if (key in patch) next[key] = patch[key]
  }
  if ('monthly_char_limit' in patch) {
    const limit = Number(patch.monthly_char_limit)
    if (!Number.isFinite(limit) || limit < 0) {
      throw new Error('Демо: лимит символов должен быть целым числом >= 0')
    }
    next.monthly_char_limit = Math.trunc(limit)
    if (next.usage) {
      const used = next.usage.chars
      const nextLimit = next.monthly_char_limit
      next.usage = {
        ...next.usage,
        limit: nextLimit,
        percent: nextLimit > 0 ? Math.round((used / nextLimit) * 1000) / 10 : null,
        remaining: nextLimit > 0 ? Math.max(0, nextLimit - used) : null,
        over_limit: nextLimit > 0 && used >= nextLimit,
      }
    }
  }
  if ('enabled' in patch) {
    next.enabled = Boolean(patch.enabled)
    if (!next.enabled) {
      next.status = 'disabled'
      next.status_text = 'Отключён'
    } else if (next.configured || !next.requires_key) {
      next.status = 'ready'
      next.status_text = 'Готов (демо)'
    } else {
      next.status = 'needs_setup'
      next.status_text = 'Нужен API-ключ'
    }
  }
  if (typeof patch.api_key === 'string' && patch.api_key.trim()) {
    next.has_key = true
    next.configured = true
    if (next.enabled) {
      next.status = 'ready'
      next.status_text = 'Готов (демо)'
    }
  }
  provider = next
  providers = providers.map((item) => (item.id === id ? provider : item))
  emit('providers', providers)
  return provider
}

function fishVoicesFromState(): ProviderInfo {
  const provider = providers.find((item) => item.id === 'fish')
  if (!provider) throw new Error('Демо: провайдер fish не найден')
  return provider
}

function updateFallback(patch: Partial<FallbackSettings>): FallbackSettings {
  fallback = { ...fallback, ...patch }
  if (fallback.voice) {
    const available = freeVoices().some((voice) => voice.alias === fallback.voice)
    if (!available) {
      if (fallback.voice.startsWith('edge_')) {
        throw new Error('Демо: голос Edge недоступен')
      }
      throw new Error('Демо: локальный голос недоступен')
    }
  }
  return fallback
}

function makeSilentWav(seconds = 0.12): Blob {
  const rate = 8000
  const samples = Math.max(1, Math.floor(rate * seconds))
  const buffer = new ArrayBuffer(44 + samples * 2)
  const view = new DataView(buffer)
  const write = (offset: number, text: string): void => {
    for (let i = 0; i < text.length; i += 1) view.setUint8(offset + i, text.charCodeAt(i))
  }
  write(0, 'RIFF')
  view.setUint32(4, 36 + samples * 2, true)
  write(8, 'WAVE')
  write(12, 'fmt ')
  view.setUint32(16, 16, true)
  view.setUint16(20, 1, true)
  view.setUint16(22, 1, true)
  view.setUint32(24, rate, true)
  view.setUint32(28, rate * 2, true)
  view.setUint16(32, 2, true)
  view.setUint16(34, 16, true)
  write(36, 'data')
  view.setUint32(40, samples * 2, true)
  return new Blob([buffer], { type: 'audio/wav' })
}

export async function fetchVoiceTest(
  voice: string,
  text: string,
  _bypassProcessing = false,
): Promise<Blob> {
  if (typeof speechSynthesis === 'undefined' || typeof SpeechSynthesisUtterance === 'undefined') {
    throw new Error('В демо-режиме системный синтез недоступен — скачайте релиз для Windows')
  }
  const utterance = new SpeechSynthesisUtterance(text || 'Привет! Это проверка голоса.')
  utterance.lang = 'ru-RU'
  utterance.rate = voice.includes('slow') ? 0.8 : 1
  const ruVoice = speechSynthesis.getVoices().find((item) => item.lang.toLowerCase().startsWith('ru'))
  if (ruVoice) utterance.voice = ruVoice
  speechSynthesis.cancel()
  speechSynthesis.speak(utterance)
  return makeSilentWav()
}

export function subscribeEvents(options: EventStreamOptions): EventStreamSubscription {
  streamOptions = options
  const openHandle = setTimeout(() => options.onOpen?.(), 0)
  let closed = false
  return {
    close() {
      if (closed) return
      closed = true
      clearTimeout(openHandle)
      clearTimers()
      if (streamOptions === options) streamOptions = null
    },
  }
}

export async function api<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? 'GET').toUpperCase()
  const [rawPath, query = ''] = path.split('?')
  const pathname = rawPath
  const params = new URLSearchParams(query)
  let body: Record<string, unknown> | undefined
  if (typeof init?.body === 'string' && init.body) {
    try {
      body = JSON.parse(init.body) as Record<string, unknown>
    } catch {
      body = undefined
    }
  }
  const reply = (value: unknown): Promise<T> => Promise.resolve(clone(value) as T)

  if (method === 'GET') {
    if (pathname === '/api/status') return reply(buildStatus())
    if (pathname === '/api/jobs') return reply({ jobs })
    if (pathname === '/api/config') return reply(config)
    if (pathname === '/api/voices') return reply({ default: config.default_voice, voices: currentVoices(), models: modelsStatus })
    if (pathname === '/api/users') return reply({ users })
    if (pathname === '/api/chatters') {
      const limit = Math.max(1, Math.min(1000, Number(params.get('limit') ?? 300)))
      return reply({ chatters: chatters.slice(0, limit) })
    }
    if (pathname === '/api/audio/devices') {
      return reply({ devices, output: config.audio.output, device: config.audio.device, resolved_index: 0 })
    }
    if (pathname === '/api/autostart') return reply(autostart)
    if (pathname === '/api/auth/status') return reply(auth)
    if (pathname === '/api/channel_points/rewards') {
      if (!auth.tokens.scopes.includes('channel:read:redemptions')) {
        return Promise.reject(new Error('Демо: нет доступа к чтению наград Channel Points'))
      }
      return reply({ rewards: demoRewards })
    }
    if (pathname === '/api/logs') {
      const limit = Math.max(1, Math.min(500, Number(params.get('limit') ?? 300)))
      return reply({ logs: logs.slice(-limit) })
    }
    if (pathname === '/api/tts/providers') {
      const response: ProvidersResponse = {
        providers,
        fallback,
        local_voices: LOCAL_VOICES.map((voice) => ({ alias: voice.alias, label: voice.label })),
        free_voices: freeVoices(),
        cache,
      }
      return reply(response)
    }
    if (pathname === '/api/tts/fallback') return reply(fallback)
    if (pathname === '/api/tts/cache') return reply(cache)
    if (pathname === '/api/updates') return reply(updates)
  }

  if (method === 'POST') {
    if (pathname === '/api/bot/start') {
      startDemoBot()
      return reply(buildStatus())
    }
    if (pathname === '/api/bot/stop') {
      stopDemoBot()
      return reply(buildStatus())
    }
    if (pathname === '/api/skip') {
      skipDemo()
      return reply({ ok: true })
    }
    if (pathname === '/api/audio/state') {
      if (body?.volume !== undefined && body?.volume !== null) {
        const volume = Number(body.volume)
        if (!Number.isInteger(volume) || volume < 0 || volume > 100) {
          return Promise.reject(new Error('Громкость должна быть целым числом от 0 до 100.'))
        }
        audioVolume = volume
      }
      if (body?.muted !== undefined && body?.muted !== null) {
        audioMuted = Boolean(body.muted)
      }
      const status = buildStatus()
      emit('status', status)
      return reply(status)
    }
    if (pathname === '/api/channel_points/rewards' && body) {
      if (!auth.tokens.scopes.includes('channel:manage:redemptions')) {
        return Promise.reject(new Error('Демо: нужно разрешить управление наградами'))
      }
      const title = String(body.title ?? '').trim()
      if (!title || title.length > 45) {
        return Promise.reject(new Error('Название награды должно быть от 1 до 45 символов.'))
      }
      const cost = Number(body.cost)
      if (!Number.isInteger(cost) || cost < 1 || cost > 1_000_000_000) {
        return Promise.reject(new Error('Цена награды — целое число от 1 до 1 000 000 000 баллов.'))
      }
      if (demoRewards.some((reward) => reward.title.toLowerCase() === title.toLowerCase())) {
        return Promise.reject(new Error('Награда с таким названием уже существует — выберите другое название.'))
      }
      const prompt = String(body.prompt ?? '').trim()
      if (prompt.length > 200) {
        return Promise.reject(new Error('Подсказка зрителю — не длиннее 200 символов.'))
      }
      demoRewardSequence += 1
      const created: ChannelPointReward = {
        id: `demo-reward-${demoRewardSequence}`,
        title,
        cost,
        prompt,
        is_user_input_required: true,
        is_enabled: true,
        is_paused: false,
        should_redemptions_skip_request_queue: false,
        is_manageable: true,
      }
      demoRewards = [...demoRewards, created]
      config = {
        ...config,
        channel_points: {
          ...config.channel_points,
          reward_id: created.id,
          reward_title: created.title,
        },
      }
      emit('config', config)
      return reply({ reward: created, rewards: demoRewards })
    }
    if (pathname === '/api/auth/start') {
      const groups = Array.isArray(body?.groups) ? body.groups.map((item) => String(item)) : []
      const wantsPoints =
        groups.includes('channel_points') || (groups.length === 0 && config.channel_points.enabled)
      if (wantsPoints) demoChannelPointsGranted = true
      auth = demoAuth(true)
      emit('auth', auth)
      return reply({ flow: auth.flow, status: auth })
    }
    if (pathname === '/api/auth/cancel') {
      auth = { ...auth, flow: { ...auth.flow, state: 'idle', message: '' } }
      return reply(auth)
    }
    if (pathname === '/api/auth/logout') {
      demoChannelPointsGranted = false
      auth = demoAuth(false)
      emit('auth', auth)
      return reply(auth)
    }
    if (pathname === '/api/updates/check') {
      updates = { ...updates, state: 'up_to_date', latest_version: DEMO_VERSION, message: 'Демо-режим: обновления не требуются', checked_at: nowSec() }
      emit('update', updates)
      return reply(updates)
    }
    if (pathname === '/api/updates/download' || pathname === '/api/updates/install') {
      return Promise.reject(new Error('В демо-режиме обновления отключены'))
    }
    if (pathname === '/api/updates/dismiss') return reply(updates)
    if (pathname === '/api/autostart') {
      autostart = { ...autostart, enabled: Boolean(body?.enabled) }
      return reply(autostart)
    }
    if (pathname === '/api/users' && body) {
      const nick = String(body.nick ?? '').trim().replace(/^[#@]+/, '').toLowerCase()
      if (!nick) return Promise.reject(new Error('Демо: пустой ник'))
      const entry: UserEntry = {
        nick,
        level: String(body.level ?? 'whitelist'),
        voice: body.voice ? String(body.voice) : null,
        speak_nick: Boolean(body.speak_nick),
        no_command: Boolean(body.no_command),
        blocked: Boolean(body.blocked),
      }
      const existing = users.findIndex((item) => item.nick === nick)
      if (existing >= 0) users[existing] = entry
      else users = [...users, entry]
      chatters = Array.from(new Set([...chatters, nick]))
      emit('users', { users })
      return reply(entry)
    }
    if (pathname.startsWith('/api/tts/providers/') && pathname.endsWith('/check')) {
      const id = decodeURIComponent(pathname.slice('/api/tts/providers/'.length, -'/check'.length))
      const provider = patchProvider(id, {})
      provider.health = { ok: true, message: 'Демо: соединение успешно', has_free_credit: true }
      provider.checked_at = nowSec()
      return reply(provider)
    }
    if (pathname.startsWith('/api/tts/providers/') && pathname.endsWith('/refresh-voices')) {
      const id = decodeURIComponent(pathname.slice('/api/tts/providers/'.length, -'/refresh-voices'.length))
      return reply(patchProvider(id, {}))
    }
    if (pathname === '/api/tts/providers/fish/voices' && body) {
      const provider = fishVoicesFromState()
      const name = String(body.name ?? '').trim() || 'Новый голос'
      const slug = name.toLowerCase().replace(/[^a-z0-9а-яё]+/gi, '_').replace(/^_+|_+$/g, '') || `voice_${Date.now()}`
      let alias = `fish_${slug}`
      let suffix = 2
      while (provider.voices.some((voice) => voice.alias === alias)) {
        alias = `fish_${slug}_${suffix}`
        suffix += 1
      }
      provider.voices = [
        ...provider.voices,
        { alias, voice_id: String(body.voice_id ?? alias), name, description: 'Демо-голос' },
      ]
      emit('providers', providers)
      return reply(provider)
    }
    if (pathname.startsWith('/api/tts/providers/fish/voices/') && pathname.endsWith('/calibrate')) {
      return reply(fishVoicesFromState())
    }
  }

  if (method === 'PATCH') {
    if (pathname === '/api/config' && body) {
      config = deepMerge(config as unknown as Record<string, unknown>, body) as unknown as Config
      emit('config', config)
      addLog('INFO', '[настройки] сохранены (демо)')
      emit('status', buildStatus())
      return reply(config)
    }
    if (pathname === '/api/tts/fallback' && body) {
      try {
        fallback = updateFallback(body as Partial<FallbackSettings>)
      } catch (error) {
        return Promise.reject(error)
      }
      emit('providers', providers)
      return reply(fallback)
    }
    if (pathname === '/api/tts/cache' && body) {
      cache = { ...cache, enabled: Boolean(body.enabled) }
      emit('providers', providers)
      return reply(cache)
    }
    if (pathname.startsWith('/api/tts/providers/') && pathname.includes('/voices/')) {
      const provider = fishVoicesFromState()
      const alias = decodeURIComponent(pathname.split('/voices/')[1] ?? '')
      const voice = provider.voices.find((item) => item.alias === alias)
      if (voice && body?.name) voice.name = String(body.name)
      emit('providers', providers)
      return reply(provider)
    }
    if (pathname.startsWith('/api/tts/providers/')) {
      const id = decodeURIComponent(pathname.slice('/api/tts/providers/'.length))
      if (body) return reply(patchProvider(id, body))
    }
  }

  if (method === 'DELETE') {
    if (pathname.startsWith('/api/channel_points/rewards/')) {
      if (!auth.tokens.scopes.includes('channel:manage:redemptions')) {
        return Promise.reject(new Error('Демо: нужно разрешить управление наградами'))
      }
      const rewardId = decodeURIComponent(pathname.slice('/api/channel_points/rewards/'.length))
      const reward = demoRewards.find((item) => item.id === rewardId)
      if (!reward) {
        return Promise.reject(new Error('Награда не найдена — обновите список наград.'))
      }
      if (!reward.is_manageable) {
        return Promise.reject(new Error('Эту награду создали вручную в Twitch — удалить её из приложения нельзя.'))
      }
      demoRewards = demoRewards.filter((item) => item.id !== rewardId)
      const selectedReset = config.channel_points.reward_id === rewardId
      if (selectedReset) {
        config = {
          ...config,
          channel_points: {
            ...config.channel_points,
            enabled: false,
            reward_id: '',
            reward_title: '',
          },
        }
        emit('config', config)
      }
      return reply({ ok: true, rewards: demoRewards, selected_reset: selectedReset })
    }
    if (pathname.startsWith('/api/users/')) {
      const nick = decodeURIComponent(pathname.slice('/api/users/'.length)).toLowerCase()
      const before = users.length
      users = users.filter((item) => item.nick !== nick)
      if (users.length !== before) emit('users', { users })
      return reply({ ok: users.length !== before })
    }
    if (pathname.startsWith('/api/tts/providers/fish/voices/')) {
      const provider = fishVoicesFromState()
      const alias = decodeURIComponent(pathname.slice('/api/tts/providers/fish/voices/'.length))
      provider.voices = provider.voices.filter((voice) => voice.alias !== alias)
      emit('providers', providers)
      return reply(provider)
    }
  }

  return Promise.reject(new Error(`Демо: запрос не поддержан (${method} ${pathname})`))
}

seedDemoData()
