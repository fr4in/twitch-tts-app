<script lang="ts">
  import { CheckCircle2, CircleAlert, Clock3, ListMusic, LoaderCircle } from '@lucide/svelte'

  let {
    status,
    size = 16,
    class: className = '',
  }: {
    status: string
    size?: number
    class?: string
  } = $props()

  const Icon = $derived.by(() => {
    if (status === 'done') return CheckCircle2
    if (status === 'error') return CircleAlert
    if (status === 'playing' || status === 'synthesizing') return LoaderCircle
    if (status === 'queued' || status === 'ready') return Clock3
    return ListMusic
  })
</script>

<Icon {size} class={className} />
