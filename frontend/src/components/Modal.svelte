<script lang="ts">
  import { X } from '@lucide/svelte'
  import type { Snippet } from 'svelte'

  let {
    title,
    onclose,
    children,
  }: {
    title: string
    onclose: () => void
    children?: Snippet
  } = $props()
</script>

<svelte:window onkeydown={(event) => { if (event.key === 'Escape') onclose() }} />

<div
  class="fixed inset-0 z-40 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm fade-in"
  role="presentation"
  onclick={(event) => { if (event.target === event.currentTarget) onclose() }}
>
  <div class="card w-full max-w-lg p-5 shadow-2xl" role="dialog" aria-modal="true" aria-label={title}>
    <div class="mb-4 flex items-center justify-between gap-3">
      <h2 class="text-base font-semibold">{title}</h2>
      <button type="button" class="btn btn-ghost btn-icon" onclick={onclose} aria-label="Закрыть">
        <X size={17} />
      </button>
    </div>
    {@render children?.()}
  </div>
</div>
