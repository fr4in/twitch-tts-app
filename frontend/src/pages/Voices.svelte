<script lang="ts">
  import {
    Play,
    LoaderCircle,
    Check,
    Sparkles,
    AudioLines,
    CircleUserRound,
    Cloud,
    Plus,
    Search,
    LayoutGrid,
    List,
    ChevronDown,
    X,
    Copy,
    Terminal,
    ArrowRight,
  } from '@lucide/svelte'
  import { tick } from 'svelte'
  import CloudVoiceCard from '../components/CloudVoiceCard.svelte'
  import FishVoiceSettings from '../components/FishVoiceSettings.svelte'
  import SupertonicVoiceSettings from '../components/SupertonicVoiceSettings.svelte'
  import { app } from '../lib/state.svelte'
  import { pluralize } from '../lib/format'
  import type { FishLibraryEntry, Voice } from '../lib/types'

  const demoMode = import.meta.env.MODE === 'demo'

  type ViewMode = 'list' | 'cards'
  type SortMode = 'service' | 'name_asc' | 'name_desc' | 'added' | 'default_first'

  interface VoiceRow {
    voice: Voice
    engine: string
    serviceKey: string
    serviceName: string
    serviceOrder: number
    baseName: string
    fishEntry?: FishLibraryEntry
    added: number
    index: number
  }

  interface CardGroup {
    key: string
    kind: 'local' | 'cloud'
    title: string
    rows: VoiceRow[]
  }

  const VIEW_KEY = 'tts.voices.view'
  const SORT_KEY = 'tts.voices.sort'
  const SERVICE_KEY = 'tts.voices.service'
  const ENGINE_ORDER = ['supertonic', 'piper', 'fish', 'elevenlabs', 'openai', 'google', 'azure', 'edge', 'yandex']
  const LOCAL_ENGINES = ['supertonic', 'piper']
  const SORT_OPTIONS: { id: SortMode; label: string }[] = [
    { id: 'service', label: 'По сервису' },
    { id: 'name_asc', label: 'Имя: А → Я' },
    { id: 'name_desc', label: 'Имя: Я → А' },
    { id: 'added', label: 'Дата добавления' },
    { id: 'default_first', label: 'Основной первым' },
  ]
  const collator = new Intl.Collator('ru', { sensitivity: 'base', numeric: true })

  function readPref(key: string, fallback: string, allowed: string[]): string {
    try {
      const value = window.localStorage.getItem(key)
      if (value && allowed.includes(value)) return value
    } catch {
      /* localStorage недоступен */
    }
    return fallback
  }

  function savePref(key: string, value: string): void {
    try {
      window.localStorage.setItem(key, value)
    } catch {
      /* ignore */
    }
  }

  function voiceSortName(voice: Voice): string {
    const label = voice.label
    const sep = label.lastIndexOf(' · ')
    if (sep >= 0) return label.slice(sep + 3)
    if (label.startsWith('Supertonic ')) return label.slice('Supertonic '.length)
    if (label.startsWith('Piper ')) return label.slice('Piper '.length)
    return label
  }

  let testText = $state('Привет! Это проверка голоса.')
  let bypassFx = $state(false)
  let fishName = $state('')
  let fishId = $state('')
  let fishAdding = $state(false)
  let search = $state('')
  let expandedAlias = $state<string | null>(null)

  let viewMode = $state<ViewMode>(
    readPref(VIEW_KEY, 'list', ['list', 'cards']) as ViewMode,
  )
  let sortMode = $state<SortMode>(
    readPref(SORT_KEY, 'service', SORT_OPTIONS.map((item) => item.id)) as SortMode,
  )
  let serviceFilter = $state<string>(
    readPref(SERVICE_KEY, 'all', ['all', 'local', ...ENGINE_ORDER]),
  )

  function setView(mode: ViewMode): void {
    viewMode = mode
    savePref(VIEW_KEY, mode)
  }

  function setSort(mode: SortMode): void {
    sortMode = mode
    savePref(SORT_KEY, mode)
  }

  function setService(key: string): void {
    serviceFilter = key
    savePref(SERVICE_KEY, key)
  }

  function resetFilters(): void {
    search = ''
    setService('all')
  }

  function toggleExpanded(alias: string): void {
    expandedAlias = expandedAlias === alias ? null : alias
  }

  const defaultVoiceSetting = $derived(app.config?.default_voice ?? app.status?.default_voice ?? '')
  const defaultVoiceRandom = $derived(Boolean(app.config?.default_voice_random))
  const defaultVoice = $derived(defaultVoiceRandom ? '' : defaultVoiceSetting)
  const loading = $derived(app.voiceTestLoading)
  const fishProvider = $derived(app.providers.find((provider) => provider.id === 'fish') ?? null)
  const fishEntries = $derived(
    new Map((fishProvider?.library ?? []).map((entry) => [entry.alias, entry])),
  )
  const unavailableFish = $derived((fishProvider?.library ?? []).filter((entry) => entry.unavailable))
  let checkingAlias = $state<string | null>(null)

  function providerName(engine: string): string {
    if (engine === 'supertonic') return 'Supertonic 3'
    if (engine === 'piper') return 'Piper'
    return app.providers.find((provider) => provider.id === engine)?.name ?? engine
  }

  const allRows = $derived.by<VoiceRow[]>(() =>
    app.voices
      .filter((voice) => voice.available)
      .map((voice, index) => {
        const fishEntry = fishEntries.get(voice.alias)
        const order = ENGINE_ORDER.indexOf(voice.engine)
        return {
          voice,
          engine: voice.engine,
          serviceKey: LOCAL_ENGINES.includes(voice.engine) ? 'local' : voice.engine,
          serviceName: providerName(voice.engine),
          serviceOrder: order < 0 ? 99 : order,
          baseName: voiceSortName(voice),
          fishEntry,
          added: fishEntry?.added ?? Number.NEGATIVE_INFINITY,
          index,
        }
      }),
  )

  const serviceChips = $derived.by(() => {
    const counts = new Map<string, number>()
    let localCount = 0
    for (const row of allRows) {
      if (row.serviceKey === 'local') localCount += 1
      else counts.set(row.serviceKey, (counts.get(row.serviceKey) ?? 0) + 1)
    }
    const chips = [{ key: 'all', label: 'Все', count: allRows.length }]
    if (localCount > 0) chips.push({ key: 'local', label: 'Локальные', count: localCount })
    for (const engine of ENGINE_ORDER.slice(2)) {
      const count = counts.get(engine) ?? 0
      if (count > 0) chips.push({ key: engine, label: providerName(engine), count })
    }
    return chips
  })

  const activeServiceKey = $derived(
    serviceFilter === 'all' || serviceChips.some((chip) => chip.key === serviceFilter)
      ? serviceFilter
      : 'all',
  )

  const query = $derived(search.trim().toLowerCase())

  const visibleRows = $derived.by<VoiceRow[]>(() => {
    const rows = allRows.filter((row) => {
      if (activeServiceKey !== 'all' && row.serviceKey !== activeServiceKey) return false
      if (!query) return true
      return (
        row.voice.label.toLowerCase().includes(query) ||
        row.voice.alias.toLowerCase().includes(query) ||
        row.voice.description.toLowerCase().includes(query)
      )
    })
    const byName = (a: VoiceRow, b: VoiceRow): number =>
      collator.compare(a.baseName, b.baseName) ||
      collator.compare(a.voice.alias, b.voice.alias) ||
      a.index - b.index
    const sorted = [...rows]
    switch (sortMode) {
      case 'name_asc':
        sorted.sort(byName)
        break
      case 'name_desc':
        sorted.sort((a, b) => byName(b, a))
        break
      case 'added':
        sorted.sort((a, b) => {
          const av = Number.isFinite(a.added) ? a.added : -1
          const bv = Number.isFinite(b.added) ? b.added : -1
          return bv - av || byName(a, b)
        })
        break
      case 'default_first':
        sorted.sort(
          (a, b) =>
            Number(a.voice.alias !== defaultVoice) - Number(b.voice.alias !== defaultVoice) ||
            a.serviceOrder - b.serviceOrder ||
            byName(a, b),
        )
        break
      default:
        sorted.sort(
          (a, b) =>
            a.serviceOrder - b.serviceOrder || byName(a, b) || a.index - b.index,
        )
    }
    return sorted
  })

  const cardGroups = $derived.by<CardGroup[]>(() => {
    const groups: CardGroup[] = []
    const findProvider = (id: string) => app.providers.find((provider) => provider.id === id)
    const showEmptyCloud = (id: string): boolean =>
      !query &&
      Boolean(findProvider(id)?.configured) &&
      (activeServiceKey === 'all' || activeServiceKey === id)

    for (const engine of LOCAL_ENGINES) {
      const rows = visibleRows.filter((row) => row.engine === engine)
      if (rows.length > 0) {
        groups.push({ key: engine, kind: 'local', title: providerName(engine), rows })
      }
    }
    for (const engine of ENGINE_ORDER.slice(2)) {
      const rows = visibleRows.filter((row) => row.engine === engine)
      if (rows.length > 0 || showEmptyCloud(engine)) {
        groups.push({ key: engine, kind: 'cloud', title: providerName(engine), rows })
      }
    }
    return groups
  })

  const configuredCount = $derived(app.providers.filter((provider) => provider.configured).length)
  const showFishAdd = $derived(
    Boolean(app.providers.find((provider) => provider.id === 'fish')?.configured) &&
      (activeServiceKey === 'all' || activeServiceKey === 'fish'),
  )
  const models = $derived(app.modelsStatus)
  const missingModelsCount = $derived(
    (models?.missing_supertonic.length ?? 0) + (models?.missing_piper.length ?? 0),
  )
  let copiedCommand = $state(false)
  let copyResetTimer: number | null = null

  async function copyInstallCommand(): Promise<void> {
    if (!models?.command) return
    try {
      await navigator.clipboard.writeText(models.command)
      copiedCommand = true
      if (copyResetTimer !== null) window.clearTimeout(copyResetTimer)
      copyResetTimer = window.setTimeout(() => {
        copiedCommand = false
        copyResetTimer = null
      }, 1800)
      app.toast('Команда установки скопирована', 'success')
    } catch {
      app.toast('Не удалось скопировать — выделите команду вручную', 'error')
    }
  }

  function cardInitial(voice: Voice): string {
    return voice.voice_id.toUpperCase().slice(0, 2)
  }

  function providerModel(providerId: string): string {
    return app.providers.find((provider) => provider.id === providerId)?.model ?? ''
  }

  function supportsRefresh(providerId: string): boolean {
    return Boolean(app.providers.find((provider) => provider.id === providerId)?.supports_refresh)
  }

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  async function retryUnavailable(alias: string): Promise<void> {
    if (checkingAlias !== null) return
    checkingAlias = alias
    try {
      const provider = await app.calibrateFishVoice(alias)
      const stillUnavailable = Boolean(provider.library?.find((entry) => entry.alias === alias)?.unavailable)
      await Promise.all([app.refreshProviders(), app.refreshVoices()])
      app.toast(
        stillUnavailable ? 'Голос всё ещё недоступен в Fish Audio' : `Голос ${alias} снова доступен`,
        stillUnavailable ? 'error' : 'success',
      )
    } catch (error) {
      await Promise.all([app.refreshProviders(), app.refreshVoices()])
      app.toast(errorText(error), 'error')
    } finally {
      checkingAlias = null
    }
  }

  async function openProviderSettings(): Promise<void> {
    app.navigate('settings')
    await tick()
    const reduceMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
    document
      .getElementById('settings-connections')
      ?.scrollIntoView({ behavior: reduceMotion ? 'auto' : 'smooth', block: 'start' })
  }

  async function addFishVoice(): Promise<void> {
    const name = fishName.trim()
    const id = fishId.trim()
    if (!name || !id) {
      app.toast('Укажите имя голоса и reference_id из каталога Fish Audio', 'error')
      return
    }
    fishAdding = true
    try {
      await app.addFishVoice(name, id)
      fishName = ''
      fishId = ''
      app.toast('Голос Fish Audio добавлен', 'success')
    } catch (error) {
      app.toast(errorText(error), 'error')
    } finally {
      fishAdding = false
    }
  }
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-5">
  <section class="card flex flex-col gap-3 p-4">
    <div>
      <label class="label mb-1.5 block" for="voice-test-text">Текст для прослушивания</label>
      <input
        id="voice-test-text"
        class="input w-full"
        maxlength="300"
        bind:value={testText}
        placeholder="Введите фразу…"
      />
      <p class="mt-1.5 text-[11.5px] leading-relaxed text-zinc-500">
        {#if demoMode}
          В демо-режиме кнопка «Прослушать» использует системный синтез браузера; локальные и облачные голоса не подключаются.
        {:else}
          Локальные голоса синтезируются на этом ПК (Supertonic 3 / Piper), облачные — через подключённые сервисы.
          Кнопка «Прослушать» показывает реальную ошибку сервиса без резервной подмены.
        {/if}
      </p>
    </div>
    <div class="flex flex-wrap items-center justify-between gap-3">
      <label class="inline-flex cursor-pointer items-center gap-2 text-[12px] text-zinc-400">
        <input type="checkbox" class="h-4 w-4 accent-[#9146ff]" bind:checked={bypassFx} />
        Прослушивать без обработки звука
        <span class="text-zinc-600">(A/B, только для кнопки «Прослушать»)</span>
      </label>
      <div class="shrink-0 chip chip-purple h-9 px-3">
        <Check size={13} /> По умолчанию: {defaultVoiceRandom ? 'случайный голос' : defaultVoiceSetting || '—'}
      </div>
    </div>
  </section>

  {#if models && !models.installed}
    <section class="card p-4">
      <div class="flex flex-wrap items-start gap-3">
        <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-amber-400/15 text-amber-300">
          <Terminal size={17} />
        </div>
        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-sm font-semibold text-zinc-100">
              {missingModelsCount >= models.total_voices
                ? 'Локальные голоса не установлены'
                : 'Не хватает локальных голосов'}
            </h2>
            <span class="chip chip-gray tabular-nums">{missingModelsCount} из {models.total_voices}</span>
          </div>
          <p class="mt-1 text-[12px] text-zinc-500">
            {#if models.missing_supertonic.length === models.total_supertonic}
              Supertonic 3 — все {models.total_supertonic} голосов
            {:else if models.missing_supertonic.length > 0}
              Supertonic 3: {models.missing_supertonic.join(', ')}
            {/if}
            {#if models.missing_supertonic.length > 0 && models.missing_piper.length > 0}
              <span class="text-zinc-600"> · </span>
            {/if}
            {#if models.missing_piper.length === models.total_piper}
              Piper — все {models.total_piper} голосов
            {:else if models.missing_piper.length > 0}
              Piper: {models.missing_piper.join(', ')}
            {/if}
          </p>
          <p class="mt-2 text-[12px] text-zinc-400">
            Локальные модели необязательны и не входят в архив (≈ 0,7 ГБ). Скачивание запускается только вашей командой: откройте PowerShell в папке приложения, выполните её и перезапустите TwitchTTS.
          </p>
          <div class="mt-2 flex flex-wrap items-stretch gap-2">
            <code
              class="mono min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded-lg border border-white/[0.08] bg-[#0d0d12] px-3 py-2 text-[11.5px] text-zinc-200"
            >{models.command}</code>
            <button type="button" class="btn btn-outline btn-sm shrink-0" onclick={copyInstallCommand}>
              {#if copiedCommand}
                <Check size={13} /> Скопировано
              {:else}
                <Copy size={13} /> Скопировать
              {/if}
            </button>
          </div>
          <div class="mt-2.5 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3 py-2.5 text-[11.5px] leading-relaxed text-zinc-500">
            <p class="font-medium text-zinc-300">Что скачивает скрипт и почему это безопасно</p>
            <ul class="mt-1 space-y-0.5">
              <li>
                • <span class="mono text-zinc-400">install_models.ps1</span> — обычный текстовый скрипт из комплекта, его можно открыть в Блокноте и проверить.
              </li>
              <li>
                • Скачиваются только веса голосов с официальных репозиториев Hugging Face: Supertonic 3 (4 ONNX-модели и 10 стилей) и 5 голосов Piper (ONNX + JSON), плюс карточки лицензий. Никаких exe, dll и установщиков.
              </li>
              <li>
                • Скрипт ничего не устанавливает в Windows и реестр и не отправляет ваши данные: файлы сохраняются в папку <span class="mono text-zinc-400">models\</span> рядом с приложением, её можно удалить в любой момент.
              </li>
              <li>
                • <span class="mono text-zinc-400">-ExecutionPolicy Bypass</span> разрешает запуск только этой команды и не меняет политику PowerShell в системе.
              </li>
            </ul>
          </div>
          {#if models.sources.length > 0}
            <div class="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500">
              <span>Источники и лицензии:</span>
              {#each models.sources as source (source.url)}
                <a
                  class="underline decoration-white/20 underline-offset-2 hover:text-zinc-300"
                  href={source.url}
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  {source.label} · {source.license}
                </a>
              {/each}
            </div>
          {/if}
        </div>
      </div>
    </section>
  {/if}

  <section class="card flex flex-col gap-3 p-4">
    <div class="flex flex-wrap items-center gap-2">
      <div class="relative min-w-[180px] flex-1">
        <Search size={15} class="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
        <input
          class="input pl-9 pr-9"
          placeholder="Поиск по названию или алиасу…"
          aria-label="Поиск голосов"
          value={search}
          oninput={(event) => (search = event.currentTarget.value)}
        />
        {#if search}
          <button
            type="button"
            class="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-1 text-zinc-500 hover:text-zinc-200"
            title="Очистить поиск"
            onclick={() => (search = '')}
          >
            <X size={14} />
          </button>
        {/if}
      </div>
      <select
        class="select select-auto min-w-[170px]"
        aria-label="Сортировка голосов"
        value={sortMode}
        onchange={(event) => setSort(event.currentTarget.value as SortMode)}
      >
        {#each SORT_OPTIONS as option (option.id)}
          <option value={option.id}>{option.label}</option>
        {/each}
      </select>
      <div class="flex rounded-xl border border-white/[0.08] bg-white/[0.02] p-0.5">
        <button
          type="button"
          class="flex items-center gap-1.5 rounded-[10px] px-2.5 py-1.5 text-[12px] font-medium transition-colors {viewMode === 'list' ? 'bg-[#9146ff]/20 text-[#d4bcff]' : 'text-zinc-400 hover:text-zinc-200'}"
          title="Список"
          onclick={() => setView('list')}
        >
          <List size={14} /> <span class="hidden lg:inline">Список</span>
        </button>
        <button
          type="button"
          class="flex items-center gap-1.5 rounded-[10px] px-2.5 py-1.5 text-[12px] font-medium transition-colors {viewMode === 'cards' ? 'bg-[#9146ff]/20 text-[#d4bcff]' : 'text-zinc-400 hover:text-zinc-200'}"
          title="Карточки"
          onclick={() => setView('cards')}
        >
          <LayoutGrid size={14} /> <span class="hidden lg:inline">Карточки</span>
        </button>
      </div>
    </div>

    <div class="flex flex-wrap items-center gap-1.5">
      {#each serviceChips as chip (chip.key)}
        <button
          type="button"
          class="chip {activeServiceKey === chip.key ? 'chip-purple' : 'chip-gray'} cursor-pointer transition-colors"
          onclick={() => setService(chip.key)}
        >
          {chip.label}
          <span class="ml-1 opacity-60">{chip.count}</span>
        </button>
      {/each}
      <div class="ml-auto flex flex-wrap items-center gap-2">
        <button type="button" class="btn btn-ghost btn-sm" onclick={openProviderSettings}>
          Настроить ключи и провайдеров <ArrowRight size={13} />
        </button>
        <span class="text-[11px] tabular-nums text-zinc-500">
          Показано {visibleRows.length} из {allRows.length}
        </span>
      </div>
    </div>
  </section>

  {#if showFishAdd}
    <section class="card flex flex-col gap-3 p-4">
      <div>
        <p class="text-[13px] font-medium text-zinc-200">Добавить голос из каталога Fish Audio</p>
        <p class="mt-0.5 text-[11.5px] text-zinc-500">
          Укажите понятное имя и reference_id модели из каталога Fish (24–32 шестнадцатеричных знака).
          Свои модели аккаунта подтягиваются кнопкой «Обновить голоса» в настройках облачных TTS.
        </p>
      </div>
      <div class="flex flex-wrap items-end gap-2">
        <div class="min-w-[180px] flex-1">
          <label class="label mb-1.5 block" for="fish-voice-name">Имя голоса</label>
          <input id="fish-voice-name" class="input" bind:value={fishName} placeholder="например, Стример" maxlength="60" />
        </div>
        <div class="min-w-[260px] flex-[2]">
          <label class="label mb-1.5 block" for="fish-voice-id">reference_id</label>
          <input
            id="fish-voice-id"
            class="input mono"
            bind:value={fishId}
            placeholder="7f92f8afb8ec43bf81429cc1c9199cb1"
            autocomplete="off"
            spellcheck="false"
          />
        </div>
        <button type="button" class="btn btn-primary btn-sm h-10" disabled={fishAdding} onclick={addFishVoice}>
          {#if fishAdding}
            <LoaderCircle size={14} class="animate-spin" />
          {:else}
            <Plus size={14} />
          {/if}
          Добавить
        </button>
      </div>
    </section>
  {/if}

  {#if viewMode === 'list'}
    {#if visibleRows.length > 0}
      <section class="card overflow-hidden">
        <div class="overflow-x-auto">
          <table class="w-full text-left text-[13px]">
            <thead>
              <tr class="border-b border-white/[0.06] text-[11px] uppercase tracking-wider text-zinc-500">
                <th class="px-4 py-2.5 font-medium">Голос</th>
                <th class="px-4 py-2.5 font-medium">Сервис</th>
                <th class="hidden px-4 py-2.5 font-medium lg:table-cell">Описание</th>
                <th class="px-4 py-2.5 text-right font-medium">Действия</th>
              </tr>
            </thead>
            <tbody>
              {#each visibleRows as row (row.voice.alias)}
                <tr class="border-b border-white/[0.04] align-middle last:border-0 hover:bg-white/[0.02]">
                  <td class="px-4 py-2">
                    <div class="flex items-center gap-1.5">
                      {#if (row.engine === 'fish' && row.fishEntry) || row.engine === 'supertonic'}
                        <button
                          type="button"
                          class="rounded-lg p-1 text-zinc-500 transition-colors hover:bg-white/[0.06] hover:text-zinc-200"
                          title={expandedAlias === row.voice.alias ? 'Скрыть настройки' : 'Настройки голоса'}
                          aria-expanded={expandedAlias === row.voice.alias}
                          onclick={() => toggleExpanded(row.voice.alias)}
                        >
                          <ChevronDown
                            size={15}
                            class={expandedAlias === row.voice.alias ? 'rotate-180 transition-transform' : 'transition-transform'}
                          />
                        </button>
                      {:else}
                        <span class="w-[23px]"></span>
                      {/if}
                      <div class="min-w-0">
                        <div class="flex flex-wrap items-center gap-1.5">
                          <span class="truncate font-medium text-zinc-100">{row.voice.label}</span>
                          {#if defaultVoice === row.voice.alias}
                            <span class="chip chip-purple !px-1.5 !py-0.5 !text-[10px]">по умолчанию</span>
                          {/if}
                        </div>
                        <span class="mono block truncate text-[11px] text-zinc-500">{row.voice.alias}</span>
                      </div>
                    </div>
                  </td>
                  <td class="whitespace-nowrap px-4 py-2">
                    <span class="chip chip-gray">{row.serviceName}</span>
                  </td>
                  <td class="hidden max-w-[260px] px-4 py-2 lg:table-cell">
                    <span class="block truncate text-[12px] text-zinc-500" title={row.voice.description}>
                      {row.voice.description}
                    </span>
                  </td>
                  <td class="whitespace-nowrap px-4 py-2">
                    <div class="flex items-center justify-end gap-1">
                      <button
                        type="button"
                        class="btn btn-outline btn-sm !px-2.5 !py-1.5"
                        disabled={loading !== null}
                        title="Прослушать"
                        onclick={() => app.testVoice(row.voice.alias, testText, bypassFx)}
                      >
                        {#if loading === row.voice.alias}
                          <LoaderCircle size={13} class="animate-spin" />
                        {:else}
                          <Play size={13} />
                        {/if}
                        <span class="hidden lg:inline">Прослушать</span>
                      </button>
                      {#if defaultVoice !== row.voice.alias}
                        <button
                          type="button"
                          class="btn btn-ghost btn-sm !px-2 !py-1.5"
                          onclick={() => app.setDefaultVoice(row.voice.alias)}
                        >
                          Основным
                        </button>
                      {/if}
                    </div>
                  </td>
                </tr>
                {#if expandedAlias === row.voice.alias && ((row.engine === 'fish' && row.fishEntry) || row.engine === 'supertonic')}
                  <tr class="border-b border-white/[0.04] bg-white/[0.015] last:border-0">
                    <td colspan="4" class="px-4 py-3">
                      <div class="pl-6">
                        {#if row.engine === 'fish' && row.fishEntry}
                          <FishVoiceSettings entry={row.fishEntry} />
                        {:else if row.engine === 'supertonic'}
                          <div class="max-w-xs">
                            <SupertonicVoiceSettings alias={row.voice.alias} />
                          </div>
                        {/if}
                      </div>
                    </td>
                  </tr>
                {/if}
              {/each}
            </tbody>
          </table>
        </div>
      </section>
    {/if}
  {:else}
    {#each cardGroups as group (group.key)}
      <section>
        <div class="mb-2.5 flex flex-wrap items-center gap-2">
          {#if group.kind === 'local'}
            {#if group.key === 'supertonic'}
              <Sparkles size={16} class="text-[#b48cff]" />
            {:else}
              <AudioLines size={16} class="text-emerald-300" />
            {/if}
          {:else}
            <Cloud size={16} class="text-indigo-300" />
          {/if}
          <h2 class="text-sm font-semibold text-zinc-200">{group.title}</h2>
          <span class="chip chip-gray">
            {group.rows.length} {pluralize(group.rows.length, 'голос', 'голоса', 'голосов')}
          </span>
          {#if group.kind === 'cloud' && providerModel(group.key)}
            <span class="chip chip-gray mono">{providerModel(group.key)}</span>
          {/if}
        </div>

        {#if group.rows.length === 0}
          <div class="card p-5 text-center text-[13px] text-zinc-500">
            Голосов пока нет.
            {#if group.kind === 'cloud' && supportsRefresh(group.key)}
              Нажмите «Обновить голоса» в настройках облачных TTS.
            {/if}
          </div>
        {:else}
          <div class="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {#each group.rows as row (row.voice.alias)}
              {#if group.kind === 'local'}
                <article class="card card-hover flex flex-col gap-3 p-4 {defaultVoice === row.voice.alias ? '!border-[#9146ff]/50' : ''}">
                  <div class="flex items-start gap-3">
                    {#if group.key === 'supertonic'}
                      <div
                        class="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl text-[13px] font-semibold {row.voice.voice_id.startsWith('F') ? 'bg-[#9146ff]/20 text-[#d4bcff]' : 'bg-sky-400/15 text-sky-300'}"
                      >
                        {cardInitial(row.voice)}
                      </div>
                    {:else}
                      <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-emerald-400/10 text-emerald-300">
                        <CircleUserRound size={20} />
                      </div>
                    {/if}
                    <div class="min-w-0 flex-1">
                      <div class="flex items-center gap-2">
                        <h3 class="truncate text-sm font-semibold text-zinc-100">{row.voice.label}</h3>
                        {#if defaultVoice === row.voice.alias}
                          <span class="chip chip-purple">по умолчанию</span>
                        {/if}
                      </div>
                      <p class="mt-0.5 text-[11.5px] text-zinc-500">{row.voice.description}</p>
                      <p class="mt-1 text-[11px] text-zinc-600">
                        Команда в чате: <span class="mono text-zinc-400">!tts {row.voice.alias} текст</span>
                      </p>
                    </div>
                  </div>
                  {#if group.key === 'supertonic'}
                    <div class="border-t border-white/[0.06] pt-3">
                      <SupertonicVoiceSettings alias={row.voice.alias} />
                    </div>
                  {/if}
                  <div class="flex items-center gap-2">
                    <button
                      type="button"
                      class="btn btn-outline btn-sm flex-1"
                      disabled={loading !== null}
                      onclick={() => app.testVoice(row.voice.alias, testText, bypassFx)}
                    >
                      {#if loading === row.voice.alias}
                        <LoaderCircle size={14} class="animate-spin" /> Синтез…
                      {:else}
                        <Play size={14} /> Прослушать
                      {/if}
                    </button>
                    {#if defaultVoice !== row.voice.alias}
                      <button
                        type="button"
                        class="btn btn-ghost btn-sm"
                        onclick={() => app.setDefaultVoice(row.voice.alias)}
                      >
                        Основным
                      </button>
                    {/if}
                  </div>
                </article>
              {:else}
                <CloudVoiceCard
                  voice={row.voice}
                  providerId={row.engine}
                  entry={row.engine === 'fish' ? row.fishEntry : undefined}
                  {defaultVoice}
                  {testText}
                  {bypassFx}
                />
              {/if}
            {/each}
          </div>
        {/if}
      </section>
    {/each}
  {/if}

  {#if unavailableFish.length > 0}
    <section class="card p-4">
      <div class="mb-2 flex flex-wrap items-center gap-2">
        <h2 class="text-sm font-semibold text-zinc-300">Недоступные голоса</h2>
        <span class="chip chip-red">{unavailableFish.length}</span>
        <p class="ml-auto text-[11px] text-zinc-500">
          Скрыты из выбора и случайного голоса; библиотека сохранена
        </p>
      </div>
      <div class="flex flex-col divide-y divide-white/[0.05]">
        {#each unavailableFish as entry (entry.alias)}
          <div class="flex flex-wrap items-center gap-3 py-2.5 opacity-55">
            <div class="min-w-0 flex-1">
              <p class="truncate text-[13px] font-medium text-zinc-300">{entry.name}</p>
              <p class="truncate text-[11px] text-zinc-500" title={entry.unavailable_reason || ''}>
                <span class="mono">{entry.alias}</span>
                · {entry.unavailable_reason || 'голос удалён или недоступен в Fish Audio'}
              </p>
            </div>
            <span class="chip chip-red">Недоступен</span>
            <button
              type="button"
              class="btn btn-outline btn-sm"
              disabled={checkingAlias !== null}
              title="Проверить голос в Fish Audio заново"
              onclick={() => retryUnavailable(entry.alias)}
            >
              {checkingAlias === entry.alias ? 'Проверка…' : 'Проверить'}
            </button>
          </div>
        {/each}
      </div>
    </section>
  {/if}

  {#if app.voices.length === 0}
    <div class="card p-8 text-center text-sm text-zinc-500">
      Голоса не найдены — проверьте папку <span class="mono">models/</span>.
    </div>
  {:else if visibleRows.length === 0 && !(viewMode === 'cards' && cardGroups.length > 0)}
    <div class="card flex flex-col items-center gap-3 p-8 text-center">
      <p class="text-sm font-medium text-zinc-300">Ничего не найдено</p>
      <p class="max-w-md text-xs text-zinc-500">
        {#if models && !models.installed && allRows.length === 0}
          Локальные голоса не установлены — выполните команду выше и перезапустите приложение.
        {:else if allRows.length === 0 && configuredCount === 0}
          Облачные сервисы не подключены. Включите и добавьте API-ключ в разделе «Настройки → Облачные TTS-сервисы».
        {:else if allRows.length === 0}
          Подключённые сервисы пока без голосов. Нажмите «Обновить голоса» в настройках облачных TTS.
        {:else}
          Под текущий поиск и фильтр сервиса голосов нет. Измените запрос или сбросьте фильтры.
        {/if}
      </p>
      <div class="flex flex-wrap items-center justify-center gap-2">
        {#if allRows.length > 0}
          <button type="button" class="btn btn-outline btn-sm" onclick={resetFilters}>Сбросить фильтры</button>
        {/if}
        {#if configuredCount === 0}
          <button type="button" class="btn btn-outline btn-sm" onclick={() => app.navigate('settings')}>
            Настройки → Облачные TTS-сервисы
          </button>
        {/if}
      </div>
    </div>
  {/if}
</div>
