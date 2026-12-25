<script lang="ts">
  import { onDestroy, onMount } from 'svelte'
  import {
    LayoutDashboard,
    AudioLines,
    Users,
    ListMusic,
    ScrollText,
    Settings,
    SkipForward,
    Play,
    Square,
    X,
    CheckCircle2,
    Info,
    CircleAlert,
    Menu,
  } from '@lucide/svelte'
  import Overview from './pages/Overview.svelte'
  import Voices from './pages/Voices.svelte'
  import UsersPage from './pages/Users.svelte'
  import Queue from './pages/Queue.svelte'
  import Logs from './pages/Logs.svelte'
  import SettingsPage from './pages/Settings.svelte'
  import UpdateModal from './components/UpdateModal.svelte'
  import { app, type PageId } from './lib/state.svelte'
  import { botStateTone, connectionStateLabel, formatHotkey, formatMs } from './lib/format'

  onMount(() => {
    void app.init()
  })

  onDestroy(() => {
    app.destroy()
  })

  const nav: { id: PageId; label: string; icon: typeof LayoutDashboard }[] = [
    { id: 'overview', label: 'Обзор', icon: LayoutDashboard },
    { id: 'voices', label: 'Голоса', icon: AudioLines },
    { id: 'users', label: 'Пользователи', icon: Users },
    { id: 'queue', label: 'Очередь', icon: ListMusic },
    { id: 'logs', label: 'Логи', icon: ScrollText },
    { id: 'settings', label: 'Настройки', icon: Settings },
  ]

  const titles: Record<PageId, { title: string; subtitle: string }> = {
    overview: { title: 'Обзор', subtitle: '' },
    voices: { title: 'Голоса', subtitle: 'Локальные голоса и подключённые облачные TTS-сервисы' },
    users: { title: 'Пользователи', subtitle: 'Whitelist, персональные голоса и запрет озвучки' },
    queue: { title: 'Очередь', subtitle: 'Активные сообщения и история озвучки' },
    logs: { title: 'Логи', subtitle: 'События бота, Twitch и синтеза в реальном времени' },
    settings: { title: 'Настройки', subtitle: 'Канал, доступ, звук, облачные TTS, Twitch, хоткеи и автозапуск' },
  }

  const activeCount = $derived(app.status?.active_jobs?.length ?? 0)
  const botState = $derived(app.status?.bot_state ?? 'stopped')
  const tone = $derived(botStateTone(botState))
  const running = $derived(
    Boolean(app.status?.running) || ['connecting', 'reconnecting', 'connected'].includes(botState),
  )
  const channel = $derived(app.status?.channel || '')
  const version = $derived(app.status?.version || '')
  const hotkeys = $derived(app.status?.hotkeys ?? app.config?.hotkeys ?? null)
  const skipHotkey = $derived(hotkeys?.enabled ? formatHotkey(hotkeys.skip) : '')
  const stopHotkey = $derived(hotkeys?.enabled ? formatHotkey(hotkeys.stop) : '')
  const queue = $derived(app.status?.queue ?? null)
  const queuePressure = $derived(
    Boolean(queue && (queue.fast_chat_active || activeCount > 1)),
  )
  const queueBacklogMs = $derived(Math.max(0, queue?.backlog_ms ?? 0))
  const demoMode = import.meta.env.MODE === 'demo'
  let sidebarOpen = $state(false)

  const toastClasses: Record<string, string> = {
    info: 'border-sky-400/25 text-sky-100',
    success: 'border-emerald-400/25 text-emerald-100',
    error: 'border-rose-400/30 text-rose-100',
  }
</script>

<svelte:window onkeydown={(event) => { if (event.key === 'Escape' && sidebarOpen) sidebarOpen = false }} />

