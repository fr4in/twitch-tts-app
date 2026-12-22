<script lang="ts">
  import { Trash2 } from '@lucide/svelte'
  import { app } from '../lib/state.svelte'
  import type { FishLibraryEntry } from '../lib/types'

  let { entry }: { entry: FishLibraryEntry } = $props()
  let calibrating = $state(false)

  const autoText = $derived.by(() => {
    const profile = entry.auto
    if (!profile) return 'Автопрофиль появится после первого синтеза'
    const cleanup = profile.cleanup ?? {}
    const parts: string[] = []
    if (cleanup.deess === 'mild') parts.push('мягкий de-esser')
    else if (cleanup.deess === 'strong') parts.push('усиленный de-esser')
    if (cleanup.declick) parts.push('де-клик')
    if (cleanup.normalize !== false) parts.push('лимитер')
    return `Автопрофиль: ${parts.join(' · ') || 'базовая чистка'}`
  })

  const autoTitle = $derived.by(() => {
    const m = entry.auto?.metrics
    if (!m) return autoText
    const chunks: string[] = []
    if (m.letters_per_s) chunks.push(`темп ${m.letters_per_s} букв/с`)
    if (m.sibilance_db !== undefined) chunks.push(`шипящие ${m.sibilance_db} дБ`)
    if (m.peak_dbfs !== undefined) chunks.push(`пик ${m.peak_dbfs} dBFS`)
    return chunks.length ? `${autoText} · ${chunks.join(' · ')}` : autoText
  })

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  async function removeFishVoice(item: FishLibraryEntry): Promise<void> {
    if (!window.confirm(`Убрать голос «${item.name}» из списка? Модель в аккаунте Fish Audio не удаляется.`)) return
    try {
      await app.removeFishVoice(item.alias)
      app.toast('Голос убран из списка', 'info')
    } catch (error) {
      app.toast(errorText(error), 'error')
    }
  }

  async function updateFishSetting(alias: string, patch: Record<string, unknown>): Promise<void> {
    try {
      await app.updateFishVoice(alias, patch)
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    }
  }

  async function calibrateVoice(): Promise<void> {
    if (calibrating) return
    calibrating = true
    try {
      await app.calibrateFishVoice(entry.alias)
      app.toast(`Голос «${entry.name}» откалиброван`, 'success')
    } catch (error) {
      app.toast(errorText(error), 'error')
    } finally {
      calibrating = false
    }
  }
</script>

<div class="flex flex-col gap-2">
  <div class="grid max-w-md grid-cols-3 gap-2">
    <div>
      <label class="label mb-1 block text-[10.5px]" for={`speed-${entry.alias}`}>Скорость</label>
      <input
        id={`speed-${entry.alias}`}
        type="number"
        min="0.5"
        max="2"
        step="0.05"
        class="input py-1.5"
        value={entry.settings.speed}
        onchange={(event) => updateFishSetting(entry.alias, { speed: Number(event.currentTarget.value) })}
      />
    </div>
    <div>
      <label class="label mb-1 block text-[10.5px]" for={`volume-${entry.alias}`}>Громкость, дБ</label>
      <input
        id={`volume-${entry.alias}`}
        type="number"
        min="-20"
        max="20"
        step="1"
        class="input py-1.5"
        value={entry.settings.volume}
        onchange={(event) => updateFishSetting(entry.alias, { volume: Number(event.currentTarget.value) })}
      />
    </div>
    <div>
      <label class="label mb-1 block text-[10.5px]" for={`latency-${entry.alias}`}>Задержка</label>
      <select
        id={`latency-${entry.alias}`}
        class="select py-1.5"
        value={entry.settings.latency}
        onchange={(event) => updateFishSetting(entry.alias, { latency: event.currentTarget.value })}
      >
        <option value="normal">normal</option>
        <option value="balanced">balanced</option>
        <option value="low">low</option>
      </select>
    </div>
  </div>
  <div class="flex items-center justify-between gap-3">
    <span class="min-w-0 truncate text-[10.5px] text-zinc-600" title={autoTitle}>
      {entry.own ? 'своя модель' : 'из каталога'} · {entry.voice_id}
    </span>
    <button
      type="button"
      class="btn btn-ghost btn-sm !px-2 !py-1 text-rose-300"
      onclick={() => removeFishVoice(entry)}
    >
      <Trash2 size={13} /> Убрать
    </button>
  </div>
  <div class="flex items-center justify-between gap-3">
    <span class="min-w-0 truncate text-[10.5px] text-zinc-500" title={autoTitle}>
      {autoText}{entry.manual_settings ? ' · ручные настройки' : ''}
    </span>
    <button
      type="button"
      class="btn btn-outline btn-sm !px-2 !py-1"
      disabled={calibrating}
      title="Сделать короткий тестовый синтез и обновить авто-профиль голоса"
      onclick={calibrateVoice}
    >
      {calibrating ? 'Калибровка…' : 'Калибровать'}
    </button>
  </div>
</div>
