<script lang="ts">
  import { Search, ArrowDownToLine, Terminal, X } from '@lucide/svelte'
  import Toggle from '../components/Toggle.svelte'
  import { app } from '../lib/state.svelte'
  import { pluralize } from '../lib/format'

  let autoScroll = $state(true)
  let query = $state('')
  let container: HTMLDivElement | undefined = $state(undefined)

  const filtered = $derived(
    query.trim()
      ? app.logs.filter((entry) => entry.message.toLowerCase().includes(query.trim().toLowerCase()))
      : app.logs,
  )

  $effect(() => {
    if (autoScroll && container) {
      void app.logs.length
      container.scrollTop = container.scrollHeight
    }
  })

  function scrollToBottom(): void {
    if (container) container.scrollTop = container.scrollHeight
  }
</script>

<div class="mx-auto flex h-full max-w-6xl flex-col gap-3">
  <div class="flex flex-wrap items-center gap-3">
    <div class="relative min-w-[220px] flex-1">
      <Search size={15} class="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-zinc-500" />
      <input class="input pl-9 pr-9" placeholder="Поиск по логу…" aria-label="Поиск по логу" bind:value={query} />
      {#if query}
        <button
          type="button"
          class="absolute right-2 top-1/2 -translate-y-1/2 rounded-lg p-1 text-zinc-500 hover:text-zinc-200"
          title="Очистить поиск"
          aria-label="Очистить поиск"
          onclick={() => (query = '')}
        >
          <X size={14} />
        </button>
      {/if}
    </div>
    <label class="flex items-center gap-2 text-xs text-zinc-400">
      Автопрокрутка
      <Toggle checked={autoScroll} onchange={(value) => (autoScroll = value)} ariaLabel="Автопрокрутка" />
    </label>
    <button type="button" class="btn btn-outline btn-sm" onclick={scrollToBottom}>
      <ArrowDownToLine size={14} /> Вниз
    </button>
  </div>

  <section class="card flex min-h-0 flex-1 flex-col overflow-hidden">
    <div class="flex items-center gap-2 border-b border-white/[0.06] px-4 py-2.5 text-xs text-zinc-500">
      <Terminal size={14} />
      <span>{filtered.length} {pluralize(filtered.length, 'запись', 'записи', 'записей')}</span>
      <span class="ml-auto flex items-center gap-1.5">
        <span class="h-1.5 w-1.5 rounded-full {app.sseConnected ? 'bg-emerald-400' : 'bg-rose-400'}"></span>
        {app.sseConnected ? 'поток подключён' : 'переподключение…'}
      </span>
    </div>
    <div bind:this={container} class="mono min-h-[260px] flex-1 overflow-y-auto px-4 py-3 text-[12px] leading-relaxed">
      {#if filtered.length === 0}
        <p class="py-10 text-center font-sans text-sm text-zinc-500">Записей нет</p>
      {:else}
        <div class="flex flex-col gap-0.5">
          {#each filtered as entry, index (entry.ts + '-' + index)}
            <div class="flex gap-2.5 rounded px-1 py-0.5 hover:bg-white/[0.025]">
              <span class="shrink-0 text-zinc-600">{entry.time}</span>
              <span
                class="min-w-0 whitespace-pre-wrap break-words"
                class:text-rose-300={entry.level === 'error'}
                class:text-amber-300={entry.level === 'warning'}
                class:text-zinc-300={entry.level !== 'error' && entry.level !== 'warning'}
              >{entry.message}</span>
            </div>
          {/each}
        </div>
      {/if}
    </div>
  </section>
</div>
