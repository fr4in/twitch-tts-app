<script lang="ts">
  import { onMount } from 'svelte'
  import {
    Save,
    RotateCcw,
    Radio,
    ShieldCheck,
    Volume2,
    SlidersHorizontal,
    Timer,
    Cloud,
    KeyRound,
    Keyboard,
    Power,
    RefreshCw,
    ExternalLink,
    Copy,
    Check,
    LogOut,
    LoaderCircle,
    Filter,
    X,
  } from '@lucide/svelte'
  import Toggle from '../components/Toggle.svelte'
  import CloudProviders from '../components/CloudProviders.svelte'
  import ChannelPointsSettings from '../components/ChannelPointsSettings.svelte'
  import { app } from '../lib/state.svelte'
  import type { SettingsSection } from '../lib/state.svelte'
  import { formatHotkey, LEVEL_LABELS, LEVEL_ORDER, pluralize } from '../lib/format'
  import { HOTKEY_MODIFIER_HINT, isAllowedHotkey } from '../lib/hotkeys'
  import type { Config, Level } from '../lib/types'

  const RANDOM_VOICE = '__random_voice__'
  const NICK_PREFIX_ROLES = [
    { key: 'subscriber', label: 'Подписчики' },
    { key: 'vip', label: 'VIP' },
    { key: 'mod', label: 'Модераторы' },
    { key: 'broadcaster', label: 'Стример' },
    { key: 'whitelist', label: 'Whitelist' },
  ] as const

  const FALLBACK: Config = {
    version: 2,
    channel: '',
    command: '!tts',
    default_voice: 'f1',
    default_voice_random: false,
    supertonic_speed: 0.9,
    supertonic_speeds: {},
    server_port: 52741,
    twitch_client_id: 'ygcckbrf7xfdmd12gwh2uxcyrn7r1h',
    twitch_client_secret: '',
    auto_start: true,
    allow_roles: { all: false, subscriber: false, vip: false, mod: false },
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
      skip_replies_to_others: false,
      skip_mentions_of_others: false,
      allow_streamer_exception: true,
      strip_emotes: false,
      third_party_emote_sets: true,
      stop_words: [],
      skip_repeated_token: false,
      repeat_token_limit: 3,
      skip_consecutive_repeats: false,
      repeat_message_limit: 2,
      repeat_window_sec: 30,
    },
    special_rules: { first_msg_without_command: false, first_msg_voice: '', first_msg_random: false },
    all_messages: { enabled: false },
    fast_chat: { enabled: true, threshold: 5, window_sec: 10, pause_sec: 3, max_queue: 5, max_backlog_sec: 3 },
    channel_points: {
      enabled: false,
      reward_id: '',
      reward_title: '',
      skip_repeated_token: true,
      skip_consecutive_repeats: true,
    },
    updates: { auto_check: true, auto_install: false },
    hotkeys: { enabled: false, start: '', stop: '', skip: '' },
    max_queue: 30,
  }

  const FX_DESCRIPTIONS: Record<Config['audio_fx']['preset'], string> = {
    level:
      'Обрезка тишины по краям, плавные края, выравнивание громкости всех голосов и сервисов к одному уровню и ограничитель пиков (потолок −1 dBFS). Тембр не меняется.',
    clean:
      'Всё из «Ровной громкости» + срез гула ниже 90 Гц, лёгкое уменьшение бубнения (~300 Гц), чуть больше присутствия (~3 кГц) и мягкий компрессор 2:1.',
    broadcast:
      'Плотнее и громче: срез гула, подъём присутствия, компрессор 3:1 и более высокая целевая громкость. Заметнее меняет исходный тембр — для «эфирного» звука.',
  }

  function cloneConfig(cfg: Config): Config {
    return JSON.parse(JSON.stringify(cfg)) as Config
  }

  const initialConfig = cloneConfig(app.config ?? FALLBACK)
  let draft = $state<Config>(initialConfig)
  let original = $state(JSON.stringify(initialConfig))
  let stopWordsInput = $state((initialConfig.chat_filters?.stop_words ?? []).join('\n'))

  function parseStopWords(value: string): string[] {
    const seen = new Set<string>()
    const out: string[] = []
    for (const part of value.split(/[\s,]+/)) {
      const word = part.trim().toLowerCase()
      if (word && !seen.has(word)) {
        seen.add(word)
        out.push(word)
      }
    }
    return out
  }

  function setStopWordsInput(value: string): void {
    stopWordsInput = value
    draft.chat_filters.stop_words = parseStopWords(value)
  }

  function syncDraft(next: Config): void {
    draft = cloneConfig(next)
    original = JSON.stringify(draft)
    stopWordsInput = (draft.chat_filters?.stop_words ?? []).join('\n')
  }

  function resetCooldowns() {
    for (const level of LEVEL_ORDER) draft.cooldown[level] = 0
  }
  let saving = $state(false)
  let copied = $state(false)
  let copiedDock = $state(false)
  let showSecret = $state(false)
  let advancedOpen = $state(false)
  let clearClientSecret = $state(false)

  const dirty = $derived(JSON.stringify(draft) !== original || clearClientSecret)
  const availableVoices = $derived(app.voices.filter((voice) => voice.available))
  const auth = $derived(app.auth)
  const flowWaiting = $derived(auth?.flow?.state === 'waiting')
  const flowFailed = $derived(auth?.flow?.state === 'failed')
  const requiredScopes = $derived(auth?.tokens.required_scopes ?? ['user:read:chat'])
  const extraScopes = $derived(auth?.tokens.extra_scopes ?? [])
  const tokenScopes = $derived(auth?.tokens.scopes ?? [])
  const channelPointsScopeStatus = $derived(
    tokenScopes.includes('channel:manage:redemptions')
      ? tokenScopes.includes('channel:read:redemptions')
        ? '+ награды'
        : '+ управление наградами'
      : tokenScopes.includes('channel:read:redemptions')
        ? '+ награды (чтение)'
        : '',
  )
  const defaultClientId = $derived(auth?.default_client_id || '')
  const savedSecretExists = $derived(Boolean(draft.twitch_client_secret_set) && !clearClientSecret)
  const effectiveMode = $derived(draft.twitch_client_secret || savedSecretExists ? 'confidential' : 'public')
  const usingCustomApp = $derived(Boolean(defaultClientId && draft.twitch_client_id && draft.twitch_client_id !== defaultClientId))
  const tokenNeedsRelogin = $derived(Boolean(auth?.tokens.has_tokens && (auth.tokens.client_mismatch || auth.tokens.client_missing)))
  const updateState = $derived(app.updates?.state ?? 'idle')
  const updateBusy = $derived(
    updateState === 'checking' || updateState === 'downloading' || updateState === 'installing',
  )
  const updateNotes = $derived(app.updates?.notes_ru || app.updates?.notes_en || '')
  const updatePercent = $derived(Math.max(0, Math.min(100, Number(app.updates?.progress ?? 0))))
  const updateCurrent = $derived(app.updates?.current_version || app.status?.version || '')
  const updateLatest = $derived(app.updates?.latest_version || '')

  function formatBytes(bytes: number): string {
    const value = Number(bytes) || 0
    if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} ГБ`
    if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} МБ`
    if (value >= 1024) return `${(value / 1024).toFixed(0)} КБ`
    return `${value} Б`
  }

  onMount(() => {
    void app.refreshDevices()
    void app.refreshAuth()
    void app.refreshAutostart()
    if (!app.config) {
      void app.refreshConfig().then(() => {
        if (app.config) {
          syncDraft(app.config)
        }
      })
    }
  })

  function reset(): void {
    draft = JSON.parse(original) as Config
    stopWordsInput = (draft.chat_filters?.stop_words ?? []).join('\n')
    clearClientSecret = false
  }

  function useDefaultApp(): void {
    if (defaultClientId) draft.twitch_client_id = defaultClientId
    if (draft.twitch_client_secret_set) clearClientSecret = true
    draft.twitch_client_secret = ''
  }

  function removeStoredSecret(): void {
    if (draft.twitch_client_secret_set) clearClientSecret = true
    draft.twitch_client_secret = ''
  }

  function undoRemoveSecret(): void {
    clearClientSecret = false
  }

  function setDefaultVoiceChoice(value: string): void {
    if (value === RANDOM_VOICE) {
      draft.default_voice_random = true
      return
    }
    draft.default_voice_random = false
    draft.default_voice = value
  }

  function setFirstMsgVoiceChoice(value: string): void {
    if (value === RANDOM_VOICE) {
      draft.special_rules.first_msg_random = true
      return
    }
    draft.special_rules.first_msg_random = false
    draft.special_rules.first_msg_voice = value
  }

  function setAutoInstall(value: boolean): void {
    draft.updates.auto_install = value
    if (value) draft.updates.auto_check = true
  }

  async function save(): Promise<void> {
    const hotkeyError = validateHotkeyDraft()
    if (hotkeyError) {
      app.toast(hotkeyError, 'error')
      return
    }
    saving = true
    try {
      const payload = JSON.parse(JSON.stringify(draft)) as Record<string, unknown>
      if (app.config?.channel_points) {
        // Карточка Channel Points сохраняется сразу, не перетираем её устаревшим draft.
        payload.channel_points = app.config.channel_points
      }
      if (clearClientSecret && !draft.twitch_client_secret) {
        payload.twitch_client_secret_clear = true
      }
      const saved = await app.patchConfig(payload)
      syncDraft(saved)
      clearClientSecret = false
      app.toast('Настройки сохранены', 'success')
      await Promise.all([app.refreshDevices(), app.refreshAuth(), app.refreshAutostart(), app.refreshStatus()])
    } catch (error) {
      app.toast(error instanceof Error ? error.message : String(error), 'error')
    } finally {
      saving = false
    }
  }

  function hotkeyFromEvent(event: KeyboardEvent): string | null {
    if (['Control', 'Alt', 'Shift', 'Meta'].includes(event.key)) return null
    const parts: string[] = []
    if (event.ctrlKey) parts.push('ctrl')
    if (event.altKey) parts.push('alt')
    if (event.shiftKey) parts.push('shift')
    if (event.metaKey) parts.push('win')
    let key = ''
    const code = event.code || ''
    if (code.startsWith('Numpad') && /^[0-9]$/.test(code.slice(6))) {
      key = `kp_${code.slice(6)}`
    } else if (/^F([1-9]|1[0-9]|2[0-4])$/.test(event.key)) {
      key = event.key.toLowerCase()
    } else if (/^[a-zA-Z]$/.test(event.key)) {
      key = event.key.toLowerCase()
    } else if (/^[0-9]$/.test(event.key)) {
      key = event.key
    } else {
      const map: Record<string, string> = {
        ' ': 'space',
        Enter: 'enter',
        Tab: 'tab',
        Escape: 'esc',
        Backspace: 'backspace',
        Delete: 'delete',
        Insert: 'insert',
        Home: 'home',
        End: 'end',
        PageUp: 'pgup',
        PageDown: 'pgdn',
        ArrowLeft: 'left',
        ArrowRight: 'right',
        ArrowUp: 'up',
        ArrowDown: 'down',
      }
      key = map[event.key] || ''
    }
    if (!key) return null
    return [...parts, key].join('+')
  }

  function validateHotkeyDraft(): string | null {
    const saved = app.config?.hotkeys
    for (const field of ['start', 'stop', 'skip'] as const) {
      const value = (draft.hotkeys[field] || '').trim()
      if (!value) continue
      const unchanged =
        saved &&
        saved.enabled === draft.hotkeys.enabled &&
        (saved[field] || '').trim().toLowerCase() === value.toLowerCase()
      if (unchanged) continue
      if (!isAllowedHotkey(value)) {
        return `Хоткей «${value}»: добавьте модификатор (Ctrl/Alt/Shift/Win) или выберите F1–F24 / NumPad`
      }
    }
    return null
  }

  function captureHotkey(event: KeyboardEvent, field: 'start' | 'stop' | 'skip'): void {
    event.preventDefault()
    const value = hotkeyFromEvent(event)
    if (!value) return
    if (!isAllowedHotkey(value)) {
      app.toast(HOTKEY_MODIFIER_HINT, 'error')
      return
    }
    draft.hotkeys[field] = value
  }

  function clearHotkey(field: 'start' | 'stop' | 'skip'): void {
    draft.hotkeys[field] = ''
  }

  async function copyOverlayUrl(): Promise<void> {
    const port = draft.server_port || 52741
    try {
      await navigator.clipboard.writeText(`http://127.0.0.1:${port}/overlay`)
      copied = true
      window.setTimeout(() => (copied = false), 1800)
    } catch {
      app.toast('Не удалось скопировать адрес', 'error')
    }
  }

  async function copyDockUrl(): Promise<void> {
    const url =
      app.status?.dock_url || `http://127.0.0.1:${draft.server_port || 52741}/dock`
    try {
      await navigator.clipboard.writeText(url)
      copiedDock = true
      window.setTimeout(() => (copiedDock = false), 1800)
    } catch {
      app.toast('Не удалось скопировать адрес', 'error')
    }
  }

  async function copyText(text: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(text)
      app.toast('Скопировано', 'success')
    } catch {
      /* ignore */
    }
  }

  const SETTINGS_SECTIONS: { id: SettingsSection; label: string }[] = [
    { id: 'chat', label: 'Общее и чат' },
    { id: 'sound', label: 'Звук и голоса' },
    { id: 'connections', label: 'Подключения' },
    { id: 'app', label: 'Приложение' },
  ]

  function selectSection(section: SettingsSection): void {
    if (app.settingsSection === section) return
    app.settingsSection = section
    document.querySelector('main')?.scrollTo({ top: 0 })
    window.scrollTo({ top: 0 })
  }

  function handleTabKeydown(event: KeyboardEvent, index: number): void {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
    event.preventDefault()
    let next = index
    if (event.key === 'ArrowRight') next = (index + 1) % SETTINGS_SECTIONS.length
    else if (event.key === 'ArrowLeft') next = (index - 1 + SETTINGS_SECTIONS.length) % SETTINGS_SECTIONS.length
    else if (event.key === 'Home') next = 0
    else if (event.key === 'End') next = SETTINGS_SECTIONS.length - 1
    const section = SETTINGS_SECTIONS[next]
    selectSection(section.id)
    document.getElementById(`settings-tab-${section.id}`)?.focus()
  }
