<script lang="ts">
  import { Download, LoaderCircle } from '@lucide/svelte'
  import { app } from '../lib/state.svelte'

  const status = $derived(app.updates)
  const phase = $derived(status?.state ?? 'available')
  const notes = $derived(status?.notes_ru || status?.notes_en || '')
  const percent = $derived(Math.max(0, Math.min(100, Number(status?.progress ?? 0))))
  let installRequested = $state(false)

  $effect(() => {
    const current = status?.state
    if (current === 'available' || current === 'downloading' || current === 'error') {
      installRequested = false
    }
    if (current === 'ready' && !installRequested) {
      installRequested = true
      void app.installUpdate()
    }
  })

  function formatBytes(bytes: number): string {
    const value = Number(bytes) || 0
    if (value >= 1024 ** 3) return `${(value / 1024 ** 3).toFixed(2)} ГБ`
    if (value >= 1024 ** 2) return `${(value / 1024 ** 2).toFixed(1)} МБ`
    if (value >= 1024) return `${(value / 1024).toFixed(0)} КБ`
    return `${value} Б`
  }
</script>

<div class="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
  <div class="card w-full max-w-lg p-5 shadow-2xl" role="dialog" aria-modal="true" aria-label="Обновление приложения">
    <div class="flex items-start gap-3">
      <div class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-white/[0.06] text-zinc-300">
        <Download size={17} />
      </div>
      <div class="min-w-0">
        <h2 class="text-base font-semibold text-zinc-100">
          Доступно обновление v{status?.latest_version || '—'}
        </h2>
        <p class="mt-0.5 text-xs text-zinc-500">Установленная версия v{status?.current_version || '—'}</p>
      </div>
    </div>

    {#if phase === 'available'}
      {#if notes}
        <div class="mt-4 max-h-56 overflow-y-auto whitespace-pre-line border-t border-white/[0.06] pt-3 text-[13px] leading-relaxed text-zinc-300">
          {notes}
        </div>
      {/if}
      {#if status?.install_supported}
        <div class="mt-5 flex justify-end gap-2">
          <button type="button" class="btn btn-outline btn-sm" onclick={() => app.dismissUpdatePrompt()}>
            Позже
          </button>
          <button type="button" class="btn btn-primary btn-sm" onclick={() => app.downloadUpdate()}>
            <Download size={14} />
            Скачать и установить
          </button>
        </div>
      {:else}
        <p class="mt-4 border-t border-white/[0.06] pt-3 text-[12px] leading-relaxed text-zinc-500">
          Установка доступна только в собранной версии приложения.
        </p>
        <div class="mt-5 flex justify-end">
          <button type="button" class="btn btn-outline btn-sm" onclick={() => app.dismissUpdatePrompt()}>
            Позже
          </button>
        </div>
      {/if}
    {:else if phase === 'downloading'}
      <div class="mt-5 border-t border-white/[0.06] pt-4">
        <p class="text-[13px] text-zinc-300">Загрузка обновления…</p>
        <div class="mt-3 flex items-center gap-3">
          <div class="h-1.5 flex-1 overflow-hidden rounded-full bg-white/[0.08]">
            <div class="h-full rounded-full bg-[#9d6bff]" style="width: {percent}%"></div>
          </div>
          <span class="mono text-[11px] tabular-nums text-zinc-400">{percent.toFixed(0)}%</span>
        </div>
        {#if Number(status?.total_bytes) > 0}
          <p class="mt-2 text-[11px] tabular-nums text-zinc-500">
            {formatBytes(status?.downloaded_bytes ?? 0)} из {formatBytes(status?.total_bytes ?? 0)}
          </p>
        {/if}
      </div>
    {:else if phase === 'ready' || phase === 'installing'}
      <div class="mt-5 border-t border-white/[0.06] pt-4">
        <div class="flex items-center gap-2 text-[13px] text-zinc-300">
          <LoaderCircle size={15} class="animate-spin" />
          Установка обновления и перезапуск…
        </div>
        <p class="mt-2 text-[11.5px] leading-relaxed text-zinc-500">
          Приложение закроется, заменит файлы и запустится заново. Настройки, данные и модели сохранятся.
        </p>
      </div>
    {:else if phase === 'error'}
      <div class="mt-5 border-t border-white/[0.06] pt-4">
        <p class="text-[13px] leading-relaxed text-rose-300">
          {status?.message || 'Не удалось скачать обновление'}
        </p>
        <div class="mt-4 flex justify-end gap-2">
          <button type="button" class="btn btn-outline btn-sm" onclick={() => app.dismissUpdatePrompt()}>
            Позже
          </button>
          <button type="button" class="btn btn-primary btn-sm" onclick={() => app.downloadUpdate()}>
            Повторить
          </button>
        </div>
      </div>
    {/if}
  </div>
</div>
