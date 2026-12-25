export type Level = 'all' | 'subscriber' | 'vip' | 'mod' | 'broadcaster' | 'whitelist'

export interface AllowRoles {
  all: boolean
  subscriber: boolean
  vip: boolean
  mod: boolean
}

export interface NickPrefixConfig {
  everyone: boolean
  subscriber: boolean
  vip: boolean
  mod: boolean
  broadcaster: boolean
  whitelist: boolean
}

export interface ChatFiltersConfig {
  skip_replies_to_others: boolean
  skip_mentions_of_others: boolean
  allow_streamer_exception: boolean
  strip_emotes: boolean
  third_party_emote_sets: boolean
  stop_words: string[]
  skip_repeated_token: boolean
  repeat_token_limit: number
  skip_consecutive_repeats: boolean
  repeat_message_limit: number
  repeat_window_sec: number
}

export interface Config {
  version: number
  channel: string
  command: string
  default_voice: string
  default_voice_random: boolean
  supertonic_speed: number
  supertonic_speeds: Record<string, number>
  server_port: number
  twitch_client_id: string
  twitch_client_secret: string
  twitch_client_secret_set?: boolean
  auto_start: boolean
  allow_roles: AllowRoles
  cooldown: Record<Level, number>
  max_chars: Record<Level, number>
  nick_prefix: NickPrefixConfig
  audio: { output: 'device' | 'overlay'; device: string | null }
  audio_fx: { enabled: boolean; preset: 'level' | 'clean' | 'broadcast' }
  latency: { warn_enabled: boolean; warn_ms: number; show_after_each: boolean }
  chat_filters: ChatFiltersConfig
  special_rules: { first_msg_without_command: boolean; first_msg_voice: string; first_msg_random: boolean }
  all_messages: { enabled: boolean }
  fast_chat: { enabled: boolean; threshold: number; window_sec: number; pause_sec: number; max_queue: number; max_backlog_sec: number }
  channel_points: {
    enabled: boolean
    reward_id: string
    reward_title: string
    skip_repeated_token: boolean
    skip_consecutive_repeats: boolean
  }
  updates: { auto_check: boolean; auto_install: boolean }
  hotkeys: { enabled: boolean; start: string; stop: string; skip: string }
  max_queue: number
}

export interface UpdateStatus {
  state:
    | 'idle'
    | 'checking'
    | 'up_to_date'
    | 'available'
    | 'downloading'
    | 'ready'
    | 'installing'
    | 'error'
  current_version: string
  latest_version: string
  notes_ru: string
  notes_en: string
  message: string
  progress: number
  downloaded_bytes: number
  total_bytes: number
  can_install: boolean
  install_supported: boolean
  checked_at: number | null
}

export interface JobTimings {
  queue_ms: number
  synth_ms: number
  fx_ms: number
  play_wait_ms: number
  total_ms: number
  first_sound_ms?: number
}

export interface JobTextSegment {
  text: string
  spoken: boolean
}

export interface Job {
  id: string
  message_id: string
  nick: string
  display_name: string
  level: string
  voice: string
  source?: string
  text: string
  speak_text?: string
  text_segments?: JobTextSegment[] | null
  status: 'queued' | 'synthesizing' | 'ready' | 'playing' | 'done' | 'skipped' | 'error'
  error: string | null
  skip_reason?: string | null
  fallback_from?: string | null
  fallback_voice?: string | null
  fallback_error?: string | null
  fallback_reason?: string | null
  engine?: string | null
  timings?: JobTimings | null
  duration_ms?: number | null
  play_started_at?: number | null
  created_at: number
  updated_at: number
}

export interface LogItem {
  ts: number
  time: string
  level: string
  message: string
}

export interface Status {
  version: string
  running: boolean
  bot_state: string
  bot_message: string
  channel: string
  overlay_url: string
  dock_url: string
  auth: {
    authorized: boolean
    login: string
    flow_state: string
    flow_message: string
  }
  audio: { output: string; device: string | null; volume: number; muted: boolean }
  queue: {
    generation: number
    playback: number
    active: number
    backlog_ms: number
    fast_chat_active: boolean
  }
  active_jobs: Job[]
  current_job: Job | null
  stats: { accepted: number; spoken: number; skipped: number; errors: number; started_at: number }
  voices: number
  default_voice: string
  hotkeys: { enabled: boolean; start: string; stop: string; skip: string }
}

export interface Voice {
  alias: string
  engine: string
  voice_id: string
  label: string
  description: string
  available: boolean
}

