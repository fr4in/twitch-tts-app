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
  } from '@lucide/svelte'
  import Toggle from '../components/Toggle.svelte'
  import CloudProviders from '../components/CloudProviders.svelte'
  import { app } from '../lib/state.svelte'
  import { LEVEL_LABELS, LEVEL_ORDER } from '../lib/format'
  import type { Config, Level } from '../lib/types'

  const FALLBACK: Config = {
    version: 2,
    channel: '',
    command: '!tts',
    default_voice: 'f1',
    server_port: 52741,
    oauth_port: 3001,
    twitch_client_id: '',
    twitch_client_secret: '',
    auto_start: true,
    allow_roles: { all: false, subscriber: false, vip: false, mod: false },
    cooldown: { all: 15, subscriber: 10, vip: 8, mod: 0, broadcaster: 0, whitelist: 5 },
    max_chars: { all: 80, subscriber: 150, vip: 150, mod: 300, broadcaster: 500, whitelist: 200 },
    speak_nick_prefix: true,
    audio: { output: 'device', device: null },
    audio_fx: { enabled: false, preset: 'level' },
    latency: { warn_enabled: true, warn_ms: 3000, show_after_each: false },
    special_rules: { first_msg_without_command: false, first_msg_voice: '' },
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
  let saving = $state(false)
  let copied = $state(false)
  let showSecret = $state(false)

  const dirty = $derived(JSON.stringify(draft) !== original)
  const availableVoices = $derived(app.voices.filter((voice) => voice.available))
  const auth = $derived(app.auth)
  const flowWaiting = $derived(auth?.flow?.state === 'waiting')
  const requiredScopes = $derived(auth?.tokens.required_scopes ?? ['user:read:chat'])
  const extraScopes = $derived(auth?.tokens.extra_scopes ?? [])

  onMount(() => {
    void app.refreshDevices()
    void app.refreshAuth()
    void app.refreshAutostart()
    if (!app.config) {
      void app.refreshConfig().then(() => {
        if (app.config) {
          draft = cloneConfig(app.config)
          original = JSON.stringify(draft)
        }
      })
    }
  })

  function reset(): void {
    draft = JSON.parse(original) as Config
  }

  async function save(): Promise<void> {
    saving = true
    try {
      const saved = await app.patchConfig(JSON.parse(JSON.stringify(draft)) as Record<string, unknown>)
      draft = cloneConfig(saved)
      original = JSON.stringify(draft)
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

  function captureHotkey(event: KeyboardEvent, field: 'start' | 'stop' | 'skip'): void {
    event.preventDefault()
    const value = hotkeyFromEvent(event)
    if (value) draft.hotkeys[field] = value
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

  async function copyText(text: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(text)
      app.toast('Скопировано', 'success')
    } catch {
      /* ignore */
    }
  }
</script>

<div class="mx-auto flex max-w-4xl flex-col gap-4 pb-24">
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
          <input id="set-channel" class="input" bind:value={draft.channel} placeholder="например, testchan" />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-command">Команда</label>
          <input id="set-command" class="input mono" bind:value={draft.command} placeholder="!tts" />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-default-voice">Голос по умолчанию</label>
          <select id="set-default-voice" class="select" bind:value={draft.default_voice}>
            {#each availableVoices as voice}
              <option value={voice.alias}>{voice.label}</option>
            {/each}
          </select>
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-max-queue">Максимум сообщений в очереди</label>
          <input id="set-max-queue" type="number" min="1" max="500" class="input" bind:value={draft.max_queue} />
        </div>
      </div>
      <div class="mt-4 flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
        <div>
          <p class="text-[13px] font-medium text-zinc-200">Запускать бота сразу при старте приложения</p>
          <p class="text-[11.5px] text-zinc-500">Иначе бота нужно включить кнопкой «Старт» в шапке</p>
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
          <p class="text-xs text-zinc-500">Стример и whitelist могут всё; для остальных ролей включите доступ</p>
        </div>
      </div>
      <div class="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {#each ['all', 'subscriber', 'vip', 'mod'] as const as role}
          <label class="flex cursor-pointer items-center justify-between gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2.5">
            <span class="text-[13px] text-zinc-200">{LEVEL_LABELS[role]}</span>
            <Toggle checked={draft.allow_roles[role]} onchange={(value) => (draft.allow_roles[role] = value)} />
          </label>
        {/each}
      </div>
      <div class="mt-4 overflow-x-auto">
        <table class="w-full text-left text-[13px]">
          <thead>
            <tr class="border-b border-white/[0.06] text-[11px] uppercase tracking-wider text-zinc-500">
              <th class="py-2 pr-3 font-medium">Уровень</th>
              <th class="px-3 py-2 font-medium">Кулдаун, сек</th>
              <th class="px-3 py-2 font-medium">Максимум символов</th>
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
      <div class="mt-4 flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Префикс ника</p>
            <p class="text-[11.5px] text-zinc-500">Разрешить «ник пишет:» для пользователей с включённым флагом</p>
          </div>
          <Toggle checked={draft.speak_nick_prefix} onchange={(value) => (draft.speak_nick_prefix = value)} />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Первое сообщение без команды</p>
            <p class="text-[11.5px] text-zinc-500">
              Озвучивать первое сообщение нового зрителя без !tts — по настоящему тегу Twitch <span class="mono">first-msg</span> из IRC
            </p>
          </div>
          <Toggle checked={draft.special_rules.first_msg_without_command} onchange={(value) => (draft.special_rules.first_msg_without_command = value)} />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-first-voice">Голос для первого сообщения</label>
          <select
            id="set-first-voice"
            class="select max-w-xs"
            value={draft.special_rules.first_msg_voice}
            onchange={(event) => (draft.special_rules.first_msg_voice = event.currentTarget.value)}
          >
            <option value="">Как обычно</option>
            {#each availableVoices as voice}
              <option value={voice.alias}>{voice.label}</option>
            {/each}
          </select>
        </div>
      </div>
    </section>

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
            directly в Windows: колонки, наушники или <span class="text-zinc-300">CABLE Input</span> для VB-Cable.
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
          <label class="label mb-1.5 block">Адрес для OBS Browser Source</label>
          <div class="flex gap-2">
            <code class="mono flex-1 truncate rounded-xl border border-white/10 bg-[#0d0d12] px-3 py-2.5 text-[12.5px] text-zinc-300">
              http://127.0.0.1:{draft.server_port}/overlay
            </code>
            <button type="button" class="btn btn-outline" onclick={copyOverlayUrl}>
              {#if copied}<Check size={15} /> Скопировано{:else}<Copy size={15} /> Копировать{/if}
            </button>
          </div>
          <p class="mt-1.5 text-[11.5px] text-zinc-500">
            В OBS добавьте Browser Source с этим адресом (ширина/высота 1×1, фон прозрачный).
          </p>
        </div>
      {/if}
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

    <!-- Задержка озвучки -->
    <section class="card p-5">
      <div class="mb-4 flex items-center gap-2.5">
        <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/10 text-amber-300">
          <Timer size={17} />
        </div>
        <div>
          <h2 class="text-sm font-semibold text-zinc-100">Задержка озвучки</h2>
          <p class="text-xs text-zinc-500">Уведомления о медленных репликах; разбивка по этапам — в «Очереди» и логах</p>
        </div>
      </div>
      <div class="flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Предупреждать, если озвучка задержалась</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              Всплывающее уведомление, если от сообщения до старта воспроизведения прошло больше порога
            </p>
          </div>
          <Toggle checked={draft.latency.warn_enabled} onchange={(value) => (draft.latency.warn_enabled = value)} />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-latency-warn-ms">Порог предупреждения, мс</label>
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
        В «Очереди» у каждой озвучки есть значок времени с цветом (зелёный &lt; 1.5 с, жёлтый 1.5–3 с, красный &gt; 3 с);
        при наведении — разбивка по этапам. В логах строка <span class="mono text-zinc-400">[задержка]</span> пишется всегда.
        Изменения вступают после нажатия «Сохранить».
      </p>
    </section>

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
          <h2 class="text-sm font-semibold text-zinc-100">Приложение Twitch (OAuth)</h2>
          <p class="text-xs text-zinc-500">Чтение чата через EventSub требует входа и Client ID / Secret</p>
        </div>
      </div>
      <div class="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <div>
          <label class="label mb-1.5 block" for="set-client-id">Client ID</label>
          <input id="set-client-id" class="input mono" bind:value={draft.twitch_client_id} autocomplete="off" spellcheck="false" />
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-client-secret">Client Secret</label>
          <div class="flex gap-2">
            <input
              id="set-client-secret"
              class="input mono"
              type={showSecret ? 'text' : 'password'}
              bind:value={draft.twitch_client_secret}
              placeholder={draft.twitch_client_secret_set || app.auth?.client_configured ? 'Секрет сохранён (скрыт) — введите новый, чтобы заменить' : 'Вставьте Client Secret'}
              autocomplete="off"
              spellcheck="false"
            />
            <button type="button" class="btn btn-outline btn-sm" onclick={() => (showSecret = !showSecret)}>
              {showSecret ? 'Скрыть' : 'Показать'}
            </button>
          </div>
        </div>
        <div>
          <label class="label mb-1.5 block" for="set-oauth-port">Порт OAuth-callback</label>
          <input id="set-oauth-port" type="number" min="1" max="65535" class="input max-w-[160px]" bind:value={draft.oauth_port} />
        </div>
        <div>
          <label class="label mb-1.5 block">Redirect URL для приложения Twitch</label>
          <div class="flex items-center gap-2">
            <code class="mono min-w-0 flex-1 truncate rounded-xl border border-white/10 bg-[#0d0d12] px-3 py-2.5 text-[12.5px] text-zinc-300">
              http://localhost:{draft.oauth_port}/callback
            </code>
            <button type="button" class="btn btn-outline btn-icon" title="Скопировать" onclick={() => copyText(`http://localhost:${draft.oauth_port}/callback`)}>
              <Copy size={15} />
            </button>
          </div>
        </div>
      </div>
      <p class="mt-2 text-[11.5px] leading-relaxed text-zinc-500">
        Добавьте этот Redirect URL в настройках приложения на dev.twitch.tv/console/apps (можно использовать то же
        приложение, что и для модератора). Сохранение Client ID / Secret перезапускает подключение бота.
        Client Secret хранится в config.json в зашифрованном виде (Windows DPAPI) и не показывается в панели:
        оставьте поле пустым, чтобы не менять сохранённый секрет.
      </p>

      <div class="mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        {#if auth?.tokens.authorized}
          <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-400/10 text-emerald-300">
            <Check size={17} />
          </div>
          <div class="min-w-0 flex-1">
            <p class="text-[13px] font-medium text-zinc-100">Авторизован как <span class="text-[#c4a7ff]">{auth.tokens.login || '—'}</span></p>
            <p class="text-[11.5px] text-zinc-500">
              Нужные права: <span class="mono">{requiredScopes.join(', ') || '—'}</span>
            </p>
            {#if extraScopes.length > 0}
              <p class="mt-1 text-[11.5px] leading-relaxed text-amber-300/90">
                В этом токене ещё {extraScopes.length} лишних прав — он скопирован из другого приложения
                (например, Twitch AI Moderator). Twitch TTS их не запрашивает и не использует:
                нажмите «Выйти», затем «Авторизоваться» — новый токен получит только
                <span class="mono">{requiredScopes.join(', ')}</span>.
              </p>
            {/if}
          </div>
          <button type="button" class="btn btn-danger btn-sm" onclick={() => app.logout()}>
            <LogOut size={14} /> Выйти
          </button>
        {:else if flowWaiting}
          <LoaderCircle size={18} class="animate-spin text-[#b48cff]" />
          <div class="min-w-0 flex-1">
            <p class="text-[13px] font-medium text-zinc-100">Ожидаем подтверждение в браузере</p>
            <p class="text-[11.5px] text-zinc-500">{auth?.flow?.message || 'Подтвердите доступ на странице Twitch.'}</p>
          </div>
          {#if auth?.flow?.url}
            <a class="btn btn-outline btn-sm" href={auth.flow.url} target="_blank" rel="noopener noreferrer">
              <ExternalLink size={14} /> Открыть Twitch
            </a>
          {/if}
        {:else}
          <div class="min-w-0 flex-1">
            <p class="text-[13px] font-medium text-zinc-100">Вход в Twitch не выполнен</p>
            <p class="text-[11.5px] text-zinc-500">
              Нужны права <span class="mono">{requiredScopes.join(', ')}</span>
            </p>
          </div>
          <button type="button" class="btn btn-primary btn-sm" onclick={() => app.startAuth()}>
            <ExternalLink size={14} /> Авторизоваться
          </button>
        {/if}
      </div>
    </section>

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
            <div class="flex gap-1.5">
              <input
                id={`hk-${item.key}`}
                class="input mono cursor-pointer text-center"
                readonly
                value={draft.hotkeys[item.key]}
                placeholder="Нажмите комбинацию…"
                onkeydown={(event) => captureHotkey(event, item.key)}
                onfocus={(event) => event.currentTarget.select()}
              />
              {#if draft.hotkeys[item.key]}
                <button type="button" class="btn btn-ghost btn-icon" title="Очистить" onclick={() => clearHotkey(item.key)}>×</button>
              {/if}
            </div>
          </div>
        {/each}
      </div>
      <p class="mt-2 text-[11.5px] text-zinc-500">
        Нажмите на поле и введите комбинацию, например <span class="mono text-zinc-400">kp_5</span>,
        <span class="mono text-zinc-400">ctrl+alt+k</span> или <span class="mono text-zinc-400">f9</span>.
        Изменения применяются после сохранения.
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
