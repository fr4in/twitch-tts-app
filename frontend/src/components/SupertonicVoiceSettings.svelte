<script lang="ts">
  import { app } from '../lib/state.svelte'

  let { alias }: { alias: string } = $props()

  const SPEEDS = [0.75, 0.8, 0.85, 0.9, 0.95, 1.0, 1.05, 1.1, 1.15, 1.2, 1.25]

  const currentSpeed = $derived.by(() => {
    const perVoice = app.config?.supertonic_speeds?.[alias]
    const value = Number(perVoice ?? app.config?.supertonic_speed ?? 0.9)
    return Number.isFinite(value) ? value : 0.9
  })

  async function changeSpeed(value: string): Promise<void> {
    const speed = Number(value)
    if (!Number.isFinite(speed)) return
    try {
      await app.patchConfig({ supertonic_speeds: { [alias]: speed } })
      app.toast(`Скорость ${alias}: ${speed.toFixed(2)}×`, 'success')
    } catch (error) {
      app.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }
</script>

<div class="flex items-center justify-between gap-3">
  <label class="label whitespace-nowrap" for={`supertonic-speed-${alias}`}>Скорость голоса</label>
  <select
    id={`supertonic-speed-${alias}`}
    class="select w-auto py-1.5 text-[12px]"
    value={currentSpeed}
    title="Скорость этого голоса Supertonic 3. Меньше значение — медленнее речь."
    onchange={(event) => changeSpeed(event.currentTarget.value)}
  >
    {#each SPEEDS as speed}
      <option value={speed}>{speed.toFixed(2)}×{speed === 0.9 ? ' (по умолчанию)' : ''}</option>
    {/each}
  </select>
</div>