export interface ModelSource {
  label: string
  url: string
  license: string
}

export interface ModelsStatus {
  installed: boolean
  command: string
  missing_supertonic: string[]
  missing_piper: string[]
  total_supertonic: number
  total_piper: number
  total_voices: number
  sources: ModelSource[]
}

export interface ProviderModel {
  id: string
  label: string
  note?: string
}

export interface ProviderVoice {
  alias: string
  voice_id: string
  name: string
  description: string
}

export interface ProviderHealth {
  ok: boolean
  message: string
  credit?: number
  has_free_credit?: boolean | null
}

export interface ProviderFailure {
  at: number
  error: string
}

export interface FishVoiceSettings {
  speed: number
  volume: number
  latency: 'normal' | 'balanced' | 'low'
}

export interface FishAutoProfile {
  version?: number
  cleanup?: Record<string, unknown>
  recommended?: Record<string, number>
  metrics?: Record<string, number>
  calibrated_at?: number | null
}

export interface FishLibraryEntry {
  alias: string
  name: string
  voice_id: string
  own: boolean
  added: number
  settings: FishVoiceSettings
  manual_settings?: boolean
  auto?: FishAutoProfile | null
  unavailable?: boolean
  unavailable_reason?: string
  unavailable_at?: number | null
}

export interface ProviderUsage {
  month: string
  provider_id: string
  chars: number
  limit: number
  percent: number | null
  remaining: number | null
  over_limit: boolean
  warned_80: boolean
  warned_100: boolean
}

export interface ProviderInfo {
  id: string
  name: string
  enabled: boolean
  configured: boolean
  status: 'ready' | 'disabled' | 'needs_setup'
  status_text: string
  has_key: boolean
  requires_key: boolean
  key_optional: boolean
  needs_region: boolean
  needs_folder: boolean
  needs_base_url: boolean
  model_editable: boolean
  voice_editable: boolean
  experimental: boolean
  character_billed: boolean
  monthly_char_limit: number
  usage?: ProviderUsage | null
  model: string
  models: ProviderModel[]
  region: string
  base_url: string
  voice: string
  language: string
  language_editable: boolean
  folder_id: string
  supports_refresh: boolean
  hint: string
  voices: ProviderVoice[]
  library?: FishLibraryEntry[]
  health: ProviderHealth | null
  checked_at: number | null
  stats: { spoken: number; failed: number }
  latency?: { last_ms: number; avg_ms: number }
  failures: ProviderFailure[]
}

export interface FallbackSettings {
  to_local: boolean
  voice: string
}

export interface LocalVoiceOption {
  alias: string
  label: string
}

export interface CacheSettings {
  enabled: boolean
  max_entries: number
  max_bytes: number
  max_text_chars: number
}

export interface ProvidersResponse {
  providers: ProviderInfo[]
  fallback: FallbackSettings
  local_voices: LocalVoiceOption[]
  free_voices: LocalVoiceOption[]
  cache: CacheSettings
}

export interface UserEntry {
  nick: string
  level: string
  voice: string | null
  speak_nick: boolean
  no_command: boolean
  blocked: boolean
}

export interface Device {
  index: number
  name: string
  channels: number
  default: boolean
}

export interface AuthFlow {
  state: string
  message: string
  user_code: string
  verification_uri: string
  login: string
  mode: 'public' | 'confidential' | string
}

export interface AuthScopeGroup {
  scopes: string[]
  missing: string[]
  granted: boolean
  required: boolean
}

export interface AuthStatus {
  tokens: {
    authorized: boolean
    login: string
    user_id: string
    scopes: string[]
    required_scopes: string[]
    scope_groups?: Record<string, AuthScopeGroup>
    extra_scopes: string[]
    expires_at: number | null
    refresh_issued_at?: number | null
    has_tokens?: boolean
    client_bound?: boolean
    client_mismatch?: boolean
    client_missing?: boolean
  }
  flow: AuthFlow
  client_id: string
  default_client_id: string
  client_mode: 'public' | 'confidential' | string
  client_configured: boolean
}

export interface ChannelPointReward {
  id: string
  title: string
  cost: number
  prompt: string
  is_user_input_required: boolean
  is_enabled: boolean
  is_paused: boolean
  should_redemptions_skip_request_queue: boolean
  is_manageable: boolean
}

export interface ChannelPointRewardCreate {
  title: string
  cost: number
  prompt: string
  background_color: string
  global_cooldown_seconds: number
}

export interface AutostartStatus {
  enabled: boolean
  command: string
  supported: boolean
}
