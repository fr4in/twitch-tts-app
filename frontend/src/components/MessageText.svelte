<script lang="ts">
  import type { JobTextSegment } from '../lib/types'

  let {
    text,
    segments = null,
  }: {
    text: string
    segments?: JobTextSegment[] | null
  } = $props()
</script>

{#if segments && segments.length > 0}{#each segments as segment, index (index)}{#if index > 0}{' '}{/if}{#if segment.spoken}{segment.text}{:else}<span class="text-zinc-500 line-through decoration-zinc-500/70" title="Не озвучивается">{segment.text}</span>{/if}{/each}{:else}{text}{/if}