<div class="flex h-full min-h-0 flex-col">
  {#if demoMode}
    <div class="flex flex-wrap items-center justify-center gap-x-2 gap-y-1 border-b border-[#9146ff]/25 bg-[#9146ff]/10 px-3 py-2 text-center text-[12px] leading-snug text-[#d4bcff]">
      <span>Интерактивное демо — данные хранятся только в браузере, звук озвучивает системный синтез браузера.</span>
      <a
        class="font-medium underline decoration-[#c4a7ff]/50 underline-offset-2 hover:text-white"
        href="https://github.com/fr4in/twitch-tts-app/releases/latest"
        target="_blank"
        rel="noreferrer"
      >Скачать версию для Windows</a>
      <span class="text-[#c4a7ff]/50" aria-hidden="true">·</span>
      <a
        class="font-medium underline decoration-[#c4a7ff]/50 underline-offset-2 hover:text-white"
        href="#dock"
        target="_blank"
        rel="noreferrer"
      >Док-панель OBS (демо)</a>
    </div>
  {/if}
  <div class="flex min-h-0 flex-1">
  {#if sidebarOpen}
    <button
      type="button"
      class="sidebar-backdrop md:hidden"
      aria-label="Закрыть меню"
      onclick={() => (sidebarOpen = false)}
    ></button>
  {/if}
  <aside
    id="app-sidebar"
    class="sidebar {sidebarOpen ? 'sidebar-open' : ''}"
    aria-label="Боковая панель"
  >
    <div class="flex items-center gap-3 px-5 pb-4 pt-5">
      <div class="flex h-10 w-10 items-center justify-center rounded-2xl bg-gradient-to-br from-[#a366ff] to-[#7b2fff] shadow-lg shadow-[#9146ff]/25">
        <AudioLines size={20} class="text-white" />
      </div>
      <div class="min-w-0">
        <p class="truncate text-[15px] font-semibold tracking-tight text-zinc-100">Twitch TTS</p>
        <p class="text-[11px] text-zinc-500">озвучка чата</p>
      </div>
    </div>

    <nav class="flex-1 space-y-1 overflow-y-auto px-3 py-2" aria-label="Основная навигация">
      {#each nav as item (item.id)}
        <button
          type="button"
          class={app.page === item.id ? 'nav-item active' : 'nav-item'}
          aria-current={app.page === item.id ? 'page' : undefined}
          onclick={() => {
            app.navigate(item.id)
            sidebarOpen = false
          }}
        >
          <item.icon size={17} />
          <span class="flex-1">{item.label}</span>
          {#if item.id === 'queue' && activeCount > 0}
            <span class="rounded-full bg-[#9146ff]/25 px-1.5 py-0.5 text-[10.5px] font-semibold text-[#d4bcff]">{activeCount}</span>
          {/if}
        </button>
      {/each}
    </nav>

    <div class="mx-4 mb-3 border-t border-white/[0.06] pb-1 pt-3">
      <div class="flex items-center gap-2 text-[12px]">
        <span
          class="h-2 w-2 shrink-0 rounded-full {tone === 'green' ? 'bg-emerald-400' : tone === 'amber' ? 'bg-amber-400' : tone === 'red' ? 'bg-rose-400' : 'bg-zinc-500'} {botState === 'connected' ? 'pulse-dot' : ''}"
        ></span>
        <span class="min-w-0 truncate font-medium text-zinc-200">
          {#if channel}#{channel}{:else}Канал не выбран{/if}
        </span>
        <span class="ml-auto shrink-0 text-[11px] text-zinc-500">{connectionStateLabel(botState)}</span>
      </div>
      {#if version}
        <p class="mt-1 pl-4 text-[10.5px] text-zinc-600">v{version}</p>
      {/if}
    </div>
  </aside>

  <div class="flex min-w-0 flex-1 flex-col">
    <header class="flex h-16 shrink-0 items-center gap-2 border-b border-white/[0.06] bg-[#0b0b0f]/80 px-3 backdrop-blur sm:gap-3 sm:px-6">
      <button
        type="button"
        class="btn btn-ghost btn-icon md:hidden"
        aria-label={sidebarOpen ? 'Закрыть меню' : 'Открыть меню'}
        aria-controls="app-sidebar"
        aria-expanded={sidebarOpen}
        onclick={() => (sidebarOpen = !sidebarOpen)}
      >
        <Menu size={19} />
      </button>
      <div class="min-w-0">
        <h1 class="truncate text-[17px] font-semibold tracking-tight text-zinc-100">{titles[app.page].title}</h1>
        {#if titles[app.page].subtitle}
          <p class="truncate text-[11.5px] text-zinc-500">{titles[app.page].subtitle}</p>
        {/if}
      </div>
      <div class="ml-auto flex items-center gap-2">
        {#if queuePressure}
          <div class="hidden sm:block">
            <button
              type="button"
              class="chip chip-amber items-center gap-1 tabular-nums"
              onclick={() => app.navigate('queue')}
              title="Чат идёт быстрее озвучки: лишние сообщения могут пропускаться, остальные — озвучиваться с задержкой"
            >
              <ListMusic size={12} />
              Быстрый чат{#if queueBacklogMs > 0} · ~{formatMs(queueBacklogMs)}{/if}
            </button>
          </div>
        {/if}
        <button
          type="button"
          class="btn btn-outline btn-sm"
          onclick={() => app.skip()}
          disabled={activeCount === 0}
          title={activeCount === 0 ? 'Очередь пуста' : 'Пропустить текущую озвучку и очистить очередь'}
        >
          <SkipForward size={15} />
          <span class="hidden md:inline">Пропустить</span>
          {#if skipHotkey}
            <kbd class="mono hidden rounded-md border border-white/10 bg-black/20 px-1.5 py-0.5 text-[10.5px] font-medium text-zinc-400 sm:inline-flex">{skipHotkey}</kbd>
          {/if}
        </button>
        {#if running}
          <button
            type="button"
            class="btn btn-danger btn-sm"
            disabled={app.busyAction !== null}
            onclick={() => app.stopBot()}
            title="Остановить бота и отключиться от чата"
          >
            <Square size={13} />
            <span class="hidden md:inline">Остановить бота</span>
            {#if stopHotkey}
              <kbd class="mono hidden rounded-md border border-white/10 bg-black/20 px-1.5 py-0.5 text-[10.5px] font-medium text-zinc-300 sm:inline-flex">{stopHotkey}</kbd>
            {/if}
          </button>
        {:else}
          <button
            type="button"
            class="btn btn-primary btn-sm"
            disabled={app.busyAction !== null}
            onclick={() => app.startBot()}
            title="Запустить бота и подключиться к чату"
          >
            <Play size={14} />
            <span class="hidden md:inline">Запустить бота</span>
          </button>
        {/if}
      </div>
    </header>

    <main class="min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-6 sm:py-5">
      {#if app.page === 'overview'}
        <Overview />
      {:else if app.page === 'voices'}
        <Voices />
      {:else if app.page === 'users'}
        <UsersPage />
      {:else if app.page === 'queue'}
        <Queue />
      {:else if app.page === 'logs'}
        <div class="mx-auto h-full max-w-6xl">
          <Logs />
        </div>
      {:else if app.page === 'settings'}
        <SettingsPage />
      {/if}
    </main>
  </div>
  </div>
</div>

{#if app.updatePromptVersion}
  <UpdateModal />
{/if}

<div
  class="fixed bottom-5 right-5 z-50 flex w-[340px] max-w-[calc(100vw-2.5rem)] flex-col gap-2"
  role="status"
  aria-live="polite"
  aria-atomic="false"
>
  {#each app.toasts as toast (toast.id)}
    <div class="toast-item card flex items-start gap-2.5 border px-3.5 py-3 text-[13px] shadow-2xl {toastClasses[toast.kind]}">
      {#if toast.kind === 'success'}
        <CheckCircle2 size={16} class="mt-0.5 shrink-0" />
      {:else if toast.kind === 'error'}
        <CircleAlert size={16} class="mt-0.5 shrink-0" />
      {:else}
        <Info size={16} class="mt-0.5 shrink-0" />
      {/if}
      <span class="min-w-0 flex-1 break-words text-zinc-100">{toast.message}</span>
      <button type="button" class="btn btn-ghost btn-icon p-1" onclick={() => app.dismissToast(toast.id)} aria-label="Закрыть">
        <X size={13} />
      </button>
    </div>
  {/each}
</div>
