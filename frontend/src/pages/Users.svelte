<script lang="ts">
  import {
    UserPlus,
    Pencil,
    Trash2,
    UsersRound,
    Search,
    X,
    ArrowUp,
    ArrowDown,
    ChevronsUpDown,
  } from '@lucide/svelte'
  import Modal from '../components/Modal.svelte'
  import NickInput from '../components/NickInput.svelte'
  import Toggle from '../components/Toggle.svelte'
  import { app } from '../lib/state.svelte'
  import { LEVEL_LABELS, LEVEL_ORDER, voiceLabel } from '../lib/format'
  import type { UserEntry } from '../lib/types'

  type SortKey = 'nick' | 'level' | 'voice' | 'speak_nick' | 'no_command' | 'blocked'
  type SortDir = 'asc' | 'desc'

  const SORT_KEY = 'tts.users.sort'
  const DIR_KEY = 'tts.users.dir'
  const LEVEL_KEY = 'tts.users.level'
  const SORT_KEYS: SortKey[] = ['nick', 'level', 'voice', 'speak_nick', 'no_command', 'blocked']
  const LEVEL_RANK: Record<string, number> = {
    broadcaster: 0,
    mod: 1,
    vip: 2,
    subscriber: 3,
    whitelist: 4,
    all: 5,
  }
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

  function defaultDir(key: SortKey): SortDir {
    return key === 'speak_nick' || key === 'no_command' || key === 'blocked' ? 'desc' : 'asc'
  }

  let modalOpen = $state(false)
  let editing = $state(false)
  let saving = $state(false)
  let deleteTarget = $state<UserEntry | null>(null)
  let deleting = $state(false)
  let search = $state('')
  let form = $state<UserEntry>({
    nick: '',
    level: 'whitelist',
    voice: null,
    speak_nick: false,
    no_command: false,
    blocked: false,
  })

  let sortKey = $state<SortKey>(
    readPref(SORT_KEY, 'nick', SORT_KEYS) as SortKey,
  )
  let sortDir = $state<SortDir>(readPref(DIR_KEY, 'asc', ['asc', 'desc']) as SortDir)
  let levelFilter = $state<string>(
    readPref(LEVEL_KEY, 'any', ['any', ...LEVEL_ORDER]),
  )

  const voices = $derived(app.voices.filter((voice) => voice.available))
  const nickSuggestions = $derived.by(() => {
    const existing = new Set(app.users.map((user) => user.nick.toLowerCase()))
    return app.chatters.filter((nick) => !existing.has(nick.toLowerCase()))
  })

  const levelChips = $derived.by(() => {
    const counts = new Map<string, number>()
    for (const user of app.users) counts.set(user.level, (counts.get(user.level) ?? 0) + 1)
    const chips = [{ key: 'any', label: 'Любой уровень', count: app.users.length }]
    for (const level of LEVEL_ORDER) {
      const count = counts.get(level) ?? 0
      if (count > 0) {
        chips.push({
          key: level,
          label: LEVEL_LABELS[level] || level,
          count,
        })
      }
    }
    return chips
  })

  const activeLevelKey = $derived(
    levelFilter === 'any' || levelChips.some((chip) => chip.key === levelFilter)
      ? levelFilter
      : 'any',
  )

  const filteredUsers = $derived.by<UserEntry[]>(() => {
    const query = search.trim().toLowerCase()
    const list = app.users.filter((user) => {
      if (activeLevelKey !== 'any' && user.level !== activeLevelKey) return false
      if (!query) return true
      return (
        user.nick.toLowerCase().includes(query) ||
        (user.voice || '').toLowerCase().includes(query) ||
        voiceLabel(app.voices, user.voice).toLowerCase().includes(query)
      )
    })
    const byNick = (a: UserEntry, b: UserEntry): number => collator.compare(a.nick, b.nick)
    const compare = (a: UserEntry, b: UserEntry): number => {
      switch (sortKey) {
        case 'level':
          return (LEVEL_RANK[a.level] ?? 99) - (LEVEL_RANK[b.level] ?? 99) || byNick(a, b)
        case 'voice': {
          const aHas = Boolean(a.voice)
          const bHas = Boolean(b.voice)
          if (aHas !== bHas) return aHas ? -1 : 1
          if (aHas && bHas) {
            const byVoice = collator.compare(
              voiceLabel(app.voices, a.voice),
              voiceLabel(app.voices, b.voice),
            )
            if (byVoice) return byVoice
          }
          return byNick(a, b)
        }
        case 'speak_nick':
          return Number(a.speak_nick) - Number(b.speak_nick) || byNick(a, b)
        case 'no_command':
          return Number(a.no_command) - Number(b.no_command) || byNick(a, b)
        case 'blocked':
          return Number(a.blocked) - Number(b.blocked) || byNick(a, b)
        default:
          return byNick(a, b)
      }
    }
    return [...list].sort((a, b) => (sortDir === 'asc' ? compare(a, b) : compare(b, a)))
  })

  function setSort(key: SortKey): void {
    if (sortKey === key) {
      sortDir = sortDir === 'asc' ? 'desc' : 'asc'
    } else {
      sortKey = key
      sortDir = defaultDir(key)
    }
    savePref(SORT_KEY, sortKey)
    savePref(DIR_KEY, sortDir)
  }

  function setLevelFilter(key: string): void {
    levelFilter = key
    savePref(LEVEL_KEY, key)
  }

  function resetFilters(): void {
    search = ''
    setLevelFilter('any')
  }

  function openAdd(): void {
    editing = false
    form = { nick: '', level: 'whitelist', voice: null, speak_nick: false, no_command: false, blocked: false }
    modalOpen = true
    void app.refreshChatters()
  }

  function openEdit(user: UserEntry): void {
    editing = true
    form = { ...user, blocked: Boolean(user.blocked) }
    modalOpen = true
  }

  async function save(): Promise<void> {
    if (!form.nick.trim()) {
      app.toast('Укажите ник', 'error')
      return
    }
    saving = true
    try {
      await app.saveUser({
        nick: form.nick.trim().replace(/^[#@]+/, ''),
        level: form.level,
        voice: form.voice || null,
        speak_nick: form.speak_nick,
        no_command: form.no_command,
        blocked: form.blocked,
      })
      modalOpen = false
      app.toast(editing ? 'Пользователь обновлён' : 'Пользователь добавлен', 'success')
    } catch (error) {
      app.toast(error instanceof Error ? error.message : String(error), 'error')
    } finally {
      saving = false
    }
  }

  function askRemove(user: UserEntry): void {
    deleteTarget = user
  }

  async function confirmRemove(): Promise<void> {
    const user = deleteTarget
    if (!user) return
    deleting = true
    try {
      await app.deleteUser(user.nick)
      deleteTarget = null
      app.toast('Пользователь удалён', 'success')
    } catch (error) {
      app.toast(error instanceof Error ? error.message : String(error), 'error')
    } finally {
      deleting = false
    }
  }
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-4">
  <div class="flex flex-wrap items-center justify-between gap-3">
    <div>
      <h2 class="text-sm font-semibold text-zinc-200">Whitelist и персональные голоса</h2>
      <p class="mt-1 max-w-2xl text-xs leading-relaxed text-zinc-500">
        Пользователи из whitelist всегда могут вызвать озвучку, даже если их роль отключена в настройках.
        Персональный голос и префикс «ник пишет:» применяются только к ним.
        Тумблер «Не озвучивать сообщения» полностью запрещает озвучку ника — с командой и без неё.
      </p>
    </div>
    <button type="button" class="btn btn-primary btn-sm" onclick={openAdd}>
      <UserPlus size={15} /> Добавить
    </button>
  </div>

  {#if app.users.length > 0}
    <section class="card flex flex-col gap-3 p-4">
      <div class="flex flex-wrap items-center gap-2">
        <div class="relative min-w-[180px] flex-1">
          <Search size={15} class="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
          <input
            class="input pl-9 pr-9"
            placeholder="Поиск по нику или голосу…"
            aria-label="Поиск пользователей"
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
        <span class="text-[11px] tabular-nums text-zinc-500">
          Показано {filteredUsers.length} из {app.users.length}
        </span>
      </div>
      <div class="flex flex-wrap items-center gap-1.5">
        {#each levelChips as chip (chip.key)}
          <button
            type="button"
            class="chip {activeLevelKey === chip.key ? 'chip-purple' : 'chip-gray'} cursor-pointer transition-colors"
            onclick={() => setLevelFilter(chip.key)}
          >
            {chip.label}
            <span class="ml-1 opacity-60">{chip.count}</span>
          </button>
        {/each}
      </div>
    </section>
  {/if}

  <section class="card overflow-hidden">
    {#if app.users.length === 0}
      <div class="flex flex-col items-center gap-2 px-6 py-12 text-center">
        <div class="flex h-12 w-12 items-center justify-center rounded-2xl bg-white/[0.04] text-zinc-500">
          <UsersRound size={22} />
        </div>
        <p class="text-sm font-medium text-zinc-300">Whitelist пуст</p>
        <p class="max-w-sm text-xs text-zinc-500">
          Обычные зрители смогут использовать команду только если включена их роль в настройках доступа.
        </p>
      </div>
    {:else if filteredUsers.length === 0}
      <div class="flex flex-col items-center gap-3 px-6 py-10 text-center">
        <p class="text-sm font-medium text-zinc-300">Ничего не найдено</p>
        <p class="max-w-md text-xs text-zinc-500">Под текущий поиск и фильтр уровня пользователей нет.</p>
        <button type="button" class="btn btn-outline btn-sm" onclick={resetFilters}>Сбросить фильтры</button>
      </div>
    {:else}
      <div class="overflow-x-auto">
        <table class="w-full text-left text-[13px]">
          <thead>
            <tr class="border-b border-white/[0.06] text-[11px] uppercase tracking-wider text-zinc-500">
              <th class="px-4 py-3 font-medium">
                <button type="button" class="inline-flex items-center gap-1 uppercase tracking-wider transition-colors hover:text-zinc-200" onclick={() => setSort('nick')}>
                  Ник
                  {#if sortKey === 'nick'}
                    {#if sortDir === 'asc'}<ArrowUp size={12} />{:else}<ArrowDown size={12} />{/if}
                  {:else}<ChevronsUpDown size={12} class="opacity-40" />{/if}
                </button>
              </th>
              <th class="px-4 py-3 font-medium">
                <button type="button" class="inline-flex items-center gap-1 uppercase tracking-wider transition-colors hover:text-zinc-200" onclick={() => setSort('level')}>
                  Уровень
                  {#if sortKey === 'level'}
                    {#if sortDir === 'asc'}<ArrowUp size={12} />{:else}<ArrowDown size={12} />{/if}
                  {:else}<ChevronsUpDown size={12} class="opacity-40" />{/if}
                </button>
              </th>
              <th class="px-4 py-3 font-medium">
                <button type="button" class="inline-flex items-center gap-1 uppercase tracking-wider transition-colors hover:text-zinc-200" onclick={() => setSort('voice')}>
                  Голос
                  {#if sortKey === 'voice'}
                    {#if sortDir === 'asc'}<ArrowUp size={12} />{:else}<ArrowDown size={12} />{/if}
                  {:else}<ChevronsUpDown size={12} class="opacity-40" />{/if}
                </button>
              </th>
              <th class="px-4 py-3 font-medium">
                <button type="button" class="inline-flex items-center gap-1 uppercase tracking-wider transition-colors hover:text-zinc-200" onclick={() => setSort('speak_nick')}>
                  Префикс ника
                  {#if sortKey === 'speak_nick'}
                    {#if sortDir === 'asc'}<ArrowUp size={12} />{:else}<ArrowDown size={12} />{/if}
                  {:else}<ChevronsUpDown size={12} class="opacity-40" />{/if}
                </button>
              </th>
              <th class="px-4 py-3 font-medium">
                <button type="button" class="inline-flex items-center gap-1 uppercase tracking-wider transition-colors hover:text-zinc-200" onclick={() => setSort('no_command')}>
                  Без команды
                  {#if sortKey === 'no_command'}
                    {#if sortDir === 'asc'}<ArrowUp size={12} />{:else}<ArrowDown size={12} />{/if}
                  {:else}<ChevronsUpDown size={12} class="opacity-40" />{/if}
                </button>
              </th>
              <th class="px-4 py-3 font-medium">
                <button type="button" class="inline-flex items-center gap-1 uppercase tracking-wider transition-colors hover:text-zinc-200" onclick={() => setSort('blocked')}>
                  Озвучка
                  {#if sortKey === 'blocked'}
                    {#if sortDir === 'asc'}<ArrowUp size={12} />{:else}<ArrowDown size={12} />{/if}
                  {:else}<ChevronsUpDown size={12} class="opacity-40" />{/if}
                </button>
              </th>
              <th class="px-4 py-3 text-right font-medium">Действия</th>
            </tr>
          </thead>
          <tbody>
            {#each filteredUsers as user (user.nick)}
              <tr class="border-b border-white/[0.04] last:border-0 hover:bg-white/[0.02]">
                <td class="px-4 py-3 font-medium text-zinc-100">{user.nick}</td>
                <td class="px-4 py-3">
                  <span class="chip {user.level === 'all' ? 'chip-gray' : 'chip-purple'}">{LEVEL_LABELS[user.level] || user.level}</span>
                </td>
                <td class="px-4 py-3 text-zinc-300">
                  {user.voice ? voiceLabel(app.voices, user.voice) : 'по умолчанию'}
                </td>
                <td class="px-4 py-3">
                  {#if user.speak_nick}Да{:else}<span class="text-zinc-600">Нет</span>{/if}
                </td>
                <td class="px-4 py-3">
                  {#if user.no_command}Да{:else}<span class="text-zinc-600">Нет</span>{/if}
                </td>
                <td class="px-4 py-3">
                  {#if user.blocked}
                    <span class="chip chip-red" title="Сообщения пользователя не озвучиваются">Запрещена</span>
                  {:else}<span class="text-zinc-500">Разрешена</span>{/if}
                </td>
                <td class="px-4 py-3">
                  <div class="flex justify-end gap-1">
                    <button type="button" class="btn btn-ghost btn-icon" title="Изменить" onclick={() => openEdit(user)}>
                      <Pencil size={15} />
                    </button>
                    <button type="button" class="btn btn-ghost btn-icon text-rose-300" title="Удалить" onclick={() => askRemove(user)}>
                      <Trash2 size={15} />
                    </button>
                  </div>
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/if}
  </section>
</div>

{#if modalOpen}
  <Modal title={editing ? `Пользователь ${form.nick}` : 'Новый пользователь'} onclose={() => (modalOpen = false)}>
    <form class="flex flex-col gap-4" onsubmit={(event) => { event.preventDefault(); void save() }}>
      <div>
        <label class="label mb-1.5 block" for="user-nick">Ник Twitch</label>
        <NickInput
          id="user-nick"
          bind:value={form.nick}
          suggestions={nickSuggestions}
          disabled={editing}
          placeholder="например, viewer"
        />
        {#if !editing}
          <p class="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
            Начните вводить ник — подсказки из недавних сообщений чата. Tab дополнит, ↑/↓ — выбор.
          </p>
        {/if}
      </div>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <label class="label mb-1.5 block" for="user-level">Уровень</label>
          <select id="user-level" class="select" bind:value={form.level}>
            {#each LEVEL_ORDER as level}
              <option value={level}>{LEVEL_LABELS[level]}</option>
            {/each}
          </select>
        </div>
        <div>
          <label class="label mb-1.5 block" for="user-voice">Персональный голос</label>
          <select id="user-voice" class="select" value={form.voice ?? ''} onchange={(event) => (form.voice = event.currentTarget.value || null)}>
            <option value="">Как по умолчанию</option>
            {#each voices as voice}
              <option value={voice.alias}>{voice.label}</option>
            {/each}
          </select>
        </div>
      </div>
      <div class="flex flex-col gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Префикс «ник пишет:»</p>
            <p class="text-[11.5px] text-zinc-500">
              Добавлять «ник пишет:» перед текстом этому пользователю — даже если его роль не выбрана в настройках
            </p>
          </div>
          <Toggle checked={form.speak_nick} onchange={(value) => (form.speak_nick = value)} />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Без команды</p>
            <p class="text-[11.5px] text-zinc-500">Озвучивать все сообщения пользователя без !tts</p>
          </div>
          <Toggle checked={form.no_command} onchange={(value) => (form.no_command = value)} />
        </div>
        <div class="divider"></div>
        <div class="flex items-center justify-between gap-4">
          <div>
            <p class="text-[13px] font-medium text-zinc-200">Не озвучивать сообщения</p>
            <p class="text-[11.5px] text-zinc-500">
              Полный запрет: сообщения не озвучиваются ни с командой, ни без неё, даже если роль,
              whitelist или «Все зрители» разрешают. Остальные настройки сохранятся.
            </p>
          </div>
          <Toggle checked={form.blocked} onchange={(value) => (form.blocked = value)} />
        </div>
      </div>
      <div class="flex justify-end gap-2 pt-1">
        <button type="button" class="btn btn-ghost" onclick={() => (modalOpen = false)}>Отмена</button>
        <button type="submit" class="btn btn-primary" disabled={saving}>{saving ? 'Сохранение…' : 'Сохранить'}</button>
      </div>
    </form>
  </Modal>
{/if}

{#if deleteTarget}
  <Modal
    title="Удалить пользователя?"
    onclose={() => {
      if (!deleting) deleteTarget = null
    }}
  >
    <div class="flex flex-col gap-4">
      <p class="text-[13px] leading-relaxed text-zinc-300">
        Удалить <span class="font-medium text-zinc-100">{deleteTarget.nick}</span> из whitelist?
        Персональный голос, префикс «ник пишет:» и запрет озвучки для этого пользователя будут потеряны.
      </p>
      <div class="flex justify-end gap-2 pt-1">
        <button
          type="button"
          class="btn btn-ghost"
          disabled={deleting}
          onclick={() => (deleteTarget = null)}
        >
          Отмена
        </button>
        <button
          type="button"
          class="btn btn-danger"
          disabled={deleting}
          onclick={confirmRemove}
        >
          <Trash2 size={14} />
          {deleting ? 'Удаление…' : 'Удалить'}
        </button>
      </div>
    </div>
  </Modal>
{/if}