</script>

<div class="mx-auto flex max-w-4xl flex-col gap-4 pb-24">
    <div class="border-b border-white/[0.08]">
      <div class="flex flex-wrap gap-6" role="tablist" aria-label="Разделы настроек">
        {#each SETTINGS_SECTIONS as section, index (section.id)}
          <button
            type="button"
            role="tab"
            id={`settings-tab-${section.id}`}
            aria-selected={app.settingsSection === section.id}
            aria-controls="settings-panel"
            tabindex={app.settingsSection === section.id ? 0 : -1}
            class="-mb-px border-b-2 px-0 py-2 text-[13px] font-medium transition-colors {app.settingsSection === section.id ? 'border-[var(--accent)] text-zinc-100' : 'border-transparent text-zinc-500 hover:text-zinc-200'}"
            onclick={() => selectSection(section.id)}
            onkeydown={(event) => handleTabKeydown(event, index)}
          >
            {section.label}
          </button>
        {/each}
      </div>
    </div>

    <div
      id="settings-panel"
      role="tabpanel"
      aria-labelledby={`settings-tab-${app.settingsSection}`}
      class="flex flex-col gap-4"
    >
    {#if app.settingsSection === 'chat'}
    <!-- Канал и команда -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-[#9146ff]/15 text-[#c4a7ff]">
          <Radio size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Канал и команда</h2>
          <p class="text-xs text-zinc-500">Где слушаем чат и как вызывают озвучку</p>
        </div>
      </div>
      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label class="label mb-1.5 block" for="set-channel">Канал Twitch</label>
          <input id="set-channel" class="input" bind:value={draft.channel} placeholder="например, my_channel" />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-default-voice">Голос по умолчанию</label>
          <select
            id="set-default-voice"
            class="select"
            value={draft.default_voice_random ? RANDOM_VOICE : draft.default_voice}
            onchange={(event) => setDefaultVoiceChoice(event.currentTarget.value)}
          >
            <option value={RANDOM_VOICE}>Случайный голос</option>
            {#each availableVoices as voice}
              <option value={voice.alias}>{voice.label}</option>
            {/each}
          </select>
          {#if draft.default_voice_random}
            <p class="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
              Случайный из всех доступных голосов — локальных и подключённых облачных. Личные голоса и голос, указанный в команде, не меняются.
            </p>
          {/if}
        </div>
      </div>
      <div class="mt-4">
        <div class="mb-1.5 flex items-center justify-between gap-3">
          <label class="label block" for="set-command">Команда</label>
          <div
            class="flex items-center gap-2"
            title="Озвучивать все сообщения без команды (команда остаётся для ручного выбора голоса)"
          >
            <span class="text-[11.5px] text-zinc-400">Без команды</span>
            <Toggle checked={draft.all_messages.enabled} onchange={(value) => (draft.all_messages.enabled = value)} />
          </div>
        </div>
        <input
          id="set-command"
          class="input mono disabled:cursor-not-allowed disabled:opacity-40"
          bind:value={draft.command}
          placeholder="!tts"
          disabled={draft.all_messages.enabled}
        />
        {#if draft.all_messages.enabled}
          <p class="mt-1.5 text-[11px] text-zinc-500">
            Доступ к озвучке без команды определяется настройками ролей в разделе «Доступ, кулдауны и лимиты».
          </p>
        {/if}
      </div>
      <div class="mt-4 flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <div>
          <p class="text-[13px] font-medium text-zinc-200">Запускать бота сразу при старте приложения</p>
          <p class="text-[11.5px] text-zinc-500">Иначе бота нужно включить кнопкой «Запустить бота» в шапке</p>
        </div>
        <Toggle checked={draft.auto_start} onchange={(value) => (draft.auto_start = value)} />
      </div>
    </section>

    <!-- Доступ и лимиты -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-400/10 text-emerald-300">
          <ShieldCheck size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Доступ, кулдауны и лимиты</h2>
          <p class="text-xs text-zinc-500">Стример и whitelist могут всё; «Все зрители» открывает доступ всем, остальные тумблеры — для отдельных ролей</p>
        </div>
      </div>
      <div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {#each ['all', 'subscriber', 'vip', 'mod'] as const as role}
          <label
            class="flex items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2.5 {role !== 'all' && draft.allow_roles.all ? 'opacity-50' : 'cursor-pointer'}"
          >
            <span class="text-[13px] text-zinc-200">{role === 'all' ? 'Все зрители' : LEVEL_LABELS[role]}</span>
            <Toggle
              checked={draft.allow_roles[role]}
              onchange={(value) => (draft.allow_roles[role] = value)}
              disabled={role !== 'all' && draft.allow_roles.all}
            />
          </label>
        {/each}
      </div>
      {#if draft.allow_roles.all}
        <p class="mt-1.5 text-[11px] text-zinc-500">
          Доступ открыт всем зрителям, включая подписчиков, VIP и модераторов.
        </p>
      {/if}
      <div class="mt-4 flex items-center justify-between gap-3">
        <span class="text-[11px] uppercase tracking-wider text-zinc-500">Кулдаун и лимит по ролям</span>
        <button type="button" class="btn btn-outline btn-sm" onclick={resetCooldowns}>Все кулдауны = 0</button>
      </div>
      <div class="mt-2 overflow-x-auto">
        <table class="w-full text-left text-[13px]">
          <thead>
            <tr class="border-b border-white/[0.06] text-[11px] uppercase tracking-wider text-zinc-500">
              <th class="py-2 pr-3 font-medium">Уровень</th>
              <th class="px-3 py-2 font-medium">Кулдаун, сек</th>
              <th class="px-3 py-2 font-medium">Символов в сообщении</th>
            </tr>
          </thead>
          <tbody>
            {#each LEVEL_ORDER as level}
              <tr class="border-b border-white/[0.04] last:border-0">
                <td class="py-2 pr-3 text-zinc-200">{LEVEL_LABELS[level]}</td>
                <td class="px-3 py-2">
                  <input type="number" min="0" class="input max-w-[120px] py-1.5" bind:value={draft.cooldown[level]} />
                </td>
                <td class="px-3 py-2">
                  <input type="number" min="1" class="input max-w-[120px] py-1.5" bind:value={draft.max_chars[level]} />
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
      <p class="mt-2 text-[11px] text-zinc-500">
        Кулдаун и лимит выбираются по роли зрителя: подписчик — «Подписчики», VIP — «VIP», зритель без бейджа — «Без роли».
        Лимит применяется к тексту сообщения; префикс «ник пишет:» добавляется сверх лимита.
      </p>
      <div class="mt-4 flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div>
          <p class="text-[13px] font-medium text-zinc-200">Префикс «ник пишет:»</p>
          <p class="mt-1 text-[11.5px] text-zinc-500">
            Добавлять ник перед текстом сообщения. Личное разрешение включается в карточке пользователя в разделе «Пользователи».
          </p>
          <div class="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3">
            <label class="flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2">
              <span class="text-[13px] text-zinc-200">Все зрители</span>
              <Toggle
                checked={draft.nick_prefix.everyone}
                onchange={(value) => (draft.nick_prefix.everyone = value)}
              />
            </label>
            {#each NICK_PREFIX_ROLES as item}
              <label
                class="flex items-center justify-between gap-3 rounded-lg border border-white/[0.06] bg-white/[0.02] px-3 py-2 {draft.nick_prefix.everyone ? 'opacity-50' : 'cursor-pointer'}"
              >
                <span class="text-[13px] text-zinc-200">{item.label}</span>
                <Toggle
                  checked={draft.nick_prefix[item.key]}
                  onchange={(value) => (draft.nick_prefix[item.key] = value)}
                  disabled={draft.nick_prefix.everyone}
                />
              </label>
            {/each}
          </div>
          {#if draft.nick_prefix.everyone}
            <p class="mt-1.5 text-[11px] text-zinc-500">
              Включено для всех — отдельные категории уже не важны.
            </p>
          {/if}
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Первое сообщение без команды</p>
            <p class="text-[11.5px] text-zinc-500">
              Озвучивать первое сообщение нового зрителя без !tts — по настоящему тегу Twitch <span class="mono">first-msg</span> из IRC (работает, даже если роли не допущены к команде)
            </p>
          </div>
          <Toggle checked={draft.special_rules.first_msg_without_command} onchange={(value) => (draft.special_rules.first_msg_without_command = value)} />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-first-voice">Голос для первого сообщения</label>
          <select
            id="set-first-voice"
            class="select max-w-xs disabled:cursor-not-allowed disabled:opacity-50"
            disabled={!draft.special_rules.first_msg_without_command}
            value={draft.special_rules.first_msg_random ? RANDOM_VOICE : draft.special_rules.first_msg_voice}
            onchange={(event) => setFirstMsgVoiceChoice(event.currentTarget.value)}
          >
            <option value="">Как обычно</option>
            <option value={RANDOM_VOICE}>Случайный голос</option>
            {#each availableVoices as voice}
              <option value={voice.alias}>{voice.label}</option>
            {/each}
          </select>
          <p class="mt-1.5 text-[11px] text-zinc-500">
            Применяется, если голос не указан в команде явно и у зрителя нет персонального голоса.
          </p>
        </div>
      </div>
      <div class="mt-4 flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="max-w-[220px]">
          <label class="label mb-1.5 block" for="set-max-queue">Максимум сообщений в очереди</label>
          <input id="set-max-queue" type="number" min="1" max="500" class="input" bind:value={draft.max_queue} />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Автоматически замедлять озвучку при быстром чате</p>
            <p class="text-[11.5px] text-zinc-500">
              Если подходящих сообщений больше порога за {draft.fast_chat.window_sec} с — пауза между озвучками, лишние сообщения пропускаются, очередь не растёт. Когда темп спадает, всё снова озвучивается как обычно. Работает и с командой, и в режиме без команды.
            </p>
          </div>
          <Toggle checked={draft.fast_chat.enabled} onchange={(value) => (draft.fast_chat.enabled = value)} />
        </div>
        {#if draft.fast_chat.enabled}
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label class="label mb-1.5 block" for="set-fast-threshold">Порог: сообщений за {draft.fast_chat.window_sec} с</label>
              <input id="set-fast-threshold" type="number" min="1" max="1000" class="input" bind:value={draft.fast_chat.threshold} />
            </div>
            <div>
              <label class="label mb-1.5 block" for="set-fast-pause">Пауза между озвучками, с</label>
              <input id="set-fast-pause" type="number" min="0" max="120" class="input" bind:value={draft.fast_chat.pause_sec} />
            </div>
            <div class="sm:col-span-2">
              <label class="label mb-1.5 block" for="set-fast-backlog">Максимальное отставание от чата, с</label>
              <input id="set-fast-backlog" type="number" min="0" max="120" step="0.5" class="input max-w-[180px]" bind:value={draft.fast_chat.max_backlog_sec} />
              <p class="mt-1.5 text-[11px] text-zinc-500">
                Если очередь уже задерживает звук дольше этого времени, новые сообщения пропускаются, а устаревшие не озвучиваются. 0 — отключить ограничение.
              </p>
            </div>
          </div>
        {/if}
      </div>
    </section>

    <!-- Фильтры сообщений -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-fuchsia-400/10 text-fuchsia-300">
          <Filter size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Фильтры сообщений</h2>
          <p class="text-xs text-zinc-500">Какие сообщения не озвучивать: ответы и упоминания, смайлы, стоп-слова и спам повторами</p>
        </div>
      </div>

      <div class="flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Не озвучивать ответы (reply) другим зрителям</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Ответы определяются по данным Twitch, без разбора текста; reply на стримера и на самого себя проходят.
            </p>
          </div>
          <Toggle
            checked={draft.chat_filters.skip_replies_to_others}
            onchange={(value) => (draft.chat_filters.skip_replies_to_others = value)}
          />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Не озвучивать @упоминания других зрителей</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Упоминания берутся из разметки Twitch. Упоминание @стримера имеет приоритет над остальными.
            </p>
          </div>
          <Toggle
            checked={draft.chat_filters.skip_mentions_of_others}
            onchange={(value) => (draft.chat_filters.skip_mentions_of_others = value)}
          />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4 {draft.chat_filters.skip_replies_to_others || draft.chat_filters.skip_mentions_of_others ? '' : 'opacity-50'}">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Исключение для стримера</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Если в сообщении упомянут @{draft.channel || 'стример'} или это ответ ему — сообщение озвучивается.
            </p>
          </div>
          <Toggle
            checked={draft.chat_filters.allow_streamer_exception}
            onchange={(value) => (draft.chat_filters.allow_streamer_exception = value)}
            disabled={!draft.chat_filters.skip_replies_to_others && !draft.chat_filters.skip_mentions_of_others}
          />
        </div>
      </div>

      <div class="mt-3 flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Не читать смайлы</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Смайлы Twitch и бит-смайлы вырезаются по разметке сообщения, Unicode-эмодзи — по символам.
              Список не нужен. Если кроме смайлов ничего не осталось, сообщение пропускается.
            </p>
          </div>
          <Toggle
            checked={draft.chat_filters.strip_emotes}
            onchange={(value) => (draft.chat_filters.strip_emotes = value)}
          />
        </div>
        {#if draft.chat_filters.strip_emotes}
          <div class="rounded-lg border border-white/[0.06] bg-white/[0.02] p-3">
            <div class="flex items-center justify-between gap-4">
              <div>
                <p class="text-[13px] font-medium text-zinc-200">Учитывать смайлы 7TV / BTTV / FFZ</p>
                <p class="mt-0.5 text-[11.5px] text-zinc-500">
                  Коды автоматически загружаются из публичных наборов канала и кэшируются в памяти.
                  Если сервис недоступен, работают только смайлы Twitch. Коды из одних кириллических букв
                  (например, «ВСЁ») считаются обычными словами и не вырезаются; при необходимости добавьте их в стоп-слова.
                </p>
              </div>
              <Toggle
                checked={draft.chat_filters.third_party_emote_sets}
                onchange={(value) => (draft.chat_filters.third_party_emote_sets = value)}
              />
            </div>
          </div>
        {/if}
      </div>

      <div class="mt-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <label class="label mb-1.5 block" for="set-stop-words">Стоп-слова</label>
        <textarea
          id="set-stop-words"
          rows="3"
          class="input resize-y"
          placeholder="например: эх, хм"
          value={stopWordsInput}
          oninput={(event) => setStopWordsInput(event.currentTarget.value)}
        ></textarea>
        <p class="mt-1.5 text-[11.5px] leading-relaxed text-zinc-500">
          Слова и коды смайлов, которые не нужно произносить: удаляются из текста целиком, без учёта регистра.
          По одному в строке или через запятую; если после удаления текста не осталось — сообщение пропускается.
        </p>
      </div>

      <div class="mt-3 flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Пропускать повторы слов, смайлов и фраз</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Например: «привет привет привет», «Kappa Kappa Kappa» или «привет как дела» три раза подряд.
              Работает для любых слов, фраз и кодов, даже если смайл не распознан.
            </p>
          </div>
          <Toggle
            checked={draft.chat_filters.skip_repeated_token}
            onchange={(value) => (draft.chat_filters.skip_repeated_token = value)}
          />
        </div>
        {#if draft.chat_filters.skip_repeated_token}
          <div class="max-w-[220px]">
            <label class="label mb-1.5 block" for="set-repeat-token-limit">Повторов подряд (слова или фразы)</label>
            <input
              id="set-repeat-token-limit"
              type="number"
              min="2"
              max="50"
              class="input"
              bind:value={draft.chat_filters.repeat_token_limit}
            />
          </div>
        {/if}
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Пропускать одинаковые сообщения подряд</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Тот же зритель и тот же текст в пределах окна; «привет» → «привет привет» → «привет привет привет»
              и повторы одной фразы считаются одной серией. Другой текст сбрасывает серию.
            </p>
          </div>
          <Toggle
            checked={draft.chat_filters.skip_consecutive_repeats}
            onchange={(value) => (draft.chat_filters.skip_consecutive_repeats = value)}
          />
        </div>
        {#if draft.chat_filters.skip_consecutive_repeats}
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div>
              <label class="label mb-1.5 block" for="set-repeat-message-limit">Повторов подряд</label>
              <input
                id="set-repeat-message-limit"
                type="number"
                min="2"
                max="100"
                class="input"
                bind:value={draft.chat_filters.repeat_message_limit}
              />
            </div>
            <div>
              <label class="label mb-1.5 block" for="set-repeat-window">Окно, сек</label>
              <input
                id="set-repeat-window"
                type="number"
                min="1"
                max="3600"
                class="input"
                bind:value={draft.chat_filters.repeat_window_sec}
              />
            </div>
          </div>
        {/if}
      </div>
      <p class="mt-2 text-[11px] leading-relaxed text-zinc-500">
        Фильтры проверяются до кулдауна и очереди: пропущенное сообщение не тратит кулдаун.
        Причины пропусков видны в истории «Очереди», без всплывающих уведомлений.
        Изменения вступают после нажатия «Сохранить».
      </p>
    </section>

    {:else if app.settingsSection === 'sound'}
    <!-- Аудио -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-400/10 text-sky-300">
          <Volume2 size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Звук и OBS</h2>
          <p class="text-xs text-zinc-500">Куда выводить озвучку</p>
        </div>
      </div>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <button
          type="button"
          class="rounded-xl border p-3.5 text-left transition-colors {draft.audio.output === 'device' ? '!border-[#9146ff]/60 bg-[#9146ff]/[0.08]' : 'border-white/[0.08] bg-white/[0.02]'}"
          onclick={() => (draft.audio.output = 'device')}
        >
          <p class="text-[13px] font-semibold text-zinc-100">Устройство вывода</p>
          <p class="mt-1 text-[11.5px] leading-relaxed text-zinc-500">
            напрямую в Windows: колонки, наушники или <span class="text-zinc-300">CABLE Input</span> для VB-Cable.
            Для OBS подойдёт «Захват звука приложения».
          </p>
        </button>
        <button
          type="button"
          class="rounded-xl border p-3.5 text-left transition-colors {draft.audio.output === 'overlay' ? '!border-[#9146ff]/60 bg-[#9146ff]/[0.08]' : 'border-white/[0.08] bg-white/[0.02]'}"
          onclick={() => (draft.audio.output = 'overlay')}
        >
          <p class="text-[13px] font-semibold text-zinc-100">OBS Overlay (Browser Source)</p>
          <p class="mt-1 text-[11.5px] leading-relaxed text-zinc-500">
            Звук уходит в браузерный источник OBS: минимальные задержки, не зависит от устройств ПК.
          </p>
        </button>
      </div>

      {#if draft.audio.output === 'device'}
        <div class="mt-4">
          <label class="label mb-1.5 block" for="set-device">Устройство вывода</label>
          <div class="flex gap-2">
            <select
              id="set-device"
              class="select flex-1"
              value={draft.audio.device ?? ''}
              onchange={(event) => (draft.audio.device = event.currentTarget.value || null)}
            >
              <option value="">Системное устройство по умолчанию</option>
              {#each app.devices as device (device.index)}
                <option value={device.name}>{device.name}{device.default ? ' (по умолчанию)' : ''}</option>
              {/each}
            </select>
            <button type="button" class="btn btn-outline btn-icon" title="Обновить список" onclick={() => app.refreshDevices()}>
              <RefreshCw size={15} />
            </button>
          </div>
          <p class="mt-1.5 text-[11.5px] text-zinc-500">
            VB-Cable: выберите <span class="mono text-zinc-400">CABLE Input</span>, в OBS — источник
            <span class="text-zinc-400"> Audio Input Capture → CABLE Output</span>.
          </p>
        </div>
      {:else}
        <div class="mt-4">
          <p class="label mb-1.5 block">Адрес для OBS Browser Source</p>
          <div class="flex gap-2">
            <code class="mono flex-1 truncate rounded-xl border border-white/10 bg-[#0d0d12] px-3 py-2.5 text-[12.5px] text-zinc-300">
              http://127.0.0.1:{draft.server_port}/overlay
            </code>
            <button type="button" class="btn btn-outline min-w-[8.75rem] shrink-0 justify-center whitespace-nowrap" onclick={copyOverlayUrl}>
              {#if copied}<Check size={15} /> Скопировано{:else}<Copy size={15} /> Копировать{/if}
            </button>
          </div>
          <p class="mt-1.5 text-[11.5px] text-zinc-500">
            В OBS добавьте Browser Source с этим адресом (ширина/высота 1×1, фон прозрачный).
          </p>
        </div>
      {/if}

      <div class="mt-4 border-t border-white/[0.06] pt-3.5">
        <p class="label mb-1.5 block">Док-панель OBS</p>
        <div class="flex gap-2">
          <code class="mono flex-1 truncate rounded-xl border border-white/10 bg-[#0d0d12] px-3 py-2.5 text-[12.5px] text-zinc-300">
            {app.status?.dock_url || `http://127.0.0.1:${draft.server_port || 52741}/dock`}
          </code>
          <button type="button" class="btn btn-outline min-w-[8.75rem] shrink-0 justify-center whitespace-nowrap" onclick={copyDockUrl}>
            {#if copiedDock}<Check size={15} /> Скопировано{:else}<Copy size={15} /> Копировать{/if}
          </button>
        </div>
        <p class="mt-1.5 text-[11.5px] text-zinc-500">
          OBS → Док-панели → Пользовательские док-панели браузера
        </p>
      </div>
    </section>

    <!-- Обработка звука -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-teal-400/10 text-teal-300">
          <SlidersHorizontal size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Обработка звука</h2>
          <p class="text-xs text-zinc-500">Выравнивание громкости и чистка тембра — для локальных и облачных голосов</p>
        </div>
      </div>
      <div class="flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <div>
          <p class="text-[13px] font-medium text-zinc-200">Включить обработку звука</p>
          <p class="mt-0.5 text-[11.5px] text-zinc-500">
            По умолчанию выключена — звук идёт как от движка/сервиса. В «Голосах» есть галочка «Без обработки» для A/B-сравнения.
          </p>
        </div>
        <Toggle checked={draft.audio_fx.enabled} onchange={(value) => (draft.audio_fx.enabled = value)} />
      </div>
      {#if draft.audio_fx.enabled}
        <div class="mt-4">
          <label class="label mb-1.5 block" for="set-audio-fx-preset">Пресет обработки</label>
          <select id="set-audio-fx-preset" class="select max-w-md" bind:value={draft.audio_fx.preset}>
            <option value="level">Ровная громкость</option>
            <option value="clean">Чистый голос</option>
            <option value="broadcast">Эфирный</option>
          </select>
          <p class="mt-2 max-w-2xl text-[11.5px] leading-relaxed text-zinc-500">{FX_DESCRIPTIONS[draft.audio_fx.preset]}</p>
          <p class="mt-1.5 max-w-2xl text-[11.5px] leading-relaxed text-zinc-500">
            Применяется к озвучке чата (включая резервный голос) и кнопке «Прослушать». Обработка идёт над готовой фразой,
            поэтому добавляет лишь единицы миллисекунд. Изменения вступают после нажатия «Сохранить».
          </p>
        </div>
      {/if}
    </section>

    <!-- Задержка синтеза -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/10 text-amber-300">
          <Timer size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Задержка синтеза</h2>
          <p class="text-xs text-zinc-500">Уведомления о медленном синтезе; очередь и плеер отображаются отдельно в «Очереди»</p>
        </div>
      </div>
      <div class="flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Предупреждать, если синтез идёт долго</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Всплывающее уведомление, если синтез фразы занял больше порога — без учёта очереди и ожидания плеера
            </p>
          </div>
          <Toggle checked={draft.latency.warn_enabled} onchange={(value) => (draft.latency.warn_enabled = value)} />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-latency-warn-ms">Порог синтеза, мс</label>
          <input
            id="set-latency-warn-ms"
            type="number"
            min="100"
            max="60000"
            step="100"
            class="input max-w-[180px]"
            bind:value={draft.latency.warn_ms}
            disabled={!draft.latency.warn_enabled}
          />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Показывать задержку после каждой озвучки</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Уведомление с разбивкой (синтез, обработка, очередь, плеер) на каждую фразу — может мешать при активном чате
            </p>
          </div>
          <Toggle checked={draft.latency.show_after_each} onchange={(value) => (draft.latency.show_after_each = value)} />
        </div>
      </div>
      <p class="mt-2 text-[11.5px] leading-relaxed text-zinc-500">
        Цвет времени в «Очереди» показывает скорость синтеза относительно порога; ожидание очереди отображается отдельно серым.
        Индикатор «Быстрый чат» в шапке и плашка в «Очереди» появляются, когда чат идёт быстрее озвучки — без всплывающих уведомлений.
        В логах строка <span class="mono text-zinc-400">[задержка]</span> пишется всегда, предупреждение — только при медленном синтезе.
        Изменения вступают после нажатия «Сохранить».
      </p>
    </section>

    {:else if app.settingsSection === 'connections'}
    <p class="text-[11.5px] leading-relaxed text-zinc-500">
      Настройки на этой вкладке сохраняются сразу, без кнопки внизу.
    </p>

    <!-- Облачные TTS -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-400/10 text-indigo-300">
          <Cloud size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Облачные TTS-сервисы</h2>
          <p class="text-xs text-zinc-500">API-ключи и модели применяются сразу, без кнопки «Сохранить» внизу страницы</p>
        </div>
      </div>
      <CloudProviders />
    </section>

    <!-- Twitch API -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-[#9146ff]/15 text-[#c4a7ff]">
          <KeyRound size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Вход в Twitch</h2>
          <p class="text-xs text-zinc-500">
            Один раз подтвердите вход в браузере — токены обновляются автоматически
          </p>
        </div>
      </div>

      <div class="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        {#if auth?.tokens.authorized}
          <div class="flex flex-wrap items-center gap-3">
            <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-400/10 text-emerald-300">
              <Check size={17} />
            </div>
            <div class="min-w-0 flex-1">
              <p class="text-[13px] font-medium text-zinc-100">
                Авторизован как <span class="text-[#c4a7ff]">{auth.tokens.login || '—'}</span>
              </p>
              <p class="text-[11.5px] text-zinc-500">
                Нужные права: <span class="mono">{requiredScopes.join(', ') || '—'}</span>
                {#if channelPointsScopeStatus}
                  <span class="text-zinc-400"> · {channelPointsScopeStatus}</span>
                {/if}
                · {auth.client_mode === 'confidential' ? 'своё приложение (конфиденциальный клиент)' : 'публичное приложение'}
              </p>
              {#if extraScopes.length > 0}
                <p class="mt-1 text-[11.5px] leading-relaxed text-amber-300/90">
                  В этом токене ещё {extraScopes.length} {pluralize(extraScopes.length, 'лишнее право', 'лишних права', 'лишних прав')} — он скопирован из другого приложения
                  (например, Twitch AI Moderator). Twitch TTS работает только с правами выше:
                  нажмите «Выйти», затем «Войти с Twitch» — новый токен получит только
                  <span class="mono">{requiredScopes.join(', ')}</span>.
                </p>
              {/if}
              <p class="mt-1 text-[11.5px] leading-relaxed text-zinc-500">
                {#if auth.client_mode === 'confidential'}
                  Вход продлевается автоматически в фоне, пока TTS запущен (в том числе в трее).
                {:else}
                  Вход продлевается автоматически в фоне, пока TTS запущен (в том числе в трее).
                  Если не запускать приложение дольше 30 дней, для публичного приложения понадобится войти снова.
                {/if}
              </p>
            </div>
            <button type="button" class="btn btn-danger btn-sm" onclick={() => app.logout()}>
              <LogOut size={14} /> Выйти
            </button>
          </div>
        {:else if flowWaiting}
          <div class="flex flex-wrap items-center gap-3">
            <LoaderCircle size={18} class="animate-spin text-[#b48cff]" />
            <div class="min-w-0 flex-1">
              <p class="text-[13px] font-medium text-zinc-100">Подтвердите вход на Twitch</p>
              <p class="text-[11.5px] text-zinc-500">
                {auth?.flow?.message || 'Откройте Twitch, подтвердите код и вернитесь в панель.'}
              </p>
              <div class="mt-2.5 flex flex-wrap items-center gap-2">
                <code class="mono rounded-lg border border-white/10 bg-[#0d0d12] px-3 py-1.5 text-[17px] font-semibold tracking-[0.18em] text-zinc-100">
                  {auth?.flow?.user_code || '—'}
                </code>
                {#if auth?.flow?.user_code}
                  <button
                    type="button"
                    class="btn btn-outline btn-sm"
                    title="Скопировать код"
                    onclick={() => copyText(auth?.flow?.user_code || '')}
                  >
                    <Copy size={13} /> Код
                  </button>
                {/if}
                {#if auth?.flow?.verification_uri}
                  <a
                    class="btn btn-primary btn-sm"
                    href={auth.flow.verification_uri}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    <ExternalLink size={14} /> Открыть Twitch
                  </a>
                {/if}
                <button type="button" class="btn btn-ghost btn-sm" onclick={() => app.cancelAuth()}>
                  Отмена
                </button>
              </div>
            </div>
          </div>
          <p class="mt-3 text-[11.5px] leading-relaxed text-zinc-400">
            Подтверждайте только код, который показан в этой панели. Никому не сообщайте его и не вводите коды
            из чата или личных сообщений.
          </p>
          {#if auth?.flow?.mode === 'public'}
            <p class="mt-1.5 text-[11.5px] leading-relaxed text-amber-300/80">
              Сейчас используется публичный Client ID: он не является секретом и не защищает от подмены кода.
              Для максимальной защиты подключите своё конфиденциальное приложение в блоке ниже.
            </p>
          {/if}
        {:else}
          <div class="flex flex-wrap items-center gap-3">
            <div class="min-w-0 flex-1">
              <p class="text-[13px] font-medium text-zinc-100">Вход в Twitch не выполнен</p>
              <p class="text-[11.5px] text-zinc-500">
                Нужны права <span class="mono">{requiredScopes.join(', ')}</span>
                · {auth?.client_mode === 'confidential' ? 'конфиденциальный клиент' : 'публичное приложение'}
              </p>
            </div>
            <button type="button" class="btn btn-primary btn-sm" onclick={() => app.startAuth()}>
              <ExternalLink size={14} /> Войти с Twitch
            </button>
          </div>
          {#if flowFailed && auth?.flow?.message}
            <p class="mt-2.5 text-[11.5px] leading-relaxed text-rose-300/90">{auth.flow.message}</p>
          {/if}
          {#if tokenNeedsRelogin}
            <p class="mt-2 text-[11.5px] leading-relaxed text-amber-300/90">
              {auth?.tokens.client_mismatch
                ? 'Сохранённый токен выдан для другого приложения Twitch и больше не используется — войдите заново.'
                : 'Сохранённый токен от старой версии не привязан к приложению — войдите заново, чтобы получить только нужные права.'}
            </p>
          {/if}
        {/if}
      </div>

      <button
        type="button"
        class="mt-4 flex w-full items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5 text-left transition-colors hover:bg-white/[0.04]"
        onclick={() => (advancedOpen = !advancedOpen)}
      >
        <span class="text-[12.5px] font-medium text-zinc-300">Своё приложение (для разработчиков)</span>
        <span class="text-[11px] text-zinc-500">
          {effectiveMode === 'confidential' ? 'Конфиденциальный клиент' : usingCustomApp ? 'Свой публичный Client ID' : 'Приложение проекта'}
          · {advancedOpen ? 'Скрыть' : 'Показать'}
        </span>
      </button>

      {#if advancedOpen}
        <div class="mt-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
          <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div>
              <label class="label mb-1.5 block" for="set-client-id">Client ID</label>
              <input
                id="set-client-id"
                class="input mono"
                bind:value={draft.twitch_client_id}
                placeholder={defaultClientId || 'Client ID приложения Twitch'}
                autocomplete="off"
                spellcheck="false"
              />
            </div>
            <div>
              <label class="label mb-1.5 block" for="set-client-secret">Client Secret (необязательно)</label>
              <div class="flex gap-2">
                <input
                  id="set-client-secret"
                  class="input mono"
                  type={showSecret ? 'text' : 'password'}
                  bind:value={draft.twitch_client_secret}
                  placeholder={savedSecretExists ? 'Секрет сохранён (скрыт) — введите новый, чтобы заменить' : 'Оставьте пустым для публичного клиента'}
                  autocomplete="off"
                  spellcheck="false"
                />
                <button type="button" class="btn btn-outline btn-sm" onclick={() => (showSecret = !showSecret)}>
                  {showSecret ? 'Скрыть' : 'Показать'}
                </button>
              </div>
            </div>
          </div>

          <div class="mt-3 flex flex-wrap items-center gap-2">
            <button type="button" class="btn btn-outline btn-sm" onclick={useDefaultApp}>
              Использовать приложение проекта
            </button>
            {#if savedSecretExists}
              <button type="button" class="btn btn-ghost btn-sm text-rose-300" onclick={removeStoredSecret}>
                Удалить сохранённый секрет
              </button>
            {:else if clearClientSecret && draft.twitch_client_secret_set}
              <button type="button" class="btn btn-ghost btn-sm" onclick={undoRemoveSecret}>
                Вернуть сохранённый секрет
              </button>
            {/if}
          </div>

          <p class="mt-3 text-[11.5px] leading-relaxed text-zinc-500">
            Режим входа: <span class="text-zinc-300">{effectiveMode === 'confidential' ? 'конфиденциальный клиент (с Client Secret)' : 'публичный клиент (без Client Secret)'}</span>.
            {#if clearClientSecret && draft.twitch_client_secret_set}
              Сохранённый секрет будет удалён после нажатия «Сохранить».
            {/if}
          </p>
          <p class="mt-1.5 text-[11.5px] leading-relaxed text-zinc-500">
            По умолчанию используется публичное приложение проекта
            {#if defaultClientId}<span class="mono text-zinc-400">{defaultClientId}</span>{/if}.
            Device Code Flow не использует Redirect URL. Для конфиденциального режима создайте своё приложение
            на dev.twitch.tv/console/apps с типом «Конфиденциально» и укажите здесь его Client ID и Client Secret:
            тогда обмен кода и обновление токена идут с секретом, и подтверждённый чужой код не сработает.
            Секрет хранится в config.json в зашифрованном виде (Windows DPAPI), не возвращается в API и логи.
            Оставьте поле пустым, чтобы не менять сохранённый секрет. Сохранение Client ID / Secret сбрасывает
            текущее ожидание входа и перезапускает подключение бота.
          </p>
        </div>
      {/if}
    </section>

    <ChannelPointsSettings />

    {:else if app.settingsSection === 'app'}
    <!-- Хоткеи -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/10 text-amber-300">
          <Keyboard size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Глобальные хоткеи</h2>
          <p class="text-xs text-zinc-500">Работают из любого приложения, даже когда окно свёрнуто</p>
        </div>
      </div>
      <div class="mb-4 flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <p class="text-[13px] font-medium text-zinc-200">Включить хоткеи</p>
        <Toggle checked={draft.hotkeys.enabled} onchange={(value) => (draft.hotkeys.enabled = value)} />
      </div>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-3">
        {#each [{ key: 'start', label: 'Старт бота' }, { key: 'stop', label: 'Стоп бота' }, { key: 'skip', label: 'Пропустить' }] as const as item}
          <div>
            <label class="label mb-1.5 block" for={`hk-${item.key}`}>{item.label}</label>
            <div class="relative">
              <input
                id={`hk-${item.key}`}
                class="input mono cursor-pointer pr-9 text-center"
                readonly
                value={draft.hotkeys[item.key] ? formatHotkey(draft.hotkeys[item.key]) : ''}
                placeholder="Нажмите комбинацию…"
                onkeydown={(event) => captureHotkey(event, item.key)}
                onfocus={(event) => event.currentTarget.select()}
              />
              {#if draft.hotkeys[item.key]}
                <button
                  type="button"
                  class="btn btn-ghost btn-icon absolute right-1 top-1/2 -translate-y-1/2 p-1"
                  title="Очистить"
                  aria-label={`Очистить хоткей «${item.label}»`}
                  onclick={() => clearHotkey(item.key)}
                >
                  <X size={13} />
                </button>
              {/if}
            </div>
          </div>
        {/each}
      </div>
      <p class="mt-2 text-[11.5px] text-zinc-500">
        Нажмите на поле и введите комбинацию, например <span class="mono text-zinc-400">{formatHotkey('kp_5')}</span>,
        <span class="mono text-zinc-400">{formatHotkey('ctrl+alt+k')}</span> или <span class="mono text-zinc-400">{formatHotkey('f9')}</span>.
        Без модификатора допустимы только F1–F24 и NumPad. Изменения применяются после сохранения.
      </p>
    </section>

    <!-- Автозапуск -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-rose-400/10 text-rose-300">
          <Power size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Автозапуск при входе в Windows</h2>
          <p class="text-xs text-zinc-500">Приложение стартует скрыто в трее и подключает бота через ~12 секунд</p>
        </div>
      </div>
      <div class="flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <div class="min-w-0">
          <p class="text-[13px] font-medium text-zinc-200">Запускать Twitch TTS при входе в систему</p>
          <p class="mono mt-1 truncate text-[11px] text-zinc-500" title={app.autostart?.command || ''}>
            {app.autostart?.command || '—'}
          </p>
        </div>
        <Toggle
          checked={app.autostart?.enabled ?? false}
          disabled={app.autostart?.supported === false}
          onchange={(value) => app.setAutostart(value)}
        />
      </div>
    </section>

    <!-- Обновления -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-400/10 text-indigo-300">
          <RefreshCw size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Обновления</h2>
          <p class="text-xs text-zinc-500">Установленная версия {updateCurrent ? `v${updateCurrent}` : '—'}</p>
        </div>
      </div>
      <div class="flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <div>
          <p class="text-[13px] font-medium text-zinc-200">Проверять обновления при запуске</p>
          <p class="text-[11.5px] text-zinc-500">Фоновая проверка манифеста обновлений на GitHub</p>
        </div>
        <Toggle
          checked={draft.updates.auto_check || draft.updates.auto_install}
          disabled={draft.updates.auto_install}
          onchange={(value) => (draft.updates.auto_check = value)}
        />
      </div>
      <div class="mt-3 flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <div>
          <p class="text-[13px] font-medium text-zinc-200">Устанавливать обновления автоматически при выходе</p>
          <p class="text-[11.5px] text-zinc-500">
            Скачивает обновление в фоне при запуске и ставит его после полного закрытия приложения (сворачивание в трей не считается выходом). Следующий запуск — уже новая версия.
          </p>
        </div>
        <Toggle checked={draft.updates.auto_install} onchange={(value) => setAutoInstall(value)} />
      </div>
      <div class="mt-4 flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <p class="text-[13px] {updateState === 'error' ? 'text-rose-300' : 'text-zinc-300'}">
            {app.updates?.message || 'Проверка ещё не выполнялась'}
          </p>
          <button
            type="button"
            class="btn btn-outline btn-sm"
            onclick={() => app.checkUpdates()}
            disabled={updateBusy}
          >
            {#if updateState === 'checking'}<LoaderCircle size={14} class="animate-spin" />{/if}
            Проверить обновления
          </button>
        </div>
        {#if updateState === 'downloading'}
          <div class="flex items-center gap-3">
            <div class="h-1.5 flex-1 overflow-hidden rounded-full bg-white/[0.08]">
              <div class="h-full rounded-full bg-[#9d6bff]" style="width: {updatePercent}%"></div>
            </div>
            <span class="mono text-[11px] tabular-nums text-zinc-400">{updatePercent.toFixed(0)}%</span>
          </div>
          {#if Number(app.updates?.total_bytes) > 0}
            <p class="text-[11px] tabular-nums text-zinc-500">
              {formatBytes(app.updates?.downloaded_bytes ?? 0)} из {formatBytes(app.updates?.total_bytes ?? 0)}
            </p>
          {/if}
        {/if}
        {#if updateNotes && (updateState === 'available' || updateState === 'ready')}
          <div class="border-t border-white/[0.06] pt-3">
            <p class="mb-1 text-[11px] uppercase tracking-wider text-zinc-500">
              Что нового{updateLatest ? ` в v${updateLatest}` : ''}
            </p>
            <p class="whitespace-pre-line text-[12.5px] leading-relaxed text-zinc-400">{updateNotes}</p>
          </div>
        {/if}
        {#if updateState === 'available'}
          {#if app.updates?.install_supported}
            <div class="flex justify-end">
              <button type="button" class="btn btn-primary btn-sm" onclick={() => app.downloadUpdate()}>
                Скачать обновление
              </button>
            </div>
          {:else}
            <p class="text-[11.5px] text-zinc-500">Установка доступна только в собранной версии приложения.</p>
          {/if}
        {:else if updateState === 'ready'}
          {#if app.updates?.install_supported}
            <div class="flex flex-wrap items-center justify-between gap-3">
              <p class="text-[11.5px] text-zinc-500">Приложение закроется, заменит файлы и запустится заново.</p>
              <button type="button" class="btn btn-primary btn-sm" onclick={() => app.installUpdate()}>
                Установить и перезапустить
              </button>
            </div>
          {:else}
            <p class="text-[11.5px] text-zinc-500">Обновление скачано, но установка доступна только в собранной версии приложения.</p>
          {/if}
        {/if}
      </div>
    </section>
    {/if}

    <!-- Панель сохранения -->
    {#if dirty}
      <div class="fixed bottom-5 left-1/2 z-30 flex -translate-x-1/2 items-center gap-3 rounded-2xl border border-white/10 bg-[#1b1b23]/95 px-4 py-2.5 shadow-2xl backdrop-blur">
        <span class="flex items-center gap-2 text-[13px] text-zinc-300">
          <span class="h-2 w-2 rounded-full bg-amber-400"></span>
          Есть несохранённые изменения
        </span>
        <button type="button" class="btn btn-ghost btn-sm" onclick={reset} disabled={saving}>
          <RotateCcw size={14} /> Сбросить
        </button>
        <button type="button" class="btn btn-primary btn-sm" onclick={save} disabled={saving}>
          <Save size={14} /> {saving ? 'Сохранение…' : 'Сохранить'}
        </button>
      </div>
    {/if}
    </div>
</div>
